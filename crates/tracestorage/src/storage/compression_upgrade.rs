//! Resumable conversion of Task 16 payloads. Existing headers and typed fields
//! are untouched. Every changed byte sequence is decoded and compared first.
use super::compression::{BLOCK_BYTES, BLOCK_ROWS, REFERENCE, reference};
use super::*;
type PayloadRow = (i64, Option<Vec<u8>>, Option<Vec<u8>>, Vec<u8>);

impl Store {
    fn compression_samples(&self) -> Result<Vec<Vec<u8>>> {
        let mut samples = Vec::new();
        for stream in [0, 1] {
            let mut last = 0;
            let mut bytes = 0;
            while bytes < 1024 * 1024 && samples.len() < 30000 {
                let rows=self.conn.prepare_cached(
                    "SELECT p.event,p.inline,p.blob FROM payloads p JOIN events e ON e.id=p.event WHERE p.event>? AND e.stream=? AND e.archived=0 ORDER BY p.event LIMIT 512")
                    .map_err(err)?.query_map(params![last,stream],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,Option<Vec<u8>>>(1)?,r.get::<_,Option<Vec<u8>>>(2)?)))
                    .map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
                if rows.is_empty() {
                    break;
                }
                for (id, inline, blob) in rows {
                    last = id;
                    let encoded = self.read_content(inline, blob)?;
                    let raw = self.decompress_bytes(&encoded)?.into_owned();
                    if (48..=16384).contains(&raw.len()) && bytes + raw.len() <= 1024 * 1024 {
                        bytes += raw.len();
                        samples.push(raw);
                    }
                }
            }
        }
        Ok(samples)
    }
    /// Explicit migration/maintenance port; no live Source project is changed.
    pub fn compress_payloads(&mut self) -> Result<Value> {
        let batch_rows = crate::parallel::configured_rows("TRACESTORAGE_WRITE_BATCH_ROWS", 2048)?;
        self.conn
            .execute_batch(include_str!("compression_schema.sql"))
            .map_err(err)?;
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO store_meta VALUES('schema',?)",
                [SCHEMA_VERSION.to_string()],
            )
            .map_err(err)?;
        if self.compression_active()?.is_none() {
            let samples = self.compression_samples()?;
            if samples.len() >= 64 && samples.iter().map(Vec::len).sum::<usize>() >= 8192 {
                self.train_dictionary(&samples)?;
            }
        }
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO store_meta VALUES('payload_compression','zstd-v1')",
                [],
            )
            .map_err(err)?;
        let mut last = self
            .conn
            .cached_query_row(
                "SELECT last_row FROM migration_progress WHERE source='zstd_hot_v1'",
                [],
                |r| r.get::<_, i64>(0),
            )
            .optional()
            .map_err(err)?
            .unwrap_or(0);
        let mut hot = 0;
        loop {
            let rows=self.conn.prepare_cached(
                "SELECT p.event,p.inline,p.blob,p.extra FROM payloads p JOIN events e ON e.id=p.event WHERE p.event>? AND e.archived=0 ORDER BY p.event LIMIT ?")
                .map_err(err)?.query_map(params![last,batch_rows],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,Option<Vec<u8>>>(1)?,r.get::<_,Option<Vec<u8>>>(2)?,r.get::<_,Vec<u8>>(3)?)))
                .map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
            if rows.is_empty() {
                break;
            }
            self.begin()?;
            let result = (|| {
                for (id, inline, blob, extra) in rows {
                    let old = self.read_content(inline, blob)?;
                    let raw = self.decompress_bytes(&old)?.into_owned();
                    let encoded = self.compress_bytes(&raw)?;
                    if self.decompress_bytes(&encoded)?.as_ref() != raw {
                        return Err(format!("hot compression divergence at {id}"));
                    }
                    let raw_extra = self.decompress_bytes(&extra)?.into_owned();
                    let encoded_extra = self.compress_bytes(&raw_extra)?;
                    if self.decompress_bytes(&encoded_extra)?.as_ref() != raw_extra {
                        return Err(format!("extra compression divergence at {id}"));
                    }
                    // Operation readers accept the same content/blob envelope as journal readers.
                    let (inline, blob) = self.store_content(encoded)?;
                    self.conn
                        .cached_execute(
                            "UPDATE payloads SET inline=?,blob=?,extra=? WHERE event=?",
                            params![inline, blob, encoded_extra, id],
                        )
                        .map_err(err)?;
                    last = id;
                    hot += 1;
                }
                self.conn
                    .cached_execute(
                        "INSERT OR REPLACE INTO migration_progress VALUES('zstd_hot_v1',?,?,0)",
                        params![last, last],
                    )
                    .map_err(err)?;
                Ok(())
            })();
            if let Err(error) = result {
                self.rollback();
                return Err(error);
            }
            self.commit()?;
        }
        self.conn
            .cached_execute(
                "UPDATE migration_progress SET complete=1 WHERE source='zstd_hot_v1'",
                [],
            )
            .map_err(err)?;
        let archived = self.compress_archives()?;
        Ok(
            json!({"hot_verified":hot,"archive_verified":archived,"dictionary":self.compression_active()?.map(|v|v.0)}),
        )
    }
    /// Immutable blocks and their row references commit atomically in the same WAL.
    /// Existing seq indexes resolve event -> payload reference -> block, preserving
    /// duplicate legacy operation sequences in separate origins.
    pub fn compress_archives(&mut self) -> Result<u64> {
        let batch_rows = crate::parallel::configured_rows("TRACESTORAGE_WRITE_BATCH_ROWS", 2048)?;
        let mut last = self
            .conn
            .cached_query_row(
                "SELECT last_row FROM migration_progress WHERE source='zstd_archive_v1'",
                [],
                |r| r.get::<_, i64>(0),
            )
            .optional()
            .map_err(err)?
            .unwrap_or(0);
        let mut compressor = zstd::bulk::Compressor::new(9).map_err(err)?;
        compressor.include_checksum(true).map_err(err)?;
        let mut verified = 0;
        loop {
            let rows=self.conn.prepare_cached(
                "SELECT p.event,p.inline,p.blob,p.extra FROM payloads p JOIN events e ON e.id=p.event WHERE p.event>? AND e.archived=1 ORDER BY p.event LIMIT ?")
                .map_err(err)?.query_map(params![last,batch_rows],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,Option<Vec<u8>>>(1)?,r.get::<_,Option<Vec<u8>>>(2)?,r.get::<_,Vec<u8>>(3)?)))
                .map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
            if rows.is_empty() {
                break;
            }
            self.begin()?;
            let result = (|| {
                let (end, count) = self.compress_archive_rows(rows, &mut compressor)?;
                last = end;
                verified += count;
                self.conn
                    .cached_execute(
                        "INSERT OR REPLACE INTO migration_progress VALUES('zstd_archive_v1',?,?,0)",
                        params![last, last],
                    )
                    .map_err(err)?;
                Ok(())
            })();
            if let Err(error) = result {
                self.rollback();
                return Err(error);
            }
            self.commit()?;
            if verified % 100352 == 0 {
                eprintln!("zstd archives: {verified} records verified");
            }
        }
        self.conn
            .cached_execute(
                "UPDATE migration_progress SET complete=1 WHERE source='zstd_archive_v1'",
                [],
            )
            .map_err(err)?;
        Ok(verified)
    }
    pub(super) fn compress_archived_ids(&mut self, ids: &[i64]) -> Result<()> {
        if self
            .conn
            .cached_query_row(
                "SELECT value FROM store_meta WHERE key='payload_compression'",
                [],
                |r| r.get::<_, String>(0),
            )
            .optional()
            .map_err(err)?
            .is_none()
        {
            return Ok(());
        }
        let mut compressor = zstd::bulk::Compressor::new(9).map_err(err)?;
        compressor.include_checksum(true).map_err(err)?;
        for batch in ids.chunks(BLOCK_ROWS) {
            let rows=self.conn.prepare_cached("SELECT p.event,p.inline,p.blob,p.extra FROM json_each(?) j CROSS JOIN payloads p ON p.event=j.value ORDER BY p.event")
                .map_err(err)?.query_map([serde_json::to_string(batch).map_err(err)?],|r|Ok((r.get(0)?,r.get(1)?,r.get(2)?,r.get(3)?)))
                .map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
            self.compress_archive_rows(rows, &mut compressor)?;
        }
        Ok(())
    }
    fn compress_archive_rows(
        &mut self,
        rows: Vec<PayloadRow>,
        compressor: &mut zstd::bulk::Compressor<'_>,
    ) -> Result<(i64, u64)> {
        let mut block = Vec::with_capacity(BLOCK_BYTES);
        let mut members = Vec::new();
        let mut last = 0;
        let mut verified = 0;
        for (id, inline, blob, extra) in rows {
            if inline.as_ref().is_some_and(|v| v.starts_with(REFERENCE)) {
                last = id;
                continue;
            }
            let encoded = self.read_content(inline, blob)?;
            let raw = self.decompress_bytes(&encoded)?.into_owned();
            if !members.is_empty()
                && (block.len() + raw.len() > BLOCK_BYTES || members.len() >= BLOCK_ROWS)
            {
                self.write_archive_block(compressor, &block, &members)?;
                block.clear();
                members.clear();
            }
            if raw.len() > BLOCK_BYTES {
                // A single oversized record remains independently compressed;
                // it must not enlarge every worker's block-cache bound.
                let data = self.compress_large_frame(&raw)?;
                if self.decompress_bytes(&data)?.as_ref() != raw {
                    return Err(format!("oversized compression divergence at {id}"));
                }
                let (inline, blob) = self.store_content(data)?;
                self.conn
                    .cached_execute(
                        "UPDATE payloads SET inline=?,blob=? WHERE event=?",
                        params![inline, blob, id],
                    )
                    .map_err(err)?;
            } else {
                members.push((id, block.len(), raw.len()));
                block.extend_from_slice(&raw);
            }
            let next_extra = self.compress_bytes(&self.decompress_bytes(&extra)?)?;
            if next_extra != extra {
                self.conn
                    .cached_execute(
                        "UPDATE payloads SET extra=? WHERE event=?",
                        params![next_extra, id],
                    )
                    .map_err(err)?;
            }
            last = id;
            verified += 1;
        }
        if !members.is_empty() {
            self.write_archive_block(compressor, &block, &members)?;
        }
        Ok((last, verified))
    }
    pub fn vacuum(&self) -> Result<()> {
        self.conn
            .execute_batch("PRAGMA wal_checkpoint(TRUNCATE);VACUUM;PRAGMA wal_checkpoint(TRUNCATE)")
            .map_err(err)
    }
    fn write_archive_block(
        &self,
        compressor: &mut zstd::bulk::Compressor<'_>,
        raw: &[u8],
        members: &[(i64, usize, usize)],
    ) -> Result<()> {
        let encoded = compressor.compress(raw).map_err(err)?;
        let block:i64=self.conn.cached_query_row(
            "INSERT INTO archive_payload_blocks(first_event,last_event,rows,raw_length,data) VALUES(?,?,?,?,?) RETURNING id",
            params![members.first().ok_or("empty archive block")?.0,members.last().ok_or("empty archive block")?.0,members.len(),raw.len(),encoded],|r|r.get(0)).map_err(err)?;
        let mut parameters = Vec::<rusqlite::types::Value>::with_capacity(members.len() * 2);
        for &(id, offset, length) in members {
            let pointer = reference(block, offset, length)?;
            if self.decompress_bytes(&pointer)?.as_ref() != &raw[offset..offset + length] {
                return Err(format!("archive compression divergence at {id}"));
            }
            parameters.push(id.into());
            parameters.push(pointer.into());
        }
        let sql = format!(
            "WITH refs(event,pointer) AS (VALUES {}) UPDATE payloads SET inline=refs.pointer,blob=NULL FROM refs WHERE payloads.event=refs.event",
            vec!["(?,?)"; members.len()].join(",")
        );
        let updated = self
            .conn
            .cached_execute(&sql, rusqlite::params_from_iter(parameters))
            .map_err(err)?;
        if updated != members.len() {
            return Err("archive batch update membership mismatch".into());
        }
        Ok(())
    }
}
