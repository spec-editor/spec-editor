//! Evaluation-only ordered journal adapter. Unsupported capabilities refuse.
//! Not a production schema, observation backend or replacement for SQLite FTS.
use crate::{
    Query, Result,
    journal_backend::{Append, JournalBackend, Snapshot},
    storage::{Kind, Store},
};
use postgres::{Client, Config, NoTls};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{collections::HashMap, path::PathBuf, sync::Mutex};

#[derive(Clone, Deserialize, Serialize)]
pub struct EvalConfig {
    pub socket: PathBuf,
    pub database: String,
    pub token: String,
}
impl EvalConfig {
    pub(crate) fn connect(&self) -> Result<Client> {
        use std::os::unix::fs::PermissionsExt;
        if !self.database.starts_with("viz_eval_")
            || !self
                .database
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || c == b'_')
            || self.token.len() != 64
            || !self.token.bytes().all(|c| c.is_ascii_hexdigit())
        {
            return Err("evaluation database/token required".into());
        }
        let socket = self.socket.canonicalize().map_err(error)?;
        if socket.metadata().map_err(error)?.permissions().mode() & 0o777 != 0o700 {
            return Err("evaluation socket directory must be private (0700)".into());
        }
        let receipt: EvalConfig = serde_json::from_slice(
            &std::fs::read(socket.join("tracestorage-eval.json")).map_err(error)?,
        )
        .map_err(error)?;
        if receipt.socket.canonicalize().map_err(error)? != socket
            || receipt.database != self.database
            || receipt.token != self.token
        {
            return Err("evaluation socket receipt mismatch".into());
        }
        let mut client = Config::new()
            .host_path(socket)
            .port(5432)
            .user("viz_eval")
            .dbname(&self.database)
            .connect_timeout(std::time::Duration::from_secs(5))
            .connect(NoTls)
            .map_err(error)?;
        // Bound lock admission and runaway queries independently of queue admission.
        client.batch_execute("SET search_path=pg_catalog; SET lock_timeout='150ms'; SET statement_timeout='5s'; SET synchronous_commit=on").map_err(error)?;
        Ok(client)
    }
}
fn error(e: impl std::fmt::Display) -> String {
    e.to_string()
}
pub struct PgJournal {
    config: EvalConfig,
    writer: Mutex<Client>,
    salt: Vec<u8>,
}
impl PgJournal {
    /// Only a fresh, private evaluator database may be initialized.
    pub fn initialize(
        config: EvalConfig,
        leaves: &[String],
        kinds: &HashMap<String, Kind>,
        salt: &[u8],
    ) -> Result<Self> {
        if salt.len() < 16 || leaves.is_empty() {
            return Err("salt and current model leaves required".into());
        }
        let mut client = config.connect()?;
        let mut tx = client.transaction().map_err(error)?;
        let empty: bool = tx.query_one("SELECT NOT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname<>'information_schema')", &[]).map_err(error)?.get(0);
        if !empty {
            return Err("refusing to initialize a nonempty evaluation database".into());
        }
        tx.batch_execute(include_str!("postgres_eval/schema.sql"))
            .map_err(error)?;
        tx.execute(
            "INSERT INTO journal_eval.meta VALUES(true,$1,$2)",
            &[&config.token, &salt],
        )
        .map_err(error)?;
        for leaf in leaves {
            tx.execute(
                "INSERT INTO journal_eval.leaves VALUES($1)",
                &[&leaf.as_bytes()],
            )
            .map_err(error)?;
        }
        for (kind, classification) in kinds {
            tx.execute(
                "INSERT INTO journal_eval.kinds VALUES($1,$2)",
                &[
                    &kind.as_bytes(),
                    &serde_json::to_vec(classification).map_err(error)?,
                ],
            )
            .map_err(error)?;
        }
        tx.commit().map_err(error)?;
        Ok(Self {
            config,
            writer: Mutex::new(client),
            salt: salt.to_vec(),
        })
    }
    pub fn open(config: EvalConfig) -> Result<Self> {
        let mut client = config.connect()?;
        let row = client
            .query_one("SELECT token,salt FROM journal_eval.meta WHERE id", &[])
            .map_err(error)?;
        if row.get::<_, String>(0) != config.token {
            return Err("database evaluation receipt mismatch".into());
        }
        Ok(Self {
            config,
            salt: row.get(1),
            writer: Mutex::new(client),
        })
    }
    pub fn signals(&self) -> Result<Vec<Value>> {
        self.writer
            .lock()
            .map_err(error)?
            .query("SELECT body FROM journal_eval.signals ORDER BY kind", &[])
            .map_err(error)?
            .iter()
            .map(|r| serde_json::from_slice(r.get::<_, &[u8]>(0)).map_err(error))
            .collect()
    }
}
impl JournalBackend for PgJournal {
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
        let mut client = self.writer.lock().map_err(error)?;
        let mut tx = client.transaction().map_err(error)?;
        // This row lock is held through COMMIT. No sequence can publish ahead
        // of a lower sequence in another connection; rollback consumes no IDs.
        let mut head: i64 = tx
            .query_one(
                "SELECT head FROM journal_eval.publication WHERE id FOR UPDATE",
                &[],
            )
            .map_err(error)?
            .get(0);
        let mut values = Vec::with_capacity(requests.len());
        for r in requests {
            let mut hash = Sha256::new();
            hash.update(&self.salt);
            hash.update(serde_json::to_vec(&(&r.owner, &r.event)).map_err(error)?);
            let fingerprint = hash.finalize().to_vec();
            let key = r.request_id.as_ref().map(|s| {
                let mut h = Sha256::new();
                h.update(&self.salt);
                h.update(s.as_bytes());
                h.finalize().to_vec()
            });
            if let Some(key) = &key
                && let Some(row) = tx
                    .query_opt(
                        "SELECT fingerprint,seq FROM journal_eval.receipts WHERE request=$1",
                        &[key],
                    )
                    .map_err(error)?
            {
                if row.get::<_, Vec<u8>>(0) != fingerprint {
                    return Err("request ID reused with different event or owner".into());
                }
                let seq: i64 = row.get(1);
                let row=tx.query_opt("SELECT body FROM journal_eval.records WHERE seq=$1", &[&seq]).map_err(error)?
                        .ok_or_else(||format!("request already committed as seq {seq}, but its raw record expired; refusing duplicate publication"))?;
                values.push(serde_json::from_slice(row.get::<_, &[u8]>(0)).map_err(error)?);
                continue;
            }
            let owner = crate::journal_backend::claimed_owner(&r.event, r.owner.as_deref())?;
            if let Some(owner) = &owner {
                let valid = tx
                    .query_opt(
                        "SELECT owner FROM journal_eval.leaves WHERE owner=$1",
                        &[&owner.as_bytes()],
                    )
                    .map_err(error)?
                    .is_some();
                if !valid {
                    return Err("event owner must be a known model leaf".into());
                }
            }
            let mut event = r.event;
            if event.get("ts").is_none() {
                event["ts"] = json!(Store::now());
            }
            if !event["ts"].is_string() {
                return Err("producer timestamp must be text".into());
            }
            head = head.checked_add(1).ok_or("publication sequence overflow")?;
            event["seq"] = json!(head);
            crate::privacy::sanitize(&self.salt, &mut event);
            let kind = event["kind"].as_str().unwrap().as_bytes();
            let known = tx
                .query_opt(
                    "SELECT kind FROM journal_eval.kinds WHERE kind=$1",
                    &[&kind],
                )
                .map_err(error)?
                .is_some();
            if !known {
                let signal = json!({"kind":"native-core/unclassified-kind","subject":event["kind"],"payload":{"kind":event["kind"],"class":"Domain","family":"Other","retention":"keep","reason":"not present in supplied classifications"}});
                tx.execute(
                    "INSERT INTO journal_eval.signals VALUES($1,$2) ON CONFLICT DO NOTHING",
                    &[&kind, &serde_json::to_vec(&signal).map_err(error)?],
                )
                .map_err(error)?;
            }
            tx.execute(
                "INSERT INTO journal_eval.records VALUES($1,$2,$3)",
                &[
                    &head,
                    &owner.as_deref().map(str::as_bytes),
                    &serde_json::to_vec(&event).map_err(error)?,
                ],
            )
            .map_err(error)?;
            if let Some(key) = key {
                tx.execute(
                    "INSERT INTO journal_eval.receipts VALUES($1,$2,$3)",
                    &[&key, &fingerprint, &head],
                )
                .map_err(error)?;
            }
            values.push(event);
        }
        tx.execute(
            "UPDATE journal_eval.publication SET head=$1 WHERE id",
            &[&head],
        )
        .map_err(error)?;
        tx.commit().map_err(error)?;
        Ok(values)
    }
    fn snapshot(&self, query: Query, cutoff: String) -> Result<Box<dyn Snapshot>> {
        crate::validate_hot_window(&cutoff)?;
        if !query.archive
            || query.hot
            || query.archive_only
            || query.since_ts.is_some()
            || query.until_ts.is_some()
            || query.head.is_some()
            || query.tail.is_some()
        {
            return Err("PostgreSQL evaluator supports full-history sequence-order snapshots only; hot/archive partitions and timestamp/head/tail ordering are not ported".into());
        }
        let mut client = self.config.connect()?;
        client
            .batch_execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            .map_err(error)?;
        let head = client
            .query_one("SELECT head FROM journal_eval.publication WHERE id", &[])
            .map_err(error)?
            .get(0);
        Ok(Box::new(PgSnapshot {
            client,
            head,
            after: 0,
            query,
        }))
    }
}
struct PgSnapshot {
    client: Client,
    head: i64,
    after: i64,
    query: Query,
}
impl Drop for PgSnapshot {
    fn drop(&mut self) {
        let _ = self.client.batch_execute("ROLLBACK");
    }
}
impl Snapshot for PgSnapshot {
    fn watermark(&self) -> i64 {
        self.head
    }
    fn read_page(&mut self, rows: usize) -> Result<Vec<Value>> {
        if !(1..=2048).contains(&rows) {
            return Err("snapshot pages require 1..=2048 records".into());
        }
        let mut values = Vec::with_capacity(rows);
        // Filtering is deliberately generic and bounded, not a search benchmark.
        while values.len() < rows {
            let limit = (rows - values.len()).min(512) as i64;
            let page=self.client.query("SELECT seq,body FROM journal_eval.records WHERE seq>$1 AND seq<=$2 ORDER BY seq LIMIT $3", &[&self.after,&self.head,&limit]).map_err(error)?;
            if page.is_empty() {
                break;
            }
            for row in page {
                self.after = row.get(0);
                let raw: Vec<u8> = row.get(1);
                let event = crate::Event::parse(String::from_utf8(raw).map_err(error)?)?;
                if crate::JournalIndex::matches(&event, &self.query) {
                    values.push(event.value()?);
                }
            }
        }
        Ok(values)
    }
}
