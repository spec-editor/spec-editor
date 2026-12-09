//! Version-derived payload fields are stored once per content version.
use super::*;
const DERIVED: [&str; 3] = ["aspect", "element_type", "status"];
impl Store {
    pub(crate) fn promote_version_fields(&mut self, id: i64, p: &mut Value) -> Result<()> {
        let version: Option<i64> = self
            .conn
            .cached_query_row(
                "SELECT after_version FROM element_changes WHERE event=?",
                [id],
                |r| r.get(0),
            )
            .map_err(err)?;
        let Some(version) = version else {
            return Ok(());
        };
        let old: Option<Vec<u8>> = self
            .conn
            .cached_query_row(
                "SELECT metadata FROM element_versions WHERE id=?",
                [version],
                |r| r.get(0),
            )
            .map_err(err)?;
        let mut metadata = old
            .as_ref()
            .map(|b| self.expand(b))
            .transpose()?
            .unwrap_or_else(|| json!({}));
        let mut fields = 0;
        for (n, key) in DERIVED.iter().enumerate() {
            if let Some(value) = p.get(*key) {
                if metadata.get(*key).is_none() {
                    metadata[*key] = value.clone();
                }
                if metadata.get(*key) == Some(value) {
                    fields |= 1 << n;
                }
            }
        }
        if fields == 0 {
            return Ok(());
        }
        let bytes = self.compact(&metadata)?;
        self.conn
            .cached_execute(
                "UPDATE element_versions SET metadata=? WHERE id=?",
                params![bytes, version],
            )
            .map_err(err)?;
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO element_derivations VALUES(?,?,?)",
                params![id, version, fields],
            )
            .map_err(err)?;
        for (n, key) in DERIVED.iter().enumerate() {
            if fields & (1 << n) != 0 {
                p.as_object_mut().unwrap().remove(*key);
            }
        }
        Ok(())
    }
    pub(crate) fn expand_version_fields(&mut self, id: i64, p: &mut Value) -> Result<()> {
        let row: Option<(i64, Vec<u8>)> = if let Some(derived) =
            self.read_page.as_mut().and_then(|p| p.derived.as_mut())
        {
            derived.remove(&id)
        } else {
            self.conn.cached_query_row("SELECT d.fields,v.metadata FROM element_derivations d JOIN element_versions v ON v.id=d.version WHERE d.event=?",[id],|r|Ok((r.get(0)?,r.get(1)?))).optional().map_err(err)?
        };
        if let Some((fields, bytes)) = row {
            let metadata = self.expand(&bytes)?;
            for (n, key) in DERIVED.iter().enumerate() {
                if fields & (1 << n) != 0 {
                    p[*key] = metadata
                        .get(*key)
                        .ok_or("missing derived version field")?
                        .clone();
                }
            }
        }
        Ok(())
    }
    pub fn normalize_versions(&mut self) -> Result<()> {
        let current: bool = self
            .conn
            .cached_query_row(
                "SELECT EXISTS(SELECT 1 FROM store_meta WHERE key='writer_format_v2')",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        if current {
            return Ok(());
        }

        let repaired: bool = self
            .conn
            .cached_query_row(
                "SELECT EXISTS(SELECT 1 FROM store_meta WHERE key='version_identity_repaired')",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        if !repaired {
            self.begin()?;
            self.conn.execute_batch("INSERT OR IGNORE INTO element_versions(element,hash,metadata) SELECT c.element,v.hash,v.metadata FROM element_changes c JOIN element_versions v ON v.id=c.before_version WHERE c.element IS NOT NULL;INSERT OR IGNORE INTO element_versions(element,hash,metadata) SELECT c.element,v.hash,v.metadata FROM element_changes c JOIN element_versions v ON v.id=c.after_version WHERE c.element IS NOT NULL;
UPDATE element_changes SET before_version=(SELECT n.id FROM element_versions n WHERE n.element=element_changes.element AND n.hash=(SELECT hash FROM element_versions WHERE id=element_changes.before_version)) WHERE element IS NOT NULL AND before_version IS NOT NULL;
UPDATE element_changes SET after_version=(SELECT n.id FROM element_versions n WHERE n.element=element_changes.element AND n.hash=(SELECT hash FROM element_versions WHERE id=element_changes.after_version)) WHERE element IS NOT NULL AND after_version IS NOT NULL;
UPDATE element_derivations SET version=(SELECT after_version FROM element_changes WHERE event=element_derivations.event);
DELETE FROM element_versions WHERE id NOT IN(SELECT before_version FROM element_changes WHERE before_version IS NOT NULL UNION SELECT after_version FROM element_changes WHERE after_version IS NOT NULL);
INSERT OR REPLACE INTO store_meta VALUES('version_identity_repaired','1');").map_err(err)?;
            self.commit()?;
        }
        let mut last = self
            .conn
            .cached_query_row(
                "SELECT last_row FROM migration_progress WHERE source='version_derivations'",
                [],
                |r| r.get::<_, i64>(0),
            )
            .optional()
            .map_err(err)?
            .unwrap_or(0);
        loop {
            let ids = self
                .conn
                .prepare_cached(
                    "SELECT event FROM element_changes WHERE event>? ORDER BY event LIMIT 1000",
                )
                .map_err(err)?
                .query_map([last], |r| r.get::<_, i64>(0))
                .map_err(err)?
                .collect::<rusqlite::Result<Vec<_>>>()
                .map_err(err)?;
            if ids.is_empty() {
                break;
            }
            self.begin()?;
            for id in ids {
                let before = self.journal_event(id)?;
                let (inline, blob): (Option<Vec<u8>>, Option<Vec<u8>>) = self
                    .conn
                    .cached_query_row(
                        "SELECT inline,blob FROM payloads WHERE event=?",
                        [id],
                        |r| Ok((r.get(0)?, r.get(1)?)),
                    )
                    .map_err(err)?;
                // Large payloads retain their existing content reference. New writes promote before encoding.
                if let Some(bytes) = inline.filter(|_| blob.is_none()) {
                    let mut p = self.expand(&bytes)?;
                    self.promote_version_fields(id, &mut p)?;
                    let bytes = self.compact(&p)?;
                    self.conn
                        .cached_execute(
                            "UPDATE payloads SET inline=? WHERE event=?",
                            params![bytes, id],
                        )
                        .map_err(err)?;
                    if self.journal_event(id)? != before {
                        return Err(format!("version reconstruction divergence at event {id}"));
                    }
                }
                last = id;
            }
            self.conn
                .cached_execute(
                    "INSERT OR REPLACE INTO migration_progress VALUES('version_derivations',?,?,0)",
                    params![last, last],
                )
                .map_err(err)?;
            self.commit()?;
        }
        self.conn
            .cached_execute(
                "UPDATE migration_progress SET complete=1 WHERE source='version_derivations'",
                [],
            )
            .map_err(err)?;
        Ok(())
    }
}
