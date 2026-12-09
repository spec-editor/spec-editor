//! Unique IDs belong inline, not in an ever-growing string dictionary.
use super::*;
use rusqlite::types::Value as Sql;
pub(crate) fn encode(value: &str) -> Vec<u8> {
    let binary = matches!(value.len(), 16 | 32 | 40 | 64)
        && value
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b));
    let mut data = vec![u8::from(binary)];
    if binary {
        data.extend(codec::unhex(value).expect("checked lowercase hex"));
    } else {
        data.extend(value.as_bytes());
    }
    data
}
pub(crate) fn decode(value: &[u8]) -> Result<String> {
    match value.split_first() {
        Some((0, bytes)) => String::from_utf8(bytes.to_vec()).map_err(err),
        Some((1, bytes)) if matches!(bytes.len(), 8 | 16 | 20 | 32) => Ok(codec::hex(bytes)),
        _ => Err("invalid inline identifier encoding".into()),
    }
}
impl Store {
    pub(crate) fn run_value(&mut self, value: &str) -> Result<Sql> {
        if self.inline_runs {
            Ok(Sql::Blob(encode(value)))
        } else {
            self.intern("runs", value).map(Sql::Integer)
        }
    }
    pub(crate) fn run_text(&mut self, value: Sql) -> Result<String> {
        match value {
            Sql::Blob(bytes) => decode(&bytes),
            Sql::Integer(id) => self.text("runs", id),
            _ => Err("invalid stored run identifier".into()),
        }
    }
    pub(crate) fn run_filter(
        &self,
        column: &str,
        value: &str,
        clauses: &mut Vec<String>,
        args: &mut Vec<Sql>,
    ) {
        if self.inline_runs {
            clauses.push(format!("{column}=?"));
            args.push(Sql::Blob(encode(value)));
        } else {
            clauses.push(format!("{column}=(SELECT id FROM runs WHERE name=?)"));
            args.push(value.to_owned().into());
        }
    }
}
pub(super) fn enabled(conn: &Connection) -> Result<bool> {
    conn.query_row(
        "SELECT EXISTS(SELECT 1 FROM store_meta WHERE key='inline_run_ids' AND value='1')",
        [],
        |r| r.get(0),
    )
    .map_err(err)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn fixed_binary_and_opaque_ids_preserve_exact_spelling() {
        for text in [
            "",
            "R",
            "run\0Ω",
            "ABCDEF0123456789abcdef0123456789AB",
            "0123456789abcdef",
            "0123456789abcdef0123456789abcdef",
        ] {
            assert_eq!(decode(&encode(text)).unwrap(), text);
        }
        assert_eq!(encode(&"a".repeat(32)).len(), 17);
        assert_eq!(encode(&"b".repeat(16)).len(), 9);
        assert!(decode(&[1, 0]).is_err());
    }
    #[test]
    fn inline_and_legacy_dictionary_paths_match_queries_selected_fields_and_rebuilds() {
        let base = std::env::temp_dir().join(format!(
            "inline-run-parity-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let roots = [base.join("inline"), base.join("legacy")];
        let mut stores: Vec<_> = roots
            .iter()
            .map(|root| Store::create(root).unwrap())
            .collect();
        // Model the old integer representation/absence of the new feature.
        stores[1]
            .conn
            .execute("DELETE FROM store_meta WHERE key='inline_run_ids'", [])
            .unwrap();
        stores[1]
            .conn
            .execute("UPDATE store_meta SET value='3' WHERE key='schema'", [])
            .unwrap();
        stores[1].inline_runs = false;
        let runs = [
            "".into(),
            "run\0Ω".into(),
            "a".repeat(32),
            "ABcd".repeat(8),
            "opaque/ID".into(),
        ];
        // Inside the real-clock hot window, which is what makes the runs hot.
        let ts = chrono::Utc::now()
            .format("%Y-%m-%dT%H:%M:%S%.3fZ")
            .to_string();
        let mut records = Vec::new();
        for store in &mut stores {
            store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
            store.finish_migration().unwrap();
            store.classifications.insert(
                "run/end".into(),
                Kind {
                    class: Class::Domain,
                    family: Family::Run,
                },
            );
            for (n, run) in runs.iter().enumerate() {
                let event = json!({"seq":n+1,"kind":"run/end","ts":ts,"run_id":run,"parent_run_id":"b".repeat(32),"elements":["E"],"payload":{"run_id":run,"parent_run_id":"parent\0Ω"}});
                let id = store
                    .import_journal(event.clone(), "fixture", false, "E")
                    .unwrap();
                assert_eq!(store.journal_event(id).unwrap(), event);
                let mask = crate::fields::Fields::expressions(
                    &json!([{"field":"run_id"},{"field":"parent_run_id"},{"field":"payload.run_id"},{"field":"payload.parent_run_id"}]),
                    "field",
                );
                let projected = store.journal_batch(&[id], Some(&mask)).unwrap();
                assert_eq!(
                    mask.select(&projected[0]).unwrap(),
                    mask.select(&event).unwrap()
                );
                let op = json!({"ts":ts,"element_id":"E","operation":"test","event":"op/end","run_id":run,"host":"test","level":"info","message":"ok","span_id":"0123456789abcdef","payload":{}});
                let value = store.append_operation(op).unwrap();
                if records.len() < runs.len() {
                    records.push(value);
                } else {
                    assert_eq!(value, records[n]);
                }
            }
            let before = store.runtime_summary(&json!({"run_id":runs[2]})).unwrap();
            assert_eq!(before["event_count"], 1);
            store.rebuild_runtime_aggregates_with_threads(4).unwrap();
            assert_eq!(
                before,
                store.runtime_summary(&json!({"run_id":runs[2]})).unwrap()
            );
            let count: i64 = store
                .conn
                .query_row("SELECT count(*) FROM runs", [], |r| r.get(0))
                .unwrap();
            assert_eq!(count == 0, store.inline_runs);
        }
        drop(stores);
        let mut indexes: Vec<_> = roots
            .iter()
            .map(|root| crate::JournalIndex::open_at(root, crate::hot_window_since()).unwrap())
            .collect();
        for run in runs {
            let q = crate::Query {
                run_id: Some(run.clone()),
                hot: true,
                ..Default::default()
            };
            let a: Vec<_> = indexes[0]
                .query(&q)
                .unwrap()
                .iter()
                .map(|e| e.value().unwrap())
                .collect();
            let b: Vec<_> = indexes[1]
                .query(&q)
                .unwrap()
                .iter()
                .map(|e| e.value().unwrap())
                .collect();
            assert_eq!(a, b);
            assert_eq!(a.len(), 1);
            let mut stores: Vec<_> = roots
                .iter()
                .map(|root| Store::open(root).unwrap())
                .collect();
            assert_eq!(
                stores[0].operation_query(&json!({"run_id":run})).unwrap(),
                stores[1].operation_query(&json!({"run_id":run})).unwrap()
            );
            let query = super::super::query::RuntimeQuery {
                run_id: Some(run),
                ..Default::default()
            };
            assert_eq!(
                stores[0].runtime_query(&query).unwrap(),
                stores[1].runtime_query(&query).unwrap()
            );
        }
        drop(indexes);
        std::fs::remove_dir_all(base).unwrap();
    }
}
