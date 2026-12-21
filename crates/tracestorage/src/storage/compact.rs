//! Resumable payload compaction with exact-value checks at every rewritten row.
use super::*;
pub(super) type StoredContent = (Option<Vec<u8>>, Option<Vec<u8>>);
impl Store {
    pub(super) fn store_content(&self, compact: Vec<u8>) -> Result<StoredContent> {
        if compact.len() <= BLOB_THRESHOLD {
            return Ok((Some(compact), None));
        }
        let hash = Sha256::digest(&compact).to_vec();
        let target = resolve_native_runtime_dir(&self.root)
            .join("tracestorage/blobs")
            .join(codec::hex(&hash));
        if !target.exists() {
            let mut nonce = [0u8; 8];
            getrandom::fill(&mut nonce).map_err(err)?;
            let temporary = target.with_extension(format!("{}.tmp", codec::hex(&nonce)));
            let mut file = std::fs::OpenOptions::new()
                .write(true)
                .create_new(true)
                .open(&temporary)
                .map_err(err)?;
            std::io::Write::write_all(&mut file, &compact).map_err(err)?;
            file.sync_all().map_err(err)?;
            std::fs::rename(temporary, target).map_err(err)?;
        }
        Ok((None, Some(hash)))
    }
    pub(super) fn read_content(
        &self,
        inline: Option<Vec<u8>>,
        hash: Option<Vec<u8>>,
    ) -> Result<Vec<u8>> {
        if let Some(bytes) = inline {
            return Ok(bytes);
        }
        let hash = hash.ok_or("Missing content")?;
        let bytes = std::fs::read(
            resolve_native_runtime_dir(&self.root)
                .join("tracestorage/blobs")
                .join(codec::hex(&hash)),
        )
        .map_err(err)?;
        if Sha256::digest(&bytes).as_slice() != hash {
            return Err("content blob checksum mismatch".into());
        }
        Ok(bytes)
    }
    pub fn compact_payloads(&mut self) -> Result<()> {
        let mut last = self
            .conn
            .cached_query_row(
                "SELECT last_row FROM migration_progress WHERE source='payload_codec_v2'",
                [],
                |r| r.get::<_, i64>(0),
            )
            .optional()
            .map_err(err)?
            .unwrap_or(0);
        loop {
            let rows=self.conn.prepare_cached("SELECT event,inline,blob,extra FROM payloads WHERE event>? ORDER BY event LIMIT 1000").map_err(err)?.query_map([last],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,Option<Vec<u8>>>(1)?,r.get::<_,Option<Vec<u8>>>(2)?,r.get::<_,Vec<u8>>(3)?))).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
            if rows.is_empty() {
                break;
            }
            self.begin()?;
            for (id, inline, blob, extra) in rows {
                let old = if let Some(v) = inline {
                    v
                } else {
                    std::fs::read(
                        resolve_native_runtime_dir(&self.root)
                            .join("tracestorage/blobs")
                            .join(codec::hex(blob.as_ref().ok_or("missing blob")?)),
                    )
                    .map_err(err)?
                };
                let old = self.decompress_bytes(&old)?.into_owned();
                let extra = self.decompress_bytes(&extra)?.into_owned();
                if codec::is_current(&old) && codec::is_current(&extra) {
                    last = id;
                    continue;
                }
                let packed = codec::repack(&old)?;
                let packed_extra = codec::repack(&extra)?;
                if self.expand(&old)? != self.expand(&packed)?
                    || self.expand(&extra)? != self.expand(&packed_extra)?
                {
                    return Err(format!("compact payload divergence at event {id}"));
                }
                let (inline, newblob) = if packed.len() <= BLOB_THRESHOLD {
                    (Some(packed), None)
                } else {
                    let hash = Sha256::digest(&packed).to_vec();
                    let path = resolve_native_runtime_dir(&self.root)
                        .join("tracestorage/blobs")
                        .join(codec::hex(&hash));
                    if !path.exists() {
                        let mut nonce = [0u8; 8];
                        getrandom::fill(&mut nonce).map_err(err)?;
                        let tmp = path.with_extension(format!("{}.tmp", codec::hex(&nonce)));
                        std::fs::write(&tmp, &packed).map_err(err)?;
                        std::fs::rename(&tmp, &path).map_err(err)?;
                    }
                    (None, Some(hash))
                };
                self.conn
                    .cached_execute(
                        "UPDATE payloads SET inline=?,blob=?,extra=? WHERE event=?",
                        params![inline, newblob, packed_extra, id],
                    )
                    .map_err(err)?;
                last = id;
            }
            self.conn
                .cached_execute(
                    "INSERT OR REPLACE INTO migration_progress VALUES('payload_codec_v2',?,?,0)",
                    params![last, last],
                )
                .map_err(err)?;
            self.commit()?;
            if (last as u64).is_multiple_of(100000) {
                eprintln!("payload_codec_v2: {last} payloads verified")
            }
        }
        // Per-rule telemetry uses compact data too; mask fields in other typed tables are binary flags.
        let sweeps = self
            .conn
            .prepare_cached("SELECT DISTINCT event FROM sweep_profiles")
            .map_err(err)?
            .query_map([], |r| r.get::<_, i64>(0))
            .map_err(err)?
            .collect::<rusqlite::Result<Vec<_>>>()
            .map_err(err)?;
        for batch in sweeps.chunks(1000) {
            self.begin()?;
            for event in batch {
                let rows = self
                    .conn
                    .prepare_cached("SELECT ordinal,fields FROM sweep_profiles WHERE event=?")
                    .map_err(err)?
                    .query_map([event], |r| {
                        Ok((r.get::<_, i64>(0)?, r.get::<_, Vec<u8>>(1)?))
                    })
                    .map_err(err)?
                    .collect::<rusqlite::Result<Vec<_>>>()
                    .map_err(err)?;
                for (ordinal, old) in rows {
                    let raw = self.decompress_bytes(&old)?;
                    let bytes = codec::repack(&raw)?;
                    if self.expand(&old)? != self.expand(&bytes)? {
                        return Err("sweep compaction divergence".into());
                    }
                    self.conn
                        .cached_execute(
                            "UPDATE sweep_profiles SET fields=? WHERE event=? AND ordinal=?",
                            params![bytes, event, ordinal],
                        )
                        .map_err(err)?;
                }
            }
            self.commit()?;
        }
        self.conn
            .cached_execute(
                "UPDATE migration_progress SET complete=1 WHERE source='payload_codec_v2'",
                [],
            )
            .map_err(err)?;
        Ok(())
    }
}
