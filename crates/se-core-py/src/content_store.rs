//! Historical content ABI. Heavy work uses Backend with the GIL released.
use super::*;
use pyo3::types::PyBytes;
use se_journal_index::backend::{Backend, EmbeddedBackend};

#[pyclass(name = "ContentStore", module = "spec_editor_core")]
pub(crate) struct PyContentStore {
    backend: EmbeddedBackend,
    project: String,
    readonly: bool,
}
#[pymethods]
impl PyContentStore {
    #[staticmethod]
    fn migration_status(py: Python<'_>, project_path: String) -> PyResult<&'static str> {
        py.detach(|| {
            let backend = EmbeddedBackend::open_readonly(std::path::Path::new(&project_path))?;
            Ok::<_, String>(match backend.projection_state("content_migration_v1")? {
                None => "absent",
                Some(state) if state.value["content_schema"] != 2 => "incompatible",
                Some(state) if state.value["complete"] == true => "complete",
                Some(_) => "incomplete",
            })
        })
        .map_err(error)
    }
    #[staticmethod]
    fn migrated(py: Python<'_>, project_path: String) -> PyResult<bool> {
        py.detach(|| {
            let backend = EmbeddedBackend::open_readonly(std::path::Path::new(&project_path))?;
            Ok::<_, String>(
                backend
                    .projection_state("content_migration_v1")?
                    .is_some_and(|s| s.value["complete"] == true && s.value["content_schema"] == 2),
            )
        })
        .map_err(error)
    }
    #[new]
    #[pyo3(signature=(project_path,readonly=true))]
    fn new(py: Python<'_>, project_path: String, readonly: bool) -> PyResult<Self> {
        if !readonly {
            py.import("spec_editor_core_bridge.activation")?
                .getattr("require_access")?
                .call1((&project_path,))?;
        }
        let backend = py
            .detach(|| {
                let backend = if readonly {
                    EmbeddedBackend::open_readonly(std::path::Path::new(&project_path))?
                } else {
                    EmbeddedBackend::open(std::path::Path::new(&project_path))?
                };
                if !backend
                    .projection_state("content_migration_v1")?
                    .is_some_and(|s| s.value["complete"] == true && s.value["content_schema"] == 2)
                {
                    return Err("Model-history content migration is incomplete".into());
                }
                Ok::<_, String>(backend)
            })
            .map_err(error)?;
        Ok(Self {
            backend,
            project: project_path,
            readonly,
        })
    }
    fn put(
        &self,
        py: Python<'_>,
        namespace: &str,
        suffix: &str,
        data: Vec<u8>,
    ) -> PyResult<String> {
        if self.readonly {
            return Err(error("ContentStore is read-only"));
        }
        py.import("spec_editor_core_bridge.activation")?
            .getattr("require_access")?
            .call1((&self.project,))?;
        py.detach(|| self.backend.put_blob(namespace, suffix, &data))
            .map_err(error)
    }
    fn get<'py>(&self, py: Python<'py>, hash: &str) -> PyResult<Option<Bound<'py, PyBytes>>> {
        let bytes = py.detach(|| self.backend.get_blob(hash)).map_err(error)?;
        Ok(bytes.map(|data| PyBytes::new(py, &data)))
    }
    fn put_many(
        &self,
        py: Python<'_>,
        namespace: &str,
        suffix: &str,
        data: Vec<Vec<u8>>,
    ) -> PyResult<Vec<String>> {
        if self.readonly {
            return Err(error("ContentStore is read-only"));
        }
        py.import("spec_editor_core_bridge.activation")?
            .getattr("require_access")?
            .call1((&self.project,))?;
        py.detach(|| self.backend.put_blobs(namespace, suffix, &data))
            .map_err(error)
    }
    fn aliases(&self, py: Python<'_>, namespace: &str, hash: &str) -> PyResult<Vec<String>> {
        py.detach(|| self.backend.blob_aliases(namespace, hash))
            .map_err(error)
    }
}
