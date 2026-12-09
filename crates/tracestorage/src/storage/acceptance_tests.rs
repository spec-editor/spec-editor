use super::*;
#[test]
fn unchanged_model_sync_is_read_only_and_changed_models_invalidate_the_proof() {
    let total = |s: &Store| {
        s.conn
            .query_row("SELECT total_changes()", [], |r| r.get::<_, i64>(0))
            .unwrap()
    };
    let mut s = store();
    let nodes = vec![("ROOT".into(), None), ("E".into(), Some("ROOT".into()))];
    s.sync_model(&nodes).unwrap();
    let before = total(&s);
    let mut reordered = nodes.clone();
    reordered.reverse();
    reordered.push(nodes[0].clone());
    // Another writer must not block a logically read-only model publication.
    let other = Connection::open(path(&s.root)).unwrap();
    other.execute_batch("BEGIN IMMEDIATE").unwrap();
    s.busy_timeout(1).unwrap();
    s.sync_model(&reordered).unwrap();
    assert_eq!(total(&s), before);
    let changed = vec![("E".into(), None), ("NEW".into(), Some("E".into()))];
    assert!(s.sync_model(&changed).is_err());
    other.execute_batch("ROLLBACK").unwrap();
    drop(other);
    s.sync_model(&changed).unwrap();
    assert_eq!(s.descendants("E").unwrap(), vec!["E", "NEW"]);
    let root = s.root.clone();
    drop(s);
    let mut reopened = Store::open(&root).unwrap();
    let before = total(&reopened);
    reopened.sync_model(&changed).unwrap();
    assert_eq!(total(&reopened), before);
    // The low-level replacement must not leave a stale full-model proof.
    reopened
        .hierarchy(&[("ROOT".into(), "OTHER".into())])
        .unwrap();
    reopened.sync_model(&changed).unwrap();
    assert_eq!(reopened.descendants("E").unwrap(), vec!["E", "NEW"]);
    assert_eq!(reopened.descendants("ROOT").unwrap(), vec!["ROOT"]);
    // A failure at COMMIT must preserve the old proof and clear rolled-back
    // dictionary IDs before retrying the replacement.
    reopened.conn.execute_batch(
        "CREATE TABLE model_sync_failure(id INTEGER REFERENCES elements(id) DEFERRABLE INITIALLY DEFERRED);
         CREATE TEMP TRIGGER fail_model_sync AFTER INSERT ON model_elements
         BEGIN INSERT INTO model_sync_failure VALUES(-1); END;",
    ).unwrap();
    let replacement = vec![("AFTER-ROLLBACK".into(), None)];
    assert!(reopened.sync_model(&replacement).is_err());
    reopened.sync_model(&changed).unwrap();
    assert_eq!(reopened.descendants("E").unwrap(), vec!["E", "NEW"]);
    reopened
        .conn
        .execute_batch("DROP TRIGGER fail_model_sync")
        .unwrap();
    reopened.sync_model(&replacement).unwrap();
    assert_eq!(reopened.descendants("E").unwrap(), vec!["E"]);
    drop(reopened);
    std::fs::remove_dir_all(root).unwrap();
}

#[test]
fn selective_reads_match_full_records_across_typed_families() {
    let mut s = store();
    let mut all = Vec::new();
    for (n, family) in [
        Family::Other,
        Family::Element,
        Family::Task,
        Family::Run,
        Family::Llm,
        Family::Code,
        Family::Plan,
        Family::Gate,
        Family::Heartbeat,
        Family::Permit,
        Family::Tool,
        Family::Sweep,
    ]
    .into_iter()
    .enumerate()
    {
        let kind = format!("test/selected-{n}");
        s.classifications.insert(
            kind.clone(),
            Kind {
                class: Class::Domain,
                family,
            },
        );
        let value = json!({"seq":n+1,"ts":"2026-10-18T12:00:00.123Z","kind":kind,"elements":["E","F"],"run_id":"R","agent":"A","env":"local","spill_id":"original","payload":{"element_id":"E","before_hash":"a".repeat(40),"after_hash":"b".repeat(40),"aspect":"data","element_type":"entity","status":"confirmed","task_id":"P::T","plan_id":"P","role":"coder","outcome":"ok","duration_ms":2.5,"cost_usd":0.0000001,"rules":{"ruleX":{"time_s":1.0}},"unknown":{"x":true},"unused":"x".repeat(30000),"project":"p","copy":"c"}});
        let id = s.import_journal(value.clone(), "test", false, "E").unwrap();
        all.push((id, value.clone()));
        assert_eq!(s.journal_event(id).unwrap(), value);
        assert_eq!(s.journal_batch(&[id], None).unwrap(), vec![value.clone()]);
        assert_eq!(
            s.journal_batch(&[id, id], None).unwrap(),
            vec![value.clone(), value.clone()]
        );
        assert!(s.read_page.is_none());
        for path in [
            "payload.task_id",
            "payload.before_hash",
            "payload.status",
            "payload.rules.ruleX.time_s",
            "elements",
            "payload.unknown.x",
            "payload",
            "spill_id",
            "seq",
            "ts",
            "payload.copy",
            "",
        ] {
            let mask = crate::fields::Fields::expressions(&json!({"field":path}), "field");
            let selected = s.journal_fields(id, &mask).unwrap();
            let batch = s.journal_batch(&[id], Some(&mask)).unwrap();
            assert_eq!(batch, vec![selected.clone()]);
            assert!(s.read_page.is_none());
            assert_eq!(
                mask.select(&selected).unwrap(),
                mask.read(&value.to_string()).unwrap(),
                "family={family:?} path={path}"
            );
        }
    }
    let ids = all.iter().rev().map(|(id, _)| *id).collect::<Vec<_>>();
    assert_eq!(
        s.journal_batch(&ids, None).unwrap(),
        all.iter().rev().map(|(_, v)| v.clone()).collect::<Vec<_>>()
    );
    assert!(s.journal_batch(&[i64::MAX], None).is_err());
    assert!(s.read_page.is_none());
}
fn store() -> Store {
    let root = std::env::temp_dir().join(format!(
        "trace-acceptance-{}-{}",
        std::process::id(),
        crate::next_generation()
    ));
    let mut s = Store::create(&root).unwrap();
    s.hierarchy(&[("ROOT".into(), "E".into()), ("ROOT".into(), "F".into())])
        .unwrap();
    s.finish_migration().unwrap();
    s
}
#[test]
fn presence_upgrade_preserves_absent_null_raw_and_nonobject_payloads() {
    let mut s = store();
    s.classifications.insert(
        "task/fixture".into(),
        Kind {
            class: Class::Domain,
            family: Family::Task,
        },
    );
    let mut values = Vec::new();
    let mut ids = Vec::new();
    for (n, payload) in [
        json!({"task_id":"P::T"}),
        json!({"task_id":null,"plan_id":null}),
        json!({"task_id":42,"attempt":"two"}),
        json!(null),
        json!([1, 2]),
    ]
    .into_iter()
    .enumerate()
    {
        let value = json!({"seq":n+1,"ts":Store::now(),"kind":"task/fixture","payload":payload,"elements":["E"]});
        ids.push(s.import_journal(value.clone(), "test", false, "E").unwrap());
        values.push(value);
    }
    s.conn
        .execute("UPDATE task_events SET fields=substr(fields,1,16)", [])
        .unwrap();
    assert_eq!(s.upgrade_presence().unwrap(), ids.len() as u64);
    assert_eq!(s.upgrade_presence().unwrap(), 0);
    let mask = crate::fields::Fields::expressions(
        &json!([{"field":"seq"},{"field":"payload.task_id"},{"field":"payload.plan_id"},{"field":"payload.attempt"}]),
        "field",
    );
    for ((id, expected), selected) in ids
        .iter()
        .zip(&values)
        .zip(s.journal_batch(&ids, Some(&mask)).unwrap())
    {
        assert_eq!(s.journal_event(*id).unwrap(), *expected);
        assert_eq!(
            mask.select(&selected).unwrap(),
            mask.select(expected).unwrap()
        );
    }
}
#[test]
fn subtree_paging_inherited_ttl_and_persistent_aggregates() {
    let mut s = store();
    s.set_trace("ROOT", "HOST-test", "debug", true, Some(5000), 10000)
        .unwrap();
    assert_eq!(
        s.effective_trace("E", "HOST-test", 10001, 2).unwrap(),
        (3, true)
    );
    assert_eq!(
        s.effective_trace("E", "HOST-test", 15000, 2).unwrap(),
        (2, false)
    );
    s.set_trace("E", "HOST-test", "warn", false, None, 11000)
        .unwrap();
    assert_eq!(
        s.effective_trace("E", "HOST-test", 11000, 2).unwrap(),
        (1, false)
    );
    for e in ["E", "F", "E"] {
        s.append_operation(json!({"element_id":e,"operation":"test","event":"op/end","host":"HOST-test","ts":"2026-10-18T12:00:00.000Z","level":"error","duration_ms":2.5,"payload":{}})).unwrap();
    }
    let q = query::RuntimeQuery {
        subtree: Some("ROOT".into()),
        limit: 2,
        ..Default::default()
    };
    let page = s.runtime_query(&q).unwrap();
    assert_eq!(page["events"].as_array().unwrap().len(), 2);
    let q = query::RuntimeQuery {
        before_id: page["next_before_id"].as_i64(),
        ..q
    };
    assert_eq!(
        s.runtime_query(&q).unwrap()["events"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
    let summary = s.aggregate_summary(&[], None, 300, 0, i64::MAX).unwrap();
    assert_eq!(summary[0]["calls"], 3);
    assert_eq!(summary[0]["errors"], 3);
    assert_eq!(summary[0]["duration_ns"], 7500000);
}
#[test]
fn traces_keep_span_events_parent_edges_and_orphans() {
    let mut s = store();
    for (span, parent) in [
        ("a".repeat(16), None),
        ("b".repeat(16), Some("a".repeat(16))),
        ("b".repeat(16), Some("a".repeat(16))),
    ] {
        s.append_operation(json!({"element_id":"E","operation":"test","event":"op/end","trace_id":"c".repeat(32),"span_id":span,"parent_span_id":parent,"payload":{}})).unwrap();
    }
    let t = s.trace(&"c".repeat(32)).unwrap();
    assert_eq!(t["roots"], json!(["a".repeat(16)]));
    assert_eq!(
        t["spans"]["a".repeat(16)]["children"],
        json!(["b".repeat(16)])
    );
    assert_eq!(
        t["spans"]["b".repeat(16)]["events"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
}
#[test]
fn retention_keeps_delivery_and_aggregates_but_expires_low_severity() {
    let mut s = store();
    s.classifications.insert(
        "op/end".into(),
        Kind {
            class: Class::Telemetry,
            family: Family::Operation,
        },
    );
    for severity in ["debug", "info", "warn", "error"] {
        s.append_operation(json!({"element_id":"E","operation":"test","event":"op/end","level":severity,"ts":"2020-01-01T00:00:00Z","payload":{}})).unwrap();
    }
    s.append_journal(json!({"kind":"test/delivery","payload":{"copy":"test"},"elements":["E"],"ts":"2020-01-01T00:00:00Z"}),"E").unwrap();
    let before = s.aggregate_summary(&[], None, 300, 0, i64::MAX).unwrap();
    let r = s.retain(epoch("2026-10-18T00:00:00Z")).unwrap();
    assert_eq!(r["removed"], 2);
    assert_eq!(r["archived"], 1);
    assert_eq!(
        s.aggregate_summary(&[], None, 300, 0, i64::MAX).unwrap(),
        before
    );
    assert_eq!(s.search("delivery", 10).unwrap().len(), 1);
}
#[test]
fn rejected_writes_are_atomic_and_delivery_bypasses_observation() {
    let mut s = store();
    assert!(
        s.append_journal(json!({"kind":"bad","payload":{}}), "E")
            .is_err()
    );
    assert!(
        s.append_journal(json!({"kind":"test/event","payload":{}}), "ROOT")
            .is_err()
    );
    let mut e = Event {
        ts: "2026-10-18T10:00:00Z".into(),
        host: "H".into(),
        element: "E".into(),
        operation: "test".into(),
        level: "debug".into(),
        kind: "test/delivery".into(),
        event: "done".into(),
        payload: json!({}),
        delivery: false,
        trace_id: None,
        span_id: None,
        parent_span: None,
        duration_ms: None,
        outcome: None,
        run_id: None,
        source: "test".into(),
        actor_user: None,
        subjects: vec!["E".into()],
    };
    assert!(s.append(&e).unwrap().is_none());
    e.delivery = true;
    assert!(s.append(&e).unwrap().is_some());
    s.conn
        .execute(
            "UPDATE store_meta SET value='999' WHERE key='journal_watermark'",
            [],
        )
        .unwrap();
    assert!(
        s.append_journal(json!({"kind":"test/event","payload":{}}), "E")
            .unwrap_err()
            .contains("continuity")
    );
}
#[test]
fn sweep_rules_reconstruct_exactly() {
    let mut s = store();
    s.classifications.insert(
        "engine/sweep-profile".into(),
        Kind {
            class: Class::Telemetry,
            family: Family::Sweep,
        },
    );
    let v = json!({"seq":1,"kind":"engine/sweep-profile","ts":"2026-10-18T12:00:00Z","elements":[],"payload":{"rules":{"r1":{"time_s":0.00000001,"runs":2},"r2":{"time_s":10,"over_budget":true}},"cycle":1}});
    let id = s.import_journal(v.clone(), "test", false, "E").unwrap();
    assert_eq!(s.journal_event(id).unwrap(), v);
    for path in ["payload.cycle", "payload.rules.r1", "seq", "elements", ""] {
        let mask = crate::fields::Fields::expressions(&json!({"field":path}), "field");
        let selected = s.journal_fields(id, &mask).unwrap();
        assert_eq!(
            mask.select(&selected).unwrap(),
            mask.read(&v.to_string()).unwrap()
        );
    }
    assert_eq!(
        s.conn
            .query_row("SELECT COUNT(*) FROM sweep_profiles", [], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        2
    );
    assert!(s.search("r1", 10).unwrap().is_empty());
}
#[test]
fn normalized_and_legacy_journal_queries_and_streams_match() {
    let mut s = store();
    let legacy = s.root.with_extension("legacy");
    std::fs::create_dir_all(legacy.join("runtime")).unwrap();
    for (name, rows) in [
        (
            "events.db",
            vec![
                (3, "2020-01-01T00:00:00.000Z".to_owned()),
                (4, Store::now()),
                (5, "2030-01-01T12:00:00.123456+03:00".to_owned()),
            ],
        ),
        (
            "journal_archive.db",
            vec![
                (1, "2020-01-01T00:00:00.000Z".to_owned()),
                (2, Store::now()),
            ],
        ),
    ] {
        let db = Connection::open(legacy.join("runtime").join(name)).unwrap();
        db.execute_batch("CREATE TABLE journal_events(seq INTEGER PRIMARY KEY,ts TEXT,data TEXT);CREATE INDEX journal_events_ts ON journal_events(ts,seq);").unwrap();
        for (seq, ts) in rows {
            let v = json!({"seq":seq,"ts":ts,"kind":if seq%2==0{"test/even"}else{"test/odd"},"run_id":"r","parent_run_id":null,"agent":"a","elements":["E"],"env":null,"payload":{"project":"p","copy":"c","n":seq}});
            db.execute(
                "INSERT INTO journal_events VALUES(?,?,?)",
                params![seq, ts, v.to_string()],
            )
            .unwrap();
            s.import_journal(v, name, name.contains("archive"), "E")
                .unwrap();
        }
    }
    let mut old = crate::JournalIndex::open(&legacy).unwrap();
    let mut new = crate::JournalIndex::open(&s.root).unwrap();
    for q in [
        crate::Query::default(),
        crate::Query {
            hot: true,
            ..Default::default()
        },
        crate::Query {
            archive: true,
            min_seq: Some(1),
            ..Default::default()
        },
        crate::Query {
            archive: true,
            min_seq: Some(1),
            since_ts: Some("2020".into()),
            ..Default::default()
        },
        crate::Query {
            archive_only: true,
            min_seq: Some(1),
            ..Default::default()
        },
        crate::Query {
            hot: true,
            tail: Some(1),
            ..Default::default()
        },
        crate::Query {
            kinds: Some(vec!["test/even".into()]),
            head: Some(1),
            ..Default::default()
        },
    ] {
        let a: Vec<_> = old
            .query(&q)
            .unwrap()
            .iter()
            .map(|e| e.value().unwrap())
            .collect();
        let b: Vec<_> = new
            .query(&q)
            .unwrap()
            .iter()
            .map(|e| e.value().unwrap())
            .collect();
        assert_eq!(a, b, "{q:?}");
        let mut cursor = new.cursor(&q).unwrap();
        assert_eq!(cursor.read_values(0, cursor.len()).unwrap(), b);
        for filter in [
            json!({"eq":[{"field":"kind"},"test/even"]}),
            json!({"eq":[{"field":"run_id"},"r"]}),
            json!({"eq":[{"field":"agent"},"missing"]}),
            json!({"contains":[{"field":"elements"},"E"]}),
            json!({"and":[{"ge":[{"field":"ts"},"2026"]},{"eq":[{"field":"payload.n"},4]}]}),
        ] {
            let recipe: crate::answer::Recipe = serde_json::from_value(
                json!({"op":"rows","values":[{"field":"payload.n"}],"filter":filter,"cache":false}),
            )
            .unwrap();
            assert_eq!(
                old.answer(&q, &recipe, &[]).unwrap(),
                new.answer(&q, &recipe, &[]).unwrap(),
                "{q:?} {filter}"
            );
        }
    }
    let q = crate::Query {
        archive: true,
        min_seq: Some(1),
        since_ts: Some("2020".into()),
        ..Default::default()
    };
    let mut a = crate::stream::Stream::open(&legacy, q.clone()).unwrap();
    let mut b = crate::stream::Stream::open(&s.root, q).unwrap();
    loop {
        let x: Vec<_> = a
            .read(2)
            .unwrap()
            .iter()
            .map(|e| e.value().unwrap())
            .collect();
        let y: Vec<_> = b
            .read(2)
            .unwrap()
            .iter()
            .map(|e| e.value().unwrap())
            .collect();
        assert_eq!(x, y);
        if x.is_empty() {
            break;
        }
    }
    assert_eq!(new.stats()["raw_bytes"], 0);
    assert!(new.events.is_empty());
}
#[test]
fn repeated_operation_sequences_preserve_every_archived_row() {
    let mut s = store();
    let a = json!({"seq":1,"ts":"2026-10-18T00:00:00Z","element_id":"E","operation":null,"event":"op/end","host":null,"run_id":null,"payload":null});
    let b = json!({"seq":1,"ts":"2026-10-18T00:00:01Z","element_id":"E","operation":"second","event":"op/end","host":null,"run_id":null,"payload":null});
    let x = s
        .import_operation_row(a.clone(), "archive", true, 1)
        .unwrap();
    let y = s
        .import_operation_row(b.clone(), "archive", true, 2)
        .unwrap();
    assert_ne!(x, y);
    assert_eq!(s.operation_event(x).unwrap(), a);
    assert_eq!(s.operation_event(y).unwrap(), b);
}
#[test]
fn version_fields_share_metadata_preserving_presence_nulls_and_inconsistency() {
    let mut s = store();
    s.classifications.insert(
        "element/changed".into(),
        Kind {
            class: Class::Domain,
            family: Family::Element,
        },
    );
    for (seq, status) in [
        (1, json!("confirmed")),
        (2, json!("confirmed")),
        (3, Value::Null),
    ] {
        let v = json!({"seq":seq,"ts":"2026-10-18T00:00:00Z","kind":"element/changed","elements":["E"],"payload":{"element_id":"E","after_hash":"a".repeat(64),"aspect":"test","element_type":"requirement","status":status}});
        let id = s.import_journal(v.clone(), "input", false, "E").unwrap();
        assert_eq!(s.journal_event(id).unwrap(), v);
    }
    s.normalize_versions().unwrap();
    s.compact_payloads().unwrap();
    let n: i64 = s
        .conn
        .query_row("SELECT COUNT(*) FROM element_versions", [], |r| r.get(0))
        .unwrap();
    assert_eq!(n, 1);
    let (meta,): (Vec<u8>,) = s
        .conn
        .query_row("SELECT metadata FROM element_versions", [], |r| {
            Ok((r.get(0)?,))
        })
        .unwrap();
    assert_eq!(s.expand(&meta).unwrap()["status"], "confirmed");
}
#[test]
fn retention_never_reuses_operation_sequences_or_event_ids() {
    let mut s = store();
    let a=s.append_operation(json!({"element_id":"E","operation":"test","event":"op/end","level":"warn","ts":"2026-10-18T00:00:00Z","payload":{}})).unwrap();
    let b=s.append_operation(json!({"element_id":"E","operation":"test","event":"op/end","level":"info","ts":"2020-01-01T00:00:00Z","payload":{}})).unwrap();
    assert_eq!(a["seq"], 1);
    assert_eq!(b["seq"], 2);
    s.retain(epoch("2026-10-18T00:00:00Z")).unwrap();
    let c=s.append_operation(json!({"element_id":"E","operation":"test","event":"op/end","level":"warn","payload":{}})).unwrap();
    assert_eq!(c["seq"], 3);
    let id: i64 = s
        .conn
        .query_row("SELECT MAX(id) FROM events", [], |r| r.get(0))
        .unwrap();
    assert_eq!(id, 3);
}

#[test]
fn legacy_null_owners_roundtrip_without_using_subjects_or_adding_model_elements() {
    let mut s = store();
    let before: i64 = s
        .conn
        .query_row("SELECT COUNT(*) FROM model_elements", [], |r| r.get(0))
        .unwrap();
    let root = s.intern("elements", "ROOT").unwrap();
    s.conn
        .execute(
            "INSERT INTO kind_producers VALUES('producer/known',?)",
            [root],
        )
        .unwrap();
    for (seq, kind, owner) in [
        (1, "producer/known", Some("ROOT")),
        (2, "producer/unknown", None),
    ] {
        let v = json!({"seq":seq,"kind":kind,"ts":"2026-10-19T00:00:00Z","elements":["F"],"payload":{}});
        let id = s
            .import_journal_owner(v.clone(), "legacy", false, owner)
            .unwrap();
        assert_eq!(s.journal_event(id).unwrap(), v);
        let actual: Option<i64> = s
            .conn
            .query_row("SELECT element FROM events WHERE id=?", [id], |r| r.get(0))
            .unwrap();
        assert_eq!(actual, owner.map(|_| root));
    }
    for (seq, element) in [
        (1, None),
        (2, Some(Value::Null)),
        (3, Some(json!("retired-owner"))),
    ] {
        let mut v = json!({"seq":seq,"event":"producer/unknown","operation":"legacy","ts":"2026-10-19T00:00:00Z","payload":{}});
        if let Some(element) = element {
            v["element_id"] = element;
        }
        let id = s.import_operation(v.clone(), "legacy", false).unwrap();
        assert_eq!(s.operation_event(id).unwrap(), v);
        assert!(
            s.conn
                .query_row("SELECT element IS NULL FROM events WHERE id=?", [id], |r| r
                    .get::<_, bool>(0))
                .unwrap()
        );
    }
    assert_eq!(
        s.conn
            .query_row("SELECT COUNT(*) FROM model_elements", [], |r| r
                .get::<_, i64>(0))
            .unwrap(),
        before
    );
    assert!(
        s.append_operation(
            json!({"element_id":"retired-owner","operation":"legacy","event":"producer/unknown"})
        )
        .is_err()
    );
    let count: i64 = s
        .conn
        .query_row("SELECT COUNT(*) FROM events", [], |r| r.get(0))
        .unwrap();
    assert!(
        s.append_operations(vec![
            json!({"element_id":"E","operation":"test","event":"producer/known"}),
            json!({"element_id":"retired-owner","operation":"test","event":"producer/unknown"})
        ])
        .is_err()
    );
    assert_eq!(
        s.conn
            .query_row("SELECT COUNT(*) FROM events", [], |r| r.get::<_, i64>(0))
            .unwrap(),
        count
    );
    s.rebuild_runtime_aggregates().unwrap();
    s.finish_migration().unwrap();
}

#[test]
fn unclassified_kinds_are_domain_kept_and_signalled_once_transactionally() {
    let mut s = store();
    s.conn.execute_batch("DROP TABLE operator_signals").unwrap();
    assert_eq!(s.operator_signals(0, 100).unwrap(), json!([]));
    for _ in 0..2 {
        s.append_journal(
            json!({"kind":"future/unknown","ts":"2020-01-01T00:00:00Z","payload":{}}),
            "E",
        )
        .unwrap();
    }
    let signals = s.operator_signals(0, 100).unwrap();
    assert_eq!(signals.as_array().unwrap().len(), 1);
    assert_eq!(signals[0]["kind"], "native-core/unclassified-kind");
    assert_eq!(signals[0]["payload"]["class"], "Domain");
    assert_eq!(
        s.retain(epoch("2026-10-19T00:00:00Z")).unwrap()["removed"],
        0
    );
    assert_eq!(s.check_continuity().unwrap()["last_seq"], 2);
    s.begin().unwrap();
    s.classify("future/aborted").unwrap();
    s.rollback();
    assert_eq!(s.operator_signals(0, 100).unwrap(), signals);
    s.append_journal(json!({"kind":"future/aborted","payload":{}}), "E")
        .unwrap();
    assert_eq!(
        s.operator_signals(1, 100)
            .unwrap()
            .as_array()
            .unwrap()
            .len(),
        1
    );
}
#[test]
fn operation_payload_json_scalar_strings_decode_once() {
    let mut s = store();
    for (seq, raw, expected) in [
        (1, "\"123\"", json!("123")),
        (2, "\"null\"", json!("null")),
        (3, "\"{}\"", json!("{}")),
    ] {
        let v = json!({"seq":seq,"ts":"2026-10-18T00:00:00Z","element_id":"E","operation":"test","event":"op/end","host":null,"run_id":null,"payload":raw});
        let id = s.import_operation_row(v, "archive", true, seq).unwrap();
        assert_eq!(s.operation_event(id).unwrap()["payload"], expected);
    }
}
#[test]
fn analyzed_subject_lookups_reuse_their_prepared_plan() {
    let root = std::env::temp_dir().join(format!("trace-plan-reuse-{}", crate::next_generation()));
    let mut store = super::Store::create(&root).unwrap();
    store.hierarchy(&[("ROOT".into(), "LEAF".into())]).unwrap();
    store.finish_migration().unwrap();
    for n in 0..100 {
        store.append_journal(serde_json::json!({"ts":"2026-10-18T00:00:00.000Z","kind":"test/lookup","elements":vec!["LEAF"; n % 5],"payload":{}}), "LEAF").unwrap();
    }
    store.conn.execute_batch("ANALYZE").unwrap();
    for _ in 0..2 {
        let mut query = store.conn.prepare_cached("SELECT e.name FROM subjects s JOIN elements e ON e.id=s.element WHERE s.event=? ORDER BY s.ordinal").unwrap();
        // ANALYZE legitimately invalidates the plan cached by the writer.
        query
            .query_map([1], |r| r.get::<_, String>(0))
            .unwrap()
            .collect::<rusqlite::Result<Vec<_>>>()
            .unwrap();
        query.reset_status(rusqlite::StatementStatus::RePrepare);
        for id in 1..=100 {
            let names = query
                .query_map([id], |r| r.get::<_, String>(0))
                .unwrap()
                .collect::<rusqlite::Result<Vec<_>>>()
                .unwrap();
            assert_eq!(names, vec!["LEAF"; (id - 1) as usize % 5]);
        }
        assert_eq!(query.get_status(rusqlite::StatementStatus::RePrepare), 0);
        drop(query);
        drop(store);
        store = super::Store::open(&root).unwrap();
    }
    drop(store);
    std::fs::remove_dir_all(root).unwrap();
}
