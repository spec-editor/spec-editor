//! Explicit owner-only receiver startup; clients need no writable native handle.
use super::*;
use se_journal_index::{
    journal_backend::{Append, JournalBackend, SqliteJournal},
    receiver_transport::Server,
};
use std::{path::Path, time::Duration};
#[pyclass(name = "JournalReceiver", module = "spec_editor_core")]
pub(crate) struct PyReceiver {
    server: Mutex<Server>,
}
#[pymethods]
impl PyReceiver {
    #[new]
    #[pyo3(signature=(project_path,capacity=64,batch=32,coalesce_us=100))]
    fn new(
        py: Python<'_>,
        project_path: String,
        capacity: usize,
        batch: usize,
        coalesce_us: u64,
    ) -> PyResult<Self> {
        let activation = py.import("spec_editor_core_bridge.activation")?;
        activation
            .getattr("require_access")?
            .call1((&project_path,))?;
        activation
            .getattr("require_drained_legacy_spill")?
            .call1((&project_path,))?;
        let server = py
            .detach(|| {
                Server::start(
                    SqliteJournal::open_fifo(Path::new(&project_path))?,
                    capacity,
                    batch,
                    Duration::from_micros(coalesce_us),
                )
            })
            .map_err(error)?;
        Ok(Self {
            server: Mutex::new(server),
        })
    }
    fn endpoint<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| {
                let server = self.server.lock().map_err(|e| e.to_string())?;
                serde_json::to_value(&server.endpoint).map_err(|e| e.to_string())
            })
            .map_err(error)?;
        json_to_py(py, &value)
    }
    fn close(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| self.server.lock().map_err(|e| e.to_string())?.shutdown())
            .map_err(error)
    }
}

/// Limited secondary-process port. Descriptor admission replaces hook-install
/// grants; it cannot migrate, rewrite metadata, retain or edit content/history.
#[pyclass(name = "FifoJournal", module = "spec_editor_core")]
pub(crate) struct PyFifoJournal {
    project: String,
    journal: SqliteJournal,
}
fn direct_allowed(py: Python<'_>, project: &str) -> PyResult<()> {
    py.import("spec_editor_core_bridge.receiver")?
        .getattr("_direct_allowed")?
        .call1((project,))?;
    Ok(())
}
#[pymethods]
impl PyFifoJournal {
    #[new]
    fn new(py: Python<'_>, project_path: String) -> PyResult<Self> {
        direct_allowed(py, &project_path)?;
        let journal = py
            .detach(|| SqliteJournal::open_fifo(Path::new(&project_path)))
            .map_err(error)?;
        Ok(Self {
            project: project_path,
            journal,
        })
    }
    fn exchange<'py>(&self, py: Python<'py>, packet: String) -> PyResult<Bound<'py, PyAny>> {
        direct_allowed(py, &self.project)?;
        let result = py
            .detach(|| {
                if packet.len() > 8 * 1024 * 1024 {
                    return Err("Direct frame exceeds 8MiB".to_string());
                }
                let value: Value = serde_json::from_str(&packet).map_err(|e| e.to_string())?;
                let result = if !value["request"].is_null() {
                    let append: Append = serde_json::from_value(value["request"].clone())
                        .map_err(|e| e.to_string())?;
                    if append.request_id.is_none() {
                        return Err("Direct publication requires a stable request ID".into());
                    }
                    self.journal.append_batch(vec![append])?.remove(0)
                } else if !value["operations"].is_null() {
                    self.journal
                        .append_operations(
                            value["request_id"].as_str().unwrap_or_default(),
                            serde_json::from_value(value["operations"].clone())
                                .map_err(|e| e.to_string())?,
                        )?
                        .into()
                } else if value["command"] == "continuity" {
                    self.journal.continuity()?
                } else {
                    return Err("Unsupported direct FIFO command".into());
                };
                Ok(serde_json::json!({"value": result, "queue_ms": 0., "transaction_ms": 0.}))
            })
            .map_err(error)?;
        json_to_py(py, &result)
    }
}
