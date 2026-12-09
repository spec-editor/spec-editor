//! Backend-independent journal publication and bounded snapshot ports.
//! Domain recipes, pending overlays and scheduling stay with their Source owner.
use crate::{Query, Result, storage::Store};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    path::{Path, PathBuf},
    sync::Mutex,
};

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Append {
    /// Explicit model leaf for observations. None resolves a plain journal
    /// producer by kind, or keeps NULL; subjects never supply its ownership.
    pub owner: Option<String>,
    pub event: Value,
    /// Stable across transport retries. Reuse with different input is refused.
    pub request_id: Option<String>,
}
pub(crate) fn claimed_owner(event: &Value, explicit: Option<&str>) -> Result<Option<String>> {
    if event["observation"].is_object() {
        let owner = event["observation"]["element_id"]
            .as_str()
            .ok_or("observation requires an explicit current model leaf owner")?;
        if explicit.is_some_and(|candidate| candidate != owner) {
            return Err("explicit owner and observation producer disagree".into());
        }
        Ok(Some(owner.to_owned()))
    } else {
        Ok(explicit.map(str::to_owned))
    }
}
pub trait Snapshot: Send {
    /// Committed publication head pinned at construction, independent of filters.
    fn watermark(&self) -> i64;
    /// Full, exact public values; 1..=2048 rows and no retained decoded history.
    fn read_page(&mut self, rows: usize) -> Result<Vec<Value>>;
}
pub trait JournalBackend: Send + Sync {
    fn append_operations(&self, _request_id: &str, _events: Vec<Value>) -> Result<Vec<Value>> {
        Err("Backend does not expose operation writes".into())
    }
    /// Atomic: every new row and receipt commits before any result is returned.
    fn append_batch(&self, requests: Vec<Append>) -> Result<Vec<Value>>;
    fn snapshot(&self, query: Query, cutoff: String) -> Result<Box<dyn Snapshot>>;
    fn continuity(&self) -> Result<Value> {
        Err("Backend does not expose continuity".into())
    }
}
impl<B: JournalBackend> JournalBackend for std::sync::Arc<B> {
    fn append_operations(&self, id: &str, events: Vec<Value>) -> Result<Vec<Value>> {
        self.as_ref().append_operations(id, events)
    }
    fn append_batch(&self, requests: Vec<Append>) -> Result<Vec<Value>> {
        self.as_ref().append_batch(requests)
    }
    fn snapshot(&self, query: Query, cutoff: String) -> Result<Box<dyn Snapshot>> {
        self.as_ref().snapshot(query, cutoff)
    }
    fn continuity(&self) -> Result<Value> {
        self.as_ref().continuity()
    }
}
pub struct SqliteJournal {
    root: PathBuf,
    writer: Mutex<Store>,
}
impl SqliteJournal {
    /// Direct clients and the receiver share FIFO admission during a handover.
    /// This is per-handle policy, independent of process environment/cache age.
    pub fn open_fifo(root: &Path) -> Result<Self> {
        Ok(Self {
            root: root.to_owned(),
            writer: Mutex::new(Store::open_fifo(root)?),
        })
    }
    pub fn open(root: &Path) -> Result<Self> {
        Ok(Self {
            root: root.to_owned(),
            writer: Mutex::new(Store::open(root)?),
        })
    }
}
struct SqliteSnapshot(crate::stream::Stream);
impl Snapshot for SqliteSnapshot {
    fn watermark(&self) -> i64 {
        self.0.last_seq
    }
    fn read_page(&mut self, rows: usize) -> Result<Vec<Value>> {
        self.0.read_values(rows)
    }
}
impl JournalBackend for SqliteJournal {
    fn append_operations(&self, id: &str, events: Vec<Value>) -> Result<Vec<Value>> {
        self.writer
            .lock()
            .map_err(|e| e.to_string())?
            .append_operations_idempotent(id, events)
    }
    fn continuity(&self) -> Result<Value> {
        self.writer
            .lock()
            .map_err(|e| e.to_string())?
            .check_continuity()
    }
    fn append_batch(&self, requests: Vec<Append>) -> Result<Vec<Value>> {
        self.writer
            .lock()
            .map_err(|e| e.to_string())?
            .append_journal_batch(requests)
    }
    fn snapshot(&self, query: Query, cutoff: String) -> Result<Box<dyn Snapshot>> {
        Ok(Box::new(SqliteSnapshot(crate::stream::Stream::open_at(
            &self.root, query, cutoff,
        )?)))
    }
}
/// Portable correctness path. Optimized backends can implement pushdown later;
/// the exact generic program stays the reference, rather than copied policy.
pub fn fold_snapshot(
    snapshot: &mut dyn Snapshot,
    recipe: &crate::projection::Recipe,
    mut state: Value,
) -> Result<Value> {
    loop {
        let page = snapshot.read_page(512)?;
        if page.is_empty() {
            return Ok(state);
        }
        state = crate::projection::fold_values(recipe, state, page)?;
    }
}
