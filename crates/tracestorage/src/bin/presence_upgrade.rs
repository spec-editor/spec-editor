use std::{path::Path, time::Instant};
fn main() {
    let args = std::env::args().collect::<Vec<_>>();
    let root = Path::new(args.get(1).expect("marked copy path"));
    tracestorage::storage::migration_safety::maintenance_copy(root)
        .expect("verified isolated copy required");
    let started = Instant::now();
    let mut store = tracestorage::storage::Store::create(root).expect("store");
    let rows = store.upgrade_presence().expect("verified upgrade");
    println!(
        "{}",
        serde_json::json!({"upgraded":rows,"verified":rows,"seconds":started.elapsed().as_secs_f64()})
    );
}
