//! Resumable migration. Source connections are strictly read-only.
use super::*;
use std::time::Instant;

// Inputs are immutable captured SQLite backups, opened strictly read-only.
// Page boundary metadata is small even for millions of sparse row ids.
fn input_ranges(
    db: &Connection,
    table: &str,
    key: &str,
    after: i64,
    page_rows: usize,
    limit: Option<u64>,
) -> Result<Vec<(i64, i64)>> {
    let mut stmt = db
        .prepare_cached(&format!(
            "SELECT {key} FROM {table} WHERE {key}>? ORDER BY {key}"
        ))
        .map_err(err)?;
    let mut ranges = Vec::new();
    let mut first = None;
    let mut last = 0;
    let mut size = 0;
    for row in stmt
        .query_map([after], |r| r.get::<_, i64>(0))
        .map_err(err)?
        .take(limit.unwrap_or(u64::MAX).min(usize::MAX as u64) as usize)
    {
        let row = row.map_err(err)?;
        first.get_or_insert(row);
        last = row;
        size += 1;
        if size == page_rows {
            ranges.push((first.take().unwrap(), last));
            size = 0;
        }
    }
    if let Some(first) = first {
        ranges.push((first, last));
    }
    Ok(ranges)
}

fn input_readers(path: &Path, count: usize) -> Result<Vec<Connection>> {
    (0..count).map(|_| {
        let db=Connection::open_with_flags(path,OpenFlags::SQLITE_OPEN_READ_ONLY|OpenFlags::SQLITE_OPEN_NO_MUTEX).map_err(err)?;
        db.execute_batch("PRAGMA query_only=ON;PRAGMA cache_size=-256;BEGIN;SELECT count(*) FROM sqlite_master").map_err(err)?;
        Ok(db)
    }).collect()
}

fn read_input_page(
    db: &Connection,
    table: &str,
    stream: i64,
    columns: &[String],
    first: i64,
    last: i64,
) -> Result<Vec<(i64, Value)>> {
    let sql = if stream == 0 {
        format!("SELECT seq,data FROM {table} WHERE seq>=? AND seq<=? ORDER BY seq")
    } else {
        format!("SELECT rowid,* FROM {table} WHERE rowid>=? AND rowid<=? ORDER BY rowid")
    };
    let mut stmt = db.prepare_cached(&sql).map_err(err)?;
    let mut rows = stmt.query(params![first, last]).map_err(err)?;
    let mut values = Vec::new();
    while let Some(row) = rows.next().map_err(err)? {
        let original = if stream == 0 {
            let raw: String = row.get(1).map_err(err)?;
            serde_json::from_str(&raw).map_err(err)?
        } else {
            let mut obj = serde_json::Map::new();
            for (i, key) in columns.iter().enumerate() {
                let value = match row.get_ref(i + 1).map_err(err)? {
                    rusqlite::types::ValueRef::Null | rusqlite::types::ValueRef::Blob(_) => {
                        Value::Null
                    }
                    rusqlite::types::ValueRef::Integer(n) => json!(n),
                    rusqlite::types::ValueRef::Real(n) => json!(n),
                    rusqlite::types::ValueRef::Text(s) => json!(String::from_utf8_lossy(s)),
                };
                obj.insert(key.clone(), value);
            }
            Value::Object(obj)
        };
        values.push((row.get(0).map_err(err)?, original));
    }
    Ok(values)
}

#[derive(Default, Serialize)]
pub struct Report {
    pub imported: u64,
    pub verified: u64,
    pub redacted: u64,
    pub seconds: f64,
    pub compaction_seconds: f64,
    pub complete: bool,
    pub total_events: u64,
    pub total_source_rows: u64,
    pub files: Vec<Value>,
    pub presence_upgraded: u64,
    pub legacy_search: Option<search_history::Report>,
    pub scanned: u64,
    pub dropped: Vec<Value>,
    pub retention_at_ms: Option<i64>,
    pub operator_signals: Value,
    pub content: Option<content_migration::Report>,
}
pub fn migrate(
    input: &Path,
    output: &Path,
    kinds: HashMap<String, Kind>,
    producers: HashMap<String, String>,
    limit: Option<u64>,
    retention_at_ms: Option<i64>,
) -> Result<Report> {
    if limit == Some(0) {
        return Err(
            "migration row limit must be positive; zero must not mark unprocessed sources complete"
                .into(),
        );
    }
    super::migration_safety::prepare(input, output)?;
    let start = Instant::now();
    let mut store = Store::create(output)?;
    store.migration_retention(retention_at_ms)?;
    store.classifications = kinds;
    for name in store.classifications.keys().cloned().collect::<Vec<_>>() {
        store.classify(&name)?;
    }
    store
        .conn
        .cached_execute(
            "INSERT OR REPLACE INTO store_meta VALUES('migration_complete','0')",
            [],
        )
        .map_err(err)?;
    let mut report = Report {
        retention_at_ms,
        ..Report::default()
    };
    let mut model = se_model_index::ModelIndex::open(input, se_model_index::Schema::default())?;
    model.refresh()?;
    let mut edges = Vec::new();
    let mut known = std::collections::HashSet::new();
    for r in model.records() {
        if let Some(id) = r.index_fields.get("id").and_then(|v| v.text()) {
            known.insert(id.to_owned());
            if let Some(parent) = r.index_fields.get("parent").and_then(|v| v.text()) {
                edges.push((parent.to_owned(), id.to_owned()));
            }
        }
    }
    let parents: std::collections::HashSet<_> = edges.iter().map(|(a, _)| a.clone()).collect();
    let leaves: std::collections::HashSet<_> = known.difference(&parents).cloned().collect();
    let producer_policy = serde_json::to_value(&producers).map_err(err)?;
    let old: Option<String> = store
        .conn
        .query_row(
            "SELECT CAST(value AS TEXT) FROM store_meta WHERE key='migration_producers'",
            [],
            |r| r.get(0),
        )
        .optional()
        .map_err(err)?;
    if let Some(old) = old
        && serde_json::from_str::<Value>(&old).map_err(err)? != producer_policy
    {
        return Err("resume requires the identical producer ownership map".into());
    }
    store.begin()?;
    store
        .conn
        .execute(
            "INSERT OR REPLACE INTO store_meta VALUES('migration_producers',?)",
            [producer_policy.to_string()],
        )
        .map_err(err)?;
    for (kind, owner) in &producers {
        if !known.contains(owner) {
            return Err(format!(
                "producer {kind} refers to an element absent from captured model: {owner}"
            ));
        }
        let element = store.intern("elements", owner)?;
        store
            .conn
            .execute(
                "INSERT OR REPLACE INTO kind_producers VALUES(?,?)",
                params![kind, element],
            )
            .map_err(err)?;
    }
    for leaf in &leaves {
        store.intern("elements", leaf)?;
    }
    store.hierarchy(&edges)?;
    for id in &known {
        let eid = store.intern("elements", id)?;
        store
            .conn
            .cached_execute(
                "INSERT OR REPLACE INTO model_elements VALUES(?,?)",
                params![eid, leaves.contains(id)],
            )
            .map_err(err)?;
    }
    store.commit()?;

    for (file, table, stream, archived) in [
        ("events.db", "journal_events", 0, false),
        ("journal_archive.db", "journal_events", 0, true),
        ("events.db", "op_events", 1, true),
        ("op_events.db", "op_events", 1, false),
        ("events_archive.db", "op_events", 1, true),
    ] {
        let path = input.join("runtime").join(file);
        if !path.exists() {
            continue;
        }
        let source = format!("{file}:{table}");
        let db =
            Connection::open_with_flags(&path, OpenFlags::SQLITE_OPEN_READ_ONLY).map_err(err)?;
        let exists: i64 = db
            .cached_query_row(
                "SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?",
                [table],
                |r| r.get(0),
            )
            .map_err(err)?;
        if exists == 0 {
            continue;
        }
        let (mut last, mut count, complete) = store
            .conn
            .cached_query_row(
                "SELECT last_row,rows,complete FROM migration_progress WHERE source=?",
                [&source],
                |r| {
                    Ok((
                        r.get::<_, i64>(0)?,
                        r.get::<_, i64>(1)?,
                        r.get::<_, bool>(2)?,
                    ))
                },
            )
            .optional()
            .map_err(err)?
            .unwrap_or((i64::MIN, 0, false));
        if complete {
            continue;
        }
        let columns: Vec<String> = db
            .prepare_cached(&format!("PRAGMA table_info({table})"))
            .map_err(err)?
            .query_map([], |r| r.get(1))
            .map_err(err)?
            .collect::<rusqlite::Result<_>>()
            .map_err(err)?;
        let row_key = if stream == 0 { "seq" } else { "rowid" };
        let page_rows = crate::parallel::configured_rows("TRACESTORAGE_WRITE_BATCH_ROWS", 2048)?;
        let ranges = input_ranges(
            &db,
            table,
            row_key,
            last,
            page_rows,
            limit.map(|n| n.saturating_sub(report.scanned)),
        )?;
        let readers = input_readers(&path, crate::parallel::threads()?)?;
        crate::parallel::run_pages(
            readers,
            ranges.len(),
            |reader, page| {
                let (first, end) = ranges[page];
                read_input_page(reader, table, stream, &columns, first, end)
            },
            |rows| {
                store.begin()?;
                let result = (|| -> Result<()> {
                    for (seq, original) in rows {
                        let mut expected = original.clone();
                        if stream == 1
                            && let Some(p) = expected["payload"].as_str()
                            && let Ok(v) = serde_json::from_str(p)
                        {
                            expected["payload"] = v
                        }
                        store.sanitize(&mut expected);
                        last = seq;
                        count += 1;
                        report.scanned += 1;
                        if retention_at_ms.is_some_and(|at| {
                            super::migration_retention::expired(
                                &expected,
                                stream,
                                at,
                                &store.classifications,
                            )
                        }) {
                            store.discard_raw(
                                &expected,
                                &source,
                                stream,
                                seq,
                                producers
                                    .get(
                                        expected[if stream == 0 { "kind" } else { "event" }]
                                            .as_str()
                                            .unwrap_or(""),
                                    )
                                    .map(String::as_str),
                                archived,
                            )?;
                            continue;
                        }
                        let id = if stream == 0 {
                            let own = producers
                                .get(expected["kind"].as_str().unwrap_or(""))
                                .map(String::as_str);
                            store.import_journal_owner(expected.clone(), &source, archived, own)?
                        } else {
                            store.import_operation_row(original, &source, archived, seq)?
                        };
                        let actual = if stream == 0 {
                            store.journal_event(id)?
                        } else {
                            store.operation_event(id)?
                        };
                        if actual != expected {
                            std::fs::write(output.join("roundtrip-difference.json"),serde_json::to_vec_pretty(&json!({"source":source,"seq":seq,"expected":expected,"actual":actual})).map_err(err)?).map_err(err)?;
                            return Err(format!("roundtrip mismatch {source} seq={seq}"));
                        }
                        report.imported += 1;
                        report.verified += 1;
                        if limit.is_some_and(|n| report.scanned >= n) {
                            break;
                        }
                    }
                    store.conn.cached_execute("INSERT INTO migration_progress VALUES(?,?,?,0) ON CONFLICT(source) DO UPDATE SET last_row=excluded.last_row,rows=excluded.rows",params![source,last,count]).map_err(err)?;
                    Ok(())
                })();
                if let Err(e) = result {
                    store.rollback();
                    return Err(e);
                }
                store.commit()?;
                if count % 10000 == 0 {
                    eprintln!(
                        "{source}: {count} rows processed, {:.1}s",
                        start.elapsed().as_secs_f64()
                    )
                }
                Ok(())
            },
        )?;
        if limit.is_some_and(|n| report.scanned >= n) {
            report.seconds = start.elapsed().as_secs_f64();
            report.redacted = store.redacted;
            report.dropped = store.dropped_report()?;
            return Ok(report);
        }
        let head: i64 = db
            .query_row(
                &format!("SELECT COALESCE(MAX(seq),0) FROM {table}"),
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        if stream == 0 || !archived {
            let name = if stream == 0 { "journal" } else { "runtime" };
            store.conn.cached_execute("INSERT INTO allocators VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=MAX(value,excluded.value)",params![name,head]).map_err(err)?;
            store.conn.cached_execute("INSERT INTO store_meta VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=CAST(MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER)) AS TEXT)",params![format!("migration_{name}_head"),head.to_string()]).map_err(err)?;
        }
        store.conn.cached_execute("INSERT INTO migration_progress VALUES(?,?,?,1) ON CONFLICT(source) DO UPDATE SET complete=1",params![source,last,count]).map_err(err)?;
        report
            .files
            .push(json!({"source":source,"rows":count,"last_seq":last}));
    }
    let db = Connection::open_with_flags(
        input.join("runtime/events.db"),
        OpenFlags::SQLITE_OPEN_READ_ONLY,
    )
    .map_err(err)?;
    if let Ok(mut st) = db.prepare_cached("SELECT key,value FROM journal_meta") {
        for row in st
            .query_map([], |r| Ok((r.get::<_, String>(0)?, r.get::<_, String>(1)?)))
            .map_err(err)?
        {
            let (k, v) = row.map_err(err)?;
            store
                .conn
                .cached_execute(
                    "INSERT OR REPLACE INTO store_meta VALUES(?,?)",
                    params![format!("journal_meta:{k}"), v],
                )
                .map_err(err)?;
        }
    }
    store.conn.cached_execute("INSERT OR IGNORE INTO runtime_views SELECT id,seq FROM events WHERE stream=1 AND archived=0",[]).map_err(err)?;
    let current = store
        .conn
        .prepare_cached("SELECT v.event,v.seq FROM runtime_views v JOIN events e ON e.id=v.event WHERE e.stream=1")
        .map_err(err)?
        .query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)))
        .map_err(err)?
        .collect::<rusqlite::Result<Vec<_>>>()
        .map_err(err)?;
    store.begin()?;
    for (id, seq) in current {
        let v = store.operation_event(id)?;
        store.runtime_view(id, Some(seq), &v)?;
    }
    store.commit()?;
    store.rebuild_runtime_aggregates()?;
    store.normalize_versions()?;
    store.compact_payloads()?;
    report.presence_upgraded = store.upgrade_presence()?;
    let fts = input.join("journal/fts.sqlite");
    if fts.metadata().is_ok_and(|m| m.len() > 0) {
        let cutoff: i64 = store
            .conn
            .cached_query_row(
                "SELECT COALESCE(MAX(seq),0) FROM events WHERE stream=0",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        report.legacy_search = Some(store.import_legacy_search(&fts, cutoff, None)?);
    }
    store
        .conn
        .execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")
        .map_err(err)?;
    store.compress_payloads()?;
    // Compression shrinks cells inside still-live pages. A zero freelist does
    // not imply dense btrees: the real capture left 765 MB of payload-page
    // slack with no whole free pages. Offline staging must compact both.
    let compaction = Instant::now();
    store.vacuum()?;
    report.compaction_seconds = compaction.elapsed().as_secs_f64();
    store.finish_migration()?;
    if input.join("journal/blobs").is_dir() || input.join("journal/assets").is_dir() {
        report.content = Some(content_migration::migrate(input, output, None)?);
    }
    report.complete = true;
    report.total_events = store
        .conn
        .cached_query_row("SELECT COUNT(*) FROM events", [], |r| r.get(0))
        .map_err(err)?;
    report.files=store.conn.prepare_cached("SELECT source,last_row,rows FROM migration_progress WHERE source LIKE '%.db:%' ORDER BY source").map_err(err)?.query_map([],|r|Ok(json!({"source":r.get::<_,String>(0)?,"last_row":r.get::<_,i64>(1)?,"rows":r.get::<_,u64>(2)?}))).map_err(err)?.collect::<rusqlite::Result<_>>().map_err(err)?;
    report.total_source_rows = report.files.iter().filter_map(|v| v["rows"].as_u64()).sum();
    report.seconds = start.elapsed().as_secs_f64();
    report.redacted = store.redacted;
    report.dropped = store.dropped_report()?;
    report.operator_signals = store.operator_signals(0, 2000)?;
    Ok(report)
}

impl Store {
    /// Migrate existing legacy Python SQLite stores (`runtime/events.db` and
    /// `runtime/op_events.db`) into this canonical `runtime/tracestorage/events.sqlite`
    /// store so Python workers and Rust `se-server` share one unified store without
    /// split-brain. Legacy databases are opened strictly read-only.
    ///
    /// @implements COM-3117
    /// @implements COM-3117.unify_trace_event_store
    pub fn migrate_legacy_stores(&mut self, root: &Path) -> Result<(u64, u64)> {
        let mut journal_count = 0u64;
        let mut op_count = 0u64;
        let mut max_journal_seq = 0i64;
        let mut max_op_seq = 0i64;

        let sources = [
            ("events.db", "journal_events", 0i64),
            ("op_events.db", "op_events", 1i64),
            ("events.db", "op_events", 1i64),
        ];

        for (file, table, stream) in sources {
            let path = resolve_native_runtime_dir(root).join(file);
            if !path.is_file() {
                continue;
            }
            let db = Connection::open_with_flags(&path, OpenFlags::SQLITE_OPEN_READ_ONLY)
                .map_err(err)?;
            let exists: i64 = db
                .cached_query_row(
                    "SELECT count(*) FROM sqlite_master WHERE type='table' AND name=?",
                    [table],
                    |r| r.get(0),
                )
                .map_err(err)?;
            if exists == 0 {
                continue;
            }
            let columns: Vec<String> = db
                .prepare_cached(&format!("PRAGMA table_info({table})"))
                .map_err(err)?
                .query_map([], |r| r.get(1))
                .map_err(err)?
                .collect::<rusqlite::Result<_>>()
                .map_err(err)?;
            let row_key = if stream == 0 { "seq" } else { "rowid" };
            let ranges = input_ranges(&db, table, row_key, i64::MIN, 512, None)?;
            let source_name = format!("{file}:{table}");
            for (first, last) in ranges {
                let rows = read_input_page(&db, table, stream, &columns, first, last)?;
                self.begin()?;
                let batch_res: Result<()> = (|| {
                    for (row_id, mut record) in rows {
                        if stream == 0 {
                            let seq = record["seq"].as_i64().unwrap_or(row_id);
                            if seq > max_journal_seq {
                                max_journal_seq = seq;
                            }
                            self.import_journal_owner(record, &source_name, false, None)?;
                            journal_count += 1;
                        } else {
                            let seq = record["seq"].as_i64().unwrap_or(row_id);
                            if record["seq"].is_null() {
                                record["seq"] = json!(seq);
                            }
                            if seq > max_op_seq {
                                max_op_seq = seq;
                            }
                            if let Some(eid) =
                                record["element_id"].as_str().filter(|s| !s.is_empty())
                            {
                                let elem_id = self.intern("elements", eid)?;
                                self.conn
                                    .cached_execute(
                                        "INSERT OR IGNORE INTO model_elements VALUES(?,1)",
                                        params![elem_id],
                                    )
                                    .map_err(err)?;
                            }
                            self.import_operation_row(record, &source_name, false, row_id)?;
                            op_count += 1;
                        }
                    }
                    Ok(())
                })();
                if let Err(e) = batch_res {
                    self.rollback();
                    return Err(e);
                }
                self.commit()?;
            }
        }

        if max_journal_seq > 0 || max_op_seq > 0 {
            self.begin()?;
            let res: Result<()> = (|| {
                if max_journal_seq > 0 {
                    self.conn
                        .cached_execute(
                            "INSERT INTO allocators VALUES('journal',?) ON CONFLICT(name) DO UPDATE SET value=MAX(value,excluded.value)",
                            params![max_journal_seq],
                        )
                        .map_err(err)?;
                }
                if max_op_seq > 0 {
                    self.conn
                        .cached_execute(
                            "INSERT INTO allocators VALUES('runtime',?) ON CONFLICT(name) DO UPDATE SET value=MAX(value,excluded.value)",
                            params![max_op_seq],
                        )
                        .map_err(err)?;
                }
                Ok(())
            })();
            if let Err(e) = res {
                self.rollback();
                return Err(e);
            }
            self.commit()?;
        }

        Ok((journal_count, op_count))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn sparse_input_pages_and_resume_limits_are_exact() {
        let root = std::env::temp_dir().join(format!(
            "migration-pages-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        std::fs::create_dir_all(&root).unwrap();
        let path = root.join("source.sqlite");
        let db = Connection::open(&path).unwrap();
        db.execute_batch("CREATE TABLE journal_events(seq INTEGER PRIMARY KEY,data TEXT NOT NULL);CREATE TABLE op_events(seq INTEGER,ts TEXT,payload TEXT)").unwrap();
        for seq in [2, 7, 100000000000i64, 100000000001] {
            db.execute(
                "INSERT INTO journal_events VALUES(?,?)",
                params![
                    seq,
                    json!({"seq":seq,"payload":{"text":"\u{434}\u{430}\u{43d}\u{43d}\u{44b}\u{435}","n":0.12345678901234567}})
                        .to_string()
                ],
            )
            .unwrap();
            db.execute(
                "INSERT INTO op_events VALUES(?,'2026-10-19T00:00:00Z','null')",
                [seq],
            )
            .unwrap();
        }
        let ranges = input_ranges(&db, "journal_events", "seq", 2, 2, Some(2)).unwrap();
        assert_eq!(ranges, vec![(7, 100000000000)]);
        for count in [1, 2, 4, 8] {
            let mut actual = Vec::new();
            crate::parallel::run_pages(
                input_readers(&path, count).unwrap(),
                ranges.len(),
                |db, page| {
                    read_input_page(db, "journal_events", 0, &[], ranges[page].0, ranges[page].1)
                },
                |page| {
                    actual.extend(page);
                    Ok(())
                },
            )
            .unwrap();
            assert_eq!(
                actual.iter().map(|v| v.0).collect::<Vec<_>>(),
                vec![7, 100000000000]
            );
            assert_eq!(
                actual[0].1["payload"]["text"],
                "\u{434}\u{430}\u{43d}\u{43d}\u{44b}\u{435}"
            );
        }
        let columns = vec!["seq".into(), "ts".into(), "payload".into()];
        let rows = read_input_page(&db, "op_events", 1, &columns, 2, 4).unwrap();
        assert_eq!(rows.len(), 3);
        assert_eq!(rows[0].1["payload"], "null");
        assert_eq!(rows[0].0, 2);
        assert_eq!(rows[0].1["seq"], 7);
        db.execute("UPDATE journal_events SET data='broken' WHERE seq=7", [])
            .unwrap();
        assert!(read_input_page(&db, "journal_events", 0, &[], 2, 7).is_err());
        drop(db);
        std::fs::remove_dir_all(root).unwrap();
    }
}
