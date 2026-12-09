//! The embedded implementation and future server backends share this contract.
use crate::{
    Result,
    storage::{Event, Store, query::RuntimeQuery},
};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{path::Path, sync::Mutex};

/// A provider-neutral, inclusive journal snapshot bound with sequence paging.
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct TailQuery {
    pub after: i64,
    pub through: i64,
    pub kinds: Option<Vec<String>>,
    pub limit: usize,
}
#[derive(Clone, Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct RowCursor {
    pub seq: i64,
    pub key: String,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ProjectionRow {
    pub collection: String,
    pub key: String,
    pub seq: i64,
    pub value: Value,
}
#[derive(Clone, Debug)]
pub struct RowQuery {
    pub collection: String,
    pub key: Option<String>,
    pub after: Option<RowCursor>,
    pub through: i64,
    pub limit: usize,
    pub reverse: bool,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ProjectionState {
    pub seq: i64,
    pub value: Value,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ProjectionCommit {
    pub name: String,
    /// None creates the projection; Some requires an exact committed cursor.
    pub previous: Option<i64>,
    pub state: ProjectionState,
    pub rows: Vec<ProjectionRow>,
    pub checkpoints: Vec<ProjectionState>,
}
pub trait Backend: Send + Sync {
    fn store_event(&self, event: &Event) -> Result<Option<Value>>;
    fn query_events(&self, query: &RuntimeQuery) -> Result<Value>;
    fn summarize_events(
        &self,
        elements: &[String],
        host: Option<&str>,
        window: i64,
        from: i64,
        to: i64,
    ) -> Result<Value>;
    fn trace(&self, trace_id: &str) -> Result<Value>;
    fn journal_head(&self) -> Result<i64>;
    fn journal_kinds(&self) -> Result<Vec<String>>;
    fn tail_events(&self, query: &TailQuery) -> Result<Vec<Value>>;
    /// max(seq) among matching timestamps; never a timestamp-sorted fold.
    fn sequence_at(&self, timestamp: &str, through: i64) -> Result<Option<i64>>;
    fn projection_state(&self, name: &str) -> Result<Option<ProjectionState>>;
    /// State, rows and checkpoints publish atomically, guarded by previous.
    fn commit_projection(&self, commit: &ProjectionCommit) -> Result<()>;
    fn projection_rows(&self, query: &RowQuery) -> Result<Vec<ProjectionRow>>;
    fn projection_checkpoint(&self, name: &str, through: i64) -> Result<Option<ProjectionState>>;
    fn projection_checkpoints(&self, name: &str) -> Result<Vec<i64>>;
    /// SHA-256 of uncompressed bytes. Storage codecs are provider details.
    fn put_blob(&self, namespace: &str, suffix: &str, bytes: &[u8]) -> Result<String>;
    /// Providers may atomically batch physical writes; addresses remain per blob.
    fn put_blobs(&self, namespace: &str, suffix: &str, blobs: &[Vec<u8>]) -> Result<Vec<String>> {
        blobs
            .iter()
            .map(|bytes| self.put_blob(namespace, suffix, bytes))
            .collect()
    }
    fn get_blob(&self, hash: &str) -> Result<Option<Vec<u8>>>;
    fn blob_aliases(&self, namespace: &str, hash: &str) -> Result<Vec<String>>;
    fn read_run(&self, run_id: &str) -> Result<Value> {
        self.query_events(&RuntimeQuery {
            run_id: Some(run_id.to_owned()),
            limit: 2048,
            ..Default::default()
        })
    }
}
pub struct EmbeddedBackend {
    store: Mutex<Store>,
}
impl EmbeddedBackend {
    pub fn open(root: &Path) -> Result<Self> {
        Ok(Self {
            store: Mutex::new(Store::open(root)?),
        })
    }
    pub fn open_readonly(root: &Path) -> Result<Self> {
        Ok(Self {
            store: Mutex::new(Store::scan_reader(root)?),
        })
    }
}
impl Backend for EmbeddedBackend {
    fn store_event(&self, e: &Event) -> Result<Option<Value>> {
        self.store.lock().map_err(|e| e.to_string())?.append(e)
    }
    fn query_events(&self, q: &RuntimeQuery) -> Result<Value> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .runtime_query(q)
    }
    fn summarize_events(
        &self,
        e: &[String],
        h: Option<&str>,
        w: i64,
        f: i64,
        t: i64,
    ) -> Result<Value> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .aggregate_summary(e, h, w, f, t)
    }
    fn trace(&self, id: &str) -> Result<Value> {
        self.store.lock().map_err(|e| e.to_string())?.trace(id)
    }
    fn journal_head(&self) -> Result<i64> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .journal_bounds()
            .map(|v| v.2)
    }
    fn journal_kinds(&self) -> Result<Vec<String>> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_journal_kinds()
    }
    fn tail_events(&self, query: &TailQuery) -> Result<Vec<Value>> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_tail(query)
    }
    fn sequence_at(&self, timestamp: &str, through: i64) -> Result<Option<i64>> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_sequence_at(timestamp, through)
    }
    fn projection_state(&self, name: &str) -> Result<Option<ProjectionState>> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_projection_state(name)
    }
    fn commit_projection(&self, commit: &ProjectionCommit) -> Result<()> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_projection_commit(commit)
    }
    fn projection_rows(&self, query: &RowQuery) -> Result<Vec<ProjectionRow>> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_projection_rows(query)
    }
    fn projection_checkpoint(&self, name: &str, through: i64) -> Result<Option<ProjectionState>> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_projection_checkpoint(name, through)
    }
    fn projection_checkpoints(&self, name: &str) -> Result<Vec<i64>> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_projection_checkpoints(name)
    }
    fn put_blob(&self, namespace: &str, suffix: &str, bytes: &[u8]) -> Result<String> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_put_blob(namespace, suffix, bytes)
    }
    fn get_blob(&self, hash: &str) -> Result<Option<Vec<u8>>> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_get_blob(hash)
    }
    fn put_blobs(&self, namespace: &str, suffix: &str, blobs: &[Vec<u8>]) -> Result<Vec<String>> {
        let mut store = self.store.lock().map_err(|e| e.to_string())?;
        store.begin()?;
        let result = (|| {
            let hashes = blobs
                .iter()
                .map(|bytes| store.history_put_blob(namespace, suffix, bytes))
                .collect::<Result<Vec<_>>>()?;
            store.commit()?;
            Ok(hashes)
        })();
        if result.is_err() {
            store.rollback();
        }
        result
    }
    fn blob_aliases(&self, namespace: &str, hash: &str) -> Result<Vec<String>> {
        self.store
            .lock()
            .map_err(|e| e.to_string())?
            .history_blob_aliases(namespace, hash)
    }
}
