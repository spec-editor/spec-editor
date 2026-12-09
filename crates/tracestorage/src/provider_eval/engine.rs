use super::{Result, error};
use crate::postgres_eval::EvalConfig;
use heed::{Env, WithoutTls, types::Bytes};
use redb::{ReadableDatabase, ReadableTable, TableDefinition};
use serde::{Deserialize, Serialize};
use std::{
    ops::Bound::{Excluded, Included},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
};

const TABLE: TableDefinition<&[u8], &[u8]> = TableDefinition::new("journal_eval");
const MAP_BYTES: usize = 64 * 1024 * 1024 * 1024;
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "provider", rename_all = "lowercase")]
pub enum Engine {
    Sqlite,
    Redb,
    Lmdb,
    Postgres { config: PathBuf },
}
pub(super) trait Transaction {
    fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>>;
    fn put(&mut self, key: &[u8], value: &[u8]) -> Result<()>;
}
pub(super) enum Database {
    Sqlite {
        path: PathBuf,
        writer: Mutex<rusqlite::Connection>,
    },
    Redb(Arc<redb::Database>),
    Lmdb {
        env: Env<WithoutTls>,
        table: heed::Database<Bytes, Bytes>,
    },
    Postgres {
        config: EvalConfig,
        writer: Box<Mutex<PgSession>>,
    },
}
pub(super) struct PgSession {
    client: postgres::Client,
    get: postgres::Statement,
    put: postgres::Statement,
    range: postgres::Statement,
    lock: postgres::Statement,
}
impl PgSession {
    fn new(mut client: postgres::Client) -> Result<Self> {
        let get = client
            .prepare("SELECT v FROM journal_eval.kv WHERE k=$1")
            .map_err(error)?;
        let put=client.prepare("INSERT INTO journal_eval.kv VALUES($1,$2) ON CONFLICT(k) DO UPDATE SET v=excluded.v").map_err(error)?;
        let range = client
            .prepare("SELECT k,v FROM journal_eval.kv WHERE k>$1 AND k<=$2 ORDER BY k LIMIT $3")
            .map_err(error)?;
        let lock = client
            .prepare("SELECT v FROM journal_eval.kv WHERE k=$1 FOR UPDATE")
            .map_err(error)?;
        Ok(Self {
            client,
            get,
            put,
            range,
            lock,
        })
    }
}
fn sqlite(path: &Path) -> Result<rusqlite::Connection> {
    let c =
        rusqlite::Connection::open_with_flags(path, rusqlite::OpenFlags::SQLITE_OPEN_READ_WRITE)
            .map_err(error)?;
    c.busy_timeout(std::time::Duration::from_millis(150))
        .map_err(error)?;
    c.execute_batch("PRAGMA synchronous=FULL;PRAGMA fullfsync=ON;PRAGMA checkpoint_fullfsync=ON;PRAGMA cache_size=-8192;PRAGMA mmap_size=0;")
        .map_err(error)?;
    Ok(c)
}
impl Database {
    pub(super) fn initialize(root: &Path, engine: Engine) -> Result<Self> {
        match &engine {
            Engine::Sqlite => {
                let c = rusqlite::Connection::open(root.join("journal.sqlite")).map_err(error)?;
                c.execute_batch("PRAGMA journal_mode=WAL;PRAGMA synchronous=FULL;CREATE TABLE journal_eval(k BLOB PRIMARY KEY,v BLOB NOT NULL) WITHOUT ROWID;").map_err(error)?;
            }
            Engine::Redb => {
                let db = redb::Database::builder()
                    .set_cache_size(8 * 1024 * 1024)
                    .create(root.join("journal.redb"))
                    .map_err(error)?;
                let tx = db.begin_write().map_err(error)?;
                tx.open_table(TABLE).map_err(error)?;
                tx.commit().map_err(error)?;
            }
            Engine::Lmdb => {
                let env = lmdb(root)?;
                let mut tx = env.write_txn().map_err(error)?;
                env.create_database::<Bytes, Bytes>(&mut tx, Some("journal_eval"))
                    .map_err(error)?;
                tx.commit().map_err(error)?;
            }
            Engine::Postgres { config } => {
                let config: EvalConfig =
                    serde_json::from_slice(&std::fs::read(config).map_err(error)?)
                        .map_err(error)?;
                let mut c = config.connect()?;
                let empty:bool=c.query_one("SELECT NOT EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname NOT LIKE 'pg_%' AND n.nspname<>'information_schema')",&[]).map_err(error)?.get(0);
                if !empty {
                    return Err("refusing to initialize a nonempty evaluation database".into());
                }
                c.batch_execute("CREATE SCHEMA journal_eval;CREATE TABLE journal_eval.kv(k BYTEA PRIMARY KEY,v BYTEA NOT NULL)").map_err(error)?;
            }
        }
        Self::open(root, engine)
    }
    pub(super) fn open(root: &Path, engine: Engine) -> Result<Self> {
        Ok(match engine {
            Engine::Sqlite => Self::Sqlite {
                path: root.join("journal.sqlite"),
                writer: Mutex::new(sqlite(&root.join("journal.sqlite"))?),
            },
            Engine::Redb => Self::Redb(Arc::new(
                redb::Database::builder()
                    .set_cache_size(8 * 1024 * 1024)
                    .open(root.join("journal.redb"))
                    .map_err(error)?,
            )),
            Engine::Lmdb => {
                let env = lmdb(root)?;
                let tx = env.read_txn().map_err(error)?;
                let table = env
                    .open_database(&tx, Some("journal_eval"))
                    .map_err(error)?
                    .ok_or("missing journal table")?;
                tx.commit().map_err(error)?;
                Self::Lmdb { env, table }
            }
            Engine::Postgres { config } => {
                let config: EvalConfig =
                    serde_json::from_slice(&std::fs::read(config).map_err(error)?)
                        .map_err(error)?;
                Self::Postgres {
                    writer: Box::new(Mutex::new(PgSession::new(config.connect()?)?)),
                    config,
                }
            }
        })
    }
    pub(super) fn write<T>(&self, f: impl FnOnce(&mut dyn Transaction) -> Result<T>) -> Result<T> {
        match self {
            Self::Sqlite { writer, .. } => {
                let mut c = writer.lock().map_err(error)?;
                let tx = c
                    .transaction_with_behavior(rusqlite::TransactionBehavior::Immediate)
                    .map_err(error)?;
                let out = f(&mut SqliteTx(&tx))?;
                tx.commit().map_err(error)?;
                Ok(out)
            }
            Self::Redb(db) => {
                let mut tx = db.begin_write().map_err(error)?;
                tx.set_durability(redb::Durability::Immediate)
                    .map_err(error)?;
                // Stable default: checksummed one-phase durable commit. The
                // pilot additionally measured conservative two-phase commits.
                tx.set_two_phase_commit(false);
                let out = f(&mut RedbTx(tx.open_table(TABLE).map_err(error)?))?;
                tx.commit().map_err(error)?;
                Ok(out)
            }
            Self::Lmdb { env, table } => {
                let mut tx = env.write_txn().map_err(error)?;
                let out = f(&mut LmdbTx {
                    tx: &mut tx,
                    table: *table,
                })?;
                tx.commit().map_err(error)?;
                Ok(out)
            }
            Self::Postgres { writer, .. } => {
                let mut session = writer.lock().map_err(error)?;
                let get = session.get.clone();
                let put = session.put.clone();
                let lock = session.lock.clone();
                let mut tx = session.client.transaction().map_err(error)?;
                // Held through commit. Initialization's empty head is protected
                // by the fresh-db boundary; subsequent writes lock publication.
                let head = tx
                    .query_opt(&lock, &[&b"h".as_slice()])
                    .map_err(error)?
                    .map(|r| r.get(0));
                let out = f(&mut PgTx {
                    tx: Mutex::new(&mut tx),
                    get,
                    put,
                    head,
                })?;
                tx.commit().map_err(error)?;
                Ok(out)
            }
        }
    }
    pub(super) fn reader(&self) -> Result<Reader> {
        Ok(match self {
            Self::Sqlite { path, .. } => {
                let c = rusqlite::Connection::open_with_flags(
                    path,
                    rusqlite::OpenFlags::SQLITE_OPEN_READ_ONLY,
                )
                .map_err(error)?;
                c.execute_batch("PRAGMA cache_size=-8192;PRAGMA mmap_size=0;BEGIN DEFERRED;")
                    .map_err(error)?;
                Reader::Sqlite(c)
            }
            Self::Redb(db) => Reader::Redb(db.begin_read().map_err(error)?),
            Self::Lmdb { env, table } => Reader::Lmdb {
                tx: env.clone().static_read_txn().map_err(error)?,
                table: *table,
            },
            Self::Postgres { config, .. } => {
                let mut session = PgSession::new(config.connect()?)?;
                session
                    .client
                    .batch_execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
                    .map_err(error)?;
                Reader::Postgres(Mutex::new(session))
            }
        })
    }
}
fn lmdb(root: &Path) -> Result<Env<WithoutTls>> {
    let path = root.join("lmdb");
    std::fs::create_dir_all(&path).map_err(error)?;
    // Private evaluator files only; never externally overwritten/resized while
    // open. All handles use the same flags and map reservation, with normal locks.
    unsafe {
        heed::EnvOpenOptions::new()
            .read_txn_without_tls()
            .map_size(MAP_BYTES)
            .max_dbs(1)
            .max_readers(128)
            .open(path)
    }
    .map_err(error)
}
struct SqliteTx<'a>(&'a rusqlite::Transaction<'a>);
impl Transaction for SqliteTx<'_> {
    fn get(&self, k: &[u8]) -> Result<Option<Vec<u8>>> {
        use rusqlite::OptionalExtension;
        self.0
            .prepare_cached("SELECT v FROM journal_eval WHERE k=?")
            .map_err(error)?
            .query_row([k], |r| r.get(0))
            .optional()
            .map_err(error)
    }
    fn put(&mut self, k: &[u8], v: &[u8]) -> Result<()> {
        self.0
            .prepare_cached(
                "INSERT INTO journal_eval VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            )
            .map_err(error)?
            .execute([k, v])
            .map_err(error)?;
        Ok(())
    }
}
struct RedbTx<'a>(redb::Table<'a, &'static [u8], &'static [u8]>);
impl Transaction for RedbTx<'_> {
    fn get(&self, k: &[u8]) -> Result<Option<Vec<u8>>> {
        Ok(self.0.get(k).map_err(error)?.map(|v| v.value().to_vec()))
    }
    fn put(&mut self, k: &[u8], v: &[u8]) -> Result<()> {
        self.0.insert(k, v).map_err(error)?;
        Ok(())
    }
}
struct LmdbTx<'a, 'e> {
    tx: &'a mut heed::RwTxn<'e>,
    table: heed::Database<Bytes, Bytes>,
}
impl Transaction for LmdbTx<'_, '_> {
    fn get(&self, k: &[u8]) -> Result<Option<Vec<u8>>> {
        Ok(self
            .table
            .get(self.tx, k)
            .map_err(error)?
            .map(<[u8]>::to_vec))
    }
    fn put(&mut self, k: &[u8], v: &[u8]) -> Result<()> {
        self.table.put(self.tx, k, v).map_err(error)
    }
}
struct PgTx<'a, 'c> {
    tx: Mutex<&'a mut postgres::Transaction<'c>>,
    get: postgres::Statement,
    put: postgres::Statement,
    head: Option<Vec<u8>>,
}
impl Transaction for PgTx<'_, '_> {
    fn get(&self, k: &[u8]) -> Result<Option<Vec<u8>>> {
        if k == b"h" {
            return Ok(self.head.clone());
        }
        Ok(self
            .tx
            .lock()
            .map_err(error)?
            .query_opt(&self.get, &[&k])
            .map_err(error)?
            .map(|r| r.get(0)))
    }
    fn put(&mut self, k: &[u8], v: &[u8]) -> Result<()> {
        self.tx
            .lock()
            .map_err(error)?
            .execute(&self.put, &[&k, &v])
            .map_err(error)?;
        if k == b"h" {
            self.head = Some(v.to_vec());
        }
        Ok(())
    }
}
pub(super) enum Reader {
    Sqlite(rusqlite::Connection),
    Redb(redb::ReadTransaction),
    Lmdb {
        tx: heed::RoTxn<'static, WithoutTls>,
        table: heed::Database<Bytes, Bytes>,
    },
    Postgres(Mutex<PgSession>),
}
impl Reader {
    pub(super) fn get(&self, k: &[u8]) -> Result<Option<Vec<u8>>> {
        Ok(match self {
            Self::Sqlite(c) => {
                use rusqlite::OptionalExtension;
                c.query_row("SELECT v FROM journal_eval WHERE k=?", [k], |r| r.get(0))
                    .optional()
                    .map_err(error)?
            }
            Self::Redb(tx) => tx
                .open_table(TABLE)
                .map_err(error)?
                .get(k)
                .map_err(error)?
                .map(|v| v.value().to_vec()),
            Self::Lmdb { tx, table } => table.get(tx, k).map_err(error)?.map(<[u8]>::to_vec),
            Self::Postgres(c) => {
                let mut s = c.lock().map_err(error)?;
                let get = s.get.clone();
                s.client
                    .query_opt(&get, &[&k])
                    .map_err(error)?
                    .map(|r| r.get(0))
            }
        })
    }
    /// Start excluded, end included; at most 2048 owned values, no history cache.
    pub(super) fn range(
        &self,
        start: &[u8],
        end: &[u8],
        rows: usize,
    ) -> Result<Vec<(Vec<u8>, Vec<u8>)>> {
        if !(1..=2048).contains(&rows) {
            return Err("range pages require 1..=2048 rows".into());
        }
        match self {
            Self::Sqlite(c) => c
                .prepare_cached(
                    "SELECT k,v FROM journal_eval WHERE k>? AND k<=? ORDER BY k LIMIT ?",
                )
                .map_err(error)?
                .query_map(rusqlite::params![start, end, rows as i64], |r| {
                    Ok((r.get(0)?, r.get(1)?))
                })
                .map_err(error)?
                .collect::<std::result::Result<Vec<_>, _>>()
                .map_err(error),
            Self::Redb(tx) => tx
                .open_table(TABLE)
                .map_err(error)?
                .range::<&[u8]>((Excluded(start), Included(end)))
                .map_err(error)?
                .take(rows)
                .map(|r| {
                    r.map(|(k, v)| (k.value().to_vec(), v.value().to_vec()))
                        .map_err(error)
                })
                .collect(),
            Self::Lmdb { tx, table } => table
                .range(tx, &(Excluded(start), Included(end)))
                .map_err(error)?
                .take(rows)
                .map(|r| r.map(|(k, v)| (k.to_vec(), v.to_vec())).map_err(error))
                .collect(),
            Self::Postgres(c) => {
                let mut s = c.lock().map_err(error)?;
                let range = s.range.clone();
                Ok(s.client
                    .query(&range, &[&start, &end, &(rows as i64)])
                    .map_err(error)?
                    .into_iter()
                    .map(|r| (r.get(0), r.get(1)))
                    .collect())
            }
        }
    }
}
impl Drop for Reader {
    fn drop(&mut self) {
        if let Self::Postgres(c) = self
            && let Ok(c) = c.get_mut()
        {
            let _ = c.client.batch_execute("ROLLBACK");
        }
    }
}
