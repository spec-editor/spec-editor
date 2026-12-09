//! Multi-process WAL writer. Sequence allocation and continuity checks share the write lock.
use super::*;
thread_local! {
    static WAIT: std::cell::Cell<(u64,Option<std::time::Instant>)> = const { std::cell::Cell::new((150,None)) };
}
pub(super) fn prepare_wait(ms: u64) {
    WAIT.with(|s| s.set((ms.min(150), None)));
}
pub(super) fn bounded_busy(attempt: i32) -> bool {
    WAIT.with(|slot| {
        let (budget, started) = slot.get();
        let started = if attempt == 0 {
            std::time::Instant::now()
        } else {
            started.unwrap_or_else(std::time::Instant::now)
        };
        slot.set((budget, Some(started)));
        if started.elapsed() >= std::time::Duration::from_millis(budget) {
            return false;
        }
        // SQLite's built-in progressively long sleeps let a writing process
        // repeatedly reacquire the lock before sleeping contenders wake up.
        let jitter = (u64::from(std::process::id()) + attempt as u64) % 5;
        std::thread::sleep(std::time::Duration::from_micros(50 + jitter * 50));
        true
    })
}

impl Store {
    pub fn append_journal(&mut self, event: Value, owner: &str) -> Result<Value> {
        self.append_journal_timed(event, owner)
            .map(|(value, _)| value)
    }
    /// Admission, normalization/verification and commit times in milliseconds.
    pub fn append_journal_timed(&mut self, event: Value, owner: &str) -> Result<(Value, [f64; 3])> {
        self.append_journal_mapped_timed(event, Some(owner))
    }
    pub fn append_journal_mapped(&mut self, event: Value, owner: Option<&str>) -> Result<Value> {
        self.append_journal_mapped_timed(event, owner)
            .map(|(value, _)| value)
    }
    fn append_journal_mapped_timed(
        &mut self,
        event: Value,
        owner: Option<&str>,
    ) -> Result<(Value, [f64; 3])> {
        Self::validate_journal(&event)?;
        let started = std::time::Instant::now();
        self.begin()?;
        let admitted = std::time::Instant::now();
        let result = self
            .check_continuity()
            .and_then(|_| self.append_journal_in_transaction(event, owner));
        match result {
            Ok(v) => {
                let prepared = std::time::Instant::now();
                if let Err(error) = self.commit() {
                    self.rollback();
                    return Err(error);
                }
                Ok((
                    v,
                    [
                        admitted.duration_since(started).as_secs_f64() * 1000.,
                        prepared.duration_since(admitted).as_secs_f64() * 1000.,
                        prepared.elapsed().as_secs_f64() * 1000.,
                    ],
                ))
            }
            Err(e) => {
                self.rollback();
                Err(e)
            }
        }
    }
    pub(super) fn append_journal_in_transaction(
        &mut self,
        mut event: Value,
        owner: Option<&str>,
    ) -> Result<Value> {
        Self::validate_journal(&event)?;
        if event.get("ts").is_none() {
            event["ts"] = json!(Self::now());
        }
        if !event["ts"].is_string() {
            return Err("producer timestamp must be text".into());
        }
        let owner = self.resolve_journal_owner(&event, owner)?;
        let last: i64 = self
                .conn
                .cached_query_row(
                    "SELECT COALESCE((SELECT seq FROM events INDEXED BY journal_sequence WHERE stream=0 ORDER BY seq DESC LIMIT 1),0)",
                    [],
                    |r| r.get(0),
                )
                .map_err(err)?;
        let marker: Option<i64> = self
            .conn
            .cached_query_row(
                "SELECT CAST(value AS INTEGER) FROM store_meta WHERE key='journal_watermark'",
                [],
                |r| r.get(0),
            )
            .optional()
            .map_err(err)?;
        if marker.is_some_and(|n| n > last) {
            return Err(format!(
                "tracestorage continuity refusal: watermark {} exceeds last seq {last}",
                marker.unwrap()
            ));
        }
        event["seq"] = json!(self.allocate("journal", last)?);
        self.sanitize(&mut event);
        let id = self.import_journal_owner(event.clone(), "direct", false, owner.as_deref())?;
        let reconstructed = self.journal_event(id)?;
        if reconstructed != event {
            return Err("tracestorage divergence guard: appended journal record did not reconstruct identically".into());
        }
        self.conn
            .cached_execute(
                "INSERT OR REPLACE INTO store_meta VALUES('journal_watermark',?)",
                [event["seq"].as_i64().unwrap().to_string()],
            )
            .map_err(err)?;
        self.conn.cached_execute("INSERT OR REPLACE INTO store_meta(key,value) SELECT 'journal_expected_count',value FROM store_meta WHERE key='journal_actual_count'",[]).map_err(err)?;
        Ok(event)
    }
    pub fn append_operation(&mut self, mut event: Value) -> Result<Value> {
        let kind = event["event"]
            .as_str()
            .ok_or("operation event is required")?;
        if kind != "log" {
            Self::validate_journal(&json!({"kind":kind,"payload":{}}))?;
        }
        if !event["element_id"].is_string() || !event["operation"].is_string() {
            return Err("operation and owner required".into());
        }
        if event.get("ts").is_none() {
            event["ts"] = json!(Self::now())
        }
        self.begin()?;
        let result = (|| {
            let known:bool=self.conn.cached_query_row("SELECT EXISTS(SELECT 1 FROM elements e JOIN model_elements m ON m.element=e.id WHERE e.name=? AND m.leaf=1)",[event["element_id"].as_str().unwrap()],|r|r.get(0)).map_err(err)?;
            if !known {
                return Err("operation owner must be a known model leaf".into());
            }
            let last: i64 = self
                .conn
                .cached_query_row("SELECT COALESCE(MAX(seq),0) FROM runtime_views", [], |r| {
                    r.get(0)
                })
                .map_err(err)?;
            event["seq"] = json!(self.allocate("runtime", last)?);
            let id = self.import_operation(event, "direct", false)?;
            self.operation_event(id)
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
    pub fn append(&mut self, event: &Event) -> Result<Option<Value>> {
        if event.element.is_empty() || event.operation.is_empty() {
            return Err("owner and operation are required".into());
        }
        for (name, id, bytes) in [
            ("trace_id", event.trace_id.as_deref(), 16),
            ("span_id", event.span_id.as_deref(), 8),
            ("parent_span", event.parent_span.as_deref(), 8),
        ] {
            if id.is_some_and(|s| codec::unhex(s).is_none_or(|v| v.len() != bytes)) {
                return Err(format!("{name} has an invalid OpenTelemetry id"));
            }
        }
        if !event.payload.is_object() {
            return Err("payload must be a JSON object".into());
        }
        let admission = self.effective_trace(
            &event.element,
            &event.host,
            Utc::now().timestamp_millis(),
            2,
        )?;
        if !event.delivery && level(&event.level) > admission.0 {
            return Ok(None);
        }
        let result = if event.delivery {
            let v = json!({"ts":event.ts,"kind":event.kind,"run_id":event.run_id,"parent_run_id":null,"agent":null,"env":null,"elements":event.subjects,"payload":event.payload,"observation":{"element_id":event.element,"run_id":event.run_id,"message":event.event,"parent_span_id":event.parent_span,"delivery":event.delivery,"host":event.host,"operation":event.operation,"level":event.level,"trace_id":event.trace_id,"span_id":event.span_id,"parent_span":event.parent_span,"duration_ms":event.duration_ms,"outcome":event.outcome,"event":event.event,"source":event.source,"actor_user":event.actor_user}});
            self.append_journal(v, &event.element)?
        } else {
            self.append_operation(json!({"ts":event.ts,"element_id":event.element,"operation":event.operation,"event":event.kind,"level":event.level,"message":event.event,"run_id":event.run_id,"trace_id":event.trace_id,"span_id":event.span_id,"parent_span_id":event.parent_span,"duration_ms":event.duration_ms,"outcome":event.outcome,"payload":event.payload,"host":event.host,"source":event.source,"actor_user":event.actor_user}))?
        };
        Ok(Some(result))
    }
}

impl Store {
    pub fn check_continuity(&self) -> Result<Value> {
        // One SQL statement pins one WAL snapshot even outside a writer
        // transaction. Direct clients can commit between separate SELECTs.
        let (count, expected, last, watermark): (i64, Option<i64>, i64, Option<i64>) = self
            .conn
            .cached_query_row(
                "SELECT
                 (SELECT CAST(value AS INTEGER) FROM store_meta WHERE key='journal_actual_count'),
                 (SELECT CAST(value AS INTEGER) FROM store_meta WHERE key='journal_expected_count'),
                 COALESCE((SELECT seq FROM events INDEXED BY journal_sequence WHERE stream=0 ORDER BY seq DESC LIMIT 1),0),
                 (SELECT CAST(value AS INTEGER) FROM store_meta WHERE key='journal_watermark')",
                [],
                |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?)),
            )
            .map_err(err)?;
        if expected.is_some_and(|n| count < n) || watermark.is_some_and(|n| last < n) {
            return Err(
                "tracestorage continuity refusal: journal shorter than its durable marker".into(),
            );
        }
        Ok(json!({"count":count,"last_seq":last}))
    }
    fn resolve_journal_owner(
        &self,
        event: &Value,
        explicit: Option<&str>,
    ) -> Result<Option<String>> {
        if let Some(owner) = crate::journal_backend::claimed_owner(event, explicit)? {
            let valid:bool=self.conn.cached_query_row("SELECT EXISTS(SELECT 1 FROM elements e JOIN model_elements m ON m.element=e.id WHERE e.name=? AND m.leaf=1)",[&owner],|r|r.get(0)).map_err(err)?;
            if !valid {
                return Err("event owner must be a known model leaf".into());
            }
            return Ok(Some(owner));
        }
        let mapped: bool = self
            .conn
            .cached_query_row(
                "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name='kind_producers')",
                [],
                |r| r.get(0),
            )
            .map_err(err)?;
        let owner = if mapped {
            self.conn.cached_query_row("SELECT e.name FROM kind_producers p JOIN elements e ON e.id=p.element JOIN model_elements m ON m.element=e.id WHERE p.kind=?",[event["kind"].as_str().ok_or("event kind required")?],|r|r.get::<_,String>(0)).optional().map_err(err)?
        } else {
            None
        };
        if owner.is_none() {
            let nullable: bool = self
                .conn
                .cached_query_row(
                    "SELECT NOT \"notnull\" FROM pragma_table_info('events') WHERE name='element'",
                    [],
                    |r| r.get(0),
                )
                .map_err(err)?;
            if !nullable {
                return Err("this legacy store requires a fresh nullable-owner migration before unattributed journal writes".into());
            }
        }
        Ok(owner)
    }
}
impl Store {
    pub(super) fn validate_operations(events: &mut Vec<Value>) -> Result<()> {
        for e in events {
            if e["element_id"].as_str().is_none_or(str::is_empty)
                || e["operation"].as_str().is_none_or(str::is_empty)
            {
                return Err("op event needs a non-empty element_id and operation".into());
            }
            let kind = e["event"].as_str().ok_or("operation event required")?;
            if kind != "log" {
                Self::validate_journal(&json!({"kind":kind,"payload":{}}))?;
            }
            if e["ts"].is_null() {
                e["ts"] = json!(Self::now())
            }
        }
        Ok(())
    }
    pub(super) fn append_operations_in_transaction(
        &mut self,
        events: Vec<Value>,
    ) -> Result<Vec<Value>> {
        let mut seq: i64 = self
            .conn
            .cached_query_row("SELECT COALESCE(MAX(seq),0) FROM runtime_views", [], |r| {
                r.get(0)
            })
            .map_err(err)?;
        let mut out = Vec::new();
        for mut e in events {
            let known:bool=self.conn.cached_query_row("SELECT EXISTS(SELECT 1 FROM elements e JOIN model_elements m ON m.element=e.id WHERE e.name=? AND m.leaf=1)",[e["element_id"].as_str().unwrap()],|r|r.get(0)).map_err(err)?;
            if !known {
                return Err("operation owner must be a known model leaf".into());
            }
            seq = self.allocate("runtime", seq)?;
            e["seq"] = json!(seq);
            let id = self.import_operation(e, "direct", false)?;
            out.push(self.operation_event(id)?);
        }
        Ok(out)
    }
    pub fn append_operations(&mut self, mut events: Vec<Value>) -> Result<Vec<Value>> {
        Self::validate_operations(&mut events)?;
        self.begin()?;
        let result = self.append_operations_in_transaction(events);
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
