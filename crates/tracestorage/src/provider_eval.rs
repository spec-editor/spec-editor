//! Matched journal-only evaluators. Not a production provider or SQL/FTS port.
//! All engines run identical validation, privacy, receipt and encoding work.
mod engine;
mod probe;
mod replay;
use crate::{
    Query, Result,
    journal_backend::{Append, JournalBackend, Snapshot},
    storage::Store,
};
pub use engine::Engine;
use engine::{Database, Reader, Transaction};
pub use probe::contract;
pub use replay::replay;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashSet,
    path::{Path, PathBuf},
};

#[derive(Clone, Serialize, Deserialize)]
struct Metadata {
    format: String,
    engine: Engine,
    salt: Vec<u8>,
    leaves: HashSet<String>,
    kinds: HashSet<String>,
}
pub struct Journal {
    db: Database,
    meta: Metadata,
    root: PathBuf,
}
pub(crate) fn error(e: impl std::fmt::Display) -> String {
    e.to_string()
}
pub(crate) fn encode<T: Serialize>(value: &T) -> Result<Vec<u8>> {
    serde_json::to_vec(value).map_err(error)
}
fn sequence(raw: &[u8]) -> Result<i64> {
    let n = i64::from_be_bytes(raw.try_into().map_err(|_| "invalid publication head")?);
    if n < 0 {
        return Err("negative publication sequence".into());
    }
    Ok(n)
}
pub(crate) fn record_key(seq: i64) -> Vec<u8> {
    let mut key = vec![b'e'];
    key.extend(seq.to_be_bytes());
    key
}
fn salted(salt: &[u8], bytes: &[u8]) -> Vec<u8> {
    let mut h = Sha256::new();
    h.update(salt);
    h.update(bytes);
    h.finalize().to_vec()
}
impl Journal {
    /// Fresh evaluator directory only. Nothing opens an application installation.
    pub fn initialize(
        root: &Path,
        engine: Engine,
        salt: &[u8],
        leaves: &[String],
        kinds: &[String],
    ) -> Result<Self> {
        if salt.len() < 16 || leaves.is_empty() {
            return Err("salt and model leaves required".into());
        }
        std::fs::create_dir(root).map_err(error)?;
        let meta = Metadata {
            format: "journal-provider-eval-1".into(),
            engine: engine.clone(),
            salt: salt.to_vec(),
            leaves: leaves.iter().cloned().collect(),
            kinds: kinds.iter().cloned().collect(),
        };
        std::fs::write(root.join("evaluation.json"), encode(&meta.engine)?).map_err(error)?;
        let db = Database::initialize(root, engine)?;
        db.write(|tx| {
            tx.put(b"m", &encode(&meta)?)?;
            tx.put(b"h", &0i64.to_be_bytes())
        })?;
        Ok(Self {
            db,
            meta,
            root: root.to_owned(),
        })
    }
    pub fn open(root: &Path) -> Result<Self> {
        let engine: Engine =
            serde_json::from_slice(&std::fs::read(root.join("evaluation.json")).map_err(error)?)
                .map_err(error)?;
        let db = Database::open(root, engine.clone())?;
        let reader = db.reader()?;
        let meta: Metadata =
            serde_json::from_slice(&reader.get(b"m")?.ok_or("missing evaluator metadata")?)
                .map_err(error)?;
        if meta.format != "journal-provider-eval-1" || meta.engine != engine {
            return Err("evaluator metadata mismatch".into());
        }
        drop(reader);
        Ok(Self {
            db,
            meta,
            root: root.to_owned(),
        })
    }
    pub fn root(&self) -> &Path {
        &self.root
    }
    /// Preserve historical public values already normalized/redacted by Source.
    /// No new receipt, ownership or current retention policy is invented.
    pub fn import_history(&self, records: Vec<Value>) -> Result<()> {
        if records.is_empty() || records.len() > 256 {
            return Err("historical batches require 1..=256 records".into());
        }
        self.db.write(|tx| {
            let mut head = sequence(&tx.get(b"h")?.ok_or("missing head")?)?;
            for record in records {
                let seq = record["seq"]
                    .as_i64()
                    .ok_or("historical sequence required")?;
                if seq <= head {
                    return Err("historical publication must advance in sequence order".into());
                }
                if !record["kind"].is_string() || !record["ts"].is_string() {
                    return Err("historical kind and timestamp must be text".into());
                }
                tx.put(&record_key(seq), &encode(&record)?)?;
                head = seq;
            }
            tx.put(b"h", &head.to_be_bytes())
        })
    }
    pub fn signals(&self) -> Result<Vec<Value>> {
        self.db
            .reader()?
            .range(b"s", b"t", 2048)?
            .into_iter()
            .map(|(_, v)| serde_json::from_slice(&v).map_err(error))
            .collect()
    }
    /// Test-only uncommitted staging, used by killed-writer subprocess probes.
    pub fn pause_uncommitted(&self) -> Result<()> {
        self.db.write(|tx| {
            let head = sequence(&tx.get(b"h")?.ok_or("missing head")?)?;
            tx.put(b"h", &(head+1).to_be_bytes())?;
            tx.put(&record_key(head+1), &encode(&json!({"seq":head+1,"kind":"probe/interrupted","ts":"2026-10-19T00:00:00Z","payload":{}}))?)?;
            use std::io::Write;
            println!("staged"); std::io::stdout().flush().map_err(error)?;
            std::thread::sleep(std::time::Duration::from_secs(30));
            Err("test transaction deliberately aborted".into())
        })
    }
    fn append(&self, tx: &mut dyn Transaction, requests: Vec<Append>) -> Result<Vec<Value>> {
        let mut head = sequence(&tx.get(b"h")?.ok_or("missing publication head")?)?;
        let mut values = Vec::with_capacity(requests.len());
        for request in requests {
            let fingerprint = salted(&self.meta.salt, &encode(&(&request.owner, &request.event))?);
            let key = request.request_id.as_ref().map(|s| {
                let mut k = vec![b'r'];
                k.extend(salted(&self.meta.salt, s.as_bytes()));
                k
            });
            if let Some(key) = &key
                && let Some(raw) = tx.get(key)?
            {
                let (original, seq): (Vec<u8>, i64) =
                    serde_json::from_slice(&raw).map_err(error)?;
                if original != fingerprint {
                    return Err("request ID reused with different event or owner".into());
                }
                let raw = tx.get(&record_key(seq))?.ok_or_else(||format!("request already committed as seq {seq}, but its raw record expired; refusing duplicate publication"))?;
                values.push(serde_json::from_slice(&raw).map_err(error)?);
                continue;
            }
            if let Some(owner) =
                crate::journal_backend::claimed_owner(&request.event, request.owner.as_deref())?
                && !self.meta.leaves.contains(&owner)
            {
                return Err("event owner must be a known model leaf".into());
            }
            let mut event = request.event;
            if event.get("ts").is_none() {
                event["ts"] = json!(Store::now());
            }
            if !event["ts"].is_string() {
                return Err("producer timestamp must be text".into());
            }
            head = head.checked_add(1).ok_or("publication sequence overflow")?;
            event["seq"] = json!(head);
            crate::privacy::sanitize(&self.meta.salt, &mut event);
            let kind = event["kind"].as_str().ok_or("kind must be text")?;
            if !self.meta.kinds.contains(kind) {
                let mut key = vec![b's'];
                key.extend(salted(&self.meta.salt, kind.as_bytes()));
                if tx.get(&key)?.is_none() {
                    tx.put(&key, &encode(&json!({"kind":"native-core/unclassified-kind","subject":kind,"payload":{"kind":kind,"class":"Domain","family":"Other","retention":"keep","reason":"not present in supplied classifications"}}))?)?;
                }
            }
            tx.put(&record_key(head), &encode(&event)?)?;
            if let Some(key) = key {
                tx.put(&key, &encode(&(fingerprint, head))?)?;
            }
            values.push(event);
        }
        tx.put(b"h", &head.to_be_bytes())?;
        Ok(values)
    }
}
impl JournalBackend for Journal {
    fn append_batch(&self, requests: Vec<Append>) -> Result<Vec<Value>> {
        if requests.is_empty() || requests.len() > 256 {
            return Err("journal batches require 1..=256 requests".into());
        }
        for r in &requests {
            Store::validate_journal(&r.event)?;
            if r.request_id
                .as_ref()
                .is_some_and(|s| s.is_empty() || s.len() > 128)
            {
                return Err("request IDs require 1..=128 UTF-8 bytes".into());
            }
        }
        self.db.write(|tx| self.append(tx, requests))
    }
    fn snapshot(&self, query: Query, cutoff: String) -> Result<Box<dyn Snapshot>> {
        crate::validate_hot_window(&cutoff)?;
        if !query.archive
            || query.min_seq.is_none()
            || query.hot
            || query.archive_only
            || query.since_ts.is_some()
            || query.until_ts.is_some()
            || query.head.is_some()
            || query.tail.is_some()
        {
            return Err(
                "provider evaluators support full-history sequence-order snapshots only".into(),
            );
        }
        let reader = self.db.reader()?;
        let head = sequence(&reader.get(b"h")?.ok_or("missing publication head")?)?;
        Ok(Box::new(View {
            reader,
            after: query.min_seq.unwrap_or(1).saturating_sub(1).max(0),
            end: query.max_seq.unwrap_or(head).min(head),
            query,
            head,
        }))
    }
}
struct View {
    reader: Reader,
    query: Query,
    head: i64,
    after: i64,
    end: i64,
}
impl Snapshot for View {
    fn watermark(&self) -> i64 {
        self.head
    }
    fn read_page(&mut self, rows: usize) -> Result<Vec<Value>> {
        if !(1..=2048).contains(&rows) {
            return Err("snapshot pages require 1..=2048 records".into());
        }
        let mut out = Vec::with_capacity(rows);
        while out.len() < rows && self.after < self.end {
            let page = self.reader.range(
                &record_key(self.after),
                &record_key(self.end),
                (rows - out.len()).min(512),
            )?;
            if page.is_empty() {
                break;
            }
            for (key, raw) in page {
                if key.len() != 9 || key[0] != b'e' {
                    return Err("invalid record key".into());
                }
                self.after = sequence(&key[1..])?;
                let event = crate::Event::parse(String::from_utf8(raw).map_err(error)?)?;
                if crate::JournalIndex::matches(&event, &self.query) {
                    out.push(event.value()?);
                }
            }
        }
        Ok(out)
    }
}
