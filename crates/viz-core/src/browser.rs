//! The same pure operations are called by native parity tools and WebAssembly.
use crate::embedding::HostSnapshot;
use crate::{Diagnostic, Snapshot};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
#[derive(Serialize)]
pub struct CompiledModel {
    pub snapshot: Snapshot,
    pub uml: crate::uml::UmlDocument,
    pub bpmn: crate::bpmn::BpmnDocument,
    pub er: crate::er::ErDocument,
}
pub fn compile(packet: &HostSnapshot) -> Result<CompiledModel, String> {
    let project = packet.project()?;
    let profile = crate::profiles::resolve(&project.snapshot, packet.notation_profile.as_ref());
    let mut uml = crate::uml::compile_uml_with_profile(&project, profile.as_ref());
    let locations: BTreeMap<_, _> = packet
        .elements
        .iter()
        .map(|e| (&e.id, &e.code_locations))
        .collect();
    for element in &mut uml.elements {
        element.code_locations = locations[&element.id].clone();
    }
    let bpmn = crate::bpmn::compile_bpmn_with_profile(&project.snapshot, profile.as_ref());
    let mut er = crate::er::compile_er(&project, &uml);
    if !crate::profiles::feature(profile.as_ref(), "er") {
        er.entities.clear();
        er.relationships.clear();
        er.omitted_records.clear();
        er.diagnostics.clear();
    }
    Ok(CompiledModel {
        snapshot: project.snapshot,
        uml,
        bpmn,
        er,
    })
}
pub fn compile_json(input: &str) -> Result<String, String> {
    let packet = crate::snapshot_validation::parse(input)?;
    serde_json::to_string(&compile(&packet)?).map_err(|e| e.to_string())
}
pub fn validate_json(snapshot: &str, value: &str) -> Result<String, String> {
    let snapshot: Snapshot = serde_json::from_str(snapshot).map_err(|e| e.to_string())?;
    let validation = match serde_json::from_str(value) {
        Ok(view) => crate::prepared::validate_prepared(&snapshot, view),
        Err(error) => crate::prepared::PreparedValidation {
            view: None,
            diagnostics: vec![Diagnostic {
                code: "prepared_invalid".into(),
                source_path: "document".into(),
                message: error.to_string(),
            }],
        },
    };
    serde_json::to_string(&validation).map_err(|e| e.to_string())
}
#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct TraceQuery {
    pub start: String,
    pub direction: String,
    pub depth: usize,
    pub limit: usize,
    #[serde(default)]
    pub relationship_types: Vec<String>,
}
#[derive(Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TraceResult {
    pub element_ids: Vec<String>,
    pub relationship_ids: Vec<String>,
    pub unresolved_targets: Vec<String>,
    pub truncated: bool,
}
pub fn trace(snapshot: &Snapshot, query: &TraceQuery) -> Result<TraceResult, String> {
    let known: BTreeSet<_> = snapshot.elements.iter().map(|e| e.id.as_str()).collect();
    if !known.contains(query.start.as_str()) {
        return Err("Trace start is not loaded".into());
    }
    if !["outgoing", "incoming", "both"].contains(&query.direction.as_str())
        || query.depth > 16
        || query.limit == 0
        || query.limit > 2000
    {
        return Err("Invalid trace direction or bounds (depth <=16, limit 1..2000)".into());
    }
    let mut adjacency = BTreeMap::<&str, Vec<(&str, &str)>>::new();
    for r in &snapshot.relationships {
        if !query.relationship_types.is_empty()
            && !query.relationship_types.contains(&r.relationship_type)
        {
            continue;
        }
        if query.direction != "incoming" {
            adjacency
                .entry(&r.source)
                .or_default()
                .push((&r.target, &r.id));
        }
        if query.direction != "outgoing" {
            adjacency
                .entry(&r.target)
                .or_default()
                .push((&r.source, &r.id));
        }
    }
    let mut ids = BTreeSet::from([query.start.as_str()]);
    let mut records = BTreeSet::new();
    let mut missing = BTreeSet::new();
    let mut queue = VecDeque::from([(query.start.as_str(), 0)]);
    let mut truncated = false;
    while let Some((id, depth)) = queue.pop_front() {
        if depth >= query.depth {
            continue;
        }
        for &(target, record) in adjacency.get(id).into_iter().flatten() {
            if !known.contains(target) {
                records.insert(record);
                missing.insert(target);
                continue;
            }
            if !ids.contains(target) && ids.len() >= query.limit {
                truncated = true;
                continue;
            }
            records.insert(record);
            if ids.insert(target) {
                queue.push_back((target, depth + 1));
            }
        }
    }
    Ok(TraceResult {
        element_ids: ids.into_iter().map(str::to_string).collect(),
        relationship_ids: records.into_iter().map(str::to_string).collect(),
        unresolved_targets: missing.into_iter().map(str::to_string).collect(),
        truncated,
    })
}
pub fn trace_json(snapshot: &str, query: &str) -> Result<String, String> {
    let snapshot = serde_json::from_str(snapshot).map_err(|e| e.to_string())?;
    let query = serde_json::from_str(query).map_err(|e| e.to_string())?;
    serde_json::to_string(&trace(&snapshot, &query)?).map_err(|e| e.to_string())
}
pub fn coverage_json(snapshot: &str, view: &str) -> Result<String, String> {
    let validated: crate::prepared::PreparedValidation =
        serde_json::from_str(&validate_json(snapshot, view)?).map_err(|e| e.to_string())?;
    let Some(view) = validated.view else {
        return serde_json::to_string(&validated).map_err(|e| e.to_string());
    };
    let Some(coverage) = view.coverage else {
        return Err("No supplied coverage result".into());
    };
    let covered: BTreeSet<_> = coverage
        .assessments
        .iter()
        .filter(|a| {
            a.status == crate::coverage::CoverageStatus::Covered
                && a.evidence_state == crate::coverage::EvidenceState::Current
        })
        .map(|a| &a.element_id)
        .collect();
    let mapped: BTreeSet<_> = coverage.mappings.iter().map(|m| &m.source_id).collect();
    serde_json::to_string(&serde_json::json!({"covered":covered.len(),"eligible":coverage.source.element_ids.len(),"mappedSources":mapped.len(),"mappingRecords":coverage.mappings.len(),"definition":coverage.metric.definition})).map_err(|e|e.to_string())
}
