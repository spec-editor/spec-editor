//! Versioned zstd envelopes. Contexts and digested dictionaries are reused per
//! connection; only one decoded archive block survives a read.
use super::*;
use std::{borrow::Cow, collections::VecDeque};
use zstd::zstd_safe::{CCtx, CDict, DCtx, DDict};

pub(super) const FRAME: &[u8] = &[0xc1, 0x7a, 1];
pub(super) const REFERENCE: &[u8] = &[0xc1, 0x7b, 1];
const MAX_RAW: usize = 64 * 1024 * 1024;
pub(super) const BLOCK_BYTES: usize = 256 * 1024;
pub(super) const BLOCK_ROWS: usize = 512;
const SAMPLE_BYTES: usize = 2 * 1024 * 1024;

#[derive(Default)]
pub(super) struct Compression {
    active: Option<Option<(i64, f64)>>,
    encoder: Option<CCtx<'static>>,
    decoder: Option<DCtx<'static>>,
    encoders: VecDeque<(i64, CDict<'static>)>,
    decoders: VecDeque<(i64, DDict<'static>)>,
    pub block: Option<(i64, Vec<u8>)>,
    samples: Vec<Vec<u8>>,
    sample_bytes: usize,
    raw: u64,
    stored: u64,
    rows: usize,
}

fn zerr(code: usize) -> String {
    format!("zstd: {}", zstd::zstd_safe::get_error_name(code))
}
impl Compression {
    pub(super) fn retained_bytes(&self) -> (usize, usize) {
        let contexts = self.encoder.as_ref().map_or(0, CCtx::sizeof)
            + self.decoder.as_ref().map_or(0, DCtx::sizeof)
            + self.encoders.iter().map(|(_, d)| d.sizeof()).sum::<usize>()
            + self.decoders.iter().map(|(_, d)| d.sizeof()).sum::<usize>();
        (
            contexts,
            self.block.as_ref().map_or(0, |(_, v)| v.capacity()),
        )
    }
    pub(super) fn release_reader_cache(&mut self) {
        self.decoder = None;
        self.decoders.clear();
        self.block = None;
    }
}
fn u64_at(bytes: &[u8], start: usize) -> Result<u64> {
    Ok(u64::from_le_bytes(
        bytes
            .get(start..start + 8)
            .ok_or("truncated compression envelope")?
            .try_into()
            .map_err(err)?,
    ))
}
fn u32_at(bytes: &[u8], start: usize) -> Result<usize> {
    Ok(u32::from_le_bytes(
        bytes
            .get(start..start + 4)
            .ok_or("truncated compression envelope")?
            .try_into()
            .map_err(err)?,
    ) as usize)
}
pub(super) fn reference(block: i64, offset: usize, length: usize) -> Result<Vec<u8>> {
    let mut out = REFERENCE.to_vec();
    out.extend_from_slice(&block.to_le_bytes());
    out.extend_from_slice(&u32::try_from(offset).map_err(err)?.to_le_bytes());
    out.extend_from_slice(&u32::try_from(length).map_err(err)?.to_le_bytes());
    Ok(out)
}

impl Store {
    pub(super) fn compression_active(&self) -> Result<Option<(i64, f64)>> {
        if let Some(active) = self.compression.borrow().active {
            return Ok(active);
        }
        let version: Option<i64> = self
            .conn
            .cached_query_row(
                "SELECT CAST(value AS INTEGER) FROM store_meta WHERE key='compression_dictionary'",
                [],
                |r| r.get(0),
            )
            .optional()
            .map_err(err)?;
        let active = version
            .map(|version| {
                self.conn.cached_query_row(
            "SELECT version,baseline_ratio FROM compression_dictionaries WHERE version=?",
            [version],|r|Ok((r.get(0)?,r.get(1)?))).map_err(err)
            })
            .transpose()?;
        self.compression.borrow_mut().active = Some(active);
        Ok(active)
    }
    fn dictionary(&self, version: i64) -> Result<Vec<u8>> {
        self.conn
            .cached_query_row(
                "SELECT bytes FROM compression_dictionaries WHERE version=?",
                [version],
                |r| r.get(0),
            )
            .map_err(|e| format!("compression dictionary {version}: {e}"))
    }
    /// Compress already-normalized MessagePack, never SQL integer columns.
    pub(super) fn compress_bytes(&self, raw: &[u8]) -> Result<Vec<u8>> {
        if raw.len() < 48
            || raw.len() > MAX_RAW
            || raw.starts_with(FRAME)
            || raw.starts_with(REFERENCE)
        {
            return Ok(raw.to_vec());
        }
        let Some((version, baseline)) = self.compression_active()? else {
            return Ok(raw.to_vec());
        };
        let encoded = self.compress_frame(raw, version)?;
        let result = if encoded.len() < raw.len() {
            encoded
        } else {
            raw.to_vec()
        };
        let retrain = {
            let mut state = self.compression.borrow_mut();
            state.raw += raw.len() as u64;
            state.stored += result.len() as u64;
            state.rows += 1;
            // A bounded writer-only training sample; never part of the resident index.
            if state.sample_bytes + raw.len() <= SAMPLE_BYTES && state.samples.len() < 4096 {
                state.samples.push(raw.to_vec());
                state.sample_bytes += raw.len();
            }
            state.rows >= 4096 && state.raw as f64 / (state.stored.max(1) as f64) < baseline * 0.75
        };
        if retrain {
            let samples = {
                let mut state = self.compression.borrow_mut();
                state.sample_bytes = 0;
                std::mem::take(&mut state.samples)
            };
            self.train_dictionary(&samples)?;
        } else if self.compression.borrow().rows >= 4096 {
            let mut state = self.compression.borrow_mut();
            state.raw = 0;
            state.stored = 0;
            state.rows = 0;
            state.samples.clear();
            state.sample_bytes = 0;
        }
        Ok(result)
    }
    pub(super) fn compress_frame(&self, raw: &[u8], version: i64) -> Result<Vec<u8>> {
        let mut state = self.compression.borrow_mut();
        if !state.encoders.iter().any(|p| p.0 == version) {
            let dictionary = self.dictionary(version)?;
            state
                .encoders
                .push_back((version, CDict::create(&dictionary, 3)));
            if state.encoders.len() > 2 {
                state.encoders.pop_front();
            }
        }
        let Compression {
            encoder, encoders, ..
        } = &mut *state;
        let context = encoder.get_or_insert_with(CCtx::create);
        let dictionary = &encoders
            .iter()
            .find(|p| p.0 == version)
            .ok_or("missing prepared encoder")?
            .1;
        let mut compressed = Vec::with_capacity(zstd::zstd_safe::compress_bound(raw.len()));
        context
            .compress_using_cdict(&mut compressed, raw, dictionary)
            .map_err(zerr)?;
        let mut out = FRAME.to_vec();
        out.extend_from_slice(&version.to_le_bytes());
        out.extend_from_slice(&u32::try_from(raw.len()).map_err(err)?.to_le_bytes());
        out.extend_from_slice(&compressed);
        Ok(out)
    }
    pub(super) fn compress_large_frame(&self, raw: &[u8]) -> Result<Vec<u8>> {
        if raw.len() > MAX_RAW {
            return Err("single archive payload exceeds 64 MiB compression bound".into());
        }
        let mut state = self.compression.borrow_mut();
        let context = state.encoder.get_or_insert_with(CCtx::create);
        let mut compressed = Vec::with_capacity(zstd::zstd_safe::compress_bound(raw.len()));
        context.compress(&mut compressed, raw, 9).map_err(zerr)?;
        let mut out = FRAME.to_vec();
        out.extend_from_slice(&0i64.to_le_bytes());
        out.extend_from_slice(&u32::try_from(raw.len()).map_err(err)?.to_le_bytes());
        out.extend_from_slice(&compressed);
        Ok(out)
    }
    pub(super) fn decompress_bytes<'a>(&self, bytes: &'a [u8]) -> Result<Cow<'a, [u8]>> {
        if bytes.starts_with(REFERENCE) {
            if bytes.len() != 19 {
                return Err("invalid archive reference length".into());
            }
            let block = i64::try_from(u64_at(bytes, 3)?).map_err(err)?;
            let offset = u32_at(bytes, 11)?;
            let length = u32_at(bytes, 15)?;
            if self
                .compression
                .borrow()
                .block
                .as_ref()
                .is_none_or(|p| p.0 != block)
            {
                let (data, raw_len): (Vec<u8>, usize) = self
                    .conn
                    .cached_query_row(
                        "SELECT data,raw_length FROM archive_payload_blocks WHERE id=?",
                        [block],
                        |r| Ok((r.get(0)?, r.get(1)?)),
                    )
                    .map_err(err)?;
                if raw_len > BLOCK_BYTES {
                    return Err("archive block exceeds decode bound".into());
                }
                let mut state = self.compression.borrow_mut();
                let context = state.decoder.get_or_insert_with(DCtx::create);
                let mut raw = Vec::with_capacity(raw_len);
                context.decompress(&mut raw, &data).map_err(zerr)?;
                if raw.len() != raw_len {
                    return Err("archive block length mismatch".into());
                }
                state.block = Some((block, raw));
            }
            let state = self.compression.borrow();
            let data = &state
                .block
                .as_ref()
                .ok_or("missing decoded archive block")?
                .1;
            return Ok(Cow::Owned(
                data.get(
                    offset
                        ..offset
                            .checked_add(length)
                            .ok_or("archive offset overflow")?,
                )
                .ok_or("archive reference exceeds block")?
                .to_vec(),
            ));
        }
        if !bytes.starts_with(FRAME) {
            return Ok(Cow::Borrowed(bytes));
        }
        let version = i64::try_from(u64_at(bytes, 3)?).map_err(err)?;
        let length = u32_at(bytes, 11)?;
        if length > MAX_RAW {
            return Err("compressed payload exceeds decode bound".into());
        }
        let mut state = self.compression.borrow_mut();
        if version != 0 && !state.decoders.iter().any(|p| p.0 == version) {
            let dictionary = self.dictionary(version)?;
            state
                .decoders
                .push_back((version, DDict::create(&dictionary)));
            if state.decoders.len() > 2 {
                state.decoders.pop_front();
            }
        }
        let Compression {
            decoder, decoders, ..
        } = &mut *state;
        let context = decoder.get_or_insert_with(DCtx::create);
        if version == 0 {
            let mut raw = Vec::with_capacity(length);
            context
                .decompress(
                    &mut raw,
                    bytes.get(15..).ok_or("truncated compression frame")?,
                )
                .map_err(zerr)?;
            if raw.len() != length {
                return Err("compressed payload length mismatch".into());
            }
            return Ok(Cow::Owned(raw));
        }
        let dictionary = &decoders
            .iter()
            .find(|p| p.0 == version)
            .ok_or("missing prepared decoder")?
            .1;
        let mut raw = Vec::with_capacity(length);
        context
            .decompress_using_ddict(
                &mut raw,
                bytes.get(15..).ok_or("truncated compression frame")?,
                dictionary,
            )
            .map_err(zerr)?;
        if raw.len() != length {
            return Err("compressed payload length mismatch".into());
        }
        Ok(Cow::Owned(raw))
    }
    pub(super) fn train_dictionary(&self, samples: &[Vec<u8>]) -> Result<i64> {
        let size = samples.iter().map(Vec::len).sum::<usize>();
        if samples.len() < 64 || size < 8192 {
            return Err("dictionary training needs at least 64 samples and 8192 bytes".into());
        }
        let dictionary =
            zstd::dict::from_samples(samples, (size / 8).clamp(1024, 112 * 1024)).map_err(err)?;
        // One reusable context for this complete training evaluation, not one per sample.
        let prepared = CDict::create(&dictionary, 3);
        let mut context = CCtx::create();
        let mut encoded = Vec::new();
        let mut total = 0;
        for sample in samples {
            encoded.clear();
            encoded.reserve(zstd::zstd_safe::compress_bound(sample.len()));
            context
                .compress_using_cdict(&mut encoded, sample, &prepared)
                .map_err(zerr)?;
            total += (encoded.len() + 15).min(sample.len());
        }
        let ratio = size as f64 / total.max(1) as f64;
        let version:i64=self.conn.cached_query_row(
            "INSERT INTO compression_dictionaries(codec,level,bytes,baseline_ratio) VALUES(1,3,?,?) RETURNING version",
            params![dictionary,ratio],|r|r.get(0)).map_err(err)?;
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO store_meta VALUES('compression_dictionary',?)",
                [version.to_string()],
            )
            .map_err(err)?;
        let mut state = self.compression.borrow_mut();
        state.active = Some(Some((version, ratio)));
        state.raw = 0;
        state.stored = 0;
        state.rows = 0;
        state.samples.clear();
        state.sample_bytes = 0;
        Ok(version)
    }
}
