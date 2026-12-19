//! Preserve search-only domain history without inventing missing observations.
use super::*;
use std::time::Instant;

#[derive(Default, Clone, Debug, Serialize, Deserialize)]
pub struct Report {
    pub scanned: u64,
    pub imported: u64,
    pub verified: u64,
    pub identical_duplicates: u64,
    pub covered_by_journal: u64,
    pub telemetry: u64,
    pub beyond_capture: u64,
    pub seconds: f64,
    pub complete: bool,
}

type SearchRow = (i64, i64, i64, Option<i64>, Option<Vec<u8>>, Option<Vec<u8>>);

impl Store {
    pub fn legacy_search_event(&mut self, seq: i64) -> Result<Value> {
        let (ms, ts, kind, agent, inline, blob): SearchRow = self
            .conn
            .cached_query_row(
                "SELECT ts_ms,ts_id,kind,agent,inline,blob FROM legacy_search_records WHERE seq=?",
                [seq],
                |r| {
                    Ok((
                        r.get(0)?,
                        r.get(1)?,
                        r.get(2)?,
                        r.get(3)?,
                        r.get(4)?,
                        r.get(5)?,
                    ))
                },
            )
            .map_err(err)?;
        let elements=self.conn.prepare_cached("SELECT e.name FROM legacy_search_subjects s JOIN elements e ON e.id=s.element WHERE s.seq=? ORDER BY s.ordinal").map_err(err)?.query_map([seq],|r|r.get::<_,String>(0)).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
        let bytes = self.read_content(inline, blob)?;
        Ok(
            json!({"seq":seq,"ts":self.timestamp_text(ms,ts)?,"kind":self.text("kinds",kind)?,"agent":agent.map(|id|self.text("agents",id)).transpose()?,"elements":elements,"payload":self.expand(&bytes)?}),
        )
    }

    /// Read the immutable FTS capture in bounded transactions. The cutoff is
    /// the captured journal watermark; a later FTS backup cannot add future data.
    pub fn import_legacy_search(
        &mut self,
        path: &Path,
        cutoff: i64,
        limit: Option<u64>,
    ) -> Result<Report> {
        let source =
            Connection::open_with_flags(path, OpenFlags::SQLITE_OPEN_READ_ONLY).map_err(err)?;
        super::configure_wal_safety(&source)?;
        let mut report: Report = self
            .conn
            .cached_query_row(
                "SELECT value FROM store_meta WHERE key='legacy_fts_report'",
                [],
                |r| r.get::<_, String>(0),
            )
            .optional()
            .map_err(err)?
            .map(|s| serde_json::from_str(&s).map_err(err))
            .transpose()?
            .unwrap_or_default();
        let source_max: i64 = source
            .cached_query_row("SELECT COALESCE(MAX(rowid),0) FROM events", [], |r| {
                r.get(0)
            })
            .map_err(err)?;
        let fingerprint = format!("{}:{source_max}", path.metadata().map_err(err)?.len());
        let previous_source = self
            .conn
            .cached_query_row(
                "SELECT value FROM store_meta WHERE key='legacy_fts_source'",
                [],
                |r| r.get::<_, String>(0),
            )
            .optional()
            .map_err(err)?;
        if previous_source.is_some_and(|old| old != fingerprint) {
            return Err("legacy FTS capture changed during resume".into());
        }
        let mut after = self
            .conn
            .cached_query_row(
                "SELECT last_row FROM migration_progress WHERE source='legacy_fts'",
                [],
                |r| r.get::<_, i64>(0),
            )
            .optional()
            .map_err(err)?
            .unwrap_or(0);
        let previous_cutoff = self
            .conn
            .cached_query_row(
                "SELECT CAST(value AS INTEGER) FROM store_meta WHERE key='legacy_fts_cutoff'",
                [],
                |r| r.get::<_, i64>(0),
            )
            .optional()
            .map_err(err)?;
        if previous_cutoff.is_some_and(|old| old != cutoff) {
            return Err("legacy FTS resume cutoff differs".into());
        }
        if report.complete {
            return Ok(report);
        }
        let mut stored: u64 = self
            .conn
            .cached_query_row("SELECT COUNT(*) FROM legacy_search_records", [], |r| {
                r.get(0)
            })
            .map_err(err)?;
        let started = Instant::now();
        let prior_seconds = report.seconds;
        let mut processed = 0;
        loop {
            let rows=source.prepare_cached("SELECT rowid,seq,ts,kind,agent,elements,payload_text FROM events WHERE rowid>? ORDER BY rowid LIMIT 1000").map_err(err)?.query_map([after],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,i64>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?,r.get::<_,Option<String>>(4)?,r.get::<_,Option<String>>(5)?,r.get::<_,Option<String>>(6)?))).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
            self.begin()?;
            let result = (|| -> Result<()> {
                if rows.is_empty() {
                    report.complete = true;
                }
                for (row, seq, ts, kind, agent, subjects, payload) in rows {
                    after = row;
                    report.scanned += 1;
                    processed += 1;
                    if seq <= 0 {
                        return Err("legacy FTS sequence must be positive".into());
                    }
                    if seq > cutoff {
                        report.beyond_capture += 1;
                    } else if self.classify(&kind)?.1.class == Class::Telemetry {
                        report.telemetry += 1;
                    } else if self
                        .conn
                        .cached_query_row(
                            "SELECT EXISTS(SELECT 1 FROM events WHERE stream=0 AND seq=?)",
                            [seq],
                            |r| r.get::<_, bool>(0),
                        )
                        .map_err(err)?
                    {
                        report.covered_by_journal += 1;
                    } else {
                        let payload = payload.as_deref().filter(|s| !s.is_empty()).unwrap_or("{}");
                        // Do not silently discard malformed search text. Such an
                        // input needs an explicit receiving retention decision.
                        let payload: Value = serde_json::from_str(payload)
                            .map_err(|e| format!("legacy FTS row {row} payload: {e}"))?;
                        let elements: Vec<_> = subjects
                            .as_deref()
                            .unwrap_or("")
                            .split(',')
                            .filter(|e| !e.is_empty())
                            .collect();
                        let mut value = json!({"seq":seq,"ts":ts,"kind":kind,"agent":agent.filter(|s|!s.is_empty()),"elements":elements,"payload":payload});
                        self.sanitize(&mut value);
                        let digest =
                            Sha256::digest(serde_json::to_vec(&value).map_err(err)?).to_vec();
                        let held = self
                            .conn
                            .cached_query_row(
                                "SELECT hash FROM legacy_search_records WHERE seq=?",
                                [seq],
                                |r| r.get::<_, Vec<u8>>(0),
                            )
                            .optional()
                            .map_err(err)?;
                        if let Some(held) = held {
                            if held != digest || self.legacy_search_event(seq)? != value {
                                return Err(format!(
                                    "conflicting legacy FTS records for sequence {seq}"
                                ));
                            }
                            report.identical_duplicates += 1;
                        } else {
                            let ts =
                                self.timestamp(value["ts"].as_str().ok_or("missing timestamp")?)?;
                            let kind = self
                                .classify(value["kind"].as_str().ok_or("missing kind")?)?
                                .0;
                            let agent = value["agent"]
                                .as_str()
                                .map(|s| self.intern("agents", s))
                                .transpose()?;
                            let encoded = self.compact(&value["payload"])?;
                            let (inline, blob) = self.store_content(encoded)?;
                            self.conn
                                .cached_execute(
                                    "INSERT INTO legacy_search_records VALUES(?,?,?,?,?,?,?,?)",
                                    params![
                                        seq,
                                        epoch(value["ts"].as_str().unwrap()),
                                        ts,
                                        kind,
                                        agent,
                                        inline,
                                        blob,
                                        digest
                                    ],
                                )
                                .map_err(err)?;
                            for (ordinal, element) in
                                value["elements"].as_array().unwrap().iter().enumerate()
                            {
                                let element = self.intern(
                                    "elements",
                                    element.as_str().ok_or("invalid subject")?,
                                )?;
                                self.conn
                                    .cached_execute(
                                        "INSERT INTO legacy_search_subjects VALUES(?,?,?)",
                                        params![seq, ordinal as i64, element],
                                    )
                                    .map_err(err)?;
                            }
                            let subjects = value["elements"]
                                .as_array()
                                .unwrap()
                                .iter()
                                .map(|v| v.as_str().unwrap())
                                .collect::<Vec<_>>()
                                .join(",");
                            self.conn.cached_execute("INSERT INTO domain_fts(rowid,kind,agent,elements,payload_text) VALUES(?,?,?,?,?)",params![-seq,value["kind"].as_str(),value["agent"].as_str().unwrap_or(""),subjects,value["payload"].to_string()]).map_err(err)?;
                            if self.legacy_search_event(seq)? != value {
                                return Err(format!(
                                    "legacy search reconstruction differs at {seq}"
                                ));
                            }
                            stored += 1;
                            report.imported += 1;
                        }
                        report.verified += 1;
                    }
                    if limit.is_some_and(|n| processed >= n) {
                        break;
                    }
                }
                report.seconds = prior_seconds + started.elapsed().as_secs_f64();
                self.conn
                    .cached_execute(
                        "INSERT OR REPLACE INTO migration_progress VALUES('legacy_fts',?,?,?)",
                        params![after, report.scanned, report.complete],
                    )
                    .map_err(err)?;
                for (key, value) in [
                    (
                        "legacy_fts_report",
                        serde_json::to_string(&report).map_err(err)?,
                    ),
                    ("legacy_search_count", stored.to_string()),
                    ("legacy_fts_cutoff", cutoff.to_string()),
                    ("legacy_fts_source", fingerprint.clone()),
                ] {
                    self.conn
                        .cached_execute(
                            "INSERT OR REPLACE INTO store_meta VALUES(?,?)",
                            params![key, value],
                        )
                        .map_err(err)?;
                }
                Ok(())
            })();
            if let Err(e) = result {
                self.rollback();
                return Err(e);
            }
            if let Err(e) = self.commit() {
                self.rollback();
                return Err(e);
            }
            if report.complete || limit.is_some_and(|n| processed >= n) {
                break;
            }
        }
        Ok(report)
    }
    pub(super) fn has_search_history(&self) -> Result<bool> {
        Ok(self
            .conn
            .cached_query_row(
                "SELECT CAST(value AS INTEGER)>0 FROM store_meta WHERE key='legacy_search_count'",
                [],
                |r| r.get::<_, bool>(0),
            )
            .optional()
            .map_err(err)?
            .unwrap_or(false))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fixture() -> (PathBuf, Store, Connection) {
        let root =
            std::env::temp_dir().join(format!("trace-search-history-{}", crate::next_generation()));
        let mut store = Store::create(&root).unwrap();
        store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        store.classifications.insert(
            "agent/heartbeat".into(),
            Kind {
                class: Class::Telemetry,
                family: Family::Heartbeat,
            },
        );
        store.import_journal(json!({"seq":10,"ts":"2026-10-18T00:00:00.000Z","kind":"history/captured","elements":["E"],"payload":{"text":"captured"}}),"fixture",false,"E").unwrap();
        store.finish_migration().unwrap();
        let source = Connection::open(root.join("legacy.sqlite")).unwrap();
        source.execute_batch("CREATE VIRTUAL TABLE events USING fts5(seq UNINDEXED,ts UNINDEXED,kind,agent,elements,payload_text)").unwrap();
        (root, store, source)
    }
    fn insert(source: &Connection, seq: i64, kind: &str, payload: Value) {
        source.execute("INSERT INTO events(seq,ts,kind,agent,elements,payload_text)VALUES(?,'2026-10-17T23:00:00.123456+03:00',?,'','E,E,,OLD',?)",params![seq,kind,payload.to_string()]).unwrap();
    }
    #[test]
    fn search_remnants_roundtrip_resume_deduplicate_and_do_not_become_observations() {
        let (root, mut store, source) = fixture();
        insert(&source, 10, "history/captured", json!({"text":"covered"}));
        let payload = json!({"text":"historical searchable","account":"person@example.test","unicode":"\u{41f}\u{440}"});
        insert(&source, 2, "history/old", payload.clone());
        insert(&source, 2, "history/old", payload);
        insert(&source, 3, "agent/heartbeat", json!({"text":"telemetry"}));
        insert(&source, 11, "history/future", json!({"text":"future"}));
        insert(
            &source,
            4,
            "history/old",
            json!({"text":"historical large","numbers":(0..20000).collect::<Vec<i64>>()}),
        );
        let first = store
            .import_legacy_search(&root.join("legacy.sqlite"), 10, Some(2))
            .unwrap();
        assert!(!first.complete);
        assert_eq!(first.imported, 1);
        let final_report = store
            .import_legacy_search(&root.join("legacy.sqlite"), 10, None)
            .unwrap();
        assert!(final_report.complete);
        assert_eq!(
            (
                final_report.scanned,
                final_report.imported,
                final_report.verified,
                final_report.identical_duplicates,
                final_report.covered_by_journal,
                final_report.telemetry,
                final_report.beyond_capture
            ),
            (6, 2, 3, 1, 1, 1, 1)
        );
        assert_eq!(
            store
                .import_legacy_search(&root.join("legacy.sqlite"), 10, None)
                .unwrap()
                .scanned,
            6
        );
        let old = store.legacy_search_event(2).unwrap();
        assert_eq!(old["ts"], "2026-10-17T23:00:00.123456+03:00");
        assert_eq!(old["agent"], Value::Null);
        assert_eq!(old["elements"], json!(["E", "E", "OLD"]));
        assert!(!old["payload"]["account"].as_str().unwrap().contains('@'));
        assert_eq!(store.search("historical", 20).unwrap().len(), 2);
        assert_eq!(store.search("future", 20).unwrap().len(), 0);
        assert_eq!(store.search("telemetry", 20).unwrap().len(), 0);
        assert_eq!(
            store
                .search("", 20)
                .unwrap()
                .iter()
                .map(|r| r["seq"].as_i64().unwrap())
                .collect::<Vec<_>>(),
            vec![10, 4, 2]
        );
        assert_eq!(
            store
                .subject_sequences(&["E".into(), "OLD".into()])
                .unwrap(),
            vec![2, 4, 10]
        );
        assert_eq!(
            store
                .conn
                .query_row("SELECT COUNT(*) FROM events", [], |r| r.get::<_, i64>(0))
                .unwrap(),
            1
        );
        assert_eq!(
            store
                .conn
                .query_row(
                    "SELECT COUNT(*) FROM legacy_search_records WHERE blob IS NOT NULL",
                    [],
                    |r| r.get::<_, i64>(0)
                )
                .unwrap(),
            1
        );
        assert!(
            store
                .import_legacy_search(&root.join("legacy.sqlite"), 11, None)
                .unwrap_err()
                .contains("cutoff")
        );
        insert(&source, 5, "history/new", json!({}));
        assert!(
            store
                .import_legacy_search(&root.join("legacy.sqlite"), 10, None)
                .unwrap_err()
                .contains("capture changed")
        );
        drop(source);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn conflicting_duplicate_rolls_back_and_keeps_the_last_verified_checkpoint() {
        let (root, mut store, source) = fixture();
        insert(&source, 2, "history/old", json!({"value":1}));
        insert(&source, 2, "history/old", json!({"value":2}));
        store
            .import_legacy_search(&root.join("legacy.sqlite"), 10, Some(1))
            .unwrap();
        assert!(
            store
                .import_legacy_search(&root.join("legacy.sqlite"), 10, None)
                .unwrap_err()
                .contains("conflicting")
        );
        assert_eq!(store.legacy_search_event(2).unwrap()["payload"]["value"], 1);
        assert_eq!(
            store
                .conn
                .query_row(
                    "SELECT last_row FROM migration_progress WHERE source='legacy_fts'",
                    [],
                    |r| r.get::<_, i64>(0)
                )
                .unwrap(),
            1
        );
        drop(source);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
}
