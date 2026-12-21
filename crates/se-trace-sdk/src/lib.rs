//! Thin Rust runtime tracing SDK for Spec-Editor.
//!
//! Emits canonical runtime trace / operation events over the `se-server` trace
//! ingest protocol (either the loopback framed TCP receiver advertised in
//! `<project>/runtime/tracestorage/receiver.json` or an HTTP ingest endpoint
//! configured via `SPEC_EDITOR_RECEIVER_URL`), with asynchronous bounded
//! ring-buffer batching, graceful flush on drop/shutdown, thread-local span
//! nesting, recursive self-instrumentation protection, and a zero-overhead
//! no-op fallback when Spec-Editor is not attached.
//!
//! @implements COM-3163
//! @implements COM-3163.emit_multilang_runtime_trace
//! @implements COM-3195
//! @implements COM-3195.sync_rust_trace_levels

use chrono::Utc;
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use std::{
    cell::{Cell, RefCell},
    collections::{HashMap, VecDeque},
    env, fs,
    io::{Read, Write},
    net::{SocketAddr, TcpStream, ToSocketAddrs},
    path::{Path, PathBuf},
    sync::{
        Arc, Condvar, Mutex, OnceLock,
        atomic::{AtomicBool, AtomicU64, Ordering},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

/// Maximum framed payload size accepted by `tracestorage::receiver_transport` (8 MiB).
pub const MAX_FRAME: usize = 8 * 1024 * 1024;

/// Default bounded ring-buffer capacity for asynchronous event batching.
pub const DEFAULT_QUEUE_CAPACITY: usize = 1024;

/// Default batch size threshold for flushing queued events.
pub const DEFAULT_BATCH_SIZE: usize = 64;

/// Default periodic flush interval for the background worker.
pub const DEFAULT_FLUSH_INTERVAL: Duration = Duration::from_millis(50);

/// Default socket connect/read/write timeout so host applications never hang.
pub const DEFAULT_IO_TIMEOUT: Duration = Duration::from_secs(2);

/// Default graceful flush timeout during `Tracer` drop/shutdown.
pub const DEFAULT_SHUTDOWN_TIMEOUT: Duration = Duration::from_millis(500);

/// Default short local TTL for cached per-element trace level overrides.
pub const DEFAULT_LEVEL_CACHE_TTL: Duration = Duration::from_secs(5);

/// Default trace level applied to elements without an explicit override.
pub const DEFAULT_TRACE_LEVEL: &str = "info";

/// Canonical HTTP path on `se-server` serving per-element trace level overrides.
pub const DEFAULT_TRACE_LEVELS_PATH: &str = "/api/traces/levels";

/// Environment variable pointing to an HTTP trace ingest URL (e.g. `http://127.0.0.1:8765/api/traces`).
pub const ENV_RECEIVER_URL: &str = "SPEC_EDITOR_RECEIVER_URL";

/// Environment variable pointing directly to the `se-server` HTTP trace-levels endpoint.
pub const ENV_TRACE_LEVELS_URL: &str = "SPEC_EDITOR_TRACE_LEVELS_URL";

/// Environment variable providing an optional bearer/receiver token for `SPEC_EDITOR_RECEIVER_URL`.
pub const ENV_RECEIVER_TOKEN: &str = "SPEC_EDITOR_RECEIVER_TOKEN";

/// Alternate environment variable providing a bearer token matching TypeScript and Go SDKs.
pub const ENV_TOKEN: &str = "SPEC_EDITOR_TOKEN";

/// Environment variable pointing to the Spec-Editor project root for `receiver.json` discovery.
pub const ENV_PROJECT: &str = "SPEC_EDITOR_PROJECT";

/// Environment variable overriding the `host` attribute on emitted events.
pub const ENV_HOST: &str = "SPEC_EDITOR_HOST";

/// Environment variable supplying static per-element trace levels (`EL1=debug,EL2=off`).
pub const ENV_TRACE_LEVELS: &str = "SPEC_EDITOR_TRACE_LEVELS";

/// Numeric rank for trace levels (`off` suppresses all events; `trace` allows everything).
///
/// @implements COM-3195
pub fn level_rank(level: &str) -> Option<u8> {
    match level.trim().to_ascii_lowercase().as_str() {
        "off" => Some(0),
        "error" => Some(1),
        "warn" | "warning" => Some(2),
        "info" => Some(3),
        "debug" => Some(4),
        "trace" => Some(5),
        _ => None,
    }
}

fn normalize_level(level: &str) -> Option<&'static str> {
    match level.trim().to_ascii_lowercase().as_str() {
        "off" => Some("off"),
        "error" => Some("error"),
        "warn" | "warning" => Some("warn"),
        "info" => Some("info"),
        "debug" => Some("debug"),
        "trace" => Some("trace"),
        _ => None,
    }
}

fn parse_env_trace_levels() -> HashMap<String, String> {
    let mut out = HashMap::new();
    let Ok(raw) = env::var(ENV_TRACE_LEVELS) else {
        return out;
    };
    for part in raw.split(',') {
        let trimmed = part.trim();
        if let Some((id, lvl)) = trimmed.split_once('=') {
            let id = id.trim();
            if !id.is_empty()
                && let Some(norm) = normalize_level(lvl)
            {
                out.insert(id.to_owned(), norm.to_owned());
            }
        }
    }
    out
}

/// Register one or more Spec-Editor element IDs implemented by the current module.
///
/// ```rust
/// se_trace_sdk::implements_module!("COM-3163");
/// assert_eq!(__SPEC_EDITOR_IMPLEMENTS, &["COM-3163"]);
/// ```
#[macro_export]
macro_rules! implements_module {
    ($($id:literal),+ $(,)?) => {
        #[doc(hidden)]
        pub const __SPEC_EDITOR_IMPLEMENTS: &[&str] = &[$($id),+];
    };
}

/// Canonical runtime trace / operation event matching `tracestorage` and `se-server`.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct TraceEvent {
    pub element_id: String,
    pub operation: String,
    pub event: String,
    pub level: String,
    pub ts: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub run_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub trace_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub span_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub parent_span_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub outcome: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub duration_ms: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub message: Option<String>,
    pub payload: Value,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub host: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source: Option<String>,
}

impl TraceEvent {
    /// Construct a new canonical trace event with UTC timestamp and empty object payload.
    pub fn new(
        element_id: impl Into<String>,
        operation: impl Into<String>,
        event: impl Into<String>,
    ) -> Self {
        Self {
            element_id: element_id.into(),
            operation: operation.into(),
            event: event.into(),
            level: "info".to_owned(),
            ts: Utc::now().to_rfc3339(),
            run_id: None,
            trace_id: None,
            span_id: None,
            parent_span_id: None,
            outcome: None,
            duration_ms: None,
            message: None,
            payload: Value::Object(Map::new()),
            host: None,
            source: Some("rust-sdk".to_owned()),
        }
    }

    pub fn with_level(mut self, level: impl Into<String>) -> Self {
        self.level = level.into();
        self
    }

    pub fn with_outcome(mut self, outcome: impl Into<String>) -> Self {
        self.outcome = Some(outcome.into());
        self
    }

    pub fn with_duration_ms(mut self, duration_ms: f64) -> Self {
        self.duration_ms = Some(duration_ms);
        self
    }

    pub fn with_message(mut self, message: impl Into<String>) -> Self {
        self.message = Some(message.into());
        self
    }

    pub fn with_payload(mut self, payload: Value) -> Self {
        self.payload = if payload.is_object() {
            payload
        } else {
            json!({ "value": payload })
        };
        self
    }

    pub fn with_host(mut self, host: impl Into<String>) -> Self {
        self.host = Some(host.into());
        self
    }

    pub fn with_run_id(mut self, run_id: impl Into<String>) -> Self {
        self.run_id = Some(run_id.into());
        self
    }

    pub fn with_span_ids(
        mut self,
        span_id: impl Into<String>,
        parent_span_id: Option<String>,
    ) -> Self {
        self.span_id = Some(span_id.into());
        self.parent_span_id = parent_span_id;
        self
    }
}

/// Generate a random OpenTelemetry-compatible 8-byte (16 lowercase hex char) span ID.
pub fn new_span_id() -> String {
    random_hex::<8>()
}

/// Generate a random OpenTelemetry-compatible 16-byte (32 lowercase hex char) run/trace ID.
pub fn new_run_id() -> String {
    random_hex::<16>()
}

fn random_hex<const N: usize>() -> String {
    let mut bytes = [0u8; N];
    if getrandom::fill(&mut bytes).is_err() {
        static FALLBACK_COUNTER: AtomicU64 = AtomicU64::new(1);
        let seq = FALLBACK_COUNTER.fetch_add(1, Ordering::Relaxed);
        let seq_bytes = seq.to_be_bytes();
        for (idx, b) in bytes.iter_mut().enumerate() {
            *b = seq_bytes[idx % seq_bytes.len()];
        }
    }
    let mut out = String::with_capacity(N * 2);
    for b in bytes {
        use std::fmt::Write as _;
        let _ = write!(&mut out, "{b:02x}");
    }
    out
}

fn env_token() -> Option<String> {
    env::var(ENV_RECEIVER_TOKEN)
        .ok()
        .map(|t| t.trim().to_owned())
        .filter(|t| !t.is_empty())
        .or_else(|| {
            env::var(ENV_TOKEN)
                .ok()
                .map(|t| t.trim().to_owned())
                .filter(|t| !t.is_empty())
        })
}

/// Descriptor read from `<project>/runtime/tracestorage/receiver.json`.
#[derive(Debug, Clone, Deserialize, Serialize)]
pub struct ReceiverDescriptor {
    pub version: Option<u32>,
    pub project: Option<String>,
    pub state: Option<String>,
    pub mode: Option<String>,
    pub address: Option<String>,
    pub token: Option<String>,
    #[serde(default)]
    pub ingest_url: Option<String>,
    #[serde(default)]
    pub trace_levels_url: Option<String>,
    #[serde(default)]
    pub levels_url: Option<String>,
}

/// Parsed HTTP endpoint target (`http://host:port/path`).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HttpEndpoint {
    pub host: String,
    pub port: u16,
    pub path: String,
    pub token: Option<String>,
}

impl HttpEndpoint {
    /// Parse an `http://host[:port][/path]` URL into an [`HttpEndpoint`].
    pub fn parse(url: &str, token: Option<String>) -> Option<Self> {
        let rest = url.strip_prefix("http://")?;
        let (authority, path) = match rest.find('/') {
            Some(idx) => (&rest[..idx], &rest[idx..]),
            None => (rest, "/api/traces"),
        };
        if authority.is_empty() {
            return None;
        }
        let (host, port) = if let Some(bracket_end) = authority.rfind(']') {
            let host_part = &authority[..=bracket_end];
            let port_part = authority[bracket_end + 1..].strip_prefix(':');
            let port = match port_part {
                Some(p) => p.parse::<u16>().ok()?,
                None => 80,
            };
            (host_part.to_owned(), port)
        } else if let Some((h, p)) = authority.rsplit_once(':') {
            (h.to_owned(), p.parse::<u16>().ok()?)
        } else {
            (authority.to_owned(), 80)
        };
        if host.is_empty() {
            return None;
        }
        Some(Self {
            host,
            port,
            path: if path.is_empty() {
                "/api/traces".to_owned()
            } else {
                path.to_owned()
            },
            token: token.filter(|t| !t.is_empty()),
        })
    }

    pub fn socket_addr_string(&self) -> String {
        format!("{}:{}", self.host, self.port)
    }
}

/// Transport target for emitting batched runtime trace events.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Endpoint {
    /// No-op mode: events are silently ignored with zero network I/O.
    Noop,
    /// Loopback 4-byte length-prefixed JSON transport (`tracestorage::receiver_transport`).
    FramedTcp { address: String, token: String },
    /// Language-agnostic HTTP JSON trace ingest endpoint on `se-server`.
    Http(HttpEndpoint),
}

impl Endpoint {
    /// Discover a receiver endpoint from environment variables or a project directory.
    ///
    /// Precedence:
    /// 1. `SPEC_EDITOR_RECEIVER_URL` (+ optional `SPEC_EDITOR_RECEIVER_TOKEN`)
    /// 2. `SPEC_EDITOR_PROJECT` -> `<project>/runtime/tracestorage/receiver.json`
    /// 3. [`Endpoint::Noop`] when neither is configured or valid.
    pub fn discover_from_env() -> Self {
        if let Ok(url) = env::var(ENV_RECEIVER_URL) {
            let trimmed = url.trim();
            if !trimmed.is_empty() {
                let token = env_token();
                if let Some(http) = HttpEndpoint::parse(trimmed, token) {
                    return Self::Http(http);
                }
            }
        }
        if let Ok(project) = env::var(ENV_PROJECT) {
            let trimmed = project.trim();
            if !trimmed.is_empty() {
                return Self::discover_from_project(Path::new(trimmed));
            }
        }
        Self::Noop
    }

    /// Read `<project>/runtime/tracestorage/receiver.json` and return a [`Endpoint::FramedTcp`]
    /// if a ready receiver descriptor with `address` and `token` exists (falling back to
    /// `ingest_url` when `address` is absent), else [`Endpoint::Noop`].
    pub fn discover_from_project(project_root: &Path) -> Self {
        let descriptor_path = receiver_descriptor_path(project_root);
        let Ok(raw) = fs::read(&descriptor_path) else {
            return Self::Noop;
        };
        let Ok(desc) = serde_json::from_slice::<ReceiverDescriptor>(&raw) else {
            return Self::Noop;
        };
        if let Some(state) = desc.state.as_deref()
            && state != "ready"
        {
            return Self::Noop;
        }
        let token = desc.token.filter(|t| !t.is_empty());
        if let (Some(address), Some(tok)) = (desc.address.filter(|a| !a.is_empty()), token.clone())
        {
            return Self::FramedTcp {
                address,
                token: tok,
            };
        }
        if let Some(ingest_url) = desc
            .ingest_url
            .as_deref()
            .map(str::trim)
            .filter(|u| !u.is_empty())
            && let Some(http) = HttpEndpoint::parse(ingest_url, token.or_else(env_token))
        {
            return Self::Http(http);
        }
        Self::Noop
    }

    pub fn is_noop(&self) -> bool {
        matches!(self, Self::Noop)
    }
}

/// Canonical path to the `se-server` receiver descriptor for `project_root`.
/// Prefers `<project_root>/.spec-editor/runtime/tracestorage/receiver.json`
/// and falls back to `<project_root>/runtime/tracestorage/receiver.json` when present.
pub fn receiver_descriptor_path(project_root: &Path) -> PathBuf {
    let consolidated = project_root
        .join(".spec-editor")
        .join("runtime")
        .join("tracestorage")
        .join("receiver.json");
    if consolidated.is_file() {
        return consolidated;
    }
    let legacy = project_root
        .join("runtime")
        .join("tracestorage")
        .join("receiver.json");
    if legacy.is_file() {
        return legacy;
    }
    consolidated
}

/// Configuration for a [`Tracer`] instance.
#[derive(Debug, Clone)]
pub struct TracerConfig {
    pub endpoint: Endpoint,
    pub project_root: Option<PathBuf>,
    pub queue_capacity: usize,
    pub batch_size: usize,
    pub flush_interval: Duration,
    pub io_timeout: Duration,
    pub shutdown_timeout: Duration,
    pub host: Option<String>,
    pub source: String,
    pub default_level: String,
    pub level_cache_ttl: Duration,
    pub trace_levels_url: Option<String>,
}

impl Default for TracerConfig {
    fn default() -> Self {
        let project_root = env::var(ENV_PROJECT)
            .ok()
            .map(|p| p.trim().to_owned())
            .filter(|p| !p.is_empty())
            .map(PathBuf::from);
        let trace_levels_url = env::var(ENV_TRACE_LEVELS_URL)
            .ok()
            .map(|u| u.trim().to_owned())
            .filter(|u| !u.is_empty());
        Self {
            endpoint: Endpoint::discover_from_env(),
            project_root,
            queue_capacity: DEFAULT_QUEUE_CAPACITY,
            batch_size: DEFAULT_BATCH_SIZE,
            flush_interval: DEFAULT_FLUSH_INTERVAL,
            io_timeout: DEFAULT_IO_TIMEOUT,
            shutdown_timeout: DEFAULT_SHUTDOWN_TIMEOUT,
            host: env::var(ENV_HOST).ok().filter(|h| !h.trim().is_empty()),
            source: "rust-sdk".to_owned(),
            default_level: DEFAULT_TRACE_LEVEL.to_owned(),
            level_cache_ttl: DEFAULT_LEVEL_CACHE_TTL,
            trace_levels_url,
        }
    }
}

impl TracerConfig {
    pub fn noop() -> Self {
        Self {
            endpoint: Endpoint::Noop,
            project_root: None,
            trace_levels_url: None,
            ..Self::default()
        }
    }

    pub fn from_project(project_root: &Path) -> Self {
        Self {
            endpoint: Endpoint::discover_from_project(project_root),
            project_root: Some(project_root.to_path_buf()),
            ..Self::default()
        }
    }

    pub fn from_http_url(url: &str, token: Option<String>) -> Self {
        let endpoint = HttpEndpoint::parse(url, token)
            .map(Endpoint::Http)
            .unwrap_or(Endpoint::Noop);
        Self {
            endpoint,
            project_root: None,
            trace_levels_url: None,
            ..Self::default()
        }
    }

    pub fn from_framed_tcp(address: impl Into<String>, token: impl Into<String>) -> Self {
        Self {
            endpoint: Endpoint::FramedTcp {
                address: address.into(),
                token: token.into(),
            },
            project_root: None,
            trace_levels_url: None,
            ..Self::default()
        }
    }
}

#[derive(Debug, Clone)]
struct SpanContext {
    run_id: String,
    span_id: String,
}

thread_local! {
    static SPAN_STACK: RefCell<Vec<SpanContext>> = const { RefCell::new(Vec::new()) };
    static IN_SDK: Cell<bool> = const { Cell::new(false) };
}

struct ReentrancyGuard {
    active: bool,
}

impl ReentrancyGuard {
    fn enter() -> Self {
        let already_in = IN_SDK.with(|flag| {
            if flag.get() {
                true
            } else {
                flag.set(true);
                false
            }
        });
        Self {
            active: !already_in,
        }
    }
}

impl Drop for ReentrancyGuard {
    fn drop(&mut self) {
        if self.active {
            IN_SDK.with(|flag| flag.set(false));
        }
    }
}

struct LevelCacheEntry {
    level: String,
    expires_at: Option<Instant>,
}

struct TraceLevelCache {
    local_entries: HashMap<String, LevelCacheEntry>,
    remote_entries: HashMap<String, LevelCacheEntry>,
    last_synced_at: Option<Instant>,
}

impl TraceLevelCache {
    fn new() -> Self {
        Self {
            local_entries: HashMap::new(),
            remote_entries: HashMap::new(),
            last_synced_at: None,
        }
    }

    fn set_local(&mut self, element_id: String, level: String, ttl: Option<Duration>) {
        let expires_at = ttl.and_then(|d| {
            if d.is_zero() {
                None
            } else {
                Some(Instant::now() + d)
            }
        });
        self.local_entries
            .insert(element_id, LevelCacheEntry { level, expires_at });
    }

    fn replace_remote(&mut self, updates: Vec<(String, String, Duration)>) {
        let now = Instant::now();
        self.remote_entries.clear();
        for (element_id, level, ttl) in updates {
            let expires_at = if ttl.is_zero() { None } else { Some(now + ttl) };
            self.remote_entries
                .insert(element_id, LevelCacheEntry { level, expires_at });
        }
        self.last_synced_at = Some(now);
    }

    fn mark_sync_attempt(&mut self) {
        let now = Instant::now();
        self.remote_entries
            .retain(|_, entry| entry.expires_at.is_none_or(|exp| now <= exp));
        self.last_synced_at = Some(now);
    }

    fn get(&mut self, element_id: &str) -> Option<String> {
        let now = Instant::now();
        if let Some(entry) = self.local_entries.get(element_id) {
            if entry.expires_at.is_none_or(|exp| now <= exp) {
                return Some(entry.level.clone());
            }
            self.local_entries.remove(element_id);
        }
        if let Some(entry) = self.remote_entries.get(element_id) {
            if entry.expires_at.is_none_or(|exp| now <= exp) {
                return Some(entry.level.clone());
            }
            self.remote_entries.remove(element_id);
        }
        None
    }

    fn clear(&mut self) {
        self.local_entries.clear();
        self.remote_entries.clear();
        self.last_synced_at = None;
    }

    fn needs_sync(&self, ttl: Duration) -> bool {
        if ttl.is_zero() {
            return true;
        }
        self.last_synced_at.is_none_or(|last| last.elapsed() >= ttl)
    }
}

struct QueueState {
    buffer: VecDeque<TraceEvent>,
    closed: bool,
    flush_requested: u64,
    flush_completed: u64,
    in_flight: bool,
}

struct SharedState {
    queue: Mutex<QueueState>,
    levels: Mutex<TraceLevelCache>,
    worker_cv: Condvar,
    flush_cv: Condvar,
    dropped_events: AtomicU64,
    delivered_events: AtomicU64,
    delivery_errors: AtomicU64,
    suppressed_events: AtomicU64,
    stopped: AtomicBool,
}

/// Asynchronous, non-blocking runtime tracer backed by a bounded ring buffer.
pub struct Tracer {
    config: TracerConfig,
    shared: Arc<SharedState>,
    worker: Mutex<Option<JoinHandle<()>>>,
}

impl Tracer {
    /// Create a new [`Tracer`] with the given [`TracerConfig`].
    ///
    /// When `config.endpoint` is [`Endpoint::Noop`], no background thread is spawned.
    pub fn new(mut config: TracerConfig) -> Self {
        config.queue_capacity = config.queue_capacity.max(1);
        config.batch_size = config.batch_size.max(1).min(config.queue_capacity);

        let shared = Arc::new(SharedState {
            queue: Mutex::new(QueueState {
                buffer: VecDeque::with_capacity(config.queue_capacity.min(1024)),
                closed: false,
                flush_requested: 0,
                flush_completed: 0,
                in_flight: false,
            }),
            levels: Mutex::new(TraceLevelCache::new()),
            worker_cv: Condvar::new(),
            flush_cv: Condvar::new(),
            dropped_events: AtomicU64::new(0),
            delivered_events: AtomicU64::new(0),
            delivery_errors: AtomicU64::new(0),
            suppressed_events: AtomicU64::new(0),
            stopped: AtomicBool::new(false),
        });

        let worker = if config.endpoint.is_noop() {
            None
        } else {
            let shared_clone = Arc::clone(&shared);
            let worker_config = config.clone();
            thread::Builder::new()
                .name("se-trace-sdk-flusher".to_owned())
                .spawn(move || worker_loop(worker_config, shared_clone))
                .ok()
        };

        Self {
            config,
            shared,
            worker: Mutex::new(worker),
        }
    }

    /// Create a tracer using environment discovery (`SPEC_EDITOR_RECEIVER_URL` / `SPEC_EDITOR_PROJECT`).
    pub fn from_env() -> Self {
        Self::new(TracerConfig::default())
    }

    /// Create a no-op tracer that performs zero I/O and spawns no background thread.
    pub fn noop() -> Self {
        Self::new(TracerConfig::noop())
    }

    /// True if this tracer is in no-op mode (unattached).
    pub fn is_noop(&self) -> bool {
        self.config.endpoint.is_noop()
    }

    /// Number of events dropped due to bounded ring-buffer saturation.
    pub fn dropped_events(&self) -> u64 {
        self.shared.dropped_events.load(Ordering::Relaxed)
    }

    /// Number of events successfully delivered to the receiver.
    pub fn delivered_events(&self) -> u64 {
        self.shared.delivered_events.load(Ordering::Relaxed)
    }

    /// Number of failed batch delivery attempts (swallowed safely without panicking).
    pub fn delivery_errors(&self) -> u64 {
        self.shared.delivery_errors.load(Ordering::Relaxed)
    }

    /// Number of events suppressed by per-element trace-level filtering.
    ///
    /// @implements COM-3195
    pub fn suppressed_events(&self) -> u64 {
        self.shared.suppressed_events.load(Ordering::Relaxed)
    }

    /// Override the cached trace level for `element_id` for `ttl` (defaults to
    /// `config.level_cache_ttl` when `None`).
    ///
    /// @implements COM-3195
    pub fn set_trace_level(
        &self,
        element_id: impl Into<String>,
        level: impl AsRef<str>,
        ttl: Option<Duration>,
    ) {
        let Some(norm) = normalize_level(level.as_ref()) else {
            return;
        };
        let effective_ttl = ttl.or(Some(self.config.level_cache_ttl));
        if let Ok(mut cache) = self.shared.levels.lock() {
            cache.set_local(element_id.into(), norm.to_owned(), effective_ttl);
        }
    }

    /// Return the effective trace level for `element_id` from the local TTL cache
    /// (explicit `set_trace_level` > synced `se-server` override), `SPEC_EDITOR_TRACE_LEVELS`,
    /// or `config.default_level`.
    ///
    /// Never performs a network round-trip on the caller's path.
    ///
    /// @implements COM-3195
    pub fn get_trace_level(&self, element_id: &str) -> String {
        if let Ok(mut cache) = self.shared.levels.lock()
            && let Some(level) = cache.get(element_id)
        {
            return level;
        }
        if let Some(env_level) = parse_env_trace_levels().remove(element_id) {
            return env_level;
        }
        self.config.default_level.clone()
    }

    /// Clear all cached per-element trace level overrides.
    ///
    /// @implements COM-3195
    pub fn clear_trace_levels(&self) {
        if let Ok(mut cache) = self.shared.levels.lock() {
            cache.clear();
        }
    }

    /// Return `true` when an event at `event_level` passes the effective level for `element_id`.
    ///
    /// @implements COM-3195
    pub fn should_emit(&self, element_id: &str, event_level: &str) -> bool {
        let effective = self.get_trace_level(element_id);
        let eff_rank = level_rank(&effective).unwrap_or(3);
        if eff_rank == 0 {
            return false;
        }
        let ev_rank = level_rank(event_level).unwrap_or(3);
        eff_rank >= ev_rank
    }

    /// Query `se-server` for per-element runtime trace level overrides and update
    /// the local short-TTL cache.
    ///
    /// Returns `Ok(0)` immediately without I/O when unattached (`Endpoint::Noop`) or
    /// when no HTTP levels URL is configured.
    ///
    /// @implements COM-3195
    /// @implements COM-3195.sync_rust_trace_levels
    pub fn sync_rust_trace_levels(&self) -> Result<usize, String> {
        let Some(levels_endpoint) = resolve_trace_levels_endpoint(&self.config) else {
            return Ok(0);
        };
        let guard = ReentrancyGuard::enter();
        if !guard.active {
            return Ok(0);
        }
        sync_trace_levels_from_http(&levels_endpoint, &self.config, &self.shared.levels)
    }

    /// Refresh the local trace-level cache only if its TTL has expired.
    /// Errors are ignored so callers never block or panic when `se-server` is unavailable.
    ///
    /// @implements COM-3195
    pub fn maybe_sync_trace_levels(&self) {
        let needs_sync = self
            .shared
            .levels
            .lock()
            .map(|c| c.needs_sync(self.config.level_cache_ttl))
            .unwrap_or(false);
        if needs_sync {
            let _ = self.sync_rust_trace_levels();
        }
    }

    /// Non-blocking enqueue of a canonical [`TraceEvent`].
    ///
    /// Returns `true` if the event was accepted into the bounded buffer, or `false`
    /// if the tracer is a no-op, closed, invalid, filtered by trace level, or invoked recursively.
    ///
    /// @implements COM-3163
    /// @implements COM-3163.emit_multilang_runtime_trace
    /// @implements COM-3195
    pub fn emit(&self, mut event: TraceEvent) -> bool {
        if self.config.endpoint.is_noop() || self.shared.stopped.load(Ordering::Acquire) {
            return false;
        }
        let guard = ReentrancyGuard::enter();
        if !guard.active {
            return false;
        }
        if event.element_id.trim().is_empty() || event.operation.trim().is_empty() {
            return false;
        }
        if !self.should_emit(&event.element_id, &event.level) {
            self.shared
                .suppressed_events
                .fetch_add(1, Ordering::Relaxed);
            return false;
        }
        if event.host.is_none() {
            event.host = self.config.host.clone();
        }
        if event.source.is_none() {
            event.source = Some(self.config.source.clone());
        }
        if event.run_id.is_none() || event.parent_span_id.is_none() {
            SPAN_STACK.with(|stack| {
                if let Some(top) = stack.borrow().last() {
                    if event.run_id.is_none() {
                        event.run_id = Some(top.run_id.clone());
                    }
                    if event.parent_span_id.is_none()
                        && event.span_id.as_deref() != Some(&top.span_id)
                    {
                        event.parent_span_id = Some(top.span_id.clone());
                    }
                }
            });
        }

        let Ok(mut state) = self.shared.queue.lock() else {
            return false;
        };
        if state.closed {
            return false;
        }
        if state.buffer.len() >= self.config.queue_capacity {
            // Ring-buffer policy: drop oldest queued event so caller never blocks.
            state.buffer.pop_front();
            self.shared.dropped_events.fetch_add(1, Ordering::Relaxed);
        }
        state.buffer.push_back(event);
        if state.buffer.len() >= self.config.batch_size {
            self.shared.worker_cv.notify_one();
        }
        true
    }

    /// Start an RAII [`SpanGuard`] that records `duration_ms` and emits an event on finish/drop.
    ///
    /// Nested spans automatically share `run_id` and link `parent_span_id` to the enclosing span.
    ///
    /// @implements COM-3163
    /// @implements COM-3163.emit_multilang_runtime_trace
    pub fn span<'a>(
        &'a self,
        element_id: impl Into<String>,
        operation: impl Into<String>,
    ) -> SpanGuard<'a> {
        let (run_id, parent_span_id) = SPAN_STACK.with(|stack| {
            let borrow = stack.borrow();
            match borrow.last() {
                Some(parent) => (parent.run_id.clone(), Some(parent.span_id.clone())),
                None => (new_run_id(), None),
            }
        });
        let span_id = new_span_id();
        SPAN_STACK.with(|stack| {
            stack.borrow_mut().push(SpanContext {
                run_id: run_id.clone(),
                span_id: span_id.clone(),
            });
        });

        SpanGuard {
            tracer: self,
            element_id: element_id.into(),
            operation: operation.into(),
            run_id,
            span_id,
            parent_span_id,
            started_at: Instant::now(),
            outcome: "ok".to_owned(),
            level: "info".to_owned(),
            event_kind: "op/finished".to_owned(),
            message: None,
            payload: Value::Object(Map::new()),
            finished: false,
        }
    }

    /// Execute `f` inside a traced operation span and emit a canonical `op/finished` event.
    ///
    /// @implements COM-3163
    /// @implements COM-3163.emit_multilang_runtime_trace
    pub fn trace_op<T, F>(
        &self,
        element_id: impl Into<String>,
        operation: impl Into<String>,
        f: F,
    ) -> T
    where
        F: FnOnce() -> T,
    {
        let guard = self.span(element_id, operation);
        let value = f();
        guard.finish();
        value
    }

    /// Alias for [`Tracer::trace_op`] matching the `@implements` vocabulary.
    pub fn implements<T, F>(
        &self,
        element_id: impl Into<String>,
        operation: impl Into<String>,
        f: F,
    ) -> T
    where
        F: FnOnce() -> T,
    {
        self.trace_op(element_id, operation, f)
    }

    /// Execute a fallible closure `f`, recording `outcome = "ok"` on `Ok` or
    /// `outcome = "error"`, `level = "error"`, `event = "op/failed"` on `Err`.
    ///
    /// @implements COM-3163
    /// @implements COM-3163.emit_multilang_runtime_trace
    pub fn trace_result<T, E, F>(
        &self,
        element_id: impl Into<String>,
        operation: impl Into<String>,
        f: F,
    ) -> Result<T, E>
    where
        E: std::fmt::Display,
        F: FnOnce() -> Result<T, E>,
    {
        let mut guard = self.span(element_id, operation);
        match f() {
            Ok(v) => {
                guard.finish();
                Ok(v)
            }
            Err(err) => {
                guard.set_error(err.to_string());
                guard.finish();
                Err(err)
            }
        }
    }

    /// Wait up to `timeout` for all currently queued events to be flushed by the worker thread.
    ///
    /// Returns `true` if flushed within `timeout` (or if in no-op mode), `false` on timeout.
    pub fn flush(&self, timeout: Duration) -> bool {
        if self.config.endpoint.is_noop() {
            return true;
        }
        let Ok(mut state) = self.shared.queue.lock() else {
            return false;
        };
        if state.closed && state.buffer.is_empty() && !state.in_flight {
            return true;
        }
        state.flush_requested = state.flush_requested.wrapping_add(1);
        let target = state.flush_requested;
        self.shared.worker_cv.notify_one();

        let deadline = Instant::now() + timeout;
        while state.flush_completed < target || !state.buffer.is_empty() || state.in_flight {
            let now = Instant::now();
            if now >= deadline {
                return false;
            }
            let remaining = deadline.saturating_duration_since(now);
            let Ok((next_state, wait_res)) = self.shared.flush_cv.wait_timeout(state, remaining)
            else {
                return false;
            };
            state = next_state;
            if wait_res.timed_out()
                && (state.flush_completed < target || !state.buffer.is_empty() || state.in_flight)
            {
                return false;
            }
        }
        true
    }

    /// Gracefully flush pending events (bounded by `shutdown_timeout`) and stop the worker thread.
    pub fn shutdown(&self) {
        if self.shared.stopped.swap(true, Ordering::AcqRel) {
            return;
        }
        if self.config.endpoint.is_noop() {
            return;
        }
        let _ = self.flush(self.config.shutdown_timeout);
        if let Ok(mut state) = self.shared.queue.lock() {
            state.closed = true;
            self.shared.worker_cv.notify_all();
        }
        if let Ok(mut handle_guard) = self.worker.lock()
            && let Some(handle) = handle_guard.take()
        {
            let _ = handle.join();
        }
    }
}

impl Drop for Tracer {
    fn drop(&mut self) {
        self.shutdown();
    }
}

/// RAII span guard created by [`Tracer::span`].
pub struct SpanGuard<'a> {
    tracer: &'a Tracer,
    element_id: String,
    operation: String,
    run_id: String,
    span_id: String,
    parent_span_id: Option<String>,
    started_at: Instant,
    outcome: String,
    level: String,
    event_kind: String,
    message: Option<String>,
    payload: Value,
    finished: bool,
}

impl<'a> SpanGuard<'a> {
    pub fn run_id(&self) -> &str {
        &self.run_id
    }

    pub fn span_id(&self) -> &str {
        &self.span_id
    }

    pub fn parent_span_id(&self) -> Option<&str> {
        self.parent_span_id.as_deref()
    }

    pub fn set_outcome(&mut self, outcome: impl Into<String>) -> &mut Self {
        self.outcome = outcome.into();
        self
    }

    pub fn set_level(&mut self, level: impl Into<String>) -> &mut Self {
        self.level = level.into();
        self
    }

    pub fn set_event_kind(&mut self, kind: impl Into<String>) -> &mut Self {
        self.event_kind = kind.into();
        self
    }

    pub fn set_message(&mut self, message: impl Into<String>) -> &mut Self {
        self.message = Some(message.into());
        self
    }

    pub fn set_payload(&mut self, payload: Value) -> &mut Self {
        self.payload = if payload.is_object() {
            payload
        } else {
            json!({ "value": payload })
        };
        self
    }

    pub fn set_error(&mut self, message: impl Into<String>) -> &mut Self {
        self.outcome = "error".to_owned();
        self.level = "error".to_owned();
        self.event_kind = "op/failed".to_owned();
        self.message = Some(message.into());
        self
    }

    /// Explicitly complete and emit this span.
    pub fn finish(mut self) {
        self.emit_once();
    }

    fn emit_once(&mut self) {
        if self.finished {
            return;
        }
        self.finished = true;

        SPAN_STACK.with(|stack| {
            let mut borrow = stack.borrow_mut();
            if borrow.last().is_some_and(|top| top.span_id == self.span_id) {
                borrow.pop();
            } else if let Some(pos) = borrow.iter().rposition(|s| s.span_id == self.span_id) {
                borrow.remove(pos);
            }
        });

        let duration_ms = self.started_at.elapsed().as_secs_f64() * 1000.0;
        let mut event = TraceEvent::new(
            self.element_id.clone(),
            self.operation.clone(),
            self.event_kind.clone(),
        )
        .with_level(self.level.clone())
        .with_outcome(self.outcome.clone())
        .with_duration_ms(duration_ms)
        .with_run_id(self.run_id.clone())
        .with_span_ids(self.span_id.clone(), self.parent_span_id.clone())
        .with_payload(self.payload.clone());

        if let Some(msg) = &self.message {
            event = event.with_message(msg.clone());
        }

        let _ = self.tracer.emit(event);
    }
}

impl Drop for SpanGuard<'_> {
    fn drop(&mut self) {
        self.emit_once();
    }
}

static GLOBAL_TRACER: OnceLock<Tracer> = OnceLock::new();

/// Initialize the process-wide global [`Tracer`] with an explicit [`TracerConfig`].
///
/// Returns `true` if initialized by this call, or `false` if already initialized.
pub fn init_global(config: TracerConfig) -> bool {
    GLOBAL_TRACER.set(Tracer::new(config)).is_ok()
}

/// Access the process-wide global [`Tracer`] (lazily initialized from environment variables).
pub fn global_tracer() -> &'static Tracer {
    GLOBAL_TRACER.get_or_init(Tracer::from_env)
}

/// Flush the global tracer up to `timeout`.
pub fn flush_global(timeout: Duration) -> bool {
    GLOBAL_TRACER
        .get()
        .map(|t| t.flush(timeout))
        .unwrap_or(true)
}

/// Convenience helper emitting a single canonical runtime trace event on the global tracer.
///
/// @implements COM-3163
/// @implements COM-3163.emit_multilang_runtime_trace
pub fn emit_multilang_runtime_trace(event: TraceEvent) -> bool {
    global_tracer().emit(event)
}

fn worker_loop(config: TracerConfig, shared: Arc<SharedState>) {
    loop {
        let (batch, flush_target, should_exit) = {
            let Ok(mut state) = shared.queue.lock() else {
                return;
            };
            while state.buffer.len() < config.batch_size
                && !state.closed
                && state.flush_requested == state.flush_completed
            {
                let Ok((next_state, wait_res)) =
                    shared.worker_cv.wait_timeout(state, config.flush_interval)
                else {
                    return;
                };
                state = next_state;
                if wait_res.timed_out() {
                    break;
                }
            }

            let count = state.buffer.len().min(config.batch_size);
            let mut batch = Vec::with_capacity(count);
            for _ in 0..count {
                if let Some(ev) = state.buffer.pop_front() {
                    batch.push(ev);
                }
            }
            if !batch.is_empty() {
                state.in_flight = true;
            }
            let flush_target = state.flush_requested;
            let should_exit = state.closed && state.buffer.is_empty();
            (batch, flush_target, should_exit)
        };

        if !batch.is_empty() {
            let count = batch.len() as u64;
            match send_batch(&config.endpoint, &batch, config.io_timeout) {
                Ok(()) => {
                    shared.delivered_events.fetch_add(count, Ordering::Relaxed);
                }
                Err(_) => {
                    shared.delivery_errors.fetch_add(1, Ordering::Relaxed);
                }
            }
        }

        if let Some(levels_endpoint) = resolve_trace_levels_endpoint(&config) {
            let needs_sync = shared
                .levels
                .lock()
                .map(|c| c.needs_sync(config.level_cache_ttl))
                .unwrap_or(false);
            if needs_sync {
                let _ = sync_trace_levels_from_http(&levels_endpoint, &config, &shared.levels);
            }
        }

        {
            let Ok(mut state) = shared.queue.lock() else {
                return;
            };
            state.in_flight = false;
            if state.buffer.is_empty() && flush_target > state.flush_completed {
                state.flush_completed = flush_target;
                shared.flush_cv.notify_all();
            } else if state.closed && state.buffer.is_empty() {
                state.flush_completed = state.flush_requested;
                shared.flush_cv.notify_all();
            }
        }

        if should_exit {
            return;
        }
    }
}

/// Synchronously deliver a batch of [`TraceEvent`]s to `endpoint`.
///
/// Exposed for testing and custom flush drivers; normal callers should use [`Tracer`].
pub fn send_batch(
    endpoint: &Endpoint,
    events: &[TraceEvent],
    timeout: Duration,
) -> Result<(), String> {
    if events.is_empty() {
        return Ok(());
    }
    match endpoint {
        Endpoint::Noop => Ok(()),
        Endpoint::FramedTcp { address, token } => {
            send_batch_framed_tcp(address, token, events, timeout)
        }
        Endpoint::Http(http) => send_batch_http(http, events, timeout),
    }
}

fn connect_with_timeout(address: &str, timeout: Duration) -> Result<TcpStream, String> {
    let addrs: Vec<SocketAddr> = address
        .to_socket_addrs()
        .map_err(|e| format!("resolve {address}: {e}"))?
        .collect();
    let mut last_err = None;
    for addr in addrs {
        match TcpStream::connect_timeout(&addr, timeout) {
            Ok(stream) => {
                let _ = stream.set_nodelay(true);
                let _ = stream.set_read_timeout(Some(timeout));
                let _ = stream.set_write_timeout(Some(timeout));
                return Ok(stream);
            }
            Err(e) => last_err = Some(e),
        }
    }
    Err(format!(
        "connect {address}: {}",
        last_err
            .map(|e| e.to_string())
            .unwrap_or_else(|| "no socket addresses".to_owned())
    ))
}

/// Wire transport matching `crates/tracestorage/src/receiver_transport.rs`:
/// 4-byte big-endian frame length + JSON `{"token", "request_id", "operations"}`.
fn send_batch_framed_tcp(
    address: &str,
    token: &str,
    events: &[TraceEvent],
    timeout: Duration,
) -> Result<(), String> {
    let request_id = format!("rust-sdk-{}", new_run_id());
    let payload = json!({
        "token": token,
        "request_id": request_id,
        "operations": events,
    });
    let body = serde_json::to_vec(&payload).map_err(|e| e.to_string())?;
    if body.len() > MAX_FRAME {
        return Err("trace batch exceeds 8MiB receiver frame limit".to_owned());
    }

    let mut stream = connect_with_timeout(address, timeout)?;
    stream
        .write_all(&(body.len() as u32).to_be_bytes())
        .map_err(|e| e.to_string())?;
    stream.write_all(&body).map_err(|e| e.to_string())?;
    stream.flush().map_err(|e| e.to_string())?;

    let mut len_buf = [0u8; 4];
    stream
        .read_exact(&mut len_buf)
        .map_err(|e| format!("read receiver ack length: {e}"))?;
    let resp_len = u32::from_be_bytes(len_buf) as usize;
    if resp_len > MAX_FRAME {
        return Err("receiver ack exceeds 8MiB frame limit".to_owned());
    }
    let mut resp_buf = vec![0u8; resp_len];
    stream
        .read_exact(&mut resp_buf)
        .map_err(|e| format!("read receiver ack body: {e}"))?;

    let ack: Result<Value, String> =
        serde_json::from_slice(&resp_buf).map_err(|e| format!("decode receiver ack: {e}"))?;
    ack.map(|_| ())
}

/// Minimal zero-dependency HTTP/1.1 JSON `POST` transport for `se-server` trace ingest.
fn send_batch_http(
    http: &HttpEndpoint,
    events: &[TraceEvent],
    timeout: Duration,
) -> Result<(), String> {
    let request_id = format!("rust-sdk-{}", new_run_id());
    let mut payload = json!({
        "request_id": request_id,
        "operations": events,
    });
    if let Some(token) = &http.token {
        payload["token"] = json!(token);
    }
    let body = serde_json::to_vec(&payload).map_err(|e| e.to_string())?;
    if body.len() > MAX_FRAME {
        return Err("trace batch exceeds 8MiB frame limit".to_owned());
    }

    let mut request = format!(
        "POST {} HTTP/1.1\r\nHost: {}:{}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n",
        http.path,
        http.host,
        http.port,
        body.len()
    );
    if let Some(token) = &http.token {
        request.push_str(&format!("Authorization: Bearer {token}\r\n"));
    }
    request.push_str("\r\n");

    let mut stream = connect_with_timeout(&http.socket_addr_string(), timeout)?;
    stream
        .write_all(request.as_bytes())
        .map_err(|e| e.to_string())?;
    stream.write_all(&body).map_err(|e| e.to_string())?;
    stream.flush().map_err(|e| e.to_string())?;

    let mut resp = Vec::new();
    let _ = stream.read_to_end(&mut resp);
    let status_line = resp
        .split(|&b| b == b'\n')
        .next()
        .and_then(|line| std::str::from_utf8(line).ok())
        .unwrap_or_default()
        .trim();
    let status_code = status_line
        .split_whitespace()
        .nth(1)
        .and_then(|code| code.parse::<u16>().ok())
        .ok_or_else(|| format!("invalid HTTP response status line: {status_line:?}"))?;
    if (200..300).contains(&status_code) {
        Ok(())
    } else {
        Err(format!("HTTP trace ingest returned status {status_code}"))
    }
}

fn parse_levels_http_endpoint(url: &str, token: Option<String>) -> Option<HttpEndpoint> {
    let trimmed = url.trim();
    let rest = trimmed.strip_prefix("http://")?;
    let has_explicit_path = rest.find('/').is_some_and(|idx| &rest[idx..] != "/");
    let mut ep = HttpEndpoint::parse(trimmed, token)?;
    if !has_explicit_path {
        ep.path = DEFAULT_TRACE_LEVELS_PATH.to_owned();
    }
    Some(ep)
}

fn derive_levels_path(ingest_path: &str) -> String {
    let without_query = ingest_path.split('?').next().unwrap_or(ingest_path);
    let trimmed = without_query.trim_end_matches('/');
    if let Some(prefix) = trimmed.strip_suffix("/api/traces/ingest") {
        format!("{prefix}{DEFAULT_TRACE_LEVELS_PATH}")
    } else if let Some(prefix) = trimmed.strip_suffix("/api/traces") {
        format!("{prefix}{DEFAULT_TRACE_LEVELS_PATH}")
    } else {
        DEFAULT_TRACE_LEVELS_PATH.to_owned()
    }
}

fn attach_host_query(mut ep: HttpEndpoint, host: Option<&str>) -> HttpEndpoint {
    if let Some(raw_host) = host {
        let trimmed = raw_host.trim();
        if !trimmed.is_empty() {
            let has_host_param = ep
                .path
                .split_once('?')
                .is_some_and(|(_, q)| q.split('&').any(|kv| kv.starts_with("host=")));
            if !has_host_param {
                let sep = if ep.path.contains('?') { '&' } else { '?' };
                ep.path = format!("{}{sep}host={}", ep.path, url_encode_query(trimmed));
            }
        }
    }
    ep
}

fn read_ready_receiver_descriptor(project_root: &Path) -> Option<ReceiverDescriptor> {
    let descriptor_path = receiver_descriptor_path(project_root);
    let raw = fs::read(&descriptor_path).ok()?;
    let desc = serde_json::from_slice::<ReceiverDescriptor>(&raw).ok()?;
    if let Some(state) = desc.state.as_deref()
        && state != "ready"
    {
        return None;
    }
    Some(desc)
}

fn resolve_trace_levels_endpoint(config: &TracerConfig) -> Option<HttpEndpoint> {
    if let Some(explicit) = config
        .trace_levels_url
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
    {
        let token = match &config.endpoint {
            Endpoint::Http(http) => http.token.clone().or_else(env_token),
            Endpoint::FramedTcp { token, .. } if !token.is_empty() => Some(token.clone()),
            _ => config
                .project_root
                .as_deref()
                .and_then(read_ready_receiver_descriptor)
                .and_then(|d| d.token.filter(|t| !t.is_empty()))
                .or_else(env_token),
        };
        let ep = parse_levels_http_endpoint(explicit, token)?;
        return Some(attach_host_query(ep, config.host.as_deref()));
    }

    match &config.endpoint {
        Endpoint::Http(http) => {
            let mut levels = http.clone();
            levels.path = derive_levels_path(&http.path);
            Some(attach_host_query(levels, config.host.as_deref()))
        }
        Endpoint::FramedTcp {
            token: tcp_token, ..
        } => {
            let project_root = config.project_root.as_deref()?;
            let desc = read_ready_receiver_descriptor(project_root)?;
            let token = desc
                .token
                .filter(|t| !t.is_empty())
                .or_else(|| (!tcp_token.is_empty()).then(|| tcp_token.clone()))
                .or_else(env_token);
            if let Some(raw_levels_url) = desc
                .trace_levels_url
                .as_deref()
                .or(desc.levels_url.as_deref())
                .map(str::trim)
                .filter(|s| !s.is_empty())
            {
                let ep = parse_levels_http_endpoint(raw_levels_url, token)?;
                return Some(attach_host_query(ep, config.host.as_deref()));
            }
            let ingest_url = desc
                .ingest_url
                .as_deref()
                .map(str::trim)
                .filter(|s| !s.is_empty())?;
            let mut ep = HttpEndpoint::parse(ingest_url, token)?;
            ep.path = derive_levels_path(&ep.path);
            Some(attach_host_query(ep, config.host.as_deref()))
        }
        Endpoint::Noop => None,
    }
}

fn url_encode_query(value: &str) -> String {
    let mut out = String::with_capacity(value.len());
    for byte in value.bytes() {
        if byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_' | b'.' | b'~') {
            out.push(byte as char);
        } else {
            use std::fmt::Write as _;
            let _ = write!(&mut out, "%{byte:02X}");
        }
    }
    out
}

fn decode_chunked_body(mut raw: &[u8]) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    loop {
        let line_end = raw
            .windows(2)
            .position(|w| w == b"\r\n")
            .ok_or_else(|| "malformed chunked response: missing chunk size CRLF".to_owned())?;
        let size_line =
            std::str::from_utf8(&raw[..line_end]).map_err(|e| format!("chunk size utf8: {e}"))?;
        let size_hex = size_line.split(';').next().unwrap_or("").trim();
        let chunk_size = usize::from_str_radix(size_hex, 16)
            .map_err(|e| format!("invalid chunk size {size_hex:?}: {e}"))?;
        raw = &raw[line_end + 2..];
        if chunk_size == 0 {
            break;
        }
        if raw.len() < chunk_size + 2 {
            return Err("malformed chunked response: truncated chunk".to_owned());
        }
        out.extend_from_slice(&raw[..chunk_size]);
        raw = &raw[chunk_size + 2..];
    }
    Ok(out)
}

fn sync_trace_levels_from_http(
    endpoint: &HttpEndpoint,
    config: &TracerConfig,
    levels: &Mutex<TraceLevelCache>,
) -> Result<usize, String> {
    let result: Result<Vec<(String, String, Duration)>, String> = (|| {
        let mut request = format!(
            "GET {} HTTP/1.1\r\nHost: {}:{}\r\nAccept: application/json\r\nConnection: close\r\n",
            endpoint.path, endpoint.host, endpoint.port
        );
        if let Some(token) = &endpoint.token {
            request.push_str(&format!("Authorization: Bearer {token}\r\n"));
        }
        if let Some(project_root) = &config.project_root {
            request.push_str(&format!(
                "X-Project-Path: {}\r\n",
                project_root.to_string_lossy()
            ));
        }
        request.push_str("\r\n");

        let mut stream = connect_with_timeout(&endpoint.socket_addr_string(), config.io_timeout)?;
        stream
            .write_all(request.as_bytes())
            .map_err(|e| e.to_string())?;
        stream.flush().map_err(|e| e.to_string())?;

        let mut resp = Vec::new();
        stream
            .take(MAX_FRAME as u64)
            .read_to_end(&mut resp)
            .map_err(|e| e.to_string())?;

        let header_end = resp
            .windows(4)
            .position(|w| w == b"\r\n\r\n")
            .ok_or_else(|| "invalid HTTP response: missing header terminator".to_owned())?;
        let header_text = std::str::from_utf8(&resp[..header_end]).unwrap_or_default();
        let status_line = header_text.lines().next().unwrap_or_default().trim();
        let status_code = status_line
            .split_whitespace()
            .nth(1)
            .and_then(|code| code.parse::<u16>().ok())
            .ok_or_else(|| format!("invalid HTTP response status line: {status_line:?}"))?;
        if !(200..300).contains(&status_code) {
            return Err(format!("HTTP trace levels returned status {status_code}"));
        }

        let is_chunked = header_text.lines().skip(1).any(|line| {
            line.split_once(':').is_some_and(|(k, v)| {
                k.trim().eq_ignore_ascii_case("transfer-encoding")
                    && v.to_ascii_lowercase().contains("chunked")
            })
        });
        let raw_body = &resp[header_end + 4..];
        let decoded_body;
        let body_slice: &[u8] = if is_chunked {
            decoded_body = decode_chunked_body(raw_body)?;
            &decoded_body
        } else {
            raw_body
        };

        let payload: Value =
            serde_json::from_slice(body_slice).map_err(|e| format!("decode trace levels: {e}"))?;
        let now_ms = Utc::now().timestamp_millis();
        Ok(parse_trace_levels_payload(
            &payload,
            config.host.as_deref(),
            config.level_cache_ttl,
            now_ms,
        ))
    })();

    match result {
        Ok(parsed) => {
            let count = parsed.len();
            if let Ok(mut cache) = levels.lock() {
                cache.replace_remote(parsed);
            }
            Ok(count)
        }
        Err(err) => {
            if let Ok(mut cache) = levels.lock() {
                cache.mark_sync_attempt();
            }
            Err(err)
        }
    }
}

fn compute_entry_ttl(row: &Value, default_ttl: Duration, now_ms: i64) -> Option<Duration> {
    let mut ttl = default_ttl;
    if let Some(expires_ms) = row
        .get("ttl_expires_ms")
        .or_else(|| row.get("expires_ms"))
        .and_then(Value::as_i64)
    {
        let remaining_ms = expires_ms - now_ms;
        if remaining_ms <= 0 {
            return None;
        }
        let server_ttl = Duration::from_millis(remaining_ms as u64);
        if default_ttl.is_zero() || server_ttl < default_ttl {
            ttl = server_ttl;
        }
    }
    Some(ttl)
}

fn parse_trace_levels_payload(
    payload: &Value,
    target_host: Option<&str>,
    default_ttl: Duration,
    now_ms: i64,
) -> Vec<(String, String, Duration)> {
    let target_host = target_host.map(str::trim).filter(|h| !h.is_empty());

    let array_items = payload
        .as_array()
        .or_else(|| payload.get("overrides").and_then(Value::as_array))
        .or_else(|| payload.get("entries").and_then(Value::as_array))
        .or_else(|| payload.get("levels").and_then(Value::as_array));

    let has_nonempty_levels_map = payload
        .get("levels")
        .and_then(Value::as_object)
        .is_some_and(|m| !m.is_empty());

    if let Some(rows) = array_items
        && (!rows.is_empty() || !has_nonempty_levels_map)
    {
        let mut by_element: HashMap<String, (String, Duration)> = HashMap::new();
        let mut order: Vec<String> = Vec::new();
        for row in rows {
            let Some(raw_el) = row
                .get("element")
                .or_else(|| row.get("element_id"))
                .and_then(Value::as_str)
            else {
                continue;
            };
            let element_id = raw_el.trim();
            if element_id.is_empty() {
                continue;
            }
            if let Some(target) = target_host
                && let Some(row_host) = row
                    .get("host")
                    .and_then(Value::as_str)
                    .map(str::trim)
                    .filter(|h| !h.is_empty())
                && row_host != "*"
                && row_host != target
            {
                continue;
            }
            let Some(level_str) = row.get("level").and_then(Value::as_str) else {
                continue;
            };
            let Some(norm) = normalize_level(level_str) else {
                continue;
            };
            let Some(ttl) = compute_entry_ttl(row, default_ttl, now_ms) else {
                continue;
            };
            let new_rank = level_rank(norm).unwrap_or(0);
            match by_element.get(element_id) {
                Some((existing_lvl, existing_ttl)) => {
                    let existing_rank = level_rank(existing_lvl).unwrap_or(0);
                    if new_rank > existing_rank
                        || (new_rank == existing_rank && ttl > *existing_ttl)
                    {
                        by_element.insert(element_id.to_owned(), (norm.to_owned(), ttl));
                    }
                }
                None => {
                    order.push(element_id.to_owned());
                    by_element.insert(element_id.to_owned(), (norm.to_owned(), ttl));
                }
            }
        }
        return order
            .into_iter()
            .filter_map(|el| by_element.remove(&el).map(|(lvl, ttl)| (el, lvl, ttl)))
            .collect();
    }

    let mut updates = Vec::new();
    if let Some(map) = payload
        .get("levels")
        .and_then(Value::as_object)
        .or_else(|| payload.get("overrides").and_then(Value::as_object))
    {
        for (element_id, val) in map {
            let trimmed_el = element_id.trim();
            if trimmed_el.is_empty() {
                continue;
            }
            if let Some(level_str) = val.as_str() {
                if let Some(norm) = normalize_level(level_str) {
                    updates.push((trimmed_el.to_owned(), norm.to_owned(), default_ttl));
                }
            } else if val.is_object()
                && let Some(level_str) = val.get("level").and_then(Value::as_str)
                && let Some(norm) = normalize_level(level_str)
                && let Some(ttl) = compute_entry_ttl(val, default_ttl, now_ms)
            {
                updates.push((trimmed_el.to_owned(), norm.to_owned(), ttl));
            }
        }
    }

    updates
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::net::TcpListener;

    implements_module!("COM-3163");

    #[test]
    fn implements_module_macro_exports_ids() {
        assert_eq!(__SPEC_EDITOR_IMPLEMENTS, &["COM-3163"]);
    }

    #[test]
    fn canonical_trace_event_serialization() {
        let span = new_span_id();
        let parent = new_span_id();
        let run = new_run_id();
        assert_eq!(span.len(), 16);
        assert!(span.bytes().all(|b| b.is_ascii_hexdigit()));
        assert_eq!(run.len(), 32);
        assert!(run.bytes().all(|b| b.is_ascii_hexdigit()));

        let ev = TraceEvent::new("COM-3163", "emit_multilang_runtime_trace", "op/finished")
            .with_level("info")
            .with_outcome("ok")
            .with_duration_ms(1.25)
            .with_run_id(run.clone())
            .with_span_ids(span.clone(), Some(parent.clone()))
            .with_host("HOST-test")
            .with_payload(json!({"lang": "rust", "count": 2}));

        let value = serde_json::to_value(&ev).unwrap();
        assert_eq!(value["element_id"], "COM-3163");
        assert_eq!(value["operation"], "emit_multilang_runtime_trace");
        assert_eq!(value["event"], "op/finished");
        assert_eq!(value["level"], "info");
        assert_eq!(value["outcome"], "ok");
        assert_eq!(value["duration_ms"], 1.25);
        assert_eq!(value["run_id"], run);
        assert_eq!(value["span_id"], span);
        assert_eq!(value["parent_span_id"], parent);
        assert_eq!(value["host"], "HOST-test");
        assert_eq!(value["source"], "rust-sdk");
        assert_eq!(value["payload"]["lang"], "rust");
        assert!(value["ts"].as_str().is_some_and(|s| s.contains('T')));
    }

    #[test]
    fn noop_fallback_never_blocks_or_panics() {
        let tracer = Tracer::noop();
        assert!(tracer.is_noop());
        assert!(!tracer.emit(TraceEvent::new("COM-3163", "op", "op/finished")));
        let res = tracer.trace_op("COM-3163", "compute", || 42);
        assert_eq!(res, 42);
        assert!(tracer.flush(Duration::from_millis(50)));
        assert_eq!(tracer.delivered_events(), 0);
        assert_eq!(tracer.dropped_events(), 0);
    }

    #[test]
    fn discover_receiver_json_from_project_dir() {
        let tmp = env::temp_dir().join(format!("se-trace-sdk-disc-{}", new_run_id()));
        let dir = tmp.join("runtime").join("tracestorage");
        fs::create_dir_all(&dir).unwrap();
        let desc = json!({
            "version": 1,
            "project": tmp.to_string_lossy(),
            "state": "ready",
            "mode": "receiver",
            "address": "127.0.0.1:43210",
            "token": "deadbeef"
        });
        fs::write(
            dir.join("receiver.json"),
            serde_json::to_vec(&desc).unwrap(),
        )
        .unwrap();

        let ep = Endpoint::discover_from_project(&tmp);
        assert_eq!(
            ep,
            Endpoint::FramedTcp {
                address: "127.0.0.1:43210".to_owned(),
                token: "deadbeef".to_owned(),
            }
        );

        // Non-ready descriptor degrades safely to Noop.
        let stopping = json!({
            "version": 1,
            "state": "stopped",
            "address": "127.0.0.1:43210",
            "token": "deadbeef"
        });
        fs::write(
            dir.join("receiver.json"),
            serde_json::to_vec(&stopping).unwrap(),
        )
        .unwrap();
        assert!(Endpoint::discover_from_project(&tmp).is_noop());

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn framed_tcp_transport_delivers_nested_spans() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let addr = listener.local_addr().unwrap().to_string();
        let expected_token = "tok-secret-123".to_owned();
        let received = Arc::new(Mutex::new(Vec::<Value>::new()));
        let received_server = Arc::clone(&received);
        let token_server = expected_token.clone();

        let server_thread = thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut len_buf = [0u8; 4];
            socket.read_exact(&mut len_buf).unwrap();
            let len = u32::from_be_bytes(len_buf) as usize;
            let mut body = vec![0u8; len];
            socket.read_exact(&mut body).unwrap();
            let req: Value = serde_json::from_slice(&body).unwrap();
            assert_eq!(req["token"], token_server);
            assert!(req["request_id"].as_str().is_some());
            received_server
                .lock()
                .unwrap()
                .extend(req["operations"].as_array().unwrap().clone());

            let ack = serde_json::to_vec(&Ok::<Value, String>(json!({"accepted": 2}))).unwrap();
            socket.write_all(&(ack.len() as u32).to_be_bytes()).unwrap();
            socket.write_all(&ack).unwrap();
        });

        let mut cfg = TracerConfig::from_framed_tcp(addr, expected_token);
        cfg.batch_size = 2;
        cfg.flush_interval = Duration::from_secs(60);
        cfg.host = Some("HOST-rust-unit".to_owned());
        let tracer = Tracer::new(cfg);

        let result = tracer.implements("COM-3163", "outer_op", || {
            tracer.trace_op("COM-3163", "inner_op", || "nested-ok")
        });
        assert_eq!(result, "nested-ok");
        assert!(tracer.flush(Duration::from_secs(2)));
        tracer.shutdown();
        server_thread.join().unwrap();

        let events = received.lock().unwrap();
        assert_eq!(events.len(), 2);
        // Inner finishes first, then outer.
        let inner = &events[0];
        let outer = &events[1];
        assert_eq!(inner["operation"], "inner_op");
        assert_eq!(outer["operation"], "outer_op");
        assert_eq!(inner["run_id"], outer["run_id"]);
        assert_eq!(inner["parent_span_id"], outer["span_id"]);
        assert!(outer["parent_span_id"].is_null());
        assert_eq!(inner["outcome"], "ok");
        assert_eq!(outer["outcome"], "ok");
        assert_eq!(inner["host"], "HOST-rust-unit");
        assert!(inner["duration_ms"].as_f64().unwrap() >= 0.0);
        assert_eq!(tracer.delivered_events(), 2);
        assert_eq!(tracer.delivery_errors(), 0);
    }

    #[test]
    fn http_ingest_transport_delivers_ok_and_error_results() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let captured_headers = Arc::new(Mutex::new(String::new()));
        let captured_body = Arc::new(Mutex::new(Value::Null));
        let headers_srv = Arc::clone(&captured_headers);
        let body_srv = Arc::clone(&captured_body);

        let server_thread = thread::spawn(move || {
            let (mut socket, _) = listener.accept().unwrap();
            let mut raw = Vec::new();
            let mut buf = [0u8; 4096];
            loop {
                let n = socket.read(&mut buf).unwrap();
                if n == 0 {
                    break;
                }
                raw.extend_from_slice(&buf[..n]);
                if let Some(pos) = raw.windows(4).position(|w| w == b"\r\n\r\n") {
                    let header_text = String::from_utf8_lossy(&raw[..pos]).into_owned();
                    let content_len: usize = header_text
                        .lines()
                        .find_map(|line| {
                            let (k, v) = line.split_once(':')?;
                            if k.eq_ignore_ascii_case("content-length") {
                                v.trim().parse().ok()
                            } else {
                                None
                            }
                        })
                        .unwrap_or(0);
                    let body_start = pos + 4;
                    while raw.len() < body_start + content_len {
                        let m = socket.read(&mut buf).unwrap();
                        if m == 0 {
                            break;
                        }
                        raw.extend_from_slice(&buf[..m]);
                    }
                    *headers_srv.lock().unwrap() = header_text;
                    *body_srv.lock().unwrap() =
                        serde_json::from_slice(&raw[body_start..body_start + content_len]).unwrap();
                    break;
                }
            }
            socket
                .write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 11\r\nConnection: close\r\n\r\n{\"ok\":true}")
                .unwrap();
        });

        let url = format!("http://127.0.0.1:{port}/api/traces");
        let mut cfg = TracerConfig::from_http_url(&url, Some("bearer-xyz".to_owned()));
        cfg.batch_size = 2;
        cfg.flush_interval = Duration::from_secs(60);
        let tracer = Tracer::new(cfg);

        let ok_res: Result<i32, &str> = tracer.trace_result("COM-3163", "ok_op", || Ok(7));
        assert_eq!(ok_res, Ok(7));
        let err_res: Result<i32, &str> = tracer.trace_result("COM-3163", "fail_op", || Err("boom"));
        assert_eq!(err_res, Err("boom"));

        assert!(tracer.flush(Duration::from_secs(2)));
        tracer.shutdown();
        server_thread.join().unwrap();

        let headers = captured_headers.lock().unwrap();
        assert!(headers.starts_with("POST /api/traces HTTP/1.1"));
        assert!(headers.contains("Authorization: Bearer bearer-xyz"));

        let body = captured_body.lock().unwrap();
        let ops = body["operations"].as_array().unwrap();
        assert_eq!(ops.len(), 2);
        assert_eq!(ops[0]["operation"], "ok_op");
        assert_eq!(ops[0]["outcome"], "ok");
        assert_eq!(ops[0]["event"], "op/finished");
        assert_eq!(ops[1]["operation"], "fail_op");
        assert_eq!(ops[1]["outcome"], "error");
        assert_eq!(ops[1]["level"], "error");
        assert_eq!(ops[1]["event"], "op/failed");
        assert_eq!(ops[1]["message"], "boom");
    }

    #[test]
    fn bounded_ring_buffer_drops_without_blocking_when_receiver_down() {
        // Connect to an unbound port (immediately refused) with tiny queue capacity.
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let closed_addr = listener.local_addr().unwrap().to_string();
        drop(listener);

        let mut cfg = TracerConfig::from_framed_tcp(closed_addr, "tok");
        cfg.queue_capacity = 4;
        cfg.batch_size = 4;
        cfg.flush_interval = Duration::from_secs(60);
        cfg.io_timeout = Duration::from_millis(100);
        cfg.shutdown_timeout = Duration::from_millis(150);

        let tracer = Tracer::new(cfg);
        for i in 0..20 {
            let _ = tracer.emit(TraceEvent::new(
                "COM-3163",
                format!("op_{i}"),
                "op/finished",
            ));
        }
        // Must have bounded memory and never blocked; either dropped or failed delivery safely.
        assert!(tracer.dropped_events() > 0 || tracer.delivery_errors() > 0);
        tracer.shutdown();
    }

    #[test]
    fn reentrancy_guard_prevents_recursive_emit() {
        let tracer = Tracer::new(TracerConfig::from_framed_tcp("127.0.0.1:1", "tok"));
        let _guard = ReentrancyGuard::enter();
        assert!(!tracer.emit(TraceEvent::new("COM-3163", "recursive", "op/finished")));
        drop(_guard);
        // After guard drops, emit is accepted again.
        assert!(tracer.emit(TraceEvent::new("COM-3163", "after", "op/finished")));
    }

    #[test]
    fn http_endpoint_url_parsing() {
        let parsed = HttpEndpoint::parse("http://127.0.0.1:9000/v1/traces", Some("t".into()))
            .expect("valid URL");
        assert_eq!(parsed.host, "127.0.0.1");
        assert_eq!(parsed.port, 9000);
        assert_eq!(parsed.path, "/v1/traces");
        assert_eq!(parsed.token.as_deref(), Some("t"));

        let default_path = HttpEndpoint::parse("http://localhost:8080", None).expect("valid URL");
        assert_eq!(default_path.path, "/api/traces");

        assert!(HttpEndpoint::parse("https://example.com", None).is_none());
        assert!(HttpEndpoint::parse("http://", None).is_none());
    }

    #[test]
    fn trace_level_filtering_and_ttl_expiry_in_emit() {
        let mut cfg = TracerConfig::from_framed_tcp("127.0.0.1:1", "tok");
        cfg.default_level = "info".to_owned();
        cfg.level_cache_ttl = Duration::from_millis(80);
        let tracer = Tracer::new(cfg);

        // Default "info" allows info/error, suppresses debug.
        assert!(tracer.emit(TraceEvent::new("EL-DEF", "op", "op/finished").with_level("info")));
        assert!(!tracer.emit(TraceEvent::new("EL-DEF", "op", "op/finished").with_level("debug")));
        assert_eq!(tracer.suppressed_events(), 1);

        // "off" suppresses even error events.
        tracer.set_trace_level("EL-OFF", "off", None);
        assert!(!tracer.emit(TraceEvent::new("EL-OFF", "op", "op/failed").with_level("error")));
        assert_eq!(tracer.suppressed_events(), 2);

        // "debug" allows debug, suppresses trace.
        tracer.set_trace_level("EL-DBG", "debug", None);
        assert!(tracer.emit(TraceEvent::new("EL-DBG", "op", "op/finished").with_level("debug")));
        assert!(!tracer.emit(TraceEvent::new("EL-DBG", "op", "op/finished").with_level("trace")));
        assert_eq!(tracer.suppressed_events(), 3);

        // Invalid level is ignored.
        tracer.set_trace_level("EL-DEF", "bogus", None);
        assert_eq!(tracer.get_trace_level("EL-DEF"), "info");

        // After TTL expires, override reverts to default_level.
        thread::sleep(Duration::from_millis(100));
        assert_eq!(tracer.get_trace_level("EL-OFF"), "info");
        assert!(tracer.emit(TraceEvent::new("EL-OFF", "op", "op/finished").with_level("info")));
        tracer.shutdown();
    }

    #[test]
    fn sync_rust_trace_levels_http_and_local_cache() {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let port = listener.local_addr().unwrap().port();
        let hit_count = Arc::new(AtomicU64::new(0));
        let hits_srv = Arc::clone(&hit_count);
        let captured_path = Arc::new(Mutex::new(String::new()));
        let path_srv = Arc::clone(&captured_path);
        let captured_auth = Arc::new(Mutex::new(String::new()));
        let auth_srv = Arc::clone(&captured_auth);

        let server_thread = thread::spawn(move || {
            for idx in 0..2 {
                let (mut socket, _) = listener.accept().unwrap();
                let mut buf = [0u8; 2048];
                let n = socket.read(&mut buf).unwrap();
                let req = String::from_utf8_lossy(&buf[..n]);
                if idx == 0 {
                    let first_line = req.lines().next().unwrap_or_default().to_owned();
                    *path_srv.lock().unwrap() = first_line;
                    if let Some(line) = req
                        .lines()
                        .find(|l| l.to_ascii_lowercase().starts_with("authorization:"))
                    {
                        *auth_srv.lock().unwrap() = line.to_owned();
                    }
                }
                hits_srv.fetch_add(1, Ordering::SeqCst);
                let body = if idx == 0 {
                    r#"{"levels":{"EL-SYNC-OFF":"off","EL-SYNC-DBG":"debug"}}"#
                } else {
                    r#"{"levels":{"EL-SYNC-OFF":"info","EL-SYNC-DBG":"error"}}"#
                };
                let resp = format!(
                    "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                    body.len(),
                    body
                );
                socket.write_all(resp.as_bytes()).unwrap();
            }
        });

        let url = format!("http://127.0.0.1:{port}/api/traces");
        let mut cfg = TracerConfig::from_http_url(&url, Some("sync-tok".to_owned()));
        cfg.host = Some("HOST-rust-sync".to_owned());
        cfg.level_cache_ttl = Duration::from_millis(120);
        cfg.flush_interval = Duration::from_secs(60);
        cfg.io_timeout = Duration::from_millis(500);
        let tracer = Tracer::new(cfg);

        assert_eq!(tracer.sync_rust_trace_levels().unwrap(), 2);
        assert_eq!(hit_count.load(Ordering::SeqCst), 1);
        assert!(
            captured_path
                .lock()
                .unwrap()
                .starts_with("GET /api/traces/levels?host=HOST-rust-sync HTTP/1.1")
        );
        assert_eq!(
            *captured_auth.lock().unwrap(),
            "Authorization: Bearer sync-tok"
        );

        // Multiple lookups and emits must hit local cache only (no extra HTTP requests).
        for _ in 0..5 {
            assert_eq!(tracer.get_trace_level("EL-SYNC-OFF"), "off");
            assert_eq!(tracer.get_trace_level("EL-SYNC-DBG"), "debug");
            tracer.maybe_sync_trace_levels();
        }
        assert!(
            !tracer.emit(TraceEvent::new("EL-SYNC-OFF", "op", "op/finished").with_level("error"))
        );
        assert!(
            tracer.emit(TraceEvent::new("EL-SYNC-DBG", "op", "op/finished").with_level("debug"))
        );
        assert_eq!(hit_count.load(Ordering::SeqCst), 1);

        // After TTL elapses, maybe_sync_trace_levels refreshes overrides from se-server.
        thread::sleep(Duration::from_millis(140));
        tracer.maybe_sync_trace_levels();
        assert_eq!(hit_count.load(Ordering::SeqCst), 2);
        assert_eq!(tracer.get_trace_level("EL-SYNC-OFF"), "info");
        assert_eq!(tracer.get_trace_level("EL-SYNC-DBG"), "error");

        tracer.shutdown();
        server_thread.join().unwrap();
    }

    #[test]
    fn sync_rust_trace_levels_parses_observation_config_rows() {
        let now_ms = 1_000_000i64;
        let payload = json!([
            {
                "element": "EL-MATCH",
                "host": "HOST-a",
                "level": "debug",
                "flag": true,
                "ttl_expires_ms": now_ms + 2_000
            },
            {
                "element": "EL-OTHER-HOST",
                "host": "HOST-b",
                "level": "trace",
                "flag": false,
                "ttl_expires_ms": null
            },
            {
                "element": "EL-EXPIRED",
                "host": "HOST-a",
                "level": "error",
                "flag": false,
                "ttl_expires_ms": now_ms - 1
            }
        ]);

        let parsed =
            parse_trace_levels_payload(&payload, Some("HOST-a"), Duration::from_secs(5), now_ms);
        assert_eq!(parsed.len(), 1);
        assert_eq!(parsed[0].0, "EL-MATCH");
        assert_eq!(parsed[0].1, "debug");
        assert_eq!(parsed[0].2, Duration::from_secs(2));
    }

    #[test]
    fn sync_rust_trace_levels_noop_and_unreachable_never_block() {
        let noop = Tracer::noop();
        assert_eq!(noop.sync_rust_trace_levels().unwrap(), 0);
        noop.maybe_sync_trace_levels();

        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let closed_port = listener.local_addr().unwrap().port();
        drop(listener);

        let url = format!("http://127.0.0.1:{closed_port}/api/traces");
        let mut cfg = TracerConfig::from_http_url(&url, None);
        cfg.io_timeout = Duration::from_millis(150);
        cfg.flush_interval = Duration::from_secs(60);
        cfg.shutdown_timeout = Duration::from_millis(150);
        let tracer = Tracer::new(cfg);

        assert!(tracer.sync_rust_trace_levels().is_err());
        tracer.maybe_sync_trace_levels();
        assert_eq!(tracer.get_trace_level("EL-ANY"), "info");
        assert!(tracer.emit(TraceEvent::new("EL-ANY", "op", "op/finished")));
        tracer.shutdown();
    }

    #[test]
    fn sync_rust_trace_levels_discovers_project_receiver_json_and_replaces_removed_overrides() {
        let levels_listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let http_port = levels_listener.local_addr().unwrap().port();
        let tcp_listener = TcpListener::bind("127.0.0.1:0").unwrap();
        let tcp_addr = tcp_listener.local_addr().unwrap().to_string();
        drop(tcp_listener);

        let tmp = env::temp_dir().join(format!("se-trace-sdk-lvl-proj-{}", new_run_id()));
        let dir = tmp
            .join(".spec-editor")
            .join("runtime")
            .join("tracestorage");
        fs::create_dir_all(&dir).unwrap();
        let desc = json!({
            "version": 1,
            "project": tmp.to_string_lossy(),
            "state": "ready",
            "mode": "receiver",
            "address": tcp_addr,
            "token": "proj-token-abc",
            "ingest_url": format!("http://127.0.0.1:{http_port}/api/traces/ingest")
        });
        fs::write(
            dir.join("receiver.json"),
            serde_json::to_vec(&desc).unwrap(),
        )
        .unwrap();

        let captured_headers = Arc::new(Mutex::new(String::new()));
        let headers_srv = Arc::clone(&captured_headers);
        let server_thread = thread::spawn(move || {
            for idx in 0..2 {
                let (mut socket, _) = levels_listener.accept().unwrap();
                let mut buf = [0u8; 2048];
                let n = socket.read(&mut buf).unwrap();
                if idx == 0 {
                    *headers_srv.lock().unwrap() = String::from_utf8_lossy(&buf[..n]).into_owned();
                    let now_ms = Utc::now().timestamp_millis();
                    let body = serde_json::to_string(&json!({
                        "status": "ok",
                        "levels": { "EL-PROJ": "debug", "EL-LOCAL": "error" },
                        "overrides": [
                            {
                                "element": "EL-PROJ",
                                "host": "host-proj",
                                "level": "debug",
                                "flag": true,
                                "ttl_expires_ms": now_ms + 30_000
                            },
                            {
                                "element": "EL-LOCAL",
                                "host": "host-proj",
                                "level": "error",
                                "flag": true,
                                "ttl_expires_ms": null
                            }
                        ]
                    }))
                    .unwrap();
                    let resp = format!(
                        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n{:x}\r\n{}\r\n0\r\n\r\n",
                        body.len(),
                        body
                    );
                    socket.write_all(resp.as_bytes()).unwrap();
                } else {
                    let body = r#"{"status":"ok","levels":{},"overrides":[]}"#;
                    let resp = format!(
                        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
                        body.len(),
                        body
                    );
                    socket.write_all(resp.as_bytes()).unwrap();
                }
            }
        });

        let mut cfg = TracerConfig::from_project(&tmp);
        cfg.host = Some("host-proj".to_owned());
        cfg.level_cache_ttl = Duration::from_secs(5);
        cfg.flush_interval = Duration::from_secs(60);
        cfg.shutdown_timeout = Duration::from_millis(100);
        let tracer = Tracer::new(cfg);

        // Local override takes precedence over remote synced level.
        tracer.set_trace_level("EL-LOCAL", "warn", Some(Duration::from_secs(30)));

        assert_eq!(tracer.sync_rust_trace_levels().unwrap(), 2);
        let hdrs = captured_headers.lock().unwrap().clone();
        assert!(hdrs.starts_with("GET /api/traces/levels?host=host-proj HTTP/1.1"));
        assert!(hdrs.contains("Authorization: Bearer proj-token-abc"));
        assert!(hdrs.contains("X-Project-Path:"));

        assert_eq!(tracer.get_trace_level("EL-PROJ"), "debug");
        assert_eq!(tracer.get_trace_level("EL-LOCAL"), "warn");
        assert!(tracer.emit(TraceEvent::new("EL-PROJ", "op", "op/finished").with_level("debug")));

        // Second sync returns empty overrides: remote EL-PROJ reverts to default "info",
        // while local EL-LOCAL override remains "warn".
        assert_eq!(tracer.sync_rust_trace_levels().unwrap(), 0);
        assert_eq!(tracer.get_trace_level("EL-PROJ"), "info");
        assert_eq!(tracer.get_trace_level("EL-LOCAL"), "warn");
        assert!(!tracer.emit(TraceEvent::new("EL-PROJ", "op", "op/finished").with_level("debug")));

        tracer.shutdown();
        server_thread.join().unwrap();
        let _ = fs::remove_dir_all(&tmp);
    }
}
