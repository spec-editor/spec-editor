//! Offline rebuilds: pinned bounded read workers and one atomic SQLite writer.
use super::*;

type Moment = [rusqlite::types::Value; 10];
type Document = (i64, String, String, String, String);

impl Store {
    // The caller holds BEGIN IMMEDIATE, so all readers see the same committed
    // input and later appends cannot be lost when the derived table is replaced.
    fn maintenance_readers(&self, count: usize) -> Result<Vec<Store>> {
        if !(1..=64).contains(&count) {
            return Err("maintenance threads must be 1..64".into());
        }
        (0..count)
            .map(|_| {
                let reader = Store::page_reader(&self.root, true)?;
                reader
                    .conn
                    .execute_batch("BEGIN;SELECT value FROM store_meta WHERE key='salt'")
                    .map_err(err)?;
                Ok(reader)
            })
            .collect()
    }

    fn maintenance_ranges(&self, sql: &str) -> Result<Vec<(i64, i64)>> {
        let rows =
            crate::parallel::configured_rows("TRACESTORAGE_SCAN_PAGE_ROWS", crate::parallel::PAGE)?;
        // Keep only page boundaries, not all selected ids or payloads. This also
        // bounds work for sparse, externally assigned sequence/id spaces.
        let mut stmt = self.conn.prepare_cached(sql).map_err(err)?;
        let ids = stmt.query_map([], |r| r.get::<_, i64>(0)).map_err(err)?;
        let mut ranges = Vec::new();
        let mut first = None;
        let mut last = 0;
        let mut size = 0;
        for id in ids {
            let id = id.map_err(err)?;
            first.get_or_insert(id);
            last = id;
            size += 1;
            if size == rows {
                ranges.push((first.take().unwrap(), last));
                size = 0;
            }
        }
        if let Some(first) = first {
            ranges.push((first, last));
        }
        Ok(ranges)
    }

    pub fn rebuild_runtime_aggregates(&mut self) -> Result<()> {
        self.rebuild_runtime_aggregates_with_threads(crate::parallel::threads()?)
    }

    pub(crate) fn rebuild_runtime_aggregates_with_threads(&mut self, count: usize) -> Result<()> {
        self.begin()?;
        let result = (|| {
            let ranges =
                self.maintenance_ranges("SELECT event FROM runtime_views ORDER BY event")?;
            let readers = self.maintenance_readers(count)?;
            self.conn
                .execute("DELETE FROM runtime_moments", [])
                .map_err(err)?;
            crate::parallel::run_pages(
                readers,
                ranges.len(),
                |reader, page| {
                    let (first, last) = ranges[page];
                    // Local integer reductions are associative. Typed columns stay
                    // in SQLite; no JSON or decompression is needed for this path.
                    let mut stmt=reader.conn.prepare_cached("SELECT COALESCE(a.element,e.element,0),COALESCE(e.host,0),COALESCE(e.run_id,0),COALESCE(e.outcome,0),l.level_name,e.ts_ms,e.ts_id,COUNT(*),SUM(CASE WHEN e.level=0 THEN 1 ELSE 0 END),SUM(COALESCE(e.duration_ns,0)) FROM runtime_views v JOIN events e ON e.id=v.event LEFT JOIN runtime_owner_alias a ON a.event=e.id LEFT JOIN runtime_levels l ON l.event=e.id WHERE v.event>=? AND v.event<=? GROUP BY 1,2,3,4,5,6,7").map_err(err)?;
                    stmt.query_map(params![first, last], |r| {
                        let mut moment = [const { rusqlite::types::Value::Null }; 10];
                        for (i, value) in moment.iter_mut().enumerate() {
                            *value = r.get(i)?;
                        }
                        Ok(moment)
                    })
                    .map_err(err)?
                    .collect::<rusqlite::Result<Vec<Moment>>>()
                    .map_err(err)
                },
                |moments| {
                    let mut stmt=self.conn.prepare_cached("INSERT INTO runtime_moments VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(element,host,run_id,outcome,level,ts_ms,ts_id) DO UPDATE SET calls=calls+excluded.calls,errors=errors+excluded.errors,duration_ns=duration_ns+excluded.duration_ns").map_err(err)?;
                    for moment in moments {
                        stmt.execute(rusqlite::params_from_iter(moment))
                            .map_err(err)?;
                    }
                    Ok(())
                },
            )?;
            let retained: bool = self.conn.query_row("SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='retained_runtime_moments')", [], |r|r.get(0)).map_err(err)?;
            if retained {
                self.conn.execute_batch("INSERT INTO runtime_moments SELECT * FROM retained_runtime_moments WHERE 1 ON CONFLICT(element,host,run_id,outcome,level,ts_ms,ts_id) DO UPDATE SET calls=calls+excluded.calls,errors=errors+excluded.errors,duration_ns=duration_ns+excluded.duration_ns").map_err(err)?;
            }
            self.commit()
        })();
        if result.is_err() {
            self.rollback();
        }
        result
    }

    pub fn rebuild_search(&mut self) -> Result<Value> {
        self.rebuild_search_with_threads(crate::parallel::threads()?)
    }

    pub(crate) fn rebuild_search_with_threads(&mut self, count: usize) -> Result<Value> {
        let start = std::time::Instant::now();
        self.begin()?;
        let result = (|| {
            let ranges=self.maintenance_ranges("SELECT e.id FROM events e JOIN kinds k ON k.id=e.kind WHERE e.stream=0 AND k.class=0 ORDER BY e.id")?;
            let legacy =
                self.maintenance_ranges("SELECT seq FROM legacy_search_records ORDER BY seq")?;
            self.conn
                .execute("DELETE FROM domain_fts", [])
                .map_err(err)?;
            let mut documents = 0u64;
            for (ranges, history) in [(&ranges, false), (&legacy, true)] {
                let readers = self.maintenance_readers(count)?;
                crate::parallel::run_pages(
                    readers,
                    ranges.len(),
                    |reader, page| {
                        let (first, last) = ranges[page];
                        let sql = if history {
                            "SELECT seq FROM legacy_search_records WHERE seq>=? AND seq<=? ORDER BY seq"
                        } else {
                            "SELECT e.id FROM events e JOIN kinds k ON k.id=e.kind WHERE e.stream=0 AND k.class=0 AND e.id>=? AND e.id<=? ORDER BY e.id"
                        };
                        let ids = reader
                            .conn
                            .prepare_cached(sql)
                            .map_err(err)?
                            .query_map(params![first, last], |r| r.get::<_, i64>(0))
                            .map_err(err)?
                            .collect::<rusqlite::Result<Vec<_>>>()
                            .map_err(err)?;
                        let values = if history {
                            ids.iter()
                                .map(|seq| reader.legacy_search_event(*seq))
                                .collect::<Result<Vec<_>>>()?
                        } else {
                            let mut fields = crate::fields::Fields::default();
                            for name in ["kind", "agent", "elements", "payload"] {
                                fields.add(name);
                            }
                            reader.journal_batch(&ids, Some(&fields))?
                        };
                        ids.into_iter()
                            .zip(values)
                            .map(|(id, v)| {
                                let subjects = v["elements"]
                                    .as_array()
                                    .map(|a| {
                                        a.iter()
                                            .filter_map(Value::as_str)
                                            .collect::<Vec<_>>()
                                            .join(",")
                                    })
                                    .unwrap_or_default();
                                Ok((
                                    if history { -id } else { id },
                                    v["kind"].as_str().ok_or("missing search kind")?.to_owned(),
                                    v["agent"].as_str().unwrap_or("").to_owned(),
                                    subjects,
                                    serde_json::to_string(&v["payload"]).map_err(err)?,
                                ))
                            })
                            .collect::<Result<Vec<Document>>>()
                    },
                    |page| {
                        let mut stmt=self.conn.prepare_cached("INSERT INTO domain_fts(rowid,kind,agent,elements,payload_text) VALUES(?,?,?,?,?)").map_err(err)?;
                        documents += page.len() as u64;
                        for (id, kind, agent, subjects, payload) in page {
                            stmt.execute(params![id, kind, agent, subjects, payload])
                                .map_err(err)?;
                        }
                        Ok(())
                    },
                )?;
            }
            self.commit()?;
            Ok(
                json!({"documents":documents,"threads":count,"seconds":start.elapsed().as_secs_f64()}),
            )
        })();
        if result.is_err() {
            self.rollback();
        }
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn moments(s: &Store) -> Vec<Vec<rusqlite::types::Value>> {
        s.conn.prepare("SELECT * FROM runtime_moments ORDER BY element,host,run_id,outcome,level,ts_ms,ts_id").unwrap().query_map([],|r|(0..10).map(|i|r.get(i)).collect::<rusqlite::Result<Vec<rusqlite::types::Value>>>()).unwrap().collect::<rusqlite::Result<_>>().unwrap()
    }
    fn vocabulary(s: &Store) -> Vec<(String, i64, String, i64)> {
        s.conn
            .prepare(
                "SELECT term,doc,col,offset FROM rebuild_vocabulary ORDER BY term,doc,col,offset",
            )
            .unwrap()
            .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)))
            .unwrap()
            .collect::<rusqlite::Result<_>>()
            .unwrap()
    }
    #[test]
    fn rebuilds_preserve_tokens_and_aggregates_across_threads_and_compression() {
        let (root, mut s) = crate::parallel::tests::fixture();
        s.conn
            .execute_batch(
                "CREATE VIRTUAL TABLE rebuild_vocabulary USING fts5vocab(domain_fts,'instance')",
            )
            .unwrap();
        let legacy = Connection::open(root.join("fts.sqlite")).unwrap();
        legacy.execute_batch("CREATE VIRTUAL TABLE events USING fts5(seq UNINDEXED,ts UNINDEXED,kind,agent,elements,payload_text)").unwrap();
        for seq in 10001..10011 {
            legacy.execute("INSERT INTO events VALUES(?,'2099-01-01T00:00:00.000Z','history/old',NULL,'E,E',?)",params![seq,json!({"text":"Unicode \u{412}\u{43e}\u{441}\u{441}\u{442}\u{430}\u{43d}\u{43e}\u{432}\u{43b}\u{435}\u{43d}\u{438}\u{435} search-only","value":seq}).to_string()]).unwrap();
        }
        s.import_legacy_search(&root.join("fts.sqlite"), 10010, None)
            .unwrap();
        for seq in 0..1300 {
            s.append_operation(json!({"element_id":"E","operation":"test","event":"op/end","level":if seq%3==0 {"error"}else{"info"},"duration_ms":seq as f64/10.,"ts":"2099-01-01T00:00:00.000Z","payload":{}})).unwrap();
        }
        let expected_moments = moments(&s);
        let expected_vocabulary = vocabulary(&s);
        for compressed in [false, true] {
            if compressed {
                s.compress_payloads().unwrap();
            }
            for threads in [1, 2, 4, 8] {
                s.conn.execute("DELETE FROM runtime_moments", []).unwrap();
                s.rebuild_runtime_aggregates_with_threads(threads).unwrap();
                assert_eq!(moments(&s), expected_moments);
                let report = s.rebuild_search_with_threads(threads).unwrap();
                assert_eq!(report["documents"], 10010);
                assert_eq!(vocabulary(&s), expected_vocabulary);
            }
        }
        // A corrupt source fails atomically; an existing usable index survives.
        s.conn
            .execute(
                "UPDATE legacy_search_records SET inline=x'c1',blob=NULL WHERE seq=10001",
                [],
            )
            .unwrap();
        assert!(s.rebuild_search_with_threads(8).is_err());
        assert_eq!(vocabulary(&s), expected_vocabulary);
        let event: i64 = s
            .conn
            .query_row("SELECT event FROM runtime_levels LIMIT 1", [], |r| r.get(0))
            .unwrap();
        s.conn
            .execute("DELETE FROM runtime_levels WHERE event=?", [event])
            .unwrap();
        assert!(s.rebuild_runtime_aggregates_with_threads(8).is_err());
        assert_eq!(moments(&s), expected_moments);
        drop(s);
        drop(legacy);
        std::fs::remove_dir_all(root).unwrap();
    }
}
