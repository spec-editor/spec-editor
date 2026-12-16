//! Native multi-threaded tokio server (`se-server`) owning model index, element CRUD,
//! SQLite journal with incremental projections, and the `:8088` MCP/HTTP `storage_call`
//! endpoint matching `src/storage/remote.py:handle_storage_call`.
//!
//! @implements COM-3071

use axum::{
    Json, Router,
    extract::State,
    http::StatusCode,
    response::IntoResponse,
    routing::{get, post},
};
use chrono::Utc;
use se_model_index::{ModelIndex, Record, Schema};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque},
    fs,
    net::SocketAddr,
    path::{Path, PathBuf},
    sync::{Arc, Mutex, OnceLock, RwLock},
};
use tokio::net::TcpListener;
use tracestorage::{
    backend::{Backend, EmbeddedBackend},
    journal_backend::{Append, JournalBackend, SqliteJournal},
    model_history,
};
use viz_source_spec_editor::python_yaml::PyValue;

pub type Result<T> = std::result::Result<T, String>;

/// Default element statuses matching `src/storage/models.py:ElementStatus`.
fn default_schema() -> Schema {
    Schema {
        statuses: [
            "draft",
            "reviewed",
            "tested",
            "confirmed",
            "blocked",
            "deprecated",
        ]
        .into_iter()
        .map(String::from)
        .collect(),
        ..Schema::default()
    }
}

/// Request payload for `handle_storage_call_native`.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct StorageCallRequest {
    pub project_path: PathBuf,
    pub op: String,
    #[serde(default)]
    pub args: Value,
    #[serde(default)]
    pub token: String,
}

/// Error payload matching `src/storage/remote.py:_error_payload`.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct StorageErrorPayload {
    #[serde(rename = "type")]
    pub error_type: String,
    pub module: String,
    pub message: String,
    #[serde(default)]
    pub attrs: Map<String, Value>,
}

/// Response payload matching `src/storage/remote.py:handle_storage_call`.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct StorageCallResponse {
    pub status: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub value: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub error: Option<StorageErrorPayload>,
}

impl StorageCallResponse {
    pub fn ok(value: Value) -> Self {
        Self {
            status: "ok".into(),
            value: Some(value),
            error: None,
        }
    }

    pub fn err(
        error_type: impl Into<String>,
        module: impl Into<String>,
        message: impl Into<String>,
        attrs: Map<String, Value>,
    ) -> Self {
        Self {
            status: "error".into(),
            value: None,
            error: Some(StorageErrorPayload {
                error_type: error_type.into(),
                module: module.into(),
                message: message.into(),
                attrs,
            }),
        }
    }

    fn remote_error(message: impl Into<String>) -> Self {
        Self::err(
            "RemoteStorageError",
            "src.storage.remote",
            message,
            Map::new(),
        )
    }

    fn key_error(message: impl Into<String>) -> Self {
        Self::err("KeyError", "builtins", message, Map::new())
    }

    fn model_error(
        error_type: &str,
        message: impl Into<String>,
        element_id: Option<&str>,
    ) -> Self {
        let mut attrs = Map::new();
        if let Some(id) = element_id {
            attrs.insert("element_id".into(), Value::String(id.into()));
        }
        Self::err(error_type, "src.storage.models", message, attrs)
    }
}

/// Per-project server state owning `ModelIndex` and `EmbeddedBackend` (SQLite journal + projections).
///
/// @implements COM-3071
pub struct ProjectState {
    pub root: PathBuf,
    pub token: String,
    pub index: RwLock<ModelIndex>,
    pub reserved_ids: Mutex<HashSet<String>>,
    pub journal: Arc<EmbeddedBackend>,
    pub journal_writer: SqliteJournal,
}

impl ProjectState {
    pub fn open(root: impl AsRef<Path>) -> Result<Self> {
        let root_path = root.as_ref();
        fs::create_dir_all(root_path).map_err(|e| e.to_string())?;
        let root = root_path.canonicalize().map_err(|e| e.to_string())?;
        let token = ensure_token(&root)?;
        let mut index = ModelIndex::open(&root, default_schema())?;
        index.refresh()?;
        if !tracestorage::storage::path(&root).is_file() {
            let store = tracestorage::storage::Store::create(&root)?;
            store.initialize_history()?;
            store.finish_migration()?;
        } else {
            let store = tracestorage::storage::Store::open(&root)?;
            store.initialize_history()?;
        }
        let journal = Arc::new(EmbeddedBackend::open(&root)?);
        let journal_writer = SqliteJournal::open(&root)?;
        Ok(Self {
            root,
            token,
            index: RwLock::new(index),
            reserved_ids: Mutex::new(HashSet::new()),
            journal,
            journal_writer,
        })
    }

    /// Fold incremental SQLite journal projections (`model_history_v2`).
    pub fn fold_projections(&self) -> Result<Value> {
        let state = model_history::fold(self.journal.as_ref())?;
        serde_json::to_value(state).map_err(|e| e.to_string())
    }

    /// Current journal head sequence number.
    pub fn journal_head(&self) -> Result<i64> {
        self.journal.journal_head()
    }
}

/// Shared registry of open projects so `handle_storage_call_native(req)` can serve
/// multiple projects concurrently without reloading the index on every call.
#[derive(Default)]
pub struct ServerState {
    projects: Mutex<HashMap<PathBuf, Arc<ProjectState>>>,
    default_project: RwLock<Option<PathBuf>>,
}

impl ServerState {
    pub fn new(default_project: Option<PathBuf>) -> Self {
        Self {
            projects: Mutex::new(HashMap::new()),
            default_project: RwLock::new(default_project),
        }
    }

    pub fn project(&self, project_path: &Path) -> Result<Arc<ProjectState>> {
        let canonical = if project_path.exists() {
            project_path.canonicalize().map_err(|e| e.to_string())?
        } else {
            fs::create_dir_all(project_path).map_err(|e| e.to_string())?;
            project_path.canonicalize().map_err(|e| e.to_string())?
        };
        let mut guard = self.projects.lock().map_err(|e| e.to_string())?;
        if let Some(existing) = guard.get(&canonical) {
            return Ok(existing.clone());
        }
        let state = Arc::new(ProjectState::open(&canonical)?);
        guard.insert(canonical, state.clone());
        Ok(state)
    }

    pub fn default_project_path(&self) -> Option<PathBuf> {
        self.default_project.read().ok().and_then(|g| g.clone())
    }
}

fn global_server_state() -> &'static Arc<ServerState> {
    static STATE: OnceLock<Arc<ServerState>> = OnceLock::new();
    STATE.get_or_init(|| {
        let default_project = std::env::var_os("SPEC_EDITOR_PROJECT_PATH").map(PathBuf::from);
        Arc::new(ServerState::new(default_project))
    })
}

/// Read or create `runtime/storage-call.token` (mode 0600 on Unix), matching `src/storage/remote.py:ensure_token`.
pub fn ensure_token(project_path: &Path) -> Result<String> {
    let path = project_path.join("runtime").join("storage-call.token");
    if let Ok(raw) = fs::read_to_string(&path) {
        let trimmed = raw.trim();
        if !trimmed.is_empty() {
            return Ok(trimmed.to_owned());
        }
    }
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
    }
    let mut bytes = [0u8; 32];
    getrandom::fill(&mut bytes).map_err(|e| e.to_string())?;
    let token = hex_encode(&bytes);
    let tmp = path.with_extension("tmp");
    fs::write(&tmp, &token).map_err(|e| e.to_string())?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    }
    fs::rename(&tmp, &path).map_err(|e| e.to_string())?;
    Ok(token)
}

/// Write `runtime/mcp-http.json` so `src/storage/remote.py:server_port` discovers this server.
pub fn write_mcp_http_record(project_path: &Path, port: u16) -> Result<()> {
    let runtime_dir = project_path.join("runtime");
    fs::create_dir_all(&runtime_dir).map_err(|e| e.to_string())?;
    let path = runtime_dir.join("mcp-http.json");
    let body = serde_json::to_string(&json!({
        "pid": std::process::id(),
        "port": port,
    }))
    .map_err(|e| e.to_string())?;
    let tmp = path.with_extension("tmp");
    fs::write(&tmp, body).map_err(|e| e.to_string())?;
    fs::rename(&tmp, &path).map_err(|e| e.to_string())?;
    Ok(())
}

fn hex_encode(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut out = String::with_capacity(bytes.len() * 2);
    for &b in bytes {
        out.push(HEX[(b >> 4) as usize] as char);
        out.push(HEX[(b & 0x0f) as usize] as char);
    }
    out
}

fn constant_time_eq(a: &str, b: &str) -> bool {
    let ab = a.as_bytes();
    let bb = b.as_bytes();
    if ab.len() != bb.len() {
        return false;
    }
    let mut diff = 0u8;
    for (&x, &y) in ab.iter().zip(bb.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn is_non_element_id(id: &str) -> bool {
    if id.is_empty() || id.contains('#') {
        return true;
    }
    if let Some(rest) = id.strip_prefix("AC-")
        && !rest.is_empty()
        && rest.bytes().all(|b| b.is_ascii_digit())
    {
        return true;
    }
    // Run id: `<role>-<12 hex>` or bare 12 hex
    let tail = id.rsplit('-').next().unwrap_or("");
    if tail.len() == 12
        && tail
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        let prefix = &id[..id.len() - tail.len()];
        if prefix.is_empty()
            || prefix
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
        {
            return true;
        }
    }
    false
}

fn record_to_summary_json(record: &Record) -> Result<Value> {
    let summary = record.summary()?;
    Ok(summary.json_value())
}

fn record_to_element_json(record: &Record) -> Result<Value> {
    let summary = record.summary()?.json_value();
    let fm = record.frontmatter()?.json_value();
    let mut obj = summary
        .as_object()
        .cloned()
        .ok_or_else(|| "summary is not an object".to_owned())?;
    obj.remove("content_hash");
    obj.insert("content".into(), Value::String(record.body.clone()));
    if let Some(prov) = fm.get("provenance") {
        obj.insert("provenance".into(), prov.clone());
    } else {
        obj.entry("provenance".to_owned()).or_insert(Value::Null);
    }
    if let Some(arch) = fm.get("implementation_architect") {
        obj.insert("implementation_architect".into(), arch.clone());
    }
    Ok(Value::Object(obj))
}

fn render_element_markdown(element: &Map<String, Value>) -> Result<String> {
    let mut fm = serde_yaml_ng::Mapping::new();
    let put = |map: &mut serde_yaml_ng::Mapping, k: &str, v: &Value| -> Result<()> {
        let yv = serde_yaml_ng::to_value(v).map_err(|e| e.to_string())?;
        map.insert(serde_yaml_ng::Value::String(k.to_owned()), yv);
        Ok(())
    };
    for key in ["aspect", "element_type", "id", "title", "status"] {
        if let Some(v) = element.get(key) {
            put(&mut fm, key, v)?;
        }
    }
    if let Some(parent) = element.get("parent")
        && !parent.is_null()
    {
        put(&mut fm, "parent", parent)?;
    }
    for key in ["children", "tags", "derived_from", "covered_by"] {
        if let Some(v) = element.get(key)
            && v.as_array().is_some_and(|a| !a.is_empty())
        {
            put(&mut fm, key, v)?;
        }
    }
    if let Some(rels) = element.get("relationships")
        && rels.as_object().is_some_and(|m| !m.is_empty())
    {
        put(&mut fm, "relationships", rels)?;
    }
    for key in ["provenance", "implementation_architect"] {
        if let Some(v) = element.get(key)
            && !v.is_null()
        {
            put(&mut fm, key, v)?;
        }
    }
    if let Some(attrs) = element.get("attributes").and_then(Value::as_object) {
        for (k, v) in attrs {
            put(&mut fm, k, v)?;
        }
    }
    let yaml = serde_yaml_ng::to_string(&fm).map_err(|e| e.to_string())?;
    let content = element
        .get("content")
        .and_then(Value::as_str)
        .unwrap_or("");
    let mut out = String::with_capacity(yaml.len() + content.len() + 16);
    out.push_str("---\n");
    out.push_str(&yaml);
    if !yaml.ends_with('\n') {
        out.push('\n');
    }
    out.push_str("---\n");
    if !content.is_empty() {
        out.push_str(content);
        if !content.ends_with('\n') {
            out.push('\n');
        }
    }
    Ok(out)
}

fn rel_aspect_path(root: &Path, full: &Path) -> String {
    let aspects = root.join("aspects");
    full.strip_prefix(&aspects)
        .unwrap_or(full)
        .to_string_lossy()
        .replace('\\', "/")
}

fn slice_window<T>(items: Vec<T>, offset: usize, limit: usize) -> Vec<T> {
    let iter = items.into_iter().skip(offset);
    if limit > 0 {
        iter.take(limit).collect()
    } else {
        iter.collect()
    }
}

fn execute_storage_call(state: &ProjectState, req: &StorageCallRequest) -> StorageCallResponse {
    // Re-read token from disk if updated, or compare with state's token
    let expected = ensure_token(&state.root).unwrap_or_else(|_| state.token.clone());
    if !constant_time_eq(&req.token, &expected) {
        return StorageCallResponse::remote_error("storage_call refused: bad token");
    }

    let args = req.args.as_object();
    let get_str = |key: &str| -> Option<&str> {
        args.and_then(|m| m.get(key)).and_then(Value::as_str)
    };
    let get_usize = |key: &str| -> usize {
        args.and_then(|m| m.get(key))
            .and_then(Value::as_u64)
            .unwrap_or(0) as usize
    };

    match req.op.as_str() {
        "read_element" => {
            let Some(element_id) = get_str("element_id") else {
                return StorageCallResponse::remote_error("read_element requires element_id");
            };
            if is_non_element_id(element_id) {
                return StorageCallResponse::model_error(
                    "NonElementIdError",
                    format!(
                        "'{element_id}' cannot be an element id; resolve a criterion ref to its element before reading"
                    ),
                    Some(element_id),
                );
            }
            let guard = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let Some(record) = guard.get(element_id) else {
                return StorageCallResponse::key_error(format!(
                    "Element '{element_id}' not found"
                ));
            };
            match record_to_element_json(record) {
                Ok(val) => StorageCallResponse::ok(val),
                Err(e) => StorageCallResponse::remote_error(e),
            }
        }
        "write_element" => {
            let Some(element_val) = args.and_then(|m| m.get("element")) else {
                return StorageCallResponse::remote_error("write_element requires element");
            };
            let Some(element_obj) = element_val.as_object() else {
                return StorageCallResponse::remote_error("element must be an object");
            };
            let intent = get_str("intent");
            let id_prefix = get_str("id_prefix");
            let actor = get_str("actor").map(str::to_owned);
            let run_id = get_str("run_id").map(str::to_owned);

            let mut element = element_obj.clone();
            let mut element_id = element
                .get("id")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_owned();

            let mut index = match state.index.write() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };

            if element_id.is_empty()
                && let Some(prefix) = id_prefix
            {
                let mut reserved = match state.reserved_ids.lock() {
                    Ok(g) => g,
                    Err(e) => return StorageCallResponse::remote_error(e.to_string()),
                };
                element_id = allocate_id_locked(&index, &mut reserved, prefix);
                element.insert("id".into(), Value::String(element_id.clone()));
            }
            if element_id.is_empty() {
                return StorageCallResponse::remote_error("element.id is required");
            }

            let existing = index.get(&element_id).cloned();
            if intent == Some("create") && existing.is_some() {
                return StorageCallResponse::model_error(
                    "ElementIdConflictError",
                    format!(
                        "Element with ID '{element_id}' already exists. Use a different ID or delete the existing one."
                    ),
                    Some(&element_id),
                );
            }
            if intent == Some("update") && existing.is_none() {
                return StorageCallResponse::model_error(
                    "ElementNotFoundForUpdateError",
                    format!(
                        "Cannot update '{element_id}': no element with this ID exists. Declare intent='create' to create a new element."
                    ),
                    Some(&element_id),
                );
            }

            let aspect = element
                .get("aspect")
                .and_then(Value::as_str)
                .unwrap_or("misc");
            let target_path = if let Some(ref prev) = existing {
                prev.path.clone()
            } else {
                state
                    .root
                    .join("aspects")
                    .join(aspect)
                    .join(format!("{element_id}.md"))
            };
            if let Some(parent) = target_path.parent()
                && let Err(e) = fs::create_dir_all(parent)
            {
                return StorageCallResponse::remote_error(e.to_string());
            }

            let before_hash = if let Some(ref prev) = existing {
                if let Ok(prev_bytes) = fs::read(&prev.path) {
                    state
                        .journal
                        .put_blob("elements", ".md", &prev_bytes)
                        .ok()
                } else {
                    Some(prev.file_hash.clone())
                }
            } else {
                None
            };

            let markdown = match render_element_markdown(&element) {
                Ok(m) => m,
                Err(e) => return StorageCallResponse::remote_error(e),
            };
            let tmp_path = target_path.with_extension("md.tmp");
            if let Err(e) = fs::write(&tmp_path, markdown.as_bytes()) {
                return StorageCallResponse::remote_error(e.to_string());
            }
            if let Err(e) = fs::rename(&tmp_path, &target_path) {
                let _ = fs::remove_file(&tmp_path);
                return StorageCallResponse::remote_error(e.to_string());
            }
            if let Err(e) = index.apply(std::slice::from_ref(&target_path)) {
                return StorageCallResponse::remote_error(e);
            }
            if let Ok(mut reserved) = state.reserved_ids.lock() {
                reserved.remove(&element_id);
            }
            let rel_path = rel_aspect_path(&state.root, &target_path);
            let status_str = element
                .get("status")
                .and_then(Value::as_str)
                .unwrap_or("draft")
                .to_owned();
            drop(index);

            // Persist blob + journal event + incremental SQLite projection fold.
            if let Ok(after_hash) = state
                .journal
                .put_blob("elements", ".md", markdown.as_bytes())
            {
                let action = if existing.is_some() {
                    "updated"
                } else {
                    "created"
                };
                let event = json!({
                    "ts": Utc::now().to_rfc3339(),
                    "kind": "element/changed",
                    "run_id": run_id,
                    "agent": actor,
                    "elements": [element_id],
                    "payload": {
                        "element_id": element_id,
                        "action": action,
                        "path": rel_path,
                        "status": status_str,
                        "before_hash": before_hash,
                        "after_hash": after_hash,
                    },
                });
                match state
                    .journal_writer
                    .append_batch(vec![Append {
                        owner: None,
                        event,
                        request_id: None,
                    }]) {
                    Ok(_) => {
                        if let Err(e) = model_history::fold(state.journal.as_ref()) {
                            eprintln!("se-server projection fold error: {e}");
                        }
                    }
                    Err(e) => eprintln!("se-server journal append error: {e}"),
                }
            }

            StorageCallResponse::ok(json!({
                "element_id": element_id,
                "merged": false,
                "kept_fields": [],
            }))
        }
        "delete_element" => {
            let Some(element_id) = get_str("element_id") else {
                return StorageCallResponse::remote_error("delete_element requires element_id");
            };
            let mut index = match state.index.write() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let Some(existing) = index.get(element_id).cloned() else {
                return StorageCallResponse::key_error(format!(
                    "Element '{element_id}' not found"
                ));
            };
            let before_hash = fs::read(&existing.path)
                .ok()
                .and_then(|bytes| state.journal.put_blob("elements", ".md", &bytes).ok());
            if let Err(e) = fs::remove_file(&existing.path) {
                return StorageCallResponse::remote_error(e.to_string());
            }
            if let Err(e) = index.apply(std::slice::from_ref(&existing.path)) {
                return StorageCallResponse::remote_error(e);
            }
            let rel_path = rel_aspect_path(&state.root, &existing.path);
            drop(index);

            let event = json!({
                "ts": Utc::now().to_rfc3339(),
                "kind": "element/changed",
                "run_id": Value::Null,
                "agent": Value::Null,
                "elements": [element_id],
                "payload": {
                    "element_id": element_id,
                    "action": "deleted",
                    "path": rel_path,
                    "before_hash": before_hash,
                    "after_hash": Value::Null,
                },
            });
            if state
                .journal_writer
                .append_batch(vec![Append {
                    owner: None,
                    event,
                    request_id: None,
                }])
                .is_ok()
            {
                let _ = model_history::fold(state.journal.as_ref());
            }

            StorageCallResponse::ok(Value::Null)
        }
        "allocate_id" => {
            let Some(prefix) = get_str("prefix") else {
                return StorageCallResponse::remote_error("allocate_id requires prefix");
            };
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let mut reserved = match state.reserved_ids.lock() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let id = allocate_id_locked(&index, &mut reserved, prefix);
            StorageCallResponse::ok(Value::String(id))
        }
        "list_all" => {
            let offset = get_usize("offset");
            let limit = get_usize("limit");
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let mut out = Vec::new();
            for rec in index.records() {
                match record_to_summary_json(&rec) {
                    Ok(v) => out.push(v),
                    Err(e) => return StorageCallResponse::remote_error(e),
                }
            }
            StorageCallResponse::ok(Value::Array(slice_window(out, offset, limit)))
        }
        "list_aspect" => {
            let Some(aspect_name) = get_str("aspect_name") else {
                return StorageCallResponse::remote_error("list_aspect requires aspect_name");
            };
            let offset = get_usize("offset");
            let limit = get_usize("limit");
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let mut out = Vec::new();
            for rec in index.records() {
                if rec.index_fields.get("aspect").and_then(PyValue::text) == Some(aspect_name) {
                    match record_to_summary_json(&rec) {
                        Ok(v) => out.push(v),
                        Err(e) => return StorageCallResponse::remote_error(e),
                    }
                }
            }
            StorageCallResponse::ok(Value::Array(slice_window(out, offset, limit)))
        }
        "list_by_type" => {
            let Some(aspect_name) = get_str("aspect_name") else {
                return StorageCallResponse::remote_error("list_by_type requires aspect_name");
            };
            let Some(element_type) = get_str("element_type") else {
                return StorageCallResponse::remote_error("list_by_type requires element_type");
            };
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let mut out = Vec::new();
            for rec in index.records() {
                if rec.index_fields.get("aspect").and_then(PyValue::text) == Some(aspect_name) {
                    match record_to_summary_json(&rec) {
                        Ok(v) => {
                            if v.get("element_type").and_then(Value::as_str) == Some(element_type) {
                                out.push(v);
                            }
                        }
                        Err(e) => return StorageCallResponse::remote_error(e),
                    }
                }
            }
            StorageCallResponse::ok(Value::Array(out))
        }
        "search" => {
            let query = get_str("query").unwrap_or("").to_lowercase();
            let offset = get_usize("offset");
            let limit = get_usize("limit");
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let mut out = Vec::new();
            for rec in index.records() {
                if query.is_empty() || rec.search_text().contains(&query) {
                    match record_to_summary_json(&rec) {
                        Ok(v) => out.push(v),
                        Err(e) => return StorageCallResponse::remote_error(e),
                    }
                }
            }
            StorageCallResponse::ok(Value::Array(slice_window(out, offset, limit)))
        }
        "find_related" => {
            let Some(element_id) = get_str("element_id") else {
                return StorageCallResponse::remote_error("find_related requires element_id");
            };
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let mut related_ids = BTreeSet::new();
            if let Some(rec) = index.get(element_id)
                && let Ok(summary) = record_to_summary_json(rec)
            {
                if let Some(p) = summary.get("parent").and_then(Value::as_str) {
                    related_ids.insert(p.to_owned());
                }
                for arr_key in ["children", "derived_from", "covered_by"] {
                    if let Some(arr) = summary.get(arr_key).and_then(Value::as_array) {
                        for v in arr {
                            if let Some(s) = v.as_str() {
                                related_ids.insert(s.to_owned());
                            }
                        }
                    }
                }
                if let Some(rels) = summary.get("relationships").and_then(Value::as_object) {
                    for entries in rels.values() {
                        if let Some(arr) = entries.as_array() {
                            for entry in arr {
                                if let Some(t) = entry.get("target").and_then(Value::as_str) {
                                    related_ids.insert(t.to_owned());
                                }
                            }
                        }
                    }
                }
            }
            if let Ok(rev) = index.reverse_relationships()
                && let Some(sources) = rev.get(element_id)
            {
                for (src_id, _) in sources {
                    related_ids.insert(src_id.clone());
                }
            }
            for rec in index.records() {
                if rec.index_fields.get("parent").and_then(PyValue::text) == Some(element_id)
                    && let Some(cid) = rec.index_fields.get("id").and_then(PyValue::text)
                {
                    related_ids.insert(cid.to_owned());
                }
            }
            related_ids.remove(element_id);
            let mut out = Vec::new();
            for rid in related_ids {
                if let Some(rec) = index.get(&rid)
                    && let Ok(v) = record_to_summary_json(rec)
                {
                    out.push(v);
                }
            }
            StorageCallResponse::ok(Value::Array(out))
        }
        "subtree_ids" => {
            let roots: Vec<String> = args
                .and_then(|m| m.get("roots"))
                .and_then(Value::as_array)
                .map(|arr| {
                    arr.iter()
                        .filter_map(Value::as_str)
                        .map(str::to_owned)
                        .collect()
                })
                .unwrap_or_default();
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let mut children_by_parent: HashMap<String, Vec<String>> = HashMap::new();
            for rec in index.records() {
                if let Some(parent) = rec.index_fields.get("parent").and_then(PyValue::text)
                    && let Some(cid) = rec.index_fields.get("id").and_then(PyValue::text)
                {
                    children_by_parent
                        .entry(parent.to_owned())
                        .or_default()
                        .push(cid.to_owned());
                }
            }
            let mut visited = BTreeSet::new();
            let mut queue = VecDeque::new();
            for r in roots {
                if index.get(&r).is_some() && visited.insert(r.clone()) {
                    queue.push_back(r);
                }
            }
            while let Some(curr) = queue.pop_front() {
                if let Some(kids) = children_by_parent.get(&curr) {
                    for kid in kids {
                        if visited.insert(kid.clone()) {
                            queue.push_back(kid.clone());
                        }
                    }
                }
            }
            let out: Vec<Value> = visited.into_iter().map(Value::String).collect();
            StorageCallResponse::ok(Value::Array(out))
        }
        "get_summaries" => {
            let ids: Vec<String> = args
                .and_then(|m| m.get("element_ids"))
                .and_then(Value::as_array)
                .map(|arr| {
                    arr.iter()
                        .filter_map(Value::as_str)
                        .map(str::to_owned)
                        .collect()
                })
                .unwrap_or_default();
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let mut map = Map::new();
            for id in ids {
                if let Some(rec) = index.get(&id) {
                    match record_to_summary_json(rec) {
                        Ok(v) => {
                            map.insert(id, v);
                        }
                        Err(e) => return StorageCallResponse::remote_error(e),
                    }
                }
            }
            StorageCallResponse::ok(Value::Object(map))
        }
        "get_element_path" => {
            let Some(element_id) = get_str("element_id") else {
                return StorageCallResponse::remote_error("get_element_path requires element_id");
            };
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let val = index
                .get(element_id)
                .map(|rec| Value::String(rel_aspect_path(&state.root, &rec.path)))
                .unwrap_or(Value::Null);
            StorageCallResponse::ok(val)
        }
        "get_element_paths" => {
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let mut map = Map::new();
            for id in index.ids() {
                if let Some(rec) = index.get(id) {
                    map.insert(
                        id.clone(),
                        Value::String(rel_aspect_path(&state.root, &rec.path)),
                    );
                }
            }
            StorageCallResponse::ok(Value::Object(map))
        }
        "element_location" => {
            let Some(element_id) = get_str("element_id") else {
                return StorageCallResponse::remote_error("element_location requires element_id");
            };
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let val = index
                .get(element_id)
                .map(|rec| Value::String(rec.path.to_string_lossy().into_owned()))
                .unwrap_or(Value::Null);
            StorageCallResponse::ok(val)
        }
        "count_all" => {
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            StorageCallResponse::ok(json!(index.ids().len()))
        }
        "count_aspect" => {
            let Some(aspect_name) = get_str("aspect_name") else {
                return StorageCallResponse::remote_error("count_aspect requires aspect_name");
            };
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let count = index
                .records()
                .iter()
                .filter(|r| r.index_fields.get("aspect").and_then(PyValue::text) == Some(aspect_name))
                .count();
            StorageCallResponse::ok(json!(count))
        }
        "exists" => {
            let Some(element_id) = get_str("element_id") else {
                return StorageCallResponse::remote_error("exists requires element_id");
            };
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            StorageCallResponse::ok(Value::Bool(index.get(element_id).is_some()))
        }
        "current_revision" | "model_revision" => {
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let (count, max_mtime) = index.indexed_fingerprint();
            let rev = format!("{}:{}:{}", index.generation, count, max_mtime);
            StorageCallResponse::ok(Value::String(rev))
        }
        "duplicate_ids" => {
            let index = match state.index.read() {
                Ok(g) => g,
                Err(e) => return StorageCallResponse::remote_error(e.to_string()),
            };
            let mut counts: BTreeMap<String, usize> = BTreeMap::new();
            for rec in index.records() {
                if let Some(id) = rec.index_fields.get("id").and_then(PyValue::text) {
                    *counts.entry(id.to_owned()).or_insert(0) += 1;
                }
            }
            let dups: Vec<Value> = counts
                .into_iter()
                .filter(|(_, c)| *c > 1)
                .map(|(id, _)| Value::String(id))
                .collect();
            StorageCallResponse::ok(Value::Array(dups))
        }
        other => StorageCallResponse::remote_error(format!(
            "storage_call refused: unknown operation '{other}'"
        )),
    }
}

fn allocate_id_locked(
    index: &ModelIndex,
    reserved: &mut HashSet<String>,
    prefix: &str,
) -> String {
    let tag = format!("{prefix}-");
    let mut max_num: u64 = 0;
    for id in index.ids().iter().chain(reserved.iter()) {
        if let Some(suffix) = id.strip_prefix(&tag)
            && !suffix.is_empty()
            && suffix.bytes().all(|b| b.is_ascii_digit())
            && let Ok(n) = suffix.parse::<u64>()
            && n > max_num
        {
            max_num = n;
        }
    }
    let next = format!("{prefix}-{:03}", max_num + 1);
    reserved.insert(next.clone());
    next
}

/// Native storage_call dispatcher matching `src/storage/remote.py:handle_storage_call`.
///
/// @implements COM-3071
pub async fn handle_storage_call_native(req: StorageCallRequest) -> StorageCallResponse {
    handle_storage_call_with_state(global_server_state().clone(), req).await
}

/// Execute `storage_call` against an explicit `ServerState`.
pub async fn handle_storage_call_with_state(
    server: Arc<ServerState>,
    req: StorageCallRequest,
) -> StorageCallResponse {
    tokio::task::spawn_blocking(move || match server.project(&req.project_path) {
        Ok(project) => execute_storage_call(&project, &req),
        Err(e) => StorageCallResponse::remote_error(format!("project load failed: {e}")),
    })
    .await
    .unwrap_or_else(|e| StorageCallResponse::remote_error(format!("worker join error: {e}")))
}

#[derive(Deserialize)]
struct JsonRpcRequest {
    #[serde(default)]
    id: Value,
    method: String,
    #[serde(default)]
    params: Value,
}

async fn health_handler() -> impl IntoResponse {
    Json(json!({
        "status": "ok",
        "server": "se-server",
        "pid": std::process::id(),
    }))
}

async fn mcp_handler(
    State(server): State<Arc<ServerState>>,
    Json(req): Json<JsonRpcRequest>,
) -> impl IntoResponse {
    let id = req.id;
    match req.method.as_str() {
        "initialize" => (
            StatusCode::OK,
            Json(json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": {
                    "protocolVersion": "2024-11-05",
                    "serverInfo": {
                        "name": "se-server",
                        "version": env!("CARGO_PKG_VERSION"),
                    },
                    "capabilities": {
                        "tools": {}
                    }
                }
            })),
        ),
        "tools/list" => (
            StatusCode::OK,
            Json(json!({
                "jsonrpc": "2.0",
                "id": id,
                "result": {
                    "tools": [
                        {
                            "name": "spec_editor_system",
                            "description": "Internal native storage_call and journal projection endpoint"
                        }
                    ]
                }
            })),
        ),
        "tools/call" => {
            let name = req
                .params
                .get("name")
                .and_then(Value::as_str)
                .unwrap_or("");
            let arguments = req
                .params
                .get("arguments")
                .cloned()
                .unwrap_or_else(|| json!({}));
            if name != "spec_editor_system" {
                return (
                    StatusCode::OK,
                    Json(json!({
                        "jsonrpc": "2.0",
                        "id": id,
                        "error": {
                            "code": -32601,
                            "message": format!("unknown tool: {name}")
                        }
                    })),
                );
            }
            let command = arguments
                .get("command")
                .and_then(Value::as_str)
                .unwrap_or("");
            let project_path = arguments
                .get("project_path")
                .and_then(Value::as_str)
                .map(PathBuf::from)
                .or_else(|| server.default_project_path());
            let Some(project_path) = project_path else {
                return (
                    StatusCode::OK,
                    Json(json!({
                        "jsonrpc": "2.0",
                        "id": id,
                        "error": {
                            "code": -32602,
                            "message": "project_path is required"
                        }
                    })),
                );
            };

            let reply_value = match command {
                "storage_call" => {
                    let call_req = StorageCallRequest {
                        project_path,
                        op: arguments
                            .get("op")
                            .and_then(Value::as_str)
                            .unwrap_or("")
                            .to_owned(),
                        args: arguments
                            .get("args")
                            .cloned()
                            .unwrap_or_else(|| json!({})),
                        token: arguments
                            .get("token")
                            .and_then(Value::as_str)
                            .unwrap_or("")
                            .to_owned(),
                    };
                    let resp = handle_storage_call_with_state(server, call_req).await;
                    serde_json::to_value(&resp).unwrap_or_else(|_| json!({"status": "error"}))
                }
                "projection_fold" => {
                    let res = tokio::task::spawn_blocking(move || {
                        let project = server.project(&project_path)?;
                        project.fold_projections()
                    })
                    .await
                    .unwrap_or_else(|e| Err(e.to_string()));
                    match res {
                        Ok(state_val) => json!({"status": "ok", "value": state_val}),
                        Err(e) => json!({"status": "error", "message": e}),
                    }
                }
                "journal_head" => {
                    let res = tokio::task::spawn_blocking(move || {
                        let project = server.project(&project_path)?;
                        project.journal_head()
                    })
                    .await
                    .unwrap_or_else(|e| Err(e.to_string()));
                    match res {
                        Ok(seq) => json!({"status": "ok", "value": seq}),
                        Err(e) => json!({"status": "error", "message": e}),
                    }
                }
                other => json!({
                    "status": "error",
                    "error": {
                        "type": "RemoteStorageError",
                        "module": "src.storage.remote",
                        "message": format!("unknown system command '{other}'"),
                        "attrs": {}
                    }
                }),
            };

            let is_error = reply_value.get("status").and_then(Value::as_str) != Some("ok");
            let text = serde_json::to_string(&reply_value).unwrap_or_default();
            (
                StatusCode::OK,
                Json(json!({
                    "jsonrpc": "2.0",
                    "id": id,
                    "result": {
                        "isError": is_error,
                        "structuredContent": reply_value,
                        "content": [
                            { "type": "text", "text": text }
                        ]
                    }
                })),
            )
        }
        other => (
            StatusCode::OK,
            Json(json!({
                "jsonrpc": "2.0",
                "id": id,
                "error": {
                    "code": -32601,
                    "message": format!("method not found: {other}")
                }
            })),
        ),
    }
}

/// Build the Axum router serving `/mcp` and `/health`.
pub fn build_router(state: Arc<ServerState>) -> Router {
    Router::new()
        .route("/mcp", post(mcp_handler))
        .route("/health", get(health_handler))
        .with_state(state)
}

/// Bind and serve the MCP/HTTP endpoint on `addr` using the global server state.
///
/// @implements COM-3071
pub async fn serve_mcp_http(addr: SocketAddr) -> Result<()> {
    serve_mcp_http_with_state(addr, global_server_state().clone()).await
}

/// Bind and serve the MCP/HTTP endpoint on `addr` with an explicit `ServerState`.
pub async fn serve_mcp_http_with_state(addr: SocketAddr, state: Arc<ServerState>) -> Result<()> {
    let listener = TcpListener::bind(addr)
        .await
        .map_err(|e| format!("bind {addr}: {e}"))?;
    let local_addr = listener.local_addr().map_err(|e| e.to_string())?;
    if let Some(default_project) = state.default_project_path() {
        let _ = state.project(&default_project);
        let _ = write_mcp_http_record(&default_project, local_addr.port());
    }
    let app = build_router(state);
    axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal())
        .await
        .map_err(|e| e.to_string())
}

async fn shutdown_signal() {
    let ctrl_c = async {
        let _ = tokio::signal::ctrl_c().await;
    };
    #[cfg(unix)]
    let terminate = async {
        if let Ok(mut sig) =
            tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())
        {
            sig.recv().await;
        }
    };
    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();
    tokio::select! {
        _ = ctrl_c => {},
        _ = terminate => {},
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU64, Ordering};

    fn temp_project(name: &str) -> PathBuf {
        static SEQ: AtomicU64 = AtomicU64::new(0);
        let n = SEQ.fetch_add(1, Ordering::Relaxed);
        let dir = std::env::temp_dir().join(format!(
            "se-server-test-{}-{}-{}",
            name,
            std::process::id(),
            n
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[tokio::test]
    async fn crud_errors_and_sqlite_projection_fold() {
        let root = temp_project("crud");
        let server = Arc::new(ServerState::new(Some(root.clone())));
        let project = server.project(&root).unwrap();
        let token = project.token.clone();

        // Bad token is refused.
        let bad = handle_storage_call_with_state(
            server.clone(),
            StorageCallRequest {
                project_path: root.clone(),
                op: "list_all".into(),
                args: json!({}),
                token: "wrong".into(),
            },
        )
        .await;
        assert_eq!(bad.status, "error");
        assert!(bad.error.unwrap().message.contains("bad token"));

        // Create element.
        let created = handle_storage_call_with_state(
            server.clone(),
            StorageCallRequest {
                project_path: root.clone(),
                op: "write_element".into(),
                args: json!({
                    "element": {
                        "id": "MOD-001",
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "Native Server",
                        "status": "draft",
                        "content": "Owned by se-server"
                    },
                    "intent": "create",
                    "actor": "tester"
                }),
                token: token.clone(),
            },
        )
        .await;
        assert_eq!(created.status, "ok", "{created:?}");
        assert_eq!(created.value.unwrap()["element_id"], "MOD-001");

        // Duplicate create returns ElementIdConflictError.
        let conflict = handle_storage_call_with_state(
            server.clone(),
            StorageCallRequest {
                project_path: root.clone(),
                op: "write_element".into(),
                args: json!({
                    "element": {
                        "id": "MOD-001",
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "Dup",
                        "status": "draft"
                    },
                    "intent": "create"
                }),
                token: token.clone(),
            },
        )
        .await;
        assert_eq!(conflict.status, "error");
        assert_eq!(conflict.error.unwrap().error_type, "ElementIdConflictError");

        // Read back and verify SQLite journal head + projection state advanced.
        let read = handle_storage_call_with_state(
            server.clone(),
            StorageCallRequest {
                project_path: root.clone(),
                op: "read_element".into(),
                args: json!({"element_id": "MOD-001"}),
                token: token.clone(),
            },
        )
        .await;
        assert_eq!(read.status, "ok");
        assert_eq!(read.value.unwrap()["title"], "Native Server");
        assert!(project.journal_head().unwrap() >= 1);
        let proj = project.fold_projections().unwrap();
        assert!(proj["seq"].as_i64().unwrap() >= 1);

        // Allocate next id -> MOD-002.
        let next_id = handle_storage_call_with_state(
            server.clone(),
            StorageCallRequest {
                project_path: root.clone(),
                op: "allocate_id".into(),
                args: json!({"prefix": "MOD"}),
                token: token.clone(),
            },
        )
        .await;
        assert_eq!(next_id.status, "ok");
        assert_eq!(next_id.value.unwrap(), "MOD-002");

        // Delete element.
        let deleted = handle_storage_call_with_state(
            server.clone(),
            StorageCallRequest {
                project_path: root.clone(),
                op: "delete_element".into(),
                args: json!({"element_id": "MOD-001"}),
                token,
            },
        )
        .await;
        assert_eq!(deleted.status, "ok");
        let _ = fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn concurrent_reads_run_in_parallel() {
        let root = temp_project("concurrent");
        let server = Arc::new(ServerState::new(Some(root.clone())));
        let project = server.project(&root).unwrap();
        let token = project.token.clone();

        for i in 1..=8 {
            let resp = handle_storage_call_with_state(
                server.clone(),
                StorageCallRequest {
                    project_path: root.clone(),
                    op: "write_element".into(),
                    args: json!({
                        "element": {
                            "id": format!("MOD-{i:03}"),
                            "aspect": "modules",
                            "element_type": "module",
                            "title": format!("Module {i}"),
                            "status": "draft"
                        },
                        "intent": "create"
                    }),
                    token: token.clone(),
                },
            )
            .await;
            assert_eq!(resp.status, "ok");
        }

        let mut handles = Vec::new();
        for i in 1..=32 {
            let srv = server.clone();
            let dir = root.clone();
            let tok = token.clone();
            handles.push(tokio::spawn(async move {
                let id = format!("MOD-{:03}", (i % 8) + 1);
                let r = handle_storage_call_with_state(
                    srv,
                    StorageCallRequest {
                        project_path: dir,
                        op: "read_element".into(),
                        args: json!({"element_id": id}),
                        token: tok,
                    },
                )
                .await;
                assert_eq!(r.status, "ok");
            }));
        }
        for h in handles {
            h.await.unwrap();
        }
        let _ = fs::remove_dir_all(&root);
    }
}
