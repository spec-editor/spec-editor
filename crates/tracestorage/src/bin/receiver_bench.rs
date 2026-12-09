//! Four OS-process clients, one owning writer; real normalized schema and receipts.
use serde::{Serialize, de::DeserializeOwned};
use serde_json::{Value, json};
use std::{
    io::{Read, Write},
    net::{TcpListener, TcpStream},
    path::Path,
    sync::Arc,
    time::{Duration, Instant},
};
use tracestorage::{
    Query, Result,
    journal_backend::{Append, JournalBackend, SqliteJournal},
    receiver::Writer,
    storage::Store,
};
fn send<T: Serialize>(socket: &mut TcpStream, value: &T) -> Result<()> {
    let bytes = serde_json::to_vec(value).map_err(|e| e.to_string())?;
    socket
        .write_all(&(bytes.len() as u32).to_be_bytes())
        .map_err(|e| e.to_string())?;
    socket.write_all(&bytes).map_err(|e| e.to_string())
}
fn receive<T: DeserializeOwned>(socket: &mut TcpStream) -> Result<T> {
    let mut size = [0; 4];
    socket.read_exact(&mut size).map_err(|e| e.to_string())?;
    let size = u32::from_be_bytes(size) as usize;
    if size > 8 * 1024 * 1024 {
        return Err("evaluation frame exceeds 8MiB".into());
    }
    let mut bytes = vec![0; size];
    socket.read_exact(&mut bytes).map_err(|e| e.to_string())?;
    serde_json::from_slice(&bytes).map_err(|e| e.to_string())
}
fn run() -> Result<Value> {
    let args: Vec<_> = std::env::args().collect();
    if args.get(1).is_some_and(|s| s == "worker") {
        let mut socket = TcpStream::connect(&args[2]).map_err(|e| e.to_string())?;
        socket.set_nodelay(true).map_err(|e| e.to_string())?;
        let count: usize = args[3].parse().map_err(|_| "invalid rows")?;
        let worker = &args[4];
        let mut timings = Vec::new();
        for n in 0..count {
            let request = Append {
                owner: Some("BENCH-leaf".into()),
                request_id: Some(format!("{worker}:{n}")),
                event: json!({"ts":"2026-10-18T22:00:00.123Z","kind":"bench/event","payload":{"producer":worker,"ordinal":n},"elements":["BENCH-leaf"],"run_id":worker,"parent_run_id":null,"agent":null,"env":"test"}),
            };
            let start = Instant::now();
            send(&mut socket, &request)?;
            let result: Result<tracestorage::receiver::Ack> = receive(&mut socket)?;
            let ack = result?;
            timings.push([
                start.elapsed().as_secs_f64() * 1000.,
                ack.queue_ms,
                ack.transaction_ms,
            ]);
        }
        return Ok(json!(timings));
    }
    let root = Path::new(args.get(1).ok_or("fresh evaluation root required")?);
    let n: usize = args
        .get(2)
        .map(|s| s.parse())
        .transpose()
        .map_err(|_| "invalid rows")?
        .unwrap_or(10000);
    if root.exists() || n == 0 {
        return Err("choose a fresh root and positive rows".into());
    }
    std::fs::create_dir_all(root).map_err(|e| e.to_string())?;
    std::fs::write(
        root.join(".native-core-copy.json"),
        "{\"synthetic\":true,\"task\":18}\n",
    )
    .map_err(|e| e.to_string())?;
    let mut store = Store::create(root)?;
    store.hierarchy(&[("BENCH-root".into(), "BENCH-leaf".into())])?;
    store.finish_migration()?;
    drop(store);
    let backend = SqliteJournal::open(root)?;
    let coalesce: u64 = std::env::var("TRACESTORAGE_RECEIVER_COALESCE_US")
        .unwrap_or("100".into())
        .parse()
        .map_err(|_| "invalid coalesce duration")?;
    let mut writer = Writer::start(backend, 64, 32, Duration::from_micros(coalesce))?;
    let listener = TcpListener::bind("127.0.0.1:0").map_err(|e| e.to_string())?;
    let address = listener.local_addr().map_err(|e| e.to_string())?;
    let client = Arc::new(writer.client());
    let server = std::thread::spawn(move || {
        let mut handlers = Vec::new();
        for _ in 0..4 {
            let (mut socket, _) = listener.accept().map_err(|e| e.to_string())?;
            socket.set_nodelay(true).map_err(|e| e.to_string())?;
            let client = client.clone();
            handlers.push(std::thread::spawn(move || {
                while let Ok(request) = receive::<Append>(&mut socket) {
                    let result = client
                        .try_append(request)
                        .and_then(|pending| pending.wait_profiled());
                    send(&mut socket, &result)?;
                }
                Ok::<_, String>(())
            }));
        }
        for handler in handlers {
            handler.join().map_err(|_| "handler panicked")??;
        }
        Ok::<_, String>(())
    });
    let started = Instant::now();
    let mut workers = Vec::new();
    for worker in 0..4 {
        workers.push(
            std::process::Command::new(std::env::current_exe().map_err(|e| e.to_string())?)
                .args([
                    "worker",
                    &address.to_string(),
                    &n.to_string(),
                    &worker.to_string(),
                ])
                .stdout(std::process::Stdio::piped())
                .spawn()
                .map_err(|e| e.to_string())?,
        );
    }
    let mut times = Vec::new();
    let mut failure = None;
    for worker in workers {
        let result = worker.wait_with_output().map_err(|e| e.to_string())?;
        if result.status.success() {
            times.extend(
                serde_json::from_slice::<Vec<[f64; 3]>>(&result.stdout)
                    .map_err(|e| e.to_string())?,
            );
        } else {
            failure = Some("client failed".to_owned());
        }
    }
    server.join().map_err(|_| "server panicked")??;
    writer.shutdown()?;
    if let Some(error) = failure {
        return Err(error);
    }
    let elapsed = started.elapsed().as_secs_f64();
    times.sort_by(|a, b| a[0].total_cmp(&b[0]));
    let mut phases = serde_json::Map::new();
    for (column, name) in [(1, "queue"), (2, "transaction")] {
        let mut values: Vec<_> = times.iter().map(|s| s[column]).collect();
        values.sort_by(f64::total_cmp);
        phases.insert(name.into(),json!({"p99_ms":values[values.len()*99/100],"maximum_ms":values[values.len()-1],"at_worst_append_ms":times.last().unwrap()[column]}));
    }
    let reader = SqliteJournal::open(root)?;
    let mut snapshot = reader.snapshot(
        Query {
            archive: true,
            ..Default::default()
        },
        "2026-10-01T00:00:00.000Z".into(),
    )?;
    let mut seen = std::collections::HashSet::new();
    let mut seq = 0;
    loop {
        let page = snapshot.read_page(512)?;
        if page.is_empty() {
            break;
        }
        for event in page {
            seq += 1;
            if event["seq"] != seq {
                return Err("publication gap or duplicate".into());
            }
            if !seen.insert((
                event["payload"]["producer"].clone(),
                event["payload"]["ordinal"].clone(),
            )) {
                return Err("duplicate producer payload".into());
            }
        }
    }
    if seen.len() != 4 * n || snapshot.watermark() != seq {
        return Err("lost producer payload or incorrect publication head".into());
    }
    Ok(
        json!({"writers":4,"events":seq,"seconds":elapsed,"events_per_second":times.len() as f64/elapsed,"p50_ms":times[times.len()/2][0],"p99_ms":times[times.len()*99/100][0],"maximum_ms":times[times.len()-1][0],"phases":phases,"coalesce_us":coalesce,"sequence_gap_duplicate_loss":0,"producer_payload_gap_duplicate_loss":0,"mode":"one Rust receiver, TCP loopback, normalized SQLite, 64 queued +32 active maximum, configurable coalesce, NORMAL durability, stable retry receipts"}),
    )
}
fn main() {
    match run() {
        Ok(value) => println!("{}", serde_json::to_string_pretty(&value).unwrap()),
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1)
        }
    }
}
