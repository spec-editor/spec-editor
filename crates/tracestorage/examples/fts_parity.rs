//! Independent legacy-shaped FTS rebuild over captured domain history.
use rusqlite::{Connection, params};
use serde_json::{Value, json};
use std::{
    collections::{HashMap, HashSet},
    path::Path,
    time::Instant,
};
use tracestorage::storage::{Class, Kind, Store};
fn main() {
    let a: Vec<_> = std::env::args().collect();
    let input = Path::new(&a[1]);
    let mut store = Store::open(Path::new(&a[2])).unwrap();
    let kinds: HashMap<String, Kind> =
        serde_json::from_slice(&std::fs::read(&a[3]).unwrap()).unwrap();
    let queries: Vec<String> = serde_json::from_slice(&std::fs::read(&a[4]).unwrap()).unwrap();
    let reference = Connection::open(&a[5]).unwrap();
    reference.execute_batch("PRAGMA journal_mode=WAL;PRAGMA synchronous=NORMAL;CREATE VIRTUAL TABLE events USING fts5(seq UNINDEXED,ts UNINDEXED,kind,agent,elements,payload_text);BEGIN;").unwrap();
    let started = Instant::now();
    let mut seen = HashSet::new();
    let mut count = 0;
    let mut cutoff = 0;
    for name in ["journal_archive.db", "events.db"] {
        let db = Connection::open_with_flags(
            input.join("runtime").join(name),
            rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
        )
        .unwrap();
        let mut st = db
            .prepare("SELECT data FROM journal_events ORDER BY seq")
            .unwrap();
        for row in st.query_map([], |r| r.get::<_, String>(0)).unwrap() {
            let mut v: Value = serde_json::from_str(&row.unwrap()).unwrap();
            let kind = v["kind"].as_str().unwrap();
            let seq = v["seq"].as_i64().unwrap();
            cutoff = cutoff.max(seq);
            if !seen.insert(seq) {
                continue;
            }
            if kinds.get(kind).is_some_and(|k| k.class == Class::Telemetry) {
                continue;
            }
            store.sanitize(&mut v);
            let elements = v["elements"]
                .as_array()
                .map(|xs| {
                    xs.iter()
                        .filter_map(Value::as_str)
                        .collect::<Vec<_>>()
                        .join(",")
                })
                .unwrap_or_default();
            reference.execute("INSERT INTO events(seq,ts,kind,agent,elements,payload_text)VALUES(?,?,?,?,?,?)",params![seq,v["ts"].as_str(),v["kind"].as_str(),v["agent"].as_str(),elements,v["payload"].to_string()]).unwrap();
            count += 1;
        }
    }
    let mut historical_documents = 0;
    let fts = input.join("journal/fts.sqlite");
    if fts.metadata().is_ok_and(|m| m.len() > 0) {
        let db =
            Connection::open_with_flags(fts, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY).unwrap();
        let mut statement = db
            .prepare("SELECT seq,ts,kind,agent,elements,payload_text FROM events ORDER BY rowid")
            .unwrap();
        for row in statement
            .query_map([], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, String>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, Option<String>>(3)?,
                    r.get::<_, Option<String>>(4)?,
                    r.get::<_, Option<String>>(5)?,
                ))
            })
            .unwrap()
        {
            let (seq, ts, kind, agent, elements, payload) = row.unwrap();
            if seq > cutoff
                || seen.contains(&seq)
                || kinds
                    .get(&kind)
                    .is_some_and(|k| k.class == Class::Telemetry)
            {
                continue;
            }
            seen.insert(seq);
            let subjects: Vec<_> = elements
                .as_deref()
                .unwrap_or("")
                .split(',')
                .filter(|s| !s.is_empty())
                .collect();
            let payload: Value =
                serde_json::from_str(payload.as_deref().filter(|s| !s.is_empty()).unwrap_or("{}"))
                    .unwrap();
            let mut value = json!({"seq":seq,"ts":ts,"kind":kind,"agent":agent.filter(|s|!s.is_empty()),"elements":subjects,"payload":payload});
            store.sanitize(&mut value);
            let elements = value["elements"]
                .as_array()
                .unwrap()
                .iter()
                .map(|v| v.as_str().unwrap())
                .collect::<Vec<_>>()
                .join(",");
            reference.execute("INSERT INTO events(seq,ts,kind,agent,elements,payload_text)VALUES(?,?,?,?,?,?)",params![seq,value["ts"].as_str(),value["kind"].as_str(),value["agent"].as_str(),elements,value["payload"].to_string()]).unwrap();
            count += 1;
            historical_documents += 1;
        }
    }
    reference
        .execute_batch("COMMIT;PRAGMA wal_checkpoint(TRUNCATE)")
        .unwrap();
    let build_seconds = started.elapsed().as_secs_f64();
    let mut rows = Vec::new();
    let mut differences = 0;
    for q in queries {
        let quoted = q
            .replace('"', " ")
            .split_whitespace()
            .map(|s| format!("\"{s}\""))
            .collect::<Vec<_>>()
            .join(" ");
        let t = Instant::now();
        let expected:Vec<i64>=reference.prepare("SELECT seq FROM events WHERE events MATCH ? ORDER BY bm25(events),seq DESC LIMIT 20").unwrap().query_map([&quoted],|r|r.get(0)).unwrap().map(Result::unwrap).collect();
        let reference_ms = t.elapsed().as_secs_f64() * 1000.;
        let t = Instant::now();
        let actual: Vec<_> = store
            .search(&q, 20)
            .unwrap()
            .into_iter()
            .map(|v| v["seq"].as_i64().unwrap())
            .collect();
        let native_ms = t.elapsed().as_secs_f64() * 1000.;
        if expected != actual {
            differences += 1
        }
        rows.push(json!({"query":q,"expected":expected,"actual":actual,"reference_ms":reference_ms,"native_ms":native_ms}));
    }
    println!("{}",serde_json::to_string_pretty(&json!({"domain_documents":count,"historical_documents":historical_documents,"capture_cutoff":cutoff,"build_seconds":build_seconds,"reference_bytes":std::fs::metadata(&a[5]).unwrap().len(),"differences":differences,"queries":rows,"scope":"canonical domain journal plus preserved FTS-only domain history through the journal capture watermark; identical legacy index duplicates collapsed; privacy aliases normalized with store salt"})).unwrap());
    assert_eq!(differences, 0);
}
