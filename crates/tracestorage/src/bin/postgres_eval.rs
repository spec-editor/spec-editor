//! Disposable PostgreSQL contract probe. No Source imports or live paths.
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    io::{BufRead, Write},
    path::Path,
};
use tracestorage::{
    Query, Result,
    journal_backend::{Append, JournalBackend, Snapshot, SqliteJournal, fold_snapshot},
    postgres_eval::{EvalConfig, PgJournal},
    storage::Store,
};
fn all() -> Query {
    Query {
        archive: true,
        min_seq: Some(0),
        ..Default::default()
    }
}
fn collect(mut s: Box<dyn Snapshot>) -> Result<Vec<Value>> {
    let mut values = Vec::new();
    loop {
        let page = s.read_page(17)?;
        if page.is_empty() {
            break;
        }
        values.extend(page);
    }
    Ok(values)
}
fn request(id: &str, ordinal: usize) -> Append {
    Append {
        owner: Some("E".into()),
        request_id: Some(id.into()),
        event: json!({"kind":"eval/event","ts":"2026-10-18T22:00:00.123Z","run_id":format!("run-{}",ordinal%3),"agent":"a\u{0000}b","elements":["SUBJECT"],"payload":{"ordinal":ordinal,"text":"case Ω\u{0000}line\nend","account":"Test.User@example.test","null":null,"empty":""}}),
    }
}
fn check(condition: bool, message: &str) -> Result<()> {
    if condition {
        Ok(())
    } else {
        Err(message.into())
    }
}
fn run() -> Result<Value> {
    let args: Vec<_> = std::env::args().collect();
    let config: EvalConfig = serde_json::from_slice(
        &std::fs::read(args.get(1).ok_or("config required")?).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;
    if args.get(2).is_some_and(|s| s == "commit-without-ack") {
        PgJournal::open(config)?.append_batch(vec![request("lost-ack", 999)])?;
        return Ok(json!({"committed":true,"ack_to_original_caller":false}));
    }
    if args.get(2).is_some_and(|s| s == "pause-before-commit") {
        // Validate the private evaluator receipt before opening a test-only SQL session.
        let _validated = PgJournal::open(config.clone())?;
        let mut client = postgres::Config::new()
            .host_path(&config.socket)
            .user("viz_eval")
            .dbname(&config.database)
            .connect(postgres::NoTls)
            .map_err(|e| e.to_string())?;
        let mut tx = client.transaction().map_err(|e| e.to_string())?;
        let head: i64 = tx
            .query_one(
                "SELECT head FROM journal_eval.publication WHERE id FOR UPDATE",
                &[],
            )
            .map_err(|e| e.to_string())?
            .get(0);
        tx.execute(
            "UPDATE journal_eval.publication SET head=$1 WHERE id",
            &[&(head + 1)],
        )
        .map_err(|e| e.to_string())?;
        let mut event = request("interrupted", 1234).event;
        event["seq"] = json!(head + 1);
        tx.execute(
            "INSERT INTO journal_eval.records VALUES($1,$2,$3)",
            &[
                &(head + 1),
                &b"E".as_slice(),
                &serde_json::to_vec(&event).unwrap(),
            ],
        )
        .map_err(|e| e.to_string())?;
        println!("ready");
        std::io::stdout().flush().map_err(|e| e.to_string())?;
        // Parent closes stdin after checking visibility and kills this process.
        let mut input = String::new();
        let _ = std::io::stdin().read_line(&mut input);
        return Err("parent failed to interrupt the staged transaction".into());
    }
    let root = Path::new(
        args.get(2)
            .ok_or("fresh SQLite reference directory required")?,
    );
    check(!root.exists(), "reference directory must be fresh")?;
    std::fs::create_dir_all(root).map_err(|e| e.to_string())?;
    std::fs::write(
        root.join(".native-core-copy.json"),
        "{\"synthetic\":true,\"task\":18}",
    )
    .map_err(|e| e.to_string())?;
    let mut store = Store::create(root)?;
    store.hierarchy(&[("ROOT".into(), "E".into()), ("ROOT".into(), "F".into())])?;
    store.finish_migration()?;
    let conn = rusqlite::Connection::open_with_flags(
        tracestorage::storage::path(root),
        rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
    )
    .map_err(|e| e.to_string())?;
    let salt: Vec<u8> = conn
        .query_row("SELECT value FROM store_meta WHERE key='salt'", [], |r| {
            r.get(0)
        })
        .map_err(|e| e.to_string())?;
    drop(conn);
    drop(store);
    let pg = PgJournal::initialize(
        config.clone(),
        &["E".into(), "F".into()],
        &HashMap::new(),
        &salt,
    )?;
    let sqlite = SqliteJournal::open(root)?;
    let cutoff = "2026-10-17T00:00:00.000Z".to_owned();
    let mut pg_before = pg.snapshot(all(), cutoff.clone())?;
    let mut sqlite_before = sqlite.snapshot(all(), cutoff.clone())?;
    let mut expected = Vec::new();
    for start in (0..600).step_by(150) {
        let mut batch: Vec<_> = (start..start + 150)
            .map(|n| request(&format!("r{n}"), n))
            .collect();
        // Keep decimal and exponent spelling, huge integers, missing/null/raw.
        batch[0].event["payload"]["exact"] =
            serde_json::from_str("[1.2300,1e+09,184467440737095516160000]").unwrap();
        let a = sqlite.append_batch(batch.clone())?;
        let b = pg.append_batch(batch.clone())?;
        check(a == b, "append reconstruction differs across backends")?;
        check(
            pg.append_batch(batch.clone())? == b,
            "PostgreSQL retry changed result",
        )?;
        check(
            sqlite.append_batch(batch)? == a,
            "SQLite retry changed result",
        )?;
        expected.extend(a);
    }
    check(
        pg_before.watermark() == 0 && sqlite_before.watermark() == 0,
        "empty snapshot head moved",
    )?;
    check(
        pg_before.read_page(1)?.is_empty() && sqlite_before.read_page(1)?.is_empty(),
        "later commits entered an old snapshot",
    )?;
    for backend in [&pg as &dyn JournalBackend, &sqlite as &dyn JournalBackend] {
        let mut conflict = request("r1", 1);
        conflict.event["payload"]["ordinal"] = json!(false);
        check(
            backend
                .append_batch(vec![request("atomic", 700), conflict])
                .is_err(),
            "conflicting retry was accepted",
        )?;
        let mut bad = request("bad-owner", 0);
        bad.owner = Some("ROOT".into());
        check(
            backend
                .append_batch(vec![request("atomic", 700), bad])
                .is_err(),
            "invalid owner was accepted",
        )?;
        check(
            backend.snapshot(all(), cutoff.clone())?.watermark() == 600,
            "failed batch advanced publication",
        )?;
    }
    check(
        pg.snapshot(Query::default(), cutoff.clone()).is_err(),
        "unsupported PostgreSQL selection silently accepted",
    )?;
    check(
        PgJournal::initialize(config.clone(), &["E".into()], &HashMap::new(), &salt).is_err(),
        "reinitialization overwrote an existing store",
    )?;
    let mut wrong = config.clone();
    wrong.database = "production".into();
    check(
        PgJournal::open(wrong).is_err(),
        "non-evaluation database was accepted",
    )?;
    let mut wrong = config.clone();
    wrong.token = "a".repeat(64);
    check(
        PgJournal::open(wrong).is_err(),
        "wrong evaluation receipt was accepted",
    )?;
    let cases = [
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
    ];
    for query in cases {
        let a = sqlite.snapshot(query.clone(), cutoff.clone())?;
        let b = pg.snapshot(query, cutoff.clone())?;
        check(a.watermark() == b.watermark(), "filtered watermark differs")?;
        check(collect(a)? == collect(b)?, "paged selection differs")?;
    }
    check(
        collect(pg.snapshot(all(), cutoff.clone())?)? == expected,
        "full history differs",
    )?;
    let recipe=serde_json::from_value(json!({"initial":{"last_seq":0},"rules":[{"when":true,"updates":[{"table":"counts","key":{"path":"run_id"},"value":1,"op":"count"}]}]})).map_err(|e|e.to_string())?;
    let mut a = sqlite.snapshot(all(), cutoff.clone())?;
    let mut b = pg.snapshot(all(), cutoff.clone())?;
    check(
        fold_snapshot(a.as_mut(), &recipe, json!({"last_seq":0}))?
            == fold_snapshot(b.as_mut(), &recipe, json!({"last_seq":0}))?,
        "portable fold differs",
    )?;
    check(
        pg.signals()?.len() == 1,
        "unknown-kind signal was duplicated",
    )?;
    let mut plain = request("plain-null-owner", 998);
    plain.owner = None;
    plain.event["elements"] = json!(["E"]);
    check(
        pg.append_batch(vec![plain.clone()])? == sqlite.append_batch(vec![plain])?,
        "plain journal NULL ownership differs",
    )?;
    // A process can commit and disappear before its caller sees an ACK.
    let child = std::process::Command::new(std::env::current_exe().map_err(|e| e.to_string())?)
        .args([&args[1], "commit-without-ack"])
        .output()
        .map_err(|e| e.to_string())?;
    check(child.status.success(), "lost-ACK subprocess failed")?;
    let ack = pg.append_batch(vec![request("lost-ack", 999)])?;
    check(
        ack[0]["seq"] == 602,
        "lost-ACK retry duplicated publication",
    )?;
    drop(pg);
    let pg = PgJournal::open(config.clone())?;
    check(
        pg.append_batch(vec![request("lost-ack", 999)])? == ack,
        "restart lost retry receipt",
    )?;
    let mut interrupted =
        std::process::Command::new(std::env::current_exe().map_err(|e| e.to_string())?)
            .args([&args[1], "pause-before-commit"])
            .stdin(std::process::Stdio::piped())
            .stdout(std::process::Stdio::piped())
            .spawn()
            .map_err(|e| e.to_string())?;
    let interrupted_result = (|| -> Result<()> {
        let mut ready = String::new();
        std::io::BufReader::new(interrupted.stdout.take().ok_or("child stdout missing")?)
            .read_line(&mut ready)
            .map_err(|e| e.to_string())?;
        check(ready == "ready\n", "child did not stage transaction")?;
        let during = pg.snapshot(all(), cutoff.clone())?;
        check(
            during.watermark() == 602 && collect(during)?.len() == 602,
            "uncommitted publication leaked into a snapshot",
        )?;
        check(
            pg.append_batch(vec![request("blocked", 1234)]).is_err(),
            "publication lock did not bound writer admission",
        )?;
        Ok(())
    })();
    let _ = interrupted.kill();
    let _ = interrupted.wait();
    interrupted_result?;
    check(
        pg.snapshot(all(), cutoff.clone())?.watermark() == 602,
        "interrupted transaction advanced publication",
    )?;
    // Four independently connected writers must publish one gap-free order.
    let jobs: Vec<_> = (0..4)
        .map(|producer| {
            let config = config.clone();
            std::thread::spawn(move || -> Result<()> {
                let backend = PgJournal::open(config)?;
                for n in 0..50 {
                    backend
                        .append_batch(vec![request(&format!("concurrent-{producer}-{n}"), n)])?;
                }
                Ok(())
            })
        })
        .collect();
    for job in jobs {
        job.join().map_err(|_| "writer panicked")??;
    }
    let final_values = collect(pg.snapshot(all(), cutoff.clone())?)?;
    check(
        final_values.len() == 802
            && final_values
                .iter()
                .enumerate()
                .all(|(i, v)| v["seq"] == i + 1),
        "concurrent publication is gapped or duplicated",
    )?;
    // Missing timestamp is generated once and retained by the retry receipt.
    let mut generated = request("generated-ts", 1000);
    generated.event.as_object_mut().unwrap().remove("ts");
    let first = pg.append_batch(vec![generated.clone()])?;
    check(
        first == pg.append_batch(vec![generated])?,
        "generated timestamp changed on retry",
    )?;
    Ok(
        json!({"backend":"PostgreSQL evaluation-only","parity_rows":600,"concurrent_connections":4,"concurrent_rows":200,"final_head":803,"checks":["atomic rollback","exact decimals/Unicode/NUL","salted privacy parity","subjects separate from owner","paged selection","portable fold","pinned repeatable-read snapshot","durable retry after process exit/reopen","gap-free multi-connection publication","generated timestamp retry","unknown kind signalled once"],"limits":"No FTS, operation stream, aggregates, hot/archive partitions, pushdown or performance equivalence. Not activated."}),
    )
}
fn main() {
    match run() {
        Ok(v) => println!("{}", serde_json::to_string_pretty(&v).unwrap()),
        Err(e) => {
            eprintln!("{e}");
            std::process::exit(1);
        }
    }
}
