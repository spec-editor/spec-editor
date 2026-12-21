//! One normalized store for journal, observation, search and audit records.
#[cfg(test)]
mod acceptance_tests;
mod batch;
pub mod codec;
mod compact;
mod compat;
mod compression;
#[cfg(test)]
mod compression_tests;
mod compression_upgrade;
pub mod content_migration;
mod history_ports;
mod identifiers;
pub mod journal;
mod journal_batch;
pub(crate) mod keys;
mod maintenance;
pub mod migration;
mod migration_retention;
pub mod migration_safety;
mod observation;
mod operation;
mod presence;
pub mod query;
mod reader_memory;
pub use reader_memory::{READER_CONTEXT_LIMIT, ReaderMemory, reader_memory_stats};
pub mod schema;
pub mod search_history;
mod selected;
pub(crate) mod time;
mod versions;
mod write;
mod writer;
mod writer_queue;
use crate::Result;
use chrono::{DateTime, Utc};
use rusqlite::{Connection, OpenFlags, OptionalExtension, params};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    path::{Path, PathBuf},
};
pub(crate) trait CachedQuery {
    fn cached_query_row<
        T,
        P: rusqlite::Params,
        F: FnOnce(&rusqlite::Row<'_>) -> rusqlite::Result<T>,
    >(
        &self,
        sql: &str,
        params: P,
        f: F,
    ) -> rusqlite::Result<T>;
    fn cached_execute<P: rusqlite::Params>(&self, sql: &str, params: P) -> rusqlite::Result<usize>;
}
impl CachedQuery for Connection {
    fn cached_query_row<
        T,
        P: rusqlite::Params,
        F: FnOnce(&rusqlite::Row<'_>) -> rusqlite::Result<T>,
    >(
        &self,
        sql: &str,
        params: P,
        f: F,
    ) -> rusqlite::Result<T> {
        self.prepare_cached(sql)?.query_row(params, f)
    }
    fn cached_execute<P: rusqlite::Params>(&self, sql: &str, params: P) -> rusqlite::Result<usize> {
        self.prepare_cached(sql)?.execute(params)
    }
}
pub const SCHEMA_VERSION: i64 = 4;
pub const BLOB_THRESHOLD: usize = 16 * 1024;
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Event {
    pub ts: String,
    pub host: String,
    pub element: String,
    pub operation: String,
    #[serde(default)]
    pub trace_id: Option<String>,
    #[serde(default)]
    pub span_id: Option<String>,
    #[serde(default)]
    pub parent_span: Option<String>,
    pub level: String,
    pub kind: String,
    pub event: String,
    #[serde(default)]
    pub duration_ms: Option<f64>,
    #[serde(default)]
    pub outcome: Option<String>,
    #[serde(default)]
    pub payload: Value,
    #[serde(default)]
    pub run_id: Option<String>,
    pub source: String,
    #[serde(default)]
    pub actor_user: Option<String>,
    #[serde(default)]
    pub subjects: Vec<String>,
    #[serde(default)]
    pub delivery: bool,
}
/// No owned strings or payloads: the resident hot index uses these headers only.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct IntegerHeader {
    pub id: i64,
    pub seq: i64,
    pub kind: i64,
    pub run: i64,
    pub agent: i64,
    /// Canonical epoch milliseconds, or MIN for exact-text lookup on demand.
    pub timestamp: i64,
}
#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub enum Class {
    Domain = 0,
    Telemetry = 1,
}
#[derive(Clone, Copy, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub enum Family {
    Other = 0,
    Element = 1,
    Task = 2,
    Run = 3,
    Llm = 4,
    Code = 5,
    Plan = 6,
    Gate = 7,
    Heartbeat = 8,
    Permit = 9,
    Tool = 10,
    Sweep = 11,
    Operation = 12,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Kind {
    pub class: Class,
    pub family: Family,
}
#[derive(Default)]
struct ReadDictionary {
    values: HashMap<String, HashMap<i64, String>>,
    len: usize,
}
pub struct Store {
    pub(crate) inline_runs: bool,
    pub(crate) conn: Connection,
    pub(crate) root: PathBuf,
    cache: HashMap<(String, String), i64>,
    read_cache: std::sync::Arc<std::sync::Mutex<ReadDictionary>>,
    salt: Vec<u8>,
    pub classifications: HashMap<String, Kind>,
    pub redacted: u64,
    kind_cache: HashMap<String, (i64, Kind)>,
    read_page: Option<batch::ReadPage>,
    compression: std::cell::RefCell<compression::Compression>,
    write_wait_ms: std::cell::Cell<u64>,
    write_ticket: std::cell::RefCell<Option<writer_queue::Ticket>>,
    fifo_admission: bool,
}
fn err(e: impl ToString) -> String {
    e.to_string()
}
/// Resolve the project's runtime directory under `.spec-editor/runtime`,
/// falling back to legacy top-level `<root>/runtime` when `.spec-editor/runtime`
/// does not yet exist and `<root>/runtime` is an existing directory.
///
/// @implements COM-3155
/// @implements COM-3155.resolve_native_runtime_dir
pub fn resolve_native_runtime_dir(root: &Path) -> PathBuf {
    let consolidated = root.join(".spec-editor").join("runtime");
    let legacy = root.join("runtime");
    if !consolidated.exists() && legacy.is_dir() {
        return legacy;
    }
    consolidated
}
/// @implements COM-3155
/// @implements COM-3155.resolve_native_runtime_dir
pub fn path(root: &Path) -> PathBuf {
    resolve_native_runtime_dir(root)
        .join("tracestorage")
        .join("events.sqlite")
}
pub fn level(s: &str) -> i64 {
    match s.to_ascii_lowercase().as_str() {
        "error" | "fatal" => 0,
        "warn" | "warning" => 1,
        "info" => 2,
        "debug" => 3,
        _ => 4,
    }
}
pub fn epoch(ts: &str) -> i64 {
    DateTime::parse_from_rfc3339(ts)
        .map(|v| v.timestamp_millis())
        .unwrap_or(0)
}
/// Pin WAL/SHM persistence and disable SQLite data mmap to avoid SIGBUS on external or cross-connection closes.
pub(crate) fn configure_wal_safety(conn: &Connection) -> Result<()> {
    let mut persist: std::ffi::c_int = 1;
    let rc = unsafe {
        rusqlite::ffi::sqlite3_file_control(
            conn.handle(),
            c"main".as_ptr(),
            rusqlite::ffi::SQLITE_FCNTL_PERSIST_WAL,
            &mut persist as *mut std::ffi::c_int as *mut std::ffi::c_void,
        )
    };
    if rc != rusqlite::ffi::SQLITE_OK && rc != rusqlite::ffi::SQLITE_NOTFOUND {
        return Err(format!(
            "sqlite3_file_control(SQLITE_FCNTL_PERSIST_WAL) failed: {rc}"
        ));
    }
    conn.execute_batch("PRAGMA mmap_size=0;").map_err(err)?;
    Ok(())
}

impl Store {
    pub fn create(root: &Path) -> Result<Self> {
        std::fs::create_dir_all(
            resolve_native_runtime_dir(root)
                .join("tracestorage")
                .join("blobs"),
        )
        .map_err(err)?;
        let fresh = !path(root).exists();
        let conn = Connection::open(path(root)).map_err(err)?;
        conn.set_prepared_statement_cache_capacity(64);
        // Point lookups must reuse their prepared plan. STAT4 otherwise
        // recompiles subjects/typed-table joins for each bound event id.
        conn.set_db_config(
            rusqlite::config::DbConfig::SQLITE_DBCONFIG_ENABLE_QPSG,
            true,
        )
        .map_err(err)?;
        conn.busy_timeout(std::time::Duration::from_secs(5))
            .map_err(err)?;
        conn.execute_batch(
            "PRAGMA journal_mode=WAL;PRAGMA synchronous=NORMAL;PRAGMA wal_autocheckpoint=10000;",
        )
        .map_err(err)?;
        configure_wal_safety(&conn)?;
        let old_import_index: Option<String> = conn
            .cached_query_row(
                "SELECT sql FROM sqlite_master WHERE name='imported_row'",
                [],
                |r| r.get(0),
            )
            .optional()
            .map_err(err)?;
        if old_import_index.is_some_and(|s| !s.contains("WHERE")) {
            conn.execute_batch("DROP INDEX imported_row").map_err(err)?;
        }
        for index in [
            "event_window",
            "event_trace",
            "event_agent",
            "event_partition",
            "event_partition_time",
        ] {
            let sql: Option<String> = conn
                .cached_query_row("SELECT sql FROM sqlite_master WHERE name=?", [index], |r| {
                    r.get(0)
                })
                .optional()
                .map_err(err)?;
            if sql.is_some_and(|s| !s.contains("WHERE")) {
                conn.execute_batch(&format!("DROP INDEX {index}"))
                    .map_err(err)?;
            }
        }
        conn.execute_batch("DROP INDEX IF EXISTS event_stream_sequence")
            .map_err(err)?;
        conn.execute_batch(include_str!("schema.sql"))
            .map_err(err)?;
        if fresh {
            conn.execute("INSERT INTO store_meta VALUES('inline_run_ids','1')", [])
                .map_err(err)?;
        }
        conn.execute_batch(include_str!("signals_schema.sql"))
            .map_err(err)?;
        conn.execute_batch(include_str!("compression_schema.sql"))
            .map_err(err)?;
        conn.cached_execute(
            "INSERT OR IGNORE INTO store_meta VALUES('schema',?)",
            [SCHEMA_VERSION.to_string()],
        )
        .map_err(err)?;
        if fresh {
            conn.cached_execute(
                "INSERT OR REPLACE INTO store_meta VALUES('writer_format_v2','1')",
                [],
            )
            .map_err(err)?;
        }
        let existing: Option<Vec<u8>> = conn
            .cached_query_row("SELECT value FROM store_meta WHERE key='salt'", [], |r| {
                r.get(0)
            })
            .optional()
            .map_err(err)?;
        let salt = if let Some(v) = existing {
            v
        } else {
            let mut b = vec![0u8; 32];
            getrandom::fill(&mut b).map_err(err)?;
            conn.cached_execute("INSERT INTO store_meta VALUES('salt',?)", [&b])
                .map_err(err)?;
            b
        };
        journal::register(&conn)?;
        Ok(Self {
            inline_runs: identifiers::enabled(&conn)?,
            conn,
            root: root.to_owned(),
            cache: HashMap::new(),
            read_cache: Default::default(),
            salt,
            classifications: HashMap::new(),
            redacted: 0,
            kind_cache: HashMap::new(),
            read_page: None,
            compression: Default::default(),
            write_wait_ms: std::cell::Cell::new(5000),
            write_ticket: Default::default(),
            fifo_admission: std::env::var("TRACESTORAGE_WRITER_ADMISSION")
                .is_ok_and(|s| s == "fifo"),
        })
    }
    pub fn open(root: &Path) -> Result<Self> {
        if !path(root).is_file() {
            return Err("tracestorage requires a completed migration".into());
        }
        let conn = Connection::open(path(root)).map_err(err)?;
        conn.set_prepared_statement_cache_capacity(64);
        conn.set_db_config(
            rusqlite::config::DbConfig::SQLITE_DBCONFIG_ENABLE_QPSG,
            true,
        )
        .map_err(err)?;
        conn.busy_timeout(std::time::Duration::from_secs(5))
            .map_err(err)?;
        let complete: Option<String> = conn
            .cached_query_row(
                "SELECT CAST(value AS TEXT) FROM store_meta WHERE key='migration_complete'",
                [],
                |r| r.get(0),
            )
            .optional()
            .map_err(err)?;
        if complete.as_deref() != Some("1") {
            return Err("tracestorage migration is incomplete".into());
        }
        conn.execute_batch(
            "PRAGMA foreign_keys=ON;PRAGMA synchronous=NORMAL;PRAGMA wal_autocheckpoint=10000;",
        )
        .map_err(err)?;
        configure_wal_safety(&conn)?;
        let salt = conn
            .cached_query_row("SELECT value FROM store_meta WHERE key='salt'", [], |r| {
                r.get(0)
            })
            .map_err(err)?;
        journal::register(&conn)?;
        Ok(Self {
            inline_runs: identifiers::enabled(&conn)?,
            conn,
            root: root.to_owned(),
            cache: HashMap::new(),
            read_cache: Default::default(),
            salt,
            classifications: HashMap::new(),
            redacted: 0,
            kind_cache: HashMap::new(),
            read_page: None,
            compression: Default::default(),
            write_wait_ms: std::cell::Cell::new(5000),
            write_ticket: Default::default(),
            fifo_admission: std::env::var("TRACESTORAGE_WRITER_ADMISSION")
                .is_ok_and(|s| s == "fifo"),
        })
    }
    pub fn open_fifo(root: &Path) -> Result<Self> {
        let mut store = Self::open(root)?;
        store.fifo_admission = true;
        Ok(store)
    }
    pub fn readonly(root: &Path) -> Result<Connection> {
        let c = Connection::open_with_flags(
            path(root),
            OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
        )
        .map_err(err)?;
        c.busy_timeout(std::time::Duration::from_secs(5))
            .map_err(err)?;
        configure_wal_safety(&c)?;
        Ok(c)
    }
    /// Independent read-only scan connection. No initialization or migration writes.
    pub(crate) fn scan_reader(root: &Path) -> Result<Self> {
        Self::page_reader(root, false)
    }
    /// Only offline maintenance may read an incomplete migration. Its caller
    /// owns the writer transaction before pinning independent readers.
    pub(super) fn page_reader(root: &Path, maintenance: bool) -> Result<Self> {
        let conn = Self::readonly(root)?;
        conn.set_prepared_statement_cache_capacity(64);
        conn.set_db_config(
            rusqlite::config::DbConfig::SQLITE_DBCONFIG_ENABLE_QPSG,
            true,
        )
        .map_err(err)?;
        reader_memory::configure(&conn)?;
        let complete: Option<String> = conn
            .cached_query_row(
                "SELECT CAST(value AS TEXT) FROM store_meta WHERE key='migration_complete'",
                [],
                |r| r.get(0),
            )
            .optional()
            .map_err(err)?;
        if !maintenance && complete.as_deref() != Some("1") {
            return Err("tracestorage migration is incomplete".into());
        }
        let salt = conn
            .cached_query_row("SELECT value FROM store_meta WHERE key='salt'", [], |r| {
                r.get(0)
            })
            .map_err(err)?;
        journal::register(&conn)?;
        Ok(Self {
            inline_runs: identifiers::enabled(&conn)?,
            conn,
            root: root.to_owned(),
            cache: HashMap::new(),
            read_cache: Default::default(),
            salt,
            classifications: HashMap::new(),
            redacted: 0,
            kind_cache: HashMap::new(),
            read_page: None,
            compression: Default::default(),
            write_wait_ms: std::cell::Cell::new(5000),
            write_ticket: Default::default(),
            fifo_admission: std::env::var("TRACESTORAGE_WRITER_ADMISSION")
                .is_ok_and(|s| s == "fifo"),
        })
    }
    pub fn finish_migration(&self) -> Result<()> {
        let payloads: i64 = self
            .conn
            .cached_query_row("SELECT COUNT(*) FROM payloads", [], |r| r.get(0))
            .map_err(err)?;
        let events: i64 = self
            .conn
            .cached_query_row("SELECT COUNT(*) FROM events", [], |r| r.get(0))
            .map_err(err)?;
        if events != payloads {
            return Err("migration divergence: event/payload counts differ".into());
        }
        let invalid: bool = self
            .conn
            .prepare_cached("PRAGMA foreign_key_check")
            .map_err(err)?
            .exists([])
            .map_err(err)?;
        if invalid {
            return Err("migration divergence: foreign-key verification failed".into());
        }
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO store_meta VALUES('schema',?)",
                [SCHEMA_VERSION.to_string()],
            )
            .map_err(err)?;
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO store_meta VALUES('writer_format_v2','1')",
                [],
            )
            .map_err(err)?;
        self.conn.cached_execute("INSERT OR IGNORE INTO store_meta(key,value) SELECT 'migration_journal_head',CAST(COALESCE(MAX(seq),0) AS TEXT) FROM events WHERE stream=0",[]).map_err(err)?;
        self.conn.cached_execute("INSERT OR IGNORE INTO store_meta(key,value) SELECT 'migration_runtime_head',CAST(COALESCE(MAX(seq),0) AS TEXT) FROM runtime_views",[]).map_err(err)?;

        self.conn.cached_execute("INSERT OR IGNORE INTO runtime_views SELECT id,seq FROM events WHERE stream=1 AND archived=0",[]).map_err(err)?;
        self.conn.cached_execute("INSERT OR REPLACE INTO store_meta(key,value) SELECT 'journal_actual_count',CAST(COUNT(*) AS TEXT) FROM events WHERE stream=0",[]).map_err(err)?;
        self.conn.cached_execute("INSERT OR REPLACE INTO store_meta(key,value) SELECT 'journal_expected_count',value FROM store_meta WHERE key='journal_actual_count'",[]).map_err(err)?;
        self.conn.cached_execute("INSERT OR REPLACE INTO store_meta(key,value) SELECT 'journal_watermark',CAST(COALESCE(MAX(seq),0) AS TEXT) FROM events WHERE stream=0",[]).map_err(err)?;
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO store_meta VALUES('migration_complete','1')",
                [],
            )
            .map_err(err)?;
        self.conn
            .execute_batch("PRAGMA wal_checkpoint(TRUNCATE);PRAGMA optimize;")
            .map_err(err)
    }
    pub(crate) fn allocate(&self, name: &str, baseline: i64) -> Result<i64> {
        self.conn
            .cached_execute(
                "INSERT INTO allocators VALUES(?,?) ON CONFLICT(name) DO UPDATE SET value=MAX(value,excluded.value)",
                params![name, baseline],
            )
            .map_err(err)?;
        self.conn.cached_query_row("UPDATE allocators SET value=value+1 WHERE name=? AND value<9223372036854775807 RETURNING value",[name],|r|r.get(0)).map_err(err)
    }
    pub fn begin(&self) -> Result<()> {
        if self.fifo_admission {
            let deadline = std::time::Instant::now()
                + std::time::Duration::from_millis(self.write_wait_ms.get().min(150));
            let ticket = writer_queue::Ticket::acquire(&self.root, deadline)?;
            *self.write_ticket.borrow_mut() = Some(ticket);
            writer::prepare_wait(
                deadline
                    .saturating_duration_since(std::time::Instant::now())
                    .as_millis() as u64,
            );
            self.conn
                .busy_handler(Some(writer::bounded_busy))
                .map_err(err)?;
        } else {
            self.conn
                .busy_timeout(std::time::Duration::from_millis(self.write_wait_ms.get()))
                .map_err(err)?;
        }
        let result = self
            .conn
            .execute_batch("BEGIN IMMEDIATE")
            .map_err(|e| format!("BEGIN IMMEDIATE: {e}"));
        if result.is_err() {
            self.write_ticket.borrow_mut().take();
        }
        result
    }
    pub fn commit(&self) -> Result<()> {
        let result = self.conn.execute_batch("COMMIT").map_err(err);
        if result.is_err() {
            let _ = self.conn.execute_batch("ROLLBACK");
        }
        self.write_ticket.borrow_mut().take();
        result
    }
    pub fn rollback(&mut self) {
        let _ = self.conn.execute_batch("ROLLBACK");
        self.write_ticket.borrow_mut().take();
        self.cache.clear();
        if let Ok(mut cache) = self.read_cache.lock() {
            *cache = ReadDictionary::default();
        }
        self.kind_cache.clear();
        *self.compression.borrow_mut() = Default::default();
    }
    pub fn intern(&mut self, table: &str, s: &str) -> Result<i64> {
        let key = (table.to_owned(), s.to_owned());
        if let Some(v) = self.cache.get(&key) {
            return Ok(*v);
        }
        let col = if table == "strings" {
            "value"
        } else if table == "accounts" {
            "alias"
        } else {
            "name"
        };
        let sql = format!("SELECT id FROM {table} WHERE {col}=?");
        let id = if let Some(id) = self
            .conn
            .cached_query_row(&sql, [s], |r| r.get(0))
            .optional()
            .map_err(err)?
        {
            id
        } else {
            self.conn
                .cached_execute(&format!("INSERT INTO {table}({col}) VALUES(?)"), [s])
                .map_err(err)?;
            self.conn.last_insert_rowid()
        };
        if self.cache.len() > 8192 {
            self.cache.clear()
        }
        self.cache.insert(key, id);
        Ok(id)
    }
    pub(crate) fn share_dictionary(&mut self, other: &Store) {
        self.read_cache = other.read_cache.clone();
    }
    pub fn text(&mut self, table: &str, id: i64) -> Result<String> {
        if let Some(v) = self
            .read_cache
            .lock()
            .map_err(err)?
            .values
            .get(table)
            .and_then(|values| values.get(&id))
        {
            return Ok(v.clone());
        }
        let col = if table == "strings" {
            "value"
        } else if table == "accounts" {
            "alias"
        } else if table == "timestamps" {
            "exact"
        } else {
            "name"
        };
        let v: String = self
            .conn
            .cached_query_row(
                &format!("SELECT {col} FROM {table} WHERE id=?"),
                [id],
                |r| r.get(0),
            )
            .map_err(err)?;
        // Stable dictionary names benefit from reuse; unique payload ids must
        // not turn an integer-header reader into an unbounded string cache.
        let mut cache = self.read_cache.lock().map_err(err)?;
        if cache.len < 16384
            && v.len() <= 128
            && !cache
                .values
                .get(table)
                .is_some_and(|values| values.contains_key(&id))
        {
            cache
                .values
                .entry(table.to_owned())
                .or_default()
                .insert(id, v.clone());
            cache.len += 1;
        }
        Ok(v)
    }
    pub fn compact(&mut self, v: &Value) -> Result<Vec<u8>> {
        let raw = codec::encode(v, &mut |s| self.intern("strings", s))?;
        self.compress_bytes(&raw)
    }
    pub fn expand(&mut self, b: &[u8]) -> Result<Value> {
        let raw = self.decompress_bytes(b)?;
        codec::decode(&raw, &mut |id| self.text("strings", id))
    }
    pub(crate) fn expand_selected(
        &mut self,
        b: &[u8],
        mask: &crate::fields::Fields,
    ) -> Result<Value> {
        let raw = self.decompress_bytes(b)?;
        codec::decode_selected(&raw, mask, &mut |id| self.text("strings", id))
    }
    pub fn alias(&mut self, s: &str) -> String {
        crate::privacy::alias(&self.salt, s)
    }
    pub fn sanitize(&mut self, v: &mut Value) {
        self.redacted += crate::privacy::sanitize(&self.salt, v);
    }
    pub fn now() -> String {
        Utc::now().to_rfc3339_opts(chrono::SecondsFormat::Millis, true)
    }
    pub fn classify(&mut self, name: &str) -> Result<(i64, Kind)> {
        if let Some(v) = self.kind_cache.get(name) {
            return Ok(v.clone());
        }
        if let Some((id, c, f)) = self
            .conn
            .cached_query_row(
                "SELECT id,class,family FROM kinds WHERE name=?",
                [name],
                |r| {
                    Ok((
                        r.get::<_, i64>(0)?,
                        r.get::<_, i64>(1)?,
                        r.get::<_, i64>(2)?,
                    ))
                },
            )
            .optional()
            .map_err(err)?
        {
            return Ok((
                id,
                Kind {
                    class: if c == 0 {
                        Class::Domain
                    } else {
                        Class::Telemetry
                    },
                    family: Family::from_id(f),
                },
            ));
        }
        let k = self.classifications.get(name).cloned().unwrap_or(Kind {
            class: Class::Domain,
            family: Family::Other,
        });
        if !self.classifications.contains_key(name) {
            self.conn
                .execute_batch(include_str!("signals_schema.sql"))
                .map_err(err)?;
            // A separate durable operator journal keeps this visible without
            // recursively classifying the signal or advancing business cursors.
            self.conn.cached_execute("INSERT OR IGNORE INTO operator_signals(kind,subject,ts,payload) VALUES('native-core/unclassified-kind',?,?,?)",params![name,Self::now(),json!({"kind":name,"class":"Domain","family":"Other","retention":"keep","reason":"not present in supplied classifications"}).to_string()]).map_err(err)?;
        }
        self.conn
            .cached_execute(
                "INSERT INTO kinds(name,class,family) VALUES(?,?,?)",
                params![name, k.class as i64, k.family as i64],
            )
            .map_err(err)?;
        let v = (self.conn.last_insert_rowid(), k);
        self.kind_cache.insert(name.to_owned(), v.clone());
        Ok(v)
    }
    pub fn operator_signals(&self, after: i64, limit: usize) -> Result<Value> {
        let exists: bool = self
            .conn
            .cached_query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='operator_signals')",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        if !exists {
            return Ok(json!([]));
        }
        let rows=self.conn.prepare_cached("SELECT seq,kind,subject,ts,payload FROM operator_signals WHERE seq>? ORDER BY seq LIMIT ?").map_err(err)?
            .query_map(params![after,limit.clamp(1,2000) as i64],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,String>(2)?,r.get::<_,String>(3)?,r.get::<_,String>(4)?))).map_err(err)?
            .collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
        rows.into_iter().map(|(seq,kind,subject,ts,payload)|Ok(json!({"seq":seq,"kind":kind,"subject":subject,"ts":ts,"payload":serde_json::from_str::<Value>(&payload).map_err(err)?}))).collect::<Result<Vec<_>>>().map(Value::Array)
    }
    pub fn timestamp(&mut self, ts: &str) -> Result<i64> {
        if let Some((_, id)) = time::shape(ts) {
            let key = ("timestamp-shape".into(), id.to_string());
            if self.cache.contains_key(&key) {
                return Ok(id);
            }
            self.conn
                .cached_execute(
                    "INSERT OR IGNORE INTO timestamps VALUES(?,0,?)",
                    params![id, format!("\0shape:{id}")],
                )
                .map_err(err)?;
            if self.cache.len() > 8192 {
                self.cache.clear()
            }
            self.cache.insert(key, id);
            return Ok(id);
        }
        if let Some(id) = self
            .conn
            .cached_query_row(
                "SELECT id FROM timestamps WHERE exact=? AND id<0",
                [ts],
                |r| r.get(0),
            )
            .optional()
            .map_err(err)?
        {
            return Ok(id);
        }
        let id: i64 = self
            .conn
            .cached_query_row(
                "SELECT COALESCE(MIN(id),0)-1 FROM timestamps WHERE id<0",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        self.conn
            .cached_execute(
                "INSERT INTO timestamps VALUES(?,?,?)",
                params![id, epoch(ts), ts],
            )
            .map_err(err)?;
        Ok(id)
    }
    pub fn migration_state(&self) -> Result<Value> {
        let mut state = serde_json::Map::new();
        for key in ["migration_journal_head", "migration_runtime_head", "schema"] {
            let value = self
                .conn
                .cached_query_row(
                    "SELECT CAST(value AS INTEGER) FROM store_meta WHERE key=?",
                    [key],
                    |r| r.get::<_, i64>(0),
                )
                .optional()
                .map_err(err)?
                .unwrap_or(0);
            state.insert(key.into(), json!(value));
        }
        Ok(Value::Object(state))
    }
    pub fn metadata(&self) -> Result<Value> {
        let mut tables = serde_json::Map::new();
        for t in [
            "events",
            "subjects",
            "strings",
            "kinds",
            "element_versions",
            "aggregates",
            "domain_fts",
        ] {
            let n: i64 = self
                .conn
                .cached_query_row(&format!("SELECT COUNT(*) FROM {t}"), [], |r| r.get(0))
                .map_err(err)?;
            tables.insert(t.into(), n.into());
        }
        let live: i64 = self
            .conn
            .cached_query_row(
                "SELECT COUNT(*) FROM events WHERE stream=0 AND archived=0",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        tables.insert("journal_live".into(), live.into());
        let schema: i64 = self
            .conn
            .query_row(
                "SELECT CAST(value AS INTEGER) FROM store_meta WHERE key='schema'",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        Ok(
            json!({"schema":schema,"counts":tables,"redacted":self.redacted,"inline_run_ids":self.inline_runs}),
        )
    }
}
impl Family {
    pub fn from_id(n: i64) -> Self {
        match n {
            1 => Self::Element,
            2 => Self::Task,
            3 => Self::Run,
            4 => Self::Llm,
            5 => Self::Code,
            6 => Self::Plan,
            7 => Self::Gate,
            8 => Self::Heartbeat,
            9 => Self::Permit,
            10 => Self::Tool,
            11 => Self::Sweep,
            12 => Self::Operation,
            _ => Self::Other,
        }
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn statement_journal_rolls_back_below_and_above_spill_threshold() {
        // A late constraint failure must undo earlier rows of this statement,
        // while preserving the surrounding transaction. Exercise journals on
        // both sides of the configured 128 KiB memory-to-disk threshold.
        for rows in [32, 1024] {
            let path = std::env::temp_dir().join(format!(
                "trace-statement-journal-{}-{}.sqlite",
                std::process::id(),
                crate::next_generation()
            ));
            let conn = Connection::open(&path).unwrap();
            conn.execute_batch(
                "PRAGMA journal_mode=WAL;
                 CREATE TABLE source(id INTEGER PRIMARY KEY, body BLOB);
                 CREATE TABLE target(id INTEGER PRIMARY KEY, body BLOB);
                 CREATE TRIGGER reject_last BEFORE UPDATE ON target
                   WHEN new.id=(SELECT MAX(id) FROM target)
                   BEGIN SELECT RAISE(ABORT,'late failure'); END;",
            )
            .unwrap();
            for id in 0..rows {
                conn.execute("INSERT INTO source VALUES(?,zeroblob(1024))", [id])
                    .unwrap();
            }
            conn.execute_batch("INSERT INTO target SELECT * FROM source; BEGIN;")
                .unwrap();
            // An earlier successful statement must survive ABORT.
            conn.execute("INSERT INTO source VALUES(?,zeroblob(1024))", [rows])
                .unwrap();
            assert!(
                conn.execute("UPDATE target SET body=randomblob(1024)", [])
                    .is_err()
            );
            let changed: i64 = conn
                .query_row(
                    "SELECT COUNT(*) FROM target WHERE body!=zeroblob(1024)",
                    [],
                    |r| r.get(0),
                )
                .unwrap();
            assert_eq!(changed, 0);
            conn.execute_batch("COMMIT").unwrap();
            let count: i64 = conn
                .query_row("SELECT COUNT(*) FROM source", [], |r| r.get(0))
                .unwrap();
            assert_eq!(count, rows + 1);
            drop(conn);
            std::fs::remove_file(path).unwrap();
        }
    }
    #[test]
    fn normalized_roundtrip_all_families_and_constants() {
        let root = std::env::temp_dir().join(format!(
            "trace-schema-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut store = Store::create(&root).unwrap();
        let rows = [
            (
                Family::Element,
                "element/changed",
                json!({"element_id":"E","before_hash":null,"after_hash":"f".repeat(64),"extra":[1,2]}),
            ),
            (
                Family::Task,
                "task/done",
                json!({"task_id":"p::t","plan_id":"p","role":null,"attempt":2}),
            ),
            (
                Family::Run,
                "run/end",
                json!({"run_id":"r","parent_run_id":"p"}),
            ),
            (
                Family::Llm,
                "llm/call-finished",
                json!({"prompt_tokens":2,"completion_tokens":3,"cost_usd":0.42,"account":"opaque-id"}),
            ),
            (
                Family::Code,
                "code/changed",
                json!({"commit":"a".repeat(40),"blob":"b".repeat(40),"path":"src/a.rs"}),
            ),
            (
                Family::Plan,
                "plan/applied",
                json!({"plan_id":"p","revision":1}),
            ),
            (
                Family::Gate,
                "gate/resolved",
                json!({"gate":"plan","request_id":"req"}),
            ),
            (
                Family::Heartbeat,
                "agent/heartbeat",
                json!({"role":"worker"}),
            ),
            (
                Family::Permit,
                "worker/permit-wait",
                json!({"role":"worker"}),
            ),
            (Family::Tool, "mcp/tool_called", json!({"tool":"search"})),
            (
                Family::Other,
                "test/other",
                serde_json::from_str(r#"{"huge":123456789012345678901234567890,"n":null}"#)
                    .unwrap(),
            ),
        ];
        for (n, (family, kind, mut payload)) in rows.into_iter().enumerate() {
            payload["project"] = json!("project");
            payload["copy"] = Value::Null;
            store.classifications.insert(
                kind.into(),
                Kind {
                    class: Class::Domain,
                    family,
                },
            );
            let v = json!({"seq":n+1,"ts":"2026-10-18T14:00:00.123456+00:00","kind":kind,"run_id":"r","parent_run_id":"p","agent":null,"env":"dev","elements":["E","E","other"],"payload":payload});
            store.begin().unwrap();
            let id = store
                .import_journal(v.clone(), "input", false, "E")
                .unwrap();
            store.commit().unwrap();
            assert_eq!(store.journal_event(id).unwrap(), v, "{kind}");
        }
        assert!(Store::open(&root).is_err());
        store.finish_migration().unwrap();
        assert!(Store::open(&root).is_ok());
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn privacy_aliases_are_stable_and_never_store_addresses() {
        let root = std::env::temp_dir().join(format!("trace-privacy-{}", crate::next_generation()));
        let mut s = Store::create(&root).unwrap();
        let mut v = json!({"account":"person@example.test","nested":["hello person@example.test"]});
        s.sanitize(&mut v);
        assert!(!v.to_string().contains("person@example.test"));
        assert!(
            v["nested"][0]
                .as_str()
                .unwrap()
                .contains(v["account"].as_str().unwrap())
        );
        assert_eq!(s.redacted, 2);
        drop(s);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn resolve_native_runtime_dir_prefers_consolidated_with_legacy_fallback() {
        let base = std::env::temp_dir().join(format!(
            "trace-runtime-dir-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let fresh = base.join("fresh");
        std::fs::create_dir_all(&fresh).unwrap();
        assert_eq!(
            resolve_native_runtime_dir(&fresh),
            fresh.join(".spec-editor").join("runtime")
        );
        assert_eq!(
            path(&fresh),
            fresh
                .join(".spec-editor")
                .join("runtime")
                .join("tracestorage")
                .join("events.sqlite")
        );

        let legacy = base.join("legacy");
        std::fs::create_dir_all(legacy.join("runtime")).unwrap();
        assert_eq!(resolve_native_runtime_dir(&legacy), legacy.join("runtime"));
        assert_eq!(
            path(&legacy),
            legacy
                .join("runtime")
                .join("tracestorage")
                .join("events.sqlite")
        );

        let both = base.join("both");
        std::fs::create_dir_all(both.join("runtime")).unwrap();
        std::fs::create_dir_all(both.join(".spec-editor").join("runtime")).unwrap();
        assert_eq!(
            resolve_native_runtime_dir(&both),
            both.join(".spec-editor").join("runtime")
        );
        assert_eq!(
            path(&both),
            both.join(".spec-editor")
                .join("runtime")
                .join("tracestorage")
                .join("events.sqlite")
        );

        std::fs::remove_dir_all(base).unwrap();
    }
    #[test]
    fn wal_safety_sets_persist_wal_and_disables_mmap() {
        let root = std::env::temp_dir().join(format!(
            "trace-wal-safety-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let store = Store::create(&root).unwrap();
        store.finish_migration().unwrap();
        assert_eq!(
            store
                .conn
                .pragma_query_value(None, "mmap_size", |r| r.get::<_, i64>(0))
                .unwrap(),
            0
        );
        drop(store);

        let opened = Store::open(&root).unwrap();
        assert_eq!(
            opened
                .conn
                .pragma_query_value(None, "mmap_size", |r| r.get::<_, i64>(0))
                .unwrap(),
            0
        );
        let mut persist: std::ffi::c_int = -1;
        let rc = unsafe {
            rusqlite::ffi::sqlite3_file_control(
                opened.conn.handle(),
                c"main".as_ptr(),
                rusqlite::ffi::SQLITE_FCNTL_PERSIST_WAL,
                &mut persist as *mut std::ffi::c_int as *mut std::ffi::c_void,
            )
        };
        assert_eq!(rc, rusqlite::ffi::SQLITE_OK);
        assert_eq!(persist, 1);

        let ro = Store::readonly(&root).unwrap();
        assert_eq!(
            ro.pragma_query_value(None, "mmap_size", |r| r.get::<_, i64>(0))
                .unwrap(),
            0
        );
        let mut ro_persist: std::ffi::c_int = -1;
        let ro_rc = unsafe {
            rusqlite::ffi::sqlite3_file_control(
                ro.handle(),
                c"main".as_ptr(),
                rusqlite::ffi::SQLITE_FCNTL_PERSIST_WAL,
                &mut ro_persist as *mut std::ffi::c_int as *mut std::ffi::c_void,
            )
        };
        assert_eq!(ro_rc, rusqlite::ffi::SQLITE_OK);
        assert_eq!(ro_persist, 1);

        // Keep -wal and -shm on disk across last connection close.
        opened
            .conn
            .execute_batch("CREATE TABLE IF NOT EXISTS _t(x); INSERT INTO _t VALUES(1);")
            .unwrap();
        drop(ro);
        drop(opened);
        let wal = path(&root).with_file_name("events.sqlite-wal");
        let shm = path(&root).with_file_name("events.sqlite-shm");
        assert!(wal.is_file());
        assert!(shm.is_file());

        std::fs::remove_dir_all(root).unwrap();
    }
}
