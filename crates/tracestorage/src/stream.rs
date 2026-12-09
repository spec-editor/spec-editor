//! Read-only SQLite snapshots for bounded cold/archive consumption.
use crate::storage::CachedQuery;
use crate::{Event, JournalIndex, Query, Result, connection};
use rusqlite::{Connection, params_from_iter, types::Value as SqlValue};
use std::{path::Path, sync::Arc};

#[derive(Default)]
pub(crate) struct ReadPool {
    idle: Option<crate::storage::Store>,
    primary: bool,
}

/// Random-access membership with bounded decoding, pinned for its whole lifetime.
pub struct Cursor {
    legacy: Vec<Arc<Event>>,
    normalized: Option<(crate::storage::Store, Vec<i64>)>,
    pool: Option<Arc<std::sync::Mutex<ReadPool>>>,
}
impl Cursor {
    pub fn len(&self) -> usize {
        self.normalized
            .as_ref()
            .map_or(self.legacy.len(), |(_, ids)| ids.len())
    }
    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }
    pub fn last_sequence(&self) -> Result<Option<i64>> {
        if let Some((store, ids)) = &self.normalized {
            ids.last()
                .map(|id| {
                    store
                        .conn
                        .cached_query_row("SELECT seq FROM events WHERE id=?", [id], |r| r.get(0))
                        .map_err(|e| e.to_string())
                })
                .transpose()
        } else {
            Ok(self.legacy.last().map(|e| e.seq))
        }
    }
    pub fn retain_kinds(&mut self, kinds: &[String]) -> Result<()> {
        if let Some((store, ids)) = &mut self.normalized {
            let mut keep = std::collections::HashSet::new();
            for batch in ids.chunks(2048) {
                let sql = format!(
                    "SELECT id FROM events WHERE id IN ({}) AND kind IN (SELECT id FROM kinds WHERE name IN ({}))",
                    vec!["?"; batch.len()].join(","),
                    vec!["?"; kinds.len()].join(",")
                );
                let args: Vec<SqlValue> = batch
                    .iter()
                    .copied()
                    .map(Into::into)
                    .chain(kinds.iter().cloned().map(Into::into))
                    .collect();
                let rows = store
                    .conn
                    .prepare_cached(&sql)
                    .map_err(|e| e.to_string())?
                    .query_map(params_from_iter(args), |r| r.get::<_, i64>(0))
                    .map_err(|e| e.to_string())?
                    .collect::<rusqlite::Result<Vec<_>>>()
                    .map_err(|e| e.to_string())?;
                keep.extend(rows);
            }
            ids.retain(|id| keep.contains(id));
        } else {
            self.legacy
                .retain(|e| kinds.iter().any(|k| k.as_str() == e.kind.as_ref()));
        }
        Ok(())
    }
    pub fn read(&mut self, start: usize, stop: usize) -> Result<Vec<Arc<Event>>> {
        if stop < start || stop - start > 2048 {
            return Err("Cursor pages require at most 2048 events".into());
        }
        let start = start.min(self.len());
        let stop = stop.min(self.len());
        if let Some((store, ids)) = &mut self.normalized {
            store
                .journal_batch(&ids[start..stop], None)?
                .into_iter()
                .map(|v| Event::parse(v.to_string()))
                .collect()
        } else {
            Ok(self.legacy[start..stop].to_vec())
        }
    }
    /// The Python transport already accepts values; avoid serializing a whole
    /// normalized page to JSON only to parse it again across the boundary.
    pub fn read_values(&mut self, start: usize, stop: usize) -> Result<Vec<serde_json::Value>> {
        if stop < start || stop - start > 2048 {
            return Err("Cursor pages require at most 2048 events".into());
        }
        let start = start.min(self.len());
        let stop = stop.min(self.len());
        if let Some((store, ids)) = &mut self.normalized {
            store.journal_batch(&ids[start..stop], None)
        } else {
            self.legacy[start..stop].iter().map(|e| e.value()).collect()
        }
    }
    pub(crate) fn read_fields(
        &mut self,
        start: usize,
        stop: usize,
        mask: &crate::fields::Fields,
    ) -> Result<Vec<serde_json::Value>> {
        if stop < start || stop - start > 2048 {
            return Err("Cursor pages require at most 2048 events".into());
        }
        let start = start.min(self.len());
        let stop = stop.min(self.len());
        if let Some((store, ids)) = &mut self.normalized {
            store.journal_batch(&ids[start..stop], Some(mask))
        } else {
            self.legacy[start..stop]
                .iter()
                .map(|e| mask.read(&e.raw))
                .collect()
        }
    }
    pub(crate) fn read_positions(
        &mut self,
        positions: &[usize],
        mask: &crate::fields::Fields,
    ) -> Result<Vec<serde_json::Value>> {
        if positions.len() > 2048 || positions.iter().any(|p| *p >= self.len()) {
            return Err("Invalid cursor positions".into());
        }
        if let Some((store, ids)) = &mut self.normalized {
            store.journal_batch(
                &positions.iter().map(|p| ids[*p]).collect::<Vec<_>>(),
                Some(mask),
            )
        } else {
            positions
                .iter()
                .map(|p| mask.read(&self.legacy[*p].raw))
                .collect()
        }
    }
    pub(crate) fn computed_keys(
        &mut self,
        start: usize,
        stop: usize,
        plan: &crate::storage::keys::Plan,
        recipe: &crate::answer::Recipe,
        fields: &crate::fields::Fields,
    ) -> Result<Vec<(usize, i64, serde_json::Value)>> {
        if stop < start || stop - start > 2048 || stop > self.len() {
            return Err("Invalid key page".into());
        }
        let (mut values, fallback) = if let Some((store, ids)) = &self.normalized {
            plan.read(store, &ids[start..stop])?
        } else {
            return Err("Relational keys require normalized storage".into());
        };
        for value in &mut values {
            value.0 += start;
        }
        let positions = fallback.iter().map(|p| p + start).collect::<Vec<_>>();
        for (position, row) in positions
            .iter()
            .zip(self.read_positions(&positions, fields)?)
        {
            if let Some(filter) = &recipe.filter
                && !crate::answer::truth(&crate::answer::eval(filter, &row)?)
            {
                continue;
            }
            let key = serde_json::Value::Array(
                recipe
                    .keys
                    .iter()
                    .map(|key| crate::answer::eval(key, &row))
                    .collect::<Result<_>>()?,
            );
            values.push((
                *position,
                row["seq"].as_i64().ok_or("missing sequence")?,
                key,
            ));
        }
        values.sort_unstable_by_key(|v| v.0);
        Ok(values)
    }
    pub fn sequences(&mut self) -> Result<Vec<i64>> {
        if let Some((store, ids)) = &mut self.normalized {
            let mut out = Vec::with_capacity(ids.len());
            for id in ids.iter() {
                out.push(
                    store
                        .conn
                        .cached_query_row("SELECT seq FROM events WHERE id=?", [id], |r| r.get(0))
                        .map_err(|e| e.to_string())?,
                );
            }
            Ok(out)
        } else {
            Ok(self.legacy.iter().map(|e| e.seq).collect())
        }
    }
}
impl Drop for Cursor {
    fn drop(&mut self) {
        if let Some((store, _)) = self.normalized.take() {
            let rolled_back = store
                .conn
                .execute_batch("ROLLBACK;PRAGMA mmap_size=0")
                .is_ok();
            if let Some(pool) = &self.pool
                && let Ok(mut pool) = pool.lock()
            {
                if rolled_back {
                    pool.idle = Some(store);
                } else {
                    pool.primary = false;
                }
            }
        }
    }
}
impl JournalIndex {
    pub fn cursor(&mut self, q: &Query) -> Result<Cursor> {
        self.refresh()?;
        if self.normalized.is_none() {
            return Ok(Cursor {
                legacy: self.query(q)?,
                normalized: None,
                pool: None,
            });
        }
        let (idle, primary) = {
            let mut pool = self.read_pool.lock().map_err(|e| e.to_string())?;
            if let Some(store) = pool.idle.take() {
                (Some(store), true)
            } else if !pool.primary {
                pool.primary = true;
                (None, true)
            } else {
                (None, false)
            }
        };
        let mut store = if let Some(store) = idle {
            store
        } else {
            match crate::storage::Store::open(&self.root) {
                Ok(store) => store,
                Err(error) => {
                    if primary && let Ok(mut pool) = self.read_pool.lock() {
                        pool.primary = false;
                    }
                    return Err(error);
                }
            }
        };
        if let Some(source) = &self.normalized {
            store.share_dictionary(&source.borrow());
        }
        let mut cursor = Cursor {
            legacy: Vec::new(),
            normalized: Some((store, Vec::new())),
            pool: primary.then(|| self.read_pool.clone()),
        };
        let (store, ids) = cursor.normalized.as_mut().unwrap();
        if primary {
            store
                .conn
                .pragma_update(None, "cache_size", -12288)
                .map_err(|e| e.to_string())?;
            // Bound mapped address space to the early journal region. Release
            // the mapping with the snapshot, before pooling the connection.
            // Unsupported platforms retain SQLite's ordinary read fallback.
            store
                .conn
                .execute_batch("PRAGMA mmap_size=268435456")
                .map_err(|e| e.to_string())?;
        }
        store
            .conn
            .execute_batch("BEGIN")
            .map_err(|e| e.to_string())?;
        // Pin payloads and dictionaries before selecting resident membership.
        store.journal_bounds()?;
        *ids = if let Some(ids) = self.integer_hot_ids(q, store)? {
            ids
        } else {
            store.journal_all_ids(q, &self.cutoff, self.last_seq)?
        };
        Ok(cursor)
    }
}

pub struct Stream {
    normalized: Option<crate::normalized::Snapshot>,
    stores: Vec<(Connection, i64)>,
    query: Query,
    after: Option<(String, i64)>,
    pub last_seq: i64,
}

impl Stream {
    pub fn read_values(&mut self, limit: usize) -> Result<Vec<serde_json::Value>> {
        if !(1..=2048).contains(&limit) {
            return Err("Stream pages require 1..=2048 events".into());
        }
        if let Some(stream) = &mut self.normalized {
            stream.read_selected(limit, None)
        } else {
            self.read(limit)?.iter().map(|e| e.value()).collect()
        }
    }
    pub fn open(root: &Path, query: Query) -> Result<Self> {
        Self::open_at(root, query, crate::hot_window_since())
    }
    pub fn open_at(root: &Path, query: Query, cutoff: String) -> Result<Self> {
        crate::validate_hot_window(&cutoff)?;
        if crate::storage::path(root).exists() {
            let snapshot = crate::normalized::Snapshot::open(root, query.clone(), cutoff)?;
            let last_seq = snapshot.last_seq;
            return Ok(Self {
                normalized: Some(snapshot),
                stores: Vec::new(),
                query,
                after: None,
                last_seq,
            });
        }
        if query.hot || query.head.is_some() || query.tail.is_some() {
            return Err("Streaming requires an unbounded SQL query; use a native cursor for hot/head/tail views".into());
        }
        let live = connection(&root.join("runtime/events.db"))?;
        let (first, last): (Option<i64>, i64) = if let Some(db) = &live {
            db.execute_batch("BEGIN").map_err(|e| e.to_string())?;
            db.query_row(
                "SELECT (SELECT MIN(seq) FROM journal_events),COALESCE((SELECT MAX(seq) FROM journal_events),0)",
                [],
                |r| Ok((r.get(0)?, r.get(1)?)),
            )
            .map_err(|e| e.to_string())?
        } else {
            (None, 0)
        };
        let reaches = (query.archive || query.archive_only)
            && (query.min_seq.is_some() || query.since_ts.is_some())
            && first.is_none_or(|first| query.min_seq.is_none_or(|n| n < first));
        let mut stores = Vec::new();
        if reaches && let Some(db) = connection(&root.join("runtime/journal_archive.db"))? {
            db.execute_batch("BEGIN").map_err(|e| e.to_string())?;
            db.query_row("SELECT COUNT(*) FROM journal_events", [], |r| {
                r.get::<_, i64>(0)
            })
            .map_err(|e| e.to_string())?;
            stores.push((db, first.map_or(i64::MAX, |n| n - 1)));
        }
        if !query.archive_only
            && let Some(db) = live
        {
            stores.push((db, last));
        }
        // Pop archive first, then live, preserving the reader's concatenation.
        stores.reverse();
        Ok(Self {
            normalized: None,
            stores,
            query,
            after: None,
            last_seq: last,
        })
    }

    pub fn read(&mut self, limit: usize) -> Result<Vec<Arc<Event>>> {
        if let Some(s) = &mut self.normalized {
            return s.read(limit);
        }
        if !(1..=2048).contains(&limit) {
            return Err("Stream pages require 1..2048 events".into());
        }
        let mut result = Vec::new();
        while result.len() < limit {
            let Some((db, max_seq)) = self.stores.last() else {
                break;
            };
            let windowed = !self.query.sequence_order
                && (self.query.since_ts.is_some() || self.query.until_ts.is_some());
            let seek_ts = if windowed {
                self.query
                    .since_ts
                    .as_ref()
                    .into_iter()
                    .chain(self.after.as_ref().map(|(ts, _)| ts))
                    .max()
                    .cloned()
            } else {
                None
            };
            let seek_seq = if windowed {
                self.query.min_seq
            } else {
                self.query
                    .min_seq
                    .into_iter()
                    .chain(self.after.as_ref().map(|(_, seq)| seq.saturating_add(1)))
                    .max()
            };
            let mut clauses = vec!["seq<=?".to_owned()];
            let mut args = vec![SqlValue::Integer(*max_seq)];
            for (column, value) in [
                ("seq>=", seek_seq.map(SqlValue::Integer)),
                ("seq<=", self.query.max_seq.map(SqlValue::Integer)),
                ("ts>=", seek_ts.map(SqlValue::Text)),
                ("ts<=", self.query.until_ts.clone().map(SqlValue::Text)),
                (
                    "json_extract(data,'$.run_id')=",
                    self.query.run_id.clone().map(SqlValue::Text),
                ),
                (
                    "json_extract(data,'$.agent')=",
                    self.query.agent.clone().map(SqlValue::Text),
                ),
            ] {
                if let Some(value) = value {
                    clauses.push(format!("{column}?"));
                    args.push(value);
                }
            }
            if let Some(kinds) = &self.query.kinds {
                clauses.push(format!(
                    "json_extract(data,'$.kind') IN ({})",
                    vec!["?"; kinds.len()].join(",")
                ));
                args.extend(kinds.iter().cloned().map(SqlValue::Text));
            }
            if let Some(element) = &self.query.element {
                clauses.push("EXISTS(SELECT 1 FROM json_each(json_extract(data,'$.elements')) WHERE value=?)".into());
                args.push(SqlValue::Text(element.clone()));
            }
            if let Some((ts, seq)) = &self.after
                && windowed
            {
                // seek_ts above is the single, tightened scalar bound;
                // retain the tuple to handle equal timestamps exactly.
                clauses.push("(ts,seq)>(?,?)".into());
                args.extend([SqlValue::Text(ts.clone()), SqlValue::Integer(*seq)]);
            }
            let order = if windowed { "ts,seq" } else { "seq" };
            let timestamp_index: bool = db.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='index' AND name='journal_events_ts')",[],|r|r.get(0)).map_err(|e|e.to_string())?;
            let source = if self
                .query
                .min_seq
                .is_some_and(|seq| seq > self.last_seq.saturating_sub(4096))
            {
                "journal_events NOT INDEXED"
            } else if windowed && timestamp_index && self.query.kinds.is_none() {
                "journal_events INDEXED BY journal_events_ts"
            } else {
                "journal_events"
            };
            args.push(SqlValue::Integer((limit - result.len()) as i64));
            let sql = format!(
                "SELECT seq,ts,data FROM {source} WHERE {} ORDER BY {order} LIMIT ?",
                clauses.join(" AND ")
            );
            let rows = db
                .prepare(&sql)
                .map_err(|e| e.to_string())?
                .query_map(params_from_iter(args), |r| {
                    Ok((
                        r.get::<_, i64>(0)?,
                        r.get::<_, String>(1)?,
                        r.get::<_, String>(2)?,
                    ))
                })
                .map_err(|e| e.to_string())?
                .collect::<std::result::Result<Vec<_>, _>>()
                .map_err(|e| e.to_string())?;
            if rows.is_empty() {
                self.stores.pop();
                self.after = None;
                continue;
            }
            for (seq, ts, raw) in rows {
                let event = Event::parse(raw)?;
                self.after = Some((ts, seq));
                if JournalIndex::matches(&event, &self.query) {
                    result.push(event);
                }
            }
        }
        Ok(result)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn explicit_hot_window_remains_pinned_across_refreshes_and_streams() {
        let root =
            std::env::temp_dir().join(format!("trace-pinned-window-{}", crate::next_generation()));
        let mut store = crate::storage::Store::create(&root).unwrap();
        store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        store.finish_migration().unwrap();
        store.append_journal(serde_json::json!({"ts":"2026-10-18T00:00:00.000Z","kind":"test/window","elements":["E"],"payload":{}}),"E").unwrap();
        let cutoff = "2099-01-01T00:00:00.000Z".to_owned();
        let mut index = JournalIndex::with_hot_window(&root, cutoff.clone()).unwrap();
        assert_eq!(index.last_seq().unwrap(), 1);
        assert!(
            index
                .cursor(&Query {
                    hot: true,
                    ..Default::default()
                })
                .unwrap()
                .is_empty()
        );
        store.append_journal(serde_json::json!({"ts":"2100-01-01T00:00:00.000Z","kind":"test/window","elements":["E"],"payload":{}}),"E").unwrap();
        assert_eq!(index.last_seq().unwrap(), 2);
        assert_eq!(index.cutoff, cutoff);
        assert_eq!(
            index
                .cursor(&Query {
                    hot: true,
                    ..Default::default()
                })
                .unwrap()
                .sequences()
                .unwrap(),
            vec![2]
        );
        let mut stream = Stream::open_at(
            &root,
            Query {
                hot: true,
                ..Default::default()
            },
            cutoff,
        )
        .unwrap();
        assert_eq!(
            stream
                .read(2048)
                .unwrap()
                .iter()
                .map(|e| e.seq)
                .collect::<Vec<_>>(),
            vec![2]
        );
        assert!(JournalIndex::with_hot_window(&root, "invalid".into()).is_err());
        drop(stream);
        drop(index);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn resident_hot_membership_matches_relational_filters_and_limits() {
        let root =
            std::env::temp_dir().join(format!("trace-hot-membership-{}", crate::next_generation()));
        let mut store = crate::storage::Store::create(&root).unwrap();
        store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        store.finish_migration().unwrap();
        for n in 1..=5 {
            store.append_journal(serde_json::json!({"ts":if n==1 {"2000-01-01T00:00:00.000Z".into()} else if n==5 {crate::storage::Store::now().replace('Z',"+00:00")}else{crate::storage::Store::now()},"kind":if n%2==0 {"test/even"}else{"test/odd"},"run_id":format!("R{}",n%2),"agent":format!("A{}",n%2),"elements":["E"],"payload":{"n":n}}),"E").unwrap();
        }
        store
            .conn
            .execute("UPDATE events SET archived=1 WHERE seq<=3", [])
            .unwrap();
        let mut index = JournalIndex::open(&root).unwrap();
        for kind in [
            None,
            Some(vec!["test/even".into()]),
            Some(vec!["missing/kind".into()]),
            Some(vec![]),
        ] {
            for bound in 0..16 {
                let mut q = Query {
                    hot: true,
                    kinds: kind.clone(),
                    ..Default::default()
                };
                match bound {
                    1 => q.min_seq = Some(3),
                    2 => q.max_seq = Some(3),
                    3 => q.run_id = Some("R1".into()),
                    4 => q.agent = Some("A0".into()),
                    5 => q.seqs = Some(vec![2, 4]),
                    6 => {
                        q.head = Some(0);
                        q.tail = Some(-1);
                    }
                    7 => q.tail = Some(2),
                    8 => {
                        q.kind_min_seq.insert("test/odd".into(), 4);
                    }
                    9 => {
                        q.kind_max_seq.insert("test/even".into(), 3);
                    }
                    10 => q.since_ts = Some("2026-10-18T00:00:00.000+00:00".into()),
                    11 => q.until_ts = Some("2026-10-18T23:59:59.999Z".into()),
                    12 => q.since_ts = Some("2026".into()),
                    13 => q.until_ts = Some(String::new()),
                    14 => q.since_ts = Some(String::new()),
                    15 => {
                        q.since_ts = Some("2026-10-18T00:00:00.000Z".into());
                        q.until_ts = Some("2026-10-18T23:59:59.999+03:00".into());
                    }
                    _ => {}
                }
                let expected = store
                    .journal_values(&q, &index.cutoff, index.last_seq)
                    .unwrap();
                let mut cursor = index.cursor(&q).unwrap();
                let actual = cursor
                    .read(0, 2048)
                    .unwrap()
                    .iter()
                    .map(|e| e.value().unwrap())
                    .collect::<Vec<_>>();
                assert_eq!(actual, expected, "kind={kind:?} bound={bound}");
            }
        }
        drop(index);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn integer_timestamp_filters_preserve_exact_lexical_bounds() {
        let root =
            std::env::temp_dir().join(format!("trace-integer-clock-{}", crate::next_generation()));
        let mut store = crate::storage::Store::create(&root).unwrap();
        store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        let stamps = [
            "2026-10-18T12:00:00.000Z",
            "2026-10-18T12:00:00.000123Z",
            "2026-10-18T12:00:00.123+03:00",
            "2026-10-18T12:00:00.123+00:00",
            "2026-10-18T12:00:00Z",
            "2026-10-18T12:00:00.999Z",
            "unparsed-legacy-stamp",
        ];
        for (n, ts) in stamps.iter().enumerate() {
            store.import_journal(serde_json::json!({"seq":n+1,"ts":ts,"kind":"clock/event","elements":["E"],"payload":{"n":n}}),"fixture",false,"E").unwrap();
        }
        store.finish_migration().unwrap();
        let cutoff = "2026-10-15T00:00:00.000Z";
        let mut index = JournalIndex::with_hot_window(&root, cutoff.into()).unwrap();
        for lower in [
            None,
            Some(""),
            Some("2026"),
            Some("2026-10-18T12:00:00.000+00:00"),
            Some("2026-10-18T12:00:00.123Z"),
            Some("2026-10-18T12:00:00.999999Z"),
        ] {
            for upper in [
                None,
                Some(""),
                Some("2026-10-18T12:00:00.123+03:00"),
                Some("2026-10-18T12:00:00.123Z"),
                Some("2026-10-18T12:00:00.999Z"),
            ] {
                let q = Query {
                    hot: true,
                    kinds: Some(vec!["clock/event".into()]),
                    since_ts: lower.map(str::to_owned),
                    until_ts: upper.map(str::to_owned),
                    ..Default::default()
                };
                let expected = store.journal_values(&q, cutoff, index.last_seq).unwrap();
                let mut cursor = index.cursor(&q).unwrap();
                assert_eq!(
                    cursor.read_values(0, cursor.len()).unwrap(),
                    expected,
                    "lower={lower:?}, upper={upper:?}"
                );
            }
        }
        drop(index);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn normalized_cursor_pins_integer_membership_and_decodes_random_pages() {
        let root = std::env::temp_dir().join(format!(
            "normalized-cursor-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut store = crate::storage::Store::create(&root).unwrap();
        store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        store.finish_migration().unwrap();
        for n in 1..=3 {
            store.append_journal(serde_json::json!({"ts":crate::storage::Store::now(),"kind":"test/cursor","elements":["E"],"payload":{"ordinal":n,"text":"x".repeat(10000)}}),"E").unwrap();
        }
        let mut index = JournalIndex::open(&root).unwrap();
        let mut cursor = index.cursor(&Query::default()).unwrap();
        assert_eq!(cursor.len(), 3);
        assert!(cursor.legacy.is_empty());
        store.append_journal(serde_json::json!({"ts":crate::storage::Store::now(),"kind":"test/cursor","elements":["E"],"payload":{"ordinal":4}}),"E").unwrap();
        let replacement = store.compact(&serde_json::json!({"ordinal":999})).unwrap();
        store.conn.execute("UPDATE payloads SET inline=? WHERE event=(SELECT id FROM events WHERE stream=0 AND seq=2)",[replacement]).unwrap();
        assert_eq!(cursor.sequences().unwrap(), vec![1, 2, 3]);
        assert_eq!(
            cursor.read(1, 2).unwrap()[0].value().unwrap()["payload"]["ordinal"],
            2
        );
        assert_eq!(cursor.read(0, 1).unwrap()[0].seq, 1);
        assert_eq!(cursor.last_sequence().unwrap(), Some(3));
        cursor.retain_kinds(&["test/cursor".into()]).unwrap();
        assert_eq!(cursor.sequences().unwrap(), vec![1, 2, 3]);
        assert!(cursor.read(10, 20).unwrap().is_empty());
        assert!(cursor.read(0, 2049).is_err());
        cursor.retain_kinds(&["other/kind".into()]).unwrap();
        assert!(cursor.is_empty());
        assert_eq!(cursor.last_sequence().unwrap(), None);
        cursor.retain_kinds(&[]).unwrap();
        // A second live cursor gets its own snapshot without replacing the pooled reader.
        let mut concurrent = index.cursor(&Query::default()).unwrap();
        assert_eq!(concurrent.len(), 4);
        assert!(concurrent.pool.is_none());
        assert!(index.read_pool.lock().unwrap().idle.is_none());
        drop(cursor);
        {
            let pool = index.read_pool.lock().unwrap();
            assert!(pool.primary);
            assert!(pool.idle.as_ref().unwrap().conn.is_autocommit());
            assert_eq!(
                pool.idle
                    .as_ref()
                    .unwrap()
                    .conn
                    .pragma_query_value(None, "mmap_size", |r| r.get::<_, i64>(0))
                    .unwrap(),
                0
            );
        }
        let mut reused = index.cursor(&Query::default()).unwrap();
        assert!(reused.pool.is_some());
        assert_eq!(reused.len(), 4);
        assert_eq!(
            reused.read(1, 2).unwrap()[0].value().unwrap()["payload"]["ordinal"],
            999
        );
        store.append_journal(serde_json::json!({"ts":crate::storage::Store::now(),"kind":"test/cursor","elements":["E"],"payload":{"ordinal":5}}),"E").unwrap();
        assert_eq!(concurrent.read(3, 4).unwrap()[0].seq, 4);
        assert_eq!(reused.len(), 4);
        drop(concurrent);
        assert!(index.read_pool.lock().unwrap().idle.is_none());
        drop(reused);
        let next = index.cursor(&Query::default()).unwrap();
        assert_eq!(next.len(), 5);
        drop(next);
        drop(index);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    use serde_json::json;
    #[test]
    fn snapshots_preserve_archive_concatenation_and_timestamp_page_order() {
        let root = std::env::temp_dir().join(format!("native-stream-{}", crate::next_generation()));
        std::fs::create_dir_all(root.join("runtime")).unwrap();
        let mut live = None;
        for (name, rows) in [
            ("journal_archive.db", vec![(1, "2026-02"), (9, "2026-01")]),
            (
                "events.db",
                vec![(10, "2026-04"), (11, "2026-03"), (12, "2026-04")],
            ),
        ] {
            let db = Connection::open(root.join("runtime").join(name)).unwrap();
            db.execute_batch("PRAGMA journal_mode=WAL; CREATE TABLE journal_events(seq INTEGER PRIMARY KEY,ts TEXT,data TEXT)").unwrap();
            for (seq, ts) in rows {
                db.execute(
                    "INSERT INTO journal_events VALUES(?,?,?)",
                    rusqlite::params![
                        seq,
                        ts,
                        json!({"seq":seq,"ts":ts,"kind":"sample","payload":{}}).to_string()
                    ],
                )
                .unwrap();
            }
            if name == "events.db" {
                live = Some(db);
            }
        }
        let mut stream = Stream::open(
            &root,
            Query {
                since_ts: Some(String::new()),
                archive: true,
                ..Default::default()
            },
        )
        .unwrap();
        live.unwrap()
            .execute(
                "INSERT INTO journal_events VALUES(20,'2026-05',?)",
                [json!({"seq":20,"ts":"2026-05","kind":"sample","payload":{}}).to_string()],
            )
            .unwrap();
        let mut seen = Vec::new();
        loop {
            let page = stream.read(2).unwrap();
            if page.is_empty() {
                break;
            }
            seen.extend(page.iter().map(|e| e.seq));
        }
        assert_eq!(seen, vec![9, 1, 11, 10, 12]);
        assert_eq!(stream.last_seq, 12);
        assert!(stream.read(2049).is_err());
        assert!(
            Stream::open(
                &root,
                Query {
                    hot: true,
                    ..Default::default()
                }
            )
            .is_err()
        );
        drop(stream);
        // A newly appended old spill must not hide matching archived rows.
        let db = Connection::open(root.join("runtime/events.db")).unwrap();
        db.execute(
            "INSERT INTO journal_events VALUES(21,'1900',?)",
            [json!({"seq":21,"ts":"1900","kind":"sample","payload":{}}).to_string()],
        )
        .unwrap();
        let query = Query {
            archive: true,
            since_ts: Some("2026-02".into()),
            ..Default::default()
        };
        let mut stream = Stream::open(&root, query.clone()).unwrap();
        let seen: Vec<_> = stream.read(2048).unwrap().iter().map(|e| e.seq).collect();
        assert_eq!(seen, vec![1, 11, 10, 12, 20]);
        let mut index = JournalIndex::open_at(&root, "2026-01".into()).unwrap();
        assert_eq!(
            index
                .query(&query)
                .unwrap()
                .iter()
                .map(|e| e.seq)
                .collect::<Vec<_>>(),
            seen
        );
        drop(stream);
        drop(db);
        std::fs::remove_dir_all(root).unwrap();
    }
}
