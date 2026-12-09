//! Necessary header predicates for hot, sequence-ordered answer snapshots.
//! The original expression still evaluates each survivor. Only a recognized
//! leading conjunction is pushed down, preserving short-circuit error behavior.
use crate::Query;
use serde_json::Value;

#[cfg(test)]
fn narrow(query: &Query, filter: Option<&Value>) -> Query {
    prepare(query, filter).0
}
pub(super) fn prepare(query: &Query, filter: Option<&Value>) -> (Query, Option<Value>) {
    if !query.hot
        || query.archive
        || query.archive_only
        || query.head.is_some()
        || query.tail.is_some()
    {
        return (query.clone(), filter.cloned());
    }
    let mut query = query.clone();
    let Some(filter) = filter else {
        return (query, None);
    };
    let conjunction = filter
        .as_object()
        .filter(|m| m.len() == 1)
        .and_then(|m| m.get("and"))
        .and_then(Value::as_array);
    if conjunction.is_some_and(Vec::is_empty) {
        return (query, Some(filter.clone()));
    }
    let expressions = conjunction.map_or_else(|| vec![filter], |a| a.iter().collect());
    let mut remaining = Vec::new();
    let mut active = true;
    for expression in expressions {
        let operator = expression
            .as_object()
            .filter(|m| m.len() == 1)
            .and_then(|m| m.keys().next());
        if active
            && operator.is_some_and(|op| ["eq", "ge", "gt", "contains"].contains(&op.as_str()))
            && apply(&mut query, expression)
        {
            if operator.is_some_and(|op| op == "gt") {
                remaining.push(expression.clone());
            }
        } else {
            remaining.push(expression.clone());
            active = false;
        }
    }
    let remaining = match remaining.len() {
        0 => None,
        1 => remaining.pop(),
        _ => Some(serde_json::json!({"and":remaining})),
    };
    (query, remaining)
}
fn literal(value: &Value) -> Option<&str> {
    value.as_str().or_else(|| {
        value
            .as_object()
            .filter(|m| m.len() == 1)
            .and_then(|m| m.get("literal"))
            .and_then(Value::as_str)
    })
}
fn field(value: &Value) -> Option<&str> {
    value
        .as_object()
        .filter(|m| m.len() == 1)
        .and_then(|m| m.get("field"))
        .and_then(Value::as_str)
}
fn apply(query: &mut Query, expression: &Value) -> bool {
    let Some(object) = expression.as_object().filter(|v| v.len() == 1) else {
        return false;
    };
    let (op, argument) = object.iter().next().unwrap();
    let Some(args) = argument.as_array() else {
        return false;
    };
    if op == "and" {
        for child in args {
            if !apply(query, child) {
                return false;
            }
        }
        return true;
    }
    if args.len() != 2 {
        return false;
    }
    let (Some(key), Some(value)) = (field(&args[0]), literal(&args[1])) else {
        return false;
    };
    match (op.as_str(), key) {
        ("ge" | "gt", "ts") => {
            query.since_ts = Some(
                query
                    .since_ts
                    .as_deref()
                    .unwrap_or(value)
                    .max(value)
                    .to_owned(),
            );
        }
        ("eq", "ts") => {
            query.since_ts = Some(
                query
                    .since_ts
                    .as_deref()
                    .unwrap_or(value)
                    .max(value)
                    .to_owned(),
            );
            query.until_ts = Some(
                query
                    .until_ts
                    .as_deref()
                    .unwrap_or(value)
                    .min(value)
                    .to_owned(),
            );
        }
        ("eq", "kind") => {
            query.kinds = Some(query.kinds.as_ref().map_or_else(
                || vec![value.to_owned()],
                |kinds| {
                    kinds
                        .iter()
                        .filter(|k| k.as_str() == value)
                        .cloned()
                        .collect()
                },
            ));
        }
        ("eq", "run_id" | "agent") => {
            let slot = if key == "run_id" {
                &mut query.run_id
            } else {
                &mut query.agent
            };
            if slot.as_deref().is_some_and(|existing| existing != value) {
                query.kinds = Some(vec![]);
            } else {
                *slot = Some(value.to_owned());
            }
        }
        ("contains", "elements") if query.element.is_none() => {
            query.element = Some(value.to_owned());
        }
        _ => return false,
    }
    true
}
#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn bounds_are_necessary_and_preserve_earlier_errors_and_membership_limits() {
        let q = Query {
            hot: true,
            kinds: Some(vec!["test/a".into(), "test/b".into()]),
            ..Default::default()
        };
        let f = json!({"and":[{"eq":[{"field":"kind"},"test/b"]},{"ge":[{"field":"ts"},"2026-10-01"]},{"has":[{"field":"payload"},"flag"]}]});
        let narrowed = narrow(&q, Some(&f));
        assert_eq!(narrowed.kinds, Some(vec!["test/b".into()]));
        assert_eq!(narrowed.since_ts.as_deref(), Some("2026-10-01"));
        let error_first = json!({"and":[{"int":"invalid"},{"eq":[{"field":"kind"},"test/b"]}]});
        assert_eq!(narrow(&q, Some(&error_first)).kinds, q.kinds);
        for blocked in [
            Query {
                head: Some(1),
                ..q.clone()
            },
            Query {
                tail: Some(1),
                ..q.clone()
            },
            Query {
                archive: true,
                ..q.clone()
            },
            Query {
                hot: false,
                ..q.clone()
            },
        ] {
            assert_eq!(narrow(&blocked, Some(&f)).kinds, blocked.kinds);
        }
    }
}
