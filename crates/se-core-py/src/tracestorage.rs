//! Thin ABI: all storage work, including JSON decoding, runs with the GIL released.
use super::*;
use se_journal_index::storage::{Store, query::RuntimeQuery};
use serde_json::json;
#[pyclass(name = "Tracestorage", module = "spec_editor_core")]
pub(crate) struct PyTrace {
    store: Mutex<Store>,
}
#[pymethods]
impl PyTrace {
    #[new]
    fn new(py: Python<'_>, project_path: String) -> PyResult<Self> {
        // Enforce the same guard for direct ABI callers, before any writable
        // SQLite connection is opened or filesystem metadata can be changed.
        py.import("spec_editor_core_bridge.activation")?
            .getattr("require_access")?
            .call1((&project_path,))?;
        let store = py
            .detach(|| Store::open(std::path::Path::new(&project_path)))
            .map_err(error)?;
        Ok(Self {
            store: Mutex::new(store),
        })
    }
    #[pyo3(signature=(command,arguments="{}"))]
    fn request<'py>(
        &self,
        py: Python<'py>,
        command: &str,
        arguments: &str,
    ) -> PyResult<Bound<'py, PyAny>> {
        let v = py
            .detach(|| {
                let a: Value = serde_json::from_str(arguments).map_err(|e| e.to_string())?;
                let mut s = self.store.lock().map_err(|e| e.to_string())?;
                if matches!(
                    command,
                    "append_journal" | "append_operation" | "append_operations" | "append"
                ) {
                    // A short journal inline deadline must not leak into the
                    // next independent operation write on this shared handle.
                    s.busy_timeout(a["busy_timeout_ms"].as_u64().unwrap_or(5000))?;
                }
                let required = |k: &str| {
                    a[k].as_str()
                        .map(str::to_owned)
                        .ok_or_else(|| format!("missing {k}"))
                };
                match command {
                    "append_journal" => {
                        s.append_journal_mapped(a["event"].clone(), a["owner"].as_str())
                    }
                    "append_operations" => s
                        .append_operations(
                            serde_json::from_value(a["events"].clone())
                                .map_err(|e| e.to_string())?,
                        )
                        .map(Value::Array),
                    "append_operation" => s.append_operation(a["event"].clone()),
                    "append" => s
                        .append(&serde_json::from_value(a).map_err(|e| e.to_string())?)
                        .map(|v| v.unwrap_or(Value::Null)),
                    "runtime_summary" => s.runtime_summary(&a),
                    "op_query" => s.operation_query(&a),
                    "query" => s.runtime_query(
                        &serde_json::from_value::<RuntimeQuery>(a).map_err(|e| e.to_string())?,
                    ),
                    "trace" => s.trace(&required("trace_id")?),
                    "summary" => {
                        let elements: Vec<String> =
                            serde_json::from_value(a["elements"].clone()).unwrap_or_default();
                        s.aggregate_summary(
                            &elements,
                            a["host"].as_str(),
                            a["window"].as_i64().unwrap_or(300),
                            a["from"].as_i64().unwrap_or(0),
                            a["to"].as_i64().unwrap_or(i64::MAX),
                        )
                    }
                    "search" => s
                        .search(
                            a["query"].as_str().unwrap_or(""),
                            a["k"].as_u64().unwrap_or(5) as usize,
                        )
                        .map(Value::Array),
                    "subject_sequences" => s
                        .subject_sequences(
                            &serde_json::from_value::<Vec<String>>(a["elements"].clone())
                                .map_err(|e| e.to_string())?,
                        )
                        .map(|v| json!(v)),
                    "descendants" => s.descendants(&required("element")?).map(|v| json!(v)),
                    "retain" => s.retain(
                        a["now_ms"]
                            .as_i64()
                            .unwrap_or_else(|| chrono::Utc::now().timestamp_millis()),
                    ),
                    "set_trace" => {
                        s.set_trace(
                            &required("element")?,
                            &required("host")?,
                            &required("level")?,
                            a["flag"].as_bool().unwrap_or(true),
                            a["ttl_ms"].as_i64(),
                            a["now_ms"]
                                .as_i64()
                                .unwrap_or_else(|| chrono::Utc::now().timestamp_millis()),
                        )?;
                        Ok(Value::Null)
                    }
                    "sync_model" => {
                        s.sync_model(
                            &serde_json::from_value::<Vec<(String, Option<String>)>>(
                                a["nodes"].clone(),
                            )
                            .map_err(|e| e.to_string())?,
                        )?;
                        Ok(Value::Null)
                    }
                    "trace_settings" => s.trace_settings(
                        a["element"].as_str(),
                        a["host"].as_str(),
                        a["now_ms"]
                            .as_i64()
                            .unwrap_or_else(|| chrono::Utc::now().timestamp_millis()),
                    ),
                    "effective_trace" => s
                        .effective_trace(
                            &required("element")?,
                            &required("host")?,
                            a["now_ms"]
                                .as_i64()
                                .unwrap_or_else(|| chrono::Utc::now().timestamp_millis()),
                            a["default_level"].as_i64().unwrap_or(1),
                        )
                        .map(|(level, flag)| json!({"level":level,"flag":flag})),
                    "continuity" => s.check_continuity(),
                    "stats" => s.metadata(),
                    "migration_state" => s.migration_state(),
                    "operator_signals" => s.operator_signals(
                        a["after"].as_i64().unwrap_or(0),
                        a["limit"].as_u64().unwrap_or(200) as usize,
                    ),
                    "compress_payloads" => s.compress_payloads(),
                    "rebuild_search" => s.rebuild_search(),
                    "rebuild_runtime_aggregates" => {
                        s.rebuild_runtime_aggregates().map(|_| Value::Null)
                    }
                    _ => Err(format!("unknown tracestorage command {command}")),
                }
            })
            .map_err(error)?;
        json_to_py(py, &v)
    }
}
