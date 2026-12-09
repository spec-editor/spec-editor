//! Aggregates and inherited observation configuration live beside events.
use super::*;
impl Store {
    // Matches the fixed aggregate header columns at the storage boundary.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn aggregate(
        &self,
        id: i64,
        element: i64,
        host: i64,
        ts: i64,
        level: i64,
        errors: i64,
        duration: i64,
    ) -> Result<()> {
        for window in [60i64, 300, 3600, 86400] {
            let bucket = ts.div_euclid(window * 1000) * window * 1000;
            self.conn.cached_execute("INSERT INTO aggregates VALUES(?,?,?,?,?,1,?,?,?,?) ON CONFLICT(element,host,window_s,bucket_ms,level) DO UPDATE SET calls=calls+1,errors=errors+excluded.errors,duration_ns=duration_ns+excluded.duration_ns,last_ms=MAX(last_ms,excluded.last_ms),last_event=CASE WHEN excluded.last_ms>=last_ms THEN excluded.last_event ELSE last_event END",params![element,host,window,bucket,level,errors,duration,ts,id]).map_err(err)?;
        }
        Ok(())
    }
    pub fn set_trace(
        &mut self,
        element: &str,
        host: &str,
        level_name: &str,
        flag: bool,
        ttl_ms: Option<i64>,
        now: i64,
    ) -> Result<()> {
        if !["error", "warn", "info", "debug", "trace"].contains(&level_name) {
            return Err("unknown trace level".into());
        }
        let l = level(level_name);
        if ttl_ms.is_some_and(|v| v <= 0) || (l > 2 && ttl_ms.is_none()) {
            return Err("positive TTL required below info".into());
        }
        let e = self.intern("elements", element)?;
        let h = self.intern("hosts", host)?;
        self.conn.cached_execute("INSERT INTO observation_config VALUES(?,?,?,?,?) ON CONFLICT(element,host) DO UPDATE SET level=excluded.level,flag=excluded.flag,expires_ms=excluded.expires_ms",params![e,h,l,flag,ttl_ms.map(|t|now+t)]).map_err(err)?;
        Ok(())
    }
    pub fn hierarchy(&mut self, edges: &[(String, String)]) -> Result<()> {
        // Low-level replacements invalidate the complete-model proof too.
        self.conn
            .cached_execute(
                "DELETE FROM store_meta WHERE key='model_hierarchy_sha256_v1'",
                [],
            )
            .map_err(err)?;
        self.conn
            .cached_execute("DELETE FROM hierarchy", [])
            .map_err(err)?;
        self.conn
            .cached_execute("DELETE FROM model_elements", [])
            .map_err(err)?;
        let parents: std::collections::HashSet<_> = edges.iter().map(|(a, _)| a).collect();
        for (parent, child) in edges {
            let a = self.intern("elements", parent)?;
            let b = self.intern("elements", child)?;
            self.conn
                .cached_execute("INSERT OR REPLACE INTO model_elements VALUES(?,0)", [a])
                .map_err(err)?;
            self.conn
                .cached_execute(
                    "INSERT OR REPLACE INTO model_elements VALUES(?,?)",
                    params![b, !parents.contains(child)],
                )
                .map_err(err)?;
            self.conn
                .cached_execute("INSERT OR IGNORE INTO hierarchy VALUES(?,?)", params![a, b])
                .map_err(err)?;
        }
        Ok(())
    }
    pub fn sync_model(&mut self, nodes: &[(String, Option<String>)]) -> Result<()> {
        // A new Python facade can publish an unchanged shared model. Rewriting
        // its complete hierarchy would take the write lock and invalidate every
        // journal reader despite no model change. Store the proof with the
        // hierarchy, so peer processes and reopened handles share it safely.
        let mut canonical = nodes.to_vec();
        canonical.sort_unstable();
        canonical.dedup();
        let digest = Sha256::digest(serde_json::to_vec(&canonical).map_err(err)?).to_vec();
        let previous: Option<Vec<u8>> = self
            .conn
            .cached_query_row(
                "SELECT value FROM store_meta WHERE key='model_hierarchy_sha256_v1'",
                [],
                |r| r.get(0),
            )
            .optional()
            .map_err(err)?;
        if previous.as_deref() == Some(digest.as_slice()) {
            return Ok(());
        }
        let edges: Vec<_> = nodes
            .iter()
            .filter_map(|(id, p)| p.as_ref().map(|p| (p.clone(), id.clone())))
            .collect();
        let parents: std::collections::HashSet<_> = edges.iter().map(|(a, _)| a.as_str()).collect();
        self.begin()?;
        let result = (|| {
            self.hierarchy(&edges)?;
            for (id, _) in nodes {
                let e = self.intern("elements", id)?;
                self.conn
                    .cached_execute(
                        "INSERT OR REPLACE INTO model_elements VALUES(?,?)",
                        params![e, !parents.contains(id.as_str())],
                    )
                    .map_err(err)?;
            }
            self.conn
                .cached_execute(
                    "INSERT OR REPLACE INTO store_meta VALUES('model_hierarchy_sha256_v1',?)",
                    [digest],
                )
                .map_err(err)?;
            Ok(())
        })();
        match result {
            Ok(()) => match self.commit() {
                Ok(()) => Ok(()),
                Err(error) => {
                    self.rollback();
                    Err(error)
                }
            },
            Err(e) => {
                self.rollback();
                Err(e)
            }
        }
    }
    pub fn effective_trace(
        &self,
        element: &str,
        host: &str,
        now: i64,
        default_level: i64,
    ) -> Result<(i64, bool)> {
        self.conn.cached_query_row("WITH RECURSIVE ancestors(id,depth) AS (SELECT id,0 FROM elements WHERE name=? UNION SELECT h.parent,a.depth+1 FROM hierarchy h JOIN ancestors a ON h.child=a.id WHERE a.depth<256) SELECT c.level,c.flag FROM ancestors a JOIN observation_config c ON c.element=a.id JOIN hosts h ON h.id=c.host WHERE h.name=? AND (c.expires_ms IS NULL OR c.expires_ms>?) ORDER BY a.depth LIMIT 1",params![element,host,now],|r|Ok((r.get(0)?,r.get(1)?))).optional().map_err(err).map(|v|v.unwrap_or((default_level,false)))
    }
    pub fn aggregate_summary(
        &self,
        elements: &[String],
        host: Option<&str>,
        window: i64,
        from: i64,
        to: i64,
    ) -> Result<Value> {
        if ![60, 300, 3600, 86400].contains(&window) {
            return Err("unsupported aggregate window".into());
        }
        let mut where_ = "window_s=? AND bucket_ms>=? AND bucket_ms<?".to_owned();
        let mut args = vec![
            rusqlite::types::Value::Integer(window),
            from.into(),
            to.into(),
        ];
        if !elements.is_empty() {
            where_.push_str(&format!(
                " AND element IN (SELECT id FROM elements WHERE name IN ({}))",
                vec!["?"; elements.len()].join(",")
            ));
            args.extend(elements.iter().cloned().map(Into::into));
        }
        if let Some(h) = host {
            where_.push_str(" AND host=(SELECT id FROM hosts WHERE name=?)");
            args.push(h.to_owned().into())
        }
        let mut st=self.conn.prepare_cached(&format!("SELECT bucket_ms,level,SUM(calls),SUM(errors),SUM(duration_ns),MAX(last_ms) FROM aggregates WHERE {where_} GROUP BY bucket_ms,level ORDER BY bucket_ms,level")).map_err(err)?;
        let rows=st.query_map(rusqlite::params_from_iter(args),|r|Ok(json!({"bucket_ms":r.get::<_,i64>(0)?,"level":r.get::<_,i64>(1)?,"calls":r.get::<_,i64>(2)?,"errors":r.get::<_,i64>(3)?,"duration_ns":r.get::<_,i64>(4)?,"last_ms":r.get::<_,i64>(5)?}))).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
        Ok(rows.into())
    }
}
impl Store {
    /// Delivery history archives independently of severity; aggregates never expire.
    pub fn retain(&mut self, now_ms: i64) -> Result<Value> {
        self.begin()?;
        let result = (|| {
            let archived = self
                .conn
                .prepare_cached("UPDATE events SET archived=1 WHERE delivery=1 AND archived=0 AND ts_ms<? RETURNING id")
                .map_err(err)?.query_map([now_ms - 3 * 86400000],|r|r.get::<_,i64>(0)).map_err(err)?
                .collect::<rusqlite::Result<Vec<_>>>().map_err(|e|format!("retention archive update: {e}"))?;
            self.compress_archived_ids(&archived)
                .map_err(|e| format!("retention archive compression: {e}"))?;
            let ids=self.conn.prepare_cached("SELECT id FROM events WHERE delivery=0 AND kind IN(SELECT id FROM kinds WHERE class=1) AND ((level=3 AND ts_ms<?) OR (level=2 AND ts_ms<?)) LIMIT 1000").map_err(err)?.query_map(params![now_ms-7*86400000,now_ms-30*86400000],|r|r.get::<_,i64>(0)).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
            for id in &ids {
                self.conn
                    .cached_execute("DELETE FROM legacy_rows WHERE event=?", [id])
                    .map_err(err)?;
                self.conn
                    .cached_execute("DELETE FROM domain_fts WHERE rowid=?", [id])
                    .map_err(err)?;
                self.conn
                    .cached_execute("DELETE FROM events WHERE id=?", [id])
                    .map_err(err)?;
            }
            self.conn.cached_execute("INSERT OR REPLACE INTO store_meta(key,value) SELECT 'journal_expected_count',value FROM store_meta WHERE key='journal_actual_count'",[]).map_err(err)?;
            self.conn.cached_execute("INSERT OR REPLACE INTO store_meta(key,value) SELECT 'journal_watermark',CAST(COALESCE(MAX(seq),0) AS TEXT) FROM events WHERE stream=0",[]).map_err(err)?;
            Ok(json!({"archived":archived.len(),"removed":ids.len(),"more":ids.len()==1000}))
        })();
        match result {
            Ok(v) => {
                self.commit()?;
                Ok(v)
            }
            Err(e) => {
                self.rollback();
                Err(e)
            }
        }
    }
}
impl Store {
    pub fn trace_settings(
        &self,
        element: Option<&str>,
        host: Option<&str>,
        now: i64,
    ) -> Result<Value> {
        let mut args: Vec<rusqlite::types::Value> = vec![now.into()];
        let mut w = "(c.expires_ms IS NULL OR c.expires_ms>?)".to_owned();
        if let Some(e) = element {
            w.push_str(" AND e.name=?");
            args.push(e.to_owned().into())
        }
        if let Some(h) = host {
            w.push_str(" AND h.name=?");
            args.push(h.to_owned().into())
        }
        let rows=self.conn.prepare_cached(&format!("SELECT e.name,h.name,c.level,c.flag,c.expires_ms FROM observation_config c JOIN elements e ON e.id=c.element JOIN hosts h ON h.id=c.host WHERE {w} ORDER BY e.name,h.name")).map_err(err)?.query_map(rusqlite::params_from_iter(args),|r|Ok(json!({"element":r.get::<_,String>(0)?,"host":r.get::<_,String>(1)?,"level":(["error","warn","info","debug","trace"][r.get::<_,usize>(2)?]),"flag":r.get::<_,bool>(3)?,"ttl_expires_ms":r.get::<_,Option<i64>>(4)?}))).map_err(err)?.collect::<rusqlite::Result<Vec<_>>>().map_err(err)?;
        Ok(rows.into())
    }
    pub fn busy_timeout(&self, milliseconds: u64) -> Result<()> {
        self.write_wait_ms.set(milliseconds);
        self.conn
            .busy_timeout(std::time::Duration::from_millis(milliseconds))
            .map_err(err)
    }
}
