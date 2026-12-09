//! A generic persistent tuple set. JSON remains an explicit readable checkpoint;
//! each added tuple is a small SQLite transaction rather than a full rewrite.
use crate::Result;
use rusqlite::{Connection, params};
use serde_json::{Value, json};
use std::{
    fs,
    path::{Path, PathBuf},
};
pub struct KeySet {
    json_path: PathBuf,
    conn: Connection,
}
impl KeySet {
    pub fn open(path: impl AsRef<Path>) -> Result<Self> {
        let json_path = path.as_ref().to_owned();
        if let Some(parent) = json_path.parent() {
            fs::create_dir_all(parent).map_err(|e| e.to_string())?;
        }
        let conn = Connection::open(json_path.with_extension("native.sqlite3"))
            .map_err(|e| e.to_string())?;
        conn.busy_timeout(std::time::Duration::from_secs(5))
            .map_err(|e| e.to_string())?;
        conn.execute_batch("PRAGMA journal_mode=WAL;CREATE TABLE IF NOT EXISTS tuple_keys(value TEXT PRIMARY KEY);CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT);").map_err(|e|e.to_string())?;
        let mut this = Self { json_path, conn };
        let imported: bool = this
            .conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM metadata WHERE key='imported')",
                [],
                |r| r.get(0),
            )
            .map_err(|e| e.to_string())?;
        if !imported {
            let value = fs::read_to_string(&this.json_path)
                .ok()
                .and_then(|s| serde_json::from_str::<Value>(&s).ok())
                .unwrap_or_else(|| json!({}));
            let keys: Vec<Vec<String>> = value
                .get("keys")
                .and_then(Value::as_array)
                .map(|v| {
                    v.iter()
                        .filter_map(|v| {
                            v.as_array().map(|a| {
                                a.iter()
                                    .map(|v| {
                                        v.as_str()
                                            .map(str::to_owned)
                                            .unwrap_or_else(|| v.to_string())
                                    })
                                    .collect()
                            })
                        })
                        .collect()
                })
                .unwrap_or_default();
            this.add(&keys)?;
            this.metadata(
                value.get("seq").and_then(Value::as_i64).unwrap_or(0),
                value.get("day").and_then(Value::as_str).unwrap_or(""),
            )?;
            this.conn
                .execute("INSERT INTO metadata VALUES('imported','1')", [])
                .map_err(|e| e.to_string())?;
        }
        Ok(this)
    }
    pub fn add(&mut self, keys: &[Vec<String>]) -> Result<usize> {
        let tx = self.conn.transaction().map_err(|e| e.to_string())?;
        let mut count = 0;
        {
            let mut statement = tx
                .prepare("INSERT OR IGNORE INTO tuple_keys(value) VALUES(?)")
                .map_err(|e| e.to_string())?;
            for key in keys {
                count += statement
                    .execute([serde_json::to_string(key).map_err(|e| e.to_string())?])
                    .map_err(|e| e.to_string())?;
            }
        }
        tx.commit().map_err(|e| e.to_string())?;
        Ok(count)
    }
    pub fn contains(&self, key: &[String]) -> Result<bool> {
        self.conn
            .query_row(
                "SELECT EXISTS(SELECT 1 FROM tuple_keys WHERE value=?)",
                [serde_json::to_string(key).map_err(|e| e.to_string())?],
                |r| r.get(0),
            )
            .map_err(|e| e.to_string())
    }
    pub fn metadata(&mut self, seq: i64, day: &str) -> Result<()> {
        let tx = self.conn.transaction().map_err(|e| e.to_string())?;
        tx.execute("INSERT INTO metadata VALUES('seq',?) ON CONFLICT(key) DO UPDATE SET value=CAST(MAX(CAST(value AS INTEGER),CAST(excluded.value AS INTEGER)) AS TEXT)",[seq.to_string()]).map_err(|e|e.to_string())?;
        tx.execute("INSERT INTO metadata VALUES('day',?) ON CONFLICT(key) DO UPDATE SET value=MAX(value,excluded.value)",[day]).map_err(|e|e.to_string())?;
        tx.commit().map_err(|e| e.to_string())
    }
    pub fn snapshot(&self) -> Result<Value> {
        let keys = self
            .conn
            .prepare("SELECT value FROM tuple_keys ORDER BY value")
            .map_err(|e| e.to_string())?
            .query_map([], |r| r.get::<_, String>(0))
            .map_err(|e| e.to_string())?
            .map(|row| {
                serde_json::from_str::<Value>(&row.map_err(|e| e.to_string())?)
                    .map_err(|e| e.to_string())
            })
            .collect::<Result<Vec<_>>>()?;
        let read = |key: &str| {
            self.conn
                .query_row(
                    "SELECT value FROM metadata WHERE key=?",
                    params![key],
                    |r| r.get::<_, String>(0),
                )
                .map_err(|e| e.to_string())
        };
        Ok(
            json!({"keys":keys,"seq":read("seq")?.parse::<i64>().map_err(|e|e.to_string())?,"day":read("day")?}),
        )
    }
    pub fn checkpoint(&self) -> Result<()> {
        let snapshot = self.snapshot()?;
        let temp = self.json_path.with_extension(format!(
            "{}.{}.tmp",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .map_err(|e| e.to_string())?
                .as_nanos()
        ));
        fs::write(
            &temp,
            serde_json::to_vec(&snapshot).map_err(|e| e.to_string())?,
        )
        .map_err(|e| e.to_string())?;
        fs::rename(temp, &self.json_path).map_err(|e| e.to_string())
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn imports_a_readable_checkpoint_and_persists_only_deltas() {
        let root = std::env::temp_dir().join(format!("se-keys-{}", std::process::id()));
        fs::create_dir_all(&root).unwrap();
        let path = root.join("keys.json");
        fs::write(
            &path,
            r#"{"keys":[["r","f","k"]],"seq":3,"day":"2099-01-01"}"#,
        )
        .unwrap();
        let mut keys = KeySet::open(&path).unwrap();
        let key = vec!["r".into(), "f".into(), "new".into()];
        keys.add(std::slice::from_ref(&key)).unwrap();
        assert!(keys.contains(&key).unwrap());
        assert!(!fs::read_to_string(&path).unwrap().contains("new"));
        keys.metadata(4, "2099-01-02").unwrap();
        keys.checkpoint().unwrap();
        assert!(fs::read_to_string(&path).unwrap().contains("new"));
    }
}
