//! Offline retention: discard raw telemetry before normalization, keep its aggregates.
use super::*;

/// A month is the existing storage policy's rolling 30 days. Invalid dates are
/// retained: an unparseable timestamp must never silently become an old record.
pub(super) fn expired(v: &Value, stream: i64, now: i64, kinds: &HashMap<String, Kind>) -> bool {
    let (kind, ob) = if stream == 0 {
        (v["kind"].as_str(), &v["observation"])
    } else {
        (v["event"].as_str(), v)
    };
    let domain = kind
        .and_then(|k| kinds.get(k))
        .is_none_or(|k| k.class == Class::Domain);
    if domain || ob["delivery"] == true {
        return false;
    }
    let Some(ts) = v["ts"]
        .as_str()
        .and_then(|s| DateTime::parse_from_rfc3339(s).ok())
    else {
        return false;
    };
    let age = now.saturating_sub(ts.timestamp_millis());
    match ob["level"]
        .as_str()
        .unwrap_or("info")
        .to_ascii_lowercase()
        .as_str()
    {
        "debug" => age > 7 * 86_400_000,
        "info" => age > 30 * 86_400_000,
        _ => false,
    }
}

impl Store {
    pub(super) fn migration_retention(&self, at: Option<i64>) -> Result<()> {
        self.conn.execute_batch("CREATE TABLE IF NOT EXISTS migration_drops(source TEXT,kind TEXT,level TEXT,rows INTEGER,first_row INTEGER,last_row INTEGER,PRIMARY KEY(source,kind,level)) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS migration_dropped_journal(seq INTEGER PRIMARY KEY,digest BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS retained_runtime_moments AS SELECT * FROM runtime_moments WHERE 0;
            CREATE UNIQUE INDEX IF NOT EXISTS retained_moment_key ON retained_runtime_moments(element,host,run_id,outcome,level,ts_ms,ts_id);").map_err(err)?;
        let policy = json!({"version":1,"at_ms":at,"debug_days":7,"info_days":30}).to_string();
        let previous: Option<String> = self
            .conn
            .query_row(
                "SELECT CAST(value AS TEXT) FROM store_meta WHERE key='migration_retention'",
                [],
                |r| r.get(0),
            )
            .optional()
            .map_err(err)?;
        if previous.as_ref().is_some_and(|p| p != &policy) {
            return Err("resume requires the identical retention policy and cutoff".into());
        }
        if previous.is_none() {
            let progressed: bool = self
                .conn
                .query_row(
                    "SELECT EXISTS(SELECT 1 FROM migration_progress WHERE rows>0)",
                    [],
                    |r| r.get(0),
                )
                .map_err(err)?;
            if progressed && at.is_some() {
                return Err("retention cannot be introduced into a partially migrated store; use a fresh output".into());
            }
            self.conn
                .execute(
                    "INSERT INTO store_meta VALUES('migration_retention',?)",
                    [policy],
                )
                .map_err(err)?;
        }
        Ok(())
    }

    pub(super) fn discard_raw(
        &mut self,
        v: &Value,
        source: &str,
        stream: i64,
        row: i64,
        owner: Option<&str>,
        archived: bool,
    ) -> Result<()> {
        let (name, ob) = if stream == 0 {
            (v["kind"].as_str().unwrap_or(""), &v["observation"])
        } else {
            (v["event"].as_str().unwrap_or(""), v)
        };
        let severity = ob["level"].as_str().unwrap_or("info");
        self.conn.cached_execute("INSERT INTO migration_drops VALUES(?,?,?,1,?,?) ON CONFLICT(source,kind,level) DO UPDATE SET rows=rows+1,last_row=excluded.last_row", params![source,name,severity,row,row]).map_err(err)?;
        if stream == 0 {
            let seq = v["seq"].as_i64().ok_or("invalid sequence")?;
            let digest = Sha256::digest(serde_json::to_vec(v).map_err(err)?).to_vec();
            let old: Option<Vec<u8>> = self
                .conn
                .cached_query_row(
                    "SELECT digest FROM migration_dropped_journal WHERE seq=?",
                    [seq],
                    |r| r.get(0),
                )
                .optional()
                .map_err(err)?;
            if let Some(old) = old {
                return if old == digest {
                    Ok(())
                } else {
                    Err(format!("conflicting expired journal sequence {seq}"))
                };
            }
            self.conn
                .cached_execute(
                    "INSERT INTO migration_dropped_journal VALUES(?,?)",
                    params![seq, digest],
                )
                .map_err(err)?;
        }
        let element = ob["element_id"]
            .as_str()
            .or(owner)
            .map(|s| self.intern("elements", s))
            .transpose()?
            .unwrap_or(0);
        let host = self.intern("hosts", ob["host"].as_str().unwrap_or("HOST-legacy"))?;
        let ts = v["ts"].as_str().ok_or("timestamp required")?;
        let ms = epoch(ts);
        let l = level(severity);
        let duration = ob["duration_ms"]
            .as_f64()
            .map(|n| (n * 1e6) as i64)
            .unwrap_or(0);
        self.aggregate(
            0,
            element,
            host,
            ms,
            l,
            i64::from(l == 0 || ob["outcome"] == "error"),
            duration,
        )?;
        if !archived && (stream == 1 || ob.is_object()) && ob["runtime_visible"] != false {
            let run = ob["run_id"]
                .as_str()
                .map(|s| self.run_value(s))
                .transpose()?
                .unwrap_or(rusqlite::types::Value::Integer(0));
            let outcome = ob["outcome"]
                .as_str()
                .map(|s| self.intern("strings", s))
                .transpose()?
                .unwrap_or(0);
            let spelling = self.intern("strings", severity)?;
            let ts_id = self.timestamp(ts)?;
            self.conn.cached_execute("INSERT INTO retained_runtime_moments VALUES(?,?,?,?,?,?,?,1,?,?) ON CONFLICT(element,host,run_id,outcome,level,ts_ms,ts_id) DO UPDATE SET calls=calls+1,errors=errors+excluded.errors,duration_ns=duration_ns+excluded.duration_ns",params![element,host,run,outcome,spelling,ms,ts_id,i64::from(l==0),duration]).map_err(err)?;
        }
        Ok(())
    }

    pub(super) fn dropped_report(&self) -> Result<Vec<Value>> {
        self.conn.prepare_cached("SELECT source,kind,level,rows,first_row,last_row FROM migration_drops ORDER BY source,kind,level").map_err(err)?
            .query_map([], |r| Ok(json!({"source":r.get::<_,String>(0)?,"kind":r.get::<_,String>(1)?,"level":r.get::<_,String>(2)?,"count":r.get::<_,u64>(3)?,"first_row":r.get::<_,i64>(4)?,"last_row":r.get::<_,i64>(5)?}))).map_err(err)?
            .collect::<rusqlite::Result<_>>().map_err(err)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn migration_resumes_with_audited_drops_keeps_aggregates_and_roundtrips() {
        let root = std::env::temp_dir().join(format!(
            "retention-e2e-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let input = root.join("in");
        let output = root.join("out");
        std::fs::create_dir_all(input.join("aspects")).unwrap();
        std::fs::create_dir_all(input.join("runtime")).unwrap();
        std::fs::write(input.join(".native-core-copy.json"), "{}").unwrap();
        std::fs::write(
            input.join("project.yaml"),
            "key: parity\nid: native-core-parity-isolated-copy\n",
        )
        .unwrap();
        std::fs::write(
            input.join("aspects/E.md"),
            "---\nid: E\ntitle: Owner\n---\n",
        )
        .unwrap();
        let db = Connection::open(input.join("runtime/events.db")).unwrap();
        db.execute_batch("CREATE TABLE journal_events(seq INTEGER PRIMARY KEY,ts TEXT,data TEXT);CREATE TABLE op_events(seq INTEGER,ts TEXT,element_id TEXT,operation TEXT,event TEXT,level TEXT,duration_ms REAL,payload TEXT,host TEXT)").unwrap();
        for (seq, kind) in [(1, "task/end"), (2, "log")] {
            let v = json!({"seq":seq,"kind":kind,"ts":"2020-01-01T00:00:00Z","elements":[],"payload":{}});
            db.execute(
                "INSERT INTO journal_events VALUES(?,?,?)",
                params![seq, v["ts"].as_str().unwrap(), v.to_string()],
            )
            .unwrap();
        }
        for (seq, kind, level) in [
            (1, "log", "debug"),
            (2, "task/end", "debug"),
            (3, "log", "warn"),
            (4, "log", "info"),
        ] {
            db.execute("INSERT INTO op_events VALUES(?,'2020-01-01T00:00:00Z','E','test',?,?,1.5,'{}','H')",params![seq,kind,level]).unwrap();
        }
        drop(db);
        let kinds = HashMap::from([
            (
                "log".into(),
                Kind {
                    class: Class::Telemetry,
                    family: Family::Other,
                },
            ),
            (
                "task/end".into(),
                Kind {
                    class: Class::Domain,
                    family: Family::Task,
                },
            ),
        ]);
        let at = Some(epoch("2026-10-19T00:00:00Z"));
        let first = super::super::migration::migrate(
            &input,
            &output,
            kinds.clone(),
            HashMap::from([("log".into(), "E".into()), ("task/end".into(), "E".into())]),
            Some(2),
            at,
        )
        .unwrap();
        assert_eq!((first.scanned, first.imported, first.verified), (2, 1, 1));
        assert!(!first.complete);
        assert!(
            super::super::migration::migrate(
                &input,
                &output,
                kinds.clone(),
                HashMap::from([("log".into(), "E".into()), ("task/end".into(), "E".into())]),
                None,
                None
            )
            .err()
            .unwrap()
            .contains("identical retention")
        );
        let done = super::super::migration::migrate(
            &input,
            &output,
            kinds,
            HashMap::from([("log".into(), "E".into()), ("task/end".into(), "E".into())]),
            None,
            at,
        )
        .unwrap();
        assert!(done.complete);
        assert_eq!(done.total_events, 3);
        assert_eq!(done.total_source_rows, 6);
        assert_eq!(
            done.dropped
                .iter()
                .map(|v| v["count"].as_u64().unwrap())
                .sum::<u64>(),
            3
        );
        let mut s = Store::create(&output).unwrap();
        assert_eq!(
            s.conn
                .query_row(
                    "SELECT SUM(calls) FROM aggregates WHERE window_s=60",
                    [],
                    |r| r.get::<_, i64>(0)
                )
                .unwrap(),
            6
        );
        let rows = s
            .conn
            .prepare("SELECT id,stream FROM events ORDER BY id")
            .unwrap()
            .query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?)))
            .unwrap()
            .collect::<rusqlite::Result<Vec<_>>>()
            .unwrap();
        for (id, stream) in rows {
            let v = if stream == 0 {
                s.journal_event(id)
            } else {
                s.operation_event(id)
            }
            .unwrap();
            assert!(v.is_object());
        }
        assert_eq!(
            s.append_journal(json!({"kind":"task/end","payload":{}}), "E")
                .unwrap()["seq"],
            3
        );
        drop(s);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn exact_boundaries_domain_delivery_unknown_and_invalid_dates_are_safe() {
        let kinds = HashMap::from([
            (
                "log".into(),
                Kind {
                    class: Class::Telemetry,
                    family: Family::Other,
                },
            ),
            (
                "task/end".into(),
                Kind {
                    class: Class::Domain,
                    family: Family::Task,
                },
            ),
        ]);
        let now = epoch("2026-10-19T00:00:00Z");
        let mut v = json!({"event":"log","level":"debug","ts":"2026-10-12T00:00:00Z"});
        assert!(!expired(&v, 1, now, &kinds));
        v["ts"] = json!("2026-10-11T23:59:59Z");
        assert!(expired(&v, 1, now, &kinds));
        for level in ["warn", "warning", "error", "trace", "unexpected"] {
            v["level"] = json!(level);
            assert!(!expired(&v, 1, now, &kinds));
        }
        v["level"] = json!("info");
        v["ts"] = json!("2026-09-18T00:00:00Z");
        assert!(expired(&v, 1, now, &kinds));
        v["delivery"] = json!(true);
        assert!(!expired(&v, 1, now, &kinds));
        v["delivery"] = json!(false);
        for kind in ["task/end", "future/unknown"] {
            v["event"] = json!(kind);
            assert!(!expired(&v, 1, now, &kinds));
        }
        v["event"] = json!("log");
        v["ts"] = json!("malformed");
        assert!(!expired(&v, 1, now, &kinds));
    }
}
