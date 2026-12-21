//! Transactional normalization. Caller owns the immediate transaction.
use super::*;
use rusqlite::types::Value as Sql;
pub(super) type Header = (
    i64,
    i64,
    i64,
    Option<Sql>,
    Option<Sql>,
    Option<i64>,
    Option<i64>,
    Option<i64>,
    Option<i64>,
    i64,
    i64,
);
pub(super) type HeaderPayload = (Header, PayloadRow);
type PayloadRow = (i64, Option<Vec<u8>>, Option<Vec<u8>>, Vec<u8>);
pub(super) const HEADER_KEYS: [&str; 9] = [
    "seq",
    "ts",
    "kind",
    "run_id",
    "parent_run_id",
    "agent",
    "elements",
    "env",
    "payload",
];
#[derive(Clone, Copy)]
pub(crate) enum Type {
    Text(&'static str),
    Integer,
    Float,
    Hash,
    Version,
}
pub(crate) fn spec(f: Family) -> (&'static str, &'static [(&'static str, &'static str, Type)]) {
    use Type::*;
    match f {
        Family::Element => (
            "element_changes",
            &[
                ("element_id", "element", Text("elements")),
                ("before_hash", "before_version", Version),
                ("after_hash", "after_version", Version),
            ],
        ),
        Family::Task => (
            "task_events",
            &[
                ("task_id", "task", Text("strings")),
                ("plan_id", "plan", Text("strings")),
                ("role", "role", Text("strings")),
                ("attempt", "attempt", Integer),
            ],
        ),
        Family::Run => (
            "run_events",
            &[
                ("run_id", "run_id", Text("runs")),
                ("parent_run_id", "parent", Text("runs")),
            ],
        ),
        Family::Llm => (
            "llm_calls",
            &[
                ("run_id", "run_id", Text("runs")),
                ("agent", "agent", Text("agents")),
                ("account", "account", Text("accounts")),
                ("prompt_tokens", "prompt_tokens", Integer),
                ("completion_tokens", "completion_tokens", Integer),
                ("cost_usd", "cost", Float),
            ],
        ),
        Family::Code => (
            "code_changes",
            &[
                ("commit", "commit_hash", Hash),
                ("blob", "blob_hash", Hash),
                ("path", "path", Text("strings")),
            ],
        ),
        Family::Plan => (
            "plan_events",
            &[
                ("plan_id", "plan", Text("strings")),
                ("revision", "revision", Integer),
            ],
        ),
        Family::Gate => (
            "gate_events",
            &[
                ("request_id", "request", Text("strings")),
                ("gate", "gate", Text("strings")),
            ],
        ),
        Family::Heartbeat => ("heartbeat_events", &[("role", "role", Text("strings"))]),
        Family::Permit => ("permit_events", &[("role", "role", Text("strings"))]),
        Family::Tool => ("tool_calls", &[("tool", "tool", Text("strings"))]),
        _ => ("", &[]),
    }
}
impl Store {
    pub fn validate_journal(v: &Value) -> Result<()> {
        let kind = v
            .get("kind")
            .and_then(Value::as_str)
            .ok_or("event kind is required")?;
        static KIND: std::sync::OnceLock<regex::Regex> = std::sync::OnceLock::new();
        if !KIND
            .get_or_init(|| regex::Regex::new(r"^[a-z][a-z0-9_-]*/[a-z][a-z0-9_-]*$").unwrap())
            .is_match(kind)
        {
            return Err("Invalid event kind: expected namespace/name".into());
        }
        if !v.get("payload").is_some_and(Value::is_object) {
            return Err("payload must be a JSON object".into());
        }
        Ok(())
    }
    pub(crate) fn typed_write(
        &mut self,
        id: i64,
        f: Family,
        p: &mut Value,
        owner: Option<i64>,
    ) -> Result<()> {
        if f == Family::Sweep {
            if let Some(Value::Object(rules)) = p.get("rules").cloned() {
                self.conn
                    .cached_execute("INSERT INTO sweep_meta VALUES(?)", [id])
                    .map_err(err)?;
                for (ordinal, (name, stats)) in rules.into_iter().enumerate() {
                    let rule = self.intern("strings", &name)?;
                    let wall = stats["time_s"].as_f64().map(|v| (v * 1e9) as i64);
                    let cpu = stats["cpu_s"].as_f64().map(|v| (v * 1e9) as i64);
                    let data = self.compact(&stats)?;
                    self.conn
                        .cached_execute(
                            "INSERT INTO sweep_profiles VALUES(?,?,?,?,?,?)",
                            params![id, ordinal as i64, rule, wall, cpu, data],
                        )
                        .map_err(err)?;
                }
                p.as_object_mut().unwrap().remove("rules");
            }
            return Ok(());
        }
        let (table, fields) = spec(f);
        if table.is_empty() {
            return Ok(());
        }
        let version_element = p
            .get("element_id")
            .and_then(Value::as_str)
            .map(|s| self.intern("elements", s))
            .transpose()?
            .or(owner);
        let mut present = 0u64;
        let mut null = 0u64;
        let mut raw = if p.is_object() { 1u64 << 63 } else { 0 };
        let mut values = vec![Sql::Integer(id)];
        let mut cols = vec!["event"];
        for (n, (key, col, ty)) in fields.iter().enumerate() {
            cols.push(col);
            let mut out = Sql::Null;
            if let Some(v) = p.get(*key) {
                let converted = if v.is_null() {
                    Some(Sql::Null)
                } else {
                    match ty {
                        Type::Text(t) => {
                            if let Some(s) = v.as_str() {
                                Some(if *t == "runs" {
                                    self.run_value(s)?
                                } else {
                                    Sql::Integer(self.intern(t, s)?)
                                })
                            } else {
                                None
                            }
                        }
                        Type::Integer => v.as_i64().map(Sql::Integer),
                        Type::Float => v.as_f64().filter(|v| v.is_finite()).and_then(|n| {
                            if v.as_number().is_some_and(|n| n.is_f64()) && json!(n) == *v {
                                Some(Sql::Real(n))
                            } else {
                                None
                            }
                        }),
                        Type::Hash => v
                            .as_str()
                            .filter(|s| {
                                (s.len() == 40 || s.len() == 64)
                                    && s.bytes()
                                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                            })
                            .and_then(codec::unhex)
                            .map(Sql::Blob),
                        Type::Version => {
                            if let Some(hash) = v
                                .as_str()
                                .filter(|s| {
                                    s.len() == 64
                                        && s.bytes().all(|b| {
                                            b.is_ascii_digit() || (b'a'..=b'f').contains(&b)
                                        })
                                })
                                .and_then(codec::unhex)
                            {
                                let element = version_element;
                                self.conn.cached_execute("INSERT OR IGNORE INTO element_versions(element,hash) VALUES(?,?)",params![element,hash]).map_err(err)?;
                                Some(Sql::Integer(self.conn.cached_query_row("SELECT id FROM element_versions WHERE element IS ? AND hash=?",params![element,hash],|r|r.get(0)).map_err(err)?))
                            } else {
                                None
                            }
                        }
                    }
                };
                if let Some(value) = converted {
                    present |= 1 << n;
                    if v.is_null() {
                        null |= 1 << n
                    }
                    out = value;
                } else {
                    raw |= 1 << n;
                }
            }
            values.push(out);
        }
        for (n, (key, _, _)) in fields.iter().enumerate() {
            if present & (1 << n) != 0 {
                p.as_object_mut().unwrap().remove(*key);
            }
        }
        let manifest = [present.to_le_bytes(), null.to_le_bytes(), raw.to_le_bytes()].concat();
        cols.push("fields");
        values.push(Sql::Blob(manifest));
        let placeholders = vec!["?"; values.len()].join(",");
        self.conn
            .cached_execute(
                &format!(
                    "INSERT INTO {table}({}) VALUES({placeholders})",
                    cols.join(",")
                ),
                rusqlite::params_from_iter(values),
            )
            .map_err(err)?;
        Ok(())
    }
    pub(crate) fn typed_read(
        &mut self,
        id: i64,
        f: Family,
        p: &mut Value,
        mask: Option<&crate::fields::Fields>,
    ) -> Result<()> {
        if f == Family::Sweep {
            if mask.is_some_and(|m| m.child("rules").is_none()) {
                return Ok(());
            }
            let exists: bool = self
                .conn
                .cached_query_row(
                    "SELECT EXISTS(SELECT 1 FROM sweep_meta WHERE event=?)",
                    [id],
                    |r| r.get(0),
                )
                .map_err(err)?;
            if exists {
                let rows = self
                    .conn
                    .prepare_cached(
                        "SELECT rule,fields FROM sweep_profiles WHERE event=? ORDER BY ordinal",
                    )
                    .map_err(err)?
                    .query_map([id], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, Vec<u8>>(1)?)))
                    .map_err(err)?
                    .collect::<rusqlite::Result<Vec<_>>>()
                    .map_err(err)?;
                let mut rules = serde_json::Map::new();
                for (name, data) in rows {
                    rules.insert(self.text("strings", name)?, self.expand(&data)?);
                }
                p["rules"] = Value::Object(rules);
            }
            return Ok(());
        }
        let (table, fields) = spec(f);
        if table.is_empty() {
            return Ok(());
        }
        if mask.is_some_and(|m| fields.iter().all(|(key, _, _)| m.child(key).is_none())) {
            return Ok(());
        }
        let row = if let Some(row) = self.read_page.as_mut().and_then(|p| p.typed.remove(&id)) {
            row
        } else {
            let cols = fields
                .iter()
                .map(|(_, c, _)| *c)
                .collect::<Vec<_>>()
                .join(",");
            self.conn
                .cached_query_row(
                    &format!("SELECT fields,{cols} FROM {table} WHERE event=?"),
                    [id],
                    |r| {
                        Ok((
                            r.get::<_, Vec<u8>>(0)?,
                            (0..fields.len())
                                .map(|n| r.get::<_, Sql>(n + 1))
                                .collect::<rusqlite::Result<Vec<_>>>()?,
                        ))
                    },
                )
                .map_err(err)?
        };
        let present = u64::from_le_bytes(row.0[..8].try_into().map_err(err)?);
        let null = u64::from_le_bytes(row.0[8..16].try_into().map_err(err)?);
        for (n, ((key, _, ty), v)) in fields.iter().zip(row.1).enumerate() {
            if mask.is_some_and(|m| m.child(key).is_none()) {
                continue;
            }
            if present & (1 << n) == 0 {
                continue;
            }
            let value = if null & (1 << n) != 0 {
                Value::Null
            } else {
                match (ty, v) {
                    (Type::Text("runs"), Sql::Blob(b)) => identifiers::decode(&b)?.into(),
                    (Type::Text(t), Sql::Integer(id)) => self.text(t, id)?.into(),
                    (Type::Integer, Sql::Integer(n)) => n.into(),
                    (Type::Float, Sql::Real(n)) => json!(n),
                    (Type::Hash, Sql::Blob(b)) => codec::hex(&b).into(),
                    (Type::Version, Sql::Integer(id)) => {
                        let b: Vec<u8> = if let Some(hash) = self
                            .read_page
                            .as_ref()
                            .and_then(|p| p.hashes.get(&id))
                            .cloned()
                        {
                            hash
                        } else {
                            self.conn
                                .cached_query_row(
                                    "SELECT hash FROM element_versions WHERE id=?",
                                    [id],
                                    |r| r.get(0),
                                )
                                .map_err(err)?
                        };
                        codec::hex(&b).into()
                    }
                    _ => return Err("Invalid typed event column".into()),
                }
            };
            p.as_object_mut()
                .ok_or("Invalid payload object")?
                .insert((*key).into(), value);
        }
        Ok(())
    }
    pub fn import_journal(
        &mut self,
        v: Value,
        origin: &str,
        archived: bool,
        owner: &str,
    ) -> Result<i64> {
        self.import_journal_owner(v, origin, archived, Some(owner))
    }
    pub fn import_journal_owner(
        &mut self,
        mut v: Value,
        origin: &str,
        archived: bool,
        owner: Option<&str>,
    ) -> Result<i64> {
        self.sanitize(&mut v);
        let seq = v["seq"].as_i64().ok_or("invalid sequence")?;
        let source = self.intern("sources", origin)?;
        if let Some(id) = self
            .conn
            .cached_query_row(
                "SELECT event FROM legacy_rows WHERE origin=? AND stream=0 AND seq=?",
                params![source, seq],
                |r| r.get(0),
            )
            .optional()
            .map_err(err)?
        {
            return Ok(id);
        }
        if let Some(id) = self
            .conn
            .cached_query_row(
                "SELECT id FROM events WHERE stream=0 AND seq=?",
                [seq],
                |r| r.get::<_, i64>(0),
            )
            .optional()
            .map_err(err)?
        {
            if self.journal_event(id)? != v {
                return Err(format!("Conflicting legacy journal sequence {seq}"));
            }
            self.conn
                .cached_execute(
                    "INSERT INTO legacy_rows VALUES(?,0,?,?)",
                    params![source, seq, id],
                )
                .map_err(err)?;
            return Ok(id);
        }
        let ts = v["ts"].as_str().ok_or("invalid timestamp")?.to_owned();
        let kind = v["kind"].as_str().ok_or("invalid kind")?.to_owned();
        let (kind_id, family) = self.classify(&kind)?;
        let element = owner.map(|s| self.intern("elements", s)).transpose()?;
        let host_name = v["observation"]["host"]
            .as_str()
            .or_else(|| v["payload"]["host"].as_str())
            .unwrap_or("HOST-legacy")
            .to_owned();
        let host = self.intern("hosts", &host_name)?;
        let operation_name = v["observation"]["operation"]
            .as_str()
            .or_else(|| v["payload"]["operation"].as_str())
            .unwrap_or_else(|| kind.rsplit('/').next().unwrap_or(&kind))
            .to_owned();
        let operation = self.intern("operations", &operation_name)?;
        let mut ids = vec![];
        for (k, t) in [
            ("run_id", "runs"),
            ("parent_run_id", "runs"),
            ("agent", "agents"),
            ("env", "envs"),
        ] {
            ids.push(
                v.get(k)
                    .and_then(Value::as_str)
                    .map(|s| {
                        if t == "runs" {
                            self.run_value(s)
                        } else {
                            self.intern(t, s).map(Sql::Integer)
                        }
                    })
                    .transpose()?,
            );
        }
        if let Some(Sql::Integer(run)) = &ids[0]
            && let Some(Sql::Integer(parent)) = &ids[1]
        {
            self.conn
                .cached_execute(
                    "UPDATE runs SET parent_id=? WHERE id=? AND parent_id IS NULL",
                    params![parent, run],
                )
                .map_err(err)?;
        }
        let mut payload = v.get("payload").cloned().unwrap_or(json!({}));
        let mut envelope = 0i64;
        for (n, k) in HEADER_KEYS.iter().enumerate() {
            if v.get(*k).is_some() {
                envelope |= 1 << n;
            }
        }
        let mut constants = vec![];
        for (n, (key, table)) in [("project", "projects"), ("copy", "copies")]
            .into_iter()
            .enumerate()
        {
            let value = payload.get(key).cloned();
            let id = if let Some(Value::String(s)) = &value {
                Some(self.intern(table, s)?)
            } else {
                None
            };
            if value.as_ref().is_some_and(|v| v.is_string() || v.is_null()) {
                envelope |= 1 << (9 + n * 2);
                if id.is_none() {
                    envelope |= 1 << (10 + n * 2)
                }
                payload.as_object_mut().unwrap().remove(key);
            }
            constants.push(id);
        }
        let actor = v
            .get("actor_user")
            .or_else(|| v["payload"].get("actor_user"))
            .or_else(|| v["observation"].get("actor_user"))
            .and_then(Value::as_str)
            .map(|s| self.intern("accounts", s))
            .transpose()?;
        let ts_id = self.timestamp(&ts)?;
        if time::shape(&ts)
            .is_none_or(|(_, id)| Some(id) != time::shape("2026-01-01T00:00:00.000Z").map(|v| v.1))
        {
            self.conn
                .cached_execute(
                    "INSERT OR REPLACE INTO store_meta VALUES('journal_noncanonical','1')",
                    [],
                )
                .map_err(err)?;
        }
        let last_id: i64 = self
            .conn
            .cached_query_row("SELECT COALESCE(MAX(id),0) FROM events", [], |r| r.get(0))
            .map_err(err)?;
        let allocated_id = self.allocate("events", last_id)?;
        self.conn.cached_execute("INSERT INTO events(id,seq,stream,origin,ts_ms,ts_id,kind,host,element,operation,run_id,parent_run,agent,env,copy,project,actor_user,level,delivery,archived,envelope) VALUES(?,?,0,?,?,?,?,?,?,?,?,?,?,?,?,?,?,2,?,?,?)",params![allocated_id,seq,source,epoch(&ts),ts_id,kind_id,host,element,operation,ids[0],ids[1],ids[2],ids[3],constants[1],constants[0],actor,i64::from(family.class==Class::Domain || v["observation"]["delivery"]==true),i64::from(archived),envelope]).map_err(err)?;
        let id = self.conn.last_insert_rowid();
        if let Some(subjects) = v["elements"].as_array() {
            for (ordinal, s) in subjects.iter().enumerate() {
                let e = self.intern("elements", s.as_str().ok_or("Invalid subject")?)?;
                self.conn
                    .cached_execute(
                        "INSERT INTO subjects VALUES(?,?,?)",
                        params![id, ordinal as i64, e],
                    )
                    .map_err(err)?;
            }
        }
        self.typed_write(id, family.family, &mut payload, element)?;
        if family.family == Family::Element {
            self.promote_version_fields(id, &mut payload)?;
        }
        let compact = self.compact(&payload)?;
        let (inline, blob) = self.store_content(compact)?;
        let mut extra = v.clone();
        if let Some(o) = extra.as_object_mut() {
            for key in HEADER_KEYS {
                o.remove(key);
            }
        }
        let extra = self.compact(&extra)?;
        self.conn
            .cached_execute(
                "INSERT INTO payloads VALUES(?,?,?,?,?)",
                params![id, family.family as i64, inline, blob, extra],
            )
            .map_err(err)?;
        self.conn
            .cached_execute(
                "INSERT INTO legacy_rows VALUES(?,0,?,?)",
                params![source, seq, id],
            )
            .map_err(err)?;
        let ob = &v["observation"];
        let severity = level(ob["level"].as_str().unwrap_or("info"));
        let duration = ob["duration_ms"].as_f64().map(|v| (v * 1e6) as i64);
        let trace = ob["trace_id"].as_str().and_then(codec::unhex);
        let span = ob["span_id"].as_str().and_then(codec::unhex);
        let parent = ob["parent_span"]
            .as_str()
            .or_else(|| ob["parent_span_id"].as_str())
            .and_then(codec::unhex);
        let outcome = ob["outcome"]
            .as_str()
            .map(|s| self.intern("strings", s))
            .transpose()?;
        self.conn.cached_execute("UPDATE events SET level=?,duration_ns=?,trace_id=?,span_id=?,parent_span=?,outcome=? WHERE id=?",params![severity,duration,trace,span,parent,outcome,id]).map_err(err)?;
        if v["observation"].is_object() {
            self.runtime_view(id, None, &v["observation"])?;
        }
        self.aggregate(
            id,
            element.unwrap_or(0),
            host,
            epoch(&ts),
            severity,
            i64::from(severity == 0 || ob["outcome"] == "error"),
            duration.unwrap_or(0),
        )?;
        if family.class == Class::Domain {
            let subjects = v["elements"]
                .as_array()
                .map(|a| {
                    a.iter()
                        .filter_map(Value::as_str)
                        .collect::<Vec<_>>()
                        .join(",")
                })
                .unwrap_or_default();
            self.conn.cached_execute("INSERT INTO domain_fts(rowid,kind,agent,elements,payload_text) VALUES(?,?,?,?,?)",params![id,kind,v["agent"].as_str().unwrap_or(""),subjects,serde_json::to_string(&v["payload"]).map_err(err)?]).map_err(err)?;
        }
        Ok(id)
    }
    pub fn journal_event(&mut self, id: i64) -> Result<Value> {
        self.journal_selected(id, None)
    }
    #[cfg(test)]
    pub(crate) fn journal_fields(
        &mut self,
        id: i64,
        mask: &crate::fields::Fields,
    ) -> Result<Value> {
        self.journal_selected(id, Some(mask))
    }
    pub(super) fn journal_selected(
        &mut self,
        id: i64,
        mask: Option<&crate::fields::Fields>,
    ) -> Result<Value> {
        let cached = self.read_page.as_mut().and_then(|p| p.rows.remove(&id));
        let (row, payload) = if let Some(row) = cached {
            row
        } else {
            self.conn
                .cached_query_row(
                    &format!(
                        "SELECT {} FROM events e JOIN payloads p ON p.event=e.id WHERE e.id=?",
                        super::batch::COLUMNS
                    ),
                    [id],
                    |r| super::batch::parts(r, 0),
                )
                .map_err(err)?
        };
        let (family, inline, blob, extra) = payload;
        let payload_mask = mask.and_then(|m| m.child("payload"));
        let payload_needed = mask.is_none() || payload_mask.is_some();
        let covered = payload_mask.is_some_and(|mask| {
            self.read_page
                .as_ref()
                .is_some_and(|page| page.covers(id, family, row.9, mask))
        });
        let residual_needed = payload_needed && !covered;
        let bytes = if !residual_needed {
            Vec::new()
        } else if let Some(v) = inline {
            v
        } else {
            std::fs::read(
                resolve_native_runtime_dir(&self.root)
                    .join("tracestorage/blobs")
                    .join(codec::hex(blob.as_ref().ok_or("Missing payload")?)),
            )
            .map_err(err)?
        };
        if residual_needed
            && let Some(hash) = blob.as_ref()
            && Sha256::digest(&bytes).as_slice() != hash.as_slice()
        {
            return Err("content blob checksum mismatch".into());
        }
        let mut p = if !residual_needed {
            json!({})
        } else if let Some(mapped) = self.read_page.as_ref().and_then(|p| p.payload_mask.clone()) {
            let raw = self.decompress_bytes(&bytes)?;
            codec::selected::decode(&raw, &mapped, &mut |id| self.text("strings", id))?
        } else if let Some(mask) = payload_mask {
            self.expand_selected(&bytes, mask)?
        } else {
            self.expand(&bytes)?
        };
        if payload_needed {
            self.typed_read(id, Family::from_id(family), &mut p, payload_mask)?;
        }
        if payload_needed
            && Family::from_id(family) == Family::Element
            && payload_mask.is_none_or(|m| {
                ["aspect", "element_type", "status"]
                    .iter()
                    .any(|key| m.child(key).is_some())
            })
        {
            self.expand_version_fields(id, &mut p)?;
        }
        for (n, (key, table, value)) in [("project", "projects", row.7), ("copy", "copies", row.8)]
            .into_iter()
            .enumerate()
        {
            if !payload_needed || payload_mask.is_some_and(|m| m.child(key).is_none()) {
                continue;
            }
            if row.9 & (1 << (9 + n * 2)) != 0 {
                let v = value
                    .map(|id| self.text(table, id))
                    .transpose()?
                    .map(Value::String)
                    .unwrap_or(Value::Null);
                p.as_object_mut()
                    .ok_or("Invalid payload")?
                    .insert(key.into(), v);
            }
        }
        let mut v =
            if mask.is_some_and(|m| !m.whole() && m.keys().all(|key| HEADER_KEYS.contains(&key))) {
                json!({})
            } else if let Some(mask) = mask {
                self.expand_selected(&extra, mask)?
            } else {
                self.expand(&extra)?
            };
        let elements = if mask.is_none_or(|m| m.child("elements").is_some()) {
            if let Some(subjects) = self.read_page.as_mut().and_then(|p| p.subjects.as_mut()) {
                subjects.remove(&id).unwrap_or_default()
            } else {
                let mut subjects=self.conn.prepare_cached("SELECT e.name FROM subjects s JOIN elements e ON e.id=s.element WHERE s.event=? ORDER BY s.ordinal").map_err(err)?;
                subjects
                    .query_map([id], |r| r.get::<_, String>(0))
                    .map_err(err)?
                    .collect::<rusqlite::Result<Vec<_>>>()
                    .map_err(err)?
            }
        } else {
            Vec::<String>::new()
        };
        for (n, key) in HEADER_KEYS.iter().enumerate() {
            if row.9 & (1 << n) == 0 || mask.is_some_and(|m| m.child(key).is_none()) {
                continue;
            }
            let value = match *key {
                "seq" => json!(row.0),
                "ts" => json!(self.timestamp_text(row.10, row.1)?),
                "kind" => {
                    let cached = self
                        .read_page
                        .as_ref()
                        .and_then(|page| page.kind_names.get(&row.2))
                        .cloned();
                    json!(match cached {
                        Some(value) => value,
                        None => self.text("kinds", row.2)?,
                    })
                }
                "elements" => json!(elements),
                "payload" => std::mem::take(&mut p),
                "run_id" | "parent_run_id" => {
                    let id = if *key == "run_id" {
                        row.3.clone()
                    } else {
                        row.4.clone()
                    };
                    id.map(|id| self.run_text(id))
                        .transpose()?
                        .map(Value::String)
                        .unwrap_or(Value::Null)
                }
                key => {
                    let (id, table) = match key {
                        "agent" => (row.5, "agents"),
                        "env" => (row.6, "envs"),
                        _ => unreachable!(),
                    };
                    id.map(|id| self.text(table, id))
                        .transpose()?
                        .map(Value::String)
                        .unwrap_or(Value::Null)
                }
            };
            v.as_object_mut()
                .ok_or("Invalid envelope")?
                .insert((*key).into(), value);
        }
        Ok(v)
    }
}
