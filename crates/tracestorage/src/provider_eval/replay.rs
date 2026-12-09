//! Full real-journal capture replay. Immutable source, bounded pages, no policies.
use super::*;
use sha2::{Digest, Sha256};
use std::time::Instant;

fn all() -> Query {
    Query {
        archive: true,
        min_seq: Some(0),
        ..Default::default()
    }
}
fn source(root: &Path) -> Result<crate::stream::Stream> {
    crate::stream::Stream::open_at(root, all(), "2026-10-17T00:00:00.000Z".into())
}
fn scan(mut view: Box<dyn Snapshot>) -> Result<(usize, [u8; 32])> {
    let mut count = 0;
    let mut xor = [0u8; 32];
    loop {
        let page = view.read_page(256)?;
        if page.is_empty() {
            break;
        }
        for value in page {
            let digest = Sha256::digest(encode(&value)?);
            for (a, b) in xor.iter_mut().zip(digest) {
                *a ^= b;
            }
            count += 1;
        }
    }
    Ok((count, xor))
}
pub fn replay(root: &Path, engine: Engine, input: &Path) -> Result<Value> {
    let repo = Path::new(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .unwrap()
        .parent()
        .unwrap();
    if !input
        .canonicalize()
        .map_err(error)?
        .starts_with(repo.join(".local").canonicalize().map_err(error)?)
    {
        return Err("replay input must be an isolated Viz .local capture".into());
    }
    let c = rusqlite::Connection::open_with_flags(
        crate::storage::path(input),
        rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
    )
    .map_err(error)?;
    let salt: Vec<u8> = c
        .query_row("SELECT value FROM store_meta WHERE key='salt'", [], |r| {
            r.get(0)
        })
        .map_err(error)?;
    let expected_rows: i64 = c
        .query_row("SELECT count(*) FROM events WHERE stream=0", [], |r| {
            r.get(0)
        })
        .map_err(error)?;
    drop(c);
    let backend = Journal::initialize(root, engine.clone(), &salt, &["E".into()], &[])?;
    let mut reference = source(input)?;
    let expected_head = reference.last_seq;
    let start = Instant::now();
    let mut count = 0;
    let mut min_seq = None;
    loop {
        let values = reference.read_values(256)?;
        if values.is_empty() {
            break;
        }
        if min_seq.is_none() {
            min_seq = values[0]["seq"].as_i64();
        }
        count += values.len();
        backend.import_history(values)?;
    }
    let load_seconds = start.elapsed().as_secs_f64();
    if count as i64 != expected_rows {
        return Err("replay did not include the entire reference journal".into());
    }
    drop(reference);
    // Compare every public value against a second pinned reference read.
    let mut reference = source(input)?;
    let mut candidate = backend.snapshot(all(), "2026-10-17T00:00:00.000Z".into())?;
    if candidate.watermark() != expected_head || reference.last_seq != expected_head {
        return Err("historical head mismatch".into());
    }
    let verify_start = Instant::now();
    let mut verified = 0;
    loop {
        let a = reference.read_values(256)?;
        let b = candidate.read_page(256)?;
        if encode(&a)? != encode(&b)? {
            return Err("historical exact-value parity differs".into());
        }
        if a.is_empty() {
            break;
        }
        verified += a.len();
    }
    if verified != count {
        return Err("historical record count mismatch".into());
    }
    let verify_seconds = verify_start.elapsed().as_secs_f64();
    drop(reference);
    drop(candidate);
    let low = min_seq.ok_or("empty historical capture")?;
    let mut measurements = Vec::new();
    let mut expected = None;
    for round in 0..2 {
        let threads = if round == 0 {
            vec![1, 2, 4, 8]
        } else {
            vec![8, 4, 2, 1]
        };
        for workers in threads {
            let mut views = Vec::new();
            let width = (expected_head - low + 1 + workers - 1) / workers;
            for worker in 0..workers {
                let q = Query {
                    min_seq: Some(low + worker * width),
                    max_seq: Some((low + (worker + 1) * width - 1).min(expected_head)),
                    ..all()
                };
                views.push(backend.snapshot(q, "2026-10-17T00:00:00.000Z".into())?);
            }
            let start = Instant::now();
            let mut total = 0;
            let mut digest = [0u8; 32];
            std::thread::scope(|scope| -> Result<()> {
                let jobs: Vec<_> = views
                    .into_iter()
                    .map(|view| scope.spawn(move || scan(view)))
                    .collect();
                for job in jobs {
                    let (n, x) = job.join().map_err(|_| "scan worker panicked")??;
                    total += n;
                    for (a, b) in digest.iter_mut().zip(x) {
                        *a ^= b;
                    }
                }
                Ok(())
            })?;
            if total != count {
                return Err("parallel historical count differs".into());
            }
            if let Some(expected) = expected {
                if digest != expected {
                    return Err("parallel historical digest differs".into());
                }
            } else {
                expected = Some(digest);
            }
            measurements.push(json!({"round":round,"workers":workers,"rows":total,"seconds":start.elapsed().as_secs_f64(),"digest":digest.iter().map(|b|format!("{b:02x}")).collect::<String>()}));
        }
    }
    Ok(
        json!({"engine":engine,"rows":count,"verified_rows":verified,"original_min_seq":low,"publication_head":expected_head,"load_seconds_including_normalized_source_read":load_seconds,"exact_verify_seconds":verify_seconds,"scans":measurements,"limits":"Journal only; historical import preserves original public values and applies no current policy. No historical receipts, owner indexes, FTS or operation port. Timed scans include common Rust JSON parse/encode/hash and exclude snapshot setup; OS cache is not flushed."}),
    )
}
