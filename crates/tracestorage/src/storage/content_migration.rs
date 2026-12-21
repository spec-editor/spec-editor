//! Resumable, copy-only content import. A committed receipt pins the complete
//! input manifest and dictionary before any blob is imported. Idempotent blob
//! puts may precede a receipt update: a crash simply verifies them again.
use super::*;
use crate::backend::{Backend, EmbeddedBackend, ProjectionCommit, ProjectionState};
use std::time::Instant;

const RECEIPT: &str = "content_migration_v1";
struct Input {
    path: PathBuf,
    namespace: String,
    suffix: String,
    hash: String,
}
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Report {
    pub complete: bool,
    pub files: usize,
    pub imported_files: usize,
    pub verified_this_run: usize,
    pub raw_bytes: u64,
    pub dictionary_bytes: usize,
    pub dictionary_sha256: Option<String>,
    pub manifest_sha256: String,
    pub store_growth_bytes: i64,
    pub seconds: f64,
}
fn read(input: &Input) -> Result<Vec<u8>> {
    let raw = std::fs::read(&input.path).map_err(err)?;
    if codec::hex(&Sha256::digest(&raw)) != input.hash {
        return Err(format!(
            "Content input checksum mismatch: {}",
            input.path.display()
        ));
    }
    Ok(raw)
}
fn inputs(root: &Path) -> Result<Vec<Input>> {
    let mut result = vec![];
    for namespace in ["blobs", "assets"] {
        let base = root.join("journal").join(namespace);
        if !base.exists() {
            continue;
        }
        if base
            .symlink_metadata()
            .map_err(err)?
            .file_type()
            .is_symlink()
        {
            return Err("Content capture symlink refused".into());
        }
        for directory in std::fs::read_dir(&base).map_err(err)? {
            let directory = directory.map_err(err)?;
            if !directory.file_type().map_err(err)?.is_dir() {
                return Err("Content shard must be a directory".into());
            }
            let shard = directory.file_name().to_string_lossy().into_owned();
            for file in std::fs::read_dir(directory.path()).map_err(err)? {
                let file = file.map_err(err)?;
                if !file.file_type().map_err(err)?.is_file() {
                    return Err("Content input must be a regular file".into());
                }
                let name = file
                    .file_name()
                    .into_string()
                    .map_err(|_| "Content filename must be UTF-8")?;
                let hash = name.get(..64).ok_or("Content filename lacks its SHA-256")?;
                if codec::unhex(hash).is_none()
                    || hash != hash.to_ascii_lowercase()
                    || shard != hash[..2]
                {
                    return Err("Content filename/shard is not a canonical SHA-256 key".into());
                }
                result.push(Input {
                    path: file.path(),
                    namespace: namespace.into(),
                    suffix: name[64..].into(),
                    hash: hash.into(),
                });
            }
        }
    }
    result.sort_by(|a, b| (&a.namespace, &a.path).cmp(&(&b.namespace, &b.path)));
    Ok(result)
}
fn size(root: &Path) -> Result<u64> {
    let mut total = 0;
    for entry in std::fs::read_dir(root).map_err(err)? {
        let entry = entry.map_err(err)?;
        if entry.file_type().map_err(err)?.is_dir() {
            total += size(&entry.path())?;
        } else {
            total += entry.metadata().map_err(err)?.len();
        }
    }
    Ok(total)
}
fn publish(backend: &dyn Backend, previous: Option<i64>, next: usize, value: Value) -> Result<()> {
    backend.commit_projection(&ProjectionCommit {
        name: RECEIPT.into(),
        previous,
        state: ProjectionState {
            seq: next as i64,
            value,
        },
        rows: vec![],
        checkpoints: vec![],
    })
}
pub fn migrate(input: &Path, output: &Path, limit: Option<usize>) -> Result<Report> {
    if limit == Some(0) {
        return Err("Content migration limit must be positive".into());
    }
    let started = Instant::now();
    let (input, _) = migration_safety::captured_root(input)?;
    let output = migration_safety::maintenance_copy(output)?;
    if input == output {
        return Err("Content migration output must be separate from input".into());
    }
    let marker: Value =
        serde_json::from_slice(&std::fs::read(output.join(".native-core-copy.json")).map_err(err)?)
            .map_err(err)?;
    if marker["migration_input"].as_str() != input.to_str() {
        return Err("Content output must name this exact migration input".into());
    }
    let entries = inputs(&input)?;
    let mut manifest = Sha256::new();
    let mut samples = vec![];
    let mut sample_bytes = 0;
    for entry in &entries {
        let bytes = read(entry)?;
        manifest.update(entry.namespace.as_bytes());
        manifest.update([0]);
        manifest.update(
            entry
                .path
                .strip_prefix(&input)
                .map_err(err)?
                .to_string_lossy()
                .as_bytes(),
        );
        manifest.update([0]);
        manifest.update(codec::unhex(&entry.hash).unwrap());
        let first = u8::from_str_radix(&entry.hash[..2], 16).map_err(err)?;
        if entry.suffix == ".md"
            && first.is_multiple_of(5)
            && sample_bytes + bytes.len() <= 4 * 1024 * 1024
        {
            sample_bytes += bytes.len();
            samples.push(bytes);
        }
    }
    let manifest = codec::hex(&manifest.finalize());
    let dictionary = if samples.len() >= 64 && sample_bytes >= 8192 {
        zstd::dict::from_samples(&samples, (sample_bytes / 8).clamp(1024, 128 * 1024))
            .map_err(err)?
    } else {
        vec![]
    };
    let dictionary_hash =
        (!dictionary.is_empty()).then(|| codec::hex(&Sha256::digest(&dictionary)));
    let before = size(&resolve_native_runtime_dir(&output).join("tracestorage"))?;
    let mut writer = Store::open(&output)?;
    writer.initialize_history()?;
    let existing = writer.history_projection_state(RECEIPT)?;
    if let Some(state) = &existing
        && (state.value["content_schema"] != 2
            || state.value["manifest_sha256"] != manifest
            || state.value["dictionary_sha256"] != json!(dictionary_hash))
    {
        return Err("Content input/dictionary changed; migration resume refused".into());
    }
    if !dictionary.is_empty() {
        writer.configure_content_dictionary(&dictionary)?;
    }
    let backend = EmbeddedBackend::open(&output)?;
    let mut previous = existing.as_ref().map(|s| s.seq);
    let mut next = previous.unwrap_or(0) as usize;
    if next > entries.len() {
        return Err("Content receipt exceeds input file count".into());
    }
    let mut raw_bytes = existing
        .as_ref()
        .and_then(|s| s.value["raw_bytes"].as_u64())
        .unwrap_or(0);
    let value = |raw, complete| json!({"manifest_sha256":manifest,"dictionary_sha256":dictionary_hash,"files":entries.len(),"raw_bytes":raw,"complete":complete,"content_schema":2});
    if previous.is_none() {
        publish(&backend, None, 0, value(0, entries.is_empty()))?;
        previous = Some(0);
    }
    let mut verified = 0;
    let already_complete = existing
        .as_ref()
        .is_some_and(|s| s.value["complete"] == true);
    if already_complete {
        for entry in &entries {
            if backend.get_blob(&entry.hash)?.as_deref() != Some(read(entry)?.as_slice())
                || !backend
                    .blob_aliases(&entry.namespace, &entry.hash)?
                    .contains(&entry.suffix)
            {
                return Err("Completed content migration no longer round-trips".into());
            }
            verified += 1;
        }
    } else {
        let end = limit.map_or(entries.len(), |count| {
            next.saturating_add(count).min(entries.len())
        });
        while next < end {
            let entry = &entries[next];
            let raw = read(entry)?;
            let hash = backend.put_blob(&entry.namespace, &entry.suffix, &raw)?;
            if hash != entry.hash || backend.get_blob(&hash)?.as_deref() != Some(raw.as_slice()) {
                return Err("Content migration round-trip divergence".into());
            }
            raw_bytes += raw.len() as u64;
            verified += 1;
            next += 1;
            if next.is_multiple_of(256) || next == end {
                publish(
                    &backend,
                    previous,
                    next,
                    value(raw_bytes, next == entries.len()),
                )?;
                previous = Some(next as i64);
            }
        }
    }
    drop(backend);
    writer
        .conn
        .execute_batch("PRAGMA wal_checkpoint(TRUNCATE)")
        .map_err(err)?;
    drop(writer);
    let after = size(&resolve_native_runtime_dir(&output).join("tracestorage"))?;
    Ok(Report {
        complete: next == entries.len(),
        files: entries.len(),
        imported_files: next,
        verified_this_run: verified,
        raw_bytes,
        dictionary_bytes: dictionary.len(),
        dictionary_sha256: dictionary_hash,
        manifest_sha256: manifest,
        store_growth_bytes: after as i64 - before as i64,
        seconds: started.elapsed().as_secs_f64(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    fn fixture() -> (PathBuf, PathBuf, PathBuf) {
        let root = std::env::temp_dir().join(format!(
            "content-migrate-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let original = root.join("original");
        std::fs::create_dir_all(&original).unwrap();
        std::fs::write(original.join("sentinel"), b"untouched").unwrap();
        let root = root.canonicalize().unwrap();
        let original = original.canonicalize().unwrap();
        let input = root.join("input");
        let output = root.join("output");
        for path in [&input, &output] {
            std::fs::create_dir_all(path).unwrap();
            std::fs::write(
                path.join("project.yaml"),
                "key: test\nid: native-core-parity-isolated-copy\n",
            )
            .unwrap();
            std::fs::write(
                path.join(".native-core-copy.json"),
                json!({"source":original,"migration_input":input}).to_string(),
            )
            .unwrap();
        }
        let store = Store::create(&output).unwrap();
        store.finish_migration().unwrap();
        drop(store);
        (root, input, output)
    }
    fn blob(input: &Path, namespace: &str, suffix: &str, raw: &[u8]) -> PathBuf {
        let hash = codec::hex(&Sha256::digest(raw));
        let dir = input.join("journal").join(namespace).join(&hash[..2]);
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join(format!("{hash}{suffix}"));
        std::fs::write(&path, raw).unwrap();
        path
    }
    #[test]
    fn resumes_text_binary_empty_and_aliases_and_detects_changed_or_corrupt_inputs() {
        let (root, input, output) = fixture();
        let text = b"---\nid: E\n---\nHistorical version\n";
        let text_path = blob(&input, "blobs", ".md", text);
        blob(&input, "blobs", ".json", text);
        blob(&input, "blobs", ".md", b"");
        let mut seed = 12345u64;
        let bytes = (0..25000)
            .map(|_| {
                seed ^= seed << 13;
                seed ^= seed >> 7;
                seed ^= seed << 17;
                seed as u8
            })
            .collect::<Vec<_>>();
        blob(&input, "assets", ".png", &bytes);
        let first = migrate(&input, &output, Some(1)).unwrap();
        assert!(!first.complete);
        assert_eq!(first.imported_files, 1);
        let rest = migrate(&input, &output, None).unwrap();
        assert!(rest.complete);
        assert_eq!(rest.files, 4);
        assert_eq!(rest.verified_this_run, 3);
        let repeated = migrate(&input, &output, None).unwrap();
        assert_eq!(repeated.verified_this_run, 4);
        assert!(repeated.complete);
        let backend = EmbeddedBackend::open_readonly(&output).unwrap();
        let hash = codec::hex(&Sha256::digest(text));
        assert_eq!(
            backend.blob_aliases("blobs", &hash).unwrap(),
            [".json", ".md"]
        );
        assert_eq!(
            backend
                .get_blob(&codec::hex(&Sha256::digest(&bytes)))
                .unwrap(),
            Some(bytes)
        );
        drop(backend);
        let db = Connection::open(path(&output)).unwrap();
        assert_eq!(
            db.query_row("SELECT COUNT(*) FROM content_blobs", [], |r| r
                .get::<_, i64>(0))
                .unwrap(),
            3
        );
        drop(db);
        std::fs::write(&text_path, b"corruption").unwrap();
        assert!(
            migrate(&input, &output, None)
                .unwrap_err()
                .contains("checksum mismatch")
        );
        std::fs::write(&text_path, text).unwrap();
        blob(&input, "blobs", ".md", b"new input");
        assert!(
            migrate(&input, &output, None)
                .unwrap_err()
                .contains("input/dictionary changed")
        );
        assert_eq!(
            std::fs::read(root.join("original/sentinel")).unwrap(),
            b"untouched"
        );
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn empty_input_finishes_and_zero_limit_refuses() {
        let (root, input, output) = fixture();
        assert!(migrate(&input, &output, Some(0)).is_err());
        let result = migrate(&input, &output, None).unwrap();
        assert!(result.complete);
        assert_eq!(result.files, 0);
        let result = migrate(&input, &output, None).unwrap();
        assert!(result.complete);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn regular_migrate_includes_the_content_step() {
        let (root, input, _output) = fixture();
        blob(&input, "blobs", ".md", b"---\nid: E\n---\nversion\n");
        std::fs::create_dir_all(input.join("runtime")).unwrap();
        let db = Connection::open(input.join("runtime/events.db")).unwrap();
        db.execute_batch("CREATE TABLE journal_events(seq INTEGER PRIMARY KEY,ts TEXT,data TEXT)")
            .unwrap();
        drop(db);
        let report = super::super::migration::migrate(
            &input,
            &root.join("full-output"),
            HashMap::new(),
            HashMap::new(),
            None,
            None,
        )
        .unwrap();
        assert!(report.complete);
        let content = report.content.unwrap();
        assert!(content.complete);
        assert_eq!(content.files, 1);
        assert_eq!(content.verified_this_run, 1);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn prepared_dictionary_roundtrips_without_changing_event_codec_and_reader_budget() {
        let (root, _input, output) = fixture();
        let mut store = Store::open(&output).unwrap();
        store.initialize_history().unwrap();
        let samples = (0..200)
            .map(|n| {
                format!(
                    "---\nid: E-{n}\nstatus: reviewed\n---\n{}",
                    format!("sample {n} content ").repeat(80)
                )
                .into_bytes()
            })
            .collect::<Vec<_>>();
        let dictionary = zstd::dict::from_samples(&samples, 8192).unwrap();
        assert!(store.compression_active().unwrap().is_none());
        let version = store.configure_content_dictionary(&dictionary).unwrap();
        assert_eq!(
            store.configure_content_dictionary(&dictionary).unwrap(),
            version
        );
        assert!(store.compression_active().unwrap().is_none());
        let text = samples[5].repeat(50);
        let hash = store.history_put_blob("blobs", ".md", &text).unwrap();
        assert_eq!(
            store
                .conn
                .query_row(
                    "SELECT codec FROM content_blobs WHERE hash=?",
                    [codec::unhex(&hash).unwrap()],
                    |r| r.get::<_, i64>(0)
                )
                .unwrap(),
            2
        );
        let reader = Store::scan_reader(&output).unwrap();
        assert_eq!(reader.history_get_blob(&hash).unwrap(), Some(text));
        assert!(reader.reader_memory().unwrap().codec_bytes > 0);
        assert!(reader.reader_memory().unwrap().total_bytes() <= READER_CONTEXT_LIMIT);
        let mut other = dictionary;
        other[100] ^= 1;
        assert!(store.configure_content_dictionary(&other).is_err());
        drop(reader);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
}
