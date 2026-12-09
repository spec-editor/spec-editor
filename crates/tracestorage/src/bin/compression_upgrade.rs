use std::{path::Path, time::Instant};
fn main() {
    let args = std::env::args().collect::<Vec<_>>();
    let root = Path::new(args.get(1).expect("marked copy path"));
    tracestorage::storage::migration_safety::maintenance_copy(root)
        .expect("verified isolated copy required");
    let started = Instant::now();
    let mut store = tracestorage::storage::Store::open(root).expect("completed Task 16 store");
    let report = store.compress_payloads().expect("verified zstd upgrade");
    let compression_seconds = started.elapsed().as_secs_f64();
    if args.iter().any(|v| v == "--vacuum") {
        store.vacuum().expect("compact copied database");
    }
    println!(
        "{}",
        serde_json::json!({"report":report,"compression_seconds":compression_seconds,"seconds":started.elapsed().as_secs_f64()})
    );
}
