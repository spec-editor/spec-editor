//! Small declarative keyed projections; domain recipes live with their consumer.
use crate::{Event, JournalIndex, Query, Result, extract};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::HashMap;
#[derive(Clone, Deserialize, Serialize)]
pub struct Recipe {
    pub initial: Value,
    pub rules: Vec<Rule>,
    /// Whether duplicate or already-folded sequence values are skipped.
    /// Events are always folded in canonical sequence order.
    #[serde(default = "default_monotonic")]
    pub monotonic_seq: bool,
    /// Equal update keys identify independent cells. Events for each key retain
    /// public input order; keys can fold concurrently without associative sums.
    #[serde(default)]
    pub partition: Option<Value>,
}
fn default_monotonic() -> bool {
    true
}
#[derive(Clone, Deserialize, Serialize)]
pub struct Rule {
    pub when: Value,
    pub updates: Vec<Update>,
    #[serde(default)]
    pub stop: bool,
}
#[derive(Clone, Deserialize, Serialize)]
pub struct Update {
    pub table: String,
    pub key: Value,
    pub value: Value,
    pub op: String,
    #[serde(default)]
    pub each: Option<String>,
    #[serde(default)]
    pub allow_empty: bool,
}
#[derive(Clone)]
pub struct Projection {
    pub state: Value,
    pub seq: i64,
}
fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(v) => *v,
        Value::Number(v) => v.as_f64() != Some(0.0),
        Value::String(v) => !v.is_empty(),
        Value::Array(v) => !v.is_empty(),
        Value::Object(v) => !v.is_empty(),
    }
}
fn text(v: &Value) -> String {
    match v {
        Value::Null => "None".into(),
        Value::String(v) => v.clone(),
        Value::Bool(v) => if *v { "True" } else { "False" }.into(),
        _ => v.to_string(),
    }
}
pub fn evaluate(expr: &Value, event: &Value, item: &Value) -> Value {
    let Some(obj) = expr.as_object() else {
        return expr.clone();
    };
    if let Some(v) = obj.get("const") {
        return v.clone();
    }
    if let Some(path) = obj.get("field").and_then(Value::as_str) {
        let mut found = event;
        for part in path.split('.') {
            found = found.get(part).unwrap_or(&Value::Null);
        }
        return found.clone();
    }
    if let Some(path) = obj.get("path").and_then(Value::as_str) {
        if path == "$item" {
            return item.clone();
        }
        return extract(event, &[path.into()]);
    }
    if let Some(values) = obj.get("coalesce").and_then(Value::as_array) {
        return values
            .iter()
            .map(|v| evaluate(v, event, item))
            .find(truthy)
            .unwrap_or(Value::Null);
    }
    if let Some(values) = obj.get("array").and_then(Value::as_array) {
        return values
            .iter()
            .map(|v| evaluate(v, event, item))
            .collect::<Vec<_>>()
            .into();
    }
    if let Some(value) = obj.get("str") {
        return text(&evaluate(value, event, item)).into();
    }
    for (name, float) in [("int", false), ("float", true)] {
        if let Some(expr) = obj.get(name) {
            let v = evaluate(expr, event, item);
            if float {
                return json!(
                    v.as_f64()
                        .unwrap_or_else(|| if v == true { 1. } else { 0. })
                );
            }
            if v.is_i64() || v.is_u64() {
                return v;
            }
            if let Some(n) = v.as_f64() {
                // Reject out-of-range casts rather than silently saturating.
                return if n >= i64::MIN as f64 && n < (i64::MAX as f64) {
                    json!(n as i64)
                } else {
                    Value::Null
                };
            }
            return json!(if v == true { 1 } else { 0 });
        }
    }
    if let Some(values) = obj.get("concat").and_then(Value::as_array) {
        return values
            .iter()
            .map(|v| text(&evaluate(v, event, item)))
            .collect::<String>()
            .into();
    }
    if let Some(values) = obj.get("split").and_then(Value::as_array) {
        let value = text(&evaluate(&values[0], event, item));
        return value
            .split(values[1].as_str().unwrap_or(""))
            .nth(values[2].as_u64().unwrap_or(0) as usize)
            .unwrap_or("")
            .into();
    }
    if let Some(values) = obj.get("if").and_then(Value::as_array) {
        return evaluate(
            &values[if truthy(&evaluate(&values[0], event, item)) {
                1
            } else {
                2
            }],
            event,
            item,
        );
    }
    if let Some(values) = obj.get("eq").and_then(Value::as_array) {
        return (evaluate(&values[0], event, item) == evaluate(&values[1], event, item)).into();
    }
    if let Some(values) = obj.get("contains").and_then(Value::as_array) {
        return text(&evaluate(&values[0], event, item))
            .contains(&text(&evaluate(&values[1], event, item)))
            .into();
    }
    if let Some(values) = obj.get("starts").and_then(Value::as_array) {
        return text(&evaluate(&values[0], event, item))
            .starts_with(&text(&evaluate(&values[1], event, item)))
            .into();
    }
    if let Some(values) = obj.get("in").and_then(Value::as_array) {
        let value = evaluate(&values[0], event, item);
        return evaluate(&values[1], event, item)
            .as_array()
            .is_some_and(|v| v.contains(&value))
            .into();
    }
    if let Some(value) = obj.get("truthy") {
        return truthy(&evaluate(value, event, item)).into();
    }
    if let Some(value) = obj.get("not") {
        return (!truthy(&evaluate(value, event, item))).into();
    }
    if let Some(values) = obj.get("all").and_then(Value::as_array) {
        return values
            .iter()
            .all(|v| truthy(&evaluate(v, event, item)))
            .into();
    }
    if let Some(values) = obj.get("any").and_then(Value::as_array) {
        return values
            .iter()
            .any(|v| truthy(&evaluate(v, event, item)))
            .into();
    }
    Value::Null
}
fn ignored_kinds(
    store: &crate::storage::Store,
    recipe: &Recipe,
) -> Result<(
    std::collections::HashSet<i64>,
    std::collections::HashSet<String>,
)> {
    let mut ignored = std::collections::HashSet::new();
    let mut names = std::collections::HashSet::new();
    let prefix = recipe
        .rules
        .iter()
        .take_while(|r| crate::fields::Fields::expressions(&r.when, "path").depends_only("kind"))
        .collect::<Vec<_>>();
    if prefix.is_empty() {
        return Ok((ignored, names));
    }
    let mut query = store
        .conn
        .prepare_cached("SELECT id,name FROM kinds")
        .map_err(|e| e.to_string())?;
    for row in query
        .query_map([], |r| Ok((r.get::<_, i64>(0)?, r.get::<_, String>(1)?)))
        .map_err(|e| e.to_string())?
    {
        let (id, kind) = row.map_err(|e| e.to_string())?;
        let event = json!({"kind":kind});
        for rule in &prefix {
            if truthy(&evaluate(&rule.when, &event, &Value::Null)) {
                if !rule.updates.is_empty() {
                    break;
                }
                if rule.stop {
                    ignored.insert(id);
                    names.insert(kind.clone());
                    break;
                }
            }
        }
    }
    Ok((ignored, names))
}
fn apply(
    state: &mut Value,
    event: &Event,
    recipe: &Recipe,
    fields: &crate::fields::Fields,
) -> Result<()> {
    let value = fields.read(&event.raw)?;
    apply_value(state, &value, recipe, event.seq)
}
fn apply_value(state: &mut Value, value: &Value, recipe: &Recipe, seq: i64) -> Result<()> {
    for rule in &recipe.rules {
        if !truthy(&evaluate(&rule.when, value, &Value::Null)) {
            continue;
        }
        for update in &rule.updates {
            let items = if let Some(path) = &update.each {
                extract(value, std::slice::from_ref(path))
                    .as_array()
                    .cloned()
                    .unwrap_or_default()
            } else {
                vec![Value::Null]
            };
            for item in items {
                let key = evaluate(&update.key, value, &item);
                if !update.allow_empty && !truthy(&key) {
                    continue;
                }
                let key = text(&key);
                let next = evaluate(&update.value, value, &item);
                let table = state
                    .as_object_mut()
                    .ok_or("Projection state must be an object")?
                    .entry(&update.table)
                    .or_insert_with(|| json!({}))
                    .as_object_mut()
                    .ok_or("Projection tables must be objects")?;
                match update.op.as_str() {
                    "latest" => {
                        table.insert(key, next);
                    }
                    "first" => {
                        table.entry(key).or_insert(next);
                    }
                    "count" => {
                        let n = table.get(&key).and_then(Value::as_u64).unwrap_or(0);
                        table.insert(key, json!(n + 1));
                    }
                    "sum" | "sum_int" => {
                        let old = table.get(&key).cloned().unwrap_or_else(|| json!(0));
                        table.insert(key, add_numbers(&old, &next, update.op == "sum_int")?);
                    }
                    "arg_max" => {
                        if arg_max_replace(table.get(&key), &next)? {
                            table.insert(key, next);
                        }
                    }
                    "transition" => {
                        // A consumer-supplied state machine: [initial, next,
                        // allowed [from,to] pairs]. Rejections are data, leaving
                        // diagnostics and policy with the Source consumer.
                        let spec = next
                            .as_array()
                            .filter(|v| v.len() == 3)
                            .ok_or("transition requires [initial,next,allowed]")?;
                        let allowed = spec[2]
                            .as_array()
                            .ok_or("transition edges must be an array")?;
                        let cell = table
                            .entry(key)
                            .or_insert_with(|| json!({"value":spec[0],"rejected":[]}));
                        let old = cell
                            .get("value")
                            .ok_or("transition state requires value")?
                            .clone();
                        if allowed.iter().any(|edge| *edge == json!([old, spec[1]])) {
                            cell["value"] = spec[1].clone();
                        } else {
                            cell.get_mut("rejected")
                                .and_then(Value::as_array_mut)
                                .ok_or("transition state requires rejected array")?
                                .push(json!([seq, old, spec[1]]));
                        }
                    }
                    "set" => {
                        let values = table
                            .entry(key)
                            .or_insert_with(|| json!([]))
                            .as_array_mut()
                            .ok_or("Set table must contain arrays")?;
                        if !values.contains(&next) {
                            values.push(next);
                        }
                    }
                    _ => return Err("Unknown projection update operation".into()),
                }
            }
        }
        if rule.stop {
            break;
        }
    }
    state["last_seq"] = json!(seq);
    Ok(())
}

fn add_numbers(a: &Value, b: &Value, integers: bool) -> Result<Value> {
    if let (Some(a), Some(b)) = (a.as_i64(), b.as_i64()) {
        return a
            .checked_add(b)
            .map(|v| json!(v))
            .ok_or("Projection integer sum overflow".into());
    }
    if let (Some(a), Some(b)) = (a.as_u64(), b.as_u64()) {
        return a
            .checked_add(b)
            .map(|v| json!(v))
            .ok_or("Projection integer sum overflow".into());
    }
    if integers {
        return Err("Integer projection sum requires bounded integers".into());
    }
    let a = a.as_f64().ok_or("Projection sum requires numbers")?;
    let b = b.as_f64().ok_or("Projection sum requires numbers")?;
    serde_json::Number::from_f64(a + b)
        .map(Value::Number)
        .ok_or("Projection float sum is not finite".into())
}

// [rank, value], first wins ties. Integer ranks compare without f64 conversion.
fn arg_max_replace(old: Option<&Value>, next: &Value) -> Result<bool> {
    let candidate = next
        .as_array()
        .filter(|a| a.len() == 2)
        .ok_or("arg_max requires [rank,value]")?;
    let Some(old) = old else {
        return Ok(true);
    };
    let previous = old
        .as_array()
        .filter(|a| a.len() == 2)
        .ok_or("arg_max requires [rank,value]")?;
    let (a, b) = (&candidate[0], &previous[0]);
    if let (Some(a), Some(b)) = (a.as_str(), b.as_str()) {
        return Ok(a > b);
    }
    let integer = |v: &Value| {
        v.as_i64()
            .map(i128::from)
            .or_else(|| v.as_u64().map(i128::from))
    };
    if let (Some(a), Some(b)) = (integer(a), integer(b)) {
        return Ok(a > b);
    }
    Err("arg_max ranks require comparable strings or integers".into())
}

/// A table with one associative operation can merge page partials in public
/// input order. Mixed operations and malformed initial tables keep serial apply.
fn partial_operations(
    recipe: &Recipe,
    state: &Value,
) -> Option<std::collections::BTreeMap<String, String>> {
    let mut operations = std::collections::BTreeMap::new();
    state.as_object()?;
    for rule in &recipe.rules {
        for update in &rule.updates {
            if !matches!(
                update.op.as_str(),
                "first" | "latest" | "count" | "set" | "sum_int" | "arg_max"
            ) {
                return None;
            }
            if let Some(previous) = operations.insert(update.table.clone(), update.op.clone())
                && previous != update.op
            {
                return None;
            }
            if let Some(table) = state.get(&update.table) {
                let table = table.as_object()?;
                if update.op == "set" && table.values().any(|v| !v.is_array()) {
                    return None;
                }
            }
        }
    }
    Some(operations)
}

fn merge_partial(
    state: &mut Value,
    partial: Value,
    operations: &std::collections::BTreeMap<String, String>,
) -> Result<()> {
    let last = partial["last_seq"].clone();
    for (name, values) in partial
        .as_object()
        .ok_or("Projection state must be an object")?
    {
        if name == "last_seq" {
            continue;
        }
        let op = operations.get(name).ok_or("Missing projection operation")?;
        let table = state
            .as_object_mut()
            .ok_or("Projection state must be an object")?
            .entry(name)
            .or_insert_with(|| json!({}))
            .as_object_mut()
            .ok_or("Projection tables must be objects")?;
        for (key, value) in values
            .as_object()
            .ok_or("Projection tables must be objects")?
        {
            match op.as_str() {
                "first" => {
                    table.entry(key).or_insert_with(|| value.clone());
                }
                "latest" => {
                    table.insert(key.clone(), value.clone());
                }
                "count" => {
                    let n = table.get(key).and_then(Value::as_u64).unwrap_or(0);
                    table.insert(
                        key.clone(),
                        json!(n.wrapping_add(value.as_u64().ok_or("Invalid partial count")?)),
                    );
                }
                "sum_int" => {
                    let old = table.get(key).cloned().unwrap_or_else(|| json!(0));
                    table.insert(key.clone(), add_numbers(&old, value, true)?);
                }
                "arg_max" => {
                    if arg_max_replace(table.get(key), value)? {
                        table.insert(key.clone(), value.clone());
                    }
                }
                "set" => {
                    let current = table
                        .entry(key)
                        .or_insert_with(|| json!([]))
                        .as_array_mut()
                        .ok_or("Set table must contain arrays")?;
                    for v in value.as_array().ok_or("Set table must contain arrays")? {
                        if !current.contains(v) {
                            current.push(v.clone());
                        }
                    }
                }
                _ => return Err("Unknown projection update operation".into()),
            }
        }
    }
    state["last_seq"] = last;
    Ok(())
}

fn fold_keyed_wave(
    projection: &mut Projection,
    recipe: &Recipe,
    fields: &crate::fields::Fields,
    pages: Vec<Vec<Value>>,
    count: usize,
) -> Result<()> {
    use rayon::prelude::*;
    let partition = recipe.partition.as_ref().ok_or("missing fold partition")?;
    let mut tables = std::collections::BTreeSet::new();
    for rule in &recipe.rules {
        for update in &rule.updates {
            if update.key != *partition || update.each.is_some() {
                return Err("Keyed folds require identical update keys without each".into());
            }
            tables.insert(update.table.as_str());
        }
    }
    let initial_seq = projection.seq;
    let mut grouped = std::collections::BTreeMap::<String, Vec<Value>>::new();
    for row in pages.into_iter().flatten() {
        let seq = row
            .as_i64()
            .or_else(|| row["seq"].as_i64())
            .ok_or("missing sequence")?;
        if recipe.monotonic_seq && seq <= projection.seq {
            continue;
        }
        projection.seq = seq;
        if row.is_number() {
            continue;
        }
        grouped
            .entry(text(&evaluate(partition, &row, &Value::Null)))
            .or_default()
            .push(row);
    }
    let mut shards = Vec::with_capacity(grouped.len());
    for (key, rows) in grouped {
        let mut state = json!({"last_seq":initial_seq});
        for name in &tables {
            if let Some(table) = projection.state.get_mut(*name) {
                let table = table
                    .as_object_mut()
                    .ok_or("Projection tables must be objects")?;
                if let Some(value) = table.remove(&key) {
                    state[*name] = json!({key.clone():value});
                }
            }
        }
        shards.push((state, rows));
    }
    if count == 1 || shards.len() < 2 {
        for (state, rows) in &mut shards {
            for row in rows.drain(..) {
                apply_value(
                    state,
                    &fields.select(&row)?,
                    recipe,
                    row["seq"].as_i64().ok_or("missing sequence")?,
                )?;
            }
        }
    } else {
        crate::parallel::pool(count)?.install(|| {
            shards
                .par_iter_mut()
                .try_for_each(|(state, rows)| -> Result<()> {
                    for row in rows.drain(..) {
                        apply_value(
                            state,
                            &fields.select(&row)?,
                            recipe,
                            row["seq"].as_i64().ok_or("missing sequence")?,
                        )?;
                    }
                    Ok(())
                })
        })?;
    }
    for (state, _) in shards {
        let Value::Object(state) = state else {
            return Err("Projection state must be an object".into());
        };
        for (name, values) in state {
            if name == "last_seq" {
                continue;
            }
            let table = projection
                .state
                .as_object_mut()
                .ok_or("Projection state must be an object")?
                .entry(name)
                .or_insert_with(|| json!({}))
                .as_object_mut()
                .ok_or("Projection tables must be objects")?;
            let Value::Object(values) = values else {
                return Err("Projection tables must be objects".into());
            };
            for (key, value) in values {
                table.insert(key, value);
            }
        }
    }
    projection.state["last_seq"] = json!(projection.seq);
    Ok(())
}

#[cfg(test)]
fn apply_rows(
    projection: &mut Projection,
    recipe: &Recipe,
    fields: &crate::fields::Fields,
    rows: Vec<Value>,
) -> Result<()> {
    apply_rows_ignoring(
        projection,
        recipe,
        fields,
        rows,
        &std::collections::HashSet::new(),
    )
}

fn apply_rows_ignoring(
    projection: &mut Projection,
    recipe: &Recipe,
    fields: &crate::fields::Fields,
    rows: Vec<Value>,
    ignored: &std::collections::HashSet<String>,
) -> Result<()> {
    for row in rows {
        if let Some(seq) = row.as_i64() {
            // Private normalized pages encode proven no-op rows as sequences.
            // Preserve the original backward-sequence guard and final watermark.
            if !recipe.monotonic_seq || seq > projection.seq {
                projection.seq = seq;
                projection.state["last_seq"] = json!(seq);
            }
            continue;
        }
        let seq = row["seq"].as_i64().ok_or("missing sequence")?;
        if recipe.monotonic_seq && seq <= projection.seq {
            continue;
        }
        if row["kind"]
            .as_str()
            .is_some_and(|kind| ignored.contains(kind))
        {
            // The kind-only prefix proved there can be no update before stop.
            projection.state["last_seq"] = json!(seq);
        } else {
            apply_value(&mut projection.state, &fields.select(&row)?, recipe, seq)?;
        }
        projection.seq = seq;
    }
    Ok(())
}
pub fn fold_values(recipe: &Recipe, mut state: Value, mut events: Vec<Value>) -> Result<Value> {
    events.sort_by_key(|event| event.get("seq").and_then(Value::as_i64).unwrap_or(0));
    let fields = crate::fields::Fields::expressions(
        &serde_json::to_value(recipe).map_err(|e| e.to_string())?,
        "path",
    );
    if recipe.partition.is_some() {
        let count = crate::parallel::threads()?;
        let seq = state.get("last_seq").and_then(Value::as_i64).unwrap_or(0);
        let mut projection = Projection { state, seq };
        let mut events = events.into_iter();
        loop {
            let page = events
                .by_ref()
                .take(count * crate::parallel::PAGE)
                .map(|value| {
                    Event::parse(value.to_string())?;
                    Ok(value)
                })
                .collect::<Result<Vec<_>>>()?;
            if page.is_empty() {
                break;
            }
            fold_keyed_wave(&mut projection, recipe, &fields, vec![page], count)?;
        }
        return Ok(projection.state);
    }
    for value in events {
        let event = Event::parse(serde_json::to_string(&value).map_err(|e| e.to_string())?)?;
        if recipe.monotonic_seq
            && event.seq <= state.get("last_seq").and_then(Value::as_i64).unwrap_or(0)
        {
            continue;
        }
        apply(&mut state, &event, recipe, &fields)?;
    }
    Ok(state)
}
pub fn project(
    index: &mut JournalIndex,
    cache: &mut HashMap<String, Projection>,
    recipe: &Recipe,
    initial: Option<Value>,
    query: &Query,
) -> Result<Value> {
    let fields = crate::fields::Fields::expressions(
        &serde_json::to_value(recipe).map_err(|e| e.to_string())?,
        "path",
    );
    let signature = serde_json::to_string(&(recipe, query)).map_err(|e| e.to_string())?;
    let explicit = initial.is_some();
    let cached = cache.remove(&signature);
    let mut projection = if let Some(state) = initial {
        let seq = state.get("last_seq").and_then(Value::as_i64).unwrap_or(0);
        Projection { state, seq }
    } else {
        cached.unwrap_or_else(|| {
            let state = recipe.initial.clone();
            let seq = state.get("last_seq").and_then(Value::as_i64).unwrap_or(0);
            Projection { state, seq }
        })
    };
    let last = index.last_seq()?;
    if last < projection.seq {
        projection = Projection {
            state: recipe.initial.clone(),
            seq: 0,
        };
    }
    let mut tail = query.clone();
    // Projection semantics are independent of the reader's display ordering.
    // A late spill may have an old timestamp; cold and incremental folds must
    // still observe every transition in the same durable sequence order.
    tail.sequence_order = true;
    tail.min_seq = Some(query.min_seq.unwrap_or(i64::MIN).max(projection.seq + 1));
    if projection.seq > 0 {
        tail.since_ts = None;
    }
    tail.head = None;
    tail.tail = None;
    let mut read_time = std::time::Duration::ZERO;
    let mut apply_time = std::time::Duration::ZERO;
    let mut row_count = 0u64;
    let mut scan_threads = 1;
    let mut scan_watermark = None;
    let mut partials = false;
    if let Some(store) = &index.normalized {
        let mut selected = fields.clone();
        selected.add("seq");
        selected.add("ts");
        selected.add("kind");
        let (ignored, ignored_names) = ignored_kinds(&store.borrow(), recipe)?;
        let count = crate::parallel::threads()?;
        let broad = last.saturating_sub(tail.min_seq.unwrap_or(0)) >= 32768;
        let started = std::time::Instant::now();
        let scan = if broad {
            crate::parallel::Scan::open(&index.root, tail.clone(), index.cutoff.clone(), count)?
        } else {
            None
        };
        if let Some(mut scan) = scan {
            scan.share_dictionary(&store.borrow());
            scan_watermark = Some(scan.last_seq);
            scan_threads = if scan.len() > scan.page_rows {
                count
            } else {
                1
            };
            if recipe.partition.is_some() {
                scan.visit_waves(Some(&selected), &ignored, |pages| {
                    row_count += pages.iter().map(|page| page.len() as u64).sum::<u64>();
                    let started = std::time::Instant::now();
                    fold_keyed_wave(&mut projection, recipe, &fields, pages, count)?;
                    apply_time += started.elapsed();
                    Ok(())
                })?;
            } else if let Some(operations) = partial_operations(recipe, &projection.state) {
                partials = true;
                let prefixes = scan.prefix_maxima(projection.seq)?;
                scan.visit_map(
                    Some(&selected),
                    &ignored,
                    |page, rows| {
                        let count = rows.len() as u64;
                        let mut partial = Projection {
                            state: json!({"last_seq":prefixes[page]}),
                            seq: prefixes[page],
                        };
                        apply_rows_ignoring(&mut partial, recipe, &fields, rows, &ignored_names)?;
                        Ok((count, partial.state))
                    },
                    |(count, state)| {
                        row_count += count;
                        let started = std::time::Instant::now();
                        projection.seq = state["last_seq"].as_i64().ok_or("missing sequence")?;
                        merge_partial(&mut projection.state, state, &operations)?;
                        apply_time += started.elapsed();
                        Ok(())
                    },
                )?;
            } else {
                scan.visit(Some(&selected), &ignored, |rows| {
                    row_count += rows.len() as u64;
                    let started = std::time::Instant::now();
                    apply_rows_ignoring(&mut projection, recipe, &fields, rows, &ignored_names)?;
                    apply_time += started.elapsed();
                    Ok(())
                })?;
            }
        } else {
            let mut stream =
                crate::normalized::Snapshot::open(&index.root, tail, index.cutoff.clone())?;
            stream.share_dictionary(&store.borrow());
            loop {
                let rows = stream.read_selected_ignoring(2048, Some(&selected), &ignored)?;
                if rows.is_empty() {
                    break;
                }
                row_count += rows.len() as u64;
                let started = std::time::Instant::now();
                apply_rows_ignoring(&mut projection, recipe, &fields, rows, &ignored_names)?;
                apply_time += started.elapsed();
            }
        }
        read_time = started.elapsed().saturating_sub(apply_time);
    } else if !tail.hot {
        let mut stream = crate::stream::Stream::open(&index.root, tail)?;
        loop {
            let started = std::time::Instant::now();
            let events = stream.read(2048)?;
            read_time += started.elapsed();
            row_count += events.len() as u64;
            let started = std::time::Instant::now();
            if events.is_empty() {
                break;
            }
            for event in events {
                if recipe.monotonic_seq && event.seq <= projection.seq {
                    continue;
                }
                apply(&mut projection.state, &event, recipe, &fields)?;
                projection.seq = event.seq;
            }
            apply_time += started.elapsed();
        }
    } else {
        for event in index.query(&tail)? {
            if recipe.monotonic_seq && event.seq <= projection.seq {
                continue;
            }
            apply(&mut projection.state, &event, recipe, &fields)?;
            projection.seq = event.seq;
        }
    }
    index.projection_profile = json!({"rows":row_count,"read_ms":read_time.as_secs_f64()*1000.,"apply_ms":apply_time.as_secs_f64()*1000.,"threads":scan_threads,"watermark":scan_watermark,"partials":partials});
    let result = projection.state.clone();
    if !explicit {
        cache.insert(signature, projection);
    }
    Ok(result)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn cold_tail_and_explicit_values_use_sequence_order_with_old_timestamps() {
        let recipe: Recipe = serde_json::from_value(
            json!({"initial":{"last_seq":0,"latest":{},"seen":{}},"rules":[{"when":true,"updates":[
                {"table":"latest","key":"element","value":{"path":"seq"},"op":"latest"},
                {"table":"seen","key":"element","value":1,"op":"count"}
            ]}]}),
        )
        .unwrap();
        for normalized in [false, true] {
            let root = std::env::temp_dir().join(format!(
                "seq-projection-{}-{}",
                std::process::id(),
                crate::next_generation()
            ));
            std::fs::create_dir_all(root.join("runtime")).unwrap();
            let mut normalized_store =
                normalized.then(|| crate::storage::Store::create(&root).unwrap());
            let legacy = (!normalized).then(|| {
                let connection =
                    rusqlite::Connection::open(root.join("runtime/events.db")).unwrap();
                connection
                    .execute_batch(
                        "CREATE TABLE journal_events(seq INTEGER PRIMARY KEY,ts TEXT,data TEXT)",
                    )
                    .unwrap();
                connection
            });
            let mut rows = Vec::new();
            let mut append = |seq, ts: &str| {
                let row =
                    json!({"seq":seq,"ts":ts,"kind":"test/sequence","payload":{},"elements":[]});
                if let Some(store) = normalized_store.as_mut() {
                    store
                        .import_journal(row.clone(), "fixture", false, "")
                        .unwrap();
                    store.finish_migration().unwrap();
                } else {
                    legacy
                        .as_ref()
                        .unwrap()
                        .execute(
                            "INSERT INTO journal_events VALUES(?,?,?)",
                            rusqlite::params![seq, ts, row.to_string()],
                        )
                        .unwrap();
                }
                rows.push(row);
            };
            append(1, "2099-01-03T00:00:00.000Z");
            append(2, "2099-01-02T00:00:00.000Z");
            let mut index = JournalIndex::open_at(&root, "2098".into()).unwrap();
            let mut cache = HashMap::new();
            let query = Query {
                archive: true,
                since_ts: Some(String::new()),
                ..Default::default()
            };
            let first = project(&mut index, &mut cache, &recipe, None, &query).unwrap();
            assert_eq!(first["latest"]["element"], 2);
            append(3, "2020-01-01T00:00:00.000Z");
            let tail = project(&mut index, &mut cache, &recipe, None, &query).unwrap();
            let cold = project(&mut index, &mut HashMap::new(), &recipe, None, &query).unwrap();
            let explicit = project(
                &mut index,
                &mut HashMap::new(),
                &recipe,
                Some(first),
                &query,
            )
            .unwrap();
            assert_eq!(tail, cold);
            assert_eq!(tail, explicit);
            assert_eq!(tail["latest"]["element"], 3);
            assert_eq!(tail["seen"]["element"], 3);
            rows.reverse();
            assert_eq!(
                tail,
                fold_values(&recipe, recipe.initial.clone(), rows).unwrap()
            );
            drop(index);
            drop(normalized_store);
            drop(legacy);
            std::fs::remove_dir_all(root).unwrap();
        }
    }
    #[test]
    fn keyed_waves_preserve_float_order_transitions_rejections_and_global_sequence_guards() {
        let key = json!({"field":"payload.key"});
        let make = |monotonic: bool| {
            serde_json::from_value::<Recipe>(json!({"initial":{"last_seq":0},"monotonic_seq":monotonic,"partition":key,"rules":[{"when":true,"updates":[
            {"table":"cost","key":key,"value":{"float":{"field":"payload.cost"}},"op":"sum","allow_empty":true},
            {"table":"status","key":key,"value":{"array":["pending",{"field":"payload.status"},{"const":[["pending","queued"],["pending","done"],["queued","done"]]}]},"op":"transition","allow_empty":true}
        ]}]})).unwrap()
        };
        let mut rows=(0..2051).map(|n|json!({"seq":if n%11==0 {n as i64-2}else{n as i64+1},"kind":"sample/status","ts":"2099-01-01T00:00:00.000Z","elements":[],"payload":{"key":format!("k{}",n%32),"cost":([1e16,1.,-1e16,0.25][(n/32)%4]),"status":(["queued","done","queued","failed"][(n/32)%4])}})).collect::<Vec<_>>();
        rows.sort_by_key(|row| row["seq"].as_i64().unwrap());
        for monotonic in [false, true] {
            let recipe = make(monotonic);
            let fields =
                crate::fields::Fields::expressions(&serde_json::to_value(&recipe).unwrap(), "path");
            let mut serial_recipe = recipe.clone();
            serial_recipe.partition = None;
            let expected =
                fold_values(&serial_recipe, recipe.initial.clone(), rows.clone()).unwrap();
            assert!(
                expected["status"]["k0"]["rejected"]
                    .as_array()
                    .unwrap()
                    .len()
                    > 20
            );
            for count in [1, 2, 4, 8] {
                let mut actual = Projection {
                    state: recipe.initial.clone(),
                    seq: 0,
                };
                for wave in rows.chunks(128 * count) {
                    let pages = wave.chunks(128).map(|page| page.to_vec()).collect();
                    fold_keyed_wave(&mut actual, &recipe, &fields, pages, count).unwrap();
                }
                assert_eq!(
                    actual.state, expected,
                    "threads={count}, monotonic={monotonic}"
                );
            }
        }
        let (root, store) = crate::parallel::tests::fixture();
        let query = Query {
            archive: true,
            since_ts: Some(String::new()),
            ..Default::default()
        };
        let mut source =
            crate::normalized::Snapshot::open(&root, query.clone(), crate::hot_window_since())
                .unwrap();
        let mut expected = Vec::new();
        loop {
            let rows = source.read_selected(2048, None).unwrap();
            if rows.is_empty() {
                break;
            }
            expected.extend(rows);
        }
        for count in [1, 2, 4, 8] {
            let mut scan =
                crate::parallel::Scan::open(&root, query.clone(), crate::hot_window_since(), count)
                    .unwrap()
                    .unwrap();
            let mut actual = Vec::new();
            scan.visit_waves(None, &Default::default(), |pages| {
                assert!(pages.len() <= count);
                assert!(pages.iter().all(|page| page.len() <= scan_page_rows()));
                actual.extend(pages.into_iter().flatten());
                Ok(())
            })
            .unwrap();
            assert_eq!(actual, expected);
        }
        drop(source);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }

    fn scan_page_rows() -> usize {
        crate::parallel::configured_rows("TRACESTORAGE_SCAN_PAGE_ROWS", crate::parallel::PAGE)
            .unwrap()
    }
    #[test]
    fn associative_partials_preserve_timestamp_order_sequence_guards_and_initial_values() {
        let (root, store) = crate::parallel::tests::fixture();
        let recipe: Recipe=serde_json::from_value(json!({"initial":{"last_seq":0,"first":{"p2":"prior"},"counts":{"p1":7},"sets":{"p3":[-1]}},"rules":[{"when":true,"updates":[
            {"table":"first","key":{"path":"payload.key"},"value":{"path":"payload.value"},"op":"first"},
            {"table":"latest","key":{"path":"payload.key"},"value":{"path":"payload.value"},"op":"latest"},
            {"table":"counts","key":{"path":"payload.key"},"value":1,"op":"count"},
            {"table":"sums","key":{"path":"payload.key"},"value":{"int":{"path":"payload.value"}},"op":"sum_int"},
            {"table":"maxima","key":{"path":"payload.key"},"value":{"array":[{"path":"payload.value"},{"path":"seq"}]},"op":"arg_max"},
            {"table":"sets","key":{"path":"payload.key"},"value":{"path":"payload.value"},"op":"set"}
        ]}]})).unwrap();
        let fields =
            crate::fields::Fields::expressions(&serde_json::to_value(&recipe).unwrap(), "path");
        // Non-monotonic timestamps make public order differ from sequence order.
        let query = Query {
            archive: true,
            since_ts: Some(String::new()),
            ..Default::default()
        };
        let mut source =
            crate::normalized::Snapshot::open(&root, query.clone(), crate::hot_window_since())
                .unwrap();
        let mut expected = Projection {
            state: recipe.initial.clone(),
            seq: 0,
        };
        loop {
            let rows = source.read_selected(2048, None).unwrap();
            if rows.is_empty() {
                break;
            }
            apply_rows(&mut expected, &recipe, &fields, rows).unwrap();
        }
        drop(source);
        for (threads, page_rows) in [1, 2, 4, 8].into_iter().flat_map(|threads| {
            [128, 512, 2048, 8192]
                .into_iter()
                .map(move |page_rows| (threads, page_rows))
        }) {
            let mut scan = crate::parallel::Scan::open_sized(
                &root,
                query.clone(),
                crate::hot_window_since(),
                threads,
                page_rows,
            )
            .unwrap()
            .unwrap();
            let prefixes = scan.prefix_maxima(0).unwrap();
            let operations = partial_operations(&recipe, &recipe.initial).unwrap();
            let mut actual = recipe.initial.clone();
            scan.visit_map(
                None,
                &std::collections::HashSet::new(),
                |page, rows| {
                    let mut partial = Projection {
                        state: json!({"last_seq":prefixes[page]}),
                        seq: prefixes[page],
                    };
                    apply_rows(&mut partial, &recipe, &fields, rows)?;
                    Ok(partial.state)
                },
                |state| merge_partial(&mut actual, state, &operations),
            )
            .unwrap();
            assert_eq!(
                actual, expected.state,
                "{threads} threads, {page_rows} rows/page"
            );
        }
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn skipped_payloads_preserve_reducer_state_and_final_sequence() {
        let root = std::env::temp_dir().join(format!(
            "trace-projection-skip-{}-{}",
            std::process::id(),
            crate::next_generation()
        ));
        let mut store = crate::storage::Store::create(&root).unwrap();
        store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        store.finish_migration().unwrap();
        let mut events = Vec::new();
        for (n, kind) in ["test/skip", "test/active", "test/skip"]
            .into_iter()
            .enumerate()
        {
            let event = json!({"seq":n+1,"ts":crate::storage::Store::now(),"kind":kind,"elements":["E"],"payload":{"value":n,"force":n==0,"large":(0..20000).collect::<Vec<_>>()}});
            store.append_journal(event.clone(), "E").unwrap();
            events.push(event);
        }
        let mut index = JournalIndex::open(&root).unwrap();
        for conditional in [false, true] {
            let mut when = json!({"eq":[{"path":"kind"},"test/skip"]});
            if conditional {
                when = json!({"all":[when,{"path":"payload.force"}]});
            }
            let recipe:Recipe=serde_json::from_value(json!({"initial":{"last_seq":0,"values":{}},"rules":[{"when":when,"updates":[],"stop":true},{"when":true,"updates":[{"table":"values","key":{"path":"kind"},"value":{"path":"payload.value"},"op":"latest"}]}]})).unwrap();
            let expected = fold_values(&recipe, recipe.initial.clone(), events.clone()).unwrap();
            let actual = project(
                &mut index,
                &mut HashMap::new(),
                &recipe,
                None,
                &Query {
                    archive: true,
                    min_seq: Some(1),
                    ..Default::default()
                },
            )
            .unwrap();
            assert_eq!(actual, expected);
            assert_eq!(actual["last_seq"], 3);
        }
        drop(index);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
    #[test]
    fn evaluates_generic_conditions_and_key_expressions() {
        let event = json!({"payload":{"key":"a::b","status":"ok"},"kind":"x"});
        assert_eq!(
            evaluate(
                &json!({"split":[{"path":"payload.key"},"::",0]}),
                &event,
                &Value::Null
            ),
            "a"
        );
        assert_eq!(
            evaluate(
                &json!({"all":[{"eq":[{"path":"kind"},"x"]},{"truthy":{"path":"payload.key"}}]}),
                &event,
                &Value::Null
            ),
            true
        );
    }

    #[test]
    fn float_sums_use_sequence_order_even_when_monotonic_guard_is_disabled() {
        let recipe:Recipe=serde_json::from_value(json!({"initial":{"last_seq":0},"monotonic_seq":false,"rules":[{"when":true,"updates":[{"table":"cost","key":"a","value":{"float":{"path":"payload.value"}},"op":"sum"}]}]})).unwrap();
        assert!(partial_operations(&recipe, &recipe.initial).is_none());
        let rows=[(5,1e16),(3,1.),(4,-1e16),(2,0.25)].into_iter().map(|(seq,value)|json!({"seq":seq,"ts":"2099-01-01T00:00:00.000Z","kind":"sample/cost","payload":{"value":value}})).collect();
        let state = fold_values(&recipe, recipe.initial.clone(), rows).unwrap();
        assert_eq!(state["cost"]["a"], 2.0);
        assert_eq!(state["last_seq"], 5);
        assert_eq!(
            evaluate(&json!({"int":true}), &Value::Null, &Value::Null),
            1
        );
        assert_eq!(
            evaluate(&json!({"int":"12"}), &Value::Null, &Value::Null),
            0
        );
        assert_eq!(
            evaluate(&json!({"int":-2.75}), &Value::Null, &Value::Null),
            -2
        );
        assert!(add_numbers(&json!(i64::MAX), &json!(1), true).is_err());
        assert!(
            arg_max_replace(
                Some(&json!([9007199254740992u64, 1])),
                &json!([9007199254740993u64, 2])
            )
            .unwrap()
        );
        assert!(!arg_max_replace(Some(&json!([10, "first"])), &json!([10, "tie"])).unwrap());
    }

    #[test]
    fn explicit_snapshots_do_not_accumulate_in_the_projection_cache() {
        let root = std::env::temp_dir().join(format!(
            "trace-explicit-projection-{}",
            crate::next_generation()
        ));
        let mut store = crate::storage::Store::create(&root).unwrap();
        store.hierarchy(&[("ROOT".into(), "E".into())]).unwrap();
        store.finish_migration().unwrap();
        store.append_journal(json!({"seq":1,"ts":crate::storage::Store::now(),"kind":"test/record","elements":[],"payload":{}}), "E").unwrap();
        let mut index = JournalIndex::open(&root).unwrap();
        let recipe: Recipe =
            serde_json::from_value(json!({"initial":{"last_seq":0},"rules":[]})).unwrap();
        let mut cache = HashMap::new();
        for upper in 1..5 {
            let value = project(
                &mut index,
                &mut cache,
                &recipe,
                Some(recipe.initial.clone()),
                &Query {
                    archive: true,
                    max_seq: Some(upper),
                    ..Default::default()
                },
            )
            .unwrap();
            assert_eq!(value["last_seq"], 1);
            assert!(cache.is_empty());
        }
        project(
            &mut index,
            &mut cache,
            &recipe,
            None,
            &Query {
                archive: true,
                ..Default::default()
            },
        )
        .unwrap();
        assert_eq!(cache.len(), 1);
        drop(index);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
}
#[cfg(test)]
mod overlay_tests {
    use super::*;
    #[test]
    fn deferred_overlay_is_idempotent_and_keeps_the_durable_input_unchanged() {
        let recipe: Recipe = serde_json::from_value(json!({"initial":{"counts":{},"last_seq":0},"rules":[{"when":true,"updates":[{"table":"counts","key":{"path":"payload.key"},"value":1,"op":"count"}]}]})).unwrap();
        let base = json!({"counts":{},"last_seq":9});
        let event = json!({"seq":10,"ts":"2099-01-01T00:00:00.000Z","kind":"example/record","elements":[],"payload":{"key":"k"}});
        let first = fold_values(&recipe, base.clone(), vec![event.clone()]).unwrap();
        assert_eq!(base["counts"], json!({}));
        assert_eq!(first["counts"]["k"], 1);
        assert_eq!(
            fold_values(&recipe, first.clone(), vec![event]).unwrap(),
            first
        );
    }
}
