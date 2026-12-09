//! Resume only the content step of a completed copy-side event migration.
fn main() {
    let args = std::env::args().collect::<Vec<_>>();
    let result = (|| {
        if !(3..=4).contains(&args.len()) {
            return Err("usage: content_migrate INPUT_CAPTURE OUTPUT_COPY [BLOB_LIMIT]".into());
        }
        let limit = args
            .get(3)
            .map(|s| s.parse::<usize>().map_err(|e| e.to_string()))
            .transpose()?;
        tracestorage::storage::content_migration::migrate(
            std::path::Path::new(&args[1]),
            std::path::Path::new(&args[2]),
            limit,
        )
    })();
    match result {
        Ok(report) => println!("{}", serde_json::to_string_pretty(&report).unwrap()),
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
    }
}
