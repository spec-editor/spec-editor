//! Legacy journal selection semantics over normalized columns.
use super::*;
use crate::Query;
use rusqlite::types::Value as Sql;
fn selection_limit(q: &Query, page: Option<usize>) -> Option<i64> {
    page.map(|n| n as i64).or_else(|| {
        if q.tail.is_some() {
            q.tail.filter(|n| *n >= 0)
        } else {
            q.head.filter(|n| *n >= 0)
        }
    })
}
pub fn register(c: &Connection) -> Result<()> {
    c.create_scalar_function(
        "trace_inline_id",
        1,
        rusqlite::functions::FunctionFlags::SQLITE_DETERMINISTIC,
        |ctx| match ctx.get_raw(0) {
            rusqlite::types::ValueRef::Blob(bytes) => {
                identifiers::decode(bytes).map(Some).map_err(|e| {
                    rusqlite::Error::UserFunctionError(Box::new(std::io::Error::other(e)))
                })
            }
            _ => Ok(None),
        },
    )
    .map_err(err)?;
    c.create_scalar_function(
        "trace_known_fields",
        2,
        rusqlite::functions::FunctionFlags::SQLITE_DETERMINISTIC,
        |context| {
            let mask = context.get::<i64>(1)? as u64;
            let known = context
                .get_raw(0)
                .as_blob()
                .ok()
                .filter(|b| b.len() == 24)
                .is_some_and(|bytes| {
                    u64::from_le_bytes(bytes[16..24].try_into().expect("checked mask")) & mask == 0
                });
            Ok(known)
        },
    )
    .map_err(err)?;
    c.create_scalar_function(
        "trace_ts",
        3,
        rusqlite::functions::FunctionFlags::SQLITE_DETERMINISTIC,
        |ctx| {
            let ms = ctx.get::<i64>(0)?;
            let id = ctx.get::<i64>(1)?;
            Ok(time::format(ms, id).unwrap_or(ctx.get::<String>(2)?))
        },
    )
    .map_err(err)
}

impl Store {
    /// Within one timestamp shape, fixed four-digit local years preserve lexical
    /// order. Decode the minimum epoch once per shape, not once per live row.
    /// Opaque timestamps are constant dictionary strings. Other year ranges
    /// retain the exact scalar path; old stores without the index do too.
    pub(crate) fn journal_min_timestamp(&self) -> Result<Option<String>> {
        let indexed: bool = self.conn.cached_query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE type='index' AND name='journal_live_timestamp')",[],|r|r.get(0)
        ).map_err(err)?;
        if !indexed {
            return self.conn.cached_query_row("SELECT MIN(trace_ts(e.ts_ms,e.ts_id,t.exact)) FROM events e JOIN timestamps t ON t.id=e.ts_id WHERE e.stream=0 AND e.archived=0",[],|r|r.get(0)).map_err(err);
        }
        let mut statement=self.conn.prepare_cached("SELECT ts_id,MIN(ts_ms),MAX(ts_ms) FROM events INDEXED BY journal_live_timestamp WHERE stream=0 AND archived=0 GROUP BY ts_id").map_err(err)?;
        let groups = statement
            .query_map([], |r| {
                Ok((
                    r.get::<_, i64>(0)?,
                    r.get::<_, i64>(1)?,
                    r.get::<_, i64>(2)?,
                ))
            })
            .map_err(err)?;
        let fixed_year = |value: &str| {
            value.len() >= 5
                && value.as_bytes()[..4].iter().all(u8::is_ascii_digit)
                && value.as_bytes()[4] == b'-'
        };
        let mut minimum: Option<String> = None;
        for group in groups {
            let (id, low, high) = group.map_err(err)?;
            let value = if id <= 0 {
                Some(
                    self.conn
                        .cached_query_row("SELECT exact FROM timestamps WHERE id=?", [id], |r| {
                            r.get::<_, String>(0)
                        })
                        .map_err(err)?,
                )
            } else if let (Some(low), Some(high)) = (time::format(low, id), time::format(high, id))
                && fixed_year(&low)
                && fixed_year(&high)
            {
                Some(low)
            } else {
                self.conn.cached_query_row("SELECT MIN(trace_ts(e.ts_ms,e.ts_id,t.exact)) FROM events e JOIN timestamps t ON t.id=e.ts_id WHERE e.stream=0 AND e.archived=0 AND e.ts_id=?",[id],|r|r.get::<_,Option<String>>(0)).map_err(err)?
            };
            if let Some(value) = value
                && minimum.as_ref().is_none_or(|old| value < *old)
            {
                minimum = Some(value);
            }
        }
        Ok(minimum)
    }
    pub fn journal_bounds(&self) -> Result<(Option<i64>, Option<String>, i64)> {
        let row=self.conn.cached_query_row("SELECT (SELECT MIN(seq) FROM events WHERE stream=0 AND archived=0),(SELECT COALESCE(MAX(seq),0) FROM events WHERE stream=0 AND archived=0),(SELECT MIN(ts_ms) FROM events WHERE stream=0 AND archived=0)",[],|r|Ok((r.get::<_,Option<i64>>(0)?,r.get::<_,i64>(1)?,r.get::<_,Option<i64>>(2)?))).map_err(err)?;
        let last = self
            .conn
            .cached_query_row(
                "SELECT COALESCE((SELECT seq FROM events INDEXED BY journal_sequence WHERE stream=0 ORDER BY seq DESC LIMIT 1),0)",
                [],
                |r| r.get::<_, i64>(0),
            )
            .map_err(err)?;
        Ok((
            row.0,
            row.2.and_then(|ms| {
                DateTime::from_timestamp_millis(ms)
                    .map(|v| v.to_rfc3339_opts(chrono::SecondsFormat::Millis, true))
            }),
            last,
        ))
    }
    pub fn headers(&self, since_ms: i64, after: i64) -> Result<Vec<IntegerHeader>> {
        self.headers_window(since_ms, after, None)
    }
    pub(crate) fn headers_between(
        &self,
        since_ms: i64,
        after: i64,
        upper: i64,
    ) -> Result<Vec<IntegerHeader>> {
        self.headers_window(since_ms, after, Some(upper))
    }
    fn headers_window(
        &self,
        since_ms: i64,
        after: i64,
        upper: Option<i64>,
    ) -> Result<Vec<IntegerHeader>> {
        let noncanonical: bool = self
            .conn
            .cached_query_row(
                "SELECT EXISTS(SELECT 1 FROM store_meta WHERE key='journal_noncanonical')",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        let (sql, arg) = if noncanonical {
            (
                "SELECT e.id,e.seq,e.kind,COALESCE(e.run_id,0),COALESCE(e.agent,0),CASE WHEN e.ts_id=34362884097 THEN e.ts_ms ELSE -9223372036854775808 END FROM events e JOIN timestamps t ON t.id=e.ts_id WHERE e.stream=0 AND trace_ts(e.ts_ms,e.ts_id,t.exact)>=? AND e.seq>? ORDER BY e.seq",
                Sql::Text(
                    DateTime::from_timestamp_millis(since_ms)
                        .ok_or("invalid cutoff")?
                        .to_rfc3339_opts(chrono::SecondsFormat::Millis, true),
                ),
            )
        } else {
            (
                "SELECT id,seq,kind,COALESCE(run_id,0),COALESCE(agent,0),ts_ms FROM events WHERE stream=0 AND ts_ms>=? AND seq>? ORDER BY seq",
                Sql::Integer(since_ms),
            )
        };
        let mut sql = sql.to_owned();
        let mut args = vec![arg, after.into()];
        if let Some(upper) = upper {
            sql = sql
                .replace(" ORDER BY", " AND seq<=? ORDER BY")
                .replace(
                    "FROM events e JOIN",
                    "FROM events e INDEXED BY journal_sequence JOIN",
                )
                .replace(
                    "FROM events WHERE",
                    "FROM events INDEXED BY journal_sequence WHERE",
                );
            args.push(upper.into());
        }
        self.conn
            .prepare_cached(&sql)
            .map_err(err)?
            .query_map(rusqlite::params_from_iter(args), |r| {
                Ok(IntegerHeader {
                    id: r.get(0)?,
                    seq: r.get(1)?,
                    kind: r.get(2)?,
                    run: match r.get_ref(3)? {
                        rusqlite::types::ValueRef::Integer(n) => n,
                        _ => 0,
                    },
                    agent: r.get(4)?,
                    timestamp: r.get(5)?,
                })
            })
            .map_err(err)?
            .collect::<rusqlite::Result<_>>()
            .map_err(err)
    }
    /// Part: 0 live, 1 archive, 2 complete hot window. Keyset is seq for bounded folds.
    pub(crate) fn journal_snapshot_ids(
        &self,
        q: &Query,
        part: i64,
        cutoff: &str,
        upper: i64,
    ) -> Result<Vec<i64>> {
        // One exact lexical sort avoids restarting a paged sort when the
        // last row happens to use an exceptional timestamp representation.
        self.journal_ids_subset(q, part, cutoff, upper, None, None, None)
    }
    pub fn journal_ids(
        &self,
        q: &Query,
        part: i64,
        cutoff: &str,
        upper: i64,
        after: Option<(String, i64)>,
        page: Option<usize>,
    ) -> Result<Vec<i64>> {
        if q.kinds.as_ref().is_some_and(Vec::is_empty) || q.seqs.as_ref().is_some_and(Vec::is_empty)
        {
            return Ok(Vec::new());
        }
        let normal_bounds = [q.since_ts.as_ref(), q.until_ts.as_ref()]
            .into_iter()
            .flatten()
            .all(|s| s.is_empty() || time::lexical_bound(s, true).is_some());
        let exceptional: bool = self
            .conn
            .cached_query_row(
                "SELECT EXISTS(SELECT 1 FROM store_meta WHERE key='journal_noncanonical')",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        let windowed =
            !q.sequence_order && part != 2 && (q.since_ts.is_some() || q.until_ts.is_some());
        let normal_cursor = !windowed
            || after
                .as_ref()
                .is_none_or(|(ts, _)| time::shape(ts).is_some_and(|(_, id)| id == 34362884097));
        if !exceptional
            || !normal_bounds
            || !normal_cursor
            || (part != 2 && q.since_ts.is_none() && q.until_ts.is_none())
        {
            return self.journal_ids_subset(q, part, cutoff, upper, after, page, None);
        }
        // Canonical timestamps sort lexically exactly like epoch milliseconds.
        // Query that large partition by its integer index; only the small
        // exceptional partition needs formatting and lexical comparisons.
        let mut ids =
            self.journal_ids_subset(q, part, cutoff, upper, after.clone(), page, Some(true))?;
        let other = self.journal_ids_subset(q, part, cutoff, upper, after, page, Some(false))?;
        if other.is_empty() {
            return Ok(ids);
        }
        if ids.is_empty() {
            return Ok(other);
        }
        if windowed {
            let mut keys = Vec::with_capacity(ids.len() + other.len());
            for id in ids.into_iter().chain(other) {
                let (seq, ms, shape): (i64, i64, i64) = self
                    .conn
                    .cached_query_row("SELECT seq,ts_ms,ts_id FROM events WHERE id=?", [id], |r| {
                        Ok((r.get(0)?, r.get(1)?, r.get(2)?))
                    })
                    .map_err(err)?;
                let ts = match time::format(ms, shape) {
                    Some(ts) => ts,
                    None => self
                        .conn
                        .cached_query_row("SELECT exact FROM timestamps WHERE id=?", [shape], |r| {
                            r.get(0)
                        })
                        .map_err(err)?,
                };
                keys.push((ts, seq, id));
            }
            keys.sort_unstable();
            ids = keys.into_iter().map(|(_, _, id)| id).collect();
        } else {
            ids.extend(other);
            let mut keys = Vec::with_capacity(ids.len());
            for id in ids {
                let seq: i64 = self
                    .conn
                    .cached_query_row("SELECT seq FROM events WHERE id=?", [id], |r| r.get(0))
                    .map_err(err)?;
                keys.push((seq, id));
            }
            keys.sort_unstable();
            ids = keys.into_iter().map(|(_, id)| id).collect();
        }
        if let Some(n) = selection_limit(q, page) {
            let n = n as usize;
            if q.tail.is_some_and(|n| n >= 0) && ids.len() > n {
                ids.drain(..ids.len() - n);
            } else {
                ids.truncate(n);
            }
        }
        Ok(ids)
    }
    /// @implements COM-3071
    #[allow(clippy::too_many_arguments)]
    fn journal_ids_subset(
        &self,
        q: &Query,
        part: i64,
        cutoff: &str,
        upper: i64,
        after: Option<(String, i64)>,
        page: Option<usize>,
        subset: Option<bool>,
    ) -> Result<Vec<i64>> {
        let keyset_page = after.is_some();
        let windowed =
            !q.sequence_order && part != 2 && (q.since_ts.is_some() || q.until_ts.is_some());
        let upper = q.max_seq.map_or(upper, |n| n.min(upper));
        if !windowed && after.as_ref().is_some_and(|(_, seq)| *seq == i64::MAX) {
            return Ok(Vec::new());
        }
        let lower = q
            .min_seq
            .into_iter()
            .chain(if windowed {
                None
            } else {
                after.as_ref().map(|(_, seq)| seq + 1)
            })
            .max();
        let since = if windowed {
            q.since_ts
                .as_ref()
                .into_iter()
                .chain(after.as_ref().map(|(ts, _)| ts))
                .max()
        } else {
            q.since_ts.as_ref()
        };
        let mut clauses = vec!["e.stream=0".to_owned(), "e.seq<=?".into()];
        let mut args: Vec<Sql> = vec![upper.into()];
        match part {
            0 => clauses.push("e.archived=0".into()),
            1 => clauses.push("e.archived=1".into()),
            2 => {
                clauses.push("e.ts_ms>=?".into());
                args.push(epoch(cutoff).into())
            }
            _ => return Err("invalid journal partition".into()),
        }
        if let Some(normal) = subset {
            clauses.push(format!(
                "e.ts_id{}34362884097",
                if normal { "=" } else { "<>" }
            ));
        }
        let canonical = subset.unwrap_or(
            !self
                .conn
                .cached_query_row(
                    "SELECT EXISTS(SELECT 1 FROM store_meta WHERE key='journal_noncanonical')",
                    [],
                    |r| r.get::<_, bool>(0),
                )
                .map_err(err)?
                && [q.since_ts.as_ref(), q.until_ts.as_ref()]
                    .into_iter()
                    .flatten()
                    .all(|s| s.is_empty() || time::lexical_bound(s, true).is_some()),
        );
        if part == 2 && !canonical {
            clauses[2] = "trace_ts(e.ts_ms,e.ts_id,t.exact)>=?".into();
            args[1] = cutoff.to_owned().into();
        }
        let ts = if canonical {
            "e.ts_ms"
        } else {
            "trace_ts(e.ts_ms,e.ts_id,t.exact)"
        };
        // Tighten the original scalar bounds. Two competing lower predicates
        // can make the stable planner restart at the weaker bound per page.
        if let Some(n) = lower {
            clauses.push("e.seq>=?".into());
            args.push(n.into());
        }
        for (expr, s) in [(">=", since), ("<=", q.until_ts.as_ref())] {
            if let Some(s) = s {
                if canonical && s.is_empty() {
                    if expr == "<=" {
                        return Ok(Vec::new());
                    }
                    continue;
                }
                clauses.push(format!("{ts}{expr}?"));
                args.push(if canonical {
                    time::lexical_bound(s, expr == ">=")
                        .ok_or("invalid lexical timestamp bound")?
                        .into()
                } else {
                    s.clone().into()
                })
            }
        }
        for (col, table, s) in [
            ("e.run_id", "runs", &q.run_id),
            ("e.agent", "agents", &q.agent),
        ] {
            if let Some(s) = s {
                if table == "runs" {
                    self.run_filter(col, s, &mut clauses, &mut args);
                } else {
                    clauses.push(format!("{col}=(SELECT id FROM {table} WHERE name=?)"));
                    args.push(s.clone().into());
                }
            }
        }
        if let Some(kinds) = &q.kinds {
            clauses.push(format!(
                "e.kind IN (SELECT id FROM kinds WHERE name IN ({}))",
                vec!["?"; kinds.len()].join(",")
            ));
            args.extend(kinds.iter().cloned().map(Into::into));
        }
        for (map, cmp) in [(&q.kind_min_seq, ">="), (&q.kind_max_seq, "<=")] {
            for (k, n) in map {
                clauses.push(format!(
                    "(e.kind!=COALESCE((SELECT id FROM kinds WHERE name=?),-1) OR e.seq{cmp}?)"
                ));
                args.extend([k.clone().into(), (*n).into()]);
            }
        }
        if let Some(e) = &q.element {
            clauses.push("EXISTS(SELECT 1 FROM subjects s WHERE s.event=e.id AND s.element=(SELECT id FROM elements WHERE name=?))".into());
            args.push(e.clone().into())
        }
        if let Some(seqs) = &q.seqs {
            clauses.push(format!("e.seq IN ({})", vec!["?"; seqs.len()].join(",")));
            args.extend(seqs.iter().copied().map(Into::into));
        }
        if let Some((ms, seq)) = after
            && windowed
        {
            clauses.push(format!("({ts},e.seq)>(?,?)"));
            args.extend([
                if canonical {
                    epoch(&ms).into()
                } else {
                    ms.into()
                },
                seq.into(),
            ]);
        }
        let direction = if q.tail.is_some_and(|n| n >= 0) {
            " DESC"
        } else {
            ""
        };
        let order = if windowed {
            format!("{ts}{direction},e.seq{direction}")
        } else {
            format!("e.seq{direction}")
        };
        let n = selection_limit(q, page);
        let limit = if let Some(n) = n {
            args.push(n.into());
            " LIMIT ?"
        } else {
            ""
        };
        let join = if canonical {
            ""
        } else {
            " JOIN timestamps t ON t.id=e.ts_id"
        };
        let indexed = if subset == Some(false)
            && self
                .conn
                .cached_query_row(
                    "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='journal_exception_seq')",
                    [],
                    |r| r.get::<_, bool>(0),
                )
                .map_err(err)?
        {
            " INDEXED BY journal_exception_seq"
        } else if canonical
            && windowed
            && q.kinds.is_none()
            && q.run_id.is_none()
            && q.agent.is_none()
            && q.element.is_none()
            && q.seqs.is_none()
        {
            // A timestamp page must seek in timestamp order. With QPSG the
            // generic cardinality estimate can otherwise choose the sequence
            // index and re-sort the entire remaining archive on every page.
            " INDEXED BY event_partition_time"
        } else if !keyset_page
            && q.seqs.is_none()
            && q.kinds.as_ref().is_some_and(|k| k.len() <= 8)
        {
            // Re-analysis after importing additional dictionary kinds can make
            // the generic planner scan all journal sequences for a rare kind.
            // Bound the first selection by kind before applying its time and
            // subject predicates. Explicit sequence batches seek via the
            // sequence index instead of scanning all rows of the requested kinds.
            " INDEXED BY event_kind_seq"
        } else if part == 2 && keyset_page {
            // Advance in sequence order instead of repeatedly sorting the
            // whole hot timestamp range for every page of a reducer.
            " INDEXED BY journal_sequence"
        } else {
            ""
        };
        let sql = format!(
            "SELECT e.id FROM events e{indexed}{join} WHERE {} ORDER BY {order}{limit}",
            clauses.join(" AND ")
        );
        let started = std::time::Instant::now();
        let mut ids = self
            .conn
            .prepare_cached(&sql)
            .map_err(err)?
            .query_map(rusqlite::params_from_iter(&args), |r| r.get(0))
            .map_err(err)?
            .collect::<rusqlite::Result<Vec<_>>>()
            .map_err(err)?;
        let elapsed = started.elapsed().as_secs_f64() * 1000.;
        if elapsed > 10. && std::env::var_os("SE_CORE_SQL_PROFILE").is_some() {
            let plans = self
                .conn
                .prepare(&format!("EXPLAIN QUERY PLAN {sql}"))
                .map_err(err)?
                .query_map(rusqlite::params_from_iter(&args), |r| r.get::<_, String>(3))
                .map_err(err)?
                .collect::<rusqlite::Result<Vec<_>>>()
                .map_err(err)?;
            eprintln!(
                "SQL_PAGE ms={elapsed:.3} rows={} kinds={:?} subset={subset:?} part={part} plan={plans:?} sql={sql}",
                ids.len(),
                q.kinds
            );
        }
        if !direction.is_empty() {
            ids.reverse()
        }
        Ok(ids)
    }
    pub fn journal_all_ids(&mut self, q: &Query, cutoff: &str, upper: i64) -> Result<Vec<i64>> {
        let (first, _, _) = self.journal_bounds()?;
        let mut values = Vec::new();
        let reaches = (q.archive || q.archive_only)
            && (q.min_seq.is_some() || q.since_ts.is_some())
            && first.is_none_or(|f| q.min_seq.is_none_or(|s| s < f));
        if reaches {
            let mut a = q.clone();
            a.head = None;
            a.tail = None;
            for id in
                self.journal_ids(&a, 1, cutoff, first.map_or(i64::MAX, |f| f - 1), None, None)?
            {
                values.push(id);
            }
        }
        if !q.archive_only {
            for id in self.journal_ids(q, if q.hot { 2 } else { 0 }, cutoff, upper, None, None)? {
                values.push(id);
            }
        }
        Ok(values)
    }
    pub fn journal_values(&mut self, q: &Query, cutoff: &str, upper: i64) -> Result<Vec<Value>> {
        self.journal_all_ids(q, cutoff, upper)?
            .into_iter()
            .map(|id| self.journal_event(id))
            .collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn grouped_minimum_matches_exact_lexical_timestamps_and_legacy_fallback() {
        let root = std::env::temp_dir().join(format!(
            "trace-minimum-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut s = Store::create(&root).unwrap();
        s.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        s.finish_migration().unwrap();
        let reference = |s: &Store| {
            s.conn.query_row("SELECT MIN(trace_ts(e.ts_ms,e.ts_id,t.exact)) FROM events e JOIN timestamps t ON t.id=e.ts_id WHERE e.stream=0 AND e.archived=0",[],|r|r.get::<_,Option<String>>(0)).unwrap()
        };
        assert_eq!(s.journal_min_timestamp().unwrap(), None);
        for (n, ts) in [
            "2026-10-18T23:59:59.123456+03:00",
            "2026-10-18T00:00:00.123456-03:00",
            "2026-10-19T00:00:00.123456+03:00",
            "2026-10-18T00:00:00Z",
            "2026-10-18T00:00:00.000Z",
            "2026-10-18T00:00:00.000000001Z",
            "0000-01-01T00:00:00.000Z",
            "9999-12-31T23:59:59.999Z",
            "",
            "legacy-invalid",
            "-0001-01-01T00:00:00Z",
        ]
        .into_iter()
        .enumerate()
        {
            s.import_journal(
                json!({"seq":n+1,"ts":ts,"kind":"sample/time","payload":{}}),
                "fixture",
                false,
                "E",
            )
            .unwrap();
            assert_eq!(s.journal_min_timestamp().unwrap(), reference(&s));
        }
        // Outside four-digit years, chronological and lexical order differ.
        // A shape spanning that boundary must use its scalar fallback.
        s.conn
            .execute(
                "UPDATE events SET ts_ms=253402300800000 WHERE stream=0 AND seq=8",
                [],
            )
            .unwrap();
        assert_eq!(s.journal_min_timestamp().unwrap(), reference(&s));
        s.conn
            .execute("UPDATE events SET archived=1 WHERE seq IN (7,8,9,11)", [])
            .unwrap();
        assert_eq!(s.journal_min_timestamp().unwrap(), reference(&s));
        s.conn
            .execute_batch("DROP INDEX journal_live_timestamp")
            .unwrap();
        assert_eq!(s.journal_min_timestamp().unwrap(), reference(&s));
        drop(s);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn mixed_timestamp_partitions_preserve_lexical_windows_and_paging() {
        let root = std::env::temp_dir().join(format!(
            "trace-mixed-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut s = Store::create(&root).unwrap();
        s.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        s.finish_migration().unwrap();
        for ts in [
            "2026-10-18T12:00:00.000Z",
            "2026-10-18T12:00:00+03:00",
            "2026-10-18T12:00:00.123Z",
            "2026-10-18T11:00:00.123456+00:00",
            "2026-10-18T12:00:00.123456Z",
            "2026-10-18T12:00:01.000Z",
            "legacy-invalid",
        ] {
            s.append_journal(
                json!({"ts":ts,"kind":"test/mixed","payload":{},"elements":["E"]}),
                "E",
            )
            .unwrap();
        }
        for part in 0..=2 {
            for since in [
                None,
                Some(""),
                Some("2026-10-18T12:00:00.000Z"),
                Some("2026-10-18T12:00:00+03:00"),
            ] {
                for until in [None, Some(""), Some("2026-10-18T12:00:01.000Z")] {
                    for tail in [None, Some(0), Some(2), Some(-1)] {
                        let q = Query {
                            since_ts: since.map(str::to_owned),
                            until_ts: until.map(str::to_owned),
                            tail,
                            ..Default::default()
                        };
                        for after in [
                            None,
                            Some(("2026-10-18T12:00:00.000Z".into(), 1)),
                            Some(("2026-10-18T12:00:00+03:00".into(), 2)),
                        ] {
                            for page in [None, Some(2)] {
                                let expected = s
                                    .journal_ids_subset(
                                        &q,
                                        part,
                                        "2026-10-18T00:00:00.000Z",
                                        i64::MAX,
                                        after.clone(),
                                        page,
                                        None,
                                    )
                                    .unwrap();
                                let actual = s
                                    .journal_ids(
                                        &q,
                                        part,
                                        "2026-10-18T00:00:00.000Z",
                                        i64::MAX,
                                        after.clone(),
                                        page,
                                    )
                                    .unwrap();
                                assert_eq!(
                                    actual, expected,
                                    "part={part} since={since:?} until={until:?} tail={tail:?} after={after:?} page={page:?}"
                                );
                            }
                        }
                    }
                }
            }
        }
        let q = Query {
            tail: Some(-1),
            head: Some(2),
            ..Default::default()
        };
        assert_eq!(
            s.journal_ids(&q, 0, "2026-10-18T00:00:00.000Z", i64::MAX, None, None)
                .unwrap()
                .len(),
            7
        );
    }
}
