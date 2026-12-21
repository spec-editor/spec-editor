//! Resumable upgrade of prototype typed masks, verified record by record.
use super::*;
impl Store {
    pub fn upgrade_presence(&mut self) -> Result<u64> {
        let mut upgraded = 0;
        for family in [
            Family::Element,
            Family::Task,
            Family::Run,
            Family::Llm,
            Family::Code,
            Family::Plan,
            Family::Gate,
            Family::Heartbeat,
            Family::Permit,
            Family::Tool,
        ] {
            let (table, fields) = write::spec(family);
            let mut after = 0;
            loop {
                let sql = format!(
                    "SELECT t.event,t.fields,p.inline,p.blob FROM {table} t JOIN payloads p ON p.event=t.event WHERE t.event>? AND length(t.fields)=16 ORDER BY t.event LIMIT 512"
                );
                let rows = self
                    .conn
                    .prepare_cached(&sql)
                    .map_err(err)?
                    .query_map([after], |r| {
                        Ok((
                            r.get::<_, i64>(0)?,
                            r.get::<_, Vec<u8>>(1)?,
                            r.get::<_, Option<Vec<u8>>>(2)?,
                            r.get::<_, Option<Vec<u8>>>(3)?,
                        ))
                    })
                    .map_err(err)?
                    .collect::<rusqlite::Result<Vec<_>>>()
                    .map_err(err)?;
                if rows.is_empty() {
                    break;
                }
                after = rows.last().unwrap().0;
                self.begin()?;
                let result = (|| -> Result<()> {
                    for (id, mut mask, inline, hash) in rows {
                        let before = self.journal_event(id)?;
                        let bytes = if let Some(bytes) = inline {
                            bytes
                        } else {
                            std::fs::read(
                                resolve_native_runtime_dir(&self.root)
                                    .join("tracestorage/blobs")
                                    .join(codec::hex(hash.as_ref().ok_or("Missing payload")?)),
                            )
                            .map_err(err)?
                        };
                        if let Some(hash) = hash
                            && Sha256::digest(&bytes).as_slice() != hash.as_slice()
                        {
                            return Err("content blob checksum mismatch".into());
                        }
                        let residual = self.expand(&bytes)?;
                        let present = u64::from_le_bytes(mask[..8].try_into().map_err(err)?);
                        let mut raw = if residual.is_object() { 1u64 << 63 } else { 0 };
                        for (n, (key, _, _)) in fields.iter().enumerate() {
                            if present & (1 << n) == 0 && residual.get(*key).is_some() {
                                raw |= 1 << n;
                            }
                        }
                        mask.extend(raw.to_le_bytes());
                        self.conn
                            .cached_execute(
                                &format!("UPDATE {table} SET fields=? WHERE event=?"),
                                params![mask, id],
                            )
                            .map_err(err)?;
                        if self.journal_event(id)? != before {
                            return Err(format!("typed mask reconstruction differs: {id}"));
                        }
                        upgraded += 1;
                    }
                    Ok(())
                })();
                if let Err(error) = result {
                    self.rollback();
                    return Err(error);
                }
                if let Err(error) = self.commit() {
                    self.rollback();
                    return Err(error);
                }
            }
        }
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO store_meta VALUES('typed_presence_v3','1')",
                [],
            )
            .map_err(err)?;
        Ok(upgraded)
    }
}
