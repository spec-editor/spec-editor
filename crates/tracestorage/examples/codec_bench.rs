use rusqlite::Connection;
use serde_json::{Value, json};
use std::{collections::HashMap, time::Instant};
use tracestorage::storage::codec;
fn main() {
    let input = std::env::args().nth(1).expect("copied events.db");
    let db =
        Connection::open_with_flags(input, rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY).unwrap();
    let mut st = db
        .prepare("SELECT data FROM journal_events ORDER BY seq DESC LIMIT 10000")
        .unwrap();
    let values: Vec<Value> = st
        .query_map([], |r| r.get::<_, String>(0))
        .unwrap()
        .map(|s| serde_json::from_str::<Value>(&s.unwrap()).unwrap()["payload"].clone())
        .collect();
    let mut results = Vec::new();
    for name in [
        "json",
        "messagepack",
        "cbor",
        "dictionary-messagepack-v1",
        "dictionary-messagepack",
    ] {
        let start = Instant::now();
        let mut bytes = 0;
        let mut mismatch = 0;
        let mut dict = HashMap::<String, i64>::new();
        let mut strings = Vec::new();
        for v in &values {
            let (b, out) = match name {
                "json" => {
                    let b = serde_json::to_vec(v).unwrap();
                    let out = serde_json::from_slice(&b).unwrap();
                    (b, out)
                }
                "messagepack" => {
                    let b = rmp_serde::to_vec_named(v).unwrap();
                    let out = rmp_serde::from_slice(&b).unwrap();
                    (b, out)
                }
                "cbor" => {
                    let mut b = Vec::new();
                    ciborium::into_writer(v, &mut b).unwrap();
                    let out = ciborium::from_reader(b.as_slice()).unwrap();
                    (b, out)
                }
                _ => {
                    let mut dictionary = |s: &str| {
                        if let Some(i) = dict.get(s) {
                            return Ok(*i);
                        }
                        let id = strings.len() as i64;
                        strings.push(s.to_owned());
                        dict.insert(s.to_owned(), id);
                        Ok(id)
                    };
                    let b = if name == "dictionary-messagepack-v1" {
                        codec::encode_legacy(v, &mut dictionary)
                    } else {
                        codec::encode(v, &mut dictionary)
                    }
                    .unwrap();
                    let out = codec::decode(&b, &mut |i| Ok(strings[i as usize].clone())).unwrap();
                    (b, out)
                }
            };
            bytes += b.len();
            if out != *v {
                mismatch += 1
            }
        }
        let dictionary_bytes: usize = strings.iter().map(|s| s.len() + 16).sum();
        results.push(json!({"codec":name,"events":values.len(),"payload_bytes":bytes,"dictionary_bytes":dictionary_bytes,"total_bytes":bytes+dictionary_bytes,"roundtrip_mismatches":mismatch,"seconds":start.elapsed().as_secs_f64()}));
    }
    println!("{}", serde_json::to_string_pretty(&results).unwrap());
}
