//! Incremental model state. Markdown/YAML reading is owned by viz-source-spec-editor.
use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::{
    borrow::Cow,
    collections::{BTreeMap, BTreeSet, HashMap, HashSet},
    fs,
    path::{Path, PathBuf},
    sync::{Arc, OnceLock},
    time::UNIX_EPOCH,
};
use viz_source_spec_editor::python_yaml::{
    FrontmatterMode, PyValue, parse_frontmatter, read_frontmatter,
};
pub type Result<T> = std::result::Result<T, String>;
#[derive(Clone, Default, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct TypeAttributes {
    pub aspect: String,
    pub element_type: String,
    pub names: BTreeSet<String>,
}
#[derive(Clone, Default, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct Schema {
    #[serde(default)]
    pub relationship_types: BTreeSet<String>,
    #[serde(default)]
    pub common_attribute_names: BTreeSet<String>,
    #[serde(default)]
    pub attributes_by_type: Vec<TypeAttributes>,
    /// Status values, handed over by Python from `ElementStatus`; no list lives here.
    #[serde(default)]
    pub statuses: BTreeSet<String>,
}
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
pub struct Stamp {
    pub mtime_ns: u128,
    pub size: u64,
}
#[derive(Clone, Debug)]
struct PackedValue {
    bytes: Box<[u8]>,
    size: usize,
}
impl PackedValue {
    fn new(value: &PyValue) -> Result<Self> {
        let packed = rmp_serde::to_vec_named(value).map_err(|e| e.to_string())?;
        Ok(Self {
            // zstd reserves compress_bound(input.len()). Retain only the
            // compressed bytes, rather than that uncompressed-sized capacity.
            bytes: zstd::bulk::compress(&packed, 1)
                .map_err(|e| e.to_string())?
                .into_boxed_slice(),
            size: packed.len(),
        })
    }
    fn read(&self) -> Result<PyValue> {
        let bytes = zstd::bulk::decompress(&self.bytes, self.size).map_err(|e| e.to_string())?;
        rmp_serde::from_slice(&bytes).map_err(|e| e.to_string())
    }
}
#[derive(Clone, Debug)]
pub struct Record {
    pub path: PathBuf,
    pub stamp: Stamp,
    // Decode full values at the query boundary. Large attribute and relationship
    // trees must not remain expanded alongside the native lookup fields.
    frontmatter: PackedValue,
    summary: PackedValue,
    pub body: String,
    pub index_fields: PyValue,
    /// SHA-256 of exact UTF-8 file bytes, distinct from the semantic content_hash.
    pub file_hash: String,
    search_text: OnceLock<Arc<str>>,
    raw_compatible: bool,
}
impl Record {
    pub fn frontmatter(&self) -> Result<PyValue> {
        self.frontmatter.read()
    }
    pub fn summary(&self) -> Result<PyValue> {
        self.summary.read()
    }
    pub fn search_text(&self) -> &str {
        self.search_text.get_or_init(|| {
            format!(
                "{} {} {}",
                self.index_fields
                    .get("id")
                    .and_then(PyValue::text)
                    .unwrap_or(""),
                self.index_fields
                    .get("title")
                    .and_then(PyValue::text)
                    .unwrap_or(""),
                self.body
            )
            .to_lowercase()
            .into()
        })
    }
}
#[derive(Default)]
pub struct Delta {
    pub changed: Vec<Arc<Record>>,
    pub deleted: Vec<PathBuf>,
    pub parsed: usize,
    pub fingerprint: (usize, u128),
}
pub struct ModelIndex {
    root: PathBuf,
    schema: Schema,
    records: HashMap<PathBuf, Arc<Record>>,
    strings: HashSet<Arc<str>>,
    stamps: HashMap<PathBuf, Stamp>,
    order: Vec<PathBuf>,
    by_id: HashMap<String, Arc<Record>>,
    ids: Vec<String>,
    fingerprint: (usize, u128),
    pub parsed_total: u64,
    pub generation: u64,
}
fn stamp(path: &Path) -> Result<Stamp> {
    let meta = fs::metadata(path).map_err(|e| e.to_string())?;
    Ok(Stamp {
        mtime_ns: meta
            .modified()
            .map_err(|e| e.to_string())?
            .duration_since(UNIX_EPOCH)
            .map_err(|e| e.to_string())?
            .as_nanos(),
        size: meta.len(),
    })
}
/// Files first, then each directory, matching pathlib.rglob's traversal order.
pub fn walk(aspects: &Path) -> Result<Vec<(PathBuf, Stamp)>> {
    if !aspects.is_dir() {
        return Ok(vec![]);
    }
    let mut found = vec![];
    let mut stack = vec![aspects.to_owned()];
    while let Some(path) = stack.pop() {
        let Ok(entries) = fs::read_dir(path) else {
            continue;
        };
        let mut dirs = vec![];
        for entry in entries.flatten() {
            let kind = entry.file_type().map_err(|e| e.to_string())?;
            let path = entry.path();
            if kind.is_dir() {
                dirs.push(path)
            } else if kind.is_file()
                && path.extension().is_some_and(|s| s == "md")
                && !entry.file_name().to_string_lossy().starts_with("spec-")
            {
                found.push(path);
            }
        }
        stack.extend(dirs.into_iter().rev());
    }
    Ok(found
        .into_iter()
        .filter_map(|path| stamp(&path).ok().map(|stamp| (path, stamp)))
        .collect())
}
fn field(fm: &PyValue, key: &str, default: PyValue) -> PyValue {
    fm.get(key).cloned().unwrap_or(default)
}
fn sha256_hex(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut encoded = String::with_capacity(64);
    for byte in Sha256::digest(bytes) {
        encoded.push(HEX[(byte >> 4) as usize] as char);
        encoded.push(HEX[(byte & 15) as usize] as char);
    }
    encoded
}
/// @implements COM-508
/// @implements SRC-BUG-1637 -- tested_at is an attribute in both parser paths.
pub fn classify(fm: &PyValue, schema: &Schema) -> (PyValue, PyValue) {
    let core = [
        "aspect",
        "element_type",
        "id",
        "title",
        "status",
        "parent",
        "children",
        "relationships",
        "tags",
        "provenance",
        "derived_from",
        "covered_by",
        "implementation_architect",
    ];
    let mut attributes = PyValue::Map(vec![]);
    let mut relationships = fm
        .get("relationships")
        .filter(|v| v.truthy())
        .cloned()
        .unwrap_or(PyValue::Map(vec![]));
    let aspect = fm.get("aspect").and_then(PyValue::text).unwrap_or("");
    let element_type = fm.get("element_type").and_then(PyValue::text).unwrap_or("");
    // SRC-BUG-1631: the verification time is an attribute, never a relationship;
    // a legacy `relationships: {tested_at: [{target: <ts>}]}` record becomes one.
    if let PyValue::Map(entries) = &mut relationships
        && let Some(at) = entries
            .iter()
            .position(|(k, _)| k.text() == Some("tested_at"))
    {
        let (_, legacy) = entries.remove(at);
        if legacy.truthy() {
            let first = match &legacy {
                PyValue::Seq(items) => items.first().cloned().unwrap_or(PyValue::Null),
                other => other.clone(),
            };
            let stamp = match &first {
                PyValue::Map(_) => first.get("target").cloned().unwrap_or(PyValue::Null),
                other => other.clone(),
            };
            if stamp.truthy() {
                attributes.put("tested_at", stamp);
            }
        }
    }
    if let PyValue::Map(entries) = fm {
        for (key, value) in entries {
            let Some(name) = key.text() else { continue };
            if core.contains(&name) {
                continue;
            }
            if name == "tested_at" {
                attributes.put(name, value.clone());
                continue;
            }
            let declared = schema.common_attribute_names.contains(name)
                || schema.attributes_by_type.iter().any(|a| {
                    a.aspect == aspect && a.element_type == element_type && a.names.contains(name)
                });
            let legacy = !matches!(value, PyValue::String(_))
                && !matches!(value,PyValue::Seq(items) if items.iter().all(|v|matches!(v,PyValue::String(_))));
            if declared || !schema.relationship_types.contains(name) && legacy {
                attributes.put(name, value.clone());
            } else {
                let role = PyValue::string(name);
                let normalized = match value {
                    PyValue::Map(entries) => {
                        let mut entry = PyValue::Map(vec![(PyValue::string("role"), role)]);
                        for (k, v) in entries {
                            if let Some(k) = k.text() {
                                entry.put(k, v.clone());
                            }
                        }
                        Some(vec![entry])
                    }
                    PyValue::Seq(items) => Some(
                        items
                            .iter()
                            .map(|v| {
                                let mut entry =
                                    PyValue::Map(vec![(PyValue::string("role"), role.clone())]);
                                if let PyValue::Map(entries) = v {
                                    for (k, v) in entries {
                                        if let Some(k) = k.text() {
                                            entry.put(k, v.clone());
                                        }
                                    }
                                } else {
                                    entry.put("target", v.clone());
                                }
                                entry
                            })
                            .collect(),
                    ),
                    PyValue::String(_) => Some(vec![PyValue::Map(vec![
                        (PyValue::string("role"), role),
                        (PyValue::string("target"), value.clone()),
                    ])]),
                    _ => None,
                };
                if let Some(entries) = normalized {
                    relationships.put(name, PyValue::Seq(entries));
                }
            }
        }
    }
    (attributes, relationships)
}
pub fn parse_file(path: &Path, schema: &Schema) -> Result<Option<Record>> {
    parse_stable(path, schema, stamp(path)?)
}
fn parse_stable(path: &Path, schema: &Schema, mut before: Stamp) -> Result<Option<Record>> {
    for _ in 0..3 {
        let raw = fs::read_to_string(path).map_err(|e| e.to_string())?;
        let result = parse_text(path, &raw, before, schema)?;
        let after = stamp(path)?;
        if after == before {
            return Ok(result);
        }
        before = after;
    }
    Err(format!(
        "File changed repeatedly while parsing: {}",
        path.display()
    ))
}
/// The same loader parses current files and historical CAS text. No I/O here.
/// @implements SRC-BUG-1642 -- keep _fast_parse_file's relationship metadata.
pub fn parse_text(
    path: &Path,
    text: &str,
    stamp: Stamp,
    schema: &Schema,
) -> Result<Option<Record>> {
    let file_hash = sha256_hex(text.as_bytes());
    // Most project files already use LF. Avoid two full-text allocations on
    // that path; exact bytes are still hashed before newline normalization.
    let raw = if text.as_bytes().contains(&b'\r') {
        Cow::Owned(text.replace("\r\n", "\n").replace('\r', "\n"))
    } else {
        Cow::Borrowed(text)
    };
    let raw_compatible = raw.starts_with("---\n")
        && raw[3..].find("---").is_some_and(|n| {
            let end = n + 3;
            raw.as_bytes().get(end - 1) == Some(&b'\n')
                && matches!(raw.as_bytes().get(end + 3), None | Some(b'\n'))
                && !raw[3..end].lines().any(|l| l == "...")
        });
    let (fm, body) = parse_frontmatter(&raw, FrontmatterMode::Index)?;
    let id = fm.get("id").filter(|v| v.truthy()).and_then(PyValue::text);
    let Some(_) = id else { return Ok(None) };
    let (attributes, relationships) = classify(&fm, schema);
    // @implements COM-2469
    let status = match fm.get("status").filter(|v| !matches!(v, PyValue::Null)) {
        None => "draft",
        Some(value) => match value.text() {
            Some(s) if schema.statuses.contains(s) => s,
            other => {
                return Err(format!(
                    "unknown element status {:?} in {}",
                    other
                        .map(str::to_owned)
                        .unwrap_or_else(|| format!("{value:?}")),
                    path.display()
                ));
            }
        },
    };
    let title = field(&fm, "title", PyValue::string(""));
    let hash_input = PyValue::Map(vec![
        (PyValue::string("title"), title.clone()),
        (
            PyValue::string("status"),
            PyValue::string(format!("ElementStatus.{}", status.to_ascii_uppercase())),
        ),
        (PyValue::string("attributes"), attributes.clone()),
        (PyValue::string("content"), PyValue::string(body.as_str())),
    ]);
    let hash = sha256_hex(hash_input.python_json()?.as_bytes());
    let mut normalized = PyValue::Map(vec![]);
    if let PyValue::Map(relations) = relationships {
        for (kind, entries) in relations {
            let Some(kind) = kind.text() else { continue };
            if let PyValue::Seq(entries) = entries {
                let mut valid = vec![];
                for entry in entries {
                    let mut value = PyValue::Map(vec![]);
                    if matches!(entry, PyValue::Map(_)) {
                        value.put("role", field(&entry, "role", PyValue::string(kind)));
                        value.put("target", field(&entry, "target", PyValue::string("")));
                        for key in [
                            "linked_at",
                            "source_version",
                            "target_version",
                            "confirmed_by",
                            "confirmed_at",
                            "state",
                            "resolved_at",
                            "resolved_by",
                        ] {
                            value.put(key, field(&entry, key, PyValue::Null));
                        }
                        valid.push(value);
                    } else if let PyValue::String(target) = entry {
                        value.put("role", PyValue::string(kind));
                        value.put("target", PyValue::string(target));
                        for key in [
                            "linked_at",
                            "source_version",
                            "target_version",
                            "confirmed_by",
                            "confirmed_at",
                            "state",
                            "resolved_at",
                            "resolved_by",
                        ] {
                            value.put(key, PyValue::Null);
                        }
                        valid.push(value);
                    }
                }
                if !valid.is_empty() {
                    normalized.put(kind, PyValue::Seq(valid));
                }
            }
        }
    }
    let mut summary = PyValue::Map(vec![]);
    for key in ["aspect", "element_type", "id", "title"] {
        summary.put(key, field(&fm, key, PyValue::string("")));
    }
    summary.put("status", PyValue::string(status));
    summary.put("parent", field(&fm, "parent", PyValue::Null));
    for key in ["children", "tags"] {
        summary.put(
            key,
            fm.get(key)
                .filter(|v| matches!(v, PyValue::Seq(_)))
                .cloned()
                .unwrap_or(PyValue::Seq(vec![])),
        );
    }
    for key in ["derived_from", "covered_by"] {
        summary.put(
            key,
            fm.get(key)
                .filter(|v| v.truthy())
                .cloned()
                .unwrap_or(PyValue::Seq(vec![])),
        );
    }
    summary.put("implementation_architect", PyValue::Null);
    summary.put("relationships", normalized);
    summary.put("attributes", attributes);
    summary.put("content_hash", PyValue::string(hash));
    let index_fields = PyValue::Map(
        ["id", "title", "aspect", "parent"]
            .into_iter()
            .map(|key| (PyValue::string(key), field(&summary, key, PyValue::Null)))
            .collect(),
    );
    Ok(Some(Record {
        path: path.to_owned(),
        stamp,
        frontmatter: PackedValue::new(&fm)?,
        summary: PackedValue::new(&summary)?,
        body,
        index_fields,
        file_hash,
        search_text: OnceLock::new(),
        raw_compatible,
    }))
}
impl ModelIndex {
    pub fn open(root: impl AsRef<Path>, schema: Schema) -> Result<Self> {
        let root = root.as_ref().canonicalize().map_err(|e| e.to_string())?;
        Ok(Self {
            root,
            schema,
            records: HashMap::new(),
            strings: HashSet::new(),
            stamps: HashMap::new(),
            order: vec![],
            by_id: HashMap::new(),
            ids: vec![],
            fingerprint: (0, 0),
            parsed_total: 0,
            generation: 0,
        })
    }
    fn intern_record(&mut self, record: &mut Record) {
        fn visit(value: &mut PyValue, strings: &mut HashSet<Arc<str>>) {
            match value {
                PyValue::String(text) => {
                    if let Some(shared) = strings.get(text.as_ref()) {
                        *text = shared.clone();
                    } else {
                        strings.insert(text.clone());
                    }
                }
                PyValue::Seq(values) => {
                    for value in values {
                        visit(value, strings);
                    }
                }
                PyValue::Map(values) => {
                    for (key, value) in values {
                        visit(key, strings);
                        visit(value, strings);
                    }
                }
                _ => {}
            }
        }
        visit(&mut record.index_fields, &mut self.strings);
    }
    pub fn root(&self) -> &Path {
        &self.root
    }
    pub fn fingerprint(&self) -> Result<((usize, u128), HashMap<PathBuf, Stamp>)> {
        let files = walk(&self.root.join("aspects"))?;
        let fingerprint = (
            files.len(),
            files.iter().map(|(_, s)| s.mtime_ns).max().unwrap_or(0),
        );
        Ok((fingerprint, files.into_iter().collect()))
    }
    pub fn set_schema(&mut self, schema: Schema) {
        if schema != self.schema {
            self.schema = schema;
            self.stamps.clear();
            self.records.clear();
            self.by_id.clear();
            self.ids.clear();
            self.strings.clear();
        }
    }
    pub fn refresh(&mut self) -> Result<Delta> {
        let files = walk(&self.root.join("aspects"))?;
        let fingerprint = (
            files.len(),
            files.iter().map(|(_, s)| s.mtime_ns).max().unwrap_or(0),
        );
        let stamps: HashMap<_, _> = files.iter().cloned().collect();
        let changed: Vec<_> = files
            .iter()
            .filter(|(p, s)| self.stamps.get(p) != Some(s))
            .map(|(p, _)| p.clone())
            .collect();
        let parsed = changed
            .par_iter()
            // The walk already captured the before-stamp. Reuse it while
            // retaining the post-parse comparison and all retry semantics.
            .map(|p| Ok((p.clone(), parse_stable(p, &self.schema, stamps[p])?)))
            .collect::<Result<Vec<_>>>()?;
        let deleted = self
            .stamps
            .keys()
            .filter(|path| !stamps.contains_key(*path))
            .cloned()
            .collect::<Vec<_>>();
        for path in &deleted {
            self.records.remove(path);
        }
        let mut delta = Delta {
            changed: vec![],
            deleted,
            parsed: parsed.len(),
            fingerprint,
        };
        for (path, record) in parsed {
            delta.deleted.push(path.clone());
            self.records.remove(&path);
            if let Some(mut record) = record {
                self.intern_record(&mut record);
                let record = Arc::new(record);
                self.records.insert(path, record.clone());
                delta.changed.push(record);
            }
        }
        self.order = files.into_iter().map(|(p, _)| p).collect();
        self.index_ids();
        self.strings.retain(|s| Arc::strong_count(s) > 1);
        self.stamps = stamps;
        self.fingerprint = fingerprint;
        if delta.parsed > 0 || !delta.deleted.is_empty() {
            self.generation += 1;
        }
        self.parsed_total += delta.parsed as u64;
        Ok(delta)
    }
    pub fn apply(&mut self, paths: &[PathBuf]) -> Result<Delta> {
        let mut delta = Delta::default();
        let mut staged = vec![];
        for path in paths {
            let path = if path.is_absolute() {
                path.clone()
            } else {
                self.root.join(path)
            };
            if !path.starts_with(self.root.join("aspects")) {
                continue;
            }
            let current = stamp(&path).ok();
            if current.as_ref() == self.stamps.get(&path) {
                continue;
            }
            let record = if current.is_some() {
                parse_file(&path, &self.schema)?
            } else {
                None
            };
            staged.push((path, current, record));
        }
        // Publish only after every parse succeeded.
        for (path, current, record) in staged {
            self.records.remove(&path);
            delta.deleted.push(path.clone());
            if let Some(current) = current {
                self.stamps.insert(path.clone(), current);
                if !self.order.contains(&path) {
                    self.order.push(path.clone());
                }
                delta.parsed += 1;
                if let Some(mut record) = record {
                    self.intern_record(&mut record);
                    let record = Arc::new(record);
                    self.records.insert(path, record.clone());
                    delta.changed.push(record);
                }
            } else {
                self.stamps.remove(&path);
                self.order.retain(|p| p != &path);
            }
        }
        if delta.parsed > 0 || !delta.deleted.is_empty() {
            self.generation += 1;
        }
        self.parsed_total += delta.parsed as u64;
        self.fingerprint = (
            self.stamps.len(),
            self.stamps.values().map(|s| s.mtime_ns).max().unwrap_or(0),
        );
        delta.fingerprint = self.fingerprint;
        self.index_ids();
        self.strings.retain(|s| Arc::strong_count(s) > 1);
        Ok(delta)
    }
    pub fn records(&self) -> Vec<Arc<Record>> {
        self.order
            .iter()
            .filter_map(|path| self.records.get(path))
            .cloned()
            .collect()
    }
    fn index_ids(&mut self) {
        self.by_id.clear();
        self.ids.clear();
        for path in &self.order {
            if let Some(record) = self.records.get(path)
                && let Some(id) = record.index_fields.get("id").and_then(PyValue::text)
            {
                if !self.by_id.contains_key(id) {
                    self.ids.push(id.to_owned());
                }
                self.by_id.insert(id.to_owned(), record.clone());
            }
        }
    }
    pub fn ids(&self) -> &[String] {
        &self.ids
    }
    pub fn get(&self, id: &str) -> Option<&Arc<Record>> {
        self.by_id.get(id)
    }
    /// Return the indexed file path if an indexed element's on-disk stamp
    /// differs from the cached record (including missing/deleted files).
    pub fn record_is_stale(&self, id: &str) -> Option<PathBuf> {
        let record = self.get(id)?;
        let current = stamp(&record.path).ok();
        if current.as_ref() != Some(&record.stamp) {
            Some(record.path.clone())
        } else {
            None
        }
    }
    pub fn indexed_fingerprint(&self) -> (usize, u128) {
        self.fingerprint
    }
    pub fn stamps(&self) -> &HashMap<PathBuf, Stamp> {
        &self.stamps
    }
    pub fn paths(&self) -> &[PathBuf] {
        &self.order
    }
    pub fn raw_read(&mut self, path: &Path) -> Result<(PyValue, String)> {
        let path = if path.is_absolute() {
            path.to_owned()
        } else {
            self.root.join("aspects").join(path)
        };
        let current = stamp(&path)?;
        if let Some(record) = self.records.get(&path)
            && record.stamp == current
            && record.raw_compatible
        {
            return Ok((record.frontmatter()?, record.body.clone()));
        }
        for _ in 0..3 {
            let before = stamp(&path)?;
            let (fm, body) = read_frontmatter(&path, FrontmatterMode::Read)?;
            if stamp(&path)? == before {
                return Ok((fm, body));
            }
        }
        Err(format!(
            "File changed repeatedly while reading: {}",
            path.display()
        ))
    }
    pub fn reverse_relationships(&self) -> Result<BTreeMap<String, Vec<(String, String)>>> {
        let mut reverse: BTreeMap<String, Vec<(String, String)>> = BTreeMap::new();
        for record in self.records() {
            let id = record
                .index_fields
                .get("id")
                .and_then(PyValue::text)
                .unwrap_or("");
            if let Some(PyValue::Map(relations)) = record.summary()?.get("relationships") {
                for (kind, entries) in relations {
                    if let Some(entries) = entries.sequence() {
                        for entry in entries {
                            if let Some(target) = entry.get("target").and_then(PyValue::text) {
                                reverse
                                    .entry(target.into())
                                    .or_default()
                                    .push((id.into(), kind.text().unwrap_or("").into()));
                            }
                        }
                    }
                }
            }
        }
        Ok(reverse)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    pub(super) fn test_schema() -> Schema {
        Schema {
            statuses: [
                "draft",
                "reviewed",
                "tested",
                "confirmed",
                "blocked",
                "deprecated",
            ]
            .map(String::from)
            .into(),
            ..Schema::default()
        }
    }
    /// @implements COM-2469
    #[test]
    fn status_comes_from_schema_and_unknown_is_an_error_not_draft() {
        let stamp = Stamp {
            mtime_ns: 1,
            size: 1,
        };
        let path = Path::new("A.md");
        let parse = |status: &str, schema: &Schema| {
            parse_text(
                path,
                &format!("---\nid: A\nstatus: {status}\n---\nx\n"),
                stamp,
                schema,
            )
        };
        let record = parse("tested", &test_schema()).unwrap().unwrap();
        assert_eq!(
            record
                .summary()
                .unwrap()
                .get("status")
                .and_then(PyValue::text),
            Some("tested")
        );
        let err = parse("fixed", &test_schema()).unwrap_err();
        assert!(err.contains("fixed"), "{err}");
        assert!(
            parse("tested", &Schema::default())
                .unwrap_err()
                .contains("tested")
        );
    }
    #[test]
    fn stale_walk_stamp_retries_before_publishing_a_record() {
        let root = std::env::temp_dir().join(format!("model-stable-stamp-{}", std::process::id()));
        fs::create_dir_all(&root).unwrap();
        let path = root.join("E.md");
        fs::write(&path, "---\nid: E\n---\nold").unwrap();
        let before = stamp(&path).unwrap();
        let replacement = "---\nid: E\n---\nA longer replacement\n";
        fs::write(&path, replacement).unwrap();
        let record = parse_stable(&path, &test_schema(), before)
            .unwrap()
            .unwrap();
        assert_eq!(record.stamp, stamp(&path).unwrap());
        assert_eq!(record.file_hash, sha256_hex(replacement.as_bytes()));
        assert_eq!(record.body, "A longer replacement");
    }
    #[test]
    fn relationship_state_is_retained_in_summaries() {
        let text = "---\nid: A\nrelationships:\n  violates:\n    - target: COM-1\n      state: fix_verified\n    - COM-2\n---\nBody\n";
        let record = parse_text(
            Path::new("A.md"),
            text,
            Stamp {
                mtime_ns: 0,
                size: text.len() as u64,
            },
            &test_schema(),
        )
        .unwrap()
        .unwrap();
        let summary = record.summary().unwrap();
        let Some(PyValue::Seq(entries)) = summary.get("relationships").unwrap().get("violates")
        else {
            panic!("missing relationships");
        };
        assert_eq!(
            entries[0].get("state"),
            Some(&PyValue::string("fix_verified"))
        );
        assert_eq!(entries[1].get("state"), Some(&PyValue::Null));
    }
    #[test]
    fn historical_text_uses_same_parser_and_separates_exact_file_hash() {
        let text = "---\nid: A\nstatus: reviewed\nrelationships:\n  uses: [B]\n---\nhello\n";
        let crlf = text.replace('\n', "\r\n");
        let path = Path::new("logical/A.md");
        let stamp = Stamp {
            mtime_ns: 0,
            size: text.len() as u64,
        };
        let a = parse_text(path, text, stamp, &test_schema())
            .unwrap()
            .unwrap();
        let b = parse_text(path, &crlf, stamp, &test_schema())
            .unwrap()
            .unwrap();
        assert_eq!(a.summary().unwrap(), b.summary().unwrap());
        assert_ne!(a.file_hash, b.file_hash);
        assert_eq!(
            a.file_hash,
            Sha256::digest(text.as_bytes())
                .iter()
                .map(|b| format!("{b:02x}"))
                .collect::<String>()
        );
        assert_eq!(
            a.summary().unwrap().get("relationships"),
            b.summary().unwrap().get("relationships")
        );
    }
    #[test]
    fn classifies_by_schema_and_retains_python_status_hash_convention() {
        let root = std::env::temp_dir().join(format!("se-model-{}", std::process::id()));
        fs::create_dir_all(root.join("aspects")).unwrap();
        let path = root.join("aspects/A.md");
        fs::write(&path,"---\nid: A\naspect: data\nelement_type: entity\ntitle: \u{401}\u{436}\nstatus: confirmed\nflag: on\nnumber: 012\ndate: 2026-10-18\nreferences: [B]\n---\nBody").unwrap();
        let record = parse_file(&path, &test_schema()).unwrap().unwrap();
        assert_eq!(
            record
                .summary()
                .unwrap()
                .get("attributes")
                .unwrap()
                .get("flag"),
            Some(&PyValue::Bool(true))
        );
        assert_eq!(record.search_text(), "a \u{451}\u{436} body");
        let mut index = ModelIndex::open(&root, test_schema()).unwrap();
        assert_eq!(index.refresh().unwrap().parsed, 1);
        assert_eq!(index.refresh().unwrap().parsed, 0);
        let old = index.raw_read(&path).unwrap();
        fs::write(&path, "---\nid: A\n---\nChanged").unwrap();
        assert_eq!(index.refresh().unwrap().parsed, 1);
        assert_ne!(index.raw_read(&path).unwrap(), old);
        fs::remove_file(path).unwrap();
        assert_eq!(index.refresh().unwrap().deleted.len(), 1);
    }
}
#[cfg(test)]
mod raw_mode_tests {
    use super::tests::test_schema;
    use super::*;
    /// @implements SRC-BUG-1637
    #[test]
    fn tested_at_is_an_attribute_in_native_summaries() {
        let mut schema = test_schema();
        schema.relationship_types.insert("tested_at".into());
        for fields in [
            "tested_at: stamp\n",
            "relationships: {tested_at: [{target: stamp}]}\n",
            "relationships: {tested_at: {target: stamp}}\n",
            "relationships: {tested_at: [stamp]}\n",
            "relationships: {tested_at: stamp}\n",
            "tested_at: stamp\nrelationships: {tested_at: [{target: older}]}\n",
        ] {
            let text = format!("---\nid: A\n{fields}depends_on: [B]\n---\nBody");
            let record = parse_text(
                Path::new("A.md"),
                &text,
                Stamp {
                    mtime_ns: 0,
                    size: text.len() as u64,
                },
                &schema,
            )
            .unwrap()
            .unwrap();
            let summary = record.summary().unwrap();
            assert_eq!(
                summary.get("attributes").unwrap().get("tested_at"),
                Some(&PyValue::string("stamp")),
                "{fields}",
            );
            let relationships = summary.get("relationships").unwrap();
            assert!(relationships.get("tested_at").is_none(), "{fields}");
            assert!(relationships.get("depends_on").is_some(), "{fields}");
        }
    }
    #[test]
    fn compact_summary_preserves_attributes_and_relationships() {
        let text = "---\nid: A\naspect: data\ntitle: Example\nparent: ROOT\nflag: yes\nday: 2026-10-18\nrelationships:\n  uses:\n  - target: B\n    state: fix_verified\n---\nBody";
        let record = parse_text(
            Path::new("A.md"),
            text,
            Stamp {
                mtime_ns: 0,
                size: text.len() as u64,
            },
            &test_schema(),
        )
        .unwrap()
        .unwrap();
        let (frontmatter, _) = parse_frontmatter(text, FrontmatterMode::Index).unwrap();
        let (attributes, _) = classify(&frontmatter, &test_schema());
        let summary = record.summary().unwrap();
        assert_eq!(summary.get("attributes"), Some(&attributes));
        assert_eq!(summary, record.summary().unwrap());
        assert!(record.index_fields.get("attributes").is_none());
        assert!(record.index_fields.get("relationships").is_none());
        for key in ["id", "title", "aspect", "parent"] {
            assert_eq!(record.index_fields.get(key), summary.get(key));
        }
        let entries = summary
            .get("relationships")
            .unwrap()
            .get("uses")
            .unwrap()
            .sequence()
            .unwrap();
        assert_eq!(entries[0].get("target"), Some(&PyValue::string("B")));
        assert_eq!(
            entries[0].get("state"),
            Some(&PyValue::string("fix_verified"))
        );
        assert_eq!(entries[0].get("confirmed_at"), Some(&PyValue::Null));
    }
    #[test]
    fn compact_frontmatter_preserves_typed_yaml_values() {
        let text = "---\nid: A\nflag: yes\nnumber: 012\nhuge: 99999999999999999999999999\nday: 2026-10-18\nwhen: 2026-10-18T12:30:00Z\nquoted: 'yes'\nlist: [null, false, 1.25]\n---\nBody";
        let record = parse_text(
            Path::new("A.md"),
            text,
            Stamp {
                mtime_ns: 0,
                size: text.len() as u64,
            },
            &test_schema(),
        )
        .unwrap()
        .unwrap();
        assert_eq!(
            record.frontmatter().unwrap(),
            parse_frontmatter(text, FrontmatterMode::Read).unwrap().0
        );
    }
    #[test]
    fn interns_model_strings_and_releases_deleted_unique_values() {
        let root = std::env::temp_dir().join(format!("model-intern-{}", std::process::id()));
        fs::create_dir_all(root.join("aspects")).unwrap();
        for id in ["A", "B"] {
            fs::write(
                root.join(format!("aspects/{id}.md")),
                format!("---\nid: {id}\naspect: shared-aspect\ntitle: Unique-{id}\n---\nbody"),
            )
            .unwrap();
        }
        let mut index = ModelIndex::open(&root, test_schema()).unwrap();
        index.refresh().unwrap();
        {
            let rows = index.records();
            let (Some(PyValue::String(a)), Some(PyValue::String(b))) = (
                rows[0].index_fields.get("aspect"),
                rows[1].index_fields.get("aspect"),
            ) else {
                panic!("missing aspect")
            };
            assert!(Arc::ptr_eq(a, b));
        }
        fs::remove_file(root.join("aspects/A.md")).unwrap();
        index.refresh().unwrap();
        assert!(!index.strings.contains("Unique-A"));
        assert!(index.strings.contains("Unique-B"));
    }
    #[test]
    fn shares_indexed_raw_only_when_read_modes_agree() {
        let root = std::env::temp_dir().join(format!("model-raw-modes-{}", std::process::id()));
        std::fs::create_dir_all(root.join("aspects/a")).unwrap();
        let p = root.join("aspects/a/E.md");
        for text in [
            "---\nid: E\ntitle: Test\n---\nbody",
            "+++\nid: E\n+++\nbody",
            "---\nid: E\n...\nbody\n---\nother",
        ] {
            std::fs::write(&p, text).unwrap();
            let mut index = ModelIndex::open(&root, test_schema()).unwrap();
            index.refresh().unwrap();
            assert_eq!(
                index.raw_read(&p).unwrap(),
                read_frontmatter(&p, FrontmatterMode::Read).unwrap()
            );
            if let Some(r) = index.records().first() {
                assert!(r.search_text.get().is_none());
                r.search_text();
                assert!(r.search_text.get().is_some());
            }
        }
    }
    #[test]
    fn record_is_stale_detects_external_edits_and_apply_clears_it() {
        let root = std::env::temp_dir().join(format!("model-stale-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(root.join("aspects/modules")).unwrap();
        let p = root.join("aspects/modules/COM-1.md");
        fs::write(
            &p,
            "---\nid: COM-1\nstatus: reviewed\ntitle: One\n---\nbody",
        )
        .unwrap();

        let mut index = ModelIndex::open(&root, test_schema()).unwrap();
        index.refresh().unwrap();
        assert_eq!(index.record_is_stale("COM-1"), None);
        assert_eq!(index.record_is_stale("COM-MISSING"), None);

        fs::write(
            &p,
            "---\nid: COM-1\nstatus: tested\ntitle: One\n---\nbody changed",
        )
        .unwrap();
        let stale_path = index.record_is_stale("COM-1");
        assert_eq!(
            stale_path.as_deref(),
            Some(p.canonicalize().unwrap().as_path())
        );

        index.apply(&[stale_path.unwrap()]).unwrap();
        assert_eq!(index.record_is_stale("COM-1"), None);
        assert_eq!(
            index.get("COM-1").unwrap().summary().unwrap().get("status"),
            Some(&PyValue::string("tested"))
        );
        let _ = fs::remove_dir_all(&root);
    }
}

/// File extensions supported by the Phase 1 multi-language static binding scanner.
/// @implements COM-3162
pub const PHASE1_FILE_TYPES: &[&str] = &[
    ".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs", ".cjs", ".astro", ".html", ".rs", ".go", ".java",
    ".cs",
];

/// A single static binding extracted from a Phase 1 source file.
/// @implements COM-3162
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Phase1Binding {
    pub element_id: String,
    pub path: String,
    pub line: usize,
    pub form: String,
    pub symbol: String,
}

/// Whether `path` has a Phase 1 extension (`.ts`, `.tsx`, `.js`, `.mjs`, `.cjs`, `.rs`, `.go`).
/// @implements COM-3162
pub fn is_phase1_extension(path: &str) -> bool {
    let lower = path.to_ascii_lowercase();
    PHASE1_FILE_TYPES.iter().any(|ext| lower.ends_with(ext))
}

fn is_id_start(b: u8) -> bool {
    b.is_ascii_uppercase()
}

fn is_id_seg_char(b: u8) -> bool {
    b.is_ascii_uppercase() || b.is_ascii_digit()
}

fn is_ident_char(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

fn is_ident_start(b: u8) -> bool {
    b.is_ascii_alphabetic() || b == b'_'
}

/// Match `[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-\d+(?:\.[A-Za-z_]\w*)?` at `bytes[start..]`.
/// Returns the byte length of the match if valid.
fn match_element_id(bytes: &[u8], start: usize) -> Option<usize> {
    let n = bytes.len();
    let mut i = start;
    if i >= n || !is_id_start(bytes[i]) {
        return None;
    }
    while i < n && is_id_seg_char(bytes[i]) {
        i += 1;
    }
    let mut last_end_with_digits: Option<usize> = None;
    loop {
        if i >= n || bytes[i] != b'-' {
            break;
        }
        let seg_start = i + 1;
        if seg_start >= n {
            break;
        }
        if bytes[seg_start].is_ascii_digit() {
            let mut d = seg_start;
            while d < n && bytes[d].is_ascii_digit() {
                d += 1;
            }
            let mut end = d;
            if end + 1 < n && bytes[end] == b'.' && is_ident_start(bytes[end + 1]) {
                end += 2;
                while end < n && is_ident_char(bytes[end]) {
                    end += 1;
                }
            }
            last_end_with_digits = Some(end);
            i = d;
            continue;
        }
        if is_id_start(bytes[seg_start]) {
            let mut s = seg_start;
            while s < n && is_id_seg_char(bytes[s]) {
                s += 1;
            }
            i = s;
            continue;
        }
        break;
    }
    last_end_with_digits.map(|end| end - start)
}

fn scan_comment_body(comment: &str, base_line: usize, out: &mut Vec<(String, usize, String)>) {
    let bytes = comment.as_bytes();
    let needle = b"@implements";
    let mut pos = 0usize;
    while pos + needle.len() <= bytes.len() {
        let Some(rel) = comment[pos..].find("@implements") else {
            break;
        };
        let tag_start = pos + rel;
        let mut cursor = tag_start + needle.len();
        // Require horizontal whitespace after `@implements` (call forms have `(`).
        if cursor >= bytes.len() || (bytes[cursor] != b' ' && bytes[cursor] != b'\t') {
            pos = cursor;
            continue;
        }
        while cursor < bytes.len() && (bytes[cursor] == b' ' || bytes[cursor] == b'\t') {
            cursor += 1;
        }
        let line = base_line + bytes[..tag_start].iter().filter(|&&b| b == b'\n').count();
        while let Some(len) = match_element_id(bytes, cursor) {
            let id = &comment[cursor..cursor + len];
            if !id.starts_with("SRC-") {
                out.push((id.to_owned(), line, "comment".to_owned()));
            }
            cursor += len;
            let mut ws = cursor;
            while ws < bytes.len() && (bytes[ws] == b' ' || bytes[ws] == b'\t') {
                ws += 1;
            }
            if ws < bytes.len() && bytes[ws] == b',' {
                ws += 1;
                while ws < bytes.len() && (bytes[ws] == b' ' || bytes[ws] == b'\t') {
                    ws += 1;
                }
                cursor = ws;
            } else {
                break;
            }
        }
        pos = cursor.max(tag_start + needle.len());
    }
}

/// Extract markers (`data-spec-id="..."` JSX attributes and `//`, `/* */`, `///`, `//!`
/// `@implements ID[, ID ...]` comments) from Phase 1 source text without treating
/// string literals as comments.
/// @implements COM-3162
pub fn scan_phase1_markers(text: &str, path: &str) -> Vec<(String, usize, String)> {
    let bytes = text.as_bytes();
    let n = bytes.len();
    let lower = path.to_ascii_lowercase();
    let is_go = lower.ends_with(".go");
    let is_rs = lower.ends_with(".rs");
    let is_js_ts = [".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs", ".cjs"]
        .iter()
        .any(|ext| lower.ends_with(ext));
    let mut found = Vec::new();
    let mut i = 0usize;
    let mut line = 1usize;

    while i < n {
        let b = bytes[i];
        if b == b'\n' {
            line += 1;
            i += 1;
            continue;
        }
        // Single-line comment: //, ///, //!
        if b == b'/' && i + 1 < n && bytes[i + 1] == b'/' {
            let start = i;
            i += 2;
            while i < n && bytes[i] != b'\n' {
                i += 1;
            }
            scan_comment_body(&text[start..i], line, &mut found);
            continue;
        }
        // Block comment: /* ... */
        if b == b'/' && i + 1 < n && bytes[i + 1] == b'*' {
            let start = i;
            let start_line = line;
            i += 2;
            while i + 1 < n && !(bytes[i] == b'*' && bytes[i + 1] == b'/') {
                if bytes[i] == b'\n' {
                    line += 1;
                }
                i += 1;
            }
            let end = if i + 1 < n { i + 2 } else { n };
            scan_comment_body(&text[start..end], start_line, &mut found);
            i = end;
            continue;
        }
        // JS/TS regex literal: /.../[flags] (avoids backticks/quotes inside regexes like /[#`|]/).
        if is_js_ts && b == b'/' && i + 1 < n && bytes[i + 1] != b'/' && bytes[i + 1] != b'*' {
            let mut p = i;
            let mut prev = b'\n';
            while p > 0 {
                p -= 1;
                let c = bytes[p];
                if c != b' ' && c != b'\t' && c != b'\r' {
                    prev = c;
                    break;
                }
            }
            if matches!(
                prev,
                b'\n'
                    | b'('
                    | b','
                    | b'='
                    | b':'
                    | b';'
                    | b'!'
                    | b'&'
                    | b'|'
                    | b'?'
                    | b'['
                    | b'{'
            ) {
                let mut j = i + 1;
                let mut in_class = false;
                let mut closed = false;
                while j < n && bytes[j] != b'\n' {
                    let c = bytes[j];
                    if c == b'\\' {
                        j = (j + 2).min(n);
                        continue;
                    }
                    if c == b'[' {
                        in_class = true;
                    } else if c == b']' {
                        in_class = false;
                    } else if c == b'/' && !in_class {
                        closed = true;
                        j += 1;
                        break;
                    }
                    j += 1;
                }
                if closed {
                    i = j;
                    continue;
                }
            }
        }
        // Rust raw string literal: r"..." or r#"..."#
        if is_rs && b == b'r' && (i == 0 || !is_ident_char(bytes[i - 1])) {
            let mut j = i + 1;
            let mut hashes = 0usize;
            while j < n && bytes[j] == b'#' {
                hashes += 1;
                j += 1;
            }
            if j < n && bytes[j] == b'"' {
                j += 1;
                while j < n {
                    if bytes[j] == b'\n' {
                        line += 1;
                    }
                    if bytes[j] == b'"'
                        && j + hashes < n
                        && bytes[j + 1..j + 1 + hashes].iter().all(|&c| c == b'#')
                    {
                        j += 1 + hashes;
                        break;
                    }
                    j += 1;
                }
                i = j;
                continue;
            }
        }
        // Rust char literal: 'x', '\n', '\'', '\x7f', '\u{1234}' — never swallow lifetimes ('a, 'static).
        if is_rs && b == b'\'' {
            if i + 2 < n && bytes[i + 1] != b'\\' && bytes[i + 1] != b'\n' && bytes[i + 2] == b'\'' {
                i += 3;
                continue;
            }
            if i + 3 < n && bytes[i + 1] == b'\\' {
                let mut j = i + 2;
                while j < n && bytes[j] != b'\'' && bytes[j] != b'\n' && j - i <= 12 {
                    j += 1;
                }
                if j < n && bytes[j] == b'\'' {
                    i = j + 1;
                    continue;
                }
            }
            i += 1;
            continue;
        }
        // Quoted string literals: "...", '...', `...`
        if b == b'"' || b == b'\'' || b == b'`' {
            let quote = b;
            let backslash_escapes = !(is_go && quote == b'`');
            let allow_multiline = quote == b'`';
            if quote == b'\'' {
                // Only treat '\'' as a string literal if a matching quote closes on the same line
                // (avoids JSX/HTML prose apostrophes like "don't" swallowing the line).
                let mut j = i + 1;
                let mut closed = false;
                while j < n && bytes[j] != b'\n' {
                    if backslash_escapes && bytes[j] == b'\\' {
                        j = (j + 2).min(n);
                        continue;
                    }
                    if bytes[j] == b'\'' {
                        closed = true;
                        break;
                    }
                    j += 1;
                }
                if !closed {
                    i += 1;
                    continue;
                }
            } else if quote == b'`' {
                // Only consume a backtick literal if a closing unescaped backtick exists
                // (matches Python regex semantics and prevents regex literals like /[`]/ swallowing EOF).
                let mut j = i + 1;
                let mut closed = false;
                while j < n {
                    if backslash_escapes && bytes[j] == b'\\' {
                        j = (j + 2).min(n);
                        continue;
                    }
                    if bytes[j] == b'`' {
                        closed = true;
                        break;
                    }
                    j += 1;
                }
                if !closed {
                    i += 1;
                    continue;
                }
            }
            i += 1;
            while i < n {
                let c = bytes[i];
                if c == b'\n' {
                    if !allow_multiline {
                        break;
                    }
                    line += 1;
                }
                if backslash_escapes && c == b'\\' {
                    if i + 1 < n && bytes[i + 1] == b'\n' {
                        line += 1;
                    }
                    i = (i + 2).min(n);
                    continue;
                }
                i += 1;
                if c == quote {
                    break;
                }
            }
            continue;
        }
        // Module & decorator/call forms matching Python's `_MULTILANG_CALL_RE`.
        let matched_call: Option<(&str, &str)> = if (b == b'i' || b == b'I')
            && (i == 0 || !is_ident_char(bytes[i - 1]))
        {
            let rest = &text[i..];
            if let Some(kw) = ["implements_module!", "implementsModule", "ImplementsModule"]
                .iter()
                .find(|kw| rest.starts_with(*kw))
                .copied()
            {
                Some((kw, "module"))
            } else if rest.starts_with("implementsElement") {
                Some(("implementsElement", "decorator"))
            } else {
                None
            }
        } else if b == b'@' || b == b'#' || b == b'[' || b == b'.' {
            let rest = &text[i..];
            [
                "@implementsDecorator",
                "@implements",
                "@Implements",
                "#[implements",
                "[Implements",
                ".implements",
            ]
            .iter()
            .find(|kw| rest.starts_with(*kw))
            .copied()
            .map(|kw| (kw, "decorator"))
        } else {
            None
        };
        if let Some((kw, form)) = matched_call {
            let after_kw = i + kw.len();
            let call_line = line;
            let mut j = after_kw;
            while j < n && (bytes[j] == b' ' || bytes[j] == b'\t') {
                j += 1;
            }
            if j < n && bytes[j] == b'(' {
                j += 1;
                let args_start = j;
                let mut depth = 1usize;
                while j < n && depth > 0 {
                    if bytes[j] == b'\n' {
                        line += 1;
                    } else if bytes[j] == b'(' {
                        depth += 1;
                    } else if bytes[j] == b')' {
                        depth -= 1;
                        if depth == 0 {
                            break;
                        }
                    }
                    j += 1;
                }
                if depth == 0 {
                    let args = &bytes[args_start..j];
                    let mut k = 0usize;
                    while k < args.len() {
                        if args[k] == b'"' || args[k] == b'\'' {
                            let q = args[k];
                            let val_start = k + 1;
                            if let Some(id_len) = match_element_id(args, val_start) {
                                let val_end = val_start + id_len;
                                if val_end < args.len() && args[val_end] == q {
                                    let id = &text[args_start + val_start..args_start + val_end];
                                    if !id.starts_with("SRC-") {
                                        found.push((id.to_owned(), call_line, form.to_owned()));
                                    }
                                    k = val_end + 1;
                                    continue;
                                }
                            }
                        }
                        k += 1;
                    }
                    i = j + 1;
                    continue;
                }
            }
        }
        // JSX attribute: data-spec-id="..." or data-spec-id='...'
        if b == b'd' && text[i..].starts_with("data-spec-id") {
            let attr_len = "data-spec-id".len();
            let mut j = i + attr_len;
            let attr_line = line;
            while j < n
                && (bytes[j] == b' ' || bytes[j] == b'\t' || bytes[j] == b'\n' || bytes[j] == b'\r')
            {
                if bytes[j] == b'\n' {
                    line += 1;
                }
                j += 1;
            }
            if j < n && bytes[j] == b'=' {
                j += 1;
                while j < n
                    && (bytes[j] == b' '
                        || bytes[j] == b'\t'
                        || bytes[j] == b'\n'
                        || bytes[j] == b'\r')
                {
                    if bytes[j] == b'\n' {
                        line += 1;
                    }
                    j += 1;
                }
                if j < n && (bytes[j] == b'"' || bytes[j] == b'\'') {
                    let quote = bytes[j];
                    let val_start = j + 1;
                    if let Some(id_len) = match_element_id(bytes, val_start) {
                        let val_end = val_start + id_len;
                        if val_end < n && bytes[val_end] == quote {
                            let id = &text[val_start..val_end];
                            if !id.starts_with("SRC-") {
                                found.push((id.to_owned(), attr_line, "jsx".to_owned()));
                            }
                            i = val_end + 1;
                            continue;
                        }
                    }
                }
            }
            i += attr_len;
            continue;
        }
        i += 1;
    }

    found
}

fn take_ident(s: &str) -> Option<(&str, &str)> {
    let bytes = s.as_bytes();
    if bytes.is_empty() || !is_ident_start(bytes[0]) {
        return None;
    }
    let mut end = 1usize;
    while end < bytes.len() && is_ident_char(bytes[end]) {
        end += 1;
    }
    Some((&s[..end], &s[end..]))
}

fn skip_balanced(s: &str, open: u8, close: u8) -> Option<&str> {
    let bytes = s.as_bytes();
    if bytes.first() != Some(&open) {
        return None;
    }
    let mut depth = 0usize;
    for (idx, &b) in bytes.iter().enumerate() {
        if b == open {
            depth += 1;
        } else if b == close {
            depth -= 1;
            if depth == 0 {
                return Some(&s[idx + 1..]);
            }
        }
    }
    None
}

fn strip_leading_modifiers(mut s: &str) -> &str {
    loop {
        let prev = s;
        s = s.trim_start();
        for kw in [
            "export", "default", "async", "declare", "abstract", "unsafe",
        ] {
            if let Some(rest) = s.strip_prefix(kw)
                && rest.starts_with(|c: char| c.is_ascii_whitespace())
            {
                s = rest.trim_start();
            }
        }
        if let Some(rest) = s.strip_prefix("pub") {
            let trimmed = rest.trim_start();
            if trimmed.starts_with('(') {
                if let Some(after) = skip_balanced(trimmed, b'(', b')') {
                    s = after.trim_start();
                }
            } else if rest.starts_with(|c: char| c.is_ascii_whitespace()) {
                s = trimmed;
            }
        }
        if let Some(rest) = s.strip_prefix("extern") {
            let mut r = rest.trim_start();
            if r.starts_with('"')
                && let Some(end) = r[1..].find('"')
            {
                r = r[end + 2..].trim_start();
            }
            if rest.starts_with(|c: char| c.is_ascii_whitespace()) {
                s = r;
            }
        }
        if s == prev {
            break;
        }
    }
    s
}

fn extract_phase1_def(line: &str) -> Option<(usize, String)> {
    let indent = line.chars().take_while(|c| c.is_whitespace()).count();
    let s = strip_leading_modifiers(line);

    // Go: `func (r *Recv) Name(...)` or `func Name(...)`
    if let Some(rest) = s.strip_prefix("func")
        && rest.starts_with(|c: char| c.is_ascii_whitespace() || c == '(')
    {
        let mut r = rest.trim_start();
        if r.starts_with('(') {
            r = skip_balanced(r, b'(', b')')?.trim_start();
        }
        return take_ident(r).map(|(name, _)| (indent, name.to_owned()));
    }

    // Rust: `impl<T> Trait for Type<T>` or `impl<T> Type<T>`
    if let Some(rest) = s.strip_prefix("impl")
        && rest.starts_with(|c: char| c.is_ascii_whitespace() || c == '<')
    {
        let mut r = rest.trim_start();
        if r.starts_with('<') {
            r = skip_balanced(r, b'<', b'>')?.trim_start();
        }
        // Take the target after ` for ` if present.
        if let Some(for_pos) = r.find(" for ") {
            r = r[for_pos + 5..].trim_start();
        }
        let r = r.trim_start_matches(['&', '*']);
        let mut last_ident = None;
        if let Some((name, after)) = take_ident(r) {
            last_ident = Some(name.to_owned());
            if let Some(tail) = after.strip_prefix("::")
                && let Some((next, _)) = take_ident(tail)
            {
                last_ident = Some(next.to_owned());
            }
        }
        return last_ident.map(|name| (indent, name));
    }

    // JS/TS/Rust/Go/Python declarations
    for kw in [
        "function*",
        "function",
        "class",
        "const",
        "let",
        "var",
        "interface",
        "type",
        "enum",
        "fn",
        "struct",
        "trait",
        "static",
        "mod",
        "def",
    ] {
        if let Some(rest) = s.strip_prefix(kw)
            && rest.starts_with(|c: char| c.is_ascii_whitespace())
            && let Some((name, _)) = take_ident(rest.trim_start())
        {
            return Some((indent, name.to_owned()));
        }
    }

    None
}

fn is_skippable_phase1_line(trimmed: &str) -> bool {
    trimmed.is_empty()
        || trimmed.starts_with("//")
        || trimmed.starts_with("/*")
        || trimmed.starts_with('*')
        || trimmed.starts_with("*/")
        || trimmed.starts_with('#')
        || trimmed.starts_with('@')
}

/// Resolve the symbol name that a marker at 1-based `line` binds to in TS/JS/Rust/Go source text.
/// @implements COM-3162
pub fn resolve_phase1_symbol(text: &str, line: usize) -> Option<String> {
    let lines: Vec<&str> = text.split('\n').collect();
    if line < 1 || line > lines.len() {
        return None;
    }
    let marker_line = lines[line - 1];
    let indent = marker_line
        .chars()
        .take_while(|c| c.is_whitespace())
        .count();

    if let Some((_, sym)) = extract_phase1_def(marker_line) {
        return Some(sym);
    }

    for &nxt in &lines[line..] {
        let trimmed = nxt.trim();
        if is_skippable_phase1_line(trimmed) {
            continue;
        }
        if let Some((next_indent, sym)) = extract_phase1_def(nxt)
            && next_indent <= indent
        {
            return Some(sym);
        }
        break;
    }

    for prev in (0..line - 1).rev() {
        if let Some((prev_indent, sym)) = extract_phase1_def(lines[prev])
            && prev_indent < indent
        {
            return Some(sym);
        }
    }

    None
}

/// Extract markers and resolve symbol-level bindings for Phase 1 source files
/// (`.ts`, `.tsx`, `.js`, `.mjs`, `.cjs`, `.rs`, `.go`).
/// Returns an empty vector for unsupported extensions.
/// @implements COM-3162
pub fn scan_phase1_rust_bindings(text: &str, path: &str) -> Vec<Phase1Binding> {
    if !is_phase1_extension(path) {
        return Vec::new();
    }
    let markers = scan_phase1_markers(text, path);
    if markers.is_empty() {
        return Vec::new();
    }
    markers
        .into_iter()
        .map(|(element_id, line, form)| {
            let symbol = resolve_phase1_symbol(text, line).unwrap_or_default();
            Phase1Binding {
                element_id,
                path: path.to_owned(),
                line,
                form,
                symbol,
            }
        })
        .collect()
}

#[cfg(test)]
mod phase1_tests {
    use super::*;

    #[test]
    fn phase1_supports_all_phase1_extensions() {
        for ext in [".ts", ".tsx", ".js", ".mjs", ".cjs", ".rs", ".go"] {
            assert!(is_phase1_extension(&format!("src/sample{ext}")));
        }
        assert!(!is_phase1_extension("src/sample.py"));
        assert!(!is_phase1_extension("src/sample.md"));
        assert!(scan_phase1_rust_bindings("// @implements COM-1\nfn f() {}", "a.py").is_empty());
    }

    #[test]
    fn phase1_scans_ts_tsx_js_mjs_cjs_markers_and_symbols() {
        let tsx = concat!(
            "// @implements COM-101, SRC-999\n",
            "export function Widget() {\n",
            "  const note = \"// @implements COM-999\";\n",
            "  return <div data-spec-id=\"COM-102\"><span data-spec-id=\"SRC-103\" /></div>;\n",
            "}\n",
        );
        let rows = scan_phase1_rust_bindings(tsx, "ui/Widget.tsx");
        assert_eq!(
            rows,
            vec![
                Phase1Binding {
                    element_id: "COM-101".into(),
                    path: "ui/Widget.tsx".into(),
                    line: 1,
                    form: "comment".into(),
                    symbol: "Widget".into(),
                },
                Phase1Binding {
                    element_id: "COM-102".into(),
                    path: "ui/Widget.tsx".into(),
                    line: 4,
                    form: "jsx".into(),
                    symbol: "Widget".into(),
                },
            ]
        );

        let cjs = "/* @implements COM-104.run */\nasync function runJob() {}\n";
        let cjs_rows = scan_phase1_rust_bindings(cjs, "scripts/job.cjs");
        assert_eq!(cjs_rows.len(), 1);
        assert_eq!(cjs_rows[0].element_id, "COM-104.run");
        assert_eq!(cjs_rows[0].symbol, "runJob");
    }

    #[test]
    fn phase1_scans_rust_declarations_and_skips_attributes() {
        let rs = concat!(
            "/// @implements COM-201\n",
            "#[derive(Debug)]\n",
            "pub struct Scanner;\n",
            "\n",
            "impl Scanner {\n",
            "    // @implements COM-202, COM-203.scan\n",
            "    pub(crate) async fn scan(&self) {}\n",
            "}\n",
            "\n",
            "const RAW: &str = r#\"// @implements COM-888\"#;\n",
        );
        let rows = scan_phase1_rust_bindings(rs, "crates/demo/src/lib.rs");
        assert_eq!(
            rows,
            vec![
                Phase1Binding {
                    element_id: "COM-201".into(),
                    path: "crates/demo/src/lib.rs".into(),
                    line: 1,
                    form: "comment".into(),
                    symbol: "Scanner".into(),
                },
                Phase1Binding {
                    element_id: "COM-202".into(),
                    path: "crates/demo/src/lib.rs".into(),
                    line: 6,
                    form: "comment".into(),
                    symbol: "scan".into(),
                },
                Phase1Binding {
                    element_id: "COM-203.scan".into(),
                    path: "crates/demo/src/lib.rs".into(),
                    line: 6,
                    form: "comment".into(),
                    symbol: "scan".into(),
                },
            ]
        );
    }

    #[test]
    fn phase1_scans_go_functions_methods_and_raw_strings() {
        let go = concat!(
            "// @implements COM-301\n",
            "type Server struct{}\n",
            "\n",
            "// @implements COM-302\n",
            "func (s *Server) Handle() {\n",
            "    _ = `// @implements COM-777`\n",
            "}\n",
            "\n",
            "func Start() {} // @implements COM-303\n",
        );
        let rows = scan_phase1_rust_bindings(go, "cmd/server.go");
        assert_eq!(
            rows,
            vec![
                Phase1Binding {
                    element_id: "COM-301".into(),
                    path: "cmd/server.go".into(),
                    line: 1,
                    form: "comment".into(),
                    symbol: "Server".into(),
                },
                Phase1Binding {
                    element_id: "COM-302".into(),
                    path: "cmd/server.go".into(),
                    line: 4,
                    form: "comment".into(),
                    symbol: "Handle".into(),
                },
                Phase1Binding {
                    element_id: "COM-303".into(),
                    path: "cmd/server.go".into(),
                    line: 9,
                    form: "comment".into(),
                    symbol: "Start".into(),
                },
            ]
        );
    }
}
