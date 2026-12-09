//! Operation-event compatibility view over normalized integer headers.
use super::*;
impl Store {
    pub fn import_operation(&mut self, v: Value, origin: &str, archived: bool) -> Result<i64> {
        let row = v["seq"].as_i64().ok_or("operation seq required")?;
        self.import_operation_row(v, origin, archived, row)
    }
    pub fn import_operation_row(
        &mut self,
        mut v: Value,
        origin: &str,
        archived: bool,
        legacy_row: i64,
    ) -> Result<i64> {
        if let Some(s) = v["payload"].as_str()
            && let Ok(p) = serde_json::from_str::<Value>(s)
        {
            v["payload"] = p;
        }
        self.sanitize(&mut v);
        let seq = v["seq"].as_i64().ok_or("operation seq required")?;
        let origin = self.intern("sources", origin)?;
        if let Some(id) = self
            .conn
            .cached_query_row(
                "SELECT event FROM legacy_rows WHERE origin=? AND stream=1 AND seq=?",
                params![origin, legacy_row],
                |r| r.get(0),
            )
            .optional()
            .map_err(err)?
        {
            return Ok(id);
        }
        let ts = v["ts"].as_str().ok_or("operation timestamp required")?;
        let ms = epoch(ts);
        let tsid = self.timestamp(ts)?;
        let mut cols = Vec::new();
        for (key, table) in [
            ("element_id", "elements"),
            ("operation", "operations"),
            ("event", "kinds"),
            ("host", "hosts"),
        ] {
            let id = match v[key].as_str() {
                Some(s) => {
                    if table == "kinds" {
                        Some(self.classify(s)?.0)
                    } else {
                        Some(self.intern(table, s)?)
                    }
                }
                None => None,
            };
            cols.push(id);
        }
        let run = v["run_id"]
            .as_str()
            .map(|s| self.run_value(s))
            .transpose()?;
        let original_element = cols[0];
        let known: bool = self
            .conn
            .cached_query_row(
                "SELECT EXISTS(SELECT 1 FROM model_elements WHERE element=?)",
                [original_element],
                |r| r.get(0),
            )
            .map_err(err)?;
        let element = if known {
            original_element
        } else {
            self.conn
                .cached_query_row(
                    "SELECT element FROM kind_producers WHERE kind=?",
                    [v["event"].as_str().unwrap_or("")],
                    |r| r.get::<_, Option<i64>>(0),
                )
                .optional()
                .map_err(err)?
                .flatten()
        };
        let operation = match cols[1] {
            Some(id) => id,
            None => self.intern(
                "operations",
                v["event"]
                    .as_str()
                    .and_then(|s| s.rsplit('/').next())
                    .filter(|s| !s.is_empty())
                    .unwrap_or("legacy"),
            )?,
        };
        let kind = cols[2].ok_or("operation event name required")?;
        let host = cols[3];
        let l = level(v["level"].as_str().unwrap_or("info"));
        let duration = v["duration_ms"].as_f64().map(|n| (n * 1e6) as i64);
        let outcome = v["outcome"]
            .as_str()
            .map(|s| self.intern("strings", s))
            .transpose()?;
        let trace = v["trace_id"].as_str().and_then(codec::unhex);
        let span = v["span_id"].as_str().and_then(codec::unhex);
        let parent = v["parent_span_id"].as_str().and_then(codec::unhex);
        let last_id: i64 = self
            .conn
            .cached_query_row("SELECT COALESCE(MAX(id),0) FROM events", [], |r| r.get(0))
            .map_err(err)?;
        let allocated_id = self.allocate("events", last_id)?;
        self.conn.cached_execute("INSERT INTO events(id,seq,stream,origin,ts_ms,ts_id,kind,host,element,operation,run_id,level,trace_id,span_id,parent_span,duration_ns,outcome,delivery,archived) VALUES(?,?,1,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0,?)",params![allocated_id,seq,origin,ms,tsid,kind,host,element,operation,run,l,trace,span,parent,duration,outcome,archived]).map_err(err)?;
        let id = self.conn.last_insert_rowid();
        if let Some(actor) = v["actor_user"].as_str() {
            let actor = self.intern("accounts", actor)?;
            self.conn
                .cached_execute(
                    "UPDATE events SET actor_user=? WHERE id=?",
                    params![actor, id],
                )
                .map_err(err)?;
        }
        let mut rest = v.clone();
        for key in ["seq", "ts", "event"] {
            rest.as_object_mut().unwrap().remove(key);
        }
        if cols[1].is_some() {
            rest.as_object_mut().unwrap().remove("operation");
        }
        if element.is_some() && element == original_element {
            rest.as_object_mut().unwrap().remove("element_id");
        }
        if let Some(subject) = original_element {
            self.conn
                .cached_execute("INSERT INTO subjects VALUES(?,0,?)", params![id, subject])
                .map_err(err)?;
        }
        // Nullable fields preserve their exact presence and spelling in the compact remainder.
        for (n, key) in [(3, "host")] {
            if cols[n].is_some() {
                rest.as_object_mut().unwrap().remove(key);
            }
        }
        if run.is_some() {
            rest.as_object_mut().unwrap().remove("run_id");
        }
        let data = self.compact(&rest)?;
        let extra = self.compact(&json!({}))?;
        self.conn
            .cached_execute(
                "INSERT INTO payloads(event,family,inline,extra) VALUES(?,12,?,?)",
                params![id, data, extra],
            )
            .map_err(err)?;
        self.conn
            .cached_execute(
                "INSERT INTO legacy_rows VALUES(?,1,?,?)",
                params![origin, legacy_row, id],
            )
            .map_err(err)?;
        if !archived {
            self.runtime_view(id, Some(seq), &v)?;
        }
        self.aggregate(
            id,
            element.unwrap_or(0),
            host.unwrap_or(0),
            ms,
            l,
            i64::from(l == 0 || v["outcome"] == "error"),
            duration.unwrap_or(0),
        )?;
        Ok(id)
    }
    pub fn operation_event(&mut self, id: i64) -> Result<Value> {
        let row=self.conn.cached_query_row("SELECT seq,ts_ms,ts_id,element,operation,kind,host,run_id,inline,blob FROM events JOIN payloads ON payloads.event=events.id WHERE events.id=?",[id],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,i64>(1)?,r.get::<_,i64>(2)?,r.get::<_,Option<i64>>(3)?,r.get::<_,i64>(4)?,r.get::<_,i64>(5)?,r.get::<_,Option<i64>>(6)?,r.get::<_,Option<rusqlite::types::Value>>(7)?,r.get::<_,Option<Vec<u8>>>(8)?,r.get::<_,Option<Vec<u8>>>(9)?))).map_err(err)?;
        let bytes = self.read_content(row.8, row.9)?;
        let mut v = self.expand(&bytes)?;
        for (key, val) in [
            ("seq", json!(row.0)),
            ("ts", json!(self.timestamp_text(row.1, row.2)?)),
            ("operation", json!(self.text("operations", row.4)?)),
            ("event", json!(self.text("kinds", row.5)?)),
        ] {
            if !v.as_object().unwrap().contains_key(key) {
                v[key] = val;
            }
        }
        if !v.as_object().unwrap().contains_key("element_id")
            && let Some(element) = row.3
        {
            v["element_id"] = self.text("elements", element)?.into();
        }
        if !v.as_object().unwrap().contains_key("host")
            && let Some(h) = row.6
        {
            v["host"] = self.text("hosts", h)?.into();
        }
        if !v.as_object().unwrap().contains_key("run_id")
            && let Some(r) = row.7
        {
            v["run_id"] = self.run_text(r)?.into();
        }
        Ok(v)
    }
}
