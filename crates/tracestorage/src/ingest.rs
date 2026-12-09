//! OTLP JSON ingestion, moved from the former Source crate and extended to retain
//! resource attributes, log bodies, trace/span parents and typed AnyValue data.
//! Transport is intentionally outside this component.
use crate::{Result, backend::Backend, storage::Event};
use serde_json::{Value, json};
fn any(v: &Value) -> Value {
    for k in [
        "stringValue",
        "intValue",
        "doubleValue",
        "boolValue",
        "bytesValue",
    ] {
        if let Some(x) = v.get(k) {
            if k == "intValue"
                && let Some(n) = x.as_str().and_then(|s| s.parse::<i64>().ok())
            {
                return json!(n);
            }
            return x.clone();
        }
    }
    if let Some(a) = v["arrayValue"]["values"].as_array() {
        return Value::Array(a.iter().map(any).collect());
    }
    if v.get("kvlistValue").is_some() {
        return attrs(&v["kvlistValue"]["values"]);
    }
    Value::Null
}
fn attrs(v: &Value) -> Value {
    let mut out = json!({});
    if let Some(a) = v.as_array() {
        for pair in a {
            if let Some(key) = pair["key"].as_str() {
                out[key] = any(&pair["value"])
            }
        }
    }
    out
}
fn text(v: &Value, k: &str) -> Option<String> {
    v[k].as_str()
        .map(str::to_owned)
        .or_else(|| v[k].as_i64().map(|n| n.to_string()))
}
fn nanos(v: &Value) -> Result<i128> {
    v.as_str()
        .and_then(|s| s.parse().ok())
        .or_else(|| v.as_u64().map(i128::from))
        .or_else(|| v.as_i64().map(i128::from))
        .ok_or("OTLP nanosecond timestamp required".into())
}
fn timestamp(ns: i128) -> Result<String> {
    chrono::DateTime::from_timestamp(
        i64::try_from(ns.div_euclid(1_000_000_000)).map_err(|_| "OTLP timestamp out of range")?,
        ns.rem_euclid(1_000_000_000) as u32,
    )
    .map(|dt| dt.to_rfc3339_opts(chrono::SecondsFormat::Nanos, true))
    .ok_or("OTLP timestamp out of range".into())
}
fn parse(body: &[u8], traces: bool) -> Result<Vec<Event>> {
    let root: Value = serde_json::from_slice(body).map_err(|e| e.to_string())?;
    let mut events = Vec::new();
    let resource_key = if traces {
        "resourceSpans"
    } else {
        "resourceLogs"
    };
    let scope_key = if traces { "scopeSpans" } else { "scopeLogs" };
    let records = if traces { "spans" } else { "logRecords" };
    for resource in root[resource_key].as_array().into_iter().flatten() {
        let resource_attrs = attrs(&resource["resource"]["attributes"]);
        for scope in resource[scope_key].as_array().into_iter().flatten() {
            for record in scope[records].as_array().into_iter().flatten() {
                let mut a = resource_attrs.clone();
                a.as_object_mut()
                    .unwrap()
                    .extend(attrs(&record["attributes"]).as_object().unwrap().clone());
                let time = record
                    .get(if traces {
                        "startTimeUnixNano"
                    } else {
                        "timeUnixNano"
                    })
                    .filter(|v| {
                        !v.is_null()
                            && (traces || (v.as_str() != Some("0") && v.as_u64() != Some(0)))
                    })
                    .or_else(|| record.get("observedTimeUnixNano"));
                let start = time.map(nanos).transpose()?.unwrap_or(0);
                let mut outcome = text(&a, "outcome");
                if traces {
                    outcome = match &record["status"]["code"] {
                        Value::Number(n) if n.as_i64() == Some(2) => Some("error".into()),
                        Value::Number(n) if n.as_i64() == Some(1) => Some("ok".into()),
                        Value::String(s) => Some(s.clone()),
                        _ => outcome,
                    };
                } else if outcome.is_none() {
                    outcome = record["severityText"].as_str().map(str::to_owned)
                }
                let severity = if outcome.as_deref() == Some("error") {
                    "error".to_owned()
                } else {
                    record["severityText"]
                        .as_str()
                        .unwrap_or("")
                        .to_ascii_lowercase()
                };
                let severity = match severity.as_str() {
                    "warning" => "warn",
                    "fatal" => "error",
                    "trace" | "debug" | "info" | "warn" | "error" => severity.as_str(),
                    _ => match record["severityNumber"].as_u64().unwrap_or(9) {
                        1..=4 => "trace",
                        5..=8 => "debug",
                        13..=16 => "warn",
                        17..=24 => "error",
                        _ => "info",
                    },
                }
                .to_owned();
                let e = Event {
                    ts: timestamp(start)?,
                    host: text(&a, "host")
                        .or_else(|| text(&a, "host.name"))
                        .unwrap_or_else(|| "HOST-otlp".into()),
                    element: text(&a, "element")
                        .or_else(|| text(&a, "element_address"))
                        .unwrap_or_default(),
                    operation: if traces {
                        record["name"].as_str().unwrap_or("").to_owned()
                    } else {
                        text(&a, "operation").unwrap_or_default()
                    },
                    trace_id: record["traceId"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .map(str::to_owned),
                    span_id: record["spanId"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .map(str::to_owned),
                    parent_span: record["parentSpanId"]
                        .as_str()
                        .filter(|s| !s.is_empty())
                        .map(str::to_owned),
                    level: severity,
                    kind: if traces {
                        if outcome.as_deref() == Some("error") {
                            "op/error"
                        } else {
                            "op/end"
                        }
                    } else {
                        "log"
                    }
                    .into(),
                    event: record["name"]
                        .as_str()
                        .or(record["body"]["stringValue"].as_str())
                        .unwrap_or("")
                        .into(),
                    duration_ms: if traces {
                        record
                            .get("endTimeUnixNano")
                            .map(nanos)
                            .transpose()?
                            .map(|end| (end - start) as f64 / 1e6)
                    } else {
                        None
                    },
                    outcome,
                    run_id: text(&a, "run_id"),
                    source: "otlp".into(),
                    actor_user: text(&a, "actor_user"),
                    subjects: Vec::new(),
                    delivery: a["delivery"].as_bool().unwrap_or(false),
                    payload: json!({"attributes":a,"body":any(&record["body"]),"scope":scope["scope"]}),
                };
                events.push(e);
            }
        }
    }
    Ok(events)
}
pub fn parse_logs(body: &[u8]) -> Result<Vec<Event>> {
    parse(body, false)
}
pub fn parse_traces(body: &[u8]) -> Result<Vec<Event>> {
    parse(body, true)
}
pub fn ingest_otlp<B: Backend>(backend: &B, body: &[u8]) -> Result<usize> {
    let mut events = parse_logs(body)?;
    events.extend(parse_traces(body)?);
    let mut count = 0;
    for e in events {
        if backend.store_event(&e)?.is_some() {
            count += 1
        }
    }
    Ok(count)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn legacy_log_fields_and_typed_attributes_survive() {
        let e=parse_logs(br#"{"resourceLogs":[{"resource":{"attributes":[{"key":"host.name","value":{"stringValue":"HOST-test"}}]},"scopeLogs":[{"logRecords":[{"timeUnixNano":"1700000000000000001","severityText":"OK","traceId":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","spanId":"bbbbbbbbbbbbbbbb","body":{"stringValue":"hello"},"attributes":[{"key":"element_address","value":{"stringValue":"MOD-004"}},{"key":"operation","value":{"stringValue":"read"}},{"key":"run_id","value":{"stringValue":"run-1"}},{"key":"cached","value":{"boolValue":true}}]}]}]}]}"#).unwrap().remove(0);
        assert_eq!(e.element, "MOD-004");
        assert_eq!(e.operation, "read");
        assert_eq!(e.run_id.as_deref(), Some("run-1"));
        assert_eq!(e.outcome.as_deref(), Some("OK"));
        assert_eq!(e.host, "HOST-test");
        assert_eq!(e.payload["attributes"]["cached"], true);
        assert_eq!(e.payload["body"], "hello");
        assert!(e.ts.ends_with("000000001Z"));
        assert_eq!(e.span_id.as_deref(), Some("bbbbbbbbbbbbbbbb"));
    }
    #[test]
    fn spans_retain_parent_duration_and_numeric_status() {
        let e=parse_traces(br#"{"resourceSpans":[{"scopeSpans":[{"spans":[{"name":"read","startTimeUnixNano":"1700000000000000000","endTimeUnixNano":"1700000000002500000","traceId":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","spanId":"bbbbbbbbbbbbbbbb","parentSpanId":"cccccccccccccccc","status":{"code":2}}]}]}]}"#).unwrap().remove(0);
        assert_eq!(e.parent_span.as_deref(), Some("cccccccccccccccc"));
        assert_eq!(e.duration_ms, Some(2.5));
        assert_eq!(e.kind, "op/error");
    }
}
