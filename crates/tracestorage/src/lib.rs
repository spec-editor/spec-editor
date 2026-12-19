//! Per-project, read-only SQLite journal index. No consumer-specific event kinds.
pub mod answer;
pub mod backend;
mod fields;
pub mod ingest;
pub mod journal_backend;
pub mod key_set;
pub mod model_history;
mod normalized;
pub mod parallel;
#[cfg(feature = "postgres-eval")]
pub mod postgres_eval;
mod privacy;
pub mod projection;
#[cfg(feature = "provider-eval")]
pub mod provider_eval;
pub mod receiver;
pub mod receiver_transport;
pub mod storage;
pub mod stream;

use chrono::{Duration, Utc};
use rusqlite::{Connection, OpenFlags, params, params_from_iter, types::Value as SqlValue};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    path::{Path, PathBuf},
    sync::{
        Arc,
        atomic::{AtomicU64, Ordering},
    },
};

static NEXT_GENERATION: AtomicU64 = AtomicU64::new(1);
fn next_generation() -> u64 {
    NEXT_GENERATION.fetch_add(1, Ordering::Relaxed)
}
pub type Result<T> = std::result::Result<T, String>;
#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct Query {
    pub kinds: Option<Vec<String>>,
    #[serde(default)]
    pub kind_min_seq: BTreeMap<String, i64>,
    #[serde(default)]
    pub kind_max_seq: BTreeMap<String, i64>,
    pub element: Option<String>,
    pub run_id: Option<String>,
    pub agent: Option<String>,
    pub min_seq: Option<i64>,
    pub max_seq: Option<i64>,
    pub since_ts: Option<String>,
    pub until_ts: Option<String>,
    pub seqs: Option<Vec<i64>>,
    pub head: Option<i64>,
    pub tail: Option<i64>,
    #[serde(default)]
    pub hot: bool,
    #[serde(default)]
    pub archive: bool,
    #[serde(default)]
    pub archive_only: bool,
    /// Source folds use append order even when timestamps select a window.
    #[serde(default)]
    pub sequence_order: bool,
}
#[derive(Deserialize, Debug)]
struct Header {
    seq: i64,
    ts: String,
    kind: String,
    #[serde(default)]
    run_id: Option<String>,
    #[serde(default)]
    agent: Option<String>,
    #[serde(default)]
    elements: Vec<String>,
}
#[derive(Debug)]
pub struct Event {
    pub seq: i64,
    pub ts: String,
    pub kind: Arc<str>,
    pub run_id: Option<Arc<str>>,
    pub agent: Option<Arc<str>>,
    pub elements: Vec<Arc<str>>,
    pub raw: Arc<str>,
}
impl Event {
    fn parse(raw: String) -> Result<Arc<Self>> {
        let h: Header = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
        Ok(Arc::new(Self {
            seq: h.seq,
            ts: h.ts,
            kind: h.kind.into(),
            run_id: h.run_id.map(Into::into),
            agent: h.agent.map(Into::into),
            elements: h.elements.into_iter().map(Into::into).collect(),
            raw: raw.into(),
        }))
    }
    pub fn value(&self) -> Result<Value> {
        serde_json::from_str(&self.raw).map_err(|e| e.to_string())
    }
}
fn connection(path: &Path) -> Result<Option<Connection>> {
    if !path.is_file() {
        return Ok(None);
    }
    let conn = Connection::open_with_flags(
        path,
        OpenFlags::SQLITE_OPEN_READ_ONLY | OpenFlags::SQLITE_OPEN_NO_MUTEX,
    )
    .map_err(|e| e.to_string())?;
    conn.busy_timeout(std::time::Duration::from_secs(2))
        .map_err(|e| e.to_string())?;
    storage::configure_wal_safety(&conn)?;
    Ok(Some(conn))
}
pub fn hot_window_since() -> String {
    (Utc::now() - Duration::days(3))
        .format("%Y-%m-%dT00:00:00.000Z")
        .to_string()
}
#[derive(Default)]
struct Secondary {
    kind: HashMap<String, Vec<i64>>,
    element: HashMap<String, Vec<i64>>,
    run: HashMap<String, Vec<i64>>,
    agent: HashMap<String, Vec<i64>>,
    ts: BTreeMap<(String, i64), ()>,
}
impl Secondary {
    fn add(&mut self, e: &Event) {
        self.kind.entry(e.kind.to_string()).or_default().push(e.seq);
        for id in e.elements.iter().collect::<HashSet<_>>() {
            self.element.entry(id.to_string()).or_default().push(e.seq);
        }
        if let Some(id) = &e.run_id {
            self.run.entry(id.to_string()).or_default().push(e.seq);
        }
        if let Some(id) = &e.agent {
            self.agent.entry(id.to_string()).or_default().push(e.seq);
        }
        self.ts.insert((e.ts.clone(), e.seq), ());
    }
}
#[derive(Clone, Deserialize, Serialize, PartialEq, Eq, Debug)]
pub struct Token {
    pub generation: u64,
    pub seq: i64,
}
#[derive(Default)]
struct GroupCache {
    generation: u64,
    seq: i64,
    groups: BTreeMap<String, Vec<i64>>,
    keys: HashMap<String, Value>,
}
type FileIdentity = (
    Option<std::time::SystemTime>,
    Option<Option<std::time::SystemTime>>,
);
pub struct JournalIndex {
    root: PathBuf,
    normalized: Option<std::cell::RefCell<storage::Store>>,
    headers: Vec<storage::IntegerHeader>,
    integer_kinds: HashMap<i64, Vec<usize>>,
    read_pool: Arc<std::sync::Mutex<stream::ReadPool>>,
    normalized_identity: Option<FileIdentity>,
    events: BTreeMap<i64, Arc<Event>>,
    indexes: Secondary,
    last_seq: i64,
    first_seq: Option<i64>,
    first_ts: Option<String>,
    cutoff: String,
    fixed_cutoff: Option<String>,
    generation: u64,
    pub tailed_rows: u64,
    folded: HashMap<String, (u64, i64)>,
    groups: HashMap<String, GroupCache>,
    answers: HashMap<String, answer::State>,
    answer_clock: u64,
    strings: HashSet<Arc<str>>,
    pub projection_profile: Value,
    live_connection: Option<(Connection, FileIdentity)>,
}
impl JournalIndex {
    pub fn open(root: impl AsRef<Path>) -> Result<Self> {
        Self::open_at(root, hot_window_since())
    }
    pub fn open_at(root: impl AsRef<Path>, cutoff: String) -> Result<Self> {
        let root = root.as_ref().canonicalize().map_err(|e| e.to_string())?;
        let normalized = if storage::path(&root).exists() {
            Some(std::cell::RefCell::new(storage::Store::open(&root)?))
        } else {
            None
        };
        let mut this = Self {
            normalized,
            headers: Vec::new(),
            integer_kinds: HashMap::new(),
            read_pool: Default::default(),
            normalized_identity: None,
            root,
            events: BTreeMap::new(),
            indexes: Secondary::default(),
            last_seq: 0,
            first_seq: None,
            first_ts: None,
            cutoff,
            fixed_cutoff: None,
            generation: next_generation(),
            tailed_rows: 0,
            folded: HashMap::new(),
            groups: HashMap::new(),
            answers: HashMap::new(),
            answer_clock: 0,
            strings: HashSet::new(),
            projection_profile: Value::Null,
            live_connection: None,
        };
        this.refresh_at(this.cutoff.clone())?;
        Ok(this)
    }
    /// Keep a stable evaluation window across refreshes; ordinary opens roll with UTC.
    pub fn with_hot_window(root: impl AsRef<Path>, cutoff: String) -> Result<Self> {
        validate_hot_window(&cutoff)?;
        let mut index = Self::open_at(root, cutoff.clone())?;
        index.fixed_cutoff = Some(cutoff);
        Ok(index)
    }
    pub fn root(&self) -> &Path {
        &self.root
    }
    pub fn last_seq(&mut self) -> Result<i64> {
        self.refresh()?;
        Ok(self.last_seq)
    }
    pub fn token(&self) -> Token {
        Token {
            generation: self.generation,
            seq: self.last_seq,
        }
    }
    pub fn refresh(&mut self) -> Result<usize> {
        self.refresh_at(self.fixed_cutoff.clone().unwrap_or_else(hot_window_since))
    }
    pub fn refresh_at(&mut self, cutoff: String) -> Result<usize> {
        if self.normalized.is_some() {
            return self.normalized_refresh(cutoff);
        }
        let path = self.root.join("runtime/events.db");
        let identity = std::fs::metadata(&path).ok().map(|m| m.created().ok());
        let identity = identity.map(|created| {
            (
                created,
                std::fs::metadata(self.root.join("runtime/events.db-wal"))
                    .ok()
                    .map(|m| m.created().ok()),
            )
        });
        let held = self
            .live_connection
            .take()
            .filter(|(_, created)| identity == Some(*created));
        let conn = match held {
            Some((conn, _)) => Some(conn),
            None => connection(&path)?,
        };
        let Some(conn) = conn else {
            if self.last_seq != 0 {
                self.events.clear();
                self.strings.clear();
                self.indexes = Secondary::default();
                self.groups.clear();
                self.answers.clear();
                self.folded.clear();
                self.last_seq = 0;
                self.first_seq = None;
                self.first_ts = None;
                self.generation = next_generation();
            }
            return Ok(0);
        };
        // Capture bounds and rows in one SQLite read transaction.
        conn.execute_batch("BEGIN").map_err(|e| e.to_string())?;
        let last: i64 = conn
            .query_row("SELECT COALESCE(MAX(seq),0) FROM journal_events", [], |r| {
                r.get(0)
            })
            .map_err(|e| e.to_string())?;
        if last < self.last_seq {
            self.events.clear();
            self.strings.clear();
            self.indexes = Secondary::default();
            self.folded.clear();
            self.groups.clear();
            self.answers.clear();
            self.last_seq = 0;
            self.generation = next_generation();
        }
        let cold = self.last_seq == 0;
        let (sql, args) = if cold {
            (
                "SELECT data FROM journal_events WHERE ts>=? ORDER BY seq",
                vec![SqlValue::Text(cutoff.clone())],
            )
        } else {
            (
                "SELECT data FROM journal_events WHERE seq>? ORDER BY seq",
                vec![SqlValue::Integer(self.last_seq)],
            )
        };
        // Parse one SQLite row at a time. Keeping a second full raw-JSON
        // collection doubles cold-load allocations and fragments the heap.
        // Stage parsed headers and interned strings until every row succeeds.
        let mut fresh_strings: HashSet<Arc<str>> = HashSet::new();
        let mut parsed = Vec::new();
        let mut parse_row = |raw| -> Result<()> {
            let mut event = Event::parse(raw)?;
            let header = Arc::get_mut(&mut event).expect("fresh parsed header");
            let mut intern = |value: &mut Arc<str>| {
                if let Some(shared) = self
                    .strings
                    .get(value.as_ref())
                    .or_else(|| fresh_strings.get(value.as_ref()))
                {
                    *value = shared.clone();
                } else {
                    fresh_strings.insert(value.clone());
                }
            };
            if header.ts >= cutoff {
                intern(&mut header.kind);
                if let Some(value) = &mut header.run_id {
                    intern(value);
                }
                if let Some(value) = &mut header.agent {
                    intern(value);
                }
                for value in &mut header.elements {
                    intern(value);
                }
            }
            parsed.push(event);
            Ok(())
        };
        {
            let mut statement = conn.prepare(sql).map_err(|e| e.to_string())?;
            let rows = statement
                .query_map(params_from_iter(args), |r| r.get::<_, String>(0))
                .map_err(|e| e.to_string())?;
            for raw in rows {
                parse_row(raw.map_err(|e| e.to_string())?)?;
            }
        }
        // MIN(ts) uses the timestamp index; no JSON expression index is required.
        self.first_seq = conn
            .query_row("SELECT MIN(seq) FROM journal_events", [], |r| r.get(0))
            .map_err(|e| e.to_string())?;
        self.first_ts = conn
            .query_row("SELECT MIN(ts) FROM journal_events", [], |r| r.get(0))
            .map_err(|e| e.to_string())?;
        conn.execute_batch("COMMIT").map_err(|e| e.to_string())?;
        self.live_connection = Some((conn, identity.unwrap_or_default()));
        if cold && let Some(archive) = connection(&self.root.join("runtime/journal_archive.db"))? {
            // The archive size cap can move still-hot rows out of the live DB.
            // Python's cold kind read includes that overlap; retain it once.
            let indexed: bool = archive.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='index' AND name='journal_events_ts')", [], |r|r.get(0)).map_err(|e|e.to_string())?;
            let source = if indexed {
                "journal_events INDEXED BY journal_events_ts"
            } else {
                "journal_events"
            };
            let sql = format!("SELECT data FROM {source} WHERE ts>=? AND seq<? ORDER BY seq");
            let mut statement = archive.prepare(&sql).map_err(|e| e.to_string())?;
            let older = statement
                .query_map(params![cutoff, self.first_seq.unwrap_or(i64::MAX)], |r| {
                    r.get::<_, String>(0)
                })
                .map_err(|e| e.to_string())?;
            for raw in older {
                parse_row(raw.map_err(|e| e.to_string())?)?;
            }
        }
        self.strings.extend(fresh_strings);
        let count = parsed.len();
        for event in parsed {
            if event.ts < cutoff {
                let folded = self.folded.entry(event.kind.to_string()).or_default();
                folded.0 += 1;
                folded.1 = folded.1.max(event.seq);
            } else {
                self.indexes.add(&event);
                self.events.insert(event.seq, event);
            }
        }
        self.last_seq = last;
        self.tailed_rows += count as u64;
        if self.cutoff != cutoff {
            let dropped: Vec<_> = self
                .events
                .values()
                .filter(|e| e.ts < cutoff)
                .cloned()
                .collect();
            for e in dropped {
                self.events.remove(&e.seq);
                let f = self.folded.entry(e.kind.to_string()).or_default();
                f.0 += 1;
                f.1 = f.1.max(e.seq);
            }
            self.indexes = Secondary::default();
            for e in self.events.values() {
                self.indexes.add(e);
            }
            self.strings.retain(|value| Arc::strong_count(value) > 1);
            self.cutoff = cutoff;
            self.generation = next_generation();
            self.groups.clear();
            self.answers.clear();
        }
        Ok(count)
    }
    fn matches(e: &Event, q: &Query) -> bool {
        q.kinds
            .as_ref()
            .is_none_or(|k| k.iter().any(|kind| kind == e.kind.as_ref()))
            && q.kind_min_seq
                .get(e.kind.as_ref())
                .is_none_or(|seq| e.seq >= *seq)
            && q.kind_max_seq
                .get(e.kind.as_ref())
                .is_none_or(|seq| e.seq <= *seq)
            && q.element
                .as_ref()
                .is_none_or(|id| e.elements.iter().any(|value| value.as_ref() == id))
            && q.run_id
                .as_ref()
                .is_none_or(|id| e.run_id.as_deref() == Some(id.as_str()))
            && q.agent
                .as_ref()
                .is_none_or(|id| e.agent.as_deref() == Some(id.as_str()))
            && q.min_seq.is_none_or(|n| e.seq >= n)
            && q.max_seq.is_none_or(|n| e.seq <= n)
            && q.since_ts.as_ref().is_none_or(|ts| &e.ts >= ts)
            && q.until_ts.as_ref().is_none_or(|ts| &e.ts <= ts)
            && q.seqs.as_ref().is_none_or(|ids| ids.contains(&e.seq))
    }
    fn legacy_hot_matches(&self, q: &Query) -> Vec<Arc<Event>> {
        // Incremental recipes usually need just a few new sequences. Walk
        // that bounded range directly instead of copying every kind index.
        if q.min_seq
            .is_some_and(|seq| seq > self.last_seq.saturating_sub(4096))
        {
            return self
                .events
                .range(q.min_seq.unwrap()..)
                .map(|(_, e)| e)
                .filter(|e| Self::matches(e, q))
                .cloned()
                .collect();
        }
        // Direct seq lookups avoid a quadratic membership test when boxing
        // thousands of not-yet-materialized Python events.
        if let Some(ids) = &q.seqs {
            let mut filter = q.clone();
            filter.seqs = None;
            let mut found: Vec<_> = ids
                .iter()
                .filter_map(|seq| self.events.get(seq))
                .filter(|e| Self::matches(e, &filter))
                .cloned()
                .collect();
            found.sort_unstable_by_key(|e| e.seq);
            found.dedup_by_key(|e| e.seq);
            return found;
        }
        if q.since_ts
            .as_ref()
            .zip(q.until_ts.as_ref())
            .is_some_and(|(a, b)| a > b)
        {
            return vec![];
        }
        let mut candidates: Option<Vec<i64>> = None;
        let mut choose = |ids: Vec<i64>| {
            if candidates.as_ref().is_none_or(|old| ids.len() < old.len()) {
                candidates = Some(ids)
            }
        };
        if q.since_ts.is_some() || q.until_ts.is_some() {
            use std::ops::Bound::{Included, Unbounded};
            let from = q
                .since_ts
                .as_ref()
                .map_or(Unbounded, |ts| Included((ts.clone(), i64::MIN)));
            let to = q
                .until_ts
                .as_ref()
                .map_or(Unbounded, |ts| Included((ts.clone(), i64::MAX)));
            choose(
                self.indexes
                    .ts
                    .range((from, to))
                    .map(|((_, seq), _)| *seq)
                    .collect(),
            );
        }
        if let Some(kinds) = &q.kinds {
            choose(
                kinds
                    .iter()
                    .flat_map(|k| self.indexes.kind.get(k).into_iter().flatten().copied())
                    .collect(),
            );
        }
        if let Some(id) = &q.element {
            choose(self.indexes.element.get(id).cloned().unwrap_or_default());
        }
        if let Some(id) = &q.run_id {
            choose(self.indexes.run.get(id).cloned().unwrap_or_default());
        }
        if let Some(id) = &q.agent {
            choose(self.indexes.agent.get(id).cloned().unwrap_or_default());
        }
        if let Some(ids) = &q.seqs {
            choose(ids.clone());
        }
        let mut found: Vec<_> = if let Some(ids) = candidates {
            ids.into_iter()
                .filter_map(|seq| self.events.get(&seq))
                .filter(|e| Self::matches(e, q))
                .cloned()
                .collect()
        } else {
            self.events
                .range(q.min_seq.unwrap_or(i64::MIN)..)
                .map(|(_, e)| e)
                .filter(|e| Self::matches(e, q))
                .cloned()
                .collect()
        };
        found.sort_unstable_by_key(|e| e.seq);
        found.dedup_by_key(|e| e.seq);
        found
    }
    pub fn query(&mut self, q: &Query) -> Result<Vec<Arc<Event>>> {
        self.refresh()?;
        if self.normalized.is_some() {
            return self.normalized_events(q);
        }
        let mut stored = if q.archive_only {
            vec![]
        } else {
            self.hot_matches(q)?
        };
        if !q.hot {
            stored.retain(|e| self.first_seq.is_none_or(|first| e.seq >= first));
        }
        // Cold live rows are not retained in memory. Preserve unbounded legacy
        // reads while the hot index remains bounded; explicit hot reads skip them.
        if !q.hot
            && !q.archive_only
            && self.first_ts.as_ref().is_some_and(|ts| ts < &self.cutoff)
            && q.since_ts.as_ref().is_none_or(|ts| ts < &self.cutoff)
        {
            stored.extend(sql_query(
                &self.root.join("runtime/events.db"),
                q,
                Some(&self.cutoff),
                self.last_seq,
            )?);
        }
        let windowed =
            !q.sequence_order && !q.hot && (q.since_ts.is_some() || q.until_ts.is_some());
        if windowed {
            stored.sort_unstable_by(|a, b| a.ts.cmp(&b.ts).then(a.seq.cmp(&b.seq)));
        } else {
            stored.sort_unstable_by_key(|e| e.seq);
        }
        if let Some(n) = q.tail.filter(|n| *n >= 0) {
            let keep = n as usize;
            if stored.len() > keep {
                stored.drain(..stored.len() - keep);
            }
        } else if q.tail.is_none()
            && let Some(n) = q.head.filter(|n| *n >= 0)
        {
            stored.truncate(n as usize);
        }
        let reaches = (q.archive || q.archive_only)
            && (q.min_seq.is_some() || q.since_ts.is_some())
            && self
                .first_seq
                .is_none_or(|first| q.min_seq.is_none_or(|seq| seq < first));
        if reaches {
            let mut archive_q = q.clone();
            archive_q.head = None;
            archive_q.tail = None;
            archive_q.run_id = None;
            archive_q.agent = None;
            archive_q.element = None;
            archive_q.seqs = None;
            let mut archived = sql_query(
                &self.root.join("runtime/journal_archive.db"),
                &archive_q,
                None,
                self.first_seq.map_or(i64::MAX, |n| n - 1),
            )?;
            archived.retain(|e| Self::matches(e, q));
            // JournalReader concatenates archived and live ranges, rather than
            // applying a new global ordering across these two stores.
            archived.extend(stored);
            Ok(archived)
        } else {
            Ok(stored)
        }
    }
    pub fn folded(&self, kind: &str) -> Value {
        let (count, last_seq) = self.folded.get(kind).copied().unwrap_or_default();
        json!({"count":count,"last_seq":last_seq})
    }
    pub fn bounds(&self) -> Value {
        json!({"first_seq":self.first_seq,"first_ts":self.first_ts,"cutoff":self.cutoff,"last_seq":self.last_seq,"generation":self.generation})
    }
    pub fn stats(&self) -> Value {
        if self.normalized.is_some() {
            return json!({"events":self.headers.len(),"keys":self.folded.len(),"raw_bytes":0,"header_bytes":self.headers.capacity()*std::mem::size_of::<storage::IntegerHeader>(),"last_seq":self.last_seq,"tailed_rows":self.tailed_rows,"cutoff":self.cutoff,"generation":self.generation,"first_seq":self.first_seq,"first_ts":self.first_ts,"projection_profile":self.projection_profile,"scan_memory":storage::reader_memory_stats(),"answer_states":self.answers.len(),"answer_json_bytes":self.answers.values().map(answer::State::size).sum::<usize>()});
        }
        let raw_bytes: usize = self.events.values().map(|e| e.raw.len()).sum();
        let header_bytes: usize = self
            .events
            .values()
            .map(|e| {
                std::mem::size_of::<Event>()
                    + e.ts.len()
                    + e.elements.capacity() * std::mem::size_of::<Arc<str>>()
            })
            .sum::<usize>()
            + self
                .strings
                .iter()
                .map(|value| value.len() + 2 * std::mem::size_of::<usize>())
                .sum::<usize>();
        json!({"events":self.events.len(),"keys":self.indexes.kind.len(),"raw_bytes":raw_bytes,"header_bytes":header_bytes,"last_seq":self.last_seq,"tailed_rows":self.tailed_rows,"cutoff":self.cutoff,"generation":self.generation,"first_seq":self.first_seq,"first_ts":self.first_ts,"projection_profile":self.projection_profile,"scan_memory":storage::reader_memory_stats(),"answer_states":self.answers.len(),"answer_json_bytes":self.answers.values().map(answer::State::size).sum::<usize>()})
    }
    /// A key is a list of fallback paths; a key tuple is a list of such lists.
    pub fn changed_groups(
        &mut self,
        q: &Query,
        keys: &[Vec<String>],
        since: Option<Token>,
    ) -> Result<Value> {
        self.refresh()?;
        let signature = serde_json::to_string(&(q, keys)).map_err(|e| e.to_string())?;
        let mut cache = self.groups.remove(&signature).unwrap_or_default();
        if cache.generation != self.generation {
            cache = GroupCache {
                generation: self.generation,
                ..Default::default()
            };
        }
        let mut fresh_q = q.clone();
        fresh_q.min_seq = Some(q.min_seq.unwrap_or(i64::MIN).max(cache.seq + 1));
        fresh_q.head = None;
        fresh_q.tail = None;
        let fresh = if self.normalized.is_some() {
            let mut fields = fields::Fields::default();
            fields.add("seq");
            for path in keys.iter().flatten() {
                fields.add(path);
            }
            self.normalized_values(
                &Query {
                    hot: true,
                    archive: false,
                    archive_only: false,
                    ..fresh_q.clone()
                },
                Some(&fields),
            )?
        } else {
            self.hot_matches(&fresh_q)?
                .into_iter()
                .map(|e| e.value())
                .collect::<Result<Vec<_>>>()?
        };
        let reset = since
            .as_ref()
            .is_none_or(|t| t.generation != self.generation);
        let seen = if reset {
            0
        } else {
            since.as_ref().map_or(0, |t| t.seq)
        };
        let mut changed = HashSet::new();
        for value in fresh {
            let seq = value["seq"].as_i64().ok_or("missing sequence")?;
            let key = Value::Array(keys.iter().map(|paths| extract(&value, paths)).collect());
            let encoded = serde_json::to_string(&key).map_err(|e| e.to_string())?;
            cache.keys.insert(encoded.clone(), key);
            cache.groups.entry(encoded.clone()).or_default().push(seq);
            if seq > seen {
                changed.insert(encoded);
            }
        }
        cache.seq = self.last_seq;
        // A client token may lag behind this cache's own cursor.
        for (key, seqs) in &cache.groups {
            if reset || seqs.last().is_some_and(|seq| *seq > seen) {
                changed.insert(key.clone());
            }
        }
        let mut selected = HashMap::<String, Vec<Value>>::new();
        if self.normalized.is_some() && !changed.is_empty() {
            let mut owners = HashMap::new();
            for key in &changed {
                for seq in &cache.groups[key] {
                    owners.insert(*seq, key.clone());
                }
            }
            let q = Query {
                seqs: Some(owners.keys().copied().collect()),
                hot: true,
                head: None,
                tail: None,
                ..q.clone()
            };
            for value in self.normalized_values(&q, None)? {
                let seq = value["seq"].as_i64().ok_or("missing sequence")?;
                if let Some(key) = owners.get(&seq) {
                    selected.entry(key.clone()).or_default().push(value);
                }
            }
        }
        let mut result = BTreeMap::new();
        for key in changed {
            let events = if self.normalized.is_some() {
                selected.remove(&key).unwrap_or_default()
            } else {
                cache.groups[&key]
                    .iter()
                    .filter_map(|seq| self.events.get(seq))
                    .map(|e| e.value())
                    .collect::<Result<Vec<_>>>()?
            };
            result.insert(key.clone(), json!({"key":cache.keys[&key],"events":events}));
        }
        self.groups.insert(signature, cache);
        Ok(
            json!({"token":self.token(),"reset":reset,"groups":result.into_values().collect::<Vec<_>>()}),
        )
    }
    pub fn reduce(
        &mut self,
        q: &Query,
        keys: &[Vec<String>],
        values: &[Vec<String>],
        operation: &str,
        predicate: &BTreeMap<String, Vec<Value>>,
    ) -> Result<Value> {
        let mut groups: BTreeMap<String, Value> = BTreeMap::new();
        for event in self.query(q)? {
            let value = event.value()?;
            if predicate.iter().any(|(path, allowed)| {
                !allowed.contains(&extract(&value, std::slice::from_ref(path)))
            }) {
                continue;
            }
            let key = Value::Array(keys.iter().map(|paths| extract(&value, paths)).collect());
            let encoded = serde_json::to_string(&key).map_err(|e| e.to_string())?;
            let tuple = Value::Array(values.iter().map(|paths| extract(&value, paths)).collect());
            match operation {
                "latest" => {
                    groups.insert(encoded, json!({"key":key,"value":tuple,"seq":event.seq}));
                }
                "first" => {
                    groups
                        .entry(encoded)
                        .or_insert_with(|| json!({"key":key,"value":tuple,"seq":event.seq}));
                }
                "count" => {
                    let row = groups
                        .entry(encoded)
                        .or_insert_with(|| json!({"key":key,"value":0}));
                    row["value"] = json!(row["value"].as_u64().unwrap_or(0) + 1);
                }
                "set" => {
                    let row = groups
                        .entry(encoded)
                        .or_insert_with(|| json!({"key":key,"value":[]}));
                    let list = row["value"].as_array_mut().expect("array");
                    if !list.contains(&tuple) {
                        list.push(tuple);
                    }
                }
                _ => return Err("Reducer must be latest, first, count or set".into()),
            }
        }
        Ok(Value::Array(groups.into_values().collect()))
    }
}
pub(crate) fn validate_hot_window(cutoff: &str) -> Result<()> {
    let value = chrono::DateTime::parse_from_rfc3339(cutoff)
        .map_err(|_| "hot-window cutoff requires canonical RFC 3339 UTC milliseconds".to_owned())?;
    if value.to_rfc3339_opts(chrono::SecondsFormat::Millis, true) != cutoff {
        return Err("hot-window cutoff requires canonical RFC 3339 UTC milliseconds".into());
    }
    Ok(())
}
pub fn extract(value: &Value, paths: &[String]) -> Value {
    for path in paths {
        let mut found = value;
        for part in path.split('.') {
            found = found.get(part).unwrap_or(&Value::Null);
        }
        if !found.is_null() && found != &Value::String(String::new()) {
            return found.clone();
        }
    }
    Value::Null
}
fn sql_query(
    path: &Path,
    q: &Query,
    before_ts: Option<&str>,
    max_seq: i64,
) -> Result<Vec<Arc<Event>>> {
    let Some(conn) = connection(path)? else {
        return Ok(vec![]);
    };
    let mut clauses = vec!["seq<=?".to_owned()];
    let mut args = vec![SqlValue::Integer(max_seq)];
    for (column, value) in [
        ("seq >=", q.min_seq.map(SqlValue::Integer)),
        ("seq <=", q.max_seq.map(SqlValue::Integer)),
        ("ts >=", q.since_ts.clone().map(SqlValue::Text)),
        ("ts <=", q.until_ts.clone().map(SqlValue::Text)),
        (
            "json_extract(data,'$.run_id') =",
            q.run_id.clone().map(SqlValue::Text),
        ),
        (
            "json_extract(data,'$.agent') =",
            q.agent.clone().map(SqlValue::Text),
        ),
        ("ts <", before_ts.map(|s| SqlValue::Text(s.into()))),
    ] {
        if let Some(value) = value {
            clauses.push(format!("{column} ?"));
            args.push(value);
        }
    }
    if let Some(kinds) = &q.kinds {
        clauses.push(format!(
            "json_extract(data,'$.kind') IN ({})",
            vec!["?"; kinds.len()].join(",")
        ));
        args.extend(kinds.iter().cloned().map(SqlValue::Text));
    }
    if let Some(seqs) = &q.seqs {
        clauses.push(format!("seq IN ({})", vec!["?"; seqs.len()].join(",")));
        args.extend(seqs.iter().copied().map(SqlValue::Integer));
    }
    let order = if !q.sequence_order && (q.since_ts.is_some() || q.until_ts.is_some()) {
        "ts,seq"
    } else {
        "seq"
    };
    let timestamp_index: bool = conn.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='index' AND name='journal_events_ts')", [], |r|r.get(0)).map_err(|e|e.to_string())?;
    let source = if before_ts.is_some() && timestamp_index {
        "journal_events INDEXED BY journal_events_ts"
    } else {
        "journal_events"
    };
    let sql = format!(
        "SELECT data FROM {source} WHERE {} ORDER BY {order}",
        clauses.join(" AND ")
    );
    let rows = conn
        .prepare(&sql)
        .map_err(|e| e.to_string())?
        .query_map(params_from_iter(args), |row| row.get::<_, String>(0))
        .map_err(|e| e.to_string())?
        .collect::<std::result::Result<Vec<_>, _>>()
        .map_err(|e| e.to_string())?;
    let events = rows
        .into_iter()
        .map(Event::parse)
        .collect::<Result<Vec<_>>>()?;
    Ok(events
        .into_iter()
        .filter(|e| JournalIndex::matches(e, q))
        .collect())
}

#[cfg(test)]
mod tests;
