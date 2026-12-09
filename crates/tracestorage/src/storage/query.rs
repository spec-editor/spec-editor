//! First-class indexed queries. Decoding is bounded by the requested page.
use super::*;
use rusqlite::types::Value as Sql;
#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(default)]
pub struct RuntimeQuery {
    pub elements: Vec<String>,
    pub subtree: Option<String>,
    pub host: Option<String>,
    pub run_id: Option<String>,
    pub kind: Option<String>,
    pub level: Option<String>,
    pub from_ms: Option<i64>,
    pub to_ms: Option<i64>,
    pub before_id: Option<i64>,
    pub trace_id: Option<String>,
    pub limit: usize,
}
impl Store {
    pub fn descendants(&self, element: &str) -> Result<Vec<String>> {
        self.conn.prepare_cached("WITH RECURSIVE nodes(id) AS (SELECT id FROM elements WHERE name=? UNION SELECT h.child FROM hierarchy h JOIN nodes n ON h.parent=n.id) SELECT e.name FROM elements e JOIN nodes n ON e.id=n.id ORDER BY e.name").map_err(err)?.query_map([element],|r|r.get(0)).map_err(err)?.collect::<rusqlite::Result<_>>().map_err(err)
    }
    pub fn runtime_query(&mut self, q: &RuntimeQuery) -> Result<Value> {
        let limit = if q.limit == 0 { 100 } else { q.limit };
        if limit > 2048 {
            return Err("runtime pages require 1..2048 rows".into());
        }
        let mut clauses = Vec::new();
        let mut args: Vec<Sql> = Vec::new();
        let elements = if let Some(e) = &q.subtree {
            self.descendants(e)?
        } else {
            q.elements.clone()
        };
        if !elements.is_empty() || q.subtree.is_some() {
            clauses.push(format!(
                "element IN (SELECT id FROM elements WHERE name IN ({}))",
                vec!["?"; elements.len()].join(",")
            ));
            args.extend(elements.into_iter().map(Into::into));
        }
        for (key, table, s) in [
            ("host", "hosts", q.host.as_deref()),
            ("run_id", "runs", q.run_id.as_deref()),
            ("kind", "kinds", q.kind.as_deref()),
        ] {
            if let Some(v) = s {
                if table == "runs" {
                    self.run_filter(key, v, &mut clauses, &mut args);
                } else {
                    clauses.push(format!("{key}=(SELECT id FROM {table} WHERE name=?)"));
                    args.push(v.to_owned().into());
                }
            }
        }
        for (expr, n) in [
            ("level<=", q.level.as_deref().map(level)),
            ("ts_ms>=", q.from_ms),
            ("ts_ms<=", q.to_ms),
            ("id<", q.before_id),
        ] {
            if let Some(n) = n {
                clauses.push(format!("{expr}?"));
                args.push(n.into());
            }
        }
        if let Some(t) = &q.trace_id {
            let b = codec::unhex(t)
                .filter(|b| b.len() == 16)
                .ok_or("trace_id must contain 32 hex digits")?;
            clauses.push("trace_id=?".into());
            args.push(b.into());
        }
        args.push((limit as i64).into());
        let w = if clauses.is_empty() {
            "1".into()
        } else {
            clauses.join(" AND ")
        };
        let ids = self
            .conn
            .prepare_cached(&format!(
                "SELECT id,stream FROM events WHERE {w} ORDER BY id DESC LIMIT ?"
            ))
            .map_err(err)?
            .query_map(rusqlite::params_from_iter(args), |r| {
                Ok((r.get::<_, i64>(0)?, r.get::<_, i64>(1)?))
            })
            .map_err(err)?
            .collect::<rusqlite::Result<Vec<_>>>()
            .map_err(err)?;
        let next = ids.last().map(|v| v.0);
        let mut events = Vec::new();
        for (id, s) in ids.into_iter().rev() {
            events.push(json!({"id":id,"stream":s,"record":if s==0{self.journal_event(id)?}else{self.operation_event(id)?}}));
        }
        Ok(json!({"events":events,"next_before_id":next}))
    }
    pub fn trace(&mut self, trace_id: &str) -> Result<Value> {
        let trace = codec::unhex(trace_id)
            .filter(|b| b.len() == 16)
            .ok_or("trace_id must contain 32 hex digits")?;
        let rows=self.conn.prepare_cached("SELECT id,stream,span_id,parent_span,ts_ms FROM events WHERE trace_id=? ORDER BY ts_ms,id").map_err(err)?.query_map([trace],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,i64>(1)?,r.get::<_,Option<Vec<u8>>>(2)?,r.get::<_,Option<Vec<u8>>>(3)?,r.get::<_,i64>(4)?))).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
        let mut spans = std::collections::BTreeMap::<String, Value>::new();
        let mut unspanned = Vec::new();
        for (id, stream, span, parent, ts) in rows {
            let event = json!({"id":id,"stream":stream,"record":if stream==0{self.journal_event(id)?}else{self.operation_event(id)?}});
            if let Some(span) = span {
                let key = codec::hex(&span);
                let row=spans.entry(key.clone()).or_insert_with(||json!({"span_id":key,"parent_span_id":parent.map(|p|codec::hex(&p)),"first_ms":ts,"events":[],"children":[]}));
                row["events"].as_array_mut().unwrap().push(event);
            } else {
                unspanned.push(event)
            }
        }
        let parents: Vec<_> = spans
            .iter()
            .map(|(k, v)| (k.clone(), v["parent_span_id"].as_str().map(str::to_owned)))
            .collect();
        let mut roots = Vec::new();
        for (key, parent) in parents {
            if let Some(p) = parent.filter(|p| p != &key && spans.contains_key(p)) {
                spans.get_mut(&p).unwrap()["children"]
                    .as_array_mut()
                    .unwrap()
                    .push(json!(key));
            } else {
                roots.push(key)
            }
        }
        Ok(json!({"trace_id":trace_id,"roots":roots,"spans":spans,"unspanned":unspanned}))
    }
    pub fn search(&mut self, query: &str, k: usize) -> Result<Vec<Value>> {
        if k > 2048 {
            return Err("search limit exceeds 2048".into());
        }
        let tokens: Vec<_> = query
            .replace('"', " ")
            .split_whitespace()
            .map(|s| format!("\"{s}\""))
            .collect();
        let history = self.has_search_history()?;
        let ids = if history && tokens.is_empty() {
            self.conn.prepare_cached("SELECT f.rowid FROM domain_fts f LEFT JOIN events e ON e.id=f.rowid LEFT JOIN legacy_search_records h ON h.seq=-f.rowid WHERE e.stream=0 OR h.seq IS NOT NULL ORDER BY COALESCE(e.seq,h.seq) DESC LIMIT ?").map_err(err)?.query_map([k as i64],|r|r.get::<_,i64>(0)).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?
        } else if history {
            self.conn.prepare_cached("SELECT domain_fts.rowid FROM domain_fts LEFT JOIN events e ON e.id=domain_fts.rowid LEFT JOIN legacy_search_records h ON h.seq=-domain_fts.rowid WHERE domain_fts MATCH ? AND (e.stream=0 OR h.seq IS NOT NULL) ORDER BY bm25(domain_fts),COALESCE(e.seq,h.seq) DESC LIMIT ?").map_err(err)?.query_map(params![tokens.join(" "),k as i64],|r|r.get::<_,i64>(0)).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?
        } else if tokens.is_empty() {
            self.conn.prepare_cached("SELECT f.rowid FROM domain_fts f JOIN events e ON e.id=f.rowid WHERE e.stream=0 ORDER BY e.seq DESC LIMIT ?").map_err(err)?.query_map([k as i64],|r|r.get::<_,i64>(0)).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?
        } else {
            self.conn.prepare_cached("SELECT domain_fts.rowid FROM domain_fts JOIN events e ON e.id=domain_fts.rowid WHERE domain_fts MATCH ? AND e.stream=0 ORDER BY bm25(domain_fts),e.seq DESC LIMIT ?").map_err(err)?.query_map(params![tokens.join(" "),k as i64],|r|r.get::<_,i64>(0)).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?
        };
        ids.into_iter()
            .map(|id| {
                if id < 0 {
                    self.legacy_search_event(-id)
                } else {
                    self.journal_event(id)
                }
            })
            .collect()
    }
    pub fn subject_sequences(&self, elements: &[String]) -> Result<Vec<i64>> {
        if elements.is_empty() {
            return Ok(Vec::new());
        }
        let names = vec!["?"; elements.len()].join(",");
        let selected = format!("WITH wanted AS (SELECT id FROM elements WHERE name IN ({names}))");
        let sql = if self.has_search_history()? {
            format!(
                "{selected} SELECT e.seq FROM subjects s JOIN events e ON e.id=s.event WHERE e.stream=0 AND s.element IN wanted UNION SELECT seq FROM legacy_search_subjects WHERE element IN wanted ORDER BY 1"
            )
        } else {
            format!(
                "{selected} SELECT DISTINCT e.seq FROM subjects s JOIN events e ON e.id=s.event WHERE e.stream=0 AND s.element IN wanted ORDER BY e.seq"
            )
        };
        self.conn
            .prepare_cached(&sql)
            .map_err(err)?
            .query_map(rusqlite::params_from_iter(elements), |r| r.get(0))
            .map_err(err)?
            .collect::<rusqlite::Result<_>>()
            .map_err(err)
    }
}
