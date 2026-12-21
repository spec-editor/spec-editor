//! Project promoted columns directly; exceptional rows use the ordinary
//! selective decoder. No projected rows survive the requested page.
use super::*;
use rusqlite::types::Value as Sql;
impl Store {
    pub(super) fn column_projection(
        &mut self,
        ids: &[i64],
        mask: &crate::fields::Fields,
    ) -> Result<Option<Vec<Value>>> {
        if ids.is_empty() {
            return Ok(Some(vec![]));
        }
        if ids.len() > 8192
            || mask.whole()
            || mask.keys().any(|k| {
                ![
                    "seq",
                    "ts",
                    "kind",
                    "payload",
                    "agent",
                    "run_id",
                    "parent_run_id",
                    "env",
                ]
                .contains(&k)
            })
        {
            return Ok(None);
        }
        let Some(payload) = mask.child("payload").filter(|m| !m.whole()) else {
            return Ok(None);
        };
        let matches = |family| {
            payload
                .keys()
                .filter(|key| write::spec(family).1.iter().any(|(name, _, _)| name == key))
                .count()
        };
        let family = if matches(Family::Llm) > matches(Family::Task) {
            Family::Llm
        } else {
            Family::Task
        };
        if matches(family) == 0 {
            return Ok(None);
        }
        let (table, spec) = write::spec(family);
        let raw_fields = payload
            .keys()
            .any(|key| !spec.iter().any(|(name, _, _)| *name == key));
        let mut selected = Vec::new();
        for key in payload.keys() {
            let Some((n, (_, column, ty))) = spec.iter().enumerate().find(|(_, v)| v.0 == key)
            else {
                continue;
            };
            if !payload.child(key).is_some_and(|m| m.whole()) {
                return Ok(None);
            }
            selected.push((key, n, *column, *ty));
        }
        if ids.iter().collect::<std::collections::HashSet<_>>().len() != ids.len() {
            return Ok(None);
        }
        let mut columns = vec![
            "e.id".to_owned(),
            "e.envelope".into(),
            "k.family".into(),
            "t.fields".into(),
        ];
        let mut joins = String::new();
        let mut headers = Vec::new();
        for (name, bit, expression) in [
            ("seq", 0, "e.seq"),
            ("kind", 2, "k.name"),
            ("ts", 1, "trace_ts(e.ts_ms,e.ts_id,stamp.exact)"),
            ("agent", 5, "root_agent.name"),
            (
                "run_id",
                3,
                "COALESCE(trace_inline_id(e.run_id),root_run.name)",
            ),
            (
                "parent_run_id",
                4,
                "COALESCE(trace_inline_id(e.parent_run),root_parent.name)",
            ),
            ("env", 7, "root_env.name"),
        ] {
            if mask.child(name).is_some() {
                headers.push((name, bit, columns.len()));
                columns.push(expression.into());
                joins.push_str(match name {
                    "ts" => " LEFT JOIN timestamps stamp ON stamp.id=e.ts_id",
                    "agent" => " LEFT JOIN agents root_agent ON root_agent.id=e.agent",
                    "run_id" => " LEFT JOIN runs root_run ON root_run.id=e.run_id",
                    "parent_run_id" => " LEFT JOIN runs root_parent ON root_parent.id=e.parent_run",
                    "env" => " LEFT JOIN envs root_env ON root_env.id=e.env",
                    _ => "",
                });
            }
        }
        let payload_start = columns.len();
        for (_, n, column, ty) in &selected {
            match ty {
                write::Type::Text(table) => {
                    let col = match *table {
                        "strings" => "value",
                        "accounts" => "alias",
                        _ => "name",
                    };
                    joins.push_str(&format!(" LEFT JOIN {table} d{n} ON d{n}.id=t.{column}"));
                    if *table == "runs" {
                        columns.push(format!("COALESCE(trace_inline_id(t.{column}),d{n}.{col})"));
                    } else {
                        columns.push(format!("d{n}.{col}"));
                    }
                }
                write::Type::Integer | write::Type::Float => columns.push(format!("t.{column}")),
                _ => return Ok(None),
            }
        }
        let sql = format!(
            "SELECT {} FROM json_each(?) j CROSS JOIN events e ON e.id=j.value CROSS JOIN kinds k ON k.id=e.kind LEFT JOIN {table} t ON t.event=e.id{joins}",
            columns.join(",")
        );
        let mut values = HashMap::new();
        let mut fallback = Vec::new();
        let mut residual = Vec::new();
        {
            let mut statement = self.conn.prepare_cached(&sql).map_err(err)?;
            let mut rows = statement
                .query([serde_json::to_string(ids).map_err(err)?])
                .map_err(err)?;
            while let Some(row) = rows.next().map_err(err)? {
                let id: i64 = row.get(0).map_err(err)?;
                let actual_family: i64 = row.get(2).map_err(err)?;
                let fields: Option<Vec<u8>> = row.get(3).map_err(err)?;
                let Some(fields) = fields
                    .filter(|b| [16, 24].contains(&b.len()) && actual_family == family as i64)
                else {
                    fallback.push(id);
                    continue;
                };
                let present = u64::from_le_bytes(fields[..8].try_into().map_err(err)?);
                let null = u64::from_le_bytes(fields[8..16].try_into().map_err(err)?);
                let raw = if fields.len() == 24 {
                    Some(u64::from_le_bytes(fields[16..24].try_into().map_err(err)?))
                } else {
                    None
                };
                if raw_fields
                    || selected.iter().any(|(_, n, _, _)| {
                        present & (1 << n) == 0 && raw.is_none_or(|raw| raw & (1 << n) != 0)
                    })
                {
                    residual.push(id);
                }
                let envelope: i64 = row.get(1).map_err(err)?;
                let mut object = serde_json::Map::new();
                for (name, bit, column) in &headers {
                    if envelope & (1 << bit) != 0 {
                        let value = if *name == "seq" {
                            json!(row.get::<_, i64>(*column).map_err(err)?)
                        } else {
                            row.get::<_, Option<String>>(*column)
                                .map_err(err)?
                                .map(Value::String)
                                .unwrap_or(Value::Null)
                        };
                        object.insert((*name).into(), value);
                    }
                }
                if envelope & (1 << 8) != 0 {
                    let mut payload = serde_json::Map::new();
                    for (offset, (name, n, _, ty)) in selected.iter().enumerate() {
                        if present & (1 << n) == 0 {
                            continue;
                        }
                        let value = if null & (1 << n) != 0 {
                            Value::Null
                        } else {
                            match (ty, row.get::<_, Sql>(payload_start + offset).map_err(err)?) {
                                (write::Type::Text(_), Sql::Text(s)) => Value::String(s),
                                (write::Type::Integer, Sql::Integer(i)) => json!(i),
                                (write::Type::Float, Sql::Real(n)) => json!(n),
                                _ => return Err("Invalid typed event column".into()),
                            }
                        };
                        payload.insert((*name).into(), value);
                    }
                    object.insert(
                        "payload".into(),
                        if raw.is_some_and(|r| r & (1u64 << 63) == 0) {
                            Value::Null
                        } else {
                            Value::Object(payload)
                        },
                    );
                }
                values.insert(id, Value::Object(object));
            }
        }
        if !residual.is_empty() {
            let mapped = codec::selected::compile(payload, &mut |name| {
                self.conn
                    .cached_query_row("SELECT id FROM strings WHERE value=?", [name], |r| r.get(0))
                    .optional()
                    .map_err(err)
            })?;
            let rows=self.conn.prepare_cached("SELECT p.event,p.inline,p.blob FROM json_each(?) j CROSS JOIN payloads p ON p.event=j.value").map_err(err)?.query_map([serde_json::to_string(&residual).map_err(err)?],|r|Ok((r.get::<_,i64>(0)?,r.get::<_,Option<Vec<u8>>>(1)?,r.get::<_,Option<Vec<u8>>>(2)?))).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
            for (id, inline, hash) in rows {
                let bytes = if let Some(inline) = inline {
                    inline
                } else {
                    std::fs::read(
                        resolve_native_runtime_dir(&self.root)
                            .join("tracestorage/blobs")
                            .join(codec::hex(hash.as_ref().ok_or("Missing payload")?)),
                    )
                    .map_err(err)?
                };
                if let Some(hash) = hash
                    && Sha256::digest(&bytes).as_slice() != hash.as_slice()
                {
                    return Err("content blob checksum mismatch".into());
                }
                let raw = self.decompress_bytes(&bytes)?;
                let decoded =
                    codec::selected::decode(&raw, &mapped, &mut |id| self.text("strings", id))?;
                let value = values.get_mut(&id).ok_or("Missing projected row")?;
                if let Some(target) = value.get_mut("payload") {
                    if let (Some(target), Some(source)) =
                        (target.as_object_mut(), decoded.as_object())
                    {
                        for (key, value) in source {
                            target.entry(key.clone()).or_insert_with(|| value.clone());
                        }
                    } else if target.as_object().is_some_and(|m| m.is_empty()) {
                        *target = decoded;
                    }
                }
            }
        }
        if !fallback.is_empty() {
            for (id, value) in fallback.iter().zip(self.journal_batch_ignoring(
                &fallback,
                Some(mask),
                &std::collections::HashSet::new(),
            )?) {
                values.insert(*id, value);
            }
        }
        Ok(Some(
            ids.iter()
                .map(|id| values.remove(id).ok_or_else(|| "Missing event".to_owned()))
                .collect::<Result<_>>()?,
        ))
    }
}
