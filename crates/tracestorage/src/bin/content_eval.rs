//! Copy-only comparison of plain and dictionary zstd on historical content.
use serde_json::json;
use sha2::{Digest, Sha256};
use std::{
    fs,
    path::{Path, PathBuf},
    time::Instant,
};
use tracestorage::{
    Result,
    storage::{codec, migration_safety::captured_root},
};

fn files(root: &Path, output: &mut Vec<PathBuf>) -> Result<()> {
    for entry in fs::read_dir(root).map_err(|e| e.to_string())? {
        let entry = entry.map_err(|e| e.to_string())?;
        let kind = entry.file_type().map_err(|e| e.to_string())?;
        if kind.is_symlink() {
            return Err("Content evaluation refuses symlinks".into());
        }
        if kind.is_dir() {
            files(&entry.path(), output)?;
        } else if kind.is_file() {
            output.push(entry.path());
        }
    }
    Ok(())
}
fn read(path: &Path) -> Result<Vec<u8>> {
    let bytes = fs::read(path).map_err(|e| e.to_string())?;
    let name = path
        .file_name()
        .and_then(|s| s.to_str())
        .ok_or("Invalid content filename")?;
    if name.get(..64) != Some(codec::hex(&Sha256::digest(&bytes)).as_str()) {
        return Err("Captured content filename checksum mismatch".into());
    }
    Ok(bytes)
}
fn run(root: &Path) -> Result<serde_json::Value> {
    let (root, _) = captured_root(root)?;
    let output = root.join("task19-content-eval");
    fs::create_dir(&output).map_err(|e| e.to_string())?;
    let mut paths = vec![];
    for namespace in ["blobs", "assets"] {
        let dir = root.join("journal").join(namespace);
        if dir.is_dir() {
            files(&dir, &mut paths)?;
        }
    }
    paths.sort();
    let mut samples = vec![];
    let mut sample_bytes = 0;
    for path in &paths {
        let name = path.file_name().unwrap().to_string_lossy();
        if path.extension().is_some_and(|s| s == "md")
            && u8::from_str_radix(&name[..2], 16)
                .map_err(|e| e.to_string())?
                .is_multiple_of(5)
            && sample_bytes < 4 * 1024 * 1024
        {
            let raw = read(path)?;
            if raw.len() + sample_bytes <= 4 * 1024 * 1024 {
                sample_bytes += raw.len();
                samples.push(raw);
            }
        }
    }
    let mut candidates = vec![];
    for (level, dictionary_size) in [(3, 0), (6, 0), (3, 65536), (3, 131072)] {
        let train = Instant::now();
        let dictionary = if dictionary_size > 0 {
            zstd::dict::from_samples(&samples, dictionary_size).map_err(|e| e.to_string())?
        } else {
            vec![]
        };
        let training_seconds = train.elapsed().as_secs_f64();
        if !dictionary.is_empty() {
            fs::write(
                output.join(format!("dictionary-{dictionary_size}.zstd")),
                &dictionary,
            )
            .map_err(|e| e.to_string())?;
        }
        let mut encoder = zstd::bulk::Compressor::with_dictionary(level, &dictionary)
            .map_err(|e| e.to_string())?;
        let mut decoder =
            zstd::bulk::Decompressor::with_dictionary(&dictionary).map_err(|e| e.to_string())?;
        let started = Instant::now();
        let (
            mut raw_bytes,
            mut stored_bytes,
            mut markdown_bytes,
            mut markdown_stored,
            mut heldout_bytes,
            mut heldout_stored,
        ) = (0u64, 0u64, 0u64, 0u64, 0u64, 0u64);
        for path in &paths {
            let raw = read(path)?;
            let encoded = encoder.compress(&raw).map_err(|e| e.to_string())?;
            let decoded = decoder
                .decompress(&encoded, raw.len())
                .map_err(|e| e.to_string())?;
            if decoded != raw {
                return Err("Content evaluation round-trip divergence".into());
            }
            let stored = encoded.len().min(raw.len()) as u64;
            raw_bytes += raw.len() as u64;
            stored_bytes += stored;
            if path.extension().is_some_and(|s| s == "md") {
                markdown_bytes += raw.len() as u64;
                markdown_stored += stored;
                let name = path.file_name().unwrap().to_string_lossy();
                if !u8::from_str_radix(&name[..2], 16)
                    .map_err(|e| e.to_string())?
                    .is_multiple_of(5)
                {
                    heldout_bytes += raw.len() as u64;
                    heldout_stored += stored;
                }
            }
        }
        candidates.push(json!({"level":level,"dictionary_bytes":dictionary.len(),"training_seconds":training_seconds,"seconds_including_every_roundtrip":started.elapsed().as_secs_f64(),"files_verified":paths.len(),"raw_bytes":raw_bytes,"stored_bytes_including_dictionary":stored_bytes+dictionary.len() as u64,"markdown_raw_bytes":markdown_bytes,"markdown_stored_bytes":markdown_stored,"heldout_markdown_raw_bytes":heldout_bytes,"heldout_markdown_stored_bytes":heldout_stored,"dictionary_sha256":codec::hex(&Sha256::digest(&dictionary))}));
    }
    let report = json!({"training_sample_bytes":sample_bytes,"training_samples":samples.len(),"heldout":"markdown hashes whose first byte is not divisible by five; no held-out text enters training","candidates":candidates,"source_modified":false});
    fs::write(
        output.join("report.json"),
        serde_json::to_vec_pretty(&report).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;
    Ok(report)
}
fn main() {
    let root = std::env::args().nth(1).unwrap_or_default();
    match run(Path::new(&root)) {
        Ok(report) => println!("{}", serde_json::to_string_pretty(&report).unwrap()),
        Err(error) => {
            eprintln!("{error}");
            std::process::exit(1);
        }
    }
}
