//! Retained read-context accounting. Payload pages and result state are separate.
use super::*;
use std::sync::atomic::{AtomicUsize, Ordering};

pub const READER_CONTEXT_LIMIT: usize = 4 * 1024 * 1024;
const LOOKASIDE_SLOT: i32 = 1024;
const LOOKASIDE_SLOTS: i32 = 256;
const LOOKASIDE_BYTES: usize = LOOKASIDE_SLOT as usize * LOOKASIDE_SLOTS as usize;
static PEAK: AtomicUsize = AtomicUsize::new(0);
static SQLITE: AtomicUsize = AtomicUsize::new(0);
static CODEC: AtomicUsize = AtomicUsize::new(0);
static BLOCK: AtomicUsize = AtomicUsize::new(0);
static SAMPLES: AtomicUsize = AtomicUsize::new(0);
static TRIMS: AtomicUsize = AtomicUsize::new(0);

#[derive(Debug, Serialize)]
pub struct ReaderMemory {
    pub sqlite_cache_bytes: usize,
    pub sqlite_schema_bytes: usize,
    pub sqlite_statement_bytes: usize,
    pub sqlite_lookaside_reserved_bytes: usize,
    pub codec_bytes: usize,
    pub archive_block_bytes: usize,
}
impl ReaderMemory {
    pub fn sqlite_bytes(&self) -> usize {
        self.sqlite_cache_bytes
            + self.sqlite_schema_bytes
            + self.sqlite_statement_bytes
            + self.sqlite_lookaside_reserved_bytes
    }
    pub fn total_bytes(&self) -> usize {
        self.sqlite_bytes() + self.codec_bytes + self.archive_block_bytes
    }
}
pub fn reader_memory_stats() -> Value {
    json!({"context_limit_bytes":READER_CONTEXT_LIMIT,
        "peak_sampled_context_bytes":PEAK.load(Ordering::Relaxed),
        "peak_sampled_sqlite_bytes":SQLITE.load(Ordering::Relaxed),
        "peak_sampled_codec_bytes":CODEC.load(Ordering::Relaxed),
        "peak_sampled_archive_block_bytes":BLOCK.load(Ordering::Relaxed),
        "samples":SAMPLES.load(Ordering::Relaxed),"trims":TRIMS.load(Ordering::Relaxed)})
}
pub(super) fn configure(conn: &Connection) -> Result<()> {
    // SAFETY: this newly opened, thread-confined connection has no active
    // statements. A fixed lookaside arena avoids global malloc-statistics
    // mutexes on json_each's small per-row allocations. Count its full reserve
    // conservatively, even when statement counters also include occupied slots.
    let code = unsafe {
        rusqlite::ffi::sqlite3_db_config(
            conn.handle(),
            rusqlite::ffi::SQLITE_DBCONFIG_LOOKASIDE,
            std::ptr::null_mut::<std::ffi::c_void>(),
            LOOKASIDE_SLOT,
            LOOKASIDE_SLOTS,
        )
    };
    if code != rusqlite::ffi::SQLITE_OK {
        return Err(format!(
            "scan reader lookaside configuration: SQLite {code}"
        ));
    }
    conn.execute_batch("PRAGMA query_only=ON;PRAGMA cache_size=-256;PRAGMA mmap_size=0;")
        .map_err(err)
}
impl Store {
    pub fn reader_memory(&self) -> Result<ReaderMemory> {
        let status = |operation| -> Result<usize> {
            let (mut current, mut high) = (0, 0);
            // SAFETY: only this Store uses this connection; output pointers
            // remain valid throughout the synchronous C call.
            let code = unsafe {
                rusqlite::ffi::sqlite3_db_status(
                    self.conn.handle(),
                    operation,
                    &mut current,
                    &mut high,
                    0,
                )
            };
            if code != rusqlite::ffi::SQLITE_OK || current < 0 {
                return Err(format!(
                    "scan reader status unavailable: {operation}/{code}"
                ));
            }
            Ok(current as usize)
        };
        let (codec_bytes, archive_block_bytes) = self.compression.borrow().retained_bytes();
        Ok(ReaderMemory {
            sqlite_cache_bytes: status(rusqlite::ffi::SQLITE_DBSTATUS_CACHE_USED)?,
            sqlite_schema_bytes: status(rusqlite::ffi::SQLITE_DBSTATUS_SCHEMA_USED)?,
            sqlite_statement_bytes: status(rusqlite::ffi::SQLITE_DBSTATUS_STMT_USED)?,
            sqlite_lookaside_reserved_bytes: LOOKASIDE_BYTES,
            codec_bytes,
            archive_block_bytes,
        })
    }
    pub(crate) fn cap_reader_context(&self) -> Result<()> {
        self.cap_reader_context_at(READER_CONTEXT_LIMIT)
    }
    fn cap_reader_context_at(&self, limit: usize) -> Result<()> {
        let mut usage = self.reader_memory()?;
        if usage.total_bytes() > limit {
            self.conn.flush_prepared_statement_cache();
            // SAFETY: the page statement has finished; this connection is
            // thread-confined and remains alive across the C call.
            let code = unsafe { rusqlite::ffi::sqlite3_db_release_memory(self.conn.handle()) };
            if code != rusqlite::ffi::SQLITE_OK {
                return Err(format!("scan reader cache release: SQLite {code}"));
            }
            self.compression.borrow_mut().release_reader_cache();
            TRIMS.fetch_add(1, Ordering::Relaxed);
            usage = self.reader_memory()?;
        }
        if usage.total_bytes() > limit {
            return Err(format!(
                "scan reader retained context {} exceeds {limit} bytes",
                usage.total_bytes()
            ));
        }
        PEAK.fetch_max(usage.total_bytes(), Ordering::Relaxed);
        SQLITE.fetch_max(usage.sqlite_bytes(), Ordering::Relaxed);
        CODEC.fetch_max(usage.codec_bytes, Ordering::Relaxed);
        BLOCK.fetch_max(usage.archive_block_bytes, Ordering::Relaxed);
        SAMPLES.fetch_add(1, Ordering::Relaxed);
        Ok(())
    }
    pub(crate) fn scan_batch(
        &mut self,
        ids: &[i64],
        fields: Option<&crate::fields::Fields>,
        ignored: &std::collections::HashSet<i64>,
    ) -> Result<Vec<Value>> {
        let result = self.journal_batch_ignoring(ids, fields, ignored);
        self.cap_reader_context()?;
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn read_context_caps_refuse_without_modifying_pinned_data() {
        let (root, store) = crate::parallel::tests::fixture();
        let reader = Store::scan_reader(&root).unwrap();
        reader
            .conn
            .execute_batch("BEGIN;SELECT count(*) FROM events")
            .unwrap();
        let before: i64 = reader
            .conn
            .query_row("SELECT count(*) FROM events", [], |r| r.get(0))
            .unwrap();
        reader.compression.borrow_mut().block = Some((1, vec![0; READER_CONTEXT_LIMIT]));
        assert!(reader.reader_memory().unwrap().total_bytes() > READER_CONTEXT_LIMIT);
        reader.cap_reader_context().unwrap();
        assert!(reader.compression.borrow().block.is_none());
        assert!(
            reader
                .cap_reader_context_at(1)
                .unwrap_err()
                .contains("retained context")
        );
        assert_eq!(
            reader
                .conn
                .query_row("SELECT count(*) FROM events", [], |r| r.get::<_, i64>(0))
                .unwrap(),
            before
        );
        assert!(reader.reader_memory().unwrap().total_bytes() <= READER_CONTEXT_LIMIT);
        drop(reader);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
}
