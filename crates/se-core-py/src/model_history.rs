//! Read-only history API; explicit owner preparation is separate from reads.
use super::*;
use se_journal_index::{
    backend::{Backend, EmbeddedBackend},
    model_history::{self as history, timeline},
};
use std::path::Path;

#[pyclass(name = "ModelHistory", module = "spec_editor_core")]
pub(crate) struct PyHistory {
    backend: EmbeddedBackend,
    project: String,
    schema: Schema,
}
#[pymethods]
impl PyHistory {
    #[new]
    #[pyo3(signature=(project_path,schema="{}"))]
    fn new(py: Python<'_>, project_path: String, schema: &str) -> PyResult<Self> {
        let schema = serde_json::from_str(schema).map_err(error)?;
        let backend = py
            .detach(|| EmbeddedBackend::open_readonly(Path::new(&project_path)))
            .map_err(error)?;
        Ok(Self {
            backend,
            project: project_path,
            schema,
        })
    }
    /// Receiving owner calls during explicit migration/preparation, never from reads.
    #[pyo3(signature=(model,interval=4096))]
    fn _prepare<'py>(
        &self,
        py: Python<'py>,
        model: PyRef<'_, PyModel>,
        interval: u64,
    ) -> PyResult<Bound<'py, PyAny>> {
        py.import("spec_editor_core_bridge.activation")?
            .getattr("require_access")?
            .call1((&self.project,))?;
        let model_inner = &model.inner;
        let result = py
            .detach(|| {
                let started=std::time::Instant::now();
                let backend = EmbeddedBackend::open(Path::new(&self.project))?;
                let folded = history::fold(&backend)?;
                let fold_seconds=started.elapsed().as_secs_f64();
                let history: history::State =
                    serde_json::from_value(folded.value.clone()).map_err(|e| e.to_string())?;
                if history.first_hashed_seq.is_none() {
                    return Ok::<_, String>(serde_json::json!({"last_folded_seq":folded.seq,"counts":history.counts,
                        "fold_seconds":fold_seconds,"baseline_seconds":0.0,"checkpoint_seconds":0.0}));
                }
                let baseline_start=std::time::Instant::now();
                let baseline = if backend.projection_state(timeline::TIMELINE)?.is_none() {
                    let index = model_inner.lock().map_err(|e| e.to_string())?;
                    let base = Path::new(&self.project).join("aspects");
                    let mut baseline = vec![];
                    for record in index.records() {
                        let path = record
                            .path
                            .strip_prefix(&base)
                            .map_err(|_| "Baseline index belongs to another project")?;
                        let raw = std::fs::read(&record.path).map_err(|e| e.to_string())?;
                        let hash = backend.put_blob("blobs", ".md", &raw)?;
                        if hash != record.file_hash {
                            return Err("Migration baseline file changed; refresh and retry".into());
                        }
                        baseline.push(timeline::ElementRef {
                            element_id: record
                                .index_fields
                                .get("id")
                                .and_then(PyValue::text)
                                .ok_or("Missing baseline id")?
                                .into(),
                            path: path.to_string_lossy().as_ref().into(),
                            hash,
                            version: None,
                            unverified_before_seq: None,
                            path_inferred: false,
                        });
                    }
                    Some(baseline)
                } else {
                    None
                };
                let baseline_seconds=baseline_start.elapsed().as_secs_f64();
                let checkpoint_start=std::time::Instant::now();
                timeline::checkpoint(&backend, baseline, interval)?;
                Ok(serde_json::json!({"last_folded_seq":folded.seq,"counts":history.counts,
                    "fold_seconds":fold_seconds,"baseline_seconds":baseline_seconds,"checkpoint_seconds":checkpoint_start.elapsed().as_secs_f64()}))
            })
            .map_err(error)?;
        json_to_py(py, &result)
    }
    /// Explicit owning writer hook, called only after a durable history append.
    #[pyo3(signature=(interval=4096))]
    fn _advance(&self, py: Python<'_>, interval: u64) -> PyResult<()> {
        py.import("spec_editor_core_bridge.activation")?
            .getattr("require_access")?
            .call1((&self.project,))?;
        py.detach(|| {
            let backend = EmbeddedBackend::open(Path::new(&self.project))?;
            let folded = history::fold(&backend)?;
            if folded.value["first_hashed_seq"].is_number() {
                timeline::checkpoint(&backend, None, interval)?;
            }
            Ok::<_, String>(())
        })
        .map_err(error)
    }
    #[pyo3(signature=(element_id,limit=100))]
    fn element_history<'py>(
        &self,
        py: Python<'py>,
        element_id: &str,
        limit: usize,
    ) -> PyResult<Bound<'py, PyAny>> {
        let result = py
            .detach(|| history::element_history(&self.backend, element_id, limit))
            .map_err(error)?;
        json_to_py(py, &result)
    }
    fn element_version<'py>(
        &self,
        py: Python<'py>,
        element_id: &str,
        version: u64,
    ) -> PyResult<Bound<'py, PyAny>> {
        let result = py
            .detach(|| history::element_version(&self.backend, element_id, version))
            .map_err(error)?;
        json_to_py(py, &result.unwrap_or(Value::Null))
    }
    #[pyo3(signature=(*,seq=None,ts=None))]
    fn model_state_at<'py>(
        &self,
        py: Python<'py>,
        seq: Option<i64>,
        ts: Option<&str>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let (result,records)=py.detach(||{
            let mut result=timeline::state_at(&self.backend,seq,ts)?;
            let mut records=vec![];let mut errors=vec![];
            if let Some(elements)=result["elements"].as_array(){
                for element in elements{
                    let hash=element["hash"].as_str().ok_or("Historical element lacks hash")?;
                    let text=String::from_utf8(self.backend.get_blob(hash)?.ok_or("Historical element text disappeared")?).map_err(|e|e.to_string())?;
                    let path=Path::new(&self.project).join("aspects").join(element["path"].as_str().unwrap_or(""));
                    let stamp=se_model_index::Stamp{mtime_ns:0,size:text.len() as u64};
                    match se_model_index::parse_text(&path,&text,stamp,&self.schema){
                        Ok(Some(record)) if record.index_fields.get("id").and_then(PyValue::text)==element["element_id"].as_str()=>records.push((record,text,element.clone())),
                        other=>errors.push(serde_json::json!({"element_id":element["element_id"],"hash":hash,"error":match other{Err(e)=>e,_=>"Text has missing or mismatched element id".into()}})),
                    }
                }
            }
            result["parse_errors"]=serde_json::json!(errors);
            Ok::<_,String>((result,records))
        }).map_err(error)?;
        let out = json_to_py(py, &result)?;
        if result["status"] == "ok" {
            let list = PyList::empty(py);
            for (record, text, reference) in records {
                let row = record_to_py(py, &record)?;
                row.set_item(
                    "frontmatter",
                    typed_to_py(py, &record.frontmatter().map_err(error)?)?,
                )?;
                row.set_item("body", &record.body)?;
                row.set_item("text", text)?;
                row.set_item("history", json_to_py(py, &reference)?)?;
                list.append(row)?;
            }
            out.set_item("elements", list)?;
        }
        Ok(out)
    }
    fn model_history_status<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyAny>> {
        let result=py.detach(||{
            let state=history::state(&self.backend)?;
            Ok::<_,String>(serde_json::json!({"last_folded_seq":state.seq,"journal_head":self.backend.journal_head()?,
                "counts":state.value["counts"],"history_begins_at_seq":state.value["first_hashed_seq"],
                "annotation_kinds":state.value["annotation_kinds"],"checkpoints":self.backend.projection_checkpoints(timeline::TIMELINE)?,
                "timeline":self.backend.projection_state(timeline::TIMELINE)?}))
        }).map_err(error)?;
        json_to_py(py, &result)
    }
    #[pyo3(signature=(element_id=None))]
    fn compatibility_state<'py>(
        &self,
        py: Python<'py>,
        element_id: Option<&str>,
    ) -> PyResult<Bound<'py, PyAny>> {
        let result=py.detach(||{
            let folded=history::state(&self.backend)?;
            let mut result=serde_json::json!({"elements":{},"runs":{},"foreign_writes":{},"last_seq":folded.seq,"history_counts":folded.value["counts"]});
            for row in history::rows(&self.backend,history::VERSIONS,element_id.map(str::to_owned),folded.seq)?{
                let v=&row.value;let id=v["element_id"].as_str().ok_or("Version missing id")?;
                if result["elements"].get(id).is_none(){result["elements"][id]=serde_json::json!({"versions":[],"current_hash":null});}
                result["elements"][id]["versions"].as_array_mut().unwrap().push(v.clone());
                result["elements"][id]["current_hash"]=v["after_hash"].clone();
                if let Some(run)=v["run_id"].as_str(){
                    if result["runs"].get(run).is_none(){result["runs"][run]=serde_json::json!({"elements":{}});}
                    let entries=&mut result["runs"][run]["elements"];
                    if entries.get(id).is_none(){entries[id]=serde_json::json!({"first_before_hash":v["before_hash"],"last_after_hash":null,"actions":[]});}
                    entries[id]["last_after_hash"]=v["after_hash"].clone();
                    entries[id]["actions"].as_array_mut().unwrap().push(v["action"].clone());
                }
            }
            Ok::<_,String>(result)
        }).map_err(error)?;
        json_to_py(py, &result)
    }
    /// Report only. Files come from the single Rust loader, with exact raw hashes.
    #[pyo3(signature=(files,deleted=Vec::new(),full=false))]
    fn drift<'py>(
        &self,
        py: Python<'py>,
        files: Vec<(String, String, String)>,
        deleted: Vec<String>,
        full: bool,
    ) -> PyResult<Bound<'py, PyAny>> {
        let result=py.detach(||{
            let state=history::state(&self.backend)?;
            let history:history::State=serde_json::from_value(state.value).map_err(|e|e.to_string())?;
            let ids:std::collections::HashSet<_>=files.iter().map(|(id,_,_)|id.as_str()).collect();
            let mut drift=vec![];
            for (id,path,file_hash) in &files{
                let head=history.heads.get(id);
                if head.and_then(|h|h.after_hash.as_ref())!=Some(file_hash){
                    drift.push(serde_json::json!({"element_id":id,"path":path,"file_hash":file_hash,
                        "last_version_hash":head.and_then(|h|h.after_hash.clone()),"last_version":head.map(|h|h.version),
                        "previously_deleted":head.is_some_and(|h|h.deleted),"class":if head.is_none(){"unversioned"}else{"diverged"}}));
                }
            }
            for (id,head) in &history.heads{
                if !head.deleted && !ids.contains(id.as_str()) && (full || deleted.iter().any(|p|Some(p.as_str())==head.path.as_str())){
                    drift.push(serde_json::json!({"element_id":id,"path":head.path,"status":head.status,"file_hash":null,
                        "last_version_hash":head.after_hash,"last_version":head.version,"previously_deleted":false,"class":"missing-file"}));
                }
            }
            Ok::<_,String>(serde_json::json!(drift))
        }).map_err(error)?;
        json_to_py(py, &result)
    }
}
