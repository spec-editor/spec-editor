use std::{collections::HashMap, path::Path};
fn run(args: &[String]) -> Result<tracestorage::storage::migration::Report, String> {
    if args.len() < 4 {
        return Err("usage: migrate CAPTURE_COPY OUTPUT_COPY KIND_JSON [--producer-map FILE] [--limit N] [--retention-at RFC3339]".into());
    }
    let kinds = serde_json::from_slice(&std::fs::read(&args[3]).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    let mut owners = HashMap::new();
    let mut limit = None;
    let mut at = None;
    let mut i = 4;
    while i < args.len() {
        let value = args
            .get(i + 1)
            .ok_or_else(|| format!("{} requires a value", args[i]))?;
        match args[i].as_str() {
            "--producer-map" => {
                let map: serde_json::Value =
                    serde_json::from_slice(&std::fs::read(value).map_err(|e| e.to_string())?)
                        .map_err(|e| e.to_string())?;
                owners = serde_json::from_value(map.get("owners").unwrap_or(&map).clone())
                    .map_err(|e| e.to_string())?;
            }
            "--limit" => {
                limit = Some(
                    value
                        .parse()
                        .map_err(|_| "--limit requires an unsigned integer")?,
                )
            }
            "--retention-at" => {
                at = Some(
                    chrono::DateTime::parse_from_rfc3339(value)
                        .map_err(|_| "--retention-at requires RFC3339")?
                        .timestamp_millis(),
                )
            }
            other => return Err(format!("unknown argument {other}")),
        }
        i += 2;
    }
    tracestorage::storage::migration::migrate(
        Path::new(&args[1]),
        Path::new(&args[2]),
        kinds,
        owners,
        limit,
        at,
    )
}
fn main() {
    match run(&std::env::args().collect::<Vec<_>>()) {
        Ok(report) => println!(
            "{}",
            serde_json::to_string_pretty(&report).expect("serializable report")
        ),
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
    }
}
