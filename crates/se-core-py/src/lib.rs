//! ABI-stable Python boundary; heavy operations run while detached from Python.
mod code_index;
mod content_store;
mod journal_receiver;
mod model_history;
mod tracestorage;
mod watcher;
use pyo3::{
    exceptions::PyValueError,
    prelude::*,
    types::{PyBool, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple},
};
use se_journal_index::{JournalIndex, Query, Token};
use se_model_index::{Delta, ModelIndex, Record, Schema};
use serde_json::Value;
use std::{collections::BTreeMap, sync::Mutex};
use viz_source_spec_editor::python_yaml::PyValue;
fn error(error: impl ToString) -> PyErr {
    PyValueError::new_err(error.to_string())
}
/// A filesystem proof for the bridge's already-canonical path fast path.
/// The bridge compares this with the lexical absolute spelling and retains
/// pathlib's resolver for aliases, missing paths and unsupported platforms.
#[pyfunction(name = "_existing_canonical_path")]
fn existing_canonical_path(py: Python<'_>, path: String) -> Option<String> {
    py.detach(|| {
        if cfg!(windows) {
            return None;
        }
        std::fs::canonicalize(path)
            .ok()?
            .to_str()
            .map(str::to_owned)
    })
}
fn json_to_py<'py>(py: Python<'py>, value: &Value) -> PyResult<Bound<'py, PyAny>> {
    Ok(match value {
        Value::Null => py.None().into_bound(py),
        Value::Bool(v) => v.into_pyobject(py)?.to_owned().into_any(),
        Value::Number(v) => {
            if let Some(n) = v.as_i64() {
                n.into_pyobject(py)?.into_any()
            } else if let Some(n) = v.as_u64() {
                n.into_pyobject(py)?.into_any()
            } else if !v.is_f64() {
                py.import("builtins")?
                    .getattr("int")?
                    .call1((v.to_string(),))?
            } else {
                v.as_f64().unwrap_or_default().into_pyobject(py)?.into_any()
            }
        }
        Value::String(v) => PyString::new(py, v).into_any(),
        Value::Array(values) => {
            let list = PyList::empty(py);
            for value in values {
                list.append(json_to_py(py, value)?)?;
            }
            list.into_any()
        }
        Value::Object(values) => {
            let dict = PyDict::new(py);
            for (key, value) in values {
                dict.set_item(key, json_to_py(py, value)?)?;
            }
            dict.into_any()
        }
    })
}
fn typed_to_py<'py>(py: Python<'py>, value: &PyValue) -> PyResult<Bound<'py, PyAny>> {
    Ok(match value {
        PyValue::Null | PyValue::Merge => py.None().into_bound(py),
        PyValue::Bool(v) => v.into_pyobject(py)?.to_owned().into_any(),
        PyValue::Int(v) => py.import("builtins")?.getattr("int")?.call1((v,))?,
        PyValue::Float(v) => v.into_pyobject(py)?.into_any(),
        PyValue::String(v) => PyString::new(py, v).into_any(),
        PyValue::Date(v) => py
            .import("datetime")?
            .getattr("date")?
            .call_method1("fromisoformat", (v,))?,
        PyValue::Datetime(v) => py
            .import("datetime")?
            .getattr("datetime")?
            .call_method1("fromisoformat", (v,))?,
        PyValue::Seq(values) => {
            let list = PyList::empty(py);
            for value in values {
                list.append(typed_to_py(py, value)?)?;
            }
            list.into_any()
        }
        PyValue::Map(values) => {
            let dict = PyDict::new(py);
            for (key, value) in values {
                dict.set_item(typed_to_py(py, key)?, typed_to_py(py, value)?)?;
            }
            dict.into_any()
        }
    })
}
/// Fixed recursion bound of `py_to_typed`; deeper values return an error.
const MAX_PY_DEPTH: usize = 64;
/// Reads Python objects only through a `Bound` (the GIL is held for its whole
/// lifetime) and returns owned Rust data, so no Python reference outlives the lock.
///
/// @implements COM-2477
fn py_to_typed(value: &Bound<'_, PyAny>) -> PyResult<PyValue> {
    py_to_typed_at(value, 0)
}
fn py_to_typed_at(value: &Bound<'_, PyAny>, depth: usize) -> PyResult<PyValue> {
    if depth > MAX_PY_DEPTH {
        return Err(error("Frontmatter value is nested too deeply"));
    }
    if value.is_none() {
        return Ok(PyValue::Null);
    }
    if value.is_instance_of::<PyBool>() {
        return Ok(PyValue::Bool(value.extract()?));
    }
    if value.is_instance_of::<PyInt>() {
        return Ok(PyValue::Int(value.str()?.to_str()?.into()));
    }
    if value.is_instance_of::<PyFloat>() {
        return Ok(PyValue::Float(value.extract()?));
    }
    if value.is_instance_of::<PyString>() {
        return Ok(PyValue::String(value.extract::<String>()?.into()));
    }
    if let Ok(values) = value.cast::<PyDict>() {
        return values
            .iter()
            .map(|(k, v)| {
                Ok((
                    py_to_typed_at(&k, depth + 1)?,
                    py_to_typed_at(&v, depth + 1)?,
                ))
            })
            .collect::<PyResult<Vec<_>>>()
            .map(PyValue::Map);
    }
    if let Ok(values) = value.cast::<PyList>() {
        return values
            .iter()
            .map(|v| py_to_typed_at(&v, depth + 1))
            .collect::<PyResult<Vec<_>>>()
            .map(PyValue::Seq);
    }
    if let Ok(values) = value.cast::<PyTuple>() {
        return values
            .iter()
            .map(|v| py_to_typed_at(&v, depth + 1))
            .collect::<PyResult<Vec<_>>>()
            .map(PyValue::Seq);
    }
    let datetime = value.py().import("datetime")?;
    if value.is_instance(&datetime.getattr("datetime")?)? {
        return Ok(PyValue::Datetime(value.str()?.to_str()?.into()));
    }
    if value.is_instance(&datetime.getattr("date")?)? {
        return Ok(PyValue::Date(value.str()?.to_str()?.into()));
    }
    Err(error(
        "Unsupported frontmatter object; expected a safe YAML primitive",
    ))
}
#[pyfunction]
#[pyo3(signature=(frontmatter,schema="{}"))]
fn classify_frontmatter_keys<'py>(
    py: Python<'py>,
    frontmatter: &Bound<'py, PyAny>,
    schema: &str,
) -> PyResult<(Bound<'py, PyAny>, Bound<'py, PyAny>)> {
    let frontmatter = py_to_typed(frontmatter)?;
    let (attributes, relationships) = py
        .detach(|| {
            let schema: Schema = serde_json::from_str(schema).map_err(|e| e.to_string())?;
            Ok::<_, String>(se_model_index::classify(&frontmatter, &schema))
        })
        .map_err(error)?;
    Ok((
        typed_to_py(py, &attributes)?,
        typed_to_py(py, &relationships)?,
    ))
}
fn record_to_py<'py>(py: Python<'py>, record: &Record) -> PyResult<Bound<'py, PyDict>> {
    let dict = PyDict::new(py);
    dict.set_item("path", record.path.to_string_lossy().as_ref())?;
    dict.set_item("stamp", (record.stamp.mtime_ns, record.stamp.size))?;
    dict.set_item(
        "summary",
        typed_to_py(py, &record.summary().map_err(error)?)?,
    )?;
    dict.set_item("file_hash", &record.file_hash)?;
    dict.set_item("search_text", record.search_text())?;
    Ok(dict)
}
#[pyclass(name = "ModelIndex", module = "spec_editor_core", weakref)]
struct PyModel {
    inner: Mutex<ModelIndex>,
}
#[pymethods]
impl PyModel {
    /// Stateless Python views query this store; no Python element index is published.
    fn store_keys(&self, py: Python<'_>, kind: &str) -> PyResult<Vec<String>> {
        py.detach(|| {
            let index = self.inner.lock().map_err(|e| e.to_string())?;
            if matches!(kind, "paths" | "summaries" | "search") {
                return Ok::<_, String>(index.ids().to_vec());
            }
            Ok(model_mapping(&index, kind)?.into_keys().collect())
        })
        .map_err(error)
    }
    fn store_len(&self, py: Python<'_>) -> PyResult<usize> {
        py.detach(|| {
            self.inner
                .lock()
                .map(|index| index.ids().len())
                .map_err(|e| e.to_string())
        })
        .map_err(error)
    }
    fn store_get<'py>(
        &self,
        py: Python<'py>,
        kind: &str,
        key: &str,
    ) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| {
                let index = self.inner.lock().map_err(|e| e.to_string())?;
                if matches!(kind, "paths" | "summaries" | "search") {
                    return index
                        .get(key)
                        .map(|record| model_value(&index, record, kind))
                        .transpose();
                }
                Ok::<_, String>(model_mapping(&index, kind)?.remove(key))
            })
            .map_err(error)?;
        match value {
            Some(value) => typed_to_py(py, &value),
            None => Err(pyo3::exceptions::PyKeyError::new_err(key.to_owned())),
        }
    }
    fn store_values<'py>(&self, py: Python<'py>, kind: &str) -> PyResult<Bound<'py, PyList>> {
        let values = py
            .detach(|| {
                let index = self.inner.lock().map_err(|e| e.to_string())?;
                index
                    .ids()
                    .iter()
                    .filter_map(|id| index.get(id))
                    .map(|record| model_value(&index, record, kind))
                    .collect::<Result<Vec<_>, String>>()
            })
            .map_err(error)?;
        let result = PyList::empty(py);
        for value in values {
            result.append(typed_to_py(py, &value)?)?;
        }
        Ok(result)
    }
    fn file_hashes(&self, py: Python<'_>) -> PyResult<Vec<(String, String, String)>> {
        py.detach(|| {
            let index = self.inner.lock().map_err(|e| e.to_string())?;
            let base = index.root().join("aspects");
            index
                .records()
                .iter()
                .map(|record| {
                    Ok((
                        record
                            .index_fields
                            .get("id")
                            .and_then(PyValue::text)
                            .ok_or("Record lacks id")?
                            .into(),
                        record
                            .path
                            .strip_prefix(&base)
                            .map_err(|e| e.to_string())?
                            .to_string_lossy()
                            .into_owned(),
                        record.file_hash.clone(),
                    ))
                })
                .collect::<Result<Vec<_>, String>>()
        })
        .map_err(error)
    }
    fn hierarchy_nodes(&self, py: Python<'_>) -> PyResult<Vec<(String, Option<String>)>> {
        py.detach(|| {
            let index = self.inner.lock().map_err(|e| e.to_string())?;
            Ok::<Vec<(String, Option<String>)>, String>(
                index
                    .records()
                    .iter()
                    .filter_map(|r| {
                        r.index_fields.get("id").and_then(PyValue::text).map(|id| {
                            (
                                id.to_owned(),
                                r.index_fields
                                    .get("parent")
                                    .and_then(PyValue::text)
                                    .map(str::to_owned),
                            )
                        })
                    })
                    .collect(),
            )
        })
        .map_err(error)
    }

    #[pyo3(signature=(include_records=true))]
    fn poll<'py>(&self, py: Python<'py>, include_records: bool) -> PyResult<Bound<'py, PyDict>> {
        let (mut delta, order, stamps, generation) = py
            .detach(|| {
                let mut index = self.inner.lock().map_err(|e| e.to_string())?;
                let delta = index.refresh()?;
                let changed = delta.parsed > 0 || !delta.deleted.is_empty();
                Ok::<_, String>((
                    delta,
                    if changed {
                        index.paths().to_vec()
                    } else {
                        vec![]
                    },
                    if changed {
                        index.stamps().clone()
                    } else {
                        Default::default()
                    },
                    index.generation,
                ))
            })
            .map_err(error)?;
        if delta.parsed == 0 && delta.deleted.is_empty() {
            let out = PyDict::new(py);
            out.set_item("generation", generation)?;
            out.set_item("parsed", 0)?;
            out.set_item("deleted", PyList::empty(py))?;
            return Ok(out);
        }
        if !include_records {
            delta.changed.clear();
        }
        delta_to_py(py, delta, order, stamps, generation)
    }
    #[new]
    #[pyo3(signature=(project_path,schema="{}"))]
    fn new(py: Python<'_>, project_path: String, schema: &str) -> PyResult<Self> {
        let inner = py
            .detach(|| {
                let schema: Schema = serde_json::from_str(schema).map_err(|e| e.to_string())?;
                ModelIndex::open(project_path, schema)
            })
            .map_err(error)?;
        Ok(Self {
            inner: Mutex::new(inner),
        })
    }
    fn set_schema(&self, py: Python<'_>, schema: &str) -> PyResult<()> {
        py.detach(|| {
            let schema: Schema = serde_json::from_str(schema).map_err(|e| e.to_string())?;
            self.inner
                .lock()
                .map_err(|e| e.to_string())?
                .set_schema(schema);
            Ok::<_, String>(())
        })
        .map_err(error)
    }
    #[pyo3(signature=(paths=None, include_records=true))]
    fn refresh<'py>(
        &self,
        py: Python<'py>,
        paths: Option<Vec<String>>,
        include_records: bool,
    ) -> PyResult<Bound<'py, PyDict>> {
        let (mut delta, order, stamps, generation) = py
            .detach(|| {
                let mut index = self.inner.lock().map_err(|e| e.to_string())?;
                let delta = if let Some(paths) = paths {
                    index.apply(&paths.into_iter().map(Into::into).collect::<Vec<_>>())?
                } else {
                    index.refresh()?
                };
                Ok::<_, String>((
                    delta,
                    index.paths().to_vec(),
                    index.stamps().clone(),
                    index.generation,
                ))
            })
            .map_err(error)?;
        if !include_records {
            delta.changed.clear();
        }
        delta_to_py(py, delta, order, stamps, generation)
    }
    fn fingerprint<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let (fp, stamps) = py
            .detach(|| self.inner.lock().map_err(|e| e.to_string())?.fingerprint())
            .map_err(error)?;
        let out = PyDict::new(py);
        out.set_item("fingerprint", fp)?;
        let values = PyDict::new(py);
        for (path, stamp) in stamps {
            values.set_item(
                path.to_string_lossy().as_ref(),
                (stamp.mtime_ns, stamp.size),
            )?;
        }
        out.set_item("stamps", values)?;
        Ok(out)
    }
    fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        let (delta, paths, stamps, generation) = py
            .detach(|| {
                let index = self.inner.lock().map_err(|e| e.to_string())?;
                let fingerprint = index.indexed_fingerprint();
                Ok::<_, String>((
                    Delta {
                        changed: index.records(),
                        fingerprint,
                        ..Default::default()
                    },
                    index.paths().to_vec(),
                    index.stamps().clone(),
                    index.generation,
                ))
            })
            .map_err(error)?;
        delta_to_py(py, delta, paths, stamps, generation)
    }
    fn records<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyList>> {
        let records = py
            .detach(|| {
                self.inner
                    .lock()
                    .map(|index| index.records())
                    .map_err(|e| e.to_string())
            })
            .map_err(error)?;
        let list = PyList::empty(py);
        for record in records {
            list.append(record_to_py(py, &record)?)?;
        }
        Ok(list)
    }
    fn raw_read<'py>(
        &self,
        py: Python<'py>,
        path: String,
    ) -> PyResult<(Bound<'py, PyAny>, String)> {
        let (fm, body) = py
            .detach(|| {
                self.inner
                    .lock()
                    .map_err(|e| e.to_string())?
                    .raw_read(std::path::Path::new(&path))
            })
            .map_err(error)?;
        Ok((typed_to_py(py, &fm)?, body))
    }
    fn reverse_relationships<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| {
                self.inner
                    .lock()
                    .map(|index| {
                        serde_json::to_value(index.reverse_relationships()?)
                            .map_err(|e| e.to_string())
                    })
                    .map_err(|e| e.to_string())?
            })
            .map_err(error)?;
        json_to_py(py, &value)
    }
}
fn model_value(index: &ModelIndex, record: &Record, kind: &str) -> Result<PyValue, String> {
    Ok(match kind {
        "summaries" => record.summary()?,
        "search" => PyValue::string(record.search_text()),
        "paths" => PyValue::string(
            record
                .path
                .strip_prefix(index.root().join("aspects"))
                .expect("model path")
                .to_string_lossy()
                .as_ref(),
        ),
        _ => unreachable!("invalid element mapping"),
    })
}
fn model_mapping(index: &ModelIndex, kind: &str) -> Result<BTreeMap<String, PyValue>, String> {
    let mut result: BTreeMap<String, PyValue> = BTreeMap::new();
    if kind == "duplicates" {
        for record in index.records() {
            let id = record
                .index_fields
                .get("id")
                .and_then(PyValue::text)
                .unwrap_or("");
            if let PyValue::Seq(paths) = result
                .entry(id.into())
                .or_insert_with(|| PyValue::Seq(vec![]))
            {
                paths.push(model_value(index, &record, "paths")?);
            }
        }
        result.retain(|_, value| value.sequence().is_some_and(|paths| paths.len() > 1));
        return Ok(result);
    }
    for id in index.ids() {
        let record = index.get(id).expect("indexed id");
        let aspect = record
            .index_fields
            .get("aspect")
            .and_then(PyValue::text)
            .unwrap_or("");
        match kind {
            "aspects" => {
                if !aspect.is_empty()
                    && let PyValue::Seq(ids) = result
                        .entry(aspect.into())
                        .or_insert_with(|| PyValue::Seq(vec![]))
                {
                    ids.push(PyValue::string(id.as_str()));
                }
            }
            "titles" => {
                let title = record
                    .index_fields
                    .get("title")
                    .and_then(PyValue::text)
                    .unwrap_or("");
                if !title.is_empty() {
                    result
                        .entry(aspect.into())
                        .or_insert_with(|| PyValue::Map(vec![]))
                        .put(title.trim().to_lowercase(), PyValue::string(id.as_str()));
                }
            }
            _ => return Err(format!("Unknown model mapping: {kind}")),
        }
    }
    Ok(result)
}
fn delta_to_py<'py>(
    py: Python<'py>,
    delta: Delta,
    order: Vec<std::path::PathBuf>,
    stamps: std::collections::HashMap<std::path::PathBuf, se_model_index::Stamp>,
    generation: u64,
) -> PyResult<Bound<'py, PyDict>> {
    let out = PyDict::new(py);
    let changed = PyList::empty(py);
    for record in delta.changed {
        changed.append(record_to_py(py, &record)?)?;
    }
    out.set_item("changed", changed)?;
    out.set_item("generation", generation)?;
    out.set_item(
        "deleted",
        delta
            .deleted
            .iter()
            .map(|p| p.to_string_lossy().into_owned())
            .collect::<Vec<_>>(),
    )?;
    out.set_item(
        "paths",
        order
            .iter()
            .map(|p| p.to_string_lossy().into_owned())
            .collect::<Vec<_>>(),
    )?;
    out.set_item("parsed", delta.parsed)?;
    out.set_item("fingerprint", delta.fingerprint)?;
    let values = PyDict::new(py);
    for (path, stamp) in stamps {
        values.set_item(
            path.to_string_lossy().as_ref(),
            (stamp.mtime_ns, stamp.size),
        )?;
    }
    out.set_item("stamps", values)?;
    Ok(out)
}
#[pyfunction]
fn fold_projection<'py>(
    py: Python<'py>,
    recipe: &str,
    state: &str,
    events: &str,
) -> PyResult<Bound<'py, PyAny>> {
    let state = py
        .detach(|| {
            let recipe = serde_json::from_str(recipe).map_err(|e| e.to_string())?;
            let state = serde_json::from_str(state).map_err(|e| e.to_string())?;
            let events = serde_json::from_str(events).map_err(|e| e.to_string())?;
            se_journal_index::projection::fold_values(&recipe, state, events)
        })
        .map_err(error)?;
    json_to_py(py, &state)
}
#[pyfunction]
#[pyo3(signature=(path,schema="{}"))]
fn parse_file<'py>(py: Python<'py>, path: String, schema: &str) -> PyResult<Bound<'py, PyAny>> {
    let record = py
        .detach(|| {
            let schema: Schema = serde_json::from_str(schema).map_err(|e| e.to_string())?;
            se_model_index::parse_file(std::path::Path::new(&path), &schema)
        })
        .map_err(error)?;
    if let Some(record) = record {
        Ok(record_to_py(py, &record)?.into_any())
    } else {
        Ok(py.None().into_bound(py))
    }
}
/// Immutable membership; only a bounded page is decoded or boxed in Python.
#[pyclass(name = "EventCursor", module = "spec_editor_core")]
struct PyEventCursor {
    inner: Mutex<se_journal_index::stream::Cursor>,
    length: usize,
}

#[pyclass(name = "SqlEventCursor", module = "spec_editor_core")]
struct PySqlCursor {
    inner: Mutex<se_journal_index::stream::Stream>,
}
#[pymethods]
impl PySqlCursor {
    #[getter]
    fn last_seq(&self) -> PyResult<i64> {
        Ok(self.inner.lock().map_err(error)?.last_seq)
    }
    #[pyo3(signature=(limit=2048))]
    fn read<'py>(&self, py: Python<'py>, limit: usize) -> PyResult<Bound<'py, PyAny>> {
        let values = py
            .detach(|| {
                self.inner
                    .lock()
                    .map_err(|e| e.to_string())?
                    .read_values(limit)
            })
            .map_err(error)?;
        json_to_py(py, &Value::Array(values))
    }
}
#[pymethods]
impl PyEventCursor {
    fn last_sequence(&self, py: Python<'_>) -> PyResult<Option<i64>> {
        py.detach(|| {
            self.inner
                .lock()
                .map_err(|e| e.to_string())?
                .last_sequence()
        })
        .map_err(error)
    }
    fn retain_kinds(&mut self, py: Python<'_>, kinds: Vec<String>) -> PyResult<()> {
        self.length = py
            .detach(|| {
                let mut cursor = self.inner.lock().map_err(|e| e.to_string())?;
                cursor.retain_kinds(&kinds)?;
                Ok::<_, String>(cursor.len())
            })
            .map_err(error)?;
        Ok(())
    }
    fn __len__(&self) -> usize {
        self.length
    }
    fn read<'py>(&self, py: Python<'py>, start: usize, stop: usize) -> PyResult<Bound<'py, PyAny>> {
        if stop < start || stop - start > 2048 {
            return Err(error("Cursor pages must contain at most 2048 events"));
        }
        let values = py
            .detach(|| {
                self.inner
                    .lock()
                    .map_err(|e| e.to_string())?
                    .read_values(start, stop)
            })
            .map_err(error)?;
        json_to_py(py, &Value::Array(values))
    }
}

#[pyclass(name = "JournalIndex", module = "spec_editor_core", weakref)]
struct PyJournal {
    inner: Mutex<JournalIndex>,
    projections: Mutex<std::collections::HashMap<String, se_journal_index::projection::Projection>>,
}
#[pymethods]
impl PyJournal {
    #[staticmethod]
    #[pyo3(signature=(project_path,query="{}",cutoff=None))]
    fn stream(
        py: Python<'_>,
        project_path: String,
        query: &str,
        cutoff: Option<String>,
    ) -> PyResult<PySqlCursor> {
        let stream = py
            .detach(|| {
                let q = serde_json::from_str(query).map_err(|e| e.to_string())?;
                if let Some(cutoff) = cutoff {
                    se_journal_index::stream::Stream::open_at(
                        std::path::Path::new(&project_path),
                        q,
                        cutoff,
                    )
                } else {
                    se_journal_index::stream::Stream::open(std::path::Path::new(&project_path), q)
                }
            })
            .map_err(error)?;
        Ok(PySqlCursor {
            inner: Mutex::new(stream),
        })
    }
    #[new]
    #[pyo3(signature=(project_path,cutoff=None))]
    fn new(py: Python<'_>, project_path: String, cutoff: Option<String>) -> PyResult<Self> {
        let inner = py
            .detach(|| {
                if let Some(cutoff) = cutoff {
                    JournalIndex::with_hot_window(project_path, cutoff)
                } else {
                    JournalIndex::open(project_path)
                }
            })
            .map_err(error)?;
        Ok(Self {
            inner: Mutex::new(inner),
            projections: Mutex::default(),
        })
    }
    #[pyo3(signature=(query="{}"))]
    fn cursor(&self, py: Python<'_>, query: &str) -> PyResult<PyEventCursor> {
        let cursor = py
            .detach(|| {
                let q: Query = serde_json::from_str(query).map_err(|e| e.to_string())?;
                self.inner.lock().map_err(|e| e.to_string())?.cursor(&q)
            })
            .map_err(error)?;
        let length = cursor.len();
        Ok(PyEventCursor {
            inner: Mutex::new(cursor),
            length,
        })
    }
    #[pyo3(signature=(query="{}"))]
    fn query<'py>(&self, py: Python<'py>, query: &str) -> PyResult<Bound<'py, PyAny>> {
        let mut cursor = py
            .detach(|| {
                let q: Query = serde_json::from_str(query).map_err(|e| e.to_string())?;
                self.inner.lock().map_err(|e| e.to_string())?.cursor(&q)
            })
            .map_err(error)?;
        let result = PyList::empty(py);
        for start in (0..cursor.len()).step_by(2048) {
            let values = py
                .detach(|| cursor.read_values(start, (start + 2048).min(cursor.len())))
                .map_err(error)?;
            for value in &values {
                result.append(json_to_py(py, value)?)?;
            }
        }
        Ok(result.into_any())
    }
    #[pyo3(signature=(query="{}"))]
    fn ids(&self, py: Python<'_>, query: &str) -> PyResult<Vec<i64>> {
        py.detach(|| {
            let q: Query = serde_json::from_str(query).map_err(|e| e.to_string())?;
            self.inner
                .lock()
                .map_err(|e| e.to_string())?
                .cursor(&q)?
                .sequences()
        })
        .map_err(error)
    }
    #[pyo3(signature=(recipe,initial=None,query="{}"))]
    fn project<'py>(
        &self,
        py: Python<'py>,
        recipe: &str,
        initial: Option<&str>,
        query: &str,
    ) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| {
                let recipe: se_journal_index::projection::Recipe =
                    serde_json::from_str(recipe).map_err(|e| e.to_string())?;
                let initial = initial
                    .map(serde_json::from_str)
                    .transpose()
                    .map_err(|e| e.to_string())?;
                let query: Query = serde_json::from_str(query).map_err(|e| e.to_string())?;
                let mut index = self.inner.lock().map_err(|e| e.to_string())?;
                let mut cache = self.projections.lock().map_err(|e| e.to_string())?;
                se_journal_index::projection::project(
                    &mut index, &mut cache, &recipe, initial, &query,
                )
            })
            .map_err(error)?;
        json_to_py(py, &value)
    }
    fn last_seq(&self, py: Python<'_>) -> PyResult<i64> {
        py.detach(|| self.inner.lock().map_err(|e| e.to_string())?.last_seq())
            .map_err(error)
    }
    fn refresh(&self, py: Python<'_>) -> PyResult<usize> {
        py.detach(|| self.inner.lock().map_err(|e| e.to_string())?.refresh())
            .map_err(error)
    }
    fn bounds<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| {
                self.inner
                    .lock()
                    .map(|index| index.bounds())
                    .map_err(|e| e.to_string())
            })
            .map_err(error)?;
        json_to_py(py, &value)
    }
    fn stats<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| {
                self.inner
                    .lock()
                    .map(|index| index.stats())
                    .map_err(|e| e.to_string())
            })
            .map_err(error)?;
        json_to_py(py, &value)
    }
    fn folded<'py>(&self, py: Python<'py>, kind: String) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| {
                self.inner
                    .lock()
                    .map(|index| index.folded(&kind))
                    .map_err(|e| e.to_string())
            })
            .map_err(error)?;
        json_to_py(py, &value)
    }
    #[pyo3(signature=(query,keys,token=None))]
    fn changed_groups<'py>(
        &self,
        py: Python<'py>,
        query: &str,
        keys: Vec<Vec<String>>,
        token: Option<&str>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| {
                let q: Query = serde_json::from_str(query).map_err(|e| e.to_string())?;
                let token: Option<Token> = token
                    .map(serde_json::from_str)
                    .transpose()
                    .map_err(|e| e.to_string())?;
                self.inner
                    .lock()
                    .map_err(|e| e.to_string())?
                    .changed_groups(&q, &keys, token)
            })
            .map_err(error)?;
        json_to_py(py, &value)
    }
    #[pyo3(signature=(query,recipe,pending="[]",refresh=true))]
    fn answer<'py>(
        &self,
        py: Python<'py>,
        query: &str,
        recipe: &str,
        pending: &str,
        refresh: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| {
                let q: Query = serde_json::from_str(query).map_err(|e| e.to_string())?;
                let recipe: se_journal_index::answer::Recipe =
                    serde_json::from_str(recipe).map_err(|e| e.to_string())?;
                let pending: Vec<Value> =
                    serde_json::from_str(pending).map_err(|e| e.to_string())?;
                self.inner
                    .lock()
                    .map_err(|e| e.to_string())?
                    .answer_with_refresh(&q, &recipe, &pending, refresh)
            })
            .map_err(error)?;
        json_to_py(py, &value)
    }
    #[pyo3(signature=(query,keys,values,operation,predicate="{}"))]
    fn reduce<'py>(
        &self,
        py: Python<'py>,
        query: &str,
        keys: Vec<Vec<String>>,
        values: Vec<Vec<String>>,
        operation: &str,
        predicate: &str,
    ) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| {
                let q: Query = serde_json::from_str(query).map_err(|e| e.to_string())?;
                let predicate: BTreeMap<String, Vec<Value>> =
                    serde_json::from_str(predicate).map_err(|e| e.to_string())?;
                self.inner
                    .lock()
                    .map_err(|e| e.to_string())?
                    .reduce(&q, &keys, &values, operation, &predicate)
            })
            .map_err(error)?;
        json_to_py(py, &value)
    }
}
#[pyclass(name = "KeySet", module = "spec_editor_core")]
struct PyKeySet {
    inner: Mutex<se_journal_index::key_set::KeySet>,
}
#[pymethods]
impl PyKeySet {
    #[new]
    fn new(py: Python<'_>, path: String) -> PyResult<Self> {
        Ok(Self {
            inner: Mutex::new(
                py.detach(|| se_journal_index::key_set::KeySet::open(path))
                    .map_err(error)?,
            ),
        })
    }
    fn add(&self, py: Python<'_>, keys: Vec<Vec<String>>) -> PyResult<usize> {
        py.detach(|| self.inner.lock().map_err(|e| e.to_string())?.add(&keys))
            .map_err(error)
    }
    fn contains(&self, py: Python<'_>, key: Vec<String>) -> PyResult<bool> {
        py.detach(|| self.inner.lock().map_err(|e| e.to_string())?.contains(&key))
            .map_err(error)
    }
    fn metadata(&self, py: Python<'_>, seq: i64, day: &str) -> PyResult<()> {
        py.detach(|| {
            self.inner
                .lock()
                .map_err(|e| e.to_string())?
                .metadata(seq, day)
        })
        .map_err(error)
    }
    fn snapshot<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let value = py
            .detach(|| self.inner.lock().map_err(|e| e.to_string())?.snapshot())
            .map_err(error)?;
        json_to_py(py, &value)
    }
    fn checkpoint(&self, py: Python<'_>) -> PyResult<()> {
        py.detach(|| self.inner.lock().map_err(|e| e.to_string())?.checkpoint())
            .map_err(error)
    }
}
#[pymodule]
fn _native(module: &Bound<'_, PyModule>) -> PyResult<()> {
    module.add_class::<PyJournal>()?;
    module.add_class::<tracestorage::PyTrace>()?;
    module.add_class::<content_store::PyContentStore>()?;
    module.add_class::<model_history::PyHistory>()?;
    module.add_class::<journal_receiver::PyReceiver>()?;
    module.add_class::<journal_receiver::PyFifoJournal>()?;
    module.add_class::<PyEventCursor>()?;
    module.add_class::<PySqlCursor>()?;
    module.add_class::<PyKeySet>()?;
    module.add_class::<PyModel>()?;
    module.add_class::<watcher::PyProjectWatcher>()?;
    module.add_function(wrap_pyfunction!(existing_canonical_path, module)?)?;
    module.add_function(wrap_pyfunction!(parse_file, module)?)?;
    module.add_function(wrap_pyfunction!(classify_frontmatter_keys, module)?)?;
    module.add_function(wrap_pyfunction!(fold_projection, module)?)?;
    module.add_function(wrap_pyfunction!(
        watcher::watch_project_changes_native,
        module
    )?)?;
    module.add_function(wrap_pyfunction!(code_index::scan_markers_native, module)?)?;
    module.add_function(wrap_pyfunction!(
        code_index::resolve_marker_symbol_native,
        module
    )?)?;
    module.add_function(wrap_pyfunction!(
        code_index::parse_file_bindings_native,
        module
    )?)?;
    module.add_function(wrap_pyfunction!(
        code_index::build_code_index_native,
        module
    )?)?;
    module.add_function(wrap_pyfunction!(code_index::held_index_native, module)?)?;
    module.add_function(wrap_pyfunction!(
        code_index::clear_code_index_native,
        module
    )?)?;
    module.add("ABI_MINIMUM", "3.12")?;
    Ok(())
}
