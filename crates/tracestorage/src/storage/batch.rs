//! Bounded relational reads. Encoded page data is discarded before returning.
use super::write::{HeaderPayload, Type, spec};
use super::*;
use rusqlite::types::Value as Sql;

pub(super) type TypedRow = (Vec<u8>, Vec<Sql>);
#[derive(Default)]
pub(super) struct ReadPage {
    pub rows: HashMap<i64, HeaderPayload>,
    pub kind_names: HashMap<i64, String>,
    pub payload_mask: Option<std::sync::Arc<codec::selected::Mask>>,
    pub subjects: Option<HashMap<i64, Vec<String>>>,
    pub typed: HashMap<i64, TypedRow>,
    pub hashes: HashMap<i64, Vec<u8>>,
    pub derived: Option<HashMap<i64, (i64, Vec<u8>)>>,
}
impl ReadPage {
    pub(super) fn covers(
        &self,
        id: i64,
        family: i64,
        envelope: i64,
        mask: &crate::fields::Fields,
    ) -> bool {
        if mask.whole() {
            return false;
        }
        let (_, fields) = spec(Family::from_id(family));
        let present = self
            .typed
            .get(&id)
            .and_then(|r| r.0.get(..8))
            .and_then(|b| b.try_into().ok())
            .map(u64::from_le_bytes)
            .unwrap_or(0);
        let raw = self
            .typed
            .get(&id)
            .and_then(|r| r.0.get(16..24))
            .and_then(|b| b.try_into().ok())
            .map(u64::from_le_bytes);
        let derived = self
            .derived
            .as_ref()
            .and_then(|p| p.get(&id))
            .map_or(0, |r| r.0);
        mask.keys().all(|key| {
            fields
                .iter()
                .position(|(k, _, _)| *k == key)
                .is_some_and(|n| {
                    present & (1 << n) != 0
                        || raw.is_some_and(|r| r & (1u64 << 63) != 0 && r & (1 << n) == 0)
                })
                || ["aspect", "element_type", "status"]
                    .iter()
                    .position(|k| *k == key)
                    .is_some_and(|n| derived & (1 << n) != 0)
                || (key == "project" && envelope & (1 << 9) != 0)
                || (key == "copy" && envelope & (1 << 11) != 0)
        })
    }
}
pub(super) const COLUMNS: &str = "e.seq,e.ts_id,e.kind,e.run_id,e.parent_run,e.agent,e.env,e.project,e.copy,e.envelope,e.ts_ms,p.family,p.inline,p.blob,p.extra";
pub(super) fn parts(r: &rusqlite::Row<'_>, o: usize) -> rusqlite::Result<HeaderPayload> {
    Ok((
        (
            r.get(o)?,
            r.get(o + 1)?,
            r.get(o + 2)?,
            r.get(o + 3)?,
            r.get(o + 4)?,
            r.get(o + 5)?,
            r.get(o + 6)?,
            r.get(o + 7)?,
            r.get(o + 8)?,
            r.get(o + 9)?,
            r.get(o + 10)?,
        ),
        (
            r.get(o + 11)?,
            r.get(o + 12)?,
            r.get(o + 13)?,
            r.get(o + 14)?,
        ),
    ))
}
fn arguments(ids: &[i64]) -> Result<[String; 1]> {
    Ok([serde_json::to_string(ids).map_err(err)?])
}

impl Store {
    fn load_page(
        &mut self,
        ids: &[i64],
        mask: Option<&crate::fields::Fields>,
        ignored: &std::collections::HashSet<i64>,
    ) -> Result<ReadPage> {
        let mut page = ReadPage::default();
        if ids.is_empty() {
            return Ok(page);
        }
        let profiling = std::env::var_os("SE_CORE_KEY_PROFILE").is_some();
        let started = std::time::Instant::now();
        let payload_mask = mask.and_then(|m| m.child("payload"));
        let separate_payload = mask.is_some_and(|m| {
            !m.whole() && m.keys().all(|key| super::write::HEADER_KEYS.contains(&key))
        }) && payload_mask.is_none_or(|m| {
            !m.whole()
                && m.keys().all(|key| {
                    [
                        Family::Element,
                        Family::Task,
                        Family::Run,
                        Family::Llm,
                        Family::Code,
                        Family::Plan,
                        Family::Gate,
                        Family::Heartbeat,
                        Family::Permit,
                        Family::Tool,
                    ]
                    .iter()
                    .any(|f| spec(*f).1.iter().any(|(k, _, _)| *k == key))
                        || ["aspect", "element_type", "status", "project", "copy"].contains(&key)
                })
        });
        let sql = if separate_payload {
            "SELECT e.id,e.seq,e.ts_id,e.kind,e.run_id,e.parent_run,e.agent,e.env,e.project,e.copy,e.envelope,e.ts_ms,k.family,NULL,NULL,X'' FROM json_each(?) j CROSS JOIN events e ON e.id=j.value CROSS JOIN kinds k ON k.id=e.kind".to_owned()
        } else {
            format!(
                "SELECT e.id,{} FROM json_each(?) j CROSS JOIN events e ON e.id=j.value CROSS JOIN payloads p ON p.event=e.id",
                COLUMNS
            )
        };
        page.rows = self
            .conn
            .prepare_cached(sql.as_ref())
            .map_err(err)?
            .query_map(arguments(ids)?, |r| Ok((r.get(0)?, parts(r, 1)?)))
            .map_err(err)?
            .collect::<rusqlite::Result<_>>()
            .map_err(err)?;
        if mask.is_none_or(|mask| mask.child("kind").is_some()) {
            // Immutable dictionary names need one shared lookup per kind/page,
            // not a contended global-cache lookup for every decoded event.
            let kinds = page
                .rows
                .values()
                .filter(|(h, _)| !ignored.contains(&h.2))
                .map(|(h, _)| h.2)
                .collect::<std::collections::HashSet<_>>();
            for kind in kinds {
                page.kind_names.insert(kind, self.text("kinds", kind)?);
            }
        }
        if profiling && mask.is_none() {
            eprintln!(
                "LOAD_HEADER rows={} ms={:.3}",
                ids.len(),
                started.elapsed().as_secs_f64() * 1000.
            );
        }
        let active = ids
            .iter()
            .copied()
            .filter(|id| {
                page.rows
                    .get(id)
                    .is_none_or(|(h, _)| !ignored.contains(&h.2))
            })
            .collect::<Vec<_>>();
        if mask.is_none_or(|m| m.child("elements").is_some()) {
            let sql = "SELECT s.event,e.name FROM json_each(?) j CROSS JOIN subjects s ON s.event=j.value CROSS JOIN elements e ON e.id=s.element ORDER BY s.event,s.ordinal";
            let mut subjects = HashMap::<i64, Vec<String>>::new();
            if !active.is_empty() {
                for row in self
                    .conn
                    .prepare_cached(sql.as_ref())
                    .map_err(err)?
                    .query_map(arguments(&active)?, |r| {
                        Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?))
                    })
                    .map_err(err)?
                {
                    let (id, name) = row.map_err(err)?;
                    subjects.entry(id).or_default().push(name);
                }
            }
            page.subjects = Some(subjects);
        }
        if profiling && mask.is_none() {
            eprintln!(
                "LOAD_SUBJECTS rows={} ms={:.3}",
                ids.len(),
                started.elapsed().as_secs_f64() * 1000.
            );
        }
        if let Some(mask) = payload_mask {
            page.payload_mask = Some(std::sync::Arc::new(codec::selected::compile(
                mask,
                &mut |name| {
                    self.conn
                        .cached_query_row("SELECT id FROM strings WHERE value=?", [name], |r| {
                            r.get(0)
                        })
                        .optional()
                        .map_err(err)
                },
            )?));
        }
        if mask.is_some() && payload_mask.is_none() {
            return Ok(page);
        }
        let mut families = HashMap::<i64, Vec<i64>>::new();
        for (id, (h, p)) in &page.rows {
            if !ignored.contains(&h.2) {
                families.entry(p.0).or_default().push(*id);
            }
        }
        let mut versions = std::collections::HashSet::<i64>::new();
        for (family, ids) in families {
            let f = Family::from_id(family);
            let (table, fields) = spec(f);
            if !table.is_empty()
                && payload_mask
                    .is_none_or(|m| fields.iter().any(|(key, _, _)| m.child(key).is_some()))
            {
                let cols = fields
                    .iter()
                    .map(|(_, c, _)| format!("t.{c}"))
                    .collect::<Vec<_>>()
                    .join(",");
                let sql = format!(
                    "SELECT t.event,t.fields,{cols} FROM json_each(?) j CROSS JOIN {table} t ON t.event=j.value"
                );
                for row in self
                    .conn
                    .prepare_cached(sql.as_ref())
                    .map_err(err)?
                    .query_map(arguments(&ids)?, |r| {
                        Ok((
                            r.get::<_, i64>(0)?,
                            (
                                r.get::<_, Vec<u8>>(1)?,
                                (0..fields.len())
                                    .map(|n| r.get::<_, Sql>(n + 2))
                                    .collect::<rusqlite::Result<Vec<_>>>()?,
                            ),
                        ))
                    })
                    .map_err(err)?
                {
                    let (id, row) = row.map_err(err)?;
                    for ((key, _, ty), value) in fields.iter().zip(&row.1) {
                        if matches!(ty, Type::Version)
                            && payload_mask.is_none_or(|m| m.child(key).is_some())
                            && let Sql::Integer(version) = value
                        {
                            versions.insert(*version);
                        }
                    }
                    page.typed.insert(id, row);
                }
            }
            if f == Family::Element
                && payload_mask.is_none_or(|m| {
                    ["aspect", "element_type", "status"]
                        .iter()
                        .any(|key| m.child(key).is_some())
                })
            {
                let sql = "SELECT d.event,d.fields,v.metadata FROM json_each(?) j CROSS JOIN element_derivations d ON d.event=j.value CROSS JOIN element_versions v ON v.id=d.version";
                page.derived = Some(
                    self.conn
                        .prepare_cached(sql.as_ref())
                        .map_err(err)?
                        .query_map(arguments(&ids)?, |r| {
                            Ok((r.get(0)?, (r.get(1)?, r.get(2)?)))
                        })
                        .map_err(err)?
                        .collect::<rusqlite::Result<_>>()
                        .map_err(err)?,
                );
            }
        }
        if !versions.is_empty() {
            let ids = versions.into_iter().collect::<Vec<_>>();
            let sql = "SELECT v.id,v.hash FROM json_each(?) j CROSS JOIN element_versions v ON v.id=j.value";
            page.hashes = self
                .conn
                .prepare_cached(sql.as_ref())
                .map_err(err)?
                .query_map(arguments(&ids)?, |r| Ok((r.get(0)?, r.get(1)?)))
                .map_err(err)?
                .collect::<rusqlite::Result<_>>()
                .map_err(err)?;
        }
        if profiling && mask.is_none() {
            eprintln!(
                "LOAD_TYPED rows={} ms={:.3}",
                ids.len(),
                started.elapsed().as_secs_f64() * 1000.
            );
        }
        if separate_payload && let Some(mask) = payload_mask {
            let needed = page
                .rows
                .iter()
                .filter(|(id, (h, p))| {
                    !ignored.contains(&h.2) && !page.covers(**id, p.0, h.9, mask)
                })
                .map(|(id, _)| *id)
                .collect::<Vec<_>>();
            if !needed.is_empty() {
                let mut statement = self.conn.prepare_cached("SELECT p.event,p.inline,p.blob,p.extra FROM json_each(?) j CROSS JOIN payloads p ON p.event=j.value").map_err(err)?;
                for row in statement
                    .query_map(arguments(&needed)?, |r| {
                        Ok((
                            r.get::<_, i64>(0)?,
                            r.get::<_, Option<Vec<u8>>>(1)?,
                            r.get::<_, Option<Vec<u8>>>(2)?,
                            r.get::<_, Vec<u8>>(3)?,
                        ))
                    })
                    .map_err(err)?
                {
                    let (id, inline, blob, extra) = row.map_err(err)?;
                    let payload = &mut page.rows.get_mut(&id).ok_or("Missing page header")?.1;
                    payload.1 = inline;
                    payload.2 = blob;
                    payload.3 = extra;
                }
            }
        }
        Ok(page)
    }
    pub(crate) fn journal_batch(
        &mut self,
        ids: &[i64],
        mask: Option<&crate::fields::Fields>,
    ) -> Result<Vec<Value>> {
        if let Some(mask) = mask
            && let Some(values) = self.column_projection(ids, mask)?
        {
            return Ok(values);
        }
        self.journal_batch_ignoring(ids, mask, &std::collections::HashSet::new())
    }
    pub(crate) fn journal_batch_ignoring(
        &mut self,
        ids: &[i64],
        mask: Option<&crate::fields::Fields>,
        ignored: &std::collections::HashSet<i64>,
    ) -> Result<Vec<Value>> {
        if ids.len() > 8192 {
            return Err("internal journal pages require at most 8192 events".into());
        }
        if ids.iter().collect::<std::collections::HashSet<_>>().len() != ids.len() {
            return ids
                .iter()
                .map(|id| self.journal_selected(*id, mask))
                .collect();
        }
        let profiling = std::env::var_os("SE_CORE_KEY_PROFILE").is_some();
        let started = std::time::Instant::now();
        let page = self.load_page(ids, mask, ignored)?;
        let loaded_ms = started.elapsed().as_secs_f64() * 1000.;
        let skipped = page
            .rows
            .iter()
            .filter(|(_, (h, _))| ignored.contains(&h.2))
            .map(|(id, _)| *id)
            .collect::<std::collections::HashSet<_>>();
        self.read_page = Some(page);
        let values = ids
            .iter()
            .map(|id| {
                // This private path has proved a kind-only stopping rule with
                // no updates. A bare sequence is an internal watermark marker,
                // never a public event: ordinary transport passes no ignored ids.
                if skipped.contains(id) {
                    let (header, _) = self
                        .read_page
                        .as_mut()
                        .and_then(|page| page.rows.remove(id))
                        .ok_or("missing skipped row")?;
                    Ok(serde_json::json!(header.0))
                } else {
                    self.journal_selected(*id, mask)
                }
            })
            .collect();
        self.read_page = None;
        if profiling {
            eprintln!(
                "READ_PAGE rows={} selected={} load_ms={loaded_ms:.3} total_ms={:.3}",
                ids.len(),
                mask.is_some(),
                started.elapsed().as_secs_f64() * 1000.
            );
        }
        values
    }
}
