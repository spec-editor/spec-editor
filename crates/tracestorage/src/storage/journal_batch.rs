//! Coalesced transactions and retry receipts. No second decoded event store.
use super::*;
use crate::journal_backend::Append;
impl Store {
    /// One raw-operation batch and its retry receipt share a transaction.
    pub fn append_operations_idempotent(
        &mut self,
        request_id: &str,
        events: Vec<Value>,
    ) -> Result<Vec<Value>> {
        if request_id.is_empty()
            || request_id.len() > 128
            || events.is_empty()
            || events.len() > 256
        {
            return Err("operation request needs a stable ID and 1..256 events".into());
        }
        let mut fingerprint = Sha256::new();
        fingerprint.update(&self.salt);
        fingerprint.update(serde_json::to_vec(&events).map_err(err)?);
        let fingerprint = fingerprint.finalize().to_vec();
        let mut key = Sha256::new();
        key.update(&self.salt);
        key.update(request_id.as_bytes());
        let key = key.finalize().to_vec();
        self.begin()?;
        let result = (|| {
            self.conn.execute_batch("CREATE TABLE IF NOT EXISTS operation_receipts(request BLOB PRIMARY KEY,fingerprint BLOB NOT NULL,sequences BLOB NOT NULL) WITHOUT ROWID").map_err(err)?;
            let receipt: Option<(Vec<u8>, Vec<u8>)> = self
                .conn
                .cached_query_row(
                    "SELECT fingerprint,sequences FROM operation_receipts WHERE request=?",
                    [&key],
                    |r| Ok((r.get(0)?, r.get(1)?)),
                )
                .optional()
                .map_err(err)?;
            if let Some((old, sequences)) = receipt {
                if old != fingerprint {
                    return Err("request ID reused with different operation events".into());
                }
                let seqs: Vec<i64> = serde_json::from_slice(&sequences).map_err(err)?;
                return seqs.into_iter().map(|seq|{
                    let id:Option<i64>=self.conn.cached_query_row("SELECT event FROM runtime_views WHERE seq=?",[seq],|r|r.get(0)).optional().map_err(err)?;
                    self.operation_event(id.ok_or("operation request already committed but raw record expired; refusing duplicate publication")?)
                }).collect();
            }
            let mut events = events;
            Self::validate_operations(&mut events)?;
            let values = self.append_operations_in_transaction(events)?;
            let sequences = serde_json::to_vec(
                &values
                    .iter()
                    .map(|v| v["seq"].as_i64().unwrap())
                    .collect::<Vec<_>>(),
            )
            .map_err(err)?;
            self.conn
                .cached_execute(
                    "INSERT INTO operation_receipts VALUES(?,?,?)",
                    params![key, fingerprint, sequences],
                )
                .map_err(err)?;
            Ok(values)
        })();
        match result {
            Ok(values) => match self.commit() {
                Ok(()) => Ok(values),
                Err(e) => {
                    self.rollback();
                    Err(e)
                }
            },
            Err(e) => {
                self.rollback();
                Err(e)
            }
        }
    }
    pub fn append_journal_batch(&mut self, requests: Vec<Append>) -> Result<Vec<Value>> {
        if requests.is_empty() || requests.len() > 256 {
            return Err("journal batches require 1..=256 requests".into());
        }
        for r in &requests {
            Self::validate_journal(&r.event)?;
            if r.request_id
                .as_ref()
                .is_some_and(|id| id.is_empty() || id.len() > 128)
            {
                return Err("request IDs require 1..=128 UTF-8 bytes".into());
            }
        }
        self.begin()?;
        let result = (|| {
            self.check_continuity()?;
            if requests.iter().any(|r| r.request_id.is_some()) {
                self.conn
                    .execute_batch(include_str!("receipts_schema.sql"))
                    .map_err(err)?;
            }
            let mut values = Vec::with_capacity(requests.len());
            for r in requests {
                // Salt prevents stored request fingerprints becoming an unsalted
                // dictionary oracle for redacted account strings in the input.
                let mut digest = Sha256::new();
                digest.update(&self.salt);
                digest.update(serde_json::to_vec(&(&r.owner, &r.event)).map_err(err)?);
                let digest = digest.finalize().to_vec();
                let request_key = r.request_id.as_ref().map(|key| {
                    let mut h = Sha256::new();
                    h.update(&self.salt);
                    h.update(key.as_bytes());
                    h.finalize().to_vec()
                });
                if let Some(key) = &request_key {
                    let receipt: Option<(Vec<u8>, i64)> = self
                        .conn
                        .cached_query_row(
                            "SELECT fingerprint,seq FROM write_receipts WHERE request=?",
                            [key],
                            |row| Ok((row.get(0)?, row.get(1)?)),
                        )
                        .optional()
                        .map_err(err)?;
                    if let Some((previous, seq)) = receipt {
                        if previous != digest {
                            return Err("request ID reused with different event or owner".into());
                        }
                        let id: Option<i64> = self
                            .conn
                            .cached_query_row(
                                "SELECT id FROM events WHERE stream=0 AND seq=?",
                                [seq],
                                |row| row.get(0),
                            )
                            .optional()
                            .map_err(err)?;
                        let id=id.ok_or_else(||format!("request already committed as seq {seq}, but its raw record expired; refusing duplicate publication"))?;
                        values.push(self.journal_event(id)?);
                        continue;
                    }
                }
                let value = self.append_journal_in_transaction(r.event, r.owner.as_deref())?;
                if let Some(key) = request_key {
                    self.conn
                        .cached_execute(
                            "INSERT INTO write_receipts VALUES(?,?,?)",
                            params![
                                key,
                                digest,
                                value["seq"].as_i64().ok_or("missing assigned sequence")?
                            ],
                        )
                        .map_err(err)?;
                }
                values.push(value);
            }
            Ok(values)
        })();
        match result {
            Ok(values) => match self.commit() {
                Ok(()) => Ok(values),
                Err(error) => {
                    self.rollback();
                    Err(error)
                }
            },
            Err(error) => {
                self.rollback();
                Err(error)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn plain_journal_producers_are_independent_of_subjects_and_observations_require_leaves() {
        let root = std::env::temp_dir().join(format!(
            "journal-producer-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut s = Store::create(&root).unwrap();
        s.hierarchy(&[("ROOT".into(), "E".into()), ("ROOT".into(), "F".into())])
            .unwrap();
        s.finish_migration().unwrap();
        let parent = s.intern("elements", "ROOT").unwrap();
        s.conn
            .execute(
                "INSERT INTO kind_producers VALUES('producer/plain',?)",
                [parent],
            )
            .unwrap();
        let event = json!({"kind":"producer/plain","ts":"2026-10-19T10:00:00Z","elements":["F"],"payload":{"element_id":"E"}});
        let first = s.append_journal_mapped(event.clone(), None).unwrap();
        let owner:String=s.conn.query_row("SELECT e.name FROM events v JOIN elements e ON e.id=v.element WHERE v.seq=? AND v.stream=0",[first["seq"].as_i64().unwrap()],|r|r.get(0)).unwrap();
        assert_eq!(owner, "ROOT");
        assert!(s.append_journal(event.clone(), "ROOT").is_err());
        let mut unknown = event.clone();
        unknown["kind"] = json!("producer/unknown");
        s.append_journal_batch(vec![Append {
            owner: None,
            request_id: Some("plain".into()),
            event: unknown.clone(),
        }])
        .unwrap();
        let seq = s
            .append_journal_batch(vec![Append {
                owner: None,
                request_id: Some("plain".into()),
                event: unknown,
            }])
            .unwrap()[0]["seq"]
            .as_i64()
            .unwrap();
        let null: bool = s
            .conn
            .query_row(
                "SELECT element IS NULL FROM events WHERE stream=0 AND seq=?",
                [seq],
                |r| r.get(0),
            )
            .unwrap();
        assert!(null);
        let mut bad = event.clone();
        bad["observation"] = json!({"element_id":"ROOT","delivery":true});
        assert!(s.append_journal_mapped(bad, None).is_err());
        let mut valid = event;
        valid["observation"] = json!({"element_id":"E","delivery":true});
        assert!(s.append_journal_mapped(valid.clone(), Some("F")).is_err());
        assert!(s.append_journal_mapped(valid, None).is_ok());
        assert_eq!(
            s.conn
                .query_row("SELECT count(*) FROM model_elements", [], |r| r
                    .get::<_, i64>(0))
                .unwrap(),
            3
        );
        drop(s);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn atomic_batch_retry_conflicts_rollback_and_missing_timestamps() {
        let root = std::env::temp_dir().join(format!(
            "journal-batch-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut s = Store::create(&root).unwrap();
        s.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        s.finish_migration().unwrap();
        let request = Append {
            owner: Some("E".into()),
            request_id: Some("first".into()),
            event: json!({"kind":"test/batch","payload":{"value":true}}),
        };
        let first = s.append_journal_batch(vec![request.clone()]).unwrap();
        assert_eq!(
            s.append_journal_batch(vec![request.clone()]).unwrap(),
            first
        );
        assert_eq!(s.check_continuity().unwrap()["last_seq"], 1);
        let mut conflict = request.clone();
        conflict.event["payload"]["value"] = json!(false);
        let mut next = request.clone();
        next.request_id = Some("second".into());
        assert!(
            s.append_journal_batch(vec![next.clone(), conflict])
                .unwrap_err()
                .contains("different")
        );
        assert_eq!(s.check_continuity().unwrap()["last_seq"], 1);
        assert_eq!(s.append_journal_batch(vec![next]).unwrap()[0]["seq"], 2);
        let mut bad = request;
        bad.owner = Some("retired-owner".into());
        bad.request_id = Some("bad".into());
        assert!(s.append_journal_batch(vec![bad]).is_err());
        assert_eq!(s.check_continuity().unwrap()["last_seq"], 2);
        drop(s);
        std::fs::remove_dir_all(root).unwrap();
    }
}
