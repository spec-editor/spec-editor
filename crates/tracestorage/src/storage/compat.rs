//! Current operation API is a view; legacy archived origins remain queryable separately.
use super::*;
use rusqlite::types::Value as Sql;
impl Store {
    pub(crate) fn runtime_view(&mut self, id: i64, seq: Option<i64>, ob: &Value) -> Result<()> {
        if let Some(original) = ob["element_id"].as_str() {
            let element = self.intern("elements", original)?;
            self.conn
                .cached_execute(
                    "INSERT OR REPLACE INTO runtime_owner_alias VALUES(?,?)",
                    params![id, element],
                )
                .map_err(err)?;
        }
        let canonical: i64 = self
            .conn
            .cached_query_row("SELECT level FROM events WHERE id=?", [id], |r| r.get(0))
            .map_err(err)?;
        let level_name = ob["level"]
            .as_str()
            .unwrap_or(["error", "warn", "info", "debug", "trace"][canonical as usize]);
        let level_id = self.intern("strings", level_name)?;
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO runtime_levels VALUES(?,?)",
                params![id, level_id],
            )
            .map_err(err)?;
        let name = ob["message"]
            .as_str()
            .or_else(|| ob["event"].as_str())
            .map(|s| self.intern("strings", s))
            .transpose()?;
        let channel = ob["source"]
            .as_str()
            .map(|s| self.intern("sources", s))
            .transpose()?;
        let signature = ob["signature"]
            .as_str()
            .map(|s| self.intern("strings", s))
            .transpose()?;
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO observation_fields VALUES(?,?,?,?)",
                params![id, name, channel, signature],
            )
            .map_err(err)?;
        if ob["runtime_visible"] != false {
            let seq = match seq {
                Some(seq) => seq,
                None => {
                    let last: i64 = self
                        .conn
                        .cached_query_row(
                            "SELECT COALESCE(MAX(seq),0) FROM runtime_views",
                            [],
                            |r| r.get(0),
                        )
                        .map_err(err)?;
                    self.allocate("runtime", last)?
                }
            };
            self.conn
                .cached_execute(
                    "INSERT OR IGNORE INTO runtime_views VALUES(?,?)",
                    params![id, seq],
                )
                .map_err(err)?;
        }
        if ob["runtime_visible"] != false {
            self.runtime_aggregate(id)?;
        }
        Ok(())
    }
    pub fn operation_view(&mut self, id: i64, seq: i64) -> Result<Value> {
        let stream: i64 = self
            .conn
            .cached_query_row("SELECT stream FROM events WHERE id=?", [id], |r| r.get(0))
            .map_err(err)?;
        let mut record = if stream == 1 {
            self.operation_event(id)?
        } else {
            let v = self.journal_event(id)?;
            let o = &v["observation"];
            let payload = if o["payload_shape"] == "mapping" {
                let mut p = json!({});
                for key in o["payload_keys"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(Value::as_str)
                {
                    p[key] = o["payload_overrides"]
                        .get(key)
                        .unwrap_or(&v["payload"][key])
                        .clone();
                }
                p
            } else if o.get("payload_shape").is_some() {
                o["other_payload"].clone()
            } else {
                v["payload"].clone()
            };
            json!({"ts":v["ts"],"element_id":o["element_id"],"operation":o["operation"],"event":v["kind"],"level":o["level"],"message":o["message"],"run_id":o["run_id"],"span_id":o["span_id"],"parent_span_id":o["parent_span_id"],"outcome":o["outcome"],"duration_ms":o["duration_ms"],"payload":payload,"host":o["host"],"signature":o["signature"]})
        };
        record["seq"] = json!(seq);
        Ok(record)
    }
    pub fn operation_query(&mut self, a: &Value) -> Result<Value> {
        let mut w = vec!["1".to_owned()];
        let mut p: Vec<Sql> = Vec::new();
        if let Some(root) = a["element"].as_str() {
            let mut ids = self.descendants(root)?;
            if !ids.iter().any(|s| s == root) {
                ids.push(root.to_owned())
            }
            w.push(format!(
                "COALESCE((SELECT element FROM runtime_owner_alias WHERE event=e.id),e.element) IN (SELECT id FROM elements WHERE name IN ({}))",
                vec!["?"; ids.len()].join(",")
            ));
            p.extend(ids.into_iter().map(Into::into));
        }
        for (k, col, table, name) in [
            ("operation", "e.operation", "operations", "name"),
            ("outcome", "e.outcome", "strings", "value"),
            ("run_id", "e.run_id", "runs", "name"),
            ("event", "e.kind", "kinds", "name"),
            ("signature", "o.signature", "strings", "value"),
        ] {
            if let Some(v) = a[k].as_str().filter(|s| !s.is_empty()) {
                if table == "runs" {
                    self.run_filter(col, v, &mut w, &mut p);
                } else {
                    w.push(format!("{col}=(SELECT id FROM {table} WHERE {name}=?)"));
                    p.push(v.to_owned().into());
                }
            }
        }
        if let Some(l) = a["level"].as_str() {
            if !["error", "warn", "info", "debug", "trace"].contains(&l) {
                return Ok(
                    json!({"error":format!("unknown level '{l}'"),"levels":["error","warn","info","debug","trace"]}),
                );
            }
            let names = &["error", "warn", "info", "debug", "trace"][..=level(l) as usize];
            w.push(format!("e.id IN(SELECT r.event FROM runtime_levels r JOIN strings s ON s.id=r.level_name WHERE s.value IN({}))",vec!["?";names.len()].join(",")));
            p.extend(names.iter().map(|s| (*s).to_owned().into()))
        }
        for (k, cmp) in [("since", ">="), ("until", "<=")] {
            if let Some(ts) = a[k].as_str() {
                w.push(format!("trace_ts(e.ts_ms,e.ts_id,t.exact){cmp}?"));
                p.push(ts.to_owned().into())
            }
        }
        if let Some(n) = a["cursor"].as_i64() {
            w.push("v.seq<?".into());
            p.push(n.into())
        }
        if let Some(ex) = a["exclude_events"].as_array() {
            w.push(format!(
                "e.kind NOT IN (SELECT id FROM kinds WHERE name IN ({}))",
                vec!["?"; ex.len()].join(",")
            ));
            p.extend(
                ex.iter()
                    .filter_map(Value::as_str)
                    .map(|s| s.to_owned().into()),
            )
        }
        let limit = a["limit"].as_u64().unwrap_or(200).clamp(1, 2000) as usize;
        p.push((limit as i64 + 1).into());
        let mut ids=self.conn.prepare_cached(&format!("SELECT e.id,v.seq FROM runtime_views v JOIN events e ON e.id=v.event JOIN timestamps t ON t.id=e.ts_id LEFT JOIN observation_fields o ON o.event=e.id WHERE {} ORDER BY v.seq DESC LIMIT ?",w.join(" AND "))).map_err(err)?.query_map(rusqlite::params_from_iter(p),|r|Ok((r.get::<_,i64>(0)?,r.get::<_,i64>(1)?))).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
        let more = ids.len() > limit;
        ids.truncate(limit);
        ids.reverse();
        let cursor = if more { ids.first().map(|r| r.1) } else { None };
        let mut events = Vec::new();
        for (id, seq) in ids {
            events.push(self.operation_view(id, seq)?)
        }
        Ok(json!({"count":events.len(),"events":events,"next_cursor":cursor}))
    }
}
impl Store {
    pub(crate) fn runtime_aggregate(&self, id: i64) -> Result<()> {
        self.conn.cached_execute("INSERT INTO runtime_moments SELECT COALESCE((SELECT element FROM runtime_owner_alias WHERE event=events.id),element,0),COALESCE(host,0),COALESCE(run_id,0),COALESCE(outcome,0),(SELECT level_name FROM runtime_levels WHERE event=events.id),ts_ms,ts_id,1,CASE WHEN level=0 THEN 1 ELSE 0 END,COALESCE(duration_ns,0) FROM events WHERE id=? ON CONFLICT(element,host,run_id,outcome,level,ts_ms,ts_id) DO UPDATE SET calls=calls+1,errors=errors+excluded.errors,duration_ns=duration_ns+excluded.duration_ns",[id]).map_err(err)?;
        Ok(())
    }
    pub fn runtime_summary(&self, a: &Value) -> Result<Value> {
        let width = a["bin_seconds"].as_i64().filter(|n| *n > 0).unwrap_or(60);
        let mut w = vec!["1".to_owned()];
        let mut args: Vec<Sql> = Vec::new();
        if let Some(root) = a["element"].as_str() {
            let mut ids = self.descendants(root)?;
            if !ids.iter().any(|s| s == root) {
                ids.push(root.to_owned())
            }
            w.push(format!(
                "m.element IN(SELECT id FROM elements WHERE name IN({}))",
                vec!["?"; ids.len()].join(",")
            ));
            args.extend(ids.into_iter().map(Into::into))
        }
        if let Some(run) = a["run_id"].as_str() {
            self.run_filter("m.run_id", run, &mut w, &mut args);
        }
        for (k, cmp) in [("since", ">="), ("until", "<=")] {
            if let Some(ts) = a[k].as_str() {
                w.push(format!("trace_ts(m.ts_ms,m.ts_id,t.exact){cmp}?"));
                args.push(ts.to_owned().into())
            }
        }
        let filter = w.join(" AND ");
        let mut p = vec![Sql::Integer(width), width.into()];
        p.extend(args.clone());
        let rows=self.conn.prepare_cached(&format!("SELECT (m.ts_ms/1000)/?*? AS bin,l.value,SUM(m.calls) FROM runtime_moments m JOIN strings l ON l.id=m.level JOIN timestamps t ON t.id=m.ts_id WHERE {filter} GROUP BY bin,m.level ORDER BY bin,m.level")).map_err(err)?.query_map(rusqlite::params_from_iter(p),|r|Ok((r.get::<_,i64>(0)?,r.get::<_,String>(1)?,r.get::<_,i64>(2)?))).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
        let outcomes=self.conn.prepare_cached(&format!("SELECT s.value,SUM(m.calls) FROM runtime_moments m JOIN timestamps t ON t.id=m.ts_id LEFT JOIN strings s ON s.id=m.outcome WHERE {filter} GROUP BY m.outcome")).map_err(err)?.query_map(rusqlite::params_from_iter(args),|r|Ok((r.get::<_,Option<String>>(0)?,r.get::<_,i64>(1)?))).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
        let mut bins = std::collections::BTreeMap::<i64, Value>::new();
        let mut count = 0;
        for (ts, l, n) in rows {
            count += n;
            bins.entry(ts).or_insert_with(|| json!({}))[l] = json!(n);
        }
        let bins:Vec<_>=bins.into_iter().map(|(ts,counts)|json!({"start":DateTime::from_timestamp(ts,0).map(|v|v.format("%Y-%m-%dT%H:%M:%S+00:00").to_string()),"counts":counts})).collect();
        // Python dict supports None keys; the bridge restores the explicit sentinel.
        let outcomes: Vec<_> = outcomes.into_iter().map(|(s, n)| json!([s, n])).collect();
        Ok(json!({"bin_seconds":width,"event_count":count,"bins":bins,"outcome_pairs":outcomes}))
    }
}
