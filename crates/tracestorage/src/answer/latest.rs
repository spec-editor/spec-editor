//! Find winning memberships before materializing their result fields.
//! Eligibility excludes expressions whose evaluation could fail on a losing row.
use super::*;
use std::collections::HashMap;
fn safe(expr: &Value) -> bool {
    let Some(object) = expr.as_object() else {
        return true;
    };
    if object.len() != 1 {
        return false;
    }
    let (op, arg) = object.iter().next().unwrap();
    match op.as_str() {
        "field" => arg.is_string(),
        "literal" => true,
        "str" | "truth" | "not" | "object" | "integer" | "timestamp" => safe(arg),
        "and" | "or" => arg.as_array().is_some_and(|a| a.iter().all(safe)),
        "if" => arg
            .as_array()
            .is_some_and(|a| a.len() == 3 && a.iter().all(safe)),
        "eq" => arg
            .as_array()
            .is_some_and(|a| a.len() == 2 && a.iter().all(safe)),
        "has" => arg
            .as_array()
            .is_some_and(|a| a.len() == 2 && safe(&a[0]) && a[1].is_string()),
        "contains" => arg
            .as_array()
            .is_some_and(|a| a.len() == 2 && a[0].is_array() && safe(&a[1])),
        _ => false,
    }
}
pub(super) fn eligible(recipe: &Recipe) -> bool {
    recipe.op == "latest"
        && recipe.order.is_none()
        && recipe.values.iter().all(safe)
        && recipe.having.as_ref().is_none_or(safe)
}
pub(super) fn fold(
    state: &mut State,
    cursor: &mut crate::stream::Cursor,
    recipe: &Recipe,
    fields: &crate::fields::Fields,
) -> Result<()> {
    let started = std::time::Instant::now();
    let mut selection = crate::fields::Fields::expressions(
        &json!({"keys":recipe.keys,"filter":recipe.filter}),
        "field",
    );
    selection.add("seq");
    let mut winners = HashMap::<String, (i64, usize, i64)>::new();
    let mut matched = 0;
    let plan = crate::storage::keys::Plan::compile(&recipe.keys, recipe.filter.as_ref());
    for start in (0..cursor.len()).step_by(2048) {
        let end = (start + 2048).min(cursor.len());
        let rows = if let Some(plan) = &plan {
            cursor.computed_keys(start, end, plan, recipe, &selection)?
        } else {
            let mut rows = Vec::new();
            for (offset, event) in cursor
                .read_fields(start, end, &selection)?
                .into_iter()
                .enumerate()
            {
                let filtered = recipe
                    .filter
                    .as_ref()
                    .map(|expr| eval_ref(expr, &event))
                    .transpose()?;
                if filtered.as_ref().is_some_and(|value| !truth(value)) {
                    continue;
                }
                let key = Value::Array(
                    recipe
                        .keys
                        .iter()
                        .map(|expr| {
                            if recipe.filter.as_ref() == Some(expr) {
                                Ok(filtered.as_ref().unwrap().as_ref().clone())
                            } else {
                                eval(expr, &event)
                            }
                        })
                        .collect::<Result<_>>()?,
                );
                rows.push((
                    start + offset,
                    event["seq"].as_i64().ok_or("missing sequence")?,
                    key,
                ));
            }
            rows
        };
        for (position, seq, key) in rows {
            let key = key.to_string();
            let first = state.groups.get(&key).map_or(seq, |row| row.0);
            winners
                .entry(key)
                .and_modify(|v| {
                    v.1 = position;
                    v.2 = seq;
                })
                .or_insert((first, position, seq));
            matched += 1;
        }
    }
    let mut positions = winners.values().map(|v| v.1).collect::<Vec<_>>();
    let selected_ms = started.elapsed().as_secs_f64() * 1000.;
    positions.sort_unstable();
    // Keys and sequences were already evaluated for every eligible row. An
    // answer without result expressions needs no second relational read.
    if recipe.values.is_empty() && recipe.having.is_none() {
        for (key, (first, _, seq)) in winners {
            let decoded: Value = serde_json::from_str(&key).map_err(|e| e.to_string())?;
            let summary = json!({"key":decoded,"value":[],"seq":seq}).to_string();
            state
                .groups
                .entry(key)
                .and_modify(|row| row.2 = summary.clone())
                .or_insert((first, json!(seq), summary));
        }
        state.count += matched;
        return Ok(());
    }
    let old_count = state.count;
    for positions in positions.chunks(2048) {
        for event in cursor.read_positions(positions, fields)? {
            state.apply_row(
                event["seq"].as_i64().ok_or("missing sequence")?,
                &event,
                recipe,
            )?;
        }
    }
    for (key, (first, _, _)) in winners {
        if let Some(row) = state.groups.get_mut(&key) {
            row.0 = first;
        }
    }
    state.count = old_count + matched;
    if std::env::var_os("SE_CORE_KEY_PROFILE").is_some() {
        eprintln!(
            "LATEST rows={} compiled={} matches={} winners={} select_ms={:.3} total_ms={:.3}",
            cursor.len(),
            plan.is_some(),
            matched,
            positions.len(),
            selected_ms,
            started.elapsed().as_secs_f64() * 1000.
        );
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::storage::{Class, Family, Kind, Store};
    #[test]
    fn winners_match_full_reduction_with_nulls_raw_fields_tails_and_pending() {
        let root = std::env::temp_dir().join(format!("trace-latest-{}", crate::next_generation()));
        let mut store = Store::create(&root).unwrap();
        store.hierarchy(&[("R".into(), "E".into())]).unwrap();
        store.finish_migration().unwrap();
        for kind in ["task/queued", "task/claimed"] {
            store.classifications.insert(
                kind.into(),
                Kind {
                    class: Class::Domain,
                    family: Family::Task,
                },
            );
        }
        for n in 0..21 {
            store.append_journal(json!({"ts":Store::now(),"kind":if n%2==0 {"task/queued"}else{"task/claimed"},"payload":{"task_id":if n%7==0 {json!(7)}else{json!(format!("P::{}",n%4))},"role":if n%3==0 {json!(null)}else{json!("coder")}},"elements":["E"]}),"E").unwrap();
        }
        let mut index = JournalIndex::open(&root).unwrap();
        let key = json!({"str":{"or":[{"field":"payload.task_id"},""]}});
        let pending = json!({"seq":100,"ts":Store::now(),"kind":"task/claimed","payload":{"task_id":"P::0","role":"coder"},"elements":["E"]});
        for values in [
            json!([]),
            json!([{"field":"kind"},{"field":"payload.role"}]),
        ] {
            for having in [Value::Null, json!({"eq":[{"field":"value.1"},"coder"]})] {
                for include_first in [false, true] {
                    for finish in [None, Some("count"), Some("exists")] {
                        for upper in [20, 10, 21] {
                            let recipe:Recipe=serde_json::from_value(json!({"op":"latest","keys":[key],"values":values,"filter":key,"having":having,"include_first":include_first,"finish":finish})).unwrap();
                            assert!(eligible(&recipe));
                            let query = Query {
                                hot: true,
                                kinds: Some(vec!["task/queued".into(), "task/claimed".into()]),
                                max_seq: Some(upper),
                                ..Default::default()
                            };
                            let fields = crate::fields::Fields::expressions(
                                &serde_json::to_value(&recipe).unwrap(),
                                "field",
                            );
                            for pending in [vec![], vec![pending.clone()]] {
                                let mut reference = State::default();
                                for event in index.query(&query).unwrap() {
                                    reference.apply(&event, &recipe, &fields).unwrap();
                                }
                                for event in &pending {
                                    reference
                                        .apply(
                                            &Event::parse(event.to_string()).unwrap(),
                                            &recipe,
                                            &fields,
                                        )
                                        .unwrap();
                                }
                                assert_eq!(
                                    index.answer(&query, &recipe, &pending).unwrap(),
                                    reference.result(&recipe),
                                    "upper={upper}, first={include_first}, finish={finish:?}"
                                );
                            }
                        }
                    }
                }
            }
        }
        let unsafe_recipe: Recipe =
            serde_json::from_value(json!({"op":"latest","values":[{"int":"invalid"}]})).unwrap();
        assert!(!eligible(&unsafe_recipe));
        drop(index);
        drop(store);
        std::fs::remove_dir_all(root).unwrap();
    }
}
