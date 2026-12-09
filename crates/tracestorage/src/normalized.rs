//! Integer-only resident index; decoded values live only in returned pages.
use crate::storage::CachedQuery;
use crate::*;
impl JournalIndex {
    pub(crate) fn integer_hot_ids(
        &self,
        q: &Query,
        store: &storage::Store,
    ) -> Result<Option<Vec<i64>>> {
        if store.inline_runs && q.run_id.is_some() {
            // Unique opaque IDs stay in indexed SQLite columns, not the
            // retained integer header index or a process-wide string cache.
            return Ok(None);
        }
        if !q.hot || q.archive || q.archive_only || q.element.is_some() {
            return Ok(None);
        }
        let since = q
            .since_ts
            .as_deref()
            .filter(|s| !s.is_empty())
            .map(|s| storage::time::lexical_bound(s, true));
        let until = q
            .until_ts
            .as_deref()
            .map(|s| storage::time::lexical_bound(s, false));
        if since == Some(None) || until == Some(None) {
            return Ok(None);
        }
        let since = since.flatten();
        let until = until.flatten();
        fn id(store: &storage::Store, table: &str, name: &str) -> Result<i64> {
            use rusqlite::OptionalExtension;
            store
                .conn
                .cached_query_row(
                    &format!("SELECT id FROM {table} WHERE name=?"),
                    [name],
                    |r| r.get(0),
                )
                .optional()
                .map(|v| v.unwrap_or(-1))
                .map_err(|e| e.to_string())
        }
        let kinds = q
            .kinds
            .as_ref()
            .map(|names| {
                names
                    .iter()
                    .map(|n| id(store, "kinds", n))
                    .collect::<Result<std::collections::HashSet<_>>>()
            })
            .transpose()?;
        let run = q
            .run_id
            .as_ref()
            .map(|n| id(store, "runs", n))
            .transpose()?;
        let agent = q
            .agent
            .as_ref()
            .map(|n| id(store, "agents", n))
            .transpose()?;
        if run == Some(-1)
            || agent == Some(-1)
            || kinds.as_ref().is_some_and(|v| v.iter().all(|id| *id == -1))
        {
            return Ok(Some(vec![]));
        }
        let lower = q
            .kind_min_seq
            .iter()
            .map(|(n, s)| Ok((id(store, "kinds", n)?, *s)))
            .collect::<Result<HashMap<_, _>>>()?;
        let upper = q
            .kind_max_seq
            .iter()
            .map(|(n, s)| Ok((id(store, "kinds", n)?, *s)))
            .collect::<Result<HashMap<_, _>>>()?;
        let start = self
            .headers
            .partition_point(|h| q.min_seq.is_some_and(|seq| h.seq < seq));
        let stop = self
            .headers
            .partition_point(|h| q.max_seq.is_none_or(|seq| h.seq <= seq))
            .max(start);
        let range = &self.headers[start..stop];
        let candidates: std::borrow::Cow<'_, [storage::IntegerHeader]> = if let Some(seqs) = &q.seqs
        {
            let mut positions = seqs
                .iter()
                .filter_map(|seq| range.binary_search_by_key(seq, |h| h.seq).ok())
                .collect::<Vec<_>>();
            positions.sort_unstable();
            positions.dedup();
            std::borrow::Cow::Owned(positions.into_iter().map(|i| range[i]).collect())
        } else if let Some(kinds) = &kinds
            && kinds
                .iter()
                .filter_map(|k| self.integer_kinds.get(k))
                .map(Vec::len)
                .sum::<usize>()
                < range.len() / 2
        {
            let mut positions = kinds
                .iter()
                .filter_map(|k| self.integer_kinds.get(k))
                .flat_map(|v| {
                    let from = v.partition_point(|p| *p < start);
                    let until = v.partition_point(|p| *p < stop);
                    v[from..until].iter().copied()
                })
                .collect::<Vec<_>>();
            positions.sort_unstable();
            std::borrow::Cow::Owned(positions.into_iter().map(|p| self.headers[p]).collect())
        } else {
            std::borrow::Cow::Borrowed(range)
        };
        let matches = |h: &storage::IntegerHeader| {
            kinds.as_ref().is_none_or(|v| v.contains(&h.kind))
                && run.is_none_or(|v| v == h.run)
                && agent.is_none_or(|v| v == h.agent)
                && q.min_seq.is_none_or(|v| h.seq >= v)
                && q.max_seq.is_none_or(|v| h.seq <= v)
                && lower.get(&h.kind).is_none_or(|s| h.seq >= *s)
                && upper.get(&h.kind).is_none_or(|s| h.seq <= *s)
        };
        let mut exceptional = std::collections::HashSet::new();
        if since.is_some() || until.is_some() {
            let ids = candidates
                .iter()
                .filter(|h| matches(h) && h.timestamp == i64::MIN)
                .map(|h| h.id)
                .collect::<Vec<_>>();
            if ids.len() > 2048 {
                return Ok(None);
            }
            if !ids.is_empty() {
                let mut statement=store.conn.prepare_cached("SELECT e.id,trace_ts(e.ts_ms,e.ts_id,t.exact) FROM json_each(?) j CROSS JOIN events e ON e.id=j.value CROSS JOIN timestamps t ON t.id=e.ts_id").map_err(|e|e.to_string())?;
                for row in statement
                    .query_map(
                        [serde_json::to_string(&ids).map_err(|e| e.to_string())?],
                        |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)),
                    )
                    .map_err(|e| e.to_string())?
                {
                    let (id, ts) = row.map_err(|e| e.to_string())?;
                    if q.since_ts.as_deref().is_none_or(|s| ts.as_str() >= s)
                        && q.until_ts.as_deref().is_none_or(|s| ts.as_str() <= s)
                    {
                        exceptional.insert(id);
                    }
                }
            }
        }
        let mut ids = candidates
            .iter()
            .filter(|h| matches(h))
            .filter(|h| {
                if since.is_none() && until.is_none() {
                    true
                } else if h.timestamp == i64::MIN {
                    exceptional.contains(&h.id)
                } else {
                    since.is_none_or(|v| h.timestamp >= v) && until.is_none_or(|v| h.timestamp <= v)
                }
            })
            .map(|h| h.id)
            .collect::<Vec<_>>();
        if let Some(tail) = q.tail {
            if tail >= 0 && ids.len() > tail as usize {
                ids.drain(..ids.len() - tail as usize);
            }
        } else if let Some(head) = q.head
            && head >= 0
        {
            ids.truncate(head as usize);
        }
        Ok(Some(ids))
    }
    pub(crate) fn normalized_refresh(&mut self, cutoff: String) -> Result<usize> {
        let path = storage::path(&self.root);
        let identity = (
            std::fs::metadata(&path).ok().and_then(|m| m.created().ok()),
            Some(
                std::fs::metadata(path.with_extension("sqlite-wal"))
                    .ok()
                    .and_then(|m| m.created().ok()),
            ),
        );
        if self.normalized_identity.is_some_and(|old| old != identity) {
            self.read_pool = Default::default();
            self.normalized = Some(std::cell::RefCell::new(storage::Store::open(&self.root)?));
            self.headers.clear();
            self.integer_kinds.clear();
            self.answers.clear();
            self.groups.clear();
            self.folded.clear();
            self.last_seq = 0;
            self.first_seq = None;
            self.first_ts = None;
            self.generation = next_generation();
        }
        self.normalized_identity = Some(identity);
        let store = self.normalized.as_ref().unwrap().borrow();
        let rough_last = store.journal_bounds()?.2;
        let after = if cutoff != self.cutoff || rough_last < self.last_seq {
            0
        } else {
            self.last_seq
        };
        let count = crate::parallel::threads()?;
        let loaded = if count > 1 && rough_last.saturating_sub(after) >= 32768 {
            crate::parallel::headers(&self.root, storage::epoch(&cutoff), after, count)?
        } else {
            None
        };
        let ((first, ts, last), fresh) = if let Some(result) = loaded {
            result
        } else {
            store
                .conn
                .execute_batch("BEGIN")
                .map_err(|e| e.to_string())?;
            let result: Result<_> = (|| {
                let bounds = store.journal_bounds()?;
                let after = if cutoff != self.cutoff || bounds.2 < self.last_seq {
                    0
                } else {
                    self.last_seq
                };
                let fresh = store.headers(storage::epoch(&cutoff), after)?;
                Ok((bounds, fresh))
            })();
            let rollback = store
                .conn
                .execute_batch("ROLLBACK")
                .map_err(|e| e.to_string());
            let result = result?;
            rollback?;
            result
        };
        let reset = last < self.last_seq || cutoff != self.cutoff;
        if reset {
            self.headers.clear();
            self.integer_kinds.clear();
            self.answers.clear();
            self.groups.clear();
            self.folded.clear();
            self.generation = next_generation();
        }
        let n = fresh.len();
        let mut kinds = HashMap::<i64, String>::new();
        for (position, header) in fresh.iter().enumerate() {
            self.integer_kinds
                .entry(header.kind)
                .or_default()
                .push(self.headers.len() + position);
        }
        for h in &fresh {
            let kind = if let Some(k) = kinds.get(&h.kind) {
                k.clone()
            } else {
                let k: String = store
                    .conn
                    .cached_query_row("SELECT name FROM kinds WHERE id=?", [h.kind], |r| r.get(0))
                    .map_err(|e| e.to_string())?;
                kinds.insert(h.kind, k.clone());
                k
            };
            let v = self.folded.entry(kind).or_default();
            v.0 += 1;
            v.1 = v.1.max(h.seq);
        }
        if self.headers.is_empty() {
            self.headers = fresh;
            // Capture loads can contain hundreds of thousands of headers.
            // Keep modest growth headroom instead of a power-of-two reserve.
            self.headers.shrink_to(self.headers.len() + 4096);
        } else {
            self.headers.extend(fresh)
        }
        let canonical: bool = store
            .conn
            .cached_query_row(
                "SELECT NOT EXISTS(SELECT 1 FROM store_meta WHERE key='journal_noncanonical')",
                [],
                |r| r.get(0),
            )
            .map_err(|e| e.to_string())?;
        let ts = if !canonical && (last != self.last_seq || first != self.first_seq) {
            store.journal_min_timestamp()?
        } else {
            self.first_ts.clone().or(ts)
        };
        self.last_seq = last;
        self.first_seq = first;
        self.first_ts = ts;
        self.cutoff = cutoff;
        self.tailed_rows += n as u64;
        Ok(n)
    }
    pub(crate) fn normalized_events(&self, q: &Query) -> Result<Vec<Arc<Event>>> {
        let mut store = self.normalized.as_ref().unwrap().borrow_mut();
        let ids = match self.integer_hot_ids(q, &store)? {
            Some(ids) => ids,
            None => store.journal_all_ids(q, &self.cutoff, self.last_seq)?,
        };
        let mut out = Vec::with_capacity(ids.len());
        for page in ids.chunks(2048) {
            for value in store.journal_batch(page, None)? {
                out.push(Event::parse(value.to_string())?);
            }
        }
        Ok(out)
    }
    pub(crate) fn normalized_values(
        &self,
        q: &Query,
        fields: Option<&crate::fields::Fields>,
    ) -> Result<Vec<Value>> {
        let mut store = self.normalized.as_ref().unwrap().borrow_mut();
        let ids = match self.integer_hot_ids(q, &store)? {
            Some(ids) => ids,
            None => store.journal_all_ids(q, &self.cutoff, self.last_seq)?,
        };
        let mut values = Vec::with_capacity(ids.len());
        for page in ids.chunks(2048) {
            values.extend(store.journal_batch(page, fields)?);
        }
        Ok(values)
    }
    pub(crate) fn hot_matches(&self, q: &Query) -> Result<Vec<Arc<Event>>> {
        if self.normalized.is_some() {
            let mut q = q.clone();
            q.hot = true;
            q.archive = false;
            q.archive_only = false;
            self.normalized_events(&q)
        } else {
            Ok(self.legacy_hot_matches(q))
        }
    }
}
pub(crate) struct Snapshot {
    store: storage::Store,
    query: Query,
    parts: Vec<(i64, i64)>,
    after: Option<(String, i64)>,
    cutoff: String,
    pub last_seq: i64,
    membership: Option<Vec<i64>>,
    position: usize,
}
impl Snapshot {
    pub(crate) fn share_dictionary(&mut self, source: &storage::Store) {
        self.store.share_dictionary(source);
    }

    pub fn open(root: &Path, query: Query, cutoff: String) -> Result<Self> {
        let store = storage::Store::open(root)?;
        store
            .conn
            .execute_batch("BEGIN")
            .map_err(|e| e.to_string())?;
        Self::pinned(store, query, cutoff)
    }
    /// The caller has already established a read transaction at a shared view.
    pub(crate) fn pinned(store: storage::Store, query: Query, cutoff: String) -> Result<Self> {
        let (first, _, last) = store.journal_bounds()?;
        let reaches = (query.archive || query.archive_only)
            && (query.min_seq.is_some() || query.since_ts.is_some())
            && first.is_none_or(|f| query.min_seq.is_none_or(|s| s < f));
        let mut parts = Vec::new();
        if reaches {
            parts.push((1, first.map_or(i64::MAX, |f| f - 1)))
        }
        if !query.archive_only {
            parts.push((if query.hot { 2 } else { 0 }, last))
        }
        let membership = if !query.hot
            && query.head.is_none()
            && query.tail.is_none()
            && (query.since_ts.is_some() || query.until_ts.is_some())
        {
            let mut ids = Vec::new();
            for (part, upper) in &parts {
                ids.extend(store.journal_snapshot_ids(&query, *part, &cutoff, *upper)?);
            }
            Some(ids)
        } else {
            None
        };
        parts.reverse();
        Ok(Self {
            store,
            query,
            parts,
            after: None,
            cutoff,
            last_seq: last,
            membership,
            position: 0,
        })
    }
    /// Preserve the existing archive/live and timestamp ordering exactly.
    pub(crate) fn take_membership(&mut self) -> Result<Vec<i64>> {
        if self.position != 0 || self.after.is_some() {
            return Err("scan membership must be captured before reading".into());
        }
        let ids = if let Some(ids) = self.membership.take() {
            ids
        } else {
            let mut ids = Vec::new();
            for (part, upper) in self.parts.iter().rev() {
                ids.extend(self.store.journal_snapshot_ids(
                    &self.query,
                    *part,
                    &self.cutoff,
                    *upper,
                )?);
            }
            ids
        };
        self.parts.clear();
        Ok(ids)
    }
    pub(crate) fn batch(
        &mut self,
        ids: &[i64],
        fields: Option<&crate::fields::Fields>,
        ignored: &std::collections::HashSet<i64>,
    ) -> Result<Vec<Value>> {
        self.store.scan_batch(ids, fields, ignored)
    }
    pub(crate) fn sequence_max(&self, ids: &[i64]) -> Result<Option<i64>> {
        use crate::storage::CachedQuery;
        self.store
            .conn
            .cached_query_row(
                "SELECT MAX(e.seq) FROM json_each(?) j CROSS JOIN events e ON e.id=j.value",
                [serde_json::to_string(ids).map_err(|e| e.to_string())?],
                |r| r.get(0),
            )
            .map_err(|e| e.to_string())
    }
    pub fn read(&mut self, limit: usize) -> Result<Vec<Arc<Event>>> {
        self.read_selected(limit, None)?
            .into_iter()
            .map(|v| Event::parse(v.to_string()))
            .collect()
    }
    pub(crate) fn read_selected(
        &mut self,
        limit: usize,
        fields: Option<&crate::fields::Fields>,
    ) -> Result<Vec<Value>> {
        self.read_selected_ignoring(limit, fields, &std::collections::HashSet::new())
    }
    pub(crate) fn read_selected_ignoring(
        &mut self,
        limit: usize,
        fields: Option<&crate::fields::Fields>,
        ignored: &std::collections::HashSet<i64>,
    ) -> Result<Vec<Value>> {
        if !(1..=2048).contains(&limit) {
            return Err("page size must be 1..2048".into());
        }
        if let Some(ids) = &self.membership {
            let end = (self.position + limit).min(ids.len());
            let values =
                self.store
                    .journal_batch_ignoring(&ids[self.position..end], fields, ignored)?;
            self.position = end;
            return Ok(values);
        }
        let mut out = Vec::new();
        while out.len() < limit {
            let Some((part, upper)) = self.parts.last().copied() else {
                break;
            };
            let ids = self.store.journal_ids(
                &self.query,
                part,
                &self.cutoff,
                upper,
                self.after.clone(),
                Some(limit - out.len()),
            )?;
            if ids.is_empty() {
                self.parts.pop();
                self.after = None;
                continue;
            }
            let values = self.store.journal_batch_ignoring(&ids, fields, ignored)?;
            // Keyset position comes from the pinned header, independently of
            // projected fields or private no-op sequence markers.
            self.after=Some(self.store.conn.cached_query_row(
                "SELECT trace_ts(e.ts_ms,e.ts_id,t.exact),e.seq FROM events e JOIN timestamps t ON t.id=e.ts_id WHERE e.id=?",
                [ids.last().ok_or("missing page tail")?],|r|Ok((r.get(0)?,r.get(1)?)))
                .map_err(|e|e.to_string())?);
            out.extend(values);
        }
        Ok(out)
    }
}
impl Drop for Snapshot {
    fn drop(&mut self) {
        let _ = self.store.conn.execute_batch("ROLLBACK");
    }
}
