use serde_json::{Value, json};
use std::{path::Path, time::Instant};
use tracestorage::storage::Store;
fn main() {
    if let Err(e) = run() {
        eprintln!("{e}");
        std::process::exit(1)
    }
}
fn run() -> Result<(), String> {
    let a: Vec<_> = std::env::args().collect();
    let root = Path::new(a.get(1).ok_or("output path required")?);
    let n: usize = a.get(2).map(|s| s.parse().unwrap()).unwrap_or(10000);
    if let Some(worker) = a.get(3) {
        let mut s = Store::open(root)?;
        let mut times = Vec::new();
        for i in 0..n {
            let t = Instant::now();
            let (_,phases)=s.append_journal_timed(json!({"ts":"2026-10-18T22:00:00.123Z","kind":"bench/event","payload":{"producer":worker,"ordinal":i},"elements":["BENCH-leaf"],"run_id":worker,"parent_run_id":null,"agent":null,"env":"test"}),"BENCH-leaf")?;
            times.push([
                t.elapsed().as_secs_f64() * 1000.0,
                phases[0],
                phases[1],
                phases[2],
            ]);
        }
        println!("{}", json!(times));
        return Ok(());
    }
    if tracestorage::storage::path(root).exists() {
        return Err("benchmark requires a fresh output path".into());
    }
    let mut s = Store::create(root)?;
    s.hierarchy(&[("BENCH-root".into(), "BENCH-leaf".into())])?;
    s.finish_migration()?;
    drop(s);
    let t = Instant::now();
    let mut children = Vec::new();
    for worker in 0..4 {
        children.push(
            std::process::Command::new(std::env::current_exe().unwrap())
                .arg(root)
                .arg(n.to_string())
                .arg(worker.to_string())
                .stdout(std::process::Stdio::piped())
                .spawn()
                .map_err(|e| e.to_string())?,
        )
    }
    let mut samples = Vec::<[f64; 4]>::new();
    // Reap every producer even if one refuses admission. A failed diagnostic
    // must not leave other benchmark writers running into the next experiment.
    let mut failure = None;
    for c in children {
        match c.wait_with_output() {
            Ok(o) if o.status.success() => match serde_json::from_slice::<Vec<[f64; 4]>>(&o.stdout)
            {
                Ok(values) => samples.extend(values),
                Err(error) => failure = Some(error.to_string()),
            },
            Ok(_) => failure = Some("worker failed".into()),
            Err(error) => failure = Some(error.to_string()),
        }
    }
    if let Some(error) = failure {
        return Err(error);
    }
    let seconds = t.elapsed().as_secs_f64();
    samples.sort_by(|a, b| a[0].total_cmp(&b[0]));
    let ms: Vec<_> = samples.iter().map(|s| s[0]).collect();
    let worst = samples.last().unwrap();
    let mut phases = serde_json::Map::new();
    for (column, name) in [(1, "admission"), (2, "normalize_verify"), (3, "commit")] {
        let mut values: Vec<_> = samples.iter().map(|s| s[column]).collect();
        values.sort_by(f64::total_cmp);
        phases.insert(name.into(),json!({"p99_ms":values[values.len()*99/100],"maximum_ms":values[values.len()-1],"at_worst_append_ms":worst[column]}));
    }
    let db = Store::readonly(root)?;
    let counts: (i64, i64, i64, i64) = db
        .query_row(
            "SELECT COUNT(*),COUNT(DISTINCT seq),MIN(seq),MAX(seq) FROM events WHERE stream=0",
            [],
            |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
        )
        .map_err(|e| e.to_string())?;
    if counts != (4 * n as i64, 4 * n as i64, 1, 4 * n as i64) {
        return Err(format!("sequence integrity failure: {counts:?}"));
    }
    drop(db);
    let mut reader = Store::open(root)?;
    let mut query = tracestorage::storage::query::RuntimeQuery {
        limit: 2048,
        ..Default::default()
    };
    let mut producers = std::collections::HashSet::new();
    loop {
        let page = reader.runtime_query(&query)?;
        let events = page["events"]
            .as_array()
            .ok_or("invalid verification page")?;
        if events.is_empty() {
            break;
        }
        for event in events {
            let payload = &event["record"]["payload"];
            let worker = payload["producer"].as_str().ok_or("missing producer")?;
            let ordinal = payload["ordinal"].as_u64().ok_or("missing ordinal")?;
            if worker.parse::<usize>().map_err(|e| e.to_string())? >= 4
                || ordinal >= n as u64
                || !producers.insert((worker.to_owned(), ordinal))
            {
                return Err("producer payload loss or duplication".into());
            }
        }
        query.before_id = page["next_before_id"].as_i64();
    }
    if producers.len() != 4 * n {
        return Err("producer payload count mismatch".into());
    }
    let report: Value = json!({"phases":phases,"writers":4,"events":counts.0,"seconds":seconds,"events_per_second":ms.len()as f64/seconds,"p50_ms":ms[ms.len()/2],"p99_ms":ms[ms.len()*99/100],"maximum_ms":ms[ms.len()-1],"sequence_gap_duplicate_loss":0,"producer_payload_gap_duplicate_loss":0,"mode":std::env::var("TRACESTORAGE_WRITER_ADMISSION").unwrap_or("sqlite".into())});
    println!("{}", serde_json::to_string_pretty(&report).unwrap());
    Ok(())
}
