//! Small generic answers over ordered event snapshots; no retained decoded rows.
mod filter;
mod latest;
use crate::{Event, JournalIndex, Query, Result};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::Arc,
};

#[derive(Clone, Deserialize, Serialize)]
pub struct Recipe {
    pub op: String,
    #[serde(default)]
    pub keys: Vec<Value>,
    #[serde(default)]
    pub values: Vec<Value>,
    #[serde(default)]
    pub filter: Option<Value>,
    #[serde(default)]
    pub order: Option<Value>,
    #[serde(default = "default_cache")]
    pub cache: bool,
    #[serde(default)]
    pub select: Option<Value>,
    #[serde(default)]
    pub select_many: Option<Vec<Value>>,
    #[serde(default)]
    pub include_first: bool,
    #[serde(default)]
    pub having: Option<Value>,
    #[serde(default)]
    pub finish: Option<String>,
}
fn default_cache() -> bool {
    true
}
pub(crate) fn truth(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}
fn string(v: Value) -> String {
    match v {
        Value::String(s) => s,
        Value::Null => "None".into(),
        Value::Bool(true) => "True".into(),
        Value::Bool(false) => "False".into(),
        other => other.to_string(),
    }
}
pub fn eval(expr: &Value, row: &Value) -> Result<Value> {
    Ok(eval_ref(expr, row)?.into_owned())
}
fn eval_ref<'a>(expr: &'a Value, row: &'a Value) -> Result<std::borrow::Cow<'a, Value>> {
    use std::borrow::Cow::{Borrowed, Owned};
    static NULL: Value = Value::Null;
    let Some(obj) = expr.as_object() else {
        return Ok(Borrowed(expr));
    };
    if obj.len() != 1 {
        return Err("An expression requires exactly one operator".into());
    }
    let (op, arg) = obj.iter().next().expect("one");
    Ok(match op.as_str() {
        "literal" => Borrowed(arg),
        "field" => {
            let mut found = row;
            for part in arg.as_str().ok_or("field requires a string")?.split('.') {
                found = if let Some(values) = found.as_array() {
                    part.parse::<usize>()
                        .ok()
                        .and_then(|n| values.get(n))
                        .unwrap_or(&NULL)
                } else {
                    found.get(part).unwrap_or(&NULL)
                };
            }
            Borrowed(found)
        }
        "pluck" => {
            let args = arg
                .as_array()
                .filter(|v| v.len() == 2)
                .ok_or("pluck requires [iterable,member]")?;
            let member = args[1].as_str().ok_or("pluck member must be a string")?;
            let input = eval_ref(&args[0], row)?;
            let values = match input.as_ref() {
                Value::Array(values) => values
                    .iter()
                    .map(|value| {
                        if value.is_object() {
                            value.get(member).cloned().unwrap_or(Value::Null)
                        } else {
                            value.clone()
                        }
                    })
                    .collect(),
                Value::Object(values) => values.keys().cloned().map(Value::String).collect(),
                Value::String(value) => value.chars().map(|c| json!(c.to_string())).collect(),
                value if !truth(value) => Vec::new(),
                _ => return Err("pluck input is not iterable".into()),
            };
            Owned(Value::Array(values))
        }
        "str" => {
            let value = eval_ref(arg, row)?;
            if value.is_string() {
                value
            } else {
                Owned(Value::String(string(value.into_owned())))
            }
        }
        "lower" => {
            let value = eval_ref(arg, row)?;
            let text = value.as_str().ok_or("lower requires a string")?;
            if text.is_ascii() && !text.bytes().any(|b| b.is_ascii_uppercase()) {
                value
            } else {
                Owned(Value::String(text.to_lowercase()))
            }
        }
        "or" | "and" => {
            let mut result = Borrowed(&NULL);
            for e in arg.as_array().ok_or("Boolean operator requires an array")? {
                result = eval_ref(e, row)?;
                if truth(&result) == (op == "or") {
                    break;
                }
            }
            result
        }
        "if" => {
            let a = arg
                .as_array()
                .filter(|v| v.len() == 3)
                .ok_or("if requires condition and two branches")?;
            let branch = if truth(eval_ref(&a[0], row)?.as_ref()) {
                1
            } else {
                2
            };
            eval_ref(&a[branch], row)?
        }
        "truth" | "not" => Owned(json!(truth(eval_ref(arg, row)?.as_ref()) != (op == "not"))),
        "eq" | "contains" | "starts" => {
            let a = arg
                .as_array()
                .filter(|v| v.len() == 2)
                .ok_or("Operator requires two arguments")?;
            let left = eval_ref(&a[0], row)?;
            let right = eval_ref(&a[1], row)?;
            Owned(json!(match op.as_str() {
                "eq" => left == right,
                "contains" => match left.as_ref() {
                    Value::Array(v) => v.contains(&right),
                    Value::String(s) =>
                        s.contains(right.as_str().ok_or("string contains requires string")?),
                    _ => false,
                },
                _ => left
                    .as_str()
                    .ok_or("starts requires strings")?
                    .starts_with(right.as_str().ok_or("starts requires strings")?),
            }))
        }
        "split" => {
            let a = arg
                .as_array()
                .filter(|v| v.len() == 3)
                .ok_or("split requires value, separator, index")?;
            let value = eval_ref(&a[0], row)?;
            let text = value.as_str().ok_or("split requires string")?;
            let sep = a[1]
                .as_str()
                .filter(|s| !s.is_empty())
                .ok_or("split requires nonempty separator")?;
            let n = a[2].as_u64().ok_or("split requires index")? as usize;
            Owned(
                text.splitn(2, sep)
                    .nth(n)
                    .map(|s| json!(s))
                    .unwrap_or(Value::Null),
            )
        }
        _ => Owned(eval_owned(expr, row)?),
    })
}
fn eval_owned(expr: &Value, row: &Value) -> Result<Value> {
    let Some(obj) = expr.as_object() else {
        return Ok(expr.clone());
    };
    if obj.len() != 1 {
        return Err("An expression requires exactly one operator".into());
    }
    let (op, arg) = obj.iter().next().expect("one");
    let args = arg.as_array();
    let pair = || -> Result<(Value, Value)> {
        let a = args
            .filter(|a| a.len() == 2)
            .ok_or("Operator requires two arguments")?;
        Ok((eval(&a[0], row)?, eval(&a[1], row)?))
    };
    Ok(match op.as_str() {
        "field" => {
            let path = arg.as_str().ok_or("field requires a string")?;
            let mut found = row;
            for part in path.split('.') {
                found = if let Some(values) = found.as_array() {
                    part.parse::<usize>()
                        .ok()
                        .and_then(|i| values.get(i))
                        .unwrap_or(&Value::Null)
                } else {
                    found.get(part).unwrap_or(&Value::Null)
                };
            }
            found.clone()
        }
        "literal" => arg.clone(),
        "if" => {
            let a = args
                .filter(|a| a.len() == 3)
                .ok_or("if requires condition and two branches")?;
            eval(&a[if truth(&eval(&a[0], row)?) { 1 } else { 2 }], row)?
        }
        "str" => Value::String(string(eval(arg, row)?)),
        "lower" => Value::String(
            eval(arg, row)?
                .as_str()
                .ok_or("lower requires a string")?
                .to_lowercase(),
        ),
        "integer" => json!(
            matches!(eval(arg, row)?, Value::Number(n) if !n.to_string().contains(['.', 'e', 'E']))
        ),
        "int" => {
            let v = eval(arg, row)?;
            let n = match v {
                Value::Number(n) => n.as_i64().ok_or("integer out of range")?,
                Value::String(s) => s.trim().parse().map_err(|_| "invalid integer")?,
                Value::Bool(b) => i64::from(b),
                _ => return Err("invalid integer".into()),
            };
            json!(n)
        }
        "truth" => json!(truth(&eval(arg, row)?)),
        "not" => json!(!truth(&eval(arg, row)?)),
        "or" | "and" => {
            let a = args.ok_or("Boolean operator requires an array")?;
            let mut result = Value::Null;
            for e in a {
                result = eval(e, row)?;
                if truth(&result) == (op == "or") {
                    break;
                }
            }
            result
        }
        "eq" => {
            let (a, b) = pair()?;
            json!(a == b)
        }
        "gt" | "ge" => {
            let (a, b) = pair()?;
            let ordering = match (&a, &b) {
                (Value::String(a), Value::String(b)) => a.partial_cmp(b),
                (Value::Number(a), Value::Number(b)) => a
                    .as_f64()
                    .zip(b.as_f64())
                    .and_then(|(a, b)| a.partial_cmp(&b)),
                _ => None,
            }
            .ok_or("Comparison requires matching strings or numbers")?;
            json!(if op == "gt" {
                ordering.is_gt()
            } else {
                ordering.is_ge()
            })
        }
        "contains" => {
            let (a, b) = pair()?;
            json!(match a {
                Value::Array(v) => v.contains(&b),
                Value::String(s) =>
                    s.contains(b.as_str().ok_or("string contains requires string")?),
                _ => false,
            })
        }
        "starts" => {
            let (a, b) = pair()?;
            json!(
                a.as_str()
                    .ok_or("starts requires strings")?
                    .starts_with(b.as_str().ok_or("starts requires strings")?)
            )
        }
        "split" => {
            let a = args
                .filter(|a| a.len() == 3)
                .ok_or("split requires value, separator, index")?;
            let v = eval(&a[0], row)?;
            let s = v.as_str().ok_or("split requires string")?;
            let sep = a[1]
                .as_str()
                .filter(|s| !s.is_empty())
                .ok_or("split requires nonempty separator")?;
            let n = a[2].as_u64().ok_or("split requires index")? as usize;
            // Partition once, like the usual identifier boundary convention.
            s.splitn(2, sep)
                .nth(n)
                .map(|s| json!(s))
                .unwrap_or(Value::Null)
        }
        "object" => json!(eval(arg, row)?.is_object()),
        "has" => {
            let a = args
                .filter(|a| a.len() == 2)
                .ok_or("has requires object and key")?;
            json!(
                eval(&a[0], row)?
                    .as_object()
                    .is_some_and(|m| a[1].as_str().is_some_and(|k| m.contains_key(k)))
            )
        }
        "timestamp" => {
            let value = eval(arg, row)?;
            let parsed = value.as_str().and_then(|s| {
                chrono::DateTime::parse_from_rfc3339(s)
                    .map(|t| t.timestamp_micros())
                    .ok()
                    .or_else(|| {
                        chrono::NaiveDateTime::parse_from_str(s, "%Y-%m-%dT%H:%M:%S%.f")
                            .ok()
                            .map(|t| t.and_utc().timestamp_micros())
                    })
                    .or_else(|| {
                        chrono::NaiveDate::parse_from_str(s, "%Y-%m-%d")
                            .ok()
                            .and_then(|d| d.and_hms_opt(0, 0, 0))
                            .map(|t| t.and_utc().timestamp_micros())
                    })
            });
            json!(parsed)
        }
        _ => return Err(format!("Unknown expression operator: {op}")),
    })
}
#[derive(Clone, Default)]
pub(crate) struct State {
    groups: BTreeMap<String, (i64, Value, String)>,
    rows: Vec<String>,
    buckets: BTreeMap<String, Vec<i64>>,
    count: u64,
    bounds: BTreeMap<String, i64>,
    used: u64,
    visible: BTreeSet<String>,
}
impl State {
    pub(crate) fn size(&self) -> usize {
        self.groups
            .values()
            .map(|(_, order, row)| order.to_string().len() + row.len())
            .sum::<usize>()
            + self.rows.iter().map(|row| row.len()).sum::<usize>()
    }
    fn apply(
        &mut self,
        event: &Event,
        recipe: &Recipe,
        fields: &crate::fields::Fields,
    ) -> Result<()> {
        let row = fields.read(&event.raw)?;
        self.apply_row(event.seq, &row, recipe)
    }
    fn apply_row(&mut self, seq: i64, row: &Value, recipe: &Recipe) -> Result<()> {
        let filtered = recipe
            .filter
            .as_ref()
            .map(|expr| eval_ref(expr, row))
            .transpose()?;
        if filtered.as_ref().is_some_and(|value| !truth(value)) {
            return Ok(());
        }
        self.count += 1;
        if recipe.op == "exists" || recipe.op == "count" {
            return Ok(());
        }
        let key = Value::Array(
            recipe
                .keys
                .iter()
                .map(|e| {
                    if recipe.filter.as_ref() == Some(e) {
                        Ok(filtered.as_ref().expect("filter value").as_ref().clone())
                    } else {
                        eval(e, row)
                    }
                })
                .collect::<Result<_>>()?,
        );
        if recipe.op == "bucket" {
            let encoded = serde_json::to_string(&key).map_err(|e| e.to_string())?;
            self.buckets.entry(encoded).or_default().push(seq);
            return Ok(());
        }
        let values = Value::Array(
            recipe
                .values
                .iter()
                .map(|e| {
                    if recipe.filter.as_ref() == Some(e) {
                        Ok(filtered.as_ref().expect("filter value").as_ref().clone())
                    } else {
                        eval(e, row)
                    }
                })
                .collect::<Result<_>>()?,
        );
        let summary = json!({"key":key,"value":values,"seq":seq});
        let visible = recipe
            .having
            .as_ref()
            .map(|expr| eval(expr, &summary).map(|v| truth(&v)))
            .transpose()?
            .unwrap_or(true);
        let result = summary.to_string();
        if recipe.op == "rows" {
            self.rows.push(result);
            return Ok(());
        }
        let encoded = serde_json::to_string(&key).map_err(|e| e.to_string())?;
        let order = match &recipe.order {
            Some(expr) => eval(expr, row)?,
            None => json!(seq),
        };
        let mut changed = true;
        match self.groups.get_mut(&encoded) {
            None => {
                self.groups.insert(encoded.clone(), (seq, order, result));
            }
            Some((_, best, held)) => match recipe.op.as_str() {
                "latest" => *held = result,
                "max" => {
                    let ge = match (&order, &*best) {
                        (Value::Number(a), Value::Number(b)) => a
                            .as_i64()
                            .zip(b.as_i64())
                            .map(|(a, b)| a >= b)
                            .ok_or("max requires signed integer order")?,
                        (Value::String(a), Value::String(b)) => a >= b,
                        _ => return Err("max requires matching integer/string order".into()),
                    };
                    if ge {
                        *best = order;
                        *held = result;
                    } else {
                        changed = false;
                    }
                }
                _ => {
                    changed = false;
                }
            },
        }
        if changed && recipe.having.is_some() {
            if visible {
                self.visible.insert(encoded);
            } else {
                self.visible.remove(&encoded);
            }
        }
        Ok(())
    }
    fn result(&self, recipe: &Recipe) -> Value {
        let count = if recipe.having.is_some() {
            self.visible.len()
        } else {
            self.groups.len()
        };
        if recipe.finish.as_deref() == Some("count") {
            return json!(count);
        }
        if recipe.finish.as_deref() == Some("exists") {
            return json!(count > 0);
        }
        match recipe.op.as_str() {
            "exists" => json!(self.count > 0),
            "count" => json!(self.count),
            "rows" => Value::Array(
                self.rows
                    .iter()
                    .map(|r| serde_json::from_str(r).expect("encoded answer"))
                    .collect(),
            ),
            "bucket" if recipe.select_many.is_some() => {
                let mut ids = recipe
                    .select_many
                    .iter()
                    .flatten()
                    .flat_map(|key| {
                        self.buckets
                            .get(&key.to_string())
                            .into_iter()
                            .flatten()
                            .copied()
                    })
                    .collect::<Vec<_>>();
                ids.sort_unstable();
                ids.dedup();
                json!(ids)
            }
            "bucket" => json!(
                self.buckets
                    .get(&recipe.select.as_ref().unwrap_or(&Value::Null).to_string())
                    .cloned()
                    .unwrap_or_default()
            ),
            _ => {
                let mut values: Vec<_> = if recipe.having.is_some() {
                    self.visible
                        .iter()
                        .filter_map(|key| self.groups.get(key))
                        .collect()
                } else {
                    self.groups.values().collect()
                };
                values.sort_by_key(|v| v.0);
                Value::Array(
                    values
                        .into_iter()
                        .map(|v| {
                            let mut row: Value =
                                serde_json::from_str(&v.2).expect("encoded answer");
                            if recipe.include_first {
                                row["first_seq"] = json!(v.0);
                            }
                            row
                        })
                        .collect(),
                )
            }
        }
    }
}
impl JournalIndex {
    pub fn answer(&mut self, q: &Query, recipe: &Recipe, pending: &[Value]) -> Result<Value> {
        self.answer_with_refresh(q, recipe, pending, true)
    }
    /// A bounded hot snapshot may reuse membership loaded by its watermark read.
    pub fn answer_with_refresh(
        &mut self,
        q: &Query,
        recipe: &Recipe,
        pending: &[Value],
        refresh: bool,
    ) -> Result<Value> {
        if ![
            "rows", "first", "latest", "max", "set", "count", "exists", "bucket",
        ]
        .contains(&recipe.op.as_str())
        {
            return Err("Unknown answer operation".into());
        }
        if (recipe.having.is_some() || recipe.finish.is_some())
            && !["first", "latest", "max", "set"].contains(&recipe.op.as_str())
        {
            return Err("having/finish require a grouped answer".into());
        }
        if recipe
            .finish
            .as_ref()
            .is_some_and(|op| !["count", "exists"].contains(&op.as_str()))
        {
            return Err("Unknown answer finish".into());
        }
        if refresh || !q.hot || q.max_seq.is_none_or(|upper| upper > self.last_seq) {
            self.refresh()?;
        }
        self.answer_clock = self.answer_clock.wrapping_add(1);
        // Only monotone hot membership is maintained here. Arbitrary bounded
        // snapshots still use the exact one-shot query path.
        let cached = recipe.cache
            && (q.hot || (q.archive && q.since_ts.is_none() && q.until_ts.is_none()))
            && q.kinds.is_some()
            && q.seqs.is_none()
            && q.head.is_none()
            && q.tail.is_none();
        let mut base = q.clone();
        base.max_seq = None;
        base.kind_max_seq.clear();
        let mut normalized = recipe.clone();
        normalized.select = None;
        normalized.select_many = None;
        let signature = serde_json::to_string(&(&base, normalized)).map_err(|e| e.to_string())?;
        let bounds: BTreeMap<_, _> = q
            .kinds
            .iter()
            .flatten()
            .map(|kind| {
                let upper = q
                    .kind_max_seq
                    .get(kind)
                    .copied()
                    .unwrap_or(i64::MAX)
                    .min(q.max_seq.unwrap_or(i64::MAX))
                    .min(self.last_seq);
                (kind.clone(), upper)
            })
            .collect();
        let mut state = if cached {
            self.answers.remove(&signature).unwrap_or_default()
        } else {
            State::default()
        };
        if bounds
            .iter()
            .any(|(k, n)| state.bounds.get(k).is_some_and(|old| n < old))
        {
            state = State::default();
        }
        let mut tail = q.clone();
        for (kind, seq) in &state.bounds {
            tail.kind_min_seq
                .entry(kind.clone())
                .and_modify(|n| *n = (*n).max(seq + 1))
                .or_insert(seq + 1);
        }
        if cached && !state.bounds.is_empty() {
            tail.min_seq = Some(
                tail.min_seq
                    .unwrap_or(i64::MIN)
                    .max(state.bounds.values().min().unwrap() + 1),
            );
        }
        let (tail, residual) = if self.normalized.is_some() {
            filter::prepare(&tail, recipe.filter.as_ref())
        } else {
            (tail, recipe.filter.clone())
        };
        let mut execution = recipe.clone();
        // Deferred rows have independent eligibility and retain the original
        // predicate. Header predicates are exact only for stored membership.
        if pending.is_empty() {
            execution.filter = residual;
        }
        let mut input_recipe = execution.clone();
        input_recipe.having = None;
        input_recipe.select = None;
        input_recipe.select_many = None;
        let fields = crate::fields::Fields::expressions(
            &serde_json::to_value(input_recipe).map_err(|e| e.to_string())?,
            "field",
        );
        if cached && state.bounds == bounds {
            // Deferred rows below still receive a fresh overlay.
        } else if self.normalized.is_some() && tail.hot && !tail.archive && !tail.archive_only {
            let mut cursor = self.cursor(&tail)?;
            let mut selected = fields.clone();
            selected.add("seq");
            if latest::eligible(&execution) {
                latest::fold(&mut state, &mut cursor, &execution, &selected)?;
            } else {
                for start in (0..cursor.len()).step_by(2048) {
                    let end = (start + 2048).min(cursor.len());
                    for event in cursor.read_fields(start, end, &selected)? {
                        state.apply_row(
                            event["seq"].as_i64().ok_or("missing sequence")?,
                            &event,
                            &execution,
                        )?;
                    }
                }
            }
        } else if self.normalized.is_some()
            && tail.head.is_none()
            && tail.tail.is_none()
            && tail.seqs.is_none()
        {
            let mut stream =
                crate::normalized::Snapshot::open(&self.root, tail, self.cutoff.clone())?;
            if let Some(source) = &self.normalized {
                stream.share_dictionary(&source.borrow());
            }
            let mut selected = fields.clone();
            selected.add("seq");
            selected.add("ts");
            loop {
                let events = stream.read_selected(2048, Some(&selected))?;
                if events.is_empty() {
                    break;
                }
                for event in events {
                    state.apply_row(
                        event["seq"].as_i64().ok_or("missing sequence")?,
                        &event,
                        &execution,
                    )?;
                }
            }
        } else if !tail.hot
            && tail.since_ts.is_none()
            && tail.until_ts.is_none()
            && tail.head.is_none()
            && tail.tail.is_none()
            && tail.seqs.is_none()
        {
            let mut stream = crate::stream::Stream::open(&self.root, tail)?;
            loop {
                let events = stream.read(2048)?;
                if events.is_empty() {
                    break;
                }
                for event in events {
                    state.apply(&event, &execution, &fields)?;
                }
            }
        } else {
            let events = if cached {
                self.hot_matches(&tail)?
            } else {
                self.query(q)?
            };
            for event in events {
                state.apply(&event, &execution, &fields)?;
            }
        }
        state.bounds = bounds;
        state.used = self.answer_clock;
        // Deferred rows are a temporary overlay, never part of durable state.
        if pending.is_empty() {
            let result = state.result(recipe);
            if cached {
                self.evict_answer();
                self.answers.insert(signature, state);
            }
            return Ok(result);
        }
        let mut overlay = state.clone();
        if cached {
            self.evict_answer();
            self.answers.insert(signature, state);
        }
        let mut pending: Vec<Arc<Event>> = pending
            .iter()
            .map(|v| Event::parse(serde_json::to_string(v).map_err(|e| e.to_string())?))
            .collect::<Result<_>>()?;
        pending.sort_by_key(|e| e.seq);
        for event in pending {
            overlay.apply(&event, recipe, &fields)?;
        }
        Ok(overlay.result(recipe))
    }
    fn evict_answer(&mut self) {
        if self.answers.len() >= 256
            && let Some(key) = self
                .answers
                .iter()
                .min_by_key(|(_, state)| state.used)
                .map(|(key, _)| key.clone())
        {
            self.answers.remove(&key);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn borrowed_evaluation_keeps_values_and_failures() {
        for row in [
            json!({"payload":{"task":"P::T","zero":0},"elements":["E"]}),
            json!({"payload":null}),
            json!({}),
        ] {
            let id = json!({"str":{"or":[{"field":"payload.task"},""]}});
            for expr in [
                id.clone(),
                json!({"split":[id,"::",0]}),
                json!({"contains":[{"field":"elements"},"E"]}),
                json!({"if":[{"field":"payload"},{"field":"payload.zero"},null]}),
                json!({"or":[]}),
                json!({"str":null}),
                json!({"starts":[{"field":"payload.task"},"P"]}),
                json!({"and":[false,{"int":"bad"}]}),
            ] {
                assert_eq!(eval(&expr, &row), eval_owned(&expr, &row), "{expr}");
            }
        }
    }
    #[test]
    fn expressions_preserve_fallback_and_partition() {
        let row = json!({"payload":{"task":"A::B::C","zero":0},"elements":["X"]});
        assert_eq!(
            eval(&json!({"split":[{"field":"payload.task"},"::",1]}), &row).unwrap(),
            json!("B::C")
        );
        assert_eq!(
            eval(&json!({"or":[{"field":"payload.zero"},"fallback"]}), &row).unwrap(),
            json!("fallback")
        );
        assert_eq!(
            eval(&json!({"contains":[{"field":"elements"},"X"]}), &row).unwrap(),
            json!(true)
        );
        assert!(eval(&json!({"unknown":0}), &row).is_err());
        let pluck = json!({"pluck":[{"field":"items"},"path"]});
        for (items, expected) in [
            (
                json!([{"path":"a","unused":42},{"path":{"nested":true}},"b",null,[1,2],false,{},0]),
                json!(["a",{"nested":true},"b",null,[1,2],false,null,0]),
            ),
            (json!("\u{42f}🦀"), json!(["\u{42f}", "🦀"])),
            (json!({"a":0,"b":1}), json!(["a", "b"])),
            (Value::Null, json!([])),
            (json!(0), json!([])),
        ] {
            assert_eq!(eval(&pluck, &json!({"items":items})).unwrap(), expected);
        }
        assert!(eval(&pluck, &json!({"items":42})).is_err());
    }
    #[test]
    fn integer_type_guard_keeps_text_and_fractional_values_for_the_owner() {
        for (raw, expected) in [
            ("123456789012345678901234567890", true),
            ("-12", true),
            ("1.25", false),
            ("1e30", false),
            ("\"123\"", false),
            ("\"bad\"", false),
            ("true", false),
        ] {
            let row: Value = serde_json::from_str(&format!("{{\"n\":{raw}}}")).unwrap();
            assert_eq!(
                eval(&json!({"integer":{"field":"n"}}), &row).unwrap(),
                expected
            );
        }
        assert_eq!(
            eval(&json!({"lower":"PLANNER"}), &Value::Null).unwrap(),
            "planner"
        );
        assert!(eval(&json!({"lower":123}), &Value::Null).is_err());
    }
    #[test]
    fn answers_are_small_and_pending_is_ephemeral() {
        let root = std::env::temp_dir().join(format!("native-answer-{}", crate::next_generation()));
        std::fs::create_dir_all(&root).unwrap();
        let mut index = JournalIndex::open(&root).unwrap();
        let pending = vec![
            json!({"seq":1,"ts":"2999-01-01T00:00:00Z","kind":"sample","payload":{"key":"a","rank":3}}),
            json!({"seq":2,"ts":"2999-01-01T00:00:00Z","kind":"sample","payload":{"key":"a","rank":1}}),
        ];
        let recipe:Recipe=serde_json::from_value(json!({"op":"max","keys":[{"field":"payload.key"}],"values":[{"field":"payload.rank"}],"order":{"field":"payload.rank"}})).unwrap();
        let result = index.answer(&Query::default(), &recipe, &pending).unwrap();
        assert_eq!(result.as_array().unwrap().len(), 1);
        assert_eq!(result[0]["seq"], 1);
        assert_eq!(
            index.answer(&Query::default(), &recipe, &[]).unwrap(),
            json!([])
        );
        for (op, want) in [("count", json!(2)), ("exists", json!(true))] {
            let recipe: Recipe = serde_json::from_value(json!({"op":op})).unwrap();
            assert_eq!(
                index.answer(&Query::default(), &recipe, &pending).unwrap(),
                want
            );
        }
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn incremental_answers_obey_snapshot_bounds_and_invalidation() {
        let root =
            std::env::temp_dir().join(format!("incremental-answer-{}", crate::next_generation()));
        std::fs::create_dir_all(root.join("runtime")).unwrap();
        let db = rusqlite::Connection::open(root.join("runtime/events.db")).unwrap();
        db.execute_batch("CREATE TABLE journal_events(seq INTEGER PRIMARY KEY,ts TEXT,data TEXT)")
            .unwrap();
        let append = |seq: i64, kind: &str| {
            db.execute(
                "INSERT INTO journal_events VALUES(?,'2999',?)",
                rusqlite::params![
                    seq,
                    json!({"seq":seq,"ts":"2999","kind":kind,"payload":{"key":"a"}}).to_string()
                ],
            )
            .unwrap();
        };
        append(1, "a");
        append(2, "b");
        let mut index = JournalIndex::open_at(&root, "2000".into()).unwrap();
        let recipe: Recipe =
            serde_json::from_value(json!({"op":"latest","keys":[{"field":"kind"}]})).unwrap();
        let mut q = Query {
            hot: true,
            kinds: Some(vec!["a".into(), "b".into()]),
            ..Default::default()
        };
        let first = index.answer(&q, &recipe, &[]).unwrap();
        assert_eq!(index.answer(&q, &recipe, &[]).unwrap(), first);
        append(3, "a");
        q.kind_max_seq.insert("a".into(), 1);
        assert_eq!(index.answer(&q, &recipe, &[]).unwrap(), first);
        q.kind_max_seq.clear();
        let advanced = index.answer(&q, &recipe, &[]).unwrap();
        assert_eq!(advanced[0]["seq"], 3);
        q.max_seq = Some(2);
        assert_eq!(index.answer(&q, &recipe, &[]).unwrap(), first);
        q.max_seq = None;
        assert_eq!(index.answer(&q, &recipe, &[]).unwrap(), advanced);
        db.execute("DELETE FROM journal_events WHERE seq>1", [])
            .unwrap();
        assert_eq!(
            index
                .answer(&q, &recipe, &[])
                .unwrap()
                .as_array()
                .unwrap()
                .len(),
            1
        );
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn grouped_visibility_and_selected_partitions_overlay_pending() {
        let root =
            std::env::temp_dir().join(format!("answer-visible-{}", crate::next_generation()));
        std::fs::create_dir_all(&root).unwrap();
        let mut index = JournalIndex::open(&root).unwrap();
        let rows = vec![
            json!({"seq":1,"ts":"2999","kind":"sample","payload":{"key":"a","live":true}}),
            json!({"seq":2,"ts":"2999","kind":"sample","payload":{"key":"b","live":false}}),
            json!({"seq":3,"ts":"2999","kind":"sample","payload":{"key":"a","live":false}}),
        ];
        let mut recipe:Recipe=serde_json::from_value(json!({"op":"latest","keys":[{"field":"payload.key"}],"values":[{"field":"payload.live"}],"having":{"field":"value.0"},"finish":"count"})).unwrap();
        assert_eq!(
            index
                .answer(&Query::default(), &recipe, &rows[..2])
                .unwrap(),
            json!(1)
        );
        assert_eq!(
            index.answer(&Query::default(), &recipe, &rows).unwrap(),
            json!(0)
        );
        recipe.finish = None;
        assert_eq!(
            index
                .answer(&Query::default(), &recipe, &rows[..2])
                .unwrap()[0]["key"],
            json!(["a"])
        );
        recipe.op = "first".into();
        recipe.finish = Some("count".into());
        assert_eq!(
            index.answer(&Query::default(), &recipe, &rows).unwrap(),
            json!(1)
        );
        let mut bucket: Recipe = serde_json::from_value(
            json!({"op":"bucket","keys":[{"field":"payload.key"}],"select":["a"]}),
        )
        .unwrap();
        assert_eq!(
            index.answer(&Query::default(), &bucket, &rows).unwrap(),
            json!([1, 3])
        );
        bucket.select = Some(json!(["b"]));
        assert_eq!(
            index.answer(&Query::default(), &bucket, &rows).unwrap(),
            json!([2])
        );
        bucket.select_many = Some(vec![json!(["b"]), json!(["a"]), json!(["b"])]);
        assert_eq!(
            index.answer(&Query::default(), &bucket, &rows).unwrap(),
            json!([1, 2, 3])
        );
        std::fs::remove_dir_all(root).unwrap();
    }
}
