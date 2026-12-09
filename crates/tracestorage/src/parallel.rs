//! Bounded read-only page workers at one pinned SQLite view.
//!
//! A short, non-mutating writer reservation pins every reader before allowing
//! archiving to continue. It works even when a new WAL has no exportable snapshot.
//! Payload pages are acknowledged only after consumption, bounding reordering to
//! one page per worker. Recipes and ordered folds remain consumer-owned.
use crate::{Query, Result, fields::Fields, normalized::Snapshot, storage::Store};
use serde_json::Value;
use std::{
    collections::{BTreeMap, HashSet},
    path::Path,
    sync::{
        Arc, Mutex, OnceLock,
        atomic::{AtomicBool, AtomicUsize, Ordering},
        mpsc,
    },
};

pub const PAGE: usize = 512;
pub(crate) fn configured_rows(name: &str, default: usize) -> Result<usize> {
    match std::env::var_os(name) {
        None => Ok(default),
        Some(value) => value
            .to_str()
            .and_then(|s| s.parse::<usize>().ok())
            .filter(|n| (128..=8192).contains(n))
            .ok_or_else(|| format!("{name} must be an integer from 128 to 8192")),
    }
}
type ConfiguredPool = Option<(usize, Arc<rayon::ThreadPool>)>;
static POOLS: OnceLock<Mutex<ConfiguredPool>> = OnceLock::new();

pub fn threads() -> Result<usize> {
    if let Some(value) = std::env::var_os("TRACESTORAGE_THREADS") {
        return value
            .to_str()
            .and_then(|s| s.parse::<usize>().ok())
            .filter(|v| (1..=64).contains(v))
            .ok_or_else(|| "TRACESTORAGE_THREADS must be an integer from 1 to 64".into());
    }
    Ok((std::thread::available_parallelism().map_or(1, usize::from) / 2).clamp(1, 64))
}

pub(crate) fn pool(threads: usize) -> Result<Arc<rayon::ThreadPool>> {
    let mut pools = POOLS
        .get_or_init(Default::default)
        .lock()
        .map_err(|e| e.to_string())?;
    if let Some((count, pool)) = &*pools
        && *count == threads
    {
        return Ok(pool.clone());
    }
    let pool = Arc::new(
        rayon::ThreadPoolBuilder::new()
            .num_threads(threads)
            .thread_name(|n| format!("tracestorage-read-{n}"))
            .build()
            .map_err(|e| e.to_string())?,
    );
    *pools = Some((threads, pool.clone()));
    Ok(pool)
}

struct Reservation(rusqlite::Connection);
impl Drop for Reservation {
    fn drop(&mut self) {
        let _ = self.0.execute_batch("ROLLBACK");
    }
}

fn pin_readers(root: &Path, count: usize) -> Result<Option<(Store, Vec<Store>)>> {
    let owner = Store::scan_reader(root)?;
    let readers = (0..if count == 1 { 0 } else { count })
        .map(|_| Store::scan_reader(root))
        .collect::<Result<Vec<_>>>()?;
    let reservation = if count > 1 {
        let conn =
            rusqlite::Connection::open(crate::storage::path(root)).map_err(|e| e.to_string())?;
        conn.busy_timeout(std::time::Duration::ZERO)
            .map_err(|e| e.to_string())?;
        match conn.execute_batch("BEGIN IMMEDIATE") {
            Ok(()) => Some(Reservation(conn)),
            Err(rusqlite::Error::SqliteFailure(e, _))
                if e.code == rusqlite::ErrorCode::DatabaseBusy
                    || e.code == rusqlite::ErrorCode::DatabaseLocked =>
            {
                return Ok(None);
            }
            Err(e) => return Err(e.to_string()),
        }
    } else {
        None
    };
    for store in std::iter::once(&owner).chain(readers.iter()) {
        store
            .conn
            .execute_batch("BEGIN;SELECT value FROM store_meta WHERE key='migration_complete';")
            .map_err(|e| e.to_string())?;
        store.cap_reader_context()?;
    }
    drop(reservation); // All read transactions now see the same committed view.
    Ok(Some((owner, readers)))
}

pub(crate) type HeaderBounds = (Option<i64>, Option<String>, i64);
pub(crate) fn headers(
    root: &Path,
    since_ms: i64,
    after: i64,
    count: usize,
) -> Result<Option<(HeaderBounds, Vec<crate::storage::IntegerHeader>)>> {
    if !(1..=64).contains(&count) {
        return Err("scan threads must be 1..64".into());
    }
    let Some((owner, readers)) = pin_readers(root, count)? else {
        return Ok(None);
    };
    let bounds = owner.journal_bounds()?;
    let after = if bounds.2 < after { 0 } else { after };
    let upper: i64 = owner
        .conn
        .query_row(
            "SELECT COALESCE(MAX(seq),0) FROM events WHERE stream=0",
            [],
            |r| r.get(0),
        )
        .map_err(|e| e.to_string())?;
    let span = upper.saturating_sub(after) as u64;
    let rows = configured_rows("TRACESTORAGE_SCAN_PAGE_ROWS", PAGE)?;
    let pages = span.div_ceil(rows as u64);
    // Pathological sparse sequence spaces must not create millions of empty SQL
    // jobs. They retain the ordinary indexed timestamp selection.
    if readers.is_empty() || pages > 1_000_000 {
        return Ok(Some((bounds, owner.headers(since_ms, after)?)));
    }
    let mut result = Vec::new();
    run_pages(
        readers,
        pages as usize,
        |reader, page| {
            let lower = after + (page * rows) as i64;
            let end = lower.saturating_add(rows as i64).min(upper);
            let rows = reader.headers_between(since_ms, lower, end)?;
            reader.cap_reader_context()?;
            Ok(rows)
        },
        |page| {
            result.extend(page);
            Ok(())
        },
    )?;
    Ok(Some((bounds, result)))
}

pub(crate) struct Scan {
    owner: Snapshot,
    readers: Vec<Store>,
    ids: Vec<i64>,
    pub last_seq: i64,
    pub page_rows: usize,
}

impl Scan {
    /// A bounded wave lets consumers fold independent keys on the same pool
    /// after reads finish. No reader is blocked on an acknowledgement while a
    /// keyed fold needs the worker threads. Payloads occupy at most one page per
    /// reader, including the read/fold phase boundary.
    pub(crate) fn visit_waves<F>(
        &mut self,
        fields: Option<&Fields>,
        ignored: &HashSet<i64>,
        mut consume: F,
    ) -> Result<()>
    where
        F: FnMut(Vec<Vec<Value>>) -> Result<()>,
    {
        use rayon::prelude::*;
        if self.readers.is_empty() {
            for ids in self.ids.chunks(self.page_rows) {
                consume(vec![self.owner.batch(ids, fields, ignored)?])?;
            }
            return Ok(());
        }
        let count = self.readers.len();
        let pool = pool(count)?;
        let page_rows = self.page_rows;
        for wave in self.ids.chunks(count * page_rows) {
            let rows = pool.install(|| {
                self.readers
                    .par_iter_mut()
                    .enumerate()
                    .map(|(worker, reader)| {
                        let start = worker * page_rows;
                        if start >= wave.len() {
                            return Ok(Vec::new());
                        }
                        reader.scan_batch(
                            &wave[start..(start + page_rows).min(wave.len())],
                            fields,
                            ignored,
                        )
                    })
                    .collect::<Result<Vec<_>>>()
            })?;
            consume(rows)?;
        }
        Ok(())
    }
    /// Busy writers select the ordinary single-reader path without waiting.
    pub fn open(root: &Path, query: Query, cutoff: String, count: usize) -> Result<Option<Self>> {
        Self::open_sized(
            root,
            query,
            cutoff,
            count,
            configured_rows("TRACESTORAGE_SCAN_PAGE_ROWS", PAGE)?,
        )
    }
    pub fn open_sized(
        root: &Path,
        query: Query,
        cutoff: String,
        count: usize,
        page_rows: usize,
    ) -> Result<Option<Self>> {
        if !(128..=8192).contains(&page_rows) {
            return Err("scan page rows must be 128..8192".into());
        }
        if !(1..=64).contains(&count) {
            return Err("scan threads must be 1..64".into());
        }
        let Some((owner, mut readers)) = pin_readers(root, count)? else {
            return Ok(None);
        };
        let mut owner = Snapshot::pinned(owner, query, cutoff)?;
        let last_seq = owner.last_seq;
        let ids = owner.take_membership()?;
        // Dictionaries are append-only. Share the bounded name cache, not payloads.
        // All stores already have their own pinned transactions and SQL statements.
        // (The parent snapshot itself is kept until every worker has finished.)
        readers.shrink_to_fit();
        Ok(Some(Self {
            owner,
            readers,
            ids,
            last_seq,
            page_rows,
        }))
    }

    pub fn len(&self) -> usize {
        self.ids.len()
    }
    pub fn share_dictionary(&mut self, source: &Store) {
        self.owner.share_dictionary(source);
        for reader in &mut self.readers {
            reader.share_dictionary(source);
        }
    }
    /// Sequence-prefix guards preserve reducers which skip backward sequences
    /// even when the reader's public order is timestamp rather than sequence.
    pub fn prefix_maxima(&self, initial: i64) -> Result<Vec<i64>> {
        let mut high = initial;
        let mut prefixes = Vec::with_capacity(self.ids.len().div_ceil(self.page_rows));
        for ids in self.ids.chunks(self.page_rows) {
            prefixes.push(high);
            let max: Option<i64> = self.owner.sequence_max(ids)?;
            high = high.max(max.unwrap_or(high));
        }
        Ok(prefixes)
    }

    pub fn visit<F>(
        &mut self,
        fields: Option<&Fields>,
        ignored: &HashSet<i64>,
        mut consume: F,
    ) -> Result<()>
    where
        F: FnMut(Vec<Value>) -> Result<()>,
    {
        self.visit_map(fields, ignored, |_, rows| Ok(rows), &mut consume)
    }

    pub fn visit_map<T, M, F>(
        &mut self,
        fields: Option<&Fields>,
        ignored: &HashSet<i64>,
        map: M,
        mut consume: F,
    ) -> Result<()>
    where
        T: Send,
        M: Fn(usize, Vec<Value>) -> Result<T> + Sync,
        F: FnMut(T) -> Result<()>,
    {
        let page_rows = self.page_rows;
        if self.readers.is_empty() || self.ids.len() <= page_rows {
            for (page, ids) in self.ids.chunks(page_rows).enumerate() {
                consume(map(page, self.owner.batch(ids, fields, ignored)?)?)?;
            }
            return Ok(());
        }
        let workers = std::mem::take(&mut self.readers);
        let ids = &self.ids;
        run_pages(
            workers,
            ids.len().div_ceil(page_rows),
            |reader, page| {
                let start = page * page_rows;
                reader
                    .scan_batch(
                        &ids[start..(start + page_rows).min(ids.len())],
                        fields,
                        ignored,
                    )
                    .and_then(|rows| map(page, rows))
            },
            consume,
        )
    }
}

pub(crate) fn run_pages<W, T, M, F>(
    workers: Vec<W>,
    pages: usize,
    map: M,
    mut consume: F,
) -> Result<()>
where
    W: Send,
    T: Send,
    M: Fn(&mut W, usize) -> Result<T> + Sync,
    F: FnMut(T) -> Result<()>,
{
    if workers.len() == 1 {
        let mut reader = workers.into_iter().next().unwrap();
        for page in 0..pages {
            consume(map(&mut reader, page)?)?;
        }
        return Ok(());
    }
    let pool = pool(workers.len())?;
    let next = AtomicUsize::new(0);
    let cancelled = AtomicBool::new(false);
    let (tx, rx) = mpsc::sync_channel(workers.len());
    pool.in_place_scope(|scope| {
        for mut reader in workers {
            let tx = tx.clone();
            let next = &next;
            let cancelled = &cancelled;
            let map = &map;
            scope.spawn(move |_| {
                while !cancelled.load(Ordering::Relaxed) {
                    let page = next.fetch_add(1, Ordering::Relaxed);
                    if page >= pages {
                        break;
                    }
                    let rows = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                        map(&mut reader, page)
                    }))
                    .unwrap_or_else(|_| Err("parallel scan worker panicked".into()));
                    let (ack, wait) = mpsc::sync_channel(0);
                    if tx.send((page, rows, ack)).is_err() || wait.recv().is_err() {
                        break;
                    }
                }
                // Dropping a read-only SQLite connection rolls its pinned
                // transaction back, including cancellation and error paths.
                drop(reader);
            });
        }
        drop(tx);
        let mut waiting = BTreeMap::new();
        let mut expected = 0;
        let result = (|| {
            while expected < pages {
                let (page, rows, ack) = rx
                    .recv()
                    .map_err(|_| "parallel scan worker stopped".to_owned())?;
                waiting.insert(page, (rows, ack));
                while let Some((rows, ack)) = waiting.remove(&expected) {
                    consume(rows?)?;
                    let _ = ack.send(());
                    expected += 1;
                }
            }
            Ok(())
        })();
        cancelled.store(true, Ordering::Relaxed);
        drop(waiting); // Release acknowledgement waits on failure too.
        drop(rx);
        result
    })
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn source_sequence_order_filters_time_without_reordering_or_skipping_rows() {
        let (root, mut store) = fixture();
        let query = Query {
            archive: true,
            since_ts: Some("2099-01-01".into()),
            sequence_order: true,
            ..Default::default()
        };
        let mut stream = crate::stream::Stream::open(&root, query.clone()).unwrap();
        let mut sequences = Vec::new();
        loop {
            let page = stream.read(257).unwrap();
            if page.is_empty() {
                break;
            }
            sequences.extend(page.iter().map(|e| e.seq));
        }
        assert_eq!(sequences, (1..=10000).collect::<Vec<_>>());
        let timestamp_query = Query {
            sequence_order: false,
            ..query.clone()
        };
        let timestamp_rows = store
            .journal_values(&timestamp_query, "2099-01-01", 10000)
            .unwrap();
        assert_ne!(
            timestamp_rows
                .iter()
                .map(|e| e["seq"].as_i64().unwrap())
                .collect::<Vec<_>>(),
            sequences
        );
        for threads in [1, 2, 4, 8] {
            let mut scan = Scan::open(&root, query.clone(), "2099-01-01".into(), threads)
                .unwrap()
                .unwrap();
            let mut folded = Vec::new();
            scan.visit(None, &HashSet::new(), |rows| {
                folded.extend(rows.iter().map(|e| e["seq"].as_i64().unwrap()));
                Ok(())
            })
            .unwrap();
            assert_eq!(folded, sequences);
        }
        drop(stream);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn header_workers_match_serial_including_recent_archived_rows() {
        let (root, store) = fixture();
        for archived in [false, true] {
            if archived {
                store
                    .conn
                    .execute_batch("UPDATE events SET archived=1 WHERE stream=0")
                    .unwrap();
            }
            for after in [0, 123, 9999] {
                for since in ["2099-01-01T00:00:00.000Z", "2099-01-01T00:00:23.000Z"] {
                    let bounds = store.journal_bounds().unwrap();
                    let lower = if bounds.2 < after { 0 } else { after };
                    let expected = store.headers(crate::storage::epoch(since), lower).unwrap();
                    for count in [1, 2, 4, 8] {
                        let (actual_bounds, actual) =
                            headers(&root, crate::storage::epoch(since), after, count)
                                .unwrap()
                                .unwrap();
                        assert_eq!(actual_bounds, bounds);
                        assert_eq!(actual, expected);
                    }
                }
            }
        }
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn worker_panic_releases_other_pages_and_connections() {
        let (root, store) = fixture();
        let Some((owner, readers)) = pin_readers(&root, 4).unwrap() else {
            panic!("readers")
        };
        let result = run_pages(
            readers,
            10,
            |_, page| -> Result<Vec<i64>> {
                if page == 0 {
                    panic!("loader fixture")
                };
                Ok(vec![page as i64])
            },
            |_| Ok(()),
        );
        assert_eq!(result.unwrap_err(), "parallel scan worker panicked");
        drop(owner);
        store
            .conn
            .execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")
            .unwrap();
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn bundled_sqlite_uses_independent_page_cache_groups() {
        let connection = rusqlite::Connection::open_in_memory().unwrap();
        let enabled: bool = connection
            .query_row(
                "SELECT sqlite_compileoption_used('ENABLE_MEMORY_MANAGEMENT')",
                [],
                |r| r.get(0),
            )
            .unwrap();
        assert!(
            !enabled,
            "build from the workspace root so .cargo/config.toml applies"
        );
    }
    pub(crate) fn fixture() -> (std::path::PathBuf, Store) {
        let root = std::env::temp_dir().join(format!(
            "trace-parallel-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut store = Store::create(&root).unwrap();
        store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        store.conn.execute_batch("BEGIN IMMEDIATE").unwrap();
        for seq in 1..=10000 {
            store.import_journal(json!({"seq":seq,"ts":format!("2099-01-01T00:00:{:02}.000Z",seq%60),"kind":"test/parallel","elements":["E"],"payload":{"key":format!("p{}",seq%17),"value":seq}}),"fixture",seq<=5000,"E").unwrap();
        }
        store.conn.execute_batch("COMMIT").unwrap();
        store.finish_migration().unwrap();
        (root, store)
    }

    #[test]
    fn exact_pages_survive_archive_moves_and_later_appends() {
        let (root, mut store) = fixture();
        let query = Query {
            archive: true,
            min_seq: Some(1),
            ..Default::default()
        };
        let mut expected = Snapshot::open(&root, query.clone(), crate::hot_window_since()).unwrap();
        let mut values = Vec::new();
        loop {
            let page = expected.read_selected(2048, None).unwrap();
            if page.is_empty() {
                break;
            }
            values.extend(page);
        }
        drop(expected);
        let mut scan = Scan::open(&root, query, crate::hot_window_since(), 8)
            .unwrap()
            .unwrap();
        assert_eq!(scan.last_seq, 10000);
        assert_eq!(scan.len(), 10000);
        // Another connection commits while the read-only workers retain their view.
        store
            .conn
            .execute_batch("UPDATE events SET archived=1 WHERE stream=0")
            .unwrap();
        store
            .append_journal(
                json!({"ts":Store::now(),"kind":"test/later","elements":["E"],"payload":{}}),
                "E",
            )
            .unwrap();
        let mut actual = Vec::new();
        scan.visit(None, &HashSet::new(), |rows| {
            actual.extend(rows);
            Ok(())
        })
        .unwrap();
        assert_eq!(actual, values);
        assert_eq!(
            actual
                .iter()
                .map(|v| v["seq"].as_i64().unwrap())
                .collect::<HashSet<_>>()
                .len(),
            10000
        );
        drop(scan);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn cancelled_consumer_releases_workers_and_snapshots() {
        let (root, store) = fixture();
        let mut scan = Scan::open(
            &root,
            Query {
                archive: true,
                min_seq: Some(1),
                ..Default::default()
            },
            crate::hot_window_since(),
            4,
        )
        .unwrap()
        .unwrap();
        let result = scan.visit(None, &HashSet::new(), |_| Err("consumer cancelled".into()));
        assert_eq!(result.unwrap_err(), "consumer cancelled");
        drop(scan);
        store
            .conn
            .execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")
            .unwrap();
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn busy_writer_uses_serial_fallback_without_waiting() {
        let (root, store) = fixture();
        store.conn.execute_batch("BEGIN IMMEDIATE").unwrap();
        assert!(
            Scan::open(&root, Query::default(), crate::hot_window_since(), 4)
                .unwrap()
                .is_none()
        );
        store.conn.execute_batch("ROLLBACK").unwrap();
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
}
