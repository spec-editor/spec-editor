use super::*;
fn fixture() -> PathBuf {
    let root = std::env::temp_dir().join(format!(
        "se-journal-{}-{:?}",
        std::process::id(),
        std::thread::current().id()
    ));
    std::fs::create_dir_all(root.join("runtime")).unwrap();
    let c = Connection::open(root.join("runtime/events.db")).unwrap();
    c.execute_batch("CREATE TABLE IF NOT EXISTS journal_events(seq INTEGER PRIMARY KEY,ts TEXT,data TEXT);DELETE FROM journal_events").unwrap();
    for (seq, ts, kind) in [
        (1, "2099-01-03T00:00:00.000Z", "a"),
        (2, "2099-01-02T00:00:00.000Z", "b"),
        (3, "2099-01-01T00:00:00.000Z", "a"),
    ] {
        let data=json!({"seq":seq,"ts":ts,"kind":kind,"elements":["E"],"run_id":"R","agent":"A","payload":{"key":"K"}}).to_string();
        c.execute(
            "INSERT INTO journal_events VALUES(?,?,?)",
            rusqlite::params![seq, ts, data],
        )
        .unwrap();
    }
    root
}
#[test]
fn preserves_seq_timestamp_order_and_filters() {
    let root = fixture();
    let mut index = JournalIndex::open_at(&root, "2098-01-01T00:00:00.000Z".into()).unwrap();
    let all = index.query(&Query::default()).unwrap();
    assert_eq!(all.iter().map(|e| e.seq).collect::<Vec<_>>(), [1, 2, 3]);
    let rows = index
        .query(&Query {
            since_ts: Some("2099".into()),
            ..Default::default()
        })
        .unwrap();
    assert_eq!(rows.iter().map(|e| e.seq).collect::<Vec<_>>(), [3, 2, 1]);
    let q = Query {
        kinds: Some(vec!["a".into()]),
        element: Some("E".into()),
        tail: Some(1),
        ..Default::default()
    };
    assert_eq!(index.query(&q).unwrap()[0].seq, 3);
    assert!(
        index
            .query(&Query {
                kinds: Some(vec![]),
                ..Default::default()
            })
            .unwrap()
            .is_empty()
    );
}
#[test]
fn groups_change_only_for_matching_new_rows_and_reducers_are_generic() {
    let root = fixture();
    let mut index = JournalIndex::open_at(root, "2098".into()).unwrap();
    let q = Query {
        hot: true,
        ..Default::default()
    };
    let keys = vec![vec!["payload.key".into()]];
    let first = index.changed_groups(&q, &keys, None).unwrap();
    assert_eq!(first["groups"].as_array().unwrap().len(), 1);
    let token: Token = serde_json::from_value(first["token"].clone()).unwrap();
    assert!(
        index.changed_groups(&q, &keys, Some(token)).unwrap()["groups"]
            .as_array()
            .unwrap()
            .is_empty()
    );
    assert_eq!(
        index
            .reduce(&q, &keys, &[], "count", &BTreeMap::new())
            .unwrap()[0]["value"],
        3
    );
}
#[test]
fn trims_old_timestamps_and_never_rereads_an_unchanged_tail() {
    let root = fixture();
    let mut index = JournalIndex::open_at(root, "2098".into()).unwrap();
    let before = index.tailed_rows;
    assert_eq!(index.refresh_at("2098".into()).unwrap(), 0);
    assert_eq!(index.tailed_rows, before);
    index.refresh_at("2099-01-03".into()).unwrap();
    assert_eq!(index.events.len(), 1);
    assert_eq!(index.folded("a")["count"], 1);
    assert_eq!(index.folded("b")["count"], 1);
}
#[test]
fn archived_hot_rows_are_cached_once_and_never_leak_into_live_only_queries() {
    let root = fixture();
    let live = Connection::open(root.join("runtime/events.db")).unwrap();
    let raw: String = live
        .query_row("SELECT data FROM journal_events WHERE seq=1", [], |r| {
            r.get(0)
        })
        .unwrap();
    live.execute("DELETE FROM journal_events WHERE seq=1", [])
        .unwrap();
    let archive = Connection::open(root.join("runtime/journal_archive.db")).unwrap();
    archive
        .execute_batch("CREATE TABLE journal_events(seq INTEGER PRIMARY KEY,ts TEXT,data TEXT)")
        .unwrap();
    archive
        .execute(
            "INSERT INTO journal_events VALUES(1,'2099-01-03T00:00:00.000Z',?)",
            [raw],
        )
        .unwrap();
    let mut index = JournalIndex::open(&root).unwrap();
    assert_eq!(
        index
            .query(&Query {
                hot: true,
                ..Default::default()
            })
            .unwrap()
            .len(),
        3
    );
    assert_eq!(index.query(&Query::default()).unwrap().len(), 2);
    assert_eq!(
        index
            .query(&Query {
                archive: true,
                min_seq: Some(1),
                ..Default::default()
            })
            .unwrap()
            .len(),
        3
    );
    assert_eq!(
        index
            .query(&Query {
                hot: true,
                kind_min_seq: BTreeMap::from([("a".into(), 2)]),
                ..Default::default()
            })
            .unwrap()
            .len(),
        2
    );
    let before = index.token();
    drop(index);
    let mut replaced = JournalIndex::open(&root).unwrap();
    assert_ne!(before.generation, replaced.token().generation);
    let result = replaced
        .changed_groups(
            &Query {
                hot: true,
                ..Default::default()
            },
            &[vec!["payload.key".into()]],
            Some(before),
        )
        .unwrap();
    assert_eq!(result["reset"], true);
}
#[test]
fn repeated_header_strings_share_ownership_and_trim_releases_them() {
    let root = std::env::temp_dir().join(format!("header-pool-{}", super::next_generation()));
    std::fs::create_dir_all(root.join("runtime")).unwrap();
    let db = rusqlite::Connection::open(root.join("runtime/events.db")).unwrap();
    db.execute_batch("CREATE TABLE journal_events(seq INTEGER PRIMARY KEY,ts TEXT,data TEXT)")
        .unwrap();
    for seq in 1..=2 {
        db.execute("INSERT INTO journal_events VALUES(?,'2999',?)",rusqlite::params![seq,serde_json::json!({"seq":seq,"ts":"2999","kind":"sample","agent":"role","run_id":"run","elements":["element","element"]}).to_string()]).unwrap();
    }
    let mut index = super::JournalIndex::open_at(&root, "2000".into()).unwrap();
    assert!(std::sync::Arc::ptr_eq(
        &index.events[&1].kind,
        &index.events[&2].kind
    ));
    assert!(std::sync::Arc::ptr_eq(
        index.events[&1].run_id.as_ref().unwrap(),
        index.events[&2].run_id.as_ref().unwrap()
    ));
    assert!(std::sync::Arc::ptr_eq(
        &index.events[&1].elements[0],
        &index.events[&2].elements[1]
    ));
    let weak = std::sync::Arc::downgrade(&index.events[&1].kind);
    assert_eq!(index.strings.len(), 4);
    index.refresh_at("3999".into()).unwrap();
    assert!(index.strings.is_empty());
    assert!(weak.upgrade().is_none());
    std::fs::remove_dir_all(root).unwrap();
}

#[test]
fn streamed_tail_failure_publishes_neither_rows_nor_interned_headers() {
    let root = fixture();
    let mut index = JournalIndex::open_at(&root, "2098".into()).unwrap();
    let strings = index.strings.len();
    let db = Connection::open(root.join("runtime/events.db")).unwrap();
    let valid = json!({"seq":4,"ts":"2099","kind":"new-kind","run_id":"new-run"}).to_string();
    db.execute("INSERT INTO journal_events VALUES(4,'2099',?)", [&valid])
        .unwrap();
    db.execute(
        "INSERT INTO journal_events VALUES(5,'2099','invalid JSON')",
        [],
    )
    .unwrap();
    assert!(index.refresh_at("2098".into()).is_err());
    assert_eq!(index.events.len(), 3);
    assert_eq!(index.last_seq, 3);
    assert_eq!(index.strings.len(), strings);
    db.execute(
        "UPDATE journal_events SET data=? WHERE seq=5",
        [json!({"seq":5,"ts":"2099","kind":"new-kind"}).to_string()],
    )
    .unwrap();
    assert_eq!(index.refresh_at("2098".into()).unwrap(), 2);
    assert_eq!(index.events.len(), 5);
    assert!(Arc::ptr_eq(&index.events[&4].kind, &index.events[&5].kind));
}
