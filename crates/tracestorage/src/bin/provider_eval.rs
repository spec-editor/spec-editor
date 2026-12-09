//! Disposable provider contract and four-process matched-journal benchmark.
use serde::{Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::{
    io::{BufRead, Read, Write},
    net::{TcpListener, TcpStream},
    path::{Path, PathBuf},
    sync::Arc,
    time::{Duration, Instant},
};
use tracestorage::{
    Query, Result,
    journal_backend::{Append, JournalBackend},
    provider_eval::{Engine, Journal, contract},
    receiver::Writer,
};
fn error(e: impl std::fmt::Display) -> String {
    e.to_string()
}
fn all() -> Query {
    Query {
        archive: true,
        min_seq: Some(0),
        ..Default::default()
    }
}
fn send<T: Serialize>(s: &mut TcpStream, value: &T) -> Result<()> {
    let b = serde_json::to_vec(value).map_err(error)?;
    s.write_all(&(b.len() as u32).to_be_bytes())
        .map_err(error)?;
    s.write_all(&b).map_err(error)
}
fn receive<T: DeserializeOwned>(s: &mut TcpStream) -> Result<T> {
    let mut n = [0; 4];
    s.read_exact(&mut n).map_err(error)?;
    let n = u32::from_be_bytes(n) as usize;
    if n > 8 * 1024 * 1024 {
        return Err("frame exceeds 8 MiB".into());
    }
    let mut b = vec![0; n];
    s.read_exact(&mut b).map_err(error)?;
    serde_json::from_slice(&b).map_err(error)
}
fn request(id: &str, n: usize) -> Append {
    Append {
        owner: Some("E".into()),
        request_id: Some(id.into()),
        event: json!({"kind":"bench/event","ts":"2026-10-18T22:00:00.123Z","run_id":format!("{n:032x}"),"elements":["E"],"payload":{"ordinal":n,"producer":id.split(':').next().unwrap_or(id),"body":"x".repeat(256),"text":"Ω\u{0000}","account":"synthetic@example.test"}}),
    }
}
fn safe_fresh(root: &Path) -> Result<()> {
    let repo = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap();
    let parent = root
        .parent()
        .ok_or("root parent required")?
        .canonicalize()
        .map_err(error)?;
    let allowed = repo.join(".local/task18").canonicalize().map_err(error)?;
    if !parent.starts_with(allowed) || root.exists() {
        return Err("choose a fresh directory below Viz .local/task18".into());
    }
    Ok(())
}
fn size(root: &Path) -> Result<u64> {
    let mut n = 0;
    for e in std::fs::read_dir(root).map_err(error)? {
        let p = e.map_err(error)?.path();
        if p.is_dir() {
            n += size(&p)?
        } else {
            n += p.metadata().map_err(error)?.len()
        }
    }
    Ok(n)
}
fn process_contract(root: &Path) -> Result<Value> {
    let path = root.join("provider");
    let result = std::process::Command::new(std::env::current_exe().map_err(error)?)
        .arg("lost-ack")
        .arg(&path)
        .output()
        .map_err(error)?;
    if !result.status.success() {
        return Err(format!(
            "lost-ACK child failed: {}",
            String::from_utf8_lossy(&result.stderr)
        ));
    }
    let backend = Journal::open(&path)?;
    let committed = backend.append_batch(vec![request("lost-ack", 999)])?;
    if committed[0]["seq"] != 602 {
        return Err("lost-ACK retry duplicated publication".into());
    }
    drop(backend);
    let mut child = std::process::Command::new(std::env::current_exe().map_err(error)?)
        .arg("pause")
        .arg(&path)
        .stdout(std::process::Stdio::piped())
        .spawn()
        .map_err(error)?;
    let mut line = String::new();
    std::io::BufReader::new(child.stdout.take().ok_or("missing child stdout")?)
        .read_line(&mut line)
        .map_err(error)?;
    if line.trim() != "staged" {
        let _ = child.kill();
        let _ = child.wait();
        return Err("child did not stage transaction".into());
    }
    child.kill().map_err(error)?;
    child.wait().map_err(error)?;
    let backend = Journal::open(&path)?;
    if backend
        .snapshot(all(), "2026-10-17T00:00:00.000Z".into())?
        .watermark()
        != 602
    {
        return Err("killed uncommitted writer advanced head".into());
    }
    if backend.append_batch(vec![request("after-kill", 1000)])?[0]["seq"] != 603 {
        return Err("killed writer left a gap or blocked admission".into());
    }
    Ok(
        json!({"commit_exit_before_reply":"passed","killed_uncommitted_writer":"passed","post_crash_append":"passed","final_head":603}),
    )
}
fn worker(args: &[String]) -> Result<Value> {
    let mut s = TcpStream::connect(&args[2]).map_err(error)?;
    s.set_nodelay(true).map_err(error)?;
    let count: usize = args[3].parse().map_err(error)?;
    let worker = &args[4];
    let mut times = Vec::new();
    for n in 0..count {
        let r = request(&format!("{worker}:{n}"), n);
        let start = Instant::now();
        send(&mut s, &r)?;
        let ack: Result<tracestorage::receiver::Ack> = receive(&mut s)?;
        let ack = ack?;
        times.push([
            start.elapsed().as_secs_f64() * 1000.,
            ack.queue_ms,
            ack.transaction_ms,
        ]);
    }
    Ok(json!(times))
}
fn benchmark(root: &Path, engine: Engine, count: usize, coalesce: u64) -> Result<Value> {
    if count == 0 || count > 1_000_000 || coalesce > 2000 {
        return Err("invalid benchmark bounds".into());
    }
    let mut salt = [0; 32];
    getrandom::fill(&mut salt).map_err(error)?;
    let backend = Journal::initialize(
        root,
        engine.clone(),
        &salt,
        &["E".into()],
        &["bench/event".into()],
    )?;
    let mut writer = Writer::start(backend, 64, 32, Duration::from_micros(coalesce))?;
    let listener = TcpListener::bind("127.0.0.1:0").map_err(error)?;
    let address = listener.local_addr().map_err(error)?;
    let client = Arc::new(writer.client());
    let server = std::thread::spawn(move || {
        let mut handlers = Vec::new();
        for _ in 0..4 {
            let (mut socket, _) = listener.accept().map_err(error)?;
            socket.set_nodelay(true).map_err(error)?;
            let client = client.clone();
            handlers.push(std::thread::spawn(move || {
                while let Ok(r) = receive::<Append>(&mut socket) {
                    let out = client.try_append(r).and_then(|p| p.wait_profiled());
                    send(&mut socket, &out)?;
                }
                Ok::<_, String>(())
            }));
        }
        for h in handlers {
            h.join().map_err(|_| "handler panicked")??;
        }
        Ok::<_, String>(())
    });
    let started = Instant::now();
    let mut children = Vec::new();
    for w in 0..4 {
        children.push(
            std::process::Command::new(std::env::current_exe().map_err(error)?)
                .args([
                    "worker",
                    &address.to_string(),
                    &count.to_string(),
                    &w.to_string(),
                ])
                .stdout(std::process::Stdio::piped())
                .spawn()
                .map_err(error)?,
        );
    }
    let mut times = Vec::new();
    for child in children {
        let out = child.wait_with_output().map_err(error)?;
        if !out.status.success() {
            return Err("producer failed".into());
        }
        times.extend(serde_json::from_slice::<Vec<[f64; 3]>>(&out.stdout).map_err(error)?);
    }
    server.join().map_err(|_| "server panicked")??;
    writer.shutdown()?;
    let seconds = started.elapsed().as_secs_f64();
    let backend = Journal::open(root)?;
    let mut snapshot = backend.snapshot(all(), "2026-10-17T00:00:00.000Z".into())?;
    let mut seen = std::collections::HashSet::new();
    let mut seq = 0;
    loop {
        let page = snapshot.read_page(512)?;
        if page.is_empty() {
            break;
        }
        for e in page {
            seq += 1;
            if e["seq"] != seq {
                return Err("publication gap".into());
            }
            if !seen.insert((
                e["payload"]["producer"].clone(),
                e["payload"]["ordinal"].clone(),
            )) {
                return Err("duplicate payload".into());
            }
        }
    }
    if seen.len() != 4 * count || snapshot.watermark() != seq {
        return Err("lost payload or incorrect watermark".into());
    }
    let scan_start = Instant::now();
    let mut s = backend.snapshot(all(), "2026-10-17T00:00:00.000Z".into())?;
    let mut rows = 0;
    loop {
        let p = s.read_page(512)?;
        if p.is_empty() {
            break;
        }
        rows += p.len();
    }
    let scan_seconds = scan_start.elapsed().as_secs_f64();
    let mut metrics = serde_json::Map::new();
    for (i, label) in [(0, "append"), (1, "queue"), (2, "transaction")] {
        let mut v: Vec<_> = times.iter().map(|r| r[i]).collect();
        v.sort_by(f64::total_cmp);
        metrics.insert(
            label.into(),
            json!({"p50_ms":v[v.len()/2],"p99_ms":v[v.len()*99/100],"max_ms":v[v.len()-1]}),
        );
    }
    Ok(
        json!({"engine":engine,"writers":4,"rows":rows,"events_per_second":(4*count)as f64/seconds,"seconds":seconds,"coalesce_us":coalesce,"queue_capacity":64,"active_batch_max":32,"timings":metrics,"scan_seconds":scan_seconds,"gap_duplicate_loss":0,"artifact_file_bytes":size(root)?,"limits":"Matched journal only. No FTS/typed operations/projection indexes. File bytes exclude PostgreSQL server storage. No power-loss hardware test."}),
    )
}
fn run() -> Result<Value> {
    let a: Vec<_> = std::env::args().collect();
    match a.get(1).map(String::as_str) {
        Some("worker") => return worker(&a),
        Some("lost-ack") => {
            Journal::open(Path::new(a.get(2).ok_or("root required")?))?
                .append_batch(vec![request("lost-ack", 999)])?;
            return Ok(json!({"committed":true}));
        }
        Some("pause") => {
            Journal::open(Path::new(a.get(2).ok_or("root required")?))?.pause_uncommitted()?;
            return Err("pause returned unexpectedly".into());
        }
        _ => {}
    }
    let root=PathBuf::from(a.get(3).ok_or("usage: provider_eval contract|bench sqlite|lmdb|redb|postgres fresh-root [pg-config] [rows] [coalesce-us]")?);
    safe_fresh(&root)?;
    let engine = match a.get(2).map(String::as_str) {
        Some("sqlite") => Engine::Sqlite,
        Some("lmdb") => Engine::Lmdb,
        Some("redb") => Engine::Redb,
        Some("postgres") => Engine::Postgres {
            config: PathBuf::from(a.get(4).ok_or("PG config required")?),
        },
        _ => return Err("unknown engine".into()),
    };
    match a.get(1).map(String::as_str) {
        Some("contract") => {
            let mut out = contract(engine, &root)?;
            out["process_checks"] = process_contract(&root)?;
            Ok(out)
        }
        Some("replay") => {
            let offset = if matches!(engine, Engine::Postgres { .. }) {
                5
            } else {
                4
            };
            let input = Path::new(a.get(offset).ok_or("isolated source capture required")?);
            let mut value = tracestorage::provider_eval::replay(&root, engine, input)?;
            value["artifact_file_bytes"] = json!(size(&root)?);
            Ok(value)
        }
        Some("bench") => {
            let offset = if matches!(engine, Engine::Postgres { .. }) {
                5
            } else {
                4
            };
            let n = a
                .get(offset)
                .map(|s| s.parse::<usize>())
                .transpose()
                .map_err(error)?
                .unwrap_or(10000);
            let us = a
                .get(offset + 1)
                .map(|s| s.parse::<u64>())
                .transpose()
                .map_err(error)?
                .unwrap_or(100);
            benchmark(&root, engine, n, us)
        }
        _ => Err("unknown command".into()),
    }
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
