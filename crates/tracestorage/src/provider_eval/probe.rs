use super::*;
use crate::journal_backend::{SqliteJournal, fold_snapshot};

pub fn all() -> Query {
    Query {
        archive: true,
        min_seq: Some(0),
        ..Default::default()
    }
}
pub fn request(id: &str, n: usize) -> Append {
    Append {
        owner: Some("E".into()),
        request_id: Some(id.into()),
        event: json!({"kind":"eval/event","ts":"2026-10-18T22:00:00.123Z","run_id":format!("run-{}",n%3),"agent":"a\u{0000}b","elements":["SUBJECT"],"payload":{"ordinal":n,"text":"case Ω\u{0000}line\nend","account":"Test.User@example.test","null":null,"empty":""}}),
    }
}
fn check(yes: bool, message: &str) -> Result<()> {
    if yes { Ok(()) } else { Err(message.into()) }
}
fn collect(mut s: Box<dyn Snapshot>) -> Result<Vec<Value>> {
    let mut out = Vec::new();
    loop {
        let page = s.read_page(17)?;
        if page.is_empty() {
            return Ok(out);
        }
        out.extend(page);
    }
}
/// Every engine is compared with normalized SQLite's existing public contract.
/// The synthetic model/classifications are fixed; no Source module is imported.
pub fn contract(engine: Engine, root: &Path) -> Result<Value> {
    std::fs::create_dir(root).map_err(error)?;
    let reference = root.join("normalized-reference");
    let mut store = Store::create(&reference)?;
    store.hierarchy(&[("ROOT".into(), "E".into()), ("ROOT".into(), "F".into())])?;
    store.finish_migration()?;
    drop(store);
    let conn = rusqlite::Connection::open_with_flags(
        crate::storage::path(&reference),
        rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
    )
    .map_err(error)?;
    let salt: Vec<u8> = conn
        .query_row("SELECT value FROM store_meta WHERE key='salt'", [], |r| {
            r.get(0)
        })
        .map_err(error)?;
    drop(conn);
    let backend = Journal::initialize(
        &root.join("provider"),
        engine.clone(),
        &salt,
        &["E".into(), "F".into()],
        &[],
    )?;
    let sqlite = SqliteJournal::open(&reference)?;
    let cutoff = "2026-10-17T00:00:00.000Z".to_owned();
    let mut before = backend.snapshot(all(), cutoff.clone())?;
    let mut expected = Vec::new();
    for start in (0..600).step_by(150) {
        let mut batch: Vec<_> = (start..start + 150)
            .map(|n| request(&format!("r{n}"), n))
            .collect();
        batch[0].event["payload"]["exact"] =
            serde_json::from_str("[1.2300,1e+09,184467440737095516160000]").unwrap();
        let a = sqlite.append_batch(batch.clone())?;
        let b = backend.append_batch(batch.clone())?;
        check(encode(&a)? == encode(&b)?, "exact append JSON differs")?;
        check(
            backend.append_batch(batch.clone())? == b,
            "stable retry changed output",
        )?;
        check(
            sqlite.append_batch(batch)? == a,
            "reference retry changed output",
        )?;
        expected.extend(a);
    }
    check(
        before.watermark() == 0 && before.read_page(1)?.is_empty(),
        "later commits entered pinned snapshot",
    )?;
    drop(before);
    for b in [
        &backend as &dyn JournalBackend,
        &sqlite as &dyn JournalBackend,
    ] {
        let mut conflict = request("r1", 1);
        conflict.event["payload"]["ordinal"] = json!(false);
        check(
            b.append_batch(vec![request("atomic", 700), conflict])
                .is_err(),
            "conflicting retry accepted",
        )?;
        let mut bad = request("bad-owner", 0);
        bad.owner = Some("ROOT".into());
        check(
            b.append_batch(vec![request("atomic", 700), bad]).is_err(),
            "nonleaf owner accepted",
        )?;
        let mut observation = request("bad-observation", 0);
        observation.event["observation"] = json!({"element_id":"F"});
        check(
            b.append_batch(vec![observation]).is_err(),
            "observation owner mismatch accepted",
        )?;
        check(
            b.snapshot(all(), cutoff.clone())?.watermark() == 600,
            "failed batch advanced head",
        )?;
    }
    check(
        backend.snapshot(Query::default(), cutoff.clone()).is_err(),
        "unsupported view silently accepted",
    )?;
    check(
        backend
            .snapshot(
                Query {
                    archive: true,
                    ..Default::default()
                },
                cutoff.clone(),
            )
            .is_err(),
        "implicit hot-window selection silently treated as full history",
    )?;
    for query in [
        all(),
        Query {
            kinds: Some(vec!["eval/event".into()]),
            run_id: Some("run-1".into()),
            element: Some("SUBJECT".into()),
            min_seq: Some(11),
            max_seq: Some(549),
            ..all()
        },
        Query {
            kinds: Some(vec![]),
            ..all()
        },
        Query {
            seqs: Some(vec![500, 1, 17, 600, 17]),
            ..all()
        },
        Query {
            element: Some("E".into()),
            ..all()
        },
    ] {
        let a = sqlite.snapshot(query.clone(), cutoff.clone())?;
        let b = backend.snapshot(query, cutoff.clone())?;
        check(a.watermark() == b.watermark(), "filtered watermark differs")?;
        check(
            encode(&collect(a)?)? == encode(&collect(b)?)?,
            "paged selection differs",
        )?;
    }
    check(
        collect(backend.snapshot(all(), cutoff.clone())?)? == expected,
        "full history differs",
    )?;
    let recipe=serde_json::from_value(json!({"initial":{"last_seq":0},"rules":[{"when":true,"updates":[{"table":"counts","key":{"path":"run_id"},"value":1,"op":"count"}]}]})).map_err(error)?;
    check(
        fold_snapshot(
            sqlite.snapshot(all(), cutoff.clone())?.as_mut(),
            &recipe,
            json!({"last_seq":0}),
        )? == fold_snapshot(
            backend.snapshot(all(), cutoff.clone())?.as_mut(),
            &recipe,
            json!({"last_seq":0}),
        )?,
        "portable fold differs",
    )?;
    check(
        backend.signals()?.len() == 1,
        "unknown-kind signal duplicated",
    )?;
    let mut plain = request("plain-null", 998);
    plain.owner = None;
    plain.event["elements"] = json!(["E"]);
    check(
        sqlite.append_batch(vec![plain.clone()])? == backend.append_batch(vec![plain])?,
        "NULL owner was inferred from subjects",
    )?;
    let mut snapshot = backend.snapshot(all(), cutoff)?;
    check(
        snapshot.read_page(0).is_err() && snapshot.read_page(2049).is_err(),
        "page bounds ignored",
    )?;
    check(
        backend.append_batch(vec![]).is_err()
            && backend
                .append_batch(vec![request("oversize", 0); 257])
                .is_err(),
        "batch bounds ignored",
    )?;
    drop(snapshot);
    drop(backend);
    drop(sqlite);
    let reopened = Journal::open(&root.join("provider"))?;
    check(
        reopened.append_batch(vec![request("r1", 1)])?[0]["seq"] == 2,
        "receipt did not survive reopen",
    )?;
    Ok(
        json!({"engine":engine,"parity_rows":600,"final_head":601,"passed":true,"checks":["exact JSON and privacy","nullable/explicit/subject ownership","atomic batch refusal","retry conflict and durable receipts","pinned snapshots","bounded pages","filtered selections","portable fold","one signal per unknown kind","process-handle reopen"],"limits":"Journal-only. No FTS, typed operations, producer/current-model updates, retention, migration or full Source callers."}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn embedded_engines_match_normalized_public_contract() {
        for (n, engine) in [Engine::Sqlite, Engine::Lmdb, Engine::Redb]
            .into_iter()
            .enumerate()
        {
            let root = std::env::temp_dir().join(format!(
                "provider-contract-{}-{}-{n}",
                std::process::id(),
                crate::next_generation()
            ));
            assert!(
                contract(engine, &root).unwrap()["passed"]
                    .as_bool()
                    .unwrap()
            );
            std::fs::remove_dir_all(root).unwrap();
        }
    }
    #[test]
    fn historical_import_rolls_back_and_respects_inclusive_ranges() {
        for (n, engine) in [Engine::Sqlite, Engine::Lmdb, Engine::Redb]
            .into_iter()
            .enumerate()
        {
            let root = std::env::temp_dir().join(format!(
                "provider-history-{}-{}-{n}",
                std::process::id(),
                crate::next_generation()
            ));
            let backend = Journal::initialize(&root, engine, &[7; 32], &["E".into()], &[]).unwrap();
            let record = |seq| json!({"seq":seq,"kind":"historical/domain","ts":"2026-10-17T00:00:00.000Z","payload":{"arbitrary":true}});
            backend
                .import_history(vec![record(100), record(102)])
                .unwrap();
            assert!(
                backend
                    .import_history(vec![record(104), record(103)])
                    .is_err()
            );
            let cutoff = "2026-10-17T00:00:00.000Z".to_owned();
            let mut view = backend
                .snapshot(
                    Query {
                        min_seq: Some(102),
                        max_seq: Some(102),
                        ..all()
                    },
                    cutoff.clone(),
                )
                .unwrap();
            assert_eq!(view.watermark(), 102);
            assert_eq!(view.read_page(256).unwrap(), vec![record(102)]);
            assert!(view.read_page(256).unwrap().is_empty());
            drop(view);
            let mut reversed = backend
                .snapshot(
                    Query {
                        min_seq: Some(102),
                        max_seq: Some(100),
                        ..all()
                    },
                    cutoff,
                )
                .unwrap();
            assert!(reversed.read_page(256).unwrap().is_empty());
            drop(reversed);
            drop(backend);
            std::fs::remove_dir_all(root).unwrap();
        }
    }
}
