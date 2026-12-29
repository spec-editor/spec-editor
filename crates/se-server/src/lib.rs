//! Native multi-threaded tokio server (`se-server`) owning model index, element CRUD,
//! SQLite journal with incremental projections, and the `:8088` MCP/HTTP `storage_call`
//! endpoint matching `src/storage/remote.py:handle_storage_call`.
//!
//! @implements COM-3071
//! @implements COM-3116
//! @implements COM-3117
//! @implements COM-3160
//! @implements COM-3236

use axum::{
    Json, Router,
    body::Body,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
};
use bytes::Bytes;
use chrono::Utc;
use http_body_util::BodyExt;
use hyper_util::{
    client::legacy::{Client, connect::HttpConnector},
    rt::TokioExecutor,
};
use se_model_index::{ModelIndex, Record, Schema, TypeAttributes};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap, HashSet, VecDeque},
    fs,
    net::SocketAddr,
    path::{Path, PathBuf},
    sync::{Arc, Mutex, OnceLock, RwLock},
    time::{Duration, Instant},
};
use tokio::net::TcpListener;
use tracestorage::{
    Query as JournalQuery,
    backend::{Backend, EmbeddedBackend},
    journal_backend::{Append, JournalBackend, SqliteJournal},
    model_history,
    receiver_transport::{Endpoint as ReceiverEndpoint, Server as ReceiverServer},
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

fn merge_methodology_yaml(
    schema: &mut Schema,
    by_type: &mut BTreeMap<(String, String), BTreeSet<String>>,
    raw: &str,
) {
    let Ok(doc) = serde_yaml_ng::from_str::<serde_yaml_ng::Value>(raw) else {
        return;
    };
    if let Some(common) = doc.get("common_attributes").and_then(|v| v.as_sequence()) {
        for item in common {
            if let Some(name) = item.get("name").and_then(|v| v.as_str()) {
                schema.common_attribute_names.insert(name.to_owned());
            }
        }
    }
    if let Some(aspects) = doc.get("aspects").and_then(|v| v.as_sequence()) {
        for aspect in aspects {
            let Some(aspect_name) = aspect.get("name").and_then(|v| v.as_str()) else {
                continue;
            };
            if let Some(rels) = aspect
                .get("relationship_types")
                .and_then(|v| v.as_sequence())
            {
                for rt in rels {
                    if let Some(name) = rt.get("name").and_then(|v| v.as_str()) {
                        schema.relationship_types.insert(name.to_owned());
                    }
                }
            }
            if let Some(ets) = aspect.get("element_types").and_then(|v| v.as_sequence()) {
                for et in ets {
                    let Some(et_name) = et.get("name").and_then(|v| v.as_str()) else {
                        continue;
                    };
                    if let Some(et_rels) =
                        et.get("relationship_types").and_then(|v| v.as_sequence())
                    {
                        for rt in et_rels {
                            if let Some(name) = rt.get("name").and_then(|v| v.as_str()) {
                                schema.relationship_types.insert(name.to_owned());
                            }
                        }
                    }
                    let entry = by_type
                        .entry((aspect_name.to_owned(), et_name.to_owned()))
                        .or_default();
                    if let Some(attrs) = et.get("attributes").and_then(|v| v.as_sequence()) {
                        for attr in attrs {
                            if let Some(name) = attr.get("name").and_then(|v| v.as_str()) {
                                entry.insert(name.to_owned());
                            }
                        }
                    }
                }
            }
        }
    }
}

/// Load `Schema` from `<root>/data/methodologies/_kernel.yaml` merged with
/// `<root>/methodology.yaml` (matching `src/storage/parser.py:ParseSchema.from_methodology`)
/// so attribute vs relationship classification in `se-model-index` matches Python parity.
fn schema_for_project(root: &Path) -> Schema {
    let mut schema = default_schema();
    let mut by_type: BTreeMap<(String, String), BTreeSet<String>> = BTreeMap::new();
    for path in [
        root.join("data").join("methodologies").join("_kernel.yaml"),
        root.join("methodology.yaml"),
    ] {
        if let Ok(raw) = fs::read_to_string(path) {
            merge_methodology_yaml(&mut schema, &mut by_type, &raw);
        }
    }
    for ((aspect, element_type), names) in by_type {
        if !names.is_empty() {
            schema.attributes_by_type.push(TypeAttributes {
                aspect,
                element_type,
                names,
            });
        }
    }
    schema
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

    fn model_error(error_type: &str, message: impl Into<String>, element_id: Option<&str>) -> Self {
        let mut attrs = Map::new();
        if let Some(id) = element_id {
            attrs.insert("element_id".into(), Value::String(id.into()));
        }
        Self::err(error_type, "src.storage.models", message, attrs)
    }
}

struct ElementsCache {
    total: usize,
    unlinked_count: usize,
    suspect_count: usize,
    rows: Vec<(Value, usize, bool)>,
}

/// Per-project server state owning `ModelIndex`, `EmbeddedBackend` (SQLite journal + projections),
/// and the canonical `tracestorage` receiver so Python workers and Rust `se-server` share
/// `runtime/tracestorage/events.sqlite` without split-brain.
///
/// @implements COM-3071
/// @implements COM-3117
/// @implements COM-3117.unify_trace_event_store
type LatestTsCache = Mutex<Option<(i64, Arc<HashMap<String, String>>)>>;

pub struct ProjectState {
    pub root: PathBuf,
    pub token: String,
    pub index: RwLock<ModelIndex>,
    pub reserved_ids: Mutex<HashSet<String>>,
    pub journal: Arc<EmbeddedBackend>,
    pub journal_writer: SqliteJournal,
    pub receiver: Mutex<Option<ReceiverServer>>,
    receiver_generation: String,
    last_index_refresh: Mutex<Instant>,
    list_all_response_cache: Mutex<Option<(u64, Arc<String>)>>,
    latest_ts_cache: LatestTsCache,
    list_all_tree_cache: Mutex<Option<(u64, Arc<ElementsCache>)>>,
    list_all_summary_cache: Mutex<Option<(u64, i64, Arc<ElementsCache>)>>,
    projection_cache: Mutex<HashMap<String, (String, Arc<Value>)>>,
}

fn collect_model_nodes(index: &ModelIndex) -> Vec<(String, Option<String>)> {
    let mut nodes = Vec::new();
    for r in index.records() {
        if let Some(id) = r.index_fields.get("id").and_then(|v| v.text()) {
            let parent = r
                .index_fields
                .get("parent")
                .and_then(|v| v.text())
                .map(str::to_owned);
            nodes.push((id.to_owned(), parent));
        }
    }
    nodes
}

/// Publish `<runtime>/tracestorage/receiver.json` (mode 0600 on Unix) so Python workers
/// and external language SDKs route journal and operation-event writes to this `se-server`
/// process.
///
/// @implements COM-3117
/// @implements COM-3117.unify_trace_event_store
/// @implements COM-3155
/// @implements COM-3155.resolve_native_runtime_dir
/// @implements COM-3160
fn publish_receiver_descriptor(
    root: &Path,
    endpoint: Option<&ReceiverEndpoint>,
    state: &str,
    mode: &str,
    generation: &str,
) -> Result<()> {
    let dir = tracestorage::storage::resolve_native_runtime_dir(root).join("tracestorage");
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let path = dir.join("receiver.json");
    let mut payload = json!({
        "version": 1,
        "schema_version": tracestorage::receiver_transport::TRACE_INGEST_SCHEMA_VERSION,
        "project": root.to_string_lossy(),
        "pid": std::process::id(),
        "state": state,
        "mode": mode,
        "since": Utc::now().to_rfc3339(),
        "generation": generation,
    });
    if let Some(ep) = endpoint {
        payload["address"] = json!(ep.address);
        payload["token"] = json!(ep.token);
        if let Some(ref ingest_url) = ep.ingest_url {
            payload["ingest_url"] = json!(ingest_url);
        }
    }
    let body = serde_json::to_vec(&payload).map_err(|e| e.to_string())?;
    let mut nonce = [0u8; 8];
    getrandom::fill(&mut nonce).map_err(|e| e.to_string())?;
    let tmp = dir.join(format!("receiver.{}.tmp", hex_encode(&nonce)));
    fs::write(&tmp, &body).map_err(|e| e.to_string())?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
    }
    fs::rename(&tmp, &path).map_err(|e| e.to_string())?;
    Ok(())
}

impl Drop for ProjectState {
    fn drop(&mut self) {
        if let Ok(mut guard) = self.receiver.lock()
            && let Some(mut srv) = guard.take()
        {
            let _ = publish_receiver_descriptor(
                &self.root,
                None,
                "stopped",
                "stopped",
                &self.receiver_generation,
            );
            let _ = srv.shutdown();
        }
    }
}

impl ProjectState {
    /// Open or create the canonical unified trace and journal event store for `root`,
    /// migrating any existing legacy Python stores (`runtime/events.db`, `runtime/op_events.db`)
    /// and starting the loopback receiver so Python workers share the exact same store.
    ///
    /// @implements COM-3117
    /// @implements COM-3117.unify_trace_event_store
    pub fn open(root: impl AsRef<Path>) -> Result<Self> {
        let root_path = root.as_ref();
        fs::create_dir_all(root_path).map_err(|e| e.to_string())?;
        let root = root_path.canonicalize().map_err(|e| e.to_string())?;
        let token = ensure_token(&root)?;
        let mut index = ModelIndex::open(&root, schema_for_project(&root))?;
        index.refresh()?;
        let nodes = collect_model_nodes(&index);
        if !tracestorage::storage::path(&root).is_file() {
            let mut store = tracestorage::storage::Store::create(&root)?;
            if !nodes.is_empty() {
                store.sync_model(&nodes)?;
            }
            store.migrate_legacy_stores(&root)?;
            store.initialize_history()?;
            store.finish_migration()?;
        } else {
            let mut store = tracestorage::storage::Store::open(&root)?;
            store.initialize_history()?;
            if !nodes.is_empty() {
                let _ = store.sync_model(&nodes);
            }
        }
        let journal = Arc::new(EmbeddedBackend::open(&root)?);
        let journal_writer = SqliteJournal::open_fifo(&root)?;
        let receiver = ReceiverServer::start(
            SqliteJournal::open_fifo(&root)?,
            64,
            32,
            Duration::from_micros(100),
        )?;
        let mut gen_bytes = [0u8; 16];
        getrandom::fill(&mut gen_bytes).map_err(|e| e.to_string())?;
        let receiver_generation = hex_encode(&gen_bytes);
        publish_receiver_descriptor(
            &root,
            Some(&receiver.endpoint),
            "ready",
            "receiver",
            &receiver_generation,
        )?;
        Ok(Self {
            root,
            token,
            index: RwLock::new(index),
            reserved_ids: Mutex::new(HashSet::new()),
            journal,
            journal_writer,
            receiver: Mutex::new(Some(receiver)),
            receiver_generation,
            last_index_refresh: Mutex::new(Instant::now()),
            list_all_response_cache: Mutex::new(None),
            latest_ts_cache: Mutex::new(None),
            list_all_tree_cache: Mutex::new(None),
            list_all_summary_cache: Mutex::new(None),
            projection_cache: Mutex::new(HashMap::new()),
        })
    }

    /// Incrementally refresh `ModelIndex` when at least 1 second has elapsed since
    /// the last refresh so external markdown edits stay visible to read tools.
    pub fn ensure_fresh_index(&self) {
        let should_refresh = match self.last_index_refresh.lock() {
            Ok(mut last) => {
                if last.elapsed() >= Duration::from_secs(1) {
                    *last = Instant::now();
                    true
                } else {
                    false
                }
            }
            Err(_) => false,
        };
        if should_refresh && let Ok(mut guard) = self.index.write() {
            let _ = guard.refresh();
        }
    }

    /// Keep `model_elements` in `events.sqlite` aligned with the live `ModelIndex`
    /// so operation events emitted for newly created elements are accepted.
    fn sync_model_nodes(&self, nodes: &[(String, Option<String>)]) {
        if nodes.is_empty() {
            return;
        }
        if let Ok(mut store) = tracestorage::storage::Store::open_fifo(&self.root) {
            let _ = store.sync_model(nodes);
        }
    }

    /// Fold incremental SQLite journal projections (`model_history_v2`).
    pub fn fold_projections(&self) -> Result<Value> {
        let state = model_history::fold(self.journal.as_ref())?;
        serde_json::to_value(state).map_err(|e| e.to_string())
    }

    /// Serve a cached projection (full state or row-filtered section) from the project's
    /// SQLite projection cache (`projections_cache.db` or legacy `events.db`) so worker
    /// processes do not open per-process SQLite connections or fold projections locally.
    ///
    /// @implements COM-3236
    /// @implements COM-3236.query_remote_projection
    pub fn projection_query(&self, args: &Value) -> Result<Value> {
        let key = args
            .get("key")
            .and_then(Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .ok_or_else(|| "projection_query requires a non-empty 'key'".to_owned())?;
        let section = args
            .get("section")
            .and_then(Value::as_str)
            .filter(|s| !s.is_empty());
        let row_keys: Option<Vec<String>> =
            args.get("row_keys").and_then(Value::as_array).map(|arr| {
                arr.iter()
                    .filter_map(Value::as_str)
                    .map(str::to_owned)
                    .collect()
            });

        let runtime_dir = tracestorage::storage::resolve_native_runtime_dir(&self.root);
        let cache_db = runtime_dir.join("projections_cache.db");
        let legacy_db = runtime_dir.join("events.db");
        let db_path = if cache_db.is_file() {
            cache_db
        } else if legacy_db.is_file() {
            legacy_db
        } else {
            return Ok(json!({"found": false, "state": null, "last_seq": 0}));
        };

        let conn = rusqlite::Connection::open_with_flags(
            &db_path,
            rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY | rusqlite::OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )
        .map_err(|e| e.to_string())?;
        let _ = conn.busy_timeout(Duration::from_secs(5));
        let _ = conn.execute_batch("PRAGMA mmap_size = 0; BEGIN;");

        let result = (|| -> Result<Value> {
            // 1. Check indexed large projection rows (`projection_rows`).
            let meta_row: Option<String> = match conn.query_row(
                "SELECT data FROM projection_rows WHERE key = ?1 AND section = '' AND row_key = ''",
                rusqlite::params![key],
                |row| row.get(0),
            ) {
                Ok(data) => Some(data),
                Err(rusqlite::Error::QueryReturnedNoRows) => None,
                Err(e) if e.to_string().contains("no such table") => None,
                Err(e) => return Err(e.to_string()),
            };

            if let Some(meta_raw) = meta_row {
                let record: Value = serde_json::from_str(&meta_raw).map_err(|e| e.to_string())?;
                let last_seq = record.get("last_seq").and_then(Value::as_i64).unwrap_or(0);

                if let (Some(sec), Some(wanted)) = (section, row_keys.as_ref()) {
                    let mut found_rows = Map::new();
                    for chunk in wanted.chunks(500) {
                        if chunk.is_empty() {
                            continue;
                        }
                        let placeholders = vec!["?"; chunk.len()].join(",");
                        let sql = format!(
                            "SELECT row_key, data FROM projection_rows WHERE key = ? AND section = ? AND row_key IN ({placeholders})"
                        );
                        let mut stmt = conn.prepare(&sql).map_err(|e| e.to_string())?;
                        let mut params_vec: Vec<&dyn rusqlite::ToSql> =
                            Vec::with_capacity(2 + chunk.len());
                        params_vec.push(&key);
                        params_vec.push(&sec);
                        for rk in chunk {
                            params_vec.push(rk);
                        }
                        let mut rows = stmt
                            .query(rusqlite::params_from_iter(params_vec))
                            .map_err(|e| e.to_string())?;
                        while let Some(row) = rows.next().map_err(|e| e.to_string())? {
                            let rk: String = row.get(0).map_err(|e| e.to_string())?;
                            let data: String = row.get(1).map_err(|e| e.to_string())?;
                            let val: Value =
                                serde_json::from_str(&data).map_err(|e| e.to_string())?;
                            found_rows.insert(rk, val);
                        }
                    }
                    let mut state_map = Map::new();
                    state_map.insert(sec.to_owned(), Value::Object(found_rows));
                    return Ok(json!({
                        "found": true,
                        "state": Value::Object(state_map),
                        "last_seq": last_seq,
                        "partial": true,
                    }));
                }

                // Full projection: reuse in-memory assembled snapshot while meta row is unchanged.
                if let Ok(cache) = self.projection_cache.lock()
                    && let Some((cached_meta, cached_state)) = cache.get(key)
                    && cached_meta == &meta_raw
                {
                    return Ok(json!({
                        "found": true,
                        "state": cached_state.as_ref(),
                        "last_seq": last_seq,
                        "partial": false,
                    }));
                }

                let mut state_obj = record
                    .get("state")
                    .and_then(Value::as_object)
                    .cloned()
                    .unwrap_or_default();
                if let Some(sections) = record.get("sections").and_then(Value::as_array) {
                    for sec_val in sections {
                        if let Some(sec_name) = sec_val.as_str() {
                            state_obj.insert(sec_name.to_owned(), Value::Object(Map::new()));
                        }
                    }
                }
                let mut stmt = conn
                    .prepare(
                        "SELECT section, row_key, data FROM projection_rows WHERE key = ?1 AND section != ''",
                    )
                    .map_err(|e| e.to_string())?;
                let mut rows = stmt
                    .query(rusqlite::params![key])
                    .map_err(|e| e.to_string())?;
                while let Some(row) = rows.next().map_err(|e| e.to_string())? {
                    let sec_name: String = row.get(0).map_err(|e| e.to_string())?;
                    let rk: String = row.get(1).map_err(|e| e.to_string())?;
                    let data: String = row.get(2).map_err(|e| e.to_string())?;
                    let val: Value = serde_json::from_str(&data).map_err(|e| e.to_string())?;
                    let sec_entry = state_obj
                        .entry(sec_name)
                        .or_insert_with(|| Value::Object(Map::new()));
                    if let Some(map) = sec_entry.as_object_mut() {
                        map.insert(rk, val);
                    }
                }
                let state = Value::Object(state_obj);
                if let Ok(mut cache) = self.projection_cache.lock() {
                    cache.insert(key.to_owned(), (meta_raw, Arc::new(state.clone())));
                }
                return Ok(json!({
                    "found": true,
                    "state": state,
                    "last_seq": last_seq,
                    "partial": false,
                }));
            }

            // 2. Fall back to single-slot `journal_projections` table.
            let slot_row: Option<String> = match conn.query_row(
                "SELECT data FROM journal_projections WHERE slot = ?1",
                rusqlite::params![key],
                |row| row.get(0),
            ) {
                Ok(data) => Some(data),
                Err(rusqlite::Error::QueryReturnedNoRows) => None,
                Err(e) if e.to_string().contains("no such table") => None,
                Err(e) => return Err(e.to_string()),
            };

            if let Some(slot_raw) = slot_row {
                let record: Value = serde_json::from_str(&slot_raw).map_err(|e| e.to_string())?;
                let last_seq = record.get("last_seq").and_then(Value::as_i64).unwrap_or(0);
                let state = record.get("state").cloned().unwrap_or_else(|| json!({}));
                if let (Some(sec), Some(wanted)) = (section, row_keys.as_ref()) {
                    let mut filtered = Map::new();
                    if let Some(sec_map) = state.get(sec).and_then(Value::as_object) {
                        for rk in wanted {
                            if let Some(v) = sec_map.get(rk) {
                                filtered.insert(rk.clone(), v.clone());
                            }
                        }
                    }
                    let mut partial_state = Map::new();
                    partial_state.insert(sec.to_owned(), Value::Object(filtered));
                    return Ok(json!({
                        "found": true,
                        "state": Value::Object(partial_state),
                        "last_seq": last_seq,
                        "partial": true,
                    }));
                }
                return Ok(json!({
                    "found": true,
                    "state": state,
                    "last_seq": last_seq,
                    "partial": false,
                }));
            }

            Ok(json!({"found": false, "state": null, "last_seq": 0}))
        })();

        let _ = conn.execute_batch("ROLLBACK;");
        result
    }

    /// Current journal head sequence number.
    pub fn journal_head(&self) -> Result<i64> {
        self.journal.journal_head()
    }

    /// Query operation / trace events from the canonical unified store.
    ///
    /// @implements COM-3117
    /// @implements COM-3117.unify_trace_event_store
    pub fn op_query(&self, args: &Value) -> Result<Value> {
        let mut store = tracestorage::storage::Store::open_fifo(&self.root)?;
        store.operation_query(args)
    }

    /// Summarize operation / trace events into time bins and outcomes from the unified store.
    pub fn op_summarize(&self, args: &Value) -> Result<Value> {
        let store = tracestorage::storage::Store::open_fifo(&self.root)?;
        store.runtime_summary(args)
    }

    /// Resolve matching journal sequence numbers for element ids from the unified store.
    pub fn subject_sequences(&self, args: &Value) -> Result<Vec<i64>> {
        let elements: Vec<String> = args
            .get("elements")
            .and_then(Value::as_array)
            .map(|arr| {
                arr.iter()
                    .filter_map(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .map(str::to_owned)
                    .collect()
            })
            .unwrap_or_default();
        if elements.is_empty() {
            return Ok(Vec::new());
        }
        let store = tracestorage::storage::Store::open_fifo(&self.root)?;
        store.subject_sequences(&elements)
    }

    /// Append one journal event directly to the canonical unified store.
    pub fn append_journal(&self, event: Value) -> Result<Value> {
        let mut inserted = self.journal_writer.append_batch(vec![Append {
            owner: None,
            event,
            request_id: None,
        }])?;
        Ok(inserted.pop().unwrap_or(Value::Null))
    }

    /// Append operation / trace events into the canonical unified store.
    ///
    /// @implements COM-3117
    /// @implements COM-3117.unify_trace_event_store
    pub fn append_operations(&self, request_id: &str, events: Vec<Value>) -> Result<Vec<Value>> {
        self.journal_writer.append_operations(request_id, events)
    }

    /// Return active (non-expired) per-element runtime trace level overrides from
    /// `observation_config` for thin language SDKs.
    ///
    /// @implements COM-3193
    pub fn trace_settings(&self, element: Option<&str>, host: Option<&str>) -> Result<Value> {
        let store = tracestorage::storage::Store::open_fifo(&self.root)?;
        store.trace_settings(element, host, Utc::now().timestamp_millis())
    }

    /// Return the current loopback receiver authentication token for this project.
    ///
    /// @implements COM-3160
    pub fn receiver_token(&self) -> Option<String> {
        self.receiver
            .lock()
            .ok()
            .and_then(|guard| guard.as_ref().map(|srv| srv.endpoint.token.clone()))
    }

    /// Record the HTTP trace ingest URL on the receiver endpoint and republish
    /// `<runtime>/tracestorage/receiver.json` so language SDKs can discover it.
    ///
    /// @implements COM-3160
    pub fn publish_http_ingest_url(&self, ingest_url: &str) -> Result<()> {
        let mut guard = self.receiver.lock().map_err(|e| e.to_string())?;
        if let Some(srv) = guard.as_mut() {
            srv.endpoint.ingest_url = Some(ingest_url.to_owned());
            publish_receiver_descriptor(
                &self.root,
                Some(&srv.endpoint),
                "ready",
                "receiver",
                &self.receiver_generation,
            )?;
        }
        Ok(())
    }

    /// Return pre-serialized `StorageCallResponse::ok(summaries)` for `list_all`,
    /// cached per `ModelIndex::generation` so repeated sweeps avoid allocating
    /// thousands of `serde_json::Value` maps.
    pub fn list_all_response_json(
        &self,
        token: &str,
    ) -> std::result::Result<Arc<String>, Box<StorageCallResponse>> {
        let expected = ensure_token(&self.root).unwrap_or_else(|_| self.token.clone());
        if !constant_time_eq(token, &expected) {
            return Err(Box::new(StorageCallResponse::remote_error(
                "storage_call refused: bad token",
            )));
        }
        let index = self
            .index
            .read()
            .map_err(|e| Box::new(StorageCallResponse::remote_error(e.to_string())))?;
        let index_gen = index.generation;
        if let Ok(guard) = self.list_all_response_cache.lock()
            && let Some((cached_gen, ref cached)) = *guard
            && cached_gen == index_gen
        {
            return Ok(Arc::clone(cached));
        }
        let mut out = Vec::with_capacity(index.records().len());
        for rec in index.records() {
            match record_to_summary_json(&rec) {
                Ok(v) => out.push(v),
                Err(e) => return Err(Box::new(StorageCallResponse::remote_error(e))),
            }
        }
        let resp = StorageCallResponse::ok(Value::Array(out));
        let serialized = serde_json::to_string(&resp)
            .map_err(|e| Box::new(StorageCallResponse::remote_error(e.to_string())))?;
        let arc = Arc::new(serialized);
        if let Ok(mut guard) = self.list_all_response_cache.lock() {
            *guard = Some((index_gen, Arc::clone(&arc)));
        }
        Ok(arc)
    }

    /// Query journal events from the canonical unified store.
    ///
    /// @implements COM-3117
    /// @implements COM-3117.unify_trace_event_store
    pub fn journal_query(&self, args: &Value) -> Result<Vec<Value>> {
        const MAX_JOURNAL_QUERY_EVENTS: usize = 50_000;
        let mut query: JournalQuery = if args.is_null() {
            JournalQuery::default()
        } else {
            serde_json::from_value(args.clone()).map_err(|e| e.to_string())?
        };
        let is_tail = query.tail.is_some();
        let requested_cap = query
            .head
            .or(query.tail)
            .and_then(|n| usize::try_from(n).ok())
            .filter(|&n| n > 0);
        let max_events = requested_cap
            .map(|n| n.min(MAX_JOURNAL_QUERY_EVENTS))
            .unwrap_or(MAX_JOURNAL_QUERY_EVENTS);
        query.sequence_order = true;
        let mut snap = self
            .journal_writer
            .snapshot(query, "1970-01-01T00:00:00.000Z".to_owned())?;
        let mut out = if is_tail {
            // Tail snapshots execute a single descending LIMIT query inside SQLite
            // where the page size passed to `read_page` overrides `q.tail`.
            snap.read_page(max_events.clamp(1, 2048))?
        } else {
            let mut acc = Vec::new();
            while acc.len() < max_events {
                let want = (max_events - acc.len()).min(512);
                let page = snap.read_page(want)?;
                if page.is_empty() {
                    break;
                }
                acc.extend(page);
            }
            acc
        };
        if out.len() > max_events {
            if is_tail {
                out.drain(..out.len() - max_events);
            } else {
                out.truncate(max_events);
            }
        }
        Ok(out)
    }
}

type HttpProxyClient = Client<HttpConnector, Body>;

/// Shared registry of open projects so `handle_storage_call_native(req)` can serve
/// multiple projects concurrently without reloading the index on every call.
pub struct ServerState {
    projects: Mutex<HashMap<PathBuf, Arc<ProjectState>>>,
    default_project: RwLock<Option<PathBuf>>,
    upstream_url: RwLock<Option<String>>,
    http_client: HttpProxyClient,
    tools_list_cache: tokio::sync::Mutex<Option<(Instant, String)>>,
    read_proxy_cache: tokio::sync::Mutex<HashMap<String, (Instant, Duration, String)>>,
}

impl Default for ServerState {
    fn default() -> Self {
        Self::new(None)
    }
}

fn normalize_upstream_url(upstream_url: Option<String>) -> Option<String> {
    upstream_url.and_then(|u| {
        let trimmed = u.trim().trim_end_matches('/').to_owned();
        if trimmed.is_empty() {
            None
        } else {
            Some(trimmed)
        }
    })
}

impl ServerState {
    pub fn new(default_project: Option<PathBuf>) -> Self {
        Self::new_with_upstream(default_project, None)
    }

    pub fn new_with_upstream(
        default_project: Option<PathBuf>,
        upstream_url: Option<String>,
    ) -> Self {
        Self {
            projects: Mutex::new(HashMap::new()),
            default_project: RwLock::new(default_project),
            upstream_url: RwLock::new(normalize_upstream_url(upstream_url)),
            http_client: Client::builder(TokioExecutor::new()).build_http(),
            tools_list_cache: tokio::sync::Mutex::new(None),
            read_proxy_cache: tokio::sync::Mutex::new(HashMap::new()),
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

    pub fn upstream_url(&self) -> Option<String> {
        self.upstream_url.read().ok().and_then(|g| g.clone())
    }

    pub async fn invalidate_read_proxy_cache(&self) {
        self.read_proxy_cache.lock().await.clear();
    }
}

fn global_server_state() -> &'static Arc<ServerState> {
    static STATE: OnceLock<Arc<ServerState>> = OnceLock::new();
    STATE.get_or_init(|| {
        let default_project = std::env::var_os("SPEC_EDITOR_PROJECT_PATH").map(PathBuf::from);
        Arc::new(ServerState::new(default_project))
    })
}

/// Read or create `<runtime>/storage-call.token` (mode 0600 on Unix), matching `src/storage/remote.py:ensure_token`.
///
/// @implements COM-3155
/// @implements COM-3155.resolve_native_runtime_dir
pub fn ensure_token(project_path: &Path) -> Result<String> {
    let path =
        tracestorage::storage::resolve_native_runtime_dir(project_path).join("storage-call.token");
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

/// Write `<runtime>/mcp-http.json` so `src/storage/remote.py:server_port` discovers this server.
///
/// @implements COM-3155
/// @implements COM-3155.resolve_native_runtime_dir
pub fn write_mcp_http_record(project_path: &Path, port: u16) -> Result<()> {
    let runtime_dir = tracestorage::storage::resolve_native_runtime_dir(project_path);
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

fn json_to_yaml(v: &Value) -> serde_yaml_ng::Value {
    match v {
        Value::Null => serde_yaml_ng::Value::Null,
        Value::Bool(b) => serde_yaml_ng::Value::Bool(*b),
        Value::Number(n) => {
            if let Some(i) = n.as_i64() {
                serde_yaml_ng::Value::Number(i.into())
            } else if let Some(u) = n.as_u64() {
                serde_yaml_ng::Value::Number(u.into())
            } else if let Some(f) = n.as_f64() {
                serde_yaml_ng::Value::Number(f.into())
            } else {
                serde_yaml_ng::Value::String(n.to_string())
            }
        }
        Value::String(s) => serde_yaml_ng::Value::String(s.clone()),
        Value::Array(arr) => serde_yaml_ng::Value::Sequence(arr.iter().map(json_to_yaml).collect()),
        Value::Object(map) => {
            let mut out = serde_yaml_ng::Mapping::new();
            for (k, val) in map {
                out.insert(serde_yaml_ng::Value::String(k.clone()), json_to_yaml(val));
            }
            serde_yaml_ng::Value::Mapping(out)
        }
    }
}

fn render_element_markdown(element: &Map<String, Value>) -> Result<String> {
    let mut fm = serde_yaml_ng::Mapping::new();
    let put = |map: &mut serde_yaml_ng::Mapping, k: &str, v: &Value| {
        map.insert(serde_yaml_ng::Value::String(k.to_owned()), json_to_yaml(v));
    };
    for key in ["aspect", "element_type", "id", "title", "status"] {
        if let Some(v) = element.get(key) {
            put(&mut fm, key, v);
        }
    }
    if let Some(parent) = element.get("parent")
        && !parent.is_null()
    {
        put(&mut fm, "parent", parent);
    }
    for key in ["children", "tags", "derived_from", "covered_by"] {
        if let Some(v) = element.get(key)
            && v.as_array().is_some_and(|a| !a.is_empty())
        {
            put(&mut fm, key, v);
        }
    }
    if let Some(rels) = element.get("relationships")
        && rels.as_object().is_some_and(|m| !m.is_empty())
    {
        put(&mut fm, "relationships", rels);
    }
    for key in ["provenance", "implementation_architect"] {
        if let Some(v) = element.get(key)
            && !v.is_null()
        {
            put(&mut fm, key, v);
        }
    }
    if let Some(attrs) = element.get("attributes").and_then(Value::as_object) {
        for (k, v) in attrs {
            put(&mut fm, k, v);
        }
    }
    let yaml = serde_yaml_ng::to_string(&fm).map_err(|e| e.to_string())?;
    let content = element.get("content").and_then(Value::as_str).unwrap_or("");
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
    let get_str =
        |key: &str| -> Option<&str> { args.and_then(|m| m.get(key)).and_then(Value::as_str) };
    let get_usize = |key: &str| -> usize {
        args.and_then(|m| m.get(key))
            .and_then(Value::as_u64)
            .unwrap_or(0) as usize
    };

    if matches!(
        req.op.as_str(),
        "allocate_id"
            | "list_all"
            | "list_aspect"
            | "list_by_type"
            | "search"
            | "find_related"
            | "subtree_ids"
            | "get_summaries"
            | "get_element_path"
            | "get_element_paths"
            | "element_location"
            | "count_all"
            | "count_aspect"
            | "exists"
            | "current_revision"
            | "model_revision"
            | "duplicate_ids"
    ) {
        state.ensure_fresh_index();
    }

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
            let stale_or_missing = {
                let guard = match state.index.read() {
                    Ok(g) => g,
                    Err(e) => return StorageCallResponse::remote_error(e.to_string()),
                };
                match guard.get(element_id) {
                    Some(record) => match guard.record_is_stale(element_id) {
                        None => {
                            return match record_to_element_json(record) {
                                Ok(val) => StorageCallResponse::ok(val),
                                Err(e) => StorageCallResponse::remote_error(e),
                            };
                        }
                        Some(path) => Some(path),
                    },
                    None => None,
                }
            };
            let mut refreshed = false;
            let response = {
                let mut index = match state.index.write() {
                    Ok(g) => g,
                    Err(e) => return StorageCallResponse::remote_error(e.to_string()),
                };
                if let Some(path) = stale_or_missing {
                    let _ = index.apply(&[path]);
                    if index.get(element_id).is_none() {
                        let _ = index.refresh();
                        refreshed = true;
                    }
                } else {
                    let _ = index.refresh();
                    refreshed = true;
                }
                match index.get(element_id) {
                    Some(record) => match record_to_element_json(record) {
                        Ok(val) => StorageCallResponse::ok(val),
                        Err(e) => StorageCallResponse::remote_error(e),
                    },
                    None => {
                        StorageCallResponse::key_error(format!("Element '{element_id}' not found"))
                    }
                }
            };
            if refreshed && let Ok(mut last) = state.last_index_refresh.lock() {
                *last = Instant::now();
            }
            response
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
                    state.journal.put_blob("elements", ".md", &prev_bytes).ok()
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
            let nodes = collect_model_nodes(&index);
            drop(index);
            state.sync_model_nodes(&nodes);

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
                match state.journal_writer.append_batch(vec![Append {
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
                return StorageCallResponse::key_error(format!("Element '{element_id}' not found"));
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
            let nodes = collect_model_nodes(&index);
            drop(index);
            state.sync_model_nodes(&nodes);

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
                .filter(|r| {
                    r.index_fields.get("aspect").and_then(PyValue::text) == Some(aspect_name)
                })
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

fn allocate_id_locked(index: &ModelIndex, reserved: &mut HashSet<String>, prefix: &str) -> String {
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
    let mutates = matches!(
        req.op.as_str(),
        "write_element" | "delete_element" | "allocate_id"
    );
    let srv = server.clone();
    let resp = tokio::task::spawn_blocking(move || match srv.project(&req.project_path) {
        Ok(project) => execute_storage_call(&project, &req),
        Err(e) => StorageCallResponse::remote_error(format!("project load failed: {e}")),
    })
    .await
    .unwrap_or_else(|e| StorageCallResponse::remote_error(format!("worker join error: {e}")));
    if mutates && resp.status == "ok" {
        server.invalidate_read_proxy_cache().await;
    }
    resp
}

#[derive(Deserialize)]
struct JsonRpcRequest {
    #[serde(default)]
    id: Value,
    method: String,
    #[serde(default)]
    params: Value,
}

fn is_hop_by_hop_header(name: &str) -> bool {
    matches!(
        name,
        "host"
            | "connection"
            | "keep-alive"
            | "proxy-authenticate"
            | "proxy-authorization"
            | "te"
            | "trailers"
            | "transfer-encoding"
            | "upgrade"
            | "content-length"
    )
}

fn is_response_hop_by_hop_header(name: &str) -> bool {
    matches!(
        name,
        "connection"
            | "keep-alive"
            | "proxy-authenticate"
            | "proxy-authorization"
            | "te"
            | "trailers"
            | "transfer-encoding"
            | "upgrade"
    )
}

async fn proxy_http_request(
    server: &ServerState,
    method: Method,
    path_and_query: &str,
    headers: &HeaderMap,
    body: Body,
) -> Response {
    let Some(base) = server.upstream_url() else {
        return (
            StatusCode::NOT_FOUND,
            Json(json!({
                "status": "error",
                "error": "no_upstream_configured",
            })),
        )
            .into_response();
    };
    let pq = if path_and_query.starts_with('/') {
        path_and_query.to_owned()
    } else {
        format!("/{path_and_query}")
    };
    let target = format!("{base}{pq}");
    let mut builder = axum::http::Request::builder().method(method).uri(target);
    for (name, value) in headers {
        let lower = name.as_str().to_ascii_lowercase();
        if !is_hop_by_hop_header(&lower) {
            builder = builder.header(name, value);
        }
    }
    let req = match builder.body(body) {
        Ok(r) => r,
        Err(e) => {
            return (
                StatusCode::BAD_GATEWAY,
                Json(json!({
                    "status": "error",
                    "error": "upstream_request_build_failed",
                    "detail": e.to_string(),
                })),
            )
                .into_response();
        }
    };
    match server.http_client.request(req).await {
        Ok(resp) => {
            let status = resp.status();
            let resp_headers = resp.headers().clone();
            let mut out = Response::new(Body::new(resp.into_body()));
            *out.status_mut() = status;
            for (name, value) in &resp_headers {
                let lower = name.as_str().to_ascii_lowercase();
                if !is_response_hop_by_hop_header(&lower) {
                    out.headers_mut().append(name, value.clone());
                }
            }
            out
        }
        Err(err) => (
            StatusCode::BAD_GATEWAY,
            Json(json!({
                "status": "error",
                "error": "upstream_unreachable",
                "detail": err.to_string(),
            })),
        )
            .into_response(),
    }
}

async fn proxy_fallback_handler(State(server): State<Arc<ServerState>>, req: Request) -> Response {
    let (parts, body) = req.into_parts();
    let pq = parts
        .uri
        .path_and_query()
        .map(|v| v.as_str())
        .unwrap_or("/");
    proxy_http_request(&server, parts.method, pq, &parts.headers, body).await
}

async fn health_handler(State(server): State<Arc<ServerState>>) -> impl IntoResponse {
    Json(json!({
        "status": "ok",
        "server": "se-server",
        "pid": std::process::id(),
        "upstream": server.upstream_url(),
    }))
}

fn native_capabilities_json(server: &ServerState) -> Value {
    let project = server.default_project_path().map(|p| {
        let resolved = p.canonicalize().unwrap_or(p);
        let key = resolved
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("")
            .to_owned();
        json!({
            "path": resolved.to_string_lossy(),
            "key": key,
        })
    });
    json!({
        "core": {
            "version": env!("CARGO_PKG_VERSION"),
            "server": "se-server",
            "backend": "se-server",
        },
        "plugins": [],
        "project": project,
        "trace_ingest": tracestorage::receiver_transport::trace_ingest_contract(),
    })
}

/// Serve `GET /capabilities` so `src/mcp/control_contour.py:served_project`
/// recognizes the project served by this `se-server` control contour.
///
/// @implements COM-3116
async fn capabilities_handler(State(server): State<Arc<ServerState>>) -> impl IntoResponse {
    if let Some(base) = server.upstream_url() {
        let target = format!("{base}/capabilities");
        if let Ok(req) = axum::http::Request::builder()
            .method(Method::GET)
            .uri(target)
            .body(Body::empty())
            && let Ok(resp) = server.http_client.request(req).await
            && resp.status() == StatusCode::OK
            && let Ok(collected) = resp.into_body().collect().await
            && let Ok(mut parsed) = serde_json::from_slice::<Value>(&collected.to_bytes())
            && let Some(root) = parsed.as_object_mut()
        {
            let core_entry = root.entry("core").or_insert_with(|| json!({}));
            if let Some(core_obj) = core_entry.as_object_mut() {
                core_obj.insert("backend".into(), Value::String("se-server".into()));
                core_obj.insert("frontend".into(), Value::String("se-server".into()));
            }
            return Json(parsed);
        }
    }
    Json(native_capabilities_json(&server))
}

const NATIVE_SYSTEM_COMMANDS: &[&str] = &[
    "storage_call",
    "projection_fold",
    "projection_query",
    "journal_head",
    "op_query",
    "op_summarize",
    "append_operations",
    "append_journal",
    "journal_query",
    "subject_sequences",
];

fn is_native_system_tool_call(req_val: &Value) -> bool {
    let Some(method) = req_val.get("method").and_then(Value::as_str) else {
        return false;
    };
    if method != "tools/call" {
        return false;
    }
    let Some(params) = req_val.get("params") else {
        return false;
    };
    let Some(name) = params.get("name").and_then(Value::as_str) else {
        return false;
    };
    if name == "spec_editor_system" {
        let cmd = params
            .get("arguments")
            .and_then(|a| a.get("command"))
            .and_then(Value::as_str)
            .unwrap_or("");
        return NATIVE_SYSTEM_COMMANDS.contains(&cmd);
    }
    is_eligible_native_read_call(name, params.get("arguments"))
}

fn only_allowed_keys(args: &Map<String, Value>, allowed: &[&str]) -> bool {
    args.keys().all(|k| allowed.contains(&k.as_str()))
}

fn valid_optional_project_path(args: &Map<String, Value>) -> bool {
    args.get("project_path")
        .is_none_or(|v| v.is_null() || v.as_str().is_some_and(|s| !s.is_empty()))
}

fn optional_str_or_null(args: &Map<String, Value>, key: &str) -> bool {
    args.get(key)
        .is_none_or(|v| v.is_null() || v.as_str().is_some())
}

fn optional_str_array_or_null(args: &Map<String, Value>, key: &str) -> bool {
    args.get(key).is_none_or(|v| {
        v.is_null()
            || v.as_array()
                .is_some_and(|arr| arr.iter().all(|item| item.as_str().is_some()))
    })
}

fn optional_i64_or_null(args: &Map<String, Value>, key: &str) -> bool {
    args.get(key)
        .is_none_or(|v| v.is_null() || v.as_i64().is_some())
}

fn is_valid_journal_kind(kind: &str) -> bool {
    let Some((ns, name)) = kind.split_once('/') else {
        return false;
    };
    let valid_segment = |seg: &str| -> bool {
        let bytes = seg.as_bytes();
        !bytes.is_empty()
            && bytes[0].is_ascii_lowercase()
            && bytes[1..]
                .iter()
                .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
    };
    valid_segment(ns) && valid_segment(name)
}

fn is_eligible_native_read_call(name: &str, arguments: Option<&Value>) -> bool {
    let args = match arguments {
        Some(Value::Object(m)) => m,
        None => {
            return matches!(
                name,
                "element_attributes" | "list_all_elements" | "get_project_info" | "journal_query"
            );
        }
        _ => return false,
    };
    if !valid_optional_project_path(args) {
        return false;
    }
    match name {
        "read_element" => {
            only_allowed_keys(args, &["project_path", "element_id"])
                && args
                    .get("element_id")
                    .and_then(Value::as_str)
                    .is_some_and(|s| !s.is_empty())
        }
        "list_aspect" => {
            only_allowed_keys(args, &["project_path", "aspect_name", "offset", "limit"])
                && args
                    .get("aspect_name")
                    .and_then(Value::as_str)
                    .is_some_and(|s| !s.is_empty())
                && args
                    .get("offset")
                    .is_none_or(|v| v.is_null() || v.as_u64().is_some())
                && args
                    .get("limit")
                    .is_none_or(|v| v.is_null() || v.as_u64().is_some())
        }
        "list_all_elements" => {
            only_allowed_keys(
                args,
                &["project_path", "offset", "limit", "unlinked_only", "fields"],
            ) && args
                .get("offset")
                .is_none_or(|v| v.is_null() || v.as_u64().is_some())
                && args
                    .get("limit")
                    .is_none_or(|v| v.is_null() || v.as_u64().is_some())
                && args
                    .get("unlinked_only")
                    .is_none_or(|v| v.is_null() || v.is_boolean())
                && args
                    .get("fields")
                    .is_none_or(|v| v.is_null() || matches!(v.as_str(), Some("" | "tree")))
        }
        "element_attributes" => {
            only_allowed_keys(args, &["project_path", "element_ids"])
                && optional_str_array_or_null(args, "element_ids")
        }
        "search_elements" => {
            only_allowed_keys(
                args,
                &["project_path", "query", "aspect", "status", "limit"],
            ) && args
                .get("query")
                .and_then(Value::as_str)
                .is_some_and(|s| !s.is_empty())
                && optional_str_or_null(args, "aspect")
                && optional_str_or_null(args, "status")
                && args
                    .get("limit")
                    .is_none_or(|v| v.is_null() || v.as_u64().is_some())
        }
        "get_project_info" => only_allowed_keys(args, &["project_path"]),
        "journal_query" => {
            only_allowed_keys(
                args,
                &[
                    "project_path",
                    "kinds",
                    "run_id",
                    "agent",
                    "element",
                    "elements",
                    "since_ts",
                    "until_ts",
                    "min_seq",
                    "limit",
                    "order",
                    "fields",
                ],
            ) && optional_str_array_or_null(args, "kinds")
                && optional_str_array_or_null(args, "elements")
                && optional_str_or_null(args, "run_id")
                && optional_str_or_null(args, "agent")
                && optional_str_or_null(args, "element")
                && optional_str_or_null(args, "since_ts")
                && optional_str_or_null(args, "until_ts")
                && optional_str_or_null(args, "order")
                && optional_str_or_null(args, "fields")
                && optional_i64_or_null(args, "min_seq")
                && optional_i64_or_null(args, "limit")
        }
        _ => false,
    }
}

fn record_id(rec: &Record) -> &str {
    rec.index_fields
        .get("id")
        .and_then(PyValue::text)
        .unwrap_or("")
}

fn sha1_hex12(input: &str) -> String {
    let msg = input.as_bytes();
    let bit_len = (msg.len() as u64).wrapping_mul(8);
    let mut data = Vec::with_capacity((msg.len() + 9).div_ceil(64) * 64);
    data.extend_from_slice(msg);
    data.push(0x80);
    while (data.len() + 8) % 64 != 0 {
        data.push(0);
    }
    data.extend_from_slice(&bit_len.to_be_bytes());

    let mut h: [u32; 5] = [0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476, 0xC3D2E1F0];
    for chunk in data.as_chunks::<64>().0 {
        let mut w = [0u32; 80];
        for (i, word) in chunk.as_chunks::<4>().0.iter().enumerate() {
            w[i] = u32::from_be_bytes(*word);
        }
        for i in 16..80 {
            w[i] = (w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16]).rotate_left(1);
        }
        let [mut a, mut b, mut c, mut d, mut e] = h;
        for (i, &wi) in w.iter().enumerate() {
            let (f, k) = match i {
                0..=19 => ((b & c) | ((!b) & d), 0x5A827999u32),
                20..=39 => (b ^ c ^ d, 0x6ED9EBA1u32),
                40..=59 => ((b & c) | (b & d) | (c & d), 0x8F1BBCDCu32),
                _ => (b ^ c ^ d, 0xCA62C1D6u32),
            };
            let temp = a
                .rotate_left(5)
                .wrapping_add(f)
                .wrapping_add(e)
                .wrapping_add(k)
                .wrapping_add(wi);
            e = d;
            d = c;
            c = b.rotate_left(30);
            b = a;
            a = temp;
        }
        h[0] = h[0].wrapping_add(a);
        h[1] = h[1].wrapping_add(b);
        h[2] = h[2].wrapping_add(c);
        h[3] = h[3].wrapping_add(d);
        h[4] = h[4].wrapping_add(e);
    }
    let mut digest = [0u8; 20];
    for (i, &word) in h.iter().enumerate() {
        digest[i * 4..i * 4 + 4].copy_from_slice(&word.to_be_bytes());
    }
    hex_encode(&digest[..6])
}

fn derive_relationship_record_id(
    source: &str,
    rel_type: &str,
    target: &str,
    role: Option<&str>,
    n: usize,
) -> String {
    let key = format!(
        "{source}\x1f{rel_type}\x1f{target}\x1f{}\x1f{n}",
        role.unwrap_or("")
    );
    format!("rel-{}", sha1_hex12(&key))
}

fn latest_change_ts_map(project: &ProjectState) -> Arc<HashMap<String, String>> {
    let head = project.journal_head().unwrap_or(-1);
    if let Ok(guard) = project.latest_ts_cache.lock()
        && let Some((cached_head, ref cached)) = *guard
        && cached_head == head
    {
        return Arc::clone(cached);
    }
    let mut out = HashMap::new();
    if let Ok(state) = model_history::fold(project.journal.as_ref())
        && let Ok(val) = serde_json::to_value(state)
        && let Some(elements) = val.get("elements").and_then(Value::as_object)
    {
        for (eid, entry) in elements {
            if let Some(ts) = entry
                .get("versions")
                .and_then(Value::as_array)
                .and_then(|arr| arr.last())
                .and_then(|v| v.get("ts"))
                .and_then(Value::as_str)
            {
                out.insert(eid.clone(), ts.to_owned());
            }
        }
    }
    let arc = Arc::new(out);
    if let Ok(mut guard) = project.latest_ts_cache.lock() {
        *guard = Some((head, Arc::clone(&arc)));
    }
    arc
}

fn compute_suspect_state(
    entry: &Map<String, Value>,
    source_id: &str,
    target_id: &str,
    version_map: &HashMap<String, Option<String>>,
    latest_ts: Option<&HashMap<String, String>>,
) -> (bool, Option<&'static str>, Option<String>) {
    let source_hash = version_map.get(source_id).and_then(|v| v.as_deref());
    let target_hash = version_map.get(target_id).and_then(|v| v.as_deref());
    let source_ver = entry
        .get("source_version")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty());
    let target_ver = entry
        .get("target_version")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty());

    let source_changed = matches!((source_ver, source_hash), (Some(sv), Some(sh)) if sh != sv);
    let target_changed = matches!((target_ver, target_hash), (Some(tv), Some(th)) if th != tv);

    match (source_changed, target_changed) {
        (true, true) => {
            let changed_at = latest_ts.and_then(|m| {
                let s = m.get(source_id);
                let t = m.get(target_id);
                match (s, t) {
                    (Some(a), Some(b)) => Some(if a >= b { a.clone() } else { b.clone() }),
                    (Some(a), None) | (None, Some(a)) => Some(a.clone()),
                    (None, None) => None,
                }
            });
            (true, Some("both"), changed_at)
        }
        (true, false) => (
            true,
            Some("source"),
            latest_ts.and_then(|m| m.get(source_id).cloned()),
        ),
        (false, true) => (
            true,
            Some("target"),
            latest_ts.and_then(|m| m.get(target_id).cloned()),
        ),
        (false, false) => (false, None, None),
    }
}

fn format_system_time_utc(t: std::time::SystemTime) -> String {
    chrono::DateTime::<Utc>::from(t).to_rfc3339()
}

fn execute_list_all_elements(
    project: &ProjectState,
    guard: &ModelIndex,
    args: &Map<String, Value>,
) -> Result<Value> {
    const SUMMARY_FIELDS: &[&str] = &[
        "aspect",
        "element_type",
        "id",
        "title",
        "status",
        "parent",
        "children",
        "relationships",
        "derived_from",
        "covered_by",
        "tags",
    ];
    const TREE_FIELDS: &[&str] = &[
        "aspect",
        "element_type",
        "id",
        "title",
        "status",
        "parent",
        "children",
    ];
    const TREE_PAGE_BUDGET_BYTES: usize = 400_000;

    let offset = args.get("offset").and_then(Value::as_u64).unwrap_or(0) as usize;
    let limit = args.get("limit").and_then(Value::as_u64).unwrap_or(0) as usize;
    let unlinked_only = args
        .get("unlinked_only")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let tree_only = args.get("fields").and_then(Value::as_str) == Some("tree");

    if tree_only {
        let index_gen = guard.generation;
        if let Ok(cache_guard) = project.list_all_tree_cache.lock()
            && let Some((cached_gen, ref cached)) = *cache_guard
            && cached_gen == index_gen
        {
            return slice_elements_cache(
                cached,
                offset,
                limit,
                unlinked_only,
                TREE_PAGE_BUDGET_BYTES,
            );
        }
    } else {
        let index_gen = guard.generation;
        if let Ok(cache_guard) = project.list_all_summary_cache.lock()
            && let Some((cached_gen, cached_head, ref cached)) = *cache_guard
            && cached_gen == index_gen
            && (cached.suspect_count == 0 || cached_head == project.journal_head().unwrap_or(-1))
        {
            return slice_elements_cache(cached, offset, limit, unlinked_only, usize::MAX);
        }
    }

    let recs = guard.records();
    let mut summaries: Vec<(Arc<Record>, Map<String, Value>)> = Vec::with_capacity(recs.len());
    for rec in recs {
        let val = record_to_summary_json(&rec)?;
        let obj = val
            .as_object()
            .cloned()
            .ok_or_else(|| "summary is not an object".to_owned())?;
        summaries.push((rec, obj));
    }

    // compute_link_flags matching src/storage/queries.py:31-79
    let mut incoming: HashMap<String, bool> = HashMap::with_capacity(summaries.len());
    let mut outgoing: HashMap<String, bool> = HashMap::with_capacity(summaries.len());
    for (_, s) in &summaries {
        if let Some(id) = s.get("id").and_then(Value::as_str) {
            incoming.insert(id.to_owned(), false);
        }
    }
    for (_, s) in &summaries {
        let Some(id) = s.get("id").and_then(Value::as_str) else {
            continue;
        };
        let mut targets: HashSet<String> = HashSet::new();
        if let Some(p) = s.get("parent").and_then(Value::as_str)
            && !p.is_empty()
        {
            targets.insert(p.to_owned());
        }
        if let Some(children) = s.get("children").and_then(Value::as_array) {
            for c in children {
                if let Some(cs) = c.as_str() {
                    targets.insert(cs.to_owned());
                }
            }
        }
        if let Some(rels) = s.get("relationships").and_then(Value::as_object) {
            for entries in rels.values() {
                if let Some(arr) = entries.as_array() {
                    for entry in arr {
                        if let Some(t) = entry.get("target").and_then(Value::as_str) {
                            targets.insert(t.to_owned());
                        }
                    }
                }
            }
        }
        if let Some(df) = s.get("derived_from").and_then(Value::as_array) {
            for d in df {
                if let Some(ds) = d.as_str() {
                    targets.insert(ds.to_owned());
                }
            }
        }
        outgoing.insert(id.to_owned(), !targets.is_empty());
        for t in targets {
            if let Some(slot) = incoming.get_mut(&t) {
                *slot = true;
            }
        }
    }
    let unlinked_ids: HashSet<String> = incoming
        .into_iter()
        .filter(|(eid, has_in)| !*has_in && !outgoing.get(eid).copied().unwrap_or(false))
        .map(|(eid, _)| eid)
        .collect();
    let unlinked_count = unlinked_ids.len();

    // Suspect detection matching src/storage/queries.py:82-109 & relationships.py
    let mut version_map: HashMap<String, Option<String>> = HashMap::with_capacity(summaries.len());
    for (_, s) in &summaries {
        if let Some(id) = s.get("id").and_then(Value::as_str) {
            let hash = s
                .get("content_hash")
                .and_then(Value::as_str)
                .map(str::to_owned);
            version_map.insert(id.to_owned(), hash);
        }
    }
    let mut suspect_ids: HashSet<String> = HashSet::new();
    for (_, s) in &summaries {
        let Some(id) = s.get("id").and_then(Value::as_str) else {
            continue;
        };
        let Some(rels) = s.get("relationships").and_then(Value::as_object) else {
            continue;
        };
        if rels.is_empty() {
            continue;
        }
        'rel_scan: for entries in rels.values() {
            let Some(arr) = entries.as_array() else {
                continue;
            };
            for entry_val in arr {
                let Some(entry) = entry_val.as_object() else {
                    continue;
                };
                let target_id = entry.get("target").and_then(Value::as_str).unwrap_or("");
                let (is_suspect, _, _) =
                    compute_suspect_state(entry, id, target_id, &version_map, None);
                if is_suspect {
                    suspect_ids.insert(id.to_owned());
                    break 'rel_scan;
                }
            }
        }
    }
    let suspect_count = suspect_ids.len();

    // Lazy cached latest_ts fold only when the full summary set actually contains suspect links.
    if tree_only {
        let mut tree_rows: Vec<(Value, usize, bool)> = Vec::with_capacity(summaries.len());
        for (_, s) in &summaries {
            let id = s.get("id").and_then(Value::as_str).unwrap_or("");
            let is_unlinked = unlinked_ids.contains(id);
            let mut d = Map::new();
            for &key in TREE_FIELDS {
                if let Some(val) = s.get(key) {
                    d.insert(key.to_owned(), val.clone());
                }
            }
            d.insert(
                "has_suspect_relationships".into(),
                Value::Bool(suspect_ids.contains(id)),
            );
            d.insert("is_unlinked".into(), Value::Bool(is_unlinked));
            d.retain(|_, v| {
                !matches!(v, Value::Bool(false) | Value::Null)
                    && !v.as_array().is_some_and(Vec::is_empty)
                    && !v.as_str().is_some_and(str::is_empty)
            });
            let row_bytes = serde_json::to_string(&d).map(|s| s.len() + 2).unwrap_or(0);
            tree_rows.push((Value::Object(d), row_bytes, is_unlinked));
        }
        let cached = Arc::new(ElementsCache {
            total: tree_rows.len(),
            unlinked_count,
            suspect_count,
            rows: tree_rows,
        });
        if let Ok(mut cache_guard) = project.list_all_tree_cache.lock() {
            *cache_guard = Some((guard.generation, Arc::clone(&cached)));
        }
        return slice_elements_cache(
            &cached,
            offset,
            limit,
            unlinked_only,
            TREE_PAGE_BUDGET_BYTES,
        );
    }

    let current_head = if suspect_count > 0 {
        project.journal_head().unwrap_or(-1)
    } else {
        0
    };
    let latest_ts = if suspect_count > 0 {
        Some(latest_change_ts_map(project))
    } else {
        None
    };

    let mut summary_rows: Vec<(Value, usize, bool)> = Vec::with_capacity(summaries.len());
    for (rec, s) in &summaries {
        let id = s.get("id").and_then(Value::as_str).unwrap_or("");
        let is_unlinked = unlinked_ids.contains(id);
        let mut d = Map::new();
        for &key in SUMMARY_FIELDS {
            if let Some(val) = s.get(key) {
                d.insert(key.to_owned(), val.clone());
            }
        }
        if let Some(rels) = s.get("relationships").and_then(Value::as_object)
            && !rels.is_empty()
        {
            let mut annotated_rels = Map::new();
            for (rel_type, entries_val) in rels {
                let mut seen: HashMap<(String, Option<String>), usize> = HashMap::new();
                let mut annotated_arr = Vec::new();
                if let Some(entries) = entries_val.as_array() {
                    for entry_val in entries {
                        let Some(entry) = entry_val.as_object() else {
                            continue;
                        };
                        let target = entry
                            .get("target")
                            .and_then(Value::as_str)
                            .unwrap_or("")
                            .to_owned();
                        let role = entry.get("role").and_then(Value::as_str).map(str::to_owned);
                        let group = (target.clone(), role.clone());
                        let n = *seen.get(&group).unwrap_or(&0);
                        seen.insert(group, n + 1);
                        let rec_id = derive_relationship_record_id(
                            id,
                            rel_type,
                            &target,
                            role.as_deref(),
                            n,
                        );
                        let (is_suspect, changed_side, changed_at) = compute_suspect_state(
                            entry,
                            id,
                            &target,
                            &version_map,
                            latest_ts.as_deref(),
                        );
                        let has_snapshot = entry.get("linked_at").is_some_and(|v| !v.is_null());
                        let resolved_at = entry.get("resolved_at").cloned().unwrap_or(Value::Null);
                        let mut item = Map::new();
                        item.insert("id".into(), Value::String(rec_id));
                        item.insert(
                            "role".into(),
                            role.map(Value::String).unwrap_or(Value::Null),
                        );
                        item.insert("target".into(), Value::String(target));
                        item.insert("has_snapshot".into(), Value::Bool(has_snapshot));
                        item.insert("resolved_at".into(), resolved_at);
                        item.insert("suspect".into(), Value::Bool(is_suspect));
                        item.insert(
                            "changed_side".into(),
                            changed_side
                                .map(|cs| Value::String(cs.to_owned()))
                                .unwrap_or(Value::Null),
                        );
                        item.insert(
                            "changed_at".into(),
                            changed_at.map(Value::String).unwrap_or(Value::Null),
                        );
                        annotated_arr.push(Value::Object(item));
                    }
                }
                annotated_rels.insert(rel_type.clone(), Value::Array(annotated_arr));
            }
            d.insert("relationships".into(), Value::Object(annotated_rels));
        }

        d.insert(
            "has_suspect_relationships".into(),
            Value::Bool(suspect_ids.contains(id)),
        );
        if let Ok(meta) = fs::metadata(&rec.path) {
            let modified = meta.modified().ok();
            let created = meta.created().ok().or(modified);
            if let Some(c) = created {
                d.insert(
                    "file_created".into(),
                    Value::String(format_system_time_utc(c)),
                );
            }
            if let Some(m) = modified {
                d.insert(
                    "file_modified".into(),
                    Value::String(format_system_time_utc(m)),
                );
            }
        }
        d.insert("is_unlinked".into(), Value::Bool(is_unlinked));
        summary_rows.push((Value::Object(d), 0, is_unlinked));
    }

    let cached = Arc::new(ElementsCache {
        total: summary_rows.len(),
        unlinked_count,
        suspect_count,
        rows: summary_rows,
    });
    if let Ok(mut cache_guard) = project.list_all_summary_cache.lock() {
        *cache_guard = Some((guard.generation, current_head, Arc::clone(&cached)));
    }
    slice_elements_cache(&cached, offset, limit, unlinked_only, usize::MAX)
}

fn slice_elements_cache(
    cache: &ElementsCache,
    offset: usize,
    limit: usize,
    unlinked_only: bool,
    page_budget_bytes: usize,
) -> Result<Value> {
    let total = if unlinked_only {
        cache.unlinked_count
    } else {
        cache.total
    };
    let mut element_dicts: Vec<Value> = Vec::new();
    let mut page_bytes: usize = 0;
    let mut next_offset: Option<usize> = None;

    let iter = cache
        .rows
        .iter()
        .filter(|(_, _, is_unlinked)| !unlinked_only || *is_unlinked)
        .skip(offset);
    let max_take = if limit > 0 { limit } else { usize::MAX };
    for (row_val, row_bytes, _) in iter.take(max_take) {
        if page_bytes + *row_bytes > page_budget_bytes {
            if element_dicts.is_empty() {
                let id = row_val.get("id").and_then(Value::as_str).unwrap_or("?");
                return Ok(json!({
                    "error": format!("Tree row {id} exceeds the response budget")
                }));
            }
            next_offset = Some(offset + element_dicts.len());
            break;
        }
        page_bytes += *row_bytes;
        element_dicts.push(row_val.clone());
    }

    let mut result = Map::new();
    result.insert("total".into(), json!(total));
    result.insert("unlinked_count".into(), json!(cache.unlinked_count));
    result.insert("suspect_count".into(), json!(cache.suspect_count));
    result.insert("elements".into(), Value::Array(element_dicts));
    if let Some(no) = next_offset {
        result.insert("next_offset".into(), json!(no));
    }
    Ok(Value::Object(result))
}

fn yaml_scalar_string(v: Option<&serde_yaml_ng::Value>, default: &str) -> String {
    match v {
        Some(serde_yaml_ng::Value::String(s)) => s.clone(),
        Some(serde_yaml_ng::Value::Number(n)) => n.to_string(),
        Some(serde_yaml_ng::Value::Bool(b)) => {
            if *b {
                "True".into()
            } else {
                "False".into()
            }
        }
        _ => default.into(),
    }
}

fn map_yaml_typed_items(seq: Option<&serde_yaml_ng::Value>) -> Vec<Value> {
    let Some(items) = seq.and_then(|v| v.as_sequence()) else {
        return Vec::new();
    };
    items
        .iter()
        .filter_map(|item| item.as_mapping().map(|_| item))
        .map(|item| {
            json!({
                "name": yaml_scalar_string(item.get("name"), "?"),
                "title": yaml_scalar_string(item.get("title"), ""),
            })
        })
        .collect()
}

fn execute_get_project_info(project: &ProjectState, guard: &ModelIndex) -> Value {
    let meth_path = project.root.join("methodology.yaml");
    let Ok(meth_raw) = fs::read_to_string(&meth_path) else {
        return json!({
            "error": format!(
                "Not a spec-editor project: {} — methodology.yaml not found",
                project.root.display()
            )
        });
    };
    let doc: serde_yaml_ng::Value = serde_yaml_ng::from_str(&meth_raw).unwrap_or_default();
    let project_key = fs::read_to_string(project.root.join("project.yaml"))
        .ok()
        .and_then(|raw| serde_yaml_ng::from_str::<serde_yaml_ng::Value>(&raw).ok())
        .and_then(|v| v.get("key").and_then(|k| k.as_str()).map(str::to_owned))
        .unwrap_or_default();

    let aspects: Vec<Value> = doc
        .get("aspects")
        .and_then(|v| v.as_sequence())
        .map(|arr| {
            arr.iter()
                .map(|a| {
                    json!({
                        "name": yaml_scalar_string(a.get("name"), "?"),
                        "title": yaml_scalar_string(a.get("title"), ""),
                        "element_types": map_yaml_typed_items(a.get("element_types")),
                        "relationship_types": map_yaml_typed_items(a.get("relationship_types")),
                    })
                })
                .collect()
        })
        .unwrap_or_default();

    let records = guard.records();
    let mut status_breakdown: BTreeMap<String, usize> = BTreeMap::new();
    for rec in &records {
        let st = rec
            .index_fields
            .get("status")
            .and_then(PyValue::text)
            .unwrap_or("draft")
            .to_owned();
        *status_breakdown.entry(st).or_insert(0) += 1;
    }
    let pp_str = project.root.to_string_lossy().into_owned();
    json!({
        "project_path": pp_str,
        "project_key": project_key,
        "name": pp_str,
        "methodology": yaml_scalar_string(doc.get("name"), "?"),
        "methodology_version": yaml_scalar_string(doc.get("version"), "?"),
        "description": yaml_scalar_string(doc.get("description"), ""),
        "aspects": aspects,
        "element_count": records.len(),
        "status_breakdown": status_breakdown,
    })
}

/// Native `journal_query` fast-path backed by `tracestorage`, matching `src/mcp/journal_tools.py`.
///
/// @implements COM-3071
fn execute_native_journal_query(
    project: &ProjectState,
    args: &Map<String, Value>,
    has_upstream: bool,
) -> Option<Value> {
    const DEFAULT_LIMIT: usize = 200;
    const MAX_LIMIT: usize = 2000;
    const SUMMARY_BUDGET_BYTES: usize = 400_000;
    const SUMMARY_PAYLOAD_KEYS: &[&str] = &[
        "label",
        "task_id",
        "session_id",
        "model",
        "cost_usd",
        "outcome",
        "status",
        "reason",
        "loop_pid",
        "pid",
        "loop_alive",
        "message",
        "text",
        "tool",
        "verdict",
        "result",
        "decision",
        "failed_ac",
    ];

    let fields = args.get("fields").and_then(Value::as_str).unwrap_or("full");
    if !matches!(fields, "full" | "summary") {
        return Some(json!({"error": "fields must be full or summary"}));
    }

    let kinds: Option<Vec<String>> = match args.get("kinds").and_then(Value::as_array) {
        Some(arr) if !arr.is_empty() => {
            let mut out = Vec::with_capacity(arr.len());
            for item in arr {
                let kind = item.as_str().unwrap_or("");
                if !is_valid_journal_kind(kind) {
                    return Some(json!({
                        "error": format!("Invalid kind '{kind}': must match '<namespace>/<name>'")
                    }));
                }
                out.push(kind.to_owned());
            }
            Some(out)
        }
        _ => None,
    };

    let order = match args.get("order").and_then(Value::as_str) {
        Some("asc") => "asc",
        _ => "desc",
    };
    let limit_n = match args.get("limit").and_then(Value::as_i64) {
        Some(0) | None => DEFAULT_LIMIT,
        Some(n) => n.clamp(1, MAX_LIMIT as i64) as usize,
    };
    let min_seq = args.get("min_seq").and_then(Value::as_i64);
    let run_id = args.get("run_id").and_then(Value::as_str);
    let agent = args.get("agent").and_then(Value::as_str);
    let since_ts = args.get("since_ts").and_then(Value::as_str);
    let until_ts = args.get("until_ts").and_then(Value::as_str);

    let last_seq = match project.journal_head() {
        Ok(seq) => seq,
        Err(e) => return Some(json!({"error": e})),
    };
    if last_seq == 0 {
        return Some(json!({
            "events": [],
            "count": 0,
            "last_seq": 0,
            "truncated": false,
        }));
    }

    let mut target_elements: BTreeSet<String> = BTreeSet::new();
    if let Some(arr) = args.get("elements").and_then(Value::as_array) {
        for item in arr {
            if let Some(s) = item.as_str()
                && !s.is_empty()
            {
                target_elements.insert(s.to_owned());
            }
        }
    }
    if let Some(s) = args.get("element").and_then(Value::as_str)
        && !s.is_empty()
    {
        target_elements.insert(s.to_owned());
    }

    let build_base_query = || {
        let mut q = Map::new();
        if let Some(ref k) = kinds {
            q.insert("kinds".to_owned(), json!(k));
        }
        if let Some(v) = run_id {
            q.insert("run_id".to_owned(), Value::String(v.to_owned()));
        }
        if let Some(v) = agent {
            q.insert("agent".to_owned(), Value::String(v.to_owned()));
        }
        if let Some(v) = since_ts {
            q.insert("since_ts".to_owned(), Value::String(v.to_owned()));
        }
        if let Some(v) = until_ts {
            q.insert("until_ts".to_owned(), Value::String(v.to_owned()));
        }
        if let Some(v) = min_seq {
            q.insert("min_seq".to_owned(), json!(v));
        }
        q
    };

    let matched = if !target_elements.is_empty() {
        let elems_vec: Vec<String> = target_elements.iter().cloned().collect();
        let mut seqs = match project.subject_sequences(&json!({"elements": elems_vec})) {
            Ok(s) => s,
            Err(e) => return Some(json!({"error": e})),
        };
        if let Some(ms) = min_seq {
            seqs.retain(|&s| s >= ms);
        }
        seqs.sort_unstable();
        seqs.dedup();
        if seqs.is_empty() {
            return Some(json!({
                "events": [],
                "count": 0,
                "last_seq": last_seq,
                "truncated": false,
            }));
        }
        let target_count = limit_n + 1;
        if order == "desc" {
            seqs.reverse();
        }
        let mut collected: Vec<Value> = Vec::with_capacity(target_count.min(seqs.len()));
        let mut seen_seqs: HashSet<i64> = HashSet::new();
        let mut cursor = 0usize;
        let mut chunk_size = target_count.min(500);
        while cursor < seqs.len() && collected.len() < target_count {
            let end = (cursor + chunk_size).min(seqs.len());
            let chunk = &seqs[cursor..end];
            cursor = end;
            chunk_size = chunk_size.saturating_mul(4).clamp(64, 500);

            let mut q = build_base_query();
            q.insert("seqs".to_owned(), json!(chunk));
            q.insert("sequence_order".to_owned(), Value::Bool(true));
            let mut rows = match project.journal_query(&Value::Object(q)) {
                Ok(r) => r,
                Err(e) => return Some(json!({"error": e})),
            };
            rows.sort_by_key(|ev| ev.get("seq").and_then(Value::as_i64).unwrap_or(0));
            if order == "desc" {
                rows.reverse();
            }
            for ev in rows {
                let touches = ev
                    .get("elements")
                    .and_then(Value::as_array)
                    .is_some_and(|arr| {
                        arr.iter()
                            .filter_map(Value::as_str)
                            .any(|el| target_elements.contains(el))
                    });
                let seq = ev.get("seq").and_then(Value::as_i64).unwrap_or(0);
                if touches && seen_seqs.insert(seq) {
                    collected.push(ev);
                    if collected.len() >= target_count {
                        break;
                    }
                }
            }
        }
        collected.sort_by_key(|ev| ev.get("seq").and_then(Value::as_i64).unwrap_or(0));
        collected
    } else {
        let mut q = build_base_query();
        let window_key = if order == "asc" { "head" } else { "tail" };
        q.insert(window_key.to_owned(), json!(limit_n + 1));
        match project.journal_query(&Value::Object(q)) {
            Ok(rows) => rows,
            Err(e) => return Some(json!({"error": e})),
        }
    };

    let total = matched.len();
    let mut truncated = total > limit_n;
    let mut selected: Vec<Value> = if order == "desc" {
        let start = total.saturating_sub(limit_n);
        matched[start..].iter().cloned().rev().collect()
    } else {
        matched.into_iter().take(limit_n).collect()
    };

    if fields == "summary" {
        for ev in &selected {
            let is_run_start = ev.get("kind").and_then(Value::as_str) == Some("run/start");
            let payload = ev.get("payload").and_then(Value::as_object);
            let missing_alive =
                payload.is_some_and(|p| p.get("loop_alive").is_none_or(Value::is_null));
            let has_loop_pid = payload
                .and_then(|p| p.get("loop_pid"))
                .is_some_and(|v| v.as_i64().is_some());
            if is_run_start && missing_alive && has_loop_pid && has_upstream {
                return None;
            }
        }

        let mut projected = Vec::with_capacity(selected.len());
        let mut used_bytes = 0usize;
        for ev in selected {
            let Some(ev_obj) = ev.as_object() else {
                continue;
            };
            let mut out_obj = Map::new();
            for (k, v) in ev_obj {
                if k != "payload" && !v.is_null() {
                    out_obj.insert(k.clone(), v.clone());
                }
            }
            let mut summary_payload = Map::new();
            if let Some(payload) = ev_obj.get("payload").and_then(Value::as_object) {
                for (pk, pv) in payload {
                    if !SUMMARY_PAYLOAD_KEYS.contains(&pk.as_str()) {
                        continue;
                    }
                    let kept = match pv {
                        Value::String(s) => {
                            let clipped: String = s.chars().take(300).collect();
                            Some(Value::String(clipped))
                        }
                        Value::Number(_) | Value::Bool(_) => Some(pv.clone()),
                        Value::Array(_) if pk == "failed_ac" => Some(pv.clone()),
                        _ => None,
                    };
                    if let Some(val) = kept {
                        summary_payload.insert(pk.clone(), val);
                    }
                }
            }
            out_obj.insert("payload".to_owned(), Value::Object(summary_payload));
            let item = Value::Object(out_obj);
            let serialized = serde_json::to_string(&item).unwrap_or_default();
            // Account conservatively for non-ASCII `\uXXXX` expansion (up to +5 bytes/char).
            let non_ascii = serialized.chars().filter(|c| !c.is_ascii()).count();
            let item_budget = serialized.len() + non_ascii * 5 + 2;
            if used_bytes + item_budget > SUMMARY_BUDGET_BYTES {
                truncated = true;
                break;
            }
            used_bytes += item_budget;
            projected.push(item);
        }
        selected = projected;
    }

    Some(json!({
        "events": selected,
        "count": selected.len(),
        "last_seq": last_seq,
        "truncated": truncated,
    }))
}

fn execute_native_read_tool(
    project: &ProjectState,
    name: &str,
    arguments: &Value,
    has_upstream: bool,
) -> Option<Value> {
    let empty_map = Map::new();
    let args = arguments.as_object().unwrap_or(&empty_map);
    if name == "journal_query" {
        return execute_native_journal_query(project, args, has_upstream);
    }
    project.ensure_fresh_index();
    let guard = match project.index.read() {
        Ok(g) => g,
        Err(e) => return Some(json!({"error": e.to_string()})),
    };

    match name {
        "read_element" => {
            let element_id = args.get("element_id").and_then(Value::as_str)?;
            let Some(record) = guard.get(element_id) else {
                if has_upstream {
                    return None;
                }
                return Some(json!({"error": format!("Element '{element_id}' not found")}));
            };
            match record_to_element_json(record) {
                Ok(val) => Some(val),
                Err(e) => Some(json!({"error": e})),
            }
        }
        "list_aspect" => {
            let aspect_name = args.get("aspect_name").and_then(Value::as_str)?;
            let offset = args.get("offset").and_then(Value::as_u64).unwrap_or(0) as usize;
            let limit = args
                .get("limit")
                .and_then(Value::as_u64)
                .map(|n| n as usize);
            let mut matched: Vec<Arc<Record>> = guard
                .records()
                .into_iter()
                .filter(|r| {
                    r.index_fields.get("aspect").and_then(PyValue::text) == Some(aspect_name)
                })
                .collect();
            matched.sort_by(|a, b| record_id(a).cmp(record_id(b)));
            let total = matched.len();
            let iter = matched.into_iter().skip(offset);
            let selected: Vec<Arc<Record>> = match limit {
                Some(n) => iter.take(n).collect(),
                None => iter.collect(),
            };
            let mut elements = Vec::with_capacity(selected.len());
            for rec in &selected {
                match record_to_summary_json(rec) {
                    Ok(v) => elements.push(v),
                    Err(e) => return Some(json!({"error": e})),
                }
            }
            Some(json!({
                "aspect": aspect_name,
                "total": total,
                "count": elements.len(),
                "elements": elements,
            }))
        }
        "element_attributes" => {
            let requested: Vec<String> = match args.get("element_ids").and_then(Value::as_array) {
                Some(arr) if !arr.is_empty() => arr
                    .iter()
                    .filter_map(Value::as_str)
                    .map(str::to_owned)
                    .collect(),
                _ => {
                    let mut all_ids: Vec<String> = guard.ids().to_vec();
                    all_ids.sort();
                    all_ids
                }
            };
            let mut map = Map::new();
            for id in requested {
                if let Some(rec) = guard.get(&id) {
                    let attrs = match record_to_element_json(rec) {
                        Ok(val) => val.get("attributes").cloned().unwrap_or_else(|| json!({})),
                        Err(_) => json!({}),
                    };
                    map.insert(id, attrs);
                }
            }
            Some(json!({"attributes": Value::Object(map)}))
        }
        "search_elements" => {
            let query = args.get("query").and_then(Value::as_str)?;
            let query_lc = query.to_lowercase();
            let aspect_filter = args.get("aspect").and_then(Value::as_str);
            let status_filter = args.get("status").and_then(Value::as_str);
            let limit = args
                .get("limit")
                .and_then(Value::as_u64)
                .map(|n| n as usize)
                .unwrap_or(50);

            let mut matched: Vec<Arc<Record>> = guard
                .records()
                .into_iter()
                .filter(|r| {
                    if let Some(a) = aspect_filter
                        && r.index_fields.get("aspect").and_then(PyValue::text) != Some(a)
                    {
                        return false;
                    }
                    if let Some(s) = status_filter
                        && r.index_fields.get("status").and_then(PyValue::text) != Some(s)
                    {
                        return false;
                    }
                    if r.search_text().contains(&query_lc) {
                        return true;
                    }
                    if let Some(PyValue::Seq(tags)) = r.index_fields.get("tags") {
                        return tags.iter().any(|t| {
                            t.text()
                                .is_some_and(|s| s.to_lowercase().contains(&query_lc))
                        });
                    }
                    false
                })
                .collect();
            matched.sort_by(|a, b| record_id(a).cmp(record_id(b)));
            let found = matched.len();
            matched.truncate(limit);
            let mut elements = Vec::with_capacity(matched.len());
            for rec in &matched {
                match record_to_summary_json(rec) {
                    Ok(v) => elements.push(v),
                    Err(e) => return Some(json!({"error": e})),
                }
            }
            Some(json!({
                "query": query,
                "found": found,
                "elements": elements,
            }))
        }
        "list_all_elements" => match execute_list_all_elements(project, &guard, args) {
            Ok(val) => Some(val),
            Err(e) => Some(json!({"error": e})),
        },
        "get_project_info" => Some(execute_get_project_info(project, &guard)),
        _ => None,
    }
}

fn system_rpc_response<T: Serialize>(id: &Value, is_error: bool, payload: &T) -> Response {
    #[derive(Serialize)]
    struct Envelope<'a, P: Serialize> {
        jsonrpc: &'static str,
        id: &'a Value,
        result: ResultBody<'a, P>,
    }
    #[derive(Serialize)]
    struct ResultBody<'a, P: Serialize> {
        #[serde(rename = "isError")]
        is_error: bool,
        #[serde(rename = "structuredContent")]
        structured_content: &'a P,
        content: [Value; 0],
    }
    let body = serde_json::to_vec(&Envelope {
        jsonrpc: "2.0",
        id,
        result: ResultBody {
            is_error,
            structured_content: payload,
            content: [],
        },
    })
    .unwrap_or_else(|_| {
        b"{\"jsonrpc\":\"2.0\",\"id\":null,\"error\":{\"code\":-32603,\"message\":\"serialize error\"}}"
            .to_vec()
    });
    (
        StatusCode::OK,
        [(axum::http::header::CONTENT_TYPE, "application/json")],
        body,
    )
        .into_response()
}

fn system_rpc_raw_structured(id: &Value, structured_json: &str) -> Response {
    let id_bytes = serde_json::to_vec(id).unwrap_or_else(|_| b"null".to_vec());
    let mut out = Vec::with_capacity(structured_json.len() + id_bytes.len() + 96);
    out.extend_from_slice(b"{\"jsonrpc\":\"2.0\",\"id\":");
    out.extend_from_slice(&id_bytes);
    out.extend_from_slice(b",\"result\":{\"isError\":false,\"structuredContent\":");
    out.extend_from_slice(structured_json.as_bytes());
    out.extend_from_slice(b",\"content\":[]}}");
    (
        StatusCode::OK,
        [(axum::http::header::CONTENT_TYPE, "application/json")],
        out,
    )
        .into_response()
}

fn jsonrpc_cached_result_response(id: &Value, cached_result: &str) -> Response {
    let id_bytes = serde_json::to_vec(id).unwrap_or_else(|_| b"null".to_vec());
    let mut out = Vec::with_capacity(cached_result.len() + id_bytes.len() + 48);
    out.extend_from_slice(b"{\"jsonrpc\":\"2.0\",\"id\":");
    out.extend_from_slice(&id_bytes);
    out.extend_from_slice(b",\"result\":");
    out.extend_from_slice(cached_result.as_bytes());
    out.extend_from_slice(b"}");
    (
        StatusCode::OK,
        [(axum::http::header::CONTENT_TYPE, "application/json")],
        out,
    )
        .into_response()
}

fn write_canonical_json(val: &Value, out: &mut String) {
    match val {
        Value::Object(map) => {
            out.push('{');
            let mut keys: Vec<&String> = map.keys().collect();
            keys.sort_unstable();
            for (idx, k) in keys.into_iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                }
                if let Ok(ks) = serde_json::to_string(k) {
                    out.push_str(&ks);
                }
                out.push(':');
                write_canonical_json(&map[k], out);
            }
            out.push('}');
        }
        Value::Array(arr) => {
            out.push('[');
            for (idx, item) in arr.iter().enumerate() {
                if idx > 0 {
                    out.push(',');
                }
                write_canonical_json(item, out);
            }
            out.push(']');
        }
        _ => {
            if let Ok(s) = serde_json::to_string(val) {
                out.push_str(&s);
            }
        }
    }
}

fn read_proxy_cache_ttl(tool_name: &str) -> Option<Duration> {
    match tool_name {
        "pipeline_status" | "breakpoints_list" | "kpi_values" | "gate_status" => {
            Some(Duration::from_secs(2))
        }
        "get_methodology" => Some(Duration::from_secs(30)),
        _ => None,
    }
}

fn is_known_read_only_proxy_tool(tool_name: &str) -> bool {
    matches!(
        tool_name,
        "read_element"
            | "list_aspect"
            | "list_all_elements"
            | "element_attributes"
            | "search_elements"
            | "get_project_info"
            | "journal_query"
            | "pipeline_status"
            | "breakpoints_list"
            | "kpi_values"
            | "gate_status"
            | "get_methodology"
            | "list_questions"
            | "get_question"
            | "search_module_library"
            | "propose_start_methodology"
            | "find_related"
            | "run_metrics"
            | "coverage_divergence"
            | "stale_code_paths"
            | "code_bindings"
            | "impact_report"
            | "duplication_report"
            | "git_history"
            | "git_diff"
            | "git_branches"
            | "get_file_tree"
            | "verify_traceability"
            | "verify_implements"
            | "generate_diagram"
            | "list_diagram_types"
            | "analyze_image"
            | "is_run_active"
            | "duty_summary_get"
            | "tool_usage"
            | "usage_sums_get"
            | "read_operator_kpis"
            | "projection_get"
            | "list_hosts"
            | "registry_get"
            | "agent_health"
            | "changeset_get"
            | "element_at"
            | "element_versions"
            | "check_version_chain"
            | "tree"
            | "load_card"
            | "element_view"
            | "element_events"
            | "runtime_summary"
            | "inbox"
            | "suggest_related_sources"
            | "prerequisites_get"
            | "delivery_board"
            | "query_runtime"
            | "summarize_runtime"
            | "query_slowest_operations"
            | "query_overlap"
            | "trace_run"
            | "run_transcript_get"
            | "get_trace"
            | "list_trace"
            | "get_view_layout"
            | "profile_list"
            | "profile_get"
            | "profile_summary"
            | "run_validate"
    )
}

async fn mcp_handler(
    State(server): State<Arc<ServerState>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    const TOOLS_LIST_CACHE_TTL: Duration = Duration::from_secs(60);
    let parsed = serde_json::from_slice::<Value>(&body).ok();
    if let Some(ref val) = parsed
        && val.get("method").and_then(Value::as_str) == Some("tools/list")
        && server.upstream_url().is_some()
    {
        let id = val.get("id").cloned().unwrap_or(Value::Null);
        let mut guard = server.tools_list_cache.lock().await;
        if let Some((ts, ref cached_result)) = *guard
            && ts.elapsed() < TOOLS_LIST_CACHE_TTL
        {
            return jsonrpc_cached_result_response(&id, cached_result);
        }
        let resp =
            proxy_http_request(&server, Method::POST, "/mcp", &headers, Body::from(body)).await;
        let status = resp.status();
        let resp_headers = resp.headers().clone();
        if status == StatusCode::OK
            && let Ok(collected) = resp.into_body().collect().await
        {
            let bytes = collected.to_bytes();
            if let Ok(rpc) = serde_json::from_slice::<Value>(&bytes)
                && rpc.get("error").is_none()
                && let Some(result_val) = rpc.get("result")
                && let Ok(result_json) = serde_json::to_string(result_val)
            {
                *guard = Some((Instant::now(), result_json));
            }
            let mut out = Response::new(Body::from(bytes));
            *out.status_mut() = status;
            *out.headers_mut() = resp_headers;
            return out;
        }
        return (
            StatusCode::BAD_GATEWAY,
            Json(json!({
                "status": "error",
                "error": "upstream_tools_list_failed",
            })),
        )
            .into_response();
    }
    if let Some(ref val) = parsed
        && !is_native_system_tool_call(val)
        && server.upstream_url().is_some()
    {
        if val.get("method").and_then(Value::as_str) == Some("tools/call") {
            let params = val.get("params");
            let tool_name = params
                .and_then(|p| p.get("name"))
                .and_then(Value::as_str)
                .unwrap_or("");
            if let Some(ttl) = read_proxy_cache_ttl(tool_name) {
                let id = val.get("id").cloned().unwrap_or(Value::Null);
                let empty_args = Value::Object(Map::new());
                let args_val = params
                    .and_then(|p| p.get("arguments"))
                    .unwrap_or(&empty_args);
                let mut cache_key = String::with_capacity(tool_name.len() + 64);
                cache_key.push_str(tool_name);
                cache_key.push(':');
                write_canonical_json(args_val, &mut cache_key);
                {
                    let guard = server.read_proxy_cache.lock().await;
                    if let Some((ts, entry_ttl, cached_result)) = guard.get(&cache_key)
                        && ts.elapsed() < *entry_ttl
                    {
                        return jsonrpc_cached_result_response(&id, cached_result);
                    }
                }
                let resp =
                    proxy_http_request(&server, Method::POST, "/mcp", &headers, Body::from(body))
                        .await;
                let status = resp.status();
                let resp_headers = resp.headers().clone();
                if status == StatusCode::OK
                    && let Ok(collected) = resp.into_body().collect().await
                {
                    let bytes = collected.to_bytes();
                    if let Ok(rpc) = serde_json::from_slice::<Value>(&bytes)
                        && rpc.get("error").is_none()
                        && let Some(result_val) = rpc.get("result")
                        && result_val.get("isError").and_then(Value::as_bool) != Some(true)
                        && let Ok(result_json) = serde_json::to_string(result_val)
                    {
                        let mut guard = server.read_proxy_cache.lock().await;
                        if guard.len() >= 256 {
                            guard.retain(|_, (ts, entry_ttl, _)| ts.elapsed() < *entry_ttl);
                        }
                        guard.insert(cache_key, (Instant::now(), ttl, result_json));
                    }
                    let mut out = Response::new(Body::from(bytes));
                    *out.status_mut() = status;
                    *out.headers_mut() = resp_headers;
                    return out;
                }
                return (
                    StatusCode::BAD_GATEWAY,
                    Json(json!({
                        "status": "error",
                        "error": "upstream_read_proxy_failed",
                    })),
                )
                    .into_response();
            }
            let mutating = !is_known_read_only_proxy_tool(tool_name);
            let resp =
                proxy_http_request(&server, Method::POST, "/mcp", &headers, Body::from(body)).await;
            if mutating {
                server.invalidate_read_proxy_cache().await;
            }
            return resp;
        }
        return proxy_http_request(&server, Method::POST, "/mcp", &headers, Body::from(body)).await;
    }

    let req: JsonRpcRequest = match parsed.and_then(|v| serde_json::from_value(v).ok()) {
        Some(r) => r,
        None => {
            if server.upstream_url().is_some() {
                return proxy_http_request(
                    &server,
                    Method::POST,
                    "/mcp",
                    &headers,
                    Body::from(body),
                )
                .await;
            }
            return (
                StatusCode::BAD_REQUEST,
                Json(json!({
                    "jsonrpc": "2.0",
                    "id": null,
                    "error": {
                        "code": -32700,
                        "message": "Parse error"
                    }
                })),
            )
                .into_response();
        }
    };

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
        )
            .into_response(),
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
        )
            .into_response(),
        "tools/call" => {
            let name = req.params.get("name").and_then(Value::as_str).unwrap_or("");
            let arguments = req
                .params
                .get("arguments")
                .cloned()
                .unwrap_or_else(|| json!({}));
            if is_eligible_native_read_call(name, Some(&arguments)) {
                let resolved_project = arguments
                    .get("project_path")
                    .and_then(Value::as_str)
                    .filter(|s| !s.is_empty())
                    .map(PathBuf::from)
                    .or_else(|| server.default_project_path());
                let Some(project_path) = resolved_project else {
                    if server.upstream_url().is_some() {
                        return proxy_http_request(
                            &server,
                            Method::POST,
                            "/mcp",
                            &headers,
                            Body::from(body),
                        )
                        .await;
                    }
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
                    )
                        .into_response();
                };
                let srv = server.clone();
                let tool_name = name.to_owned();
                let tool_args = arguments.clone();
                let has_upstream = server.upstream_url().is_some();
                let res = tokio::task::spawn_blocking(move || -> Option<Value> {
                    let project = match srv.project(&project_path) {
                        Ok(p) => p,
                        Err(e) => return Some(json!({"error": e})),
                    };
                    execute_native_read_tool(&project, &tool_name, &tool_args, has_upstream)
                })
                .await
                .ok()
                .flatten();
                match res {
                    Some(reply_value) => {
                        let is_error = reply_value.get("error").is_some();
                        let text = serde_json::to_string(&reply_value).unwrap_or_default();
                        return (
                            StatusCode::OK,
                            Json(json!({
                                "jsonrpc": "2.0",
                                "id": id,
                                "result": {
                                    "isError": is_error,
                                    "content": [
                                        { "type": "text", "text": text }
                                    ]
                                }
                            })),
                        )
                            .into_response();
                    }
                    None if server.upstream_url().is_some() => {
                        return proxy_http_request(
                            &server,
                            Method::POST,
                            "/mcp",
                            &headers,
                            Body::from(body),
                        )
                        .await;
                    }
                    None => {}
                }
            }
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
                )
                    .into_response();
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
                )
                    .into_response();
            };

            if command == "storage_call" {
                let op = arguments
                    .get("op")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_owned();
                let call_args = arguments.get("args").cloned().unwrap_or_else(|| json!({}));
                let token = arguments
                    .get("token")
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_owned();
                let offset_zero = call_args.get("offset").and_then(Value::as_u64).unwrap_or(0) == 0;
                let limit_zero = call_args.get("limit").and_then(Value::as_u64).unwrap_or(0) == 0;
                if op == "list_all" && offset_zero && limit_zero {
                    let fast = tokio::task::spawn_blocking(move || match server.project(&project_path) {
                        Ok(project) => project.list_all_response_json(&token),
                        Err(e) => Err(Box::new(StorageCallResponse::remote_error(format!(
                            "project load failed: {e}"
                        )))),
                    })
                    .await
                    .unwrap_or_else(|e| {
                        Err(Box::new(StorageCallResponse::remote_error(format!(
                            "worker join error: {e}"
                        ))))
                    });
                    return match fast {
                        Ok(cached) => system_rpc_raw_structured(&id, &cached),
                        Err(err_resp) => system_rpc_response(&id, true, &err_resp),
                    };
                }
                let call_req = StorageCallRequest {
                    project_path,
                    op,
                    args: call_args,
                    token,
                };
                let resp = handle_storage_call_with_state(server, call_req).await;
                let is_error = resp.status != "ok";
                return system_rpc_response(&id, is_error, &resp);
            }

            let srv_for_inval = server.clone();
            let reply_value = match command {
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
                "projection_query" => {
                    let query_args = arguments.get("args").cloned().unwrap_or_else(|| json!({}));
                    let res = tokio::task::spawn_blocking(move || {
                        let project = server.project(&project_path)?;
                        project.projection_query(&query_args)
                    })
                    .await
                    .unwrap_or_else(|e| Err(e.to_string()));
                    match res {
                        Ok(val) => json!({"status": "ok", "value": val}),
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
                "op_query" => {
                    let query_args = arguments.get("args").cloned().unwrap_or_else(|| json!({}));
                    let res = tokio::task::spawn_blocking(move || {
                        let project = server.project(&project_path)?;
                        project.op_query(&query_args)
                    })
                    .await
                    .unwrap_or_else(|e| Err(e.to_string()));
                    match res {
                        Ok(val) => json!({"status": "ok", "value": val}),
                        Err(e) => json!({"status": "error", "message": e}),
                    }
                }
                "op_summarize" => {
                    let query_args = arguments.get("args").cloned().unwrap_or_else(|| json!({}));
                    let res = tokio::task::spawn_blocking(move || {
                        let project = server.project(&project_path)?;
                        project.op_summarize(&query_args)
                    })
                    .await
                    .unwrap_or_else(|e| Err(e.to_string()));
                    match res {
                        Ok(val) => json!({"status": "ok", "value": val}),
                        Err(e) => json!({"status": "error", "message": e}),
                    }
                }
                "append_operations" => {
                    let req_id = arguments
                        .get("request_id")
                        .and_then(Value::as_str)
                        .map(str::to_owned)
                        .unwrap_or_else(|| {
                            let mut nonce = [0u8; 16];
                            let _ = getrandom::fill(&mut nonce);
                            hex_encode(&nonce)
                        });
                    let events: Vec<Value> = arguments
                        .get("events")
                        .and_then(Value::as_array)
                        .cloned()
                        .unwrap_or_default();
                    let res = tokio::task::spawn_blocking(move || {
                        let project = server.project(&project_path)?;
                        project.append_operations(&req_id, events)
                    })
                    .await
                    .unwrap_or_else(|e| Err(e.to_string()));
                    match res {
                        Ok(val) => json!({"status": "ok", "value": val}),
                        Err(e) => json!({"status": "error", "message": e}),
                    }
                }
                "journal_query" => {
                    let query_args = arguments.get("args").cloned().unwrap_or_else(|| json!({}));
                    let res = tokio::task::spawn_blocking(move || {
                        let project = server.project(&project_path)?;
                        project.journal_query(&query_args)
                    })
                    .await
                    .unwrap_or_else(|e| Err(e.to_string()));
                    match res {
                        Ok(val) => json!({"status": "ok", "value": val}),
                        Err(e) => json!({"status": "error", "message": e}),
                    }
                }
                "subject_sequences" => {
                    let query_args = arguments.get("args").cloned().unwrap_or_else(|| json!({}));
                    let res = tokio::task::spawn_blocking(move || {
                        let project = server.project(&project_path)?;
                        project.subject_sequences(&query_args)
                    })
                    .await
                    .unwrap_or_else(|e| Err(e.to_string()));
                    match res {
                        Ok(val) => json!({"status": "ok", "value": val}),
                        Err(e) => json!({"status": "error", "message": e}),
                    }
                }
                "append_journal" => {
                    let event_arg = arguments
                        .get("args")
                        .cloned()
                        .or_else(|| arguments.get("event").cloned())
                        .unwrap_or_else(|| json!({}));
                    let res = tokio::task::spawn_blocking(move || {
                        let project = server.project(&project_path)?;
                        project.append_journal(event_arg)
                    })
                    .await
                    .unwrap_or_else(|e| Err(e.to_string()));
                    match res {
                        Ok(val) => json!({"status": "ok", "value": val}),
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
            if !is_error && matches!(command, "append_operations" | "append_journal") {
                srv_for_inval.invalidate_read_proxy_cache().await;
            }
            system_rpc_response(&id, is_error, &reply_value)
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
        )
            .into_response(),
    }
}

/// Build the Axum router serving `/mcp`, `/health`, and `/capabilities`, plus
/// transparent upstream HTTP/MCP proxy fallback when configured.
///
/// @implements COM-3116
async fn cors_middleware(req: Request, next: axum::middleware::Next) -> Response {
    use axum::http::header::{
        ACCESS_CONTROL_ALLOW_CREDENTIALS, ACCESS_CONTROL_ALLOW_HEADERS,
        ACCESS_CONTROL_ALLOW_METHODS, ACCESS_CONTROL_ALLOW_ORIGIN, HeaderValue,
    };

    if req.method() == Method::OPTIONS {
        return (
            StatusCode::NO_CONTENT,
            [
                (ACCESS_CONTROL_ALLOW_ORIGIN, HeaderValue::from_static("*")),
                (
                    ACCESS_CONTROL_ALLOW_METHODS,
                    HeaderValue::from_static("GET, POST, PUT, PATCH, DELETE, OPTIONS"),
                ),
                (
                    ACCESS_CONTROL_ALLOW_HEADERS,
                    HeaderValue::from_static(
                        "Content-Type, Authorization, Accept, X-Project-Key, X-Project-Path, X-Agent-Role, X-Run-Id, X-Task-Id, X-Code-Dir, X-Client-Kind, X-Client-Screen, X-Connection-Id, X-Request-Id, X-Receiver-Token, X-Trace-Schema-Version",
                    ),
                ),
                (
                    ACCESS_CONTROL_ALLOW_CREDENTIALS,
                    HeaderValue::from_static("true"),
                ),
            ],
        )
            .into_response();
    }

    let mut resp = next.run(req).await;
    if !resp.headers().contains_key(&ACCESS_CONTROL_ALLOW_ORIGIN) {
        resp.headers_mut()
            .insert(ACCESS_CONTROL_ALLOW_ORIGIN, HeaderValue::from_static("*"));
    }
    resp
}

fn extract_bearer_or_header_token(headers: &HeaderMap) -> Option<String> {
    if let Some(auth) = headers.get("authorization").and_then(|v| v.to_str().ok()) {
        let trimmed = auth.trim();
        if trimmed.len() > 7 && trimmed[..7].eq_ignore_ascii_case("bearer ") {
            let tok = trimmed[7..].trim();
            if !tok.is_empty() {
                return Some(tok.to_owned());
            }
        }
    }
    headers
        .get("x-receiver-token")
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
}

fn ingest_error_response(status: StatusCode, message: impl Into<String>) -> Response {
    (
        status,
        Json(json!({
            "status": "error",
            "error": message.into(),
        })),
    )
        .into_response()
}

/// Core implementation of the language-agnostic HTTP runtime trace ingest endpoint.
///
/// Accepts JSON envelope (`{"events": [...]}` or `{"operations": [...]}`), single JSON
/// event object, JSON array of events, or NDJSON, authenticates against the project's
/// receiver or storage token, and persists canonical operation events idempotently into
/// `<runtime>/tracestorage/events.sqlite`.
///
/// @implements COM-3160
/// @implements COM-3160.ingest_runtime_traces
async fn ingest_runtime_traces_with_headers(
    state: Arc<ServerState>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    if body.len() > tracestorage::receiver_transport::MAX_FRAME {
        return ingest_error_response(
            StatusCode::PAYLOAD_TOO_LARGE,
            "trace ingest payload exceeds 8MiB",
        );
    }

    let batch = match tracestorage::receiver_transport::parse_trace_ingest_payload(&body) {
        Ok(b) => b,
        Err(e) => return ingest_error_response(StatusCode::BAD_REQUEST, e),
    };

    if let Some(raw_header_ver) = headers
        .get("x-trace-schema-version")
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        let parsed_val: Value = match raw_header_ver.parse::<u64>() {
            Ok(n) => Value::from(n),
            Err(_) => Value::String(raw_header_ver.to_owned()),
        };
        match tracestorage::receiver_transport::validate_trace_ingest_schema_version(Some(
            &parsed_val,
        )) {
            Ok(header_ver) if header_ver != batch.schema_version => {
                return ingest_error_response(
                    StatusCode::BAD_REQUEST,
                    format!(
                        "trace ingest schema_version mismatch: header {header_ver} != payload {}",
                        batch.schema_version
                    ),
                );
            }
            Ok(_) => {}
            Err(e) => return ingest_error_response(StatusCode::BAD_REQUEST, e),
        }
    }

    if batch.events.is_empty()
        || batch.events.len() > tracestorage::receiver_transport::MAX_BATCH_EVENTS
    {
        return ingest_error_response(
            StatusCode::BAD_REQUEST,
            format!(
                "operation request needs a stable ID and 1..{} events",
                tracestorage::receiver_transport::MAX_BATCH_EVENTS
            ),
        );
    }

    let header_project = headers
        .get("x-project-path")
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(PathBuf::from);
    let project_path = header_project
        .or_else(|| batch.project_path.as_deref().map(PathBuf::from))
        .or_else(|| state.default_project_path());
    let Some(project_path) = project_path else {
        return ingest_error_response(
            StatusCode::BAD_REQUEST,
            "project_path is required when server has no default project",
        );
    };

    let provided_token = extract_bearer_or_header_token(&headers).or(batch.token);
    let Some(provided_token) = provided_token else {
        return ingest_error_response(
            StatusCode::UNAUTHORIZED,
            "trace ingest authentication refused",
        );
    };

    let request_id = headers
        .get("x-request-id")
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .or(batch.request_id)
        .unwrap_or_else(|| {
            let mut nonce = [0u8; 16];
            let _ = getrandom::fill(&mut nonce);
            hex_encode(&nonce)
        });
    if request_id.is_empty() || request_id.len() > 128 {
        return ingest_error_response(
            StatusCode::BAD_REQUEST,
            "request_id must be 1..=128 UTF-8 bytes",
        );
    }

    let server_for_blocking = state.clone();
    let req_id_for_blocking = request_id.clone();
    let events = batch.events;
    let outcome = tokio::task::spawn_blocking(move || {
        let project = server_for_blocking
            .project(&project_path)
            .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e))?;
        let receiver_ok = project
            .receiver_token()
            .is_some_and(|tok| constant_time_eq(&provided_token, &tok));
        let storage_ok = ensure_token(&project.root)
            .map(|tok| constant_time_eq(&provided_token, &tok))
            .unwrap_or(false)
            || constant_time_eq(&provided_token, &project.token);
        if !receiver_ok && !storage_ok {
            return Err((
                StatusCode::UNAUTHORIZED,
                "trace ingest authentication refused".to_owned(),
            ));
        }
        project
            .append_operations(&req_id_for_blocking, events)
            .map_err(|e| {
                let status = if e.contains("different operation events") {
                    StatusCode::CONFLICT
                } else if e.contains("operation ")
                    || e.contains("op event ")
                    || e.contains("event kind")
                    || e.contains("kind ")
                    || e.contains("known model leaf")
                    || e.contains("1..256")
                {
                    StatusCode::BAD_REQUEST
                } else {
                    StatusCode::INTERNAL_SERVER_ERROR
                };
                (status, e)
            })
    })
    .await
    .unwrap_or_else(|e| Err((StatusCode::INTERNAL_SERVER_ERROR, e.to_string())));

    match outcome {
        Ok(persisted) => {
            state.invalidate_read_proxy_cache().await;
            let accepted = persisted.len();
            (
                StatusCode::OK,
                Json(json!({
                    "status": "ok",
                    "schema_version": batch.schema_version,
                    "request_id": request_id,
                    "accepted": accepted,
                    "events": persisted,
                })),
            )
                .into_response()
        }
        Err((status, message)) => ingest_error_response(status, message),
    }
}

/// Serve the machine-readable versioned local trace-ingest contract descriptor.
///
/// @implements COM-3160
async fn trace_ingest_contract_handler() -> Response {
    Json(tracestorage::receiver_transport::trace_ingest_contract()).into_response()
}

/// Language-agnostic HTTP runtime trace ingest handler (`POST /api/traces/ingest` and
/// `POST /api/traces`).
///
/// @implements COM-3160
/// @implements COM-3160.ingest_runtime_traces
pub async fn ingest_runtime_traces(State(state): State<Arc<ServerState>>, body: Bytes) -> Response {
    ingest_runtime_traces_with_headers(state, HeaderMap::new(), body).await
}

async fn ingest_runtime_traces_route(
    State(state): State<Arc<ServerState>>,
    headers: HeaderMap,
    body: Bytes,
) -> Response {
    ingest_runtime_traces_with_headers(state, headers, body).await
}

#[derive(Debug, Default, Deserialize)]
struct TraceLevelsQuery {
    element: Option<String>,
    host: Option<String>,
    project: Option<String>,
    project_path: Option<String>,
}

fn trace_level_rank(level: &str) -> u8 {
    match level {
        "error" => 0,
        "warn" => 1,
        "info" => 2,
        "debug" => 3,
        "trace" => 4,
        _ => 0,
    }
}

/// Serve active per-element runtime trace level overrides from `observation_config`
/// so thin language SDKs can sync live `set_trace` levels without direct database access.
///
/// @implements COM-3193
async fn serve_sdk_trace_levels(
    State(state): State<Arc<ServerState>>,
    headers: HeaderMap,
    Query(query): Query<TraceLevelsQuery>,
) -> Response {
    let header_project = headers
        .get("x-project-path")
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(PathBuf::from);
    let query_project = query
        .project_path
        .as_deref()
        .or(query.project.as_deref())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(PathBuf::from);
    let Some(project_path) = header_project
        .or(query_project)
        .or_else(|| state.default_project_path())
    else {
        return ingest_error_response(
            StatusCode::BAD_REQUEST,
            "project_path is required when server has no default project",
        );
    };

    let Some(provided_token) = extract_bearer_or_header_token(&headers) else {
        return ingest_error_response(
            StatusCode::UNAUTHORIZED,
            "trace levels authentication refused",
        );
    };

    let element = query
        .element
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned);
    let host = query
        .host
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned);

    let outcome = tokio::task::spawn_blocking(move || {
        let project = state
            .project(&project_path)
            .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e))?;
        let receiver_ok = project
            .receiver_token()
            .is_some_and(|tok| constant_time_eq(&provided_token, &tok));
        let storage_ok = ensure_token(&project.root)
            .map(|tok| constant_time_eq(&provided_token, &tok))
            .unwrap_or(false)
            || constant_time_eq(&provided_token, &project.token);
        if !receiver_ok && !storage_ok {
            return Err((
                StatusCode::UNAUTHORIZED,
                "trace levels authentication refused".to_owned(),
            ));
        }
        project
            .trace_settings(element.as_deref(), host.as_deref())
            .map_err(|e| (StatusCode::INTERNAL_SERVER_ERROR, e))
    })
    .await
    .unwrap_or_else(|e| Err((StatusCode::INTERNAL_SERVER_ERROR, e.to_string())));

    match outcome {
        Ok(overrides_val) => {
            let mut levels = Map::new();
            if let Some(items) = overrides_val.as_array() {
                for item in items {
                    let Some(el) = item.get("element").and_then(Value::as_str) else {
                        continue;
                    };
                    let Some(lvl) = item.get("level").and_then(Value::as_str) else {
                        continue;
                    };
                    let replace = levels
                        .get(el)
                        .and_then(Value::as_str)
                        .is_none_or(|prev| trace_level_rank(lvl) > trace_level_rank(prev));
                    if replace {
                        levels.insert(el.to_owned(), Value::String(lvl.to_owned()));
                    }
                }
            }
            (
                StatusCode::OK,
                Json(json!({
                    "status": "ok",
                    "levels": levels,
                    "overrides": overrides_val,
                })),
            )
                .into_response()
        }
        Err((status, message)) => ingest_error_response(status, message),
    }
}

pub fn build_router(state: Arc<ServerState>) -> Router {
    Router::new()
        .route("/mcp", post(mcp_handler).get(proxy_fallback_handler))
        .route("/health", get(health_handler))
        .route("/capabilities", get(capabilities_handler))
        .route(
            tracestorage::receiver_transport::HTTP_INGEST_CONTRACT_PATH,
            get(trace_ingest_contract_handler),
        )
        .route(
            tracestorage::receiver_transport::HTTP_INGEST_PATH,
            get(trace_ingest_contract_handler).post(ingest_runtime_traces_route),
        )
        .route(
            tracestorage::receiver_transport::HTTP_INGEST_SHORT_PATH,
            post(ingest_runtime_traces_route),
        )
        .route("/api/traces/levels", get(serve_sdk_trace_levels))
        .fallback(proxy_fallback_handler)
        .layer(axum::middleware::from_fn(cors_middleware))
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
        if let Ok(project) = state.project(&default_project) {
            let ingest_url = format!(
                "http://127.0.0.1:{}{}",
                local_addr.port(),
                tracestorage::receiver_transport::HTTP_INGEST_PATH
            );
            let _ = project.publish_http_ingest_url(&ingest_url);
        }
        let _ = write_mcp_http_record(&default_project, local_addr.port());
    }
    let app = build_router(state);
    let (tx, rx) = tokio::sync::oneshot::channel::<()>();
    let server_fut = std::future::IntoFuture::into_future(
        axum::serve(listener, app).with_graceful_shutdown(async move {
            let _ = rx.await;
        }),
    );
    tokio::pin!(server_fut);
    tokio::select! {
        res = &mut server_fut => res.map_err(|e| e.to_string()),
        _ = shutdown_signal() => {
            let _ = tx.send(());
            match tokio::time::timeout(Duration::from_secs(2), server_fut).await {
                Ok(res) => res.map_err(|e| e.to_string()),
                Err(_) => Ok(()),
            }
        }
    }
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

    #[tokio::test]
    async fn proxy_fallback_preserves_native_system_fast_path_and_forwards_upstream() {
        use std::sync::atomic::AtomicUsize;

        let upstream_calls = Arc::new(AtomicUsize::new(0));
        let upstream_calls_mcp = upstream_calls.clone();

        let upstream_app = Router::new()
            .route(
                "/capabilities",
                get(|| async {
                    Json(json!({
                        "core": {"version": "py"},
                        "plugins": ["cycle"],
                        "project": {"path": "/tmp/p", "key": "p"}
                    }))
                }),
            )
            .route(
                "/mcp",
                post(move |Json(req): Json<JsonRpcRequest>| {
                    let count = upstream_calls_mcp.clone();
                    async move {
                        count.fetch_add(1, Ordering::SeqCst);
                        Json(json!({
                            "jsonrpc": "2.0",
                            "id": req.id,
                            "result": {"proxied": true, "method": req.method}
                        }))
                    }
                }),
            )
            .route("/api/ping", get(|| async { "pong" }));

        let upstream_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let upstream_addr = upstream_listener.local_addr().unwrap();
        let upstream_task = tokio::spawn(async move {
            let _ = axum::serve(upstream_listener, upstream_app).await;
        });

        let root = temp_project("proxy");
        let server = Arc::new(ServerState::new_with_upstream(
            Some(root.clone()),
            Some(format!("http://{upstream_addr}")),
        ));
        let _ = server.project(&root).unwrap();

        let se_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let se_addr = se_listener.local_addr().unwrap();
        let se_app = build_router(server);
        let se_task = tokio::spawn(async move {
            let _ = axum::serve(se_listener, se_app).await;
        });

        let client: HttpProxyClient = Client::builder(TokioExecutor::new()).build_http();

        // 1. GET /health
        let req = axum::http::Request::builder()
            .method(Method::GET)
            .uri(format!("http://{se_addr}/health"))
            .body(Body::empty())
            .unwrap();
        let resp = client.request(req).await.unwrap();
        assert_eq!(resp.status(), StatusCode::OK);
        let body = resp.into_body().collect().await.unwrap().to_bytes();
        let health: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(health["server"], "se-server");

        // 2. GET /capabilities merges upstream plugins/project and tags backend=se-server
        let req = axum::http::Request::builder()
            .method(Method::GET)
            .uri(format!("http://{se_addr}/capabilities"))
            .body(Body::empty())
            .unwrap();
        let resp = client.request(req).await.unwrap();
        assert_eq!(resp.status(), StatusCode::OK);
        let body = resp.into_body().collect().await.unwrap().to_bytes();
        let caps: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(caps["plugins"], json!(["cycle"]));
        assert_eq!(caps["core"]["backend"], "se-server");

        // 3. POST /mcp spec_editor_system journal_head runs natively (upstream counter stays 0)
        let req = axum::http::Request::builder()
            .method(Method::POST)
            .uri(format!("http://{se_addr}/mcp"))
            .header("content-type", "application/json")
            .body(Body::from(
                json!({
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "spec_editor_system",
                        "arguments": {"command": "journal_head"}
                    }
                })
                .to_string(),
            ))
            .unwrap();
        let resp = client.request(req).await.unwrap();
        assert_eq!(resp.status(), StatusCode::OK);
        let body = resp.into_body().collect().await.unwrap().to_bytes();
        let sys_reply: Value = serde_json::from_slice(&body).unwrap();
        assert_eq!(sys_reply["result"]["structuredContent"]["status"], "ok");
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 0);

        // 4. POST /mcp tools/list and delivery_status proxy to upstream (counter becomes 2)
        for payload in [
            json!({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json!({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {"name": "delivery_status", "arguments": {}}
            }),
        ] {
            let req = axum::http::Request::builder()
                .method(Method::POST)
                .uri(format!("http://{se_addr}/mcp"))
                .header("content-type", "application/json")
                .body(Body::from(payload.to_string()))
                .unwrap();
            let resp = client.request(req).await.unwrap();
            assert_eq!(resp.status(), StatusCode::OK);
            let body = resp.into_body().collect().await.unwrap().to_bytes();
            let v: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(v["result"]["proxied"], true);
        }
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 2);

        // 5. Fallback GET /api/ping -> pong
        let req = axum::http::Request::builder()
            .method(Method::GET)
            .uri(format!("http://{se_addr}/api/ping"))
            .body(Body::empty())
            .unwrap();
        let resp = client.request(req).await.unwrap();
        assert_eq!(resp.status(), StatusCode::OK);
        let body = resp.into_body().collect().await.unwrap().to_bytes();
        assert_eq!(&body[..], b"pong");

        se_task.abort();
        upstream_task.abort();
        let _ = fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn native_mcp_read_tools_bypass_upstream() {
        use std::sync::atomic::AtomicUsize;

        let upstream_calls = Arc::new(AtomicUsize::new(0));
        let upstream_calls_mcp = upstream_calls.clone();

        let upstream_app = Router::new().route(
            "/mcp",
            post(move |Json(req): Json<JsonRpcRequest>| {
                let count = upstream_calls_mcp.clone();
                async move {
                    count.fetch_add(1, Ordering::SeqCst);
                    Json(json!({
                        "jsonrpc": "2.0",
                        "id": req.id,
                        "result": {"proxied": true}
                    }))
                }
            }),
        );

        let upstream_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let upstream_addr = upstream_listener.local_addr().unwrap();
        let upstream_task = tokio::spawn(async move {
            let _ = axum::serve(upstream_listener, upstream_app).await;
        });

        let root = temp_project("read-tools");
        fs::write(
            root.join("methodology.yaml"),
            "common_attributes:\n  - name: owner\naspects: []\n",
        )
        .unwrap();
        let server = Arc::new(ServerState::new_with_upstream(
            Some(root.clone()),
            Some(format!("http://{upstream_addr}")),
        ));
        let project = server.project(&root).unwrap();
        let token = project.token.clone();

        for (id, aspect, el_type, title, body) in [
            (
                "MOD-001",
                "modules",
                "module",
                "Native Server Module",
                "handles se-server HTTP",
            ),
            (
                "COM-001",
                "components",
                "component",
                "Router Component",
                "dispatches reads",
            ),
        ] {
            let resp = handle_storage_call_with_state(
                server.clone(),
                StorageCallRequest {
                    project_path: root.clone(),
                    op: "write_element".into(),
                    args: json!({
                        "element": {
                            "id": id,
                            "aspect": aspect,
                            "element_type": el_type,
                            "title": title,
                            "status": "draft",
                            "attributes": {"owner": "rust"},
                            "content": body
                        },
                        "intent": "create"
                    }),
                    token: token.clone(),
                },
            )
            .await;
            assert_eq!(resp.status, "ok");
        }

        let se_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let se_addr = se_listener.local_addr().unwrap();
        let se_task = tokio::spawn(async move {
            let _ = axum::serve(se_listener, build_router(server)).await;
        });

        let client: HttpProxyClient = Client::builder(TokioExecutor::new()).build_http();
        let call = |id: u64, name: &str, args: Value| {
            let cli = client.clone();
            let tool_name = name.to_owned();
            async move {
                let req = axum::http::Request::builder()
                    .method(Method::POST)
                    .uri(format!("http://{se_addr}/mcp"))
                    .header("content-type", "application/json")
                    .body(Body::from(
                        json!({
                            "jsonrpc": "2.0",
                            "id": id,
                            "method": "tools/call",
                            "params": {"name": tool_name, "arguments": args}
                        })
                        .to_string(),
                    ))
                    .unwrap();
                let resp = cli.request(req).await.unwrap();
                assert_eq!(resp.status(), StatusCode::OK);
                let bytes = resp.into_body().collect().await.unwrap().to_bytes();
                let rpc: Value = serde_json::from_slice(&bytes).unwrap();
                assert_eq!(rpc["result"]["isError"], false);
                let text = rpc["result"]["content"][0]["text"].as_str().unwrap();
                serde_json::from_str::<Value>(text).unwrap()
            }
        };

        let re = call(1, "read_element", json!({"element_id": "MOD-001"})).await;
        assert_eq!(re["id"], "MOD-001");
        assert_eq!(re["attributes"]["owner"], "rust");

        let la = call(
            2,
            "list_aspect",
            json!({"aspect_name": "modules", "limit": 5}),
        )
        .await;
        assert_eq!(la["aspect"], "modules");
        assert_eq!(la["total"], 1);
        assert_eq!(la["elements"][0]["id"], "MOD-001");

        let ea = call(3, "element_attributes", json!({"element_ids": ["MOD-001"]})).await;
        assert_eq!(ea["attributes"]["MOD-001"]["owner"], "rust");

        let se = call(
            4,
            "search_elements",
            json!({"query": "se-server", "limit": 5}),
        )
        .await;
        assert_eq!(se["found"], 1);
        assert_eq!(se["elements"][0]["id"], "MOD-001");

        assert_eq!(upstream_calls.load(Ordering::SeqCst), 0);

        se_task.abort();
        upstream_task.abort();
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn render_element_markdown_serializes_numbers_without_arbitrary_precision_wrapper() {
        let val = json!({
            "aspect": "implementation",
            "element_type": "host",
            "id": "HOST-control",
            "title": "Control host",
            "status": "approved",
            "provenance": {"confidence": 0.9},
            "attributes": {
                "keep_revisions": 3,
                "mcp_port": 8088,
                "samples": [1, 2.5]
            },
            "content": "Body"
        });
        let md = render_element_markdown(val.as_object().unwrap()).unwrap();
        assert!(!md.contains("$serde_json::private::Number"), "got:\n{md}");
        assert!(md.contains("keep_revisions: 3"), "got:\n{md}");
        assert!(md.contains("mcp_port: 8088"), "got:\n{md}");
        assert!(md.contains("confidence: 0.9"), "got:\n{md}");
        assert!(md.contains("- 1\n") && md.contains("- 2.5\n"), "got:\n{md}");
    }

    #[tokio::test]
    async fn spec_editor_system_list_all_caches_and_omits_duplicate_content_text() {
        let root = std::env::temp_dir().join(format!(
            "se-server-list-all-cache-test-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(root.join("aspects/modules")).unwrap();
        fs::write(root.join("project.yaml"), "key: se_test\n").unwrap();
        fs::write(
            root.join("methodology.yaml"),
            "name: test\nversion: \"1.0\"\naspects: []\n",
        )
        .unwrap();
        let server = Arc::new(ServerState::new(Some(root.clone())));
        let token = server.project(&root).unwrap().token.clone();

        let se_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let se_addr = se_listener.local_addr().unwrap();
        let se_task = tokio::spawn(async move {
            let _ = axum::serve(se_listener, build_router(server)).await;
        });

        let client: HttpProxyClient = Client::builder(TokioExecutor::new()).build_http();
        let sys_call = |id: u64, op: &str, args: Value| {
            let cli = client.clone();
            let op_s = op.to_owned();
            let tok = token.clone();
            async move {
                let req = axum::http::Request::builder()
                    .method(Method::POST)
                    .uri(format!("http://{se_addr}/mcp"))
                    .header("content-type", "application/json")
                    .body(Body::from(
                        json!({
                            "jsonrpc": "2.0",
                            "id": id,
                            "method": "tools/call",
                            "params": {
                                "name": "spec_editor_system",
                                "arguments": {
                                    "command": "storage_call",
                                    "op": op_s,
                                    "args": args,
                                    "token": tok,
                                }
                            }
                        })
                        .to_string(),
                    ))
                    .unwrap();
                let resp = cli.request(req).await.unwrap();
                assert_eq!(resp.status(), StatusCode::OK);
                let bytes = resp.into_body().collect().await.unwrap().to_bytes();
                serde_json::from_slice::<Value>(&bytes).unwrap()
            }
        };

        let r1 = sys_call(1, "list_all", json!({})).await;
        assert_eq!(r1["result"]["isError"], false);
        assert_eq!(r1["result"]["structuredContent"]["status"], "ok");
        assert_eq!(r1["result"]["content"], json!([]));
        assert_eq!(r1["result"]["structuredContent"]["value"], json!([]));

        let w = sys_call(
            2,
            "write_element",
            json!({
                "element": {
                    "id": "MOD-001",
                    "aspect": "modules",
                    "element_type": "module",
                    "title": "Cached module",
                    "status": "draft",
                    "content": "Body"
                },
                "intent": "create"
            }),
        )
        .await;
        assert_eq!(w["result"]["structuredContent"]["status"], "ok");

        let r2 = sys_call(3, "list_all", json!({})).await;
        assert_eq!(r2["result"]["content"], json!([]));
        let items = r2["result"]["structuredContent"]["value"]
            .as_array()
            .unwrap();
        assert_eq!(items.len(), 1);
        assert_eq!(items[0]["id"], "MOD-001");

        // Repeat call hits cache with identical payload.
        let r3 = sys_call(4, "list_all", json!({})).await;
        assert_eq!(
            r3["result"]["structuredContent"]["value"],
            r2["result"]["structuredContent"]["value"]
        );

        se_task.abort();
        let _ = fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn cached_tools_list_and_native_list_all_elements() {
        use std::sync::atomic::{AtomicUsize, Ordering};
        assert_eq!(sha1_hex12("abc"), "a9993e364706");

        let root = std::env::temp_dir().join(format!(
            "se-server-tools-list-cache-test-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(root.join("aspects/modules")).unwrap();
        fs::write(root.join("project.yaml"), "key: se_test\n").unwrap();
        fs::write(
            root.join("methodology.yaml"),
            "name: test\nversion: \"1.0\"\naspects: []\n",
        )
        .unwrap();

        let upstream_calls = Arc::new(AtomicUsize::new(0));
        let calls_ref = upstream_calls.clone();
        let upstream_app = Router::new().route(
            "/mcp",
            post(move |_headers: HeaderMap, _body: Bytes| {
                let c = calls_ref.clone();
                async move {
                    c.fetch_add(1, Ordering::SeqCst);
                    Json(json!({
                        "jsonrpc": "2.0",
                        "id": 1,
                        "result": {"tools": [{"name": "read_element"}, {"name": "list_all_elements"}]}
                    }))
                }
            }),
        );
        let up_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let up_addr = up_listener.local_addr().unwrap();
        let up_task = tokio::spawn(async move {
            let _ = axum::serve(up_listener, upstream_app).await;
        });

        let server = Arc::new(ServerState::new_with_upstream(
            Some(root.clone()),
            Some(format!("http://{up_addr}")),
        ));
        let token = server.project(&root).unwrap().token.clone();
        let resp = handle_storage_call_with_state(
            server.clone(),
            StorageCallRequest {
                project_path: root.clone(),
                op: "write_element".into(),
                args: json!({
                    "element": {
                        "id": "MOD-001",
                        "aspect": "modules",
                        "element_type": "module",
                        "title": "Native list_all_elements test",
                        "status": "draft",
                        "content": "Body"
                    },
                    "intent": "create"
                }),
                token,
            },
        )
        .await;
        assert_eq!(resp.status, "ok");

        let se_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let se_addr = se_listener.local_addr().unwrap();
        let se_task = tokio::spawn(async move {
            let _ = axum::serve(se_listener, build_router(server)).await;
        });

        let client: HttpProxyClient = Client::builder(TokioExecutor::new()).build_http();
        let rpc_post = |body_val: Value| {
            let cli = client.clone();
            async move {
                let req = axum::http::Request::builder()
                    .method(Method::POST)
                    .uri(format!("http://{se_addr}/mcp"))
                    .header("content-type", "application/json")
                    .body(Body::from(body_val.to_string()))
                    .unwrap();
                let r = cli.request(req).await.unwrap();
                assert_eq!(r.status(), StatusCode::OK);
                let b = r.into_body().collect().await.unwrap().to_bytes();
                serde_json::from_slice::<Value>(&b).unwrap()
            }
        };

        // 1. Cold tools/list hits upstream once; second tools/list hits cache with new id.
        let t1 =
            rpc_post(json!({"jsonrpc": "2.0", "id": 10, "method": "tools/list", "params": {}}))
                .await;
        assert_eq!(t1["result"]["tools"].as_array().unwrap().len(), 2);
        let t2 =
            rpc_post(json!({"jsonrpc": "2.0", "id": 99, "method": "tools/list", "params": {}}))
                .await;
        assert_eq!(t2["id"], 99);
        assert_eq!(t2["result"]["tools"].as_array().unwrap().len(), 2);
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 1);

        // 2. Native list_all_elements (default and tree) bypasses upstream.
        let la_full = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {"name": "list_all_elements", "arguments": {}}
        }))
        .await;
        let full_val: Value =
            serde_json::from_str(la_full["result"]["content"][0]["text"].as_str().unwrap())
                .unwrap();
        assert_eq!(full_val["total"], 1);
        assert_eq!(full_val["unlinked_count"], 1);
        assert_eq!(full_val["suspect_count"], 0);
        assert_eq!(full_val["elements"][0]["id"], "MOD-001");
        assert_eq!(full_val["elements"][0]["is_unlinked"], true);

        let la_tree = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 12,
            "method": "tools/call",
            "params": {"name": "list_all_elements", "arguments": {"project_path": root.to_string_lossy(), "fields": "tree", "limit": 5}}
        }))
        .await;
        let tree_val: Value =
            serde_json::from_str(la_tree["result"]["content"][0]["text"].as_str().unwrap())
                .unwrap();
        assert_eq!(tree_val["total"], 1);
        assert_eq!(tree_val["elements"][0]["id"], "MOD-001");
        assert_eq!(tree_val["elements"][0]["is_unlinked"], true);
        assert!(
            tree_val["elements"][0]
                .get("has_suspect_relationships")
                .is_none()
        );
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 1);

        // Repeat cached tree call & read_element with project_path must still bypass upstream.
        let la_tree2 = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 13,
            "method": "tools/call",
            "params": {"name": "list_all_elements", "arguments": {"project_path": root.to_string_lossy(), "fields": "tree", "limit": 5}}
        }))
        .await;
        let tree_val2: Value =
            serde_json::from_str(la_tree2["result"]["content"][0]["text"].as_str().unwrap())
                .unwrap();
        assert_eq!(tree_val2, tree_val);

        let re_with_proj = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 14,
            "method": "tools/call",
            "params": {"name": "read_element", "arguments": {"project_path": root.to_string_lossy(), "element_id": "MOD-001"}}
        }))
        .await;
        let re_val: Value = serde_json::from_str(
            re_with_proj["result"]["content"][0]["text"]
                .as_str()
                .unwrap(),
        )
        .unwrap();
        assert_eq!(re_val["id"], "MOD-001");
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 1);

        // 3. CORS preflight (OPTIONS /mcp) + normal responses include Access-Control-Allow-Origin: *
        let opt_req = axum::http::Request::builder()
            .method(Method::OPTIONS)
            .uri(format!("http://{se_addr}/mcp"))
            .header("origin", "http://127.0.0.1:3080")
            .header("access-control-request-method", "POST")
            .header(
                "access-control-request-headers",
                "content-type, x-project-key",
            )
            .body(Body::empty())
            .unwrap();
        let opt_resp = client.request(opt_req).await.unwrap();
        assert_eq!(opt_resp.status(), StatusCode::NO_CONTENT);
        assert_eq!(
            opt_resp
                .headers()
                .get("access-control-allow-origin")
                .and_then(|v| v.to_str().ok()),
            Some("*")
        );
        assert!(
            opt_resp
                .headers()
                .get("access-control-allow-headers")
                .and_then(|v| v.to_str().ok())
                .is_some_and(|h| h.contains("X-Project-Key"))
        );

        let health_req = axum::http::Request::builder()
            .method(Method::GET)
            .uri(format!("http://{se_addr}/health"))
            .body(Body::empty())
            .unwrap();
        let health_resp = client.request(health_req).await.unwrap();
        assert_eq!(health_resp.status(), StatusCode::OK);
        assert_eq!(
            health_resp
                .headers()
                .get("access-control-allow-origin")
                .and_then(|v| v.to_str().ok()),
            Some("*")
        );

        // 4. Native default summary cache + get_project_info + op_summarize + subject_sequences
        let summary_1 = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {"name": "list_all_elements", "arguments": {"project_path": root.to_string_lossy()}}
        }))
        .await;
        let summary_val1: Value =
            serde_json::from_str(summary_1["result"]["content"][0]["text"].as_str().unwrap())
                .unwrap();
        assert_eq!(summary_val1["total"], 1);
        assert_eq!(summary_val1["elements"][0]["id"], "MOD-001");

        let summary_2 = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": {"name": "list_all_elements", "arguments": {}}
        }))
        .await;
        let summary_val2: Value =
            serde_json::from_str(summary_2["result"]["content"][0]["text"].as_str().unwrap())
                .unwrap();
        assert_eq!(summary_val2, summary_val1);

        let info_resp = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 22,
            "method": "tools/call",
            "params": {"name": "get_project_info", "arguments": {"project_path": root.to_string_lossy()}}
        }))
        .await;
        let info_val: Value =
            serde_json::from_str(info_resp["result"]["content"][0]["text"].as_str().unwrap())
                .unwrap();
        assert_eq!(info_val["element_count"], 1);
        assert_eq!(info_val["status_breakdown"]["draft"], 1);
        assert_eq!(info_val["methodology"], "test");

        let op_sum = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 23,
            "method": "tools/call",
            "params": {
                "name": "spec_editor_system",
                "arguments": {
                    "command": "op_summarize",
                    "project_path": root.to_string_lossy(),
                    "args": {"bin_seconds": 3600}
                }
            }
        }))
        .await;
        assert_eq!(op_sum["result"]["isError"], false);
        assert_eq!(op_sum["result"]["structuredContent"]["status"], "ok");
        assert!(
            op_sum["result"]["structuredContent"]["value"]["event_count"]
                .as_i64()
                .is_some()
        );

        let subj_seqs = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 24,
            "method": "tools/call",
            "params": {
                "name": "spec_editor_system",
                "arguments": {
                    "command": "subject_sequences",
                    "project_path": root.to_string_lossy(),
                    "args": {"elements": ["MOD-001"]}
                }
            }
        }))
        .await;
        assert_eq!(subj_seqs["result"]["isError"], false);
        assert_eq!(subj_seqs["result"]["structuredContent"]["status"], "ok");
        assert!(subj_seqs["result"]["structuredContent"]["value"].is_array());

        let app_ev = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 25,
            "method": "tools/call",
            "params": {
                "name": "spec_editor_system",
                "arguments": {
                    "command": "append_journal",
                    "project_path": root.to_string_lossy(),
                    "args": {
                        "ts": Utc::now().to_rfc3339(),
                        "kind": "loop/heartbeat",
                        "elements": ["COM-941"],
                        "payload": {"pid": 4242}
                    }
                }
            }
        }))
        .await;
        assert_eq!(app_ev["result"]["isError"], false);
        assert_eq!(app_ev["result"]["structuredContent"]["status"], "ok");
        assert_eq!(
            app_ev["result"]["structuredContent"]["value"]["kind"],
            "loop/heartbeat"
        );
        // None of list_all_elements summary, get_project_info, op_summarize, subject_sequences, append_journal hit upstream.
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 1);

        se_task.abort();
        up_task.abort();
        let _ = fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn native_journal_query_element_filter_bounded() {
        let root = temp_project("native-journal-query-bounded");
        let server = Arc::new(ServerState::new(Some(root.clone())));
        let project = server.project(&root).unwrap();

        // Seed 1,200 events touching COM-10 (alternating loop/heartbeat and agent/task)
        // plus 600 agent/task events on COM-OTHER so >3 sequence chunks exist.
        let mut batch = Vec::with_capacity(1800);
        for idx in 1..=1200 {
            let kind = if idx % 2 == 0 {
                "agent/task"
            } else {
                "loop/heartbeat"
            };
            batch.push(Append {
                owner: None,
                event: json!({
                    "ts": format!("2026-12-20T00:{:02}:{:02}.{:03}Z", (idx / 60) % 60, idx % 60, idx % 1000),
                    "kind": kind,
                    "elements": ["COM-10"],
                    "payload": {"task_id": format!("T-{idx}"), "status": "done"},
                }),
                request_id: None,
            });
        }
        for idx in 1..=600 {
            batch.push(Append {
                owner: None,
                event: json!({
                    "ts": format!("2026-12-20T02:{:02}:{:02}.{:03}Z", (idx / 60) % 60, idx % 60, idx % 1000),
                    "kind": "agent/task",
                    "elements": ["COM-OTHER"],
                    "payload": {"task_id": format!("OTHER-{idx}"), "status": "done"},
                }),
                request_id: None,
            });
        }
        for chunk in batch.chunks(256) {
            project.journal_writer.append_batch(chunk.to_vec()).unwrap();
        }

        let se_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let se_addr = se_listener.local_addr().unwrap();
        let se_state = server.clone();
        let se_task = tokio::spawn(async move {
            let _ = axum::serve(se_listener, build_router(se_state)).await;
        });

        let client: HttpProxyClient = Client::builder(TokioExecutor::new()).build_http();
        let rpc_post = |body_val: Value| {
            let cli = client.clone();
            async move {
                let req = axum::http::Request::builder()
                    .method(Method::POST)
                    .uri(format!("http://{se_addr}/mcp"))
                    .header("content-type", "application/json")
                    .body(Body::from(body_val.to_string()))
                    .unwrap();
                let r = cli.request(req).await.unwrap();
                assert_eq!(r.status(), StatusCode::OK);
                let b = r.into_body().collect().await.unwrap().to_bytes();
                serde_json::from_slice::<Value>(&b).unwrap()
            }
        };

        let db_path = tracestorage::storage::resolve_native_runtime_dir(&root)
            .join("tracestorage/events.sqlite");
        assert!(db_path.is_file());

        // 1. Prove journal_ids_subset does NOT force INDEXED BY event_kind_seq when explicit
        //    sequences are supplied: drop event_kind_seq temporarily; unfiltered kind query
        //    fails without event_kind_seq, whereas element-filtered kind query succeeds via
        //    the sequence index.
        {
            let conn = rusqlite::Connection::open(&db_path).unwrap();
            conn.execute_batch("DROP INDEX event_kind_seq;").unwrap();
        }

        let no_seqs_kind = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "journal_query",
                "arguments": {"kinds": ["agent/task"], "limit": 3, "order": "desc"}
            }
        }))
        .await;
        assert_eq!(no_seqs_kind["result"]["isError"], true);
        assert!(
            no_seqs_kind["result"]["content"][0]["text"]
                .as_str()
                .unwrap_or("")
                .contains("event_kind_seq")
        );

        let with_seqs_kind = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "journal_query",
                "arguments": {
                    "element": "COM-10",
                    "kinds": ["agent/task"],
                    "limit": 3,
                    "order": "desc"
                }
            }
        }))
        .await;
        assert_eq!(with_seqs_kind["result"]["isError"], false);
        let desc_val: Value = serde_json::from_str(
            with_seqs_kind["result"]["content"][0]["text"]
                .as_str()
                .unwrap(),
        )
        .unwrap();
        assert_eq!(desc_val["count"], 3);
        assert_eq!(desc_val["truncated"], true);
        assert_eq!(desc_val["last_seq"], 1800);
        let desc_seqs: Vec<i64> = desc_val["events"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| e["seq"].as_i64().unwrap())
            .collect();
        assert_eq!(desc_seqs, vec![1200, 1198, 1196]);

        {
            let conn = rusqlite::Connection::open(&db_path).unwrap();
            conn.execute_batch(
                "CREATE INDEX IF NOT EXISTS event_kind_seq ON events(kind,stream,seq);",
            )
            .unwrap();
        }

        // 2. Prove bounded subject_sequences chunk traversal stops once limit + 1 matching
        //    events are collected in the requested order instead of fetching every chunk:
        //    remove the payload row for seq=2 (oldest matching agent/task on COM-10) and
        //    verify descending limit=3 never touches older chunks, while ascending without
        //    min_seq reaches seq=2, and ascending with min_seq=200 (even with seq=1200's
        //    payload removed in the newest chunk) stops after collecting limit + 1 oldest
        //    rows >= 200 without fetching newer chunks.
        {
            let conn = rusqlite::Connection::open(&db_path).unwrap();
            conn.execute_batch(
                "CREATE TEMP TABLE saved_payload AS
                 SELECT p.* FROM payloads p JOIN events e ON e.id = p.event WHERE e.stream = 0 AND e.seq = 2;",
            )
            .unwrap();
            type SavedPayloadRow = (i64, i64, Option<Vec<u8>>, Option<Vec<u8>>, Vec<u8>);
            let saved: SavedPayloadRow = conn
                .query_row(
                    "SELECT event, family, inline, blob, extra FROM saved_payload",
                    [],
                    |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?)),
                )
                .unwrap();
            conn.execute("DELETE FROM payloads WHERE event = ?1", [saved.0])
                .unwrap();

            // Descending limit=3 stops after newest chunk (seqs 1200..1194) and never decodes seq=2.
            let bounded_desc = rpc_post(json!({
                "jsonrpc": "2.0",
                "id": 3,
                "method": "tools/call",
                "params": {
                    "name": "journal_query",
                    "arguments": {
                        "element": "COM-10",
                        "kinds": ["agent/task"],
                        "limit": 3,
                        "order": "desc"
                    }
                }
            }))
            .await;
            assert_eq!(bounded_desc["result"]["isError"], false);
            let bounded_desc_val: Value = serde_json::from_str(
                bounded_desc["result"]["content"][0]["text"]
                    .as_str()
                    .unwrap(),
            )
            .unwrap();
            let got_desc: Vec<i64> = bounded_desc_val["events"]
                .as_array()
                .unwrap()
                .iter()
                .map(|e| e["seq"].as_i64().unwrap())
                .collect();
            assert_eq!(got_desc, vec![1200, 1198, 1196]);
            assert_eq!(bounded_desc_val["truncated"], true);

            // Ascending from seq=1 DOES attempt to decode seq=2 (proving the sentinel fires if reached).
            let reaches_seq2 = rpc_post(json!({
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {
                    "name": "journal_query",
                    "arguments": {
                        "element": "COM-10",
                        "kinds": ["agent/task"],
                        "limit": 3,
                        "order": "asc"
                    }
                }
            }))
            .await;
            assert_eq!(reaches_seq2["result"]["isError"], true);

            // Restore seq=2 payload, remove seq=1200 payload in newest chunk, and verify
            // ascending limit=3 with min_seq=200 stops after oldest chunk >= 200 without
            // ever fetching the newest chunk containing seq=1200.
            conn.execute(
                "INSERT INTO payloads (event, family, inline, blob, extra) VALUES (?1, ?2, ?3, ?4, ?5)",
                rusqlite::params![saved.0, saved.1, saved.2, saved.3, saved.4],
            )
            .unwrap();
            let newest_event_id: i64 = conn
                .query_row(
                    "SELECT id FROM events WHERE stream = 0 AND seq = 1200",
                    [],
                    |r| r.get(0),
                )
                .unwrap();
            conn.execute("DELETE FROM payloads WHERE event = ?1", [newest_event_id])
                .unwrap();
        }

        let bounded_asc = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {
                "name": "journal_query",
                "arguments": {
                    "element": "COM-10",
                    "kinds": ["agent/task"],
                    "min_seq": 200,
                    "limit": 3,
                    "order": "asc"
                }
            }
        }))
        .await;
        assert_eq!(bounded_asc["result"]["isError"], false);
        let bounded_asc_val: Value = serde_json::from_str(
            bounded_asc["result"]["content"][0]["text"]
                .as_str()
                .unwrap(),
        )
        .unwrap();
        let got_asc: Vec<i64> = bounded_asc_val["events"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| e["seq"].as_i64().unwrap())
            .collect();
        assert_eq!(got_asc, vec![200, 202, 204]);
        assert_eq!(bounded_asc_val["truncated"], true);

        se_task.abort();
        let _ = fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn native_journal_query_fast_path() {
        use std::sync::atomic::{AtomicUsize, Ordering};

        let root = temp_project("native-journal-query");
        let upstream_calls = Arc::new(AtomicUsize::new(0));
        let calls_ref = upstream_calls.clone();
        let upstream_app = Router::new().route(
            "/mcp",
            post(move || {
                let c = calls_ref.clone();
                async move {
                    c.fetch_add(1, Ordering::SeqCst);
                    Json(json!({"jsonrpc": "2.0", "id": 1, "result": {"isError": false, "content": []}}))
                }
            }),
        );
        let up_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let up_addr = up_listener.local_addr().unwrap();
        let up_task = tokio::spawn(async move {
            let _ = axum::serve(up_listener, upstream_app).await;
        });

        let server = Arc::new(ServerState::new_with_upstream(
            Some(root.clone()),
            Some(format!("http://{up_addr}")),
        ));
        let se_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let se_addr = se_listener.local_addr().unwrap();
        let se_task = tokio::spawn(async move {
            let _ = axum::serve(se_listener, build_router(server)).await;
        });

        let client: HttpProxyClient = Client::builder(TokioExecutor::new()).build_http();
        let rpc_post = |body_val: Value| {
            let cli = client.clone();
            async move {
                let req = axum::http::Request::builder()
                    .method(Method::POST)
                    .uri(format!("http://{se_addr}/mcp"))
                    .header("content-type", "application/json")
                    .body(Body::from(body_val.to_string()))
                    .unwrap();
                let r = cli.request(req).await.unwrap();
                assert_eq!(r.status(), StatusCode::OK);
                let b = r.into_body().collect().await.unwrap().to_bytes();
                serde_json::from_slice::<Value>(&b).unwrap()
            }
        };

        // 1. Missing journal/ returns empty result cleanly without upstream.
        let empty = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "journal_query", "arguments": {}}
        }))
        .await;
        assert_eq!(empty["result"]["isError"], false);
        let empty_val: Value =
            serde_json::from_str(empty["result"]["content"][0]["text"].as_str().unwrap()).unwrap();
        assert_eq!(empty_val["count"], 0);
        assert_eq!(empty_val["last_seq"], 0);
        assert_eq!(empty_val["truncated"], false);

        // 2. Invalid kind returns error natively.
        let bad_kind = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "journal_query",
                "arguments": {"kinds": ["BadKind"]}
            }
        }))
        .await;
        assert_eq!(bad_kind["result"]["isError"], true);

        // 3. Append events and verify desc/asc order, limit/truncated, summary clipping, and elements filter.
        let long_msg = "x".repeat(350);
        for (idx, (kind, els, payload)) in [
            ("loop/heartbeat", json!(["COM-1"]), json!({"pid": 111, "bulk": {"nested": true}})),
            ("agent/task", json!(["COM-2"]), json!({"task_id": "COM-2", "message": long_msg, "failed_ac": ["AC-1"], "prompt": "secret prompt"})),
            ("agent/task", json!(["COM-3"]), json!({"task_id": "COM-3", "status": "done"})),
        ]
        .into_iter()
        .enumerate()
        {
            let res = rpc_post(json!({
                "jsonrpc": "2.0",
                "id": 10 + idx,
                "method": "tools/call",
                "params": {
                    "name": "spec_editor_system",
                    "arguments": {
                        "command": "append_journal",
                        "project_path": root.to_string_lossy(),
                        "args": {
                            "ts": format!("2026-12-18T10:00:0{idx}Z"),
                            "kind": kind,
                            "elements": els,
                            "payload": payload,
                        }
                    }
                }
            }))
            .await;
            assert_eq!(res["result"]["isError"], false);
        }

        let desc_res = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 20,
            "method": "tools/call",
            "params": {
                "name": "journal_query",
                "arguments": {"limit": 2, "order": "desc", "fields": "summary"}
            }
        }))
        .await;
        let desc_val: Value =
            serde_json::from_str(desc_res["result"]["content"][0]["text"].as_str().unwrap())
                .unwrap();
        assert_eq!(desc_val["count"], 2);
        assert_eq!(desc_val["truncated"], true);
        assert_eq!(desc_val["last_seq"], 3);
        assert_eq!(desc_val["events"][0]["seq"], 3);
        assert_eq!(desc_val["events"][1]["seq"], 2);
        assert_eq!(
            desc_val["events"][1]["payload"]["message"]
                .as_str()
                .unwrap()
                .len(),
            300
        );
        assert_eq!(
            desc_val["events"][1]["payload"]["failed_ac"],
            json!(["AC-1"])
        );
        assert!(desc_val["events"][1]["payload"].get("prompt").is_none());

        let elem_res = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 21,
            "method": "tools/call",
            "params": {
                "name": "journal_query",
                "arguments": {"elements": ["COM-1", "COM-3"], "order": "asc"}
            }
        }))
        .await;
        let elem_val: Value =
            serde_json::from_str(elem_res["result"]["content"][0]["text"].as_str().unwrap())
                .unwrap();
        assert_eq!(elem_val["count"], 2);
        assert_eq!(elem_val["events"][0]["seq"], 1);
        assert_eq!(elem_val["events"][1]["seq"], 3);
        assert_eq!(elem_val["events"][0]["payload"]["bulk"]["nested"], true);

        // 4. Append 12 more events (total 15) to verify `tail` pagination does not truncate to oldest slice.
        for idx in 3..15 {
            let res = rpc_post(json!({
                "jsonrpc": "2.0",
                "id": 30 + idx,
                "method": "tools/call",
                "params": {
                    "name": "spec_editor_system",
                    "arguments": {
                        "command": "append_journal",
                        "project_path": root.to_string_lossy(),
                        "args": {
                            "ts": format!("2026-12-18T10:01:{idx:02}Z"),
                            "kind": "agent/task",
                            "elements": ["COM-4"],
                            "payload": {"task_id": format!("TASK-{idx}"), "status": "done"}
                        }
                    }
                }
            }))
            .await;
            assert_eq!(res["result"]["isError"], false);
        }
        let tail_mcp = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 50,
            "method": "tools/call",
            "params": {
                "name": "journal_query",
                "arguments": {"limit": 3, "order": "desc", "fields": "summary"}
            }
        }))
        .await;
        let tail_val: Value =
            serde_json::from_str(tail_mcp["result"]["content"][0]["text"].as_str().unwrap())
                .unwrap();
        assert_eq!(tail_val["last_seq"], 15);
        assert_eq!(tail_val["truncated"], true);
        let tail_seqs: Vec<i64> = tail_val["events"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| e["seq"].as_i64().unwrap())
            .collect();
        assert_eq!(tail_seqs, vec![15, 14, 13]);

        let sys_tail = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 51,
            "method": "tools/call",
            "params": {
                "name": "spec_editor_system",
                "arguments": {
                    "command": "journal_query",
                    "project_path": root.to_string_lossy(),
                    "args": {"tail": 3}
                }
            }
        }))
        .await;
        let sys_seqs: Vec<i64> = sys_tail["result"]["structuredContent"]["value"]
            .as_array()
            .unwrap()
            .iter()
            .map(|e| e["seq"].as_i64().unwrap())
            .collect();
        assert_eq!(sys_seqs, vec![13, 14, 15]);
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 0);

        se_task.abort();
        up_task.abort();
        let _ = fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn read_proxy_cache_caches_polls_and_invalidates_on_write() {
        use std::sync::atomic::{AtomicUsize, Ordering};

        let root = temp_project("read-proxy-cache");
        let upstream_calls = Arc::new(AtomicUsize::new(0));
        let calls_ref = upstream_calls.clone();
        let upstream_app = Router::new().route(
            "/mcp",
            post(move |_headers: HeaderMap, body: Bytes| {
                let c = calls_ref.clone();
                async move {
                    let n = c.fetch_add(1, Ordering::SeqCst) + 1;
                    let req: Value = serde_json::from_slice(&body).unwrap();
                    let id = req["id"].clone();
                    let tool = req["params"]["name"].as_str().unwrap_or("");
                    if tool == "gate_status" {
                        return Json(json!({
                            "jsonrpc": "2.0",
                            "id": id,
                            "result": {"isError": true, "content": [{"type": "text", "text": "err"}]}
                        }));
                    }
                    Json(json!({
                        "jsonrpc": "2.0",
                        "id": id,
                        "result": {"isError": false, "content": [{"type": "text", "text": format!("{tool}:{n}")}]}
                    }))
                }
            }),
        );
        let up_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let up_addr = up_listener.local_addr().unwrap();
        let up_task = tokio::spawn(async move {
            let _ = axum::serve(up_listener, upstream_app).await;
        });

        let server = Arc::new(ServerState::new_with_upstream(
            Some(root.clone()),
            Some(format!("http://{up_addr}")),
        ));
        let se_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let se_addr = se_listener.local_addr().unwrap();
        let se_task = tokio::spawn(async move {
            let _ = axum::serve(se_listener, build_router(server)).await;
        });

        let client: HttpProxyClient = Client::builder(TokioExecutor::new()).build_http();
        let rpc_post = |body_val: Value| {
            let cli = client.clone();
            async move {
                let req = axum::http::Request::builder()
                    .method(Method::POST)
                    .uri(format!("http://{se_addr}/mcp"))
                    .header("content-type", "application/json")
                    .body(Body::from(body_val.to_string()))
                    .unwrap();
                let r = cli.request(req).await.unwrap();
                assert_eq!(r.status(), StatusCode::OK);
                let b = r.into_body().collect().await.unwrap().to_bytes();
                serde_json::from_slice::<Value>(&b).unwrap()
            }
        };

        // 1. Two pipeline_status calls hit upstream once; second returns new id.
        let p1 = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "pipeline_status", "arguments": {"project_path": "/tmp/p", "a": 1}}
        }))
        .await;
        assert_eq!(p1["result"]["content"][0]["text"], "pipeline_status:1");
        let p2 = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "pipeline_status", "arguments": {"a": 1, "project_path": "/tmp/p"}}
        }))
        .await;
        assert_eq!(p2["id"], 2);
        assert_eq!(p2["result"]["content"][0]["text"], "pipeline_status:1");
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 1);

        // 2. Known non-cached read-only tool passes through without invalidating cache.
        let ro = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "projection_get", "arguments": {}}
        }))
        .await;
        assert_eq!(ro["result"]["content"][0]["text"], "projection_get:2");
        let p3 = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {"name": "pipeline_status", "arguments": {"project_path": "/tmp/p", "a": 1}}
        }))
        .await;
        assert_eq!(p3["result"]["content"][0]["text"], "pipeline_status:1");
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 2);

        // 3. Error responses are not cached.
        let _ = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "gate_status", "arguments": {}}
        }))
        .await;
        let _ = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "gate_status", "arguments": {}}
        }))
        .await;
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 4);

        // 4. Write tool call clears cache; subsequent pipeline_status hits upstream.
        let _ = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "write_element", "arguments": {}}
        }))
        .await;
        let p4 = rpc_post(json!({
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "pipeline_status", "arguments": {"project_path": "/tmp/p", "a": 1}}
        }))
        .await;
        assert_eq!(p4["result"]["content"][0]["text"], "pipeline_status:6");
        assert_eq!(upstream_calls.load(Ordering::SeqCst), 6);

        se_task.abort();
        up_task.abort();
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn storage_call_read_element_sees_immediate_external_edit_and_new_file() {
        let root = std::env::temp_dir().join(format!(
            "se-server-storage-fresh-test-{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&root);
        fs::create_dir_all(root.join("aspects/modules")).unwrap();
        fs::write(root.join("project.yaml"), "key: se_fresh_test\n").unwrap();
        fs::write(
            root.join("methodology.yaml"),
            "name: test\nversion: \"1.0\"\naspects: []\n",
        )
        .unwrap();
        let mod_path = root.join("aspects/modules/COM-100.md");
        fs::write(
            &mod_path,
            "---\naspect: modules\nelement_type: component\nid: COM-100\nstatus: reviewed\ntitle: Initial\n---\nBody",
        )
        .unwrap();

        let state = ServerState::new(Some(root.clone()));
        let project = state.project(&root).unwrap();
        let token = project.token.clone();

        // Confirm initial cached read sees reviewed (sets last_index_refresh to now, < 1s).
        let resp1 = execute_storage_call(
            &project,
            &StorageCallRequest {
                project_path: root.clone(),
                op: "read_element".into(),
                args: json!({"element_id": "COM-100"}),
                token: token.clone(),
            },
        );
        assert_eq!(resp1.status, "ok");
        assert_eq!(resp1.value.as_ref().unwrap()["status"], "reviewed");

        // External write updates status to tested without waiting 1s.
        fs::write(
            &mod_path,
            "---\naspect: modules\nelement_type: component\nid: COM-100\nstatus: tested\ntitle: Initial\n---\nBody updated",
        )
        .unwrap();
        let resp2 = execute_storage_call(
            &project,
            &StorageCallRequest {
                project_path: root.clone(),
                op: "read_element".into(),
                args: json!({"element_id": "COM-100"}),
                token: token.clone(),
            },
        );
        assert_eq!(resp2.status, "ok");
        assert_eq!(resp2.value.as_ref().unwrap()["status"], "tested");

        // External write creates a brand-new element without waiting 1s.
        let new_path = root.join("aspects/modules/COM-101.md");
        fs::write(
            &new_path,
            "---\naspect: modules\nelement_type: component\nid: COM-101\nstatus: draft\ntitle: Created\n---\nNew body",
        )
        .unwrap();
        let resp3 = execute_storage_call(
            &project,
            &StorageCallRequest {
                project_path: root.clone(),
                op: "read_element".into(),
                args: json!({"element_id": "COM-101"}),
                token,
            },
        );
        assert_eq!(resp3.status, "ok");
        assert_eq!(resp3.value.as_ref().unwrap()["status"], "draft");

        let _ = fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn projection_query_serves_cached_projections_and_partial_rows() {
        let root = temp_project("projection_query");
        let server = Arc::new(ServerState::new(Some(root.clone())));
        let project = server.project(&root).unwrap();

        // Native command router recognizes `projection_query`.
        assert!(is_native_system_tool_call(&json!({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "spec_editor_system",
                "arguments": {
                    "command": "projection_query",
                    "project_path": root.to_string_lossy(),
                    "args": {"key": "duty"}
                }
            }
        })));

        // Missing projections_cache.db returns found=false cleanly.
        let missing = project.projection_query(&json!({"key": "duty"})).unwrap();
        assert_eq!(missing["found"], false);
        assert_eq!(missing["last_seq"], 0);

        // Missing key returns an error.
        assert!(project.projection_query(&json!({})).is_err());

        // Populate projections_cache.db with both a slot projection and a row-indexed large projection.
        let cache_db =
            tracestorage::storage::resolve_native_runtime_dir(&root).join("projections_cache.db");
        fs::create_dir_all(cache_db.parent().unwrap()).unwrap();
        let conn = rusqlite::Connection::open(&cache_db).unwrap();
        conn.execute_batch(
            "CREATE TABLE journal_projections (slot TEXT PRIMARY KEY, data TEXT NOT NULL);
             CREATE TABLE projection_rows (
                 key TEXT NOT NULL,
                 section TEXT NOT NULL,
                 row_key TEXT NOT NULL,
                 data TEXT NOT NULL,
                 PRIMARY KEY (key, section, row_key)
             ) WITHOUT ROWID;",
        )
        .unwrap();
        conn.execute(
            "INSERT INTO journal_projections (slot, data) VALUES (?1, ?2)",
            rusqlite::params![
                "duty",
                json!({"last_seq": 7, "state": {"version": 1, "active": true}}).to_string()
            ],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO projection_rows (key, section, row_key, data) VALUES (?1, '', '', ?2)",
            rusqlite::params![
                "task_records",
                json!({
                    "last_seq": 12,
                    "sections": ["task_records", "task_last_ts"],
                    "state": {"version": 2, "seq": 12}
                })
                .to_string()
            ],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO projection_rows (key, section, row_key, data) VALUES (?1, 'task_records', 'T-1', ?2)",
            rusqlite::params!["task_records", json!({"id": "T-1", "status": "done"}).to_string()],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO projection_rows (key, section, row_key, data) VALUES (?1, 'task_records', 'T-2', ?2)",
            rusqlite::params!["task_records", json!({"id": "T-2", "status": "open"}).to_string()],
        )
        .unwrap();
        conn.execute(
            "INSERT INTO projection_rows (key, section, row_key, data) VALUES (?1, 'task_last_ts', 'T-1', ?2)",
            rusqlite::params!["task_records", json!("2026-12-23T00:00:00Z").to_string()],
        )
        .unwrap();
        drop(conn);

        // 1. Standard slot projection via MCP HTTP endpoint.
        let se_listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = se_listener.local_addr().unwrap();
        let se_server = server.clone();
        let handle = tokio::spawn(async move {
            let _ = axum::serve(se_listener, build_router(se_server)).await;
        });
        let client: HttpProxyClient = Client::builder(TokioExecutor::new()).build_http();
        let req = axum::http::Request::builder()
            .method(Method::POST)
            .uri(format!("http://{addr}/mcp"))
            .header("content-type", "application/json")
            .body(Body::from(
                json!({
                    "jsonrpc": "2.0",
                    "id": 10,
                    "method": "tools/call",
                    "params": {
                        "name": "spec_editor_system",
                        "arguments": {
                            "command": "projection_query",
                            "project_path": root.to_string_lossy(),
                            "args": {"key": "duty"}
                        }
                    }
                })
                .to_string(),
            ))
            .unwrap();
        let resp = client.request(req).await.unwrap();
        assert_eq!(resp.status(), StatusCode::OK);
        let body: Value =
            serde_json::from_slice(&resp.into_body().collect().await.unwrap().to_bytes()).unwrap();
        let reply = &body["result"]["structuredContent"];
        assert_eq!(reply["status"], "ok");
        assert_eq!(reply["value"]["found"], true);
        assert_eq!(reply["value"]["last_seq"], 7);
        assert_eq!(reply["value"]["state"]["active"], true);

        // 2. Partial row-level query on large projection returns only requested rows.
        let partial = project
            .projection_query(&json!({
                "key": "task_records",
                "section": "task_records",
                "row_keys": ["T-1", "T-MISSING"]
            }))
            .unwrap();
        assert_eq!(partial["found"], true);
        assert_eq!(partial["partial"], true);
        assert_eq!(partial["last_seq"], 12);
        assert_eq!(partial["state"]["task_records"]["T-1"]["status"], "done");
        assert!(partial["state"]["task_records"].get("T-2").is_none());

        // 3. Full assembly on large projection populates and serves from in-memory cache.
        let full = project
            .projection_query(&json!({"key": "task_records"}))
            .unwrap();
        assert_eq!(full["found"], true);
        assert_eq!(full["partial"], false);
        assert_eq!(full["last_seq"], 12);
        assert_eq!(full["state"]["task_records"]["T-1"]["status"], "done");
        assert_eq!(full["state"]["task_records"]["T-2"]["status"], "open");
        assert_eq!(full["state"]["task_last_ts"]["T-1"], "2026-12-23T00:00:00Z");

        // 4. Updating meta row invalidates in-memory cache and returns updated state.
        let conn = rusqlite::Connection::open(&cache_db).unwrap();
        conn.execute(
            "UPDATE projection_rows SET data = ?1 WHERE key = 'task_records' AND section = '' AND row_key = ''",
            rusqlite::params![
                json!({
                    "last_seq": 15,
                    "sections": ["task_records", "task_last_ts"],
                    "state": {"version": 2, "seq": 15}
                })
                .to_string()
            ],
        )
        .unwrap();
        conn.execute(
            "INSERT OR REPLACE INTO projection_rows (key, section, row_key, data) VALUES ('task_records', 'task_records', 'T-3', ?1)",
            rusqlite::params![json!({"id": "T-3", "status": "running"}).to_string()],
        )
        .unwrap();
        drop(conn);

        let refreshed = project
            .projection_query(&json!({"key": "task_records"}))
            .unwrap();
        assert_eq!(refreshed["last_seq"], 15);
        assert_eq!(
            refreshed["state"]["task_records"]["T-3"]["status"],
            "running"
        );

        handle.abort();
        let _ = fs::remove_dir_all(&root);
    }
}
