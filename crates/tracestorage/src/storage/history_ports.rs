//! SQLite implementation of the provider-neutral history ports. Only migration
//! initializes this optional schema; opening ordinary stage-1 readers is inert.
use super::*;
use crate::backend::{ProjectionCommit, ProjectionRow, ProjectionState, RowQuery, TailQuery};

fn valid_hash(hash: &str) -> Result<Vec<u8>> {
    if hash.len() != 64
        || !hash
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Err("Content hash must be 64 lowercase hexadecimal digits".into());
    }
    codec::unhex(hash).ok_or_else(|| "Invalid content hash".into())
}

fn json_bytes(value: &Value) -> Result<Vec<u8>> {
    serde_json::to_vec(value).map_err(err)
}
fn state(row: &rusqlite::Row<'_>) -> rusqlite::Result<(i64, Vec<u8>)> {
    Ok((row.get(0)?, row.get(1)?))
}
fn decode_state(value: Option<(i64, Vec<u8>)>) -> Result<Option<ProjectionState>> {
    value
        .map(|(seq, bytes)| {
            Ok(ProjectionState {
                seq,
                value: serde_json::from_slice(&bytes).map_err(err)?,
            })
        })
        .transpose()
}
impl Store {
    pub fn initialize_history(&self) -> Result<()> {
        self.conn
            .execute_batch(include_str!("history.sql"))
            .map_err(err)?;
        let key_type: String = self
            .conn
            .cached_query_row(
                "SELECT type FROM pragma_table_info('content_blobs') WHERE name='hash'",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        if key_type != "BLOB" {
            return Err(
                "Incompatible experimental content schema; use a fresh migration copy".into(),
            );
        }
        Ok(())
    }
    /// Content selection leaves the normalized event-payload dictionary intact.
    pub fn configure_content_dictionary(&mut self, bytes: &[u8]) -> Result<i64> {
        let existing:Option<i64>=self.conn.cached_query_row("SELECT CAST(value AS INTEGER) FROM store_meta WHERE key='content_compression_dictionary'",[],|r|r.get(0)).optional().map_err(err)?;
        if let Some(version) = existing {
            let old: Vec<u8> = self
                .conn
                .cached_query_row(
                    "SELECT bytes FROM compression_dictionaries WHERE version=?",
                    [version],
                    |r| r.get(0),
                )
                .map_err(err)?;
            if old != bytes {
                return Err("Content dictionary differs from the migration receipt".into());
            }
            return Ok(version);
        }
        self.begin()?;
        let result = (|| {
            let version:i64=self.conn.cached_query_row("INSERT INTO compression_dictionaries(codec,level,bytes,baseline_ratio) VALUES(1,3,?,1.0) RETURNING version",[bytes],|r|r.get(0)).map_err(err)?;
            self.conn
                .cached_execute(
                    "INSERT INTO store_meta VALUES('content_compression_dictionary',?)",
                    [version.to_string()],
                )
                .map_err(err)?;
            self.commit()?;
            Ok(version)
        })();
        if result.is_err() {
            self.rollback();
        }
        result
    }
    pub fn history_journal_kinds(&self) -> Result<Vec<String>> {
        self.conn
            .prepare_cached("SELECT name FROM kinds ORDER BY name")
            .map_err(err)?
            .query_map([], |r| r.get(0))
            .map_err(err)?
            .collect::<rusqlite::Result<Vec<_>>>()
            .map_err(err)
    }
    pub fn history_tail(&mut self, q: &TailQuery) -> Result<Vec<Value>> {
        if q.limit == 0 || q.limit > 8192 {
            return Err("History tail limit must be 1..8192".into());
        }
        let Some(lower) = q.after.checked_add(1) else {
            return Ok(vec![]);
        };
        if lower > q.through {
            return Ok(vec![]);
        }
        let query = crate::Query {
            kinds: q.kinds.clone(),
            min_seq: Some(lower),
            max_seq: Some(q.through),
            head: Some(q.limit as i64),
            sequence_order: true,
            ..Default::default()
        };
        let owned = self.conn.is_autocommit();
        if owned {
            self.conn.execute_batch("BEGIN").map_err(err)?;
        }
        let result = (|| {
            let mut values = Vec::new();
            // Pin the same read snapshot across both partitions. An archive
            // move between selections must neither duplicate nor hide a row.
            for partition in [0, 1] {
                let ids =
                    self.journal_ids(&query, partition, "", q.through, None, Some(q.limit))?;
                for id in ids {
                    values.push(self.journal_event(id)?);
                }
            }
            values.sort_unstable_by_key(|v| v["seq"].as_i64().unwrap_or(0));
            values.truncate(q.limit);
            Ok(values)
        })();
        if owned {
            self.conn
                .execute_batch(if result.is_ok() { "COMMIT" } else { "ROLLBACK" })
                .map_err(err)?;
        }
        result
    }
    pub fn history_sequence_at(&self, timestamp: &str, through: i64) -> Result<Option<i64>> {
        let bound = DateTime::parse_from_rfc3339(timestamp)
            .map_err(|_| "History timestamp must be RFC3339")?;
        let mut through = through;
        loop {
            let rows=self.conn.prepare_cached("SELECT e.seq,e.ts_ms,e.ts_id,t.exact FROM events e JOIN timestamps t ON t.id=e.ts_id WHERE e.stream=0 AND e.ts_ms<=? AND e.seq<=? ORDER BY e.seq DESC LIMIT 256").map_err(err)?.query_map(params![bound.timestamp_millis(),through],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,String>(3)?))).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
            if rows.is_empty() {
                return Ok(None);
            }
            for (seq, ms, shape, exact) in &rows {
                let text = time::format(*ms, *shape).unwrap_or_else(|| exact.clone());
                if DateTime::parse_from_rfc3339(&text).is_ok_and(|ts| ts <= bound) {
                    return Ok(Some(*seq));
                }
            }
            let Some(next) = rows.last().unwrap().0.checked_sub(1) else {
                return Ok(None);
            };
            through = next;
        }
    }
    pub fn history_projection_state(&self, name: &str) -> Result<Option<ProjectionState>> {
        let exists:bool=self.conn.cached_query_row("SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE name='projection_state' AND type='table')",[],|r|r.get(0)).map_err(err)?;
        if !exists {
            return Ok(None);
        }
        decode_state(
            self.conn
                .cached_query_row(
                    "SELECT seq,value FROM projection_state WHERE name=?",
                    [name],
                    state,
                )
                .optional()
                .map_err(err)?,
        )
    }
    pub fn history_projection_commit(&mut self, commit: &ProjectionCommit) -> Result<()> {
        if commit
            .previous
            .is_some_and(|previous| commit.state.seq <= previous)
        {
            return Err("Projection cursor must advance".into());
        }
        if let Some(previous) = commit.previous
            && (commit.rows.iter().any(|row| row.seq <= previous)
                || commit
                    .checkpoints
                    .iter()
                    .any(|checkpoint| checkpoint.seq <= previous))
        {
            return Err("Immutable projection rows/checkpoints cannot be inserted below the committed cursor".into());
        }
        if commit.rows.iter().any(|r| r.seq > commit.state.seq)
            || commit.checkpoints.iter().any(|s| s.seq > commit.state.seq)
        {
            return Err("Projection row/checkpoint exceeds published cursor".into());
        }
        self.begin()?;
        let result = (|| {
            if self.history_projection_state(&commit.name)?.map(|s| s.seq) != commit.previous {
                return Err("Projection cursor conflict; reload before retry".into());
            }
            for row in &commit.rows {
                let bytes = json_bytes(&row.value)?;
                let previous: Option<Vec<u8>> = self
                    .conn
                    .cached_query_row(
                        "SELECT value FROM projection_rows WHERE collection=? AND key=? AND seq=?",
                        params![row.collection, row.key, row.seq],
                        |r| r.get(0),
                    )
                    .optional()
                    .map_err(err)?;
                if previous.as_ref().is_some_and(|old| old != &bytes) {
                    return Err("Immutable projection row conflict".into());
                }
                self.conn
                    .cached_execute(
                        "INSERT OR IGNORE INTO projection_rows VALUES(?,?,?,?)",
                        params![row.collection, row.key, row.seq, bytes],
                    )
                    .map_err(err)?;
            }
            for checkpoint in &commit.checkpoints {
                let bytes = json_bytes(&checkpoint.value)?;
                let previous: Option<Vec<u8>> = self
                    .conn
                    .cached_query_row(
                        "SELECT value FROM projection_checkpoints WHERE name=? AND seq=?",
                        params![commit.name, checkpoint.seq],
                        |r| r.get(0),
                    )
                    .optional()
                    .map_err(err)?;
                if previous.as_ref().is_some_and(|old| old != &bytes) {
                    return Err("Immutable projection checkpoint conflict".into());
                }
                self.conn
                    .cached_execute(
                        "INSERT OR IGNORE INTO projection_checkpoints VALUES(?,?,?)",
                        params![commit.name, checkpoint.seq, bytes],
                    )
                    .map_err(err)?;
            }
            self.conn.cached_execute("INSERT INTO projection_state VALUES(?,?,?) ON CONFLICT(name) DO UPDATE SET seq=excluded.seq,value=excluded.value",params![commit.name,commit.state.seq,json_bytes(&commit.state.value)?]).map_err(err)?;
            self.commit()
        })();
        if result.is_err() {
            self.rollback();
        }
        result
    }
    pub fn history_projection_rows(&self, q: &RowQuery) -> Result<Vec<ProjectionRow>> {
        use rusqlite::types::Value as Sql;
        if q.limit == 0 || q.limit > 8192 {
            return Err("Projection row limit must be 1..8192".into());
        }
        let mut clauses = vec!["collection=?".to_owned(), "seq<=?".into()];
        let mut args: Vec<Sql> = vec![q.collection.clone().into(), q.through.into()];
        if let Some(key) = &q.key {
            clauses.push("key=?".into());
            args.push(key.clone().into());
        }
        if let Some(after) = &q.after {
            clauses.push(format!(
                "(seq,key){}(?,?)",
                if q.reverse { "<" } else { ">" }
            ));
            args.push(after.seq.into());
            args.push(after.key.clone().into());
        }
        args.push((q.limit as i64).into());
        let direction = if q.reverse { "DESC" } else { "ASC" };
        let sql = format!(
            "SELECT key,seq,value FROM projection_rows WHERE {} ORDER BY seq {direction},key {direction} LIMIT ?",
            clauses.join(" AND ")
        );
        let rows = self
            .conn
            .prepare_cached(&sql)
            .map_err(err)?
            .query_map(rusqlite::params_from_iter(args), |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, Vec<u8>>(2)?,
                ))
            })
            .map_err(err)?
            .collect::<rusqlite::Result<Vec<_>>>()
            .map_err(err)?;
        rows.into_iter()
            .map(|(key, seq, bytes)| {
                Ok(ProjectionRow {
                    collection: q.collection.clone(),
                    key,
                    seq,
                    value: serde_json::from_slice(&bytes).map_err(err)?,
                })
            })
            .collect()
    }
    pub fn history_projection_checkpoint(
        &self,
        name: &str,
        through: i64,
    ) -> Result<Option<ProjectionState>> {
        decode_state(self.conn.cached_query_row("SELECT seq,value FROM projection_checkpoints WHERE name=? AND seq<=? ORDER BY seq DESC LIMIT 1",params![name,through],state).optional().map_err(err)?)
    }
    pub fn history_projection_checkpoints(&self, name: &str) -> Result<Vec<i64>> {
        self.conn
            .prepare_cached("SELECT seq FROM projection_checkpoints WHERE name=? ORDER BY seq")
            .map_err(err)?
            .query_map([name], |r| r.get(0))
            .map_err(err)?
            .collect::<rusqlite::Result<Vec<_>>>()
            .map_err(err)
    }
    pub fn history_get_blob(&self, hash: &str) -> Result<Option<Vec<u8>>> {
        let key = valid_hash(hash)?;
        type Content = (u64, i64, Option<Vec<u8>>, Option<Vec<u8>>);
        let row: Option<Content> = self
            .conn
            .cached_query_row(
                "SELECT raw_size,codec,inline,blob FROM content_blobs WHERE hash=?",
                [key.as_slice()],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .optional()
            .map_err(err)?;
        let Some((size, codec, inline, blob)) = row else {
            return Ok(None);
        };
        let bytes = self.read_content(inline, blob)?;
        let raw = match codec {
            0 => bytes,
            1 => {
                zstd::bulk::decompress(&bytes, usize::try_from(size).map_err(err)?).map_err(err)?
            }
            2 => self.decompress_bytes(&bytes)?.into_owned(),
            _ => return Err("Unsupported content blob codec".into()),
        };
        if raw.len() as u64 != size || super::codec::hex(&Sha256::digest(&raw)) != hash {
            return Err("Content blob checksum mismatch".into());
        }
        if self
            .conn
            .is_readonly(rusqlite::DatabaseName::Main)
            .map_err(err)?
        {
            self.cap_reader_context()?;
        }
        Ok(Some(raw))
    }
    pub fn history_put_blob(
        &mut self,
        namespace: &str,
        suffix: &str,
        bytes: &[u8],
    ) -> Result<String> {
        let hash = super::codec::hex(&Sha256::digest(bytes));
        let exists = self.history_get_blob(&hash)?.is_some();
        let owned = self.conn.is_autocommit();
        if owned {
            self.begin()?;
        }
        let result = (|| {
            if !exists {
                let dictionary:Option<i64>=self.conn.cached_query_row("SELECT CAST(value AS INTEGER) FROM store_meta WHERE key='content_compression_dictionary'",[],|r|r.get(0)).optional().map_err(err)?;
                let (encoded_codec, compressed) =
                    if let Some(version) = dictionary.filter(|_| bytes.len() <= 64 * 1024 * 1024) {
                        (2, self.compress_frame(bytes, version)?)
                    } else {
                        (1, zstd::bulk::compress(bytes, 3).map_err(err)?)
                    };
                let (codec, encoded) = if compressed.len() < bytes.len() {
                    (encoded_codec, compressed)
                } else {
                    (0, bytes.to_vec())
                };
                let (inline, blob) = self.store_content(encoded)?;
                self.conn
                    .cached_execute(
                        "INSERT OR IGNORE INTO content_blobs VALUES(?,?,?,?,?)",
                        params![
                            codec::unhex(&hash).unwrap(),
                            bytes.len() as i64,
                            codec,
                            inline,
                            blob
                        ],
                    )
                    .map_err(err)?;
            }
            self.conn
                .cached_execute(
                    "INSERT OR IGNORE INTO content_aliases VALUES(?,?,?)",
                    params![namespace, codec::unhex(&hash).unwrap(), suffix],
                )
                .map_err(err)?;
            if owned {
                self.commit()?;
            }
            Ok(hash)
        })();
        if result.is_err() && owned {
            self.rollback();
        }
        result
    }
    pub fn history_blob_aliases(&self, namespace: &str, hash: &str) -> Result<Vec<String>> {
        let key = valid_hash(hash)?;
        self.conn
            .prepare_cached(
                "SELECT suffix FROM content_aliases WHERE namespace=? AND hash=? ORDER BY suffix",
            )
            .map_err(err)?
            .query_map(params![namespace, key], |r| r.get(0))
            .map_err(err)?
            .collect::<rusqlite::Result<Vec<_>>>()
            .map_err(err)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::backend::{Backend, EmbeddedBackend, RowCursor};
    fn fixture() -> (PathBuf, EmbeddedBackend) {
        let root = std::env::temp_dir().join(format!(
            "history-ports-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut store = Store::create(&root).unwrap();
        store.initialize_history().unwrap();
        for (seq, ts, archived) in [
            (1, "2099-01-01T00:00:00.000Z", true),
            (2, "2020-01-01T00:00:00.000Z", false),
            (3, "2020-01-01T00:00:00.000Z", true),
        ] {
            store.import_journal(json!({"seq":seq,"ts":ts,"kind":"element/changed","payload":{"element_id":"E"},"elements":["E"]}),"fixture",archived,"").unwrap();
        }
        store.finish_migration().unwrap();
        drop(store);
        let backend = EmbeddedBackend::open(&root).unwrap();
        (root, backend)
    }
    #[test]
    fn content_batch_deduplicates_and_rolls_back_metadata_on_corruption() {
        let (root, backend) = fixture();
        let hashes = backend
            .put_blobs(
                "blobs",
                ".md",
                &[b"a".to_vec(), b"b".to_vec(), b"a".to_vec()],
            )
            .unwrap();
        assert_eq!(hashes[0], hashes[2]);
        assert_eq!(backend.get_blob(&hashes[1]).unwrap(), Some(b"b".to_vec()));
        let store = Store::open(&root).unwrap();
        store
            .conn
            .execute(
                "UPDATE content_blobs SET raw_size=7 WHERE hash=?",
                [codec::unhex(&hashes[1]).unwrap()],
            )
            .unwrap();
        drop(store);
        let fresh = b"must not be partially published".to_vec();
        let hash = codec::hex(&Sha256::digest(&fresh));
        assert!(
            backend
                .put_blobs("blobs", ".md", &[fresh, b"b".to_vec()])
                .unwrap_err()
                .contains("checksum")
        );
        assert!(backend.get_blob(&hash).unwrap().is_none());
        assert!(backend.blob_aliases("blobs", &hash).unwrap().is_empty());
    }
    #[test]
    fn backend_tail_merges_interleaved_partitions_and_time_resolves_max_sequence() {
        let (root, backend) = fixture();
        let mut after = 0;
        for expected in [1, 2, 3] {
            let rows = backend
                .tail_events(&TailQuery {
                    after,
                    through: 3,
                    kinds: Some(vec!["element/changed".into()]),
                    limit: 1,
                })
                .unwrap();
            assert_eq!(rows.len(), 1);
            after = rows[0]["seq"].as_i64().unwrap();
            assert_eq!(after, expected);
        }
        assert_eq!(
            backend
                .sequence_at("2020-01-01T00:00:00.000Z", i64::MAX)
                .unwrap(),
            Some(3)
        );
        assert_eq!(
            backend
                .sequence_at("2019-01-01T00:00:00.000Z", i64::MAX)
                .unwrap(),
            None
        );
        assert_eq!(backend.journal_head().unwrap(), 3);
        assert_eq!(backend.journal_kinds().unwrap(), ["element/changed"]);
        assert!(
            backend
                .tail_events(&TailQuery {
                    after: 0,
                    through: 3,
                    kinds: None,
                    limit: 0
                })
                .is_err()
        );
        drop(backend);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn history_time_uses_instants_offsets_and_nanoseconds_and_ignores_opaque_text() {
        let (root, backend) = fixture();
        let mut writer = Store::open(&root).unwrap();
        for (seq, ts) in [
            (4, "2020-01-01T03:00:00.000000001+03:00"),
            (5, "opaque"),
            (6, "2020-01-01T04:00:00+03:00"),
        ] {
            writer
                .import_journal(
                    json!({"seq":seq,"ts":ts,"kind":"sample","payload":{},"elements":[]}),
                    "fixture",
                    false,
                    "",
                )
                .unwrap();
        }
        assert_eq!(
            backend
                .sequence_at("2020-01-01T00:00:00.000000000Z", i64::MAX)
                .unwrap(),
            Some(3)
        );
        assert_eq!(
            backend
                .sequence_at("2020-01-01T00:00:00.000000001Z", i64::MAX)
                .unwrap(),
            Some(4)
        );
        assert_eq!(
            backend
                .sequence_at("2020-01-01T01:00:00Z", i64::MAX)
                .unwrap(),
            Some(6)
        );
        assert!(backend.sequence_at("bad", i64::MAX).is_err());
        drop(writer);
        drop(backend);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn atomic_projection_cas_immutable_checkpoints_and_same_sequence_paging() {
        let (root, backend) = fixture();
        let rows = ["a", "b", "c", "d"]
            .into_iter()
            .map(|key| ProjectionRow {
                collection: "versions".into(),
                key: key.into(),
                seq: 3,
                value: json!({"key":key}),
            })
            .collect();
        let commit = ProjectionCommit {
            name: "history".into(),
            previous: None,
            state: ProjectionState {
                seq: 3,
                value: json!({"count":4}),
            },
            rows,
            checkpoints: vec![ProjectionState {
                seq: 1,
                value: json!({"base":true}),
            }],
        };
        backend.commit_projection(&commit).unwrap();
        assert!(
            backend
                .commit_projection(&commit)
                .unwrap_err()
                .contains("cursor conflict")
        );
        let mut query = RowQuery {
            collection: "versions".into(),
            key: None,
            after: None,
            through: 3,
            limit: 2,
            reverse: false,
        };
        let first = backend.projection_rows(&query).unwrap();
        assert_eq!(
            first.iter().map(|r| r.key.as_str()).collect::<Vec<_>>(),
            ["a", "b"]
        );
        query.after = Some(RowCursor {
            seq: 3,
            key: "b".into(),
        });
        assert_eq!(
            backend
                .projection_rows(&query)
                .unwrap()
                .iter()
                .map(|r| r.key.as_str())
                .collect::<Vec<_>>(),
            ["c", "d"]
        );
        query.reverse = true;
        query.after = None;
        assert_eq!(
            backend
                .projection_rows(&query)
                .unwrap()
                .iter()
                .map(|r| r.key.as_str())
                .collect::<Vec<_>>(),
            ["d", "c"]
        );
        assert_eq!(backend.projection_checkpoints("history").unwrap(), [1]);
        assert!(
            backend
                .projection_checkpoint("history", 0)
                .unwrap()
                .is_none()
        );
        assert_eq!(
            backend
                .projection_checkpoint("history", 3)
                .unwrap()
                .unwrap()
                .value,
            json!({"base":true})
        );
        let bad = ProjectionCommit {
            previous: Some(3),
            state: ProjectionState {
                seq: 4,
                value: Value::Null,
            },
            rows: vec![ProjectionRow {
                value: json!("conflict"),
                ..commit.rows[0].clone()
            }],
            ..commit
        };
        assert!(
            backend
                .commit_projection(&bad)
                .unwrap_err()
                .contains("Immutable projection row")
        );
        assert_eq!(backend.projection_state("history").unwrap().unwrap().seq, 3);
        drop(backend);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn content_keys_aliases_integrity_and_readonly_backend() {
        let (root, backend) = fixture();
        let bytes = b"---\nid: E\n---\nHistorical text\n".repeat(1000);
        let hash = backend.put_blob("blobs", ".md", &bytes).unwrap();
        assert_eq!(backend.put_blob("assets", ".bin", &bytes).unwrap(), hash);
        assert_eq!(backend.get_blob(&hash).unwrap(), Some(bytes.clone()));
        assert_eq!(backend.blob_aliases("blobs", &hash).unwrap(), [".md"]);
        assert_eq!(backend.blob_aliases("assets", &hash).unwrap(), [".bin"]);
        let readonly = EmbeddedBackend::open_readonly(&root).unwrap();
        assert_eq!(readonly.get_blob(&hash).unwrap(), Some(bytes));
        assert!(readonly.put_blob("blobs", ".txt", b"forbidden").is_err());
        assert!(readonly.blob_aliases("blobs", "../../escape").is_err());
        assert_eq!(backend.blob_aliases("blobs", &hash).unwrap(), [".md"]);
        let db = Connection::open(path(&root)).unwrap();
        db.execute(
            "UPDATE content_blobs SET inline=?,blob=NULL WHERE hash=?",
            params![b"broken".as_slice(), codec::unhex(&hash).unwrap()],
        )
        .unwrap();
        assert!(backend.get_blob(&hash).is_err());
        drop(db);
        drop(readonly);
        drop(backend);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn bounded_tail_is_exact_during_concurrent_partition_moves() {
        let (root, backend) = fixture();
        let mut writer = Store::open(&root).unwrap();
        writer.begin().unwrap();
        for seq in 4..=1000 {
            writer.import_journal(json!({"seq":seq,"ts":"2026-01-01T00:00:00Z","kind":"element/changed","payload":{},"elements":[]}),"fixture",false,"").unwrap();
        }
        writer.commit().unwrap();
        drop(writer);
        let path = path(&root);
        let moving = std::thread::spawn(move || {
            let db = Connection::open(path).unwrap();
            db.busy_timeout(std::time::Duration::from_secs(5)).unwrap();
            for turn in 0..40 {
                db.execute("UPDATE events SET archived=? WHERE stream=0", [turn % 2])
                    .unwrap();
                std::thread::yield_now();
            }
        });
        let mut after = 0;
        while after < 1000 {
            let rows = backend
                .tail_events(&TailQuery {
                    after,
                    through: 1000,
                    kinds: None,
                    limit: 32,
                })
                .unwrap();
            assert!(!rows.is_empty());
            for row in rows {
                after += 1;
                assert_eq!(row["seq"], after);
            }
        }
        moving.join().unwrap();
        drop(backend);
        std::fs::remove_dir_all(root).unwrap();
    }
}
