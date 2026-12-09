//! Supplied paths and work investigations; no path search or task inference.
use crate::{
    Diagnostic, Snapshot,
    coverage::EvidenceState,
    prepared::{PreparedEvidence, PreparedView},
};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use ts_rs::TS;

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedTraces {
    pub title: String,
    pub definition: String,
    pub anchor_ids: Vec<String>,
    pub paths: Vec<PreparedTracePath>,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedTracePath {
    pub id: String,
    pub title: String,
    pub explanation: String,
    pub completeness: TraceCompleteness,
    pub evidence_state: EvidenceState,
    /// Ordered walk; repeated elements/records are valid for cycles.
    pub element_ids: Vec<String>,
    pub relationship_ids: Vec<String>,
    pub evidence: Vec<PreparedEvidence>,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub enum TraceCompleteness {
    Complete,
    Partial,
    Unknown,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedWork {
    pub title: String,
    pub definition: String,
    pub lanes: Vec<WorkLane>,
    pub items: Vec<PreparedWorkItem>,
    pub priority_order: Vec<String>,
    pub priority_definition: String,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WorkLane {
    pub id: String,
    pub title: String,
    pub description: String,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedWorkItem {
    pub id: String,
    pub title: String,
    pub explanation: String,
    pub kind: WorkKind,
    pub lane_id: String,
    pub evidence_state: EvidenceState,
    pub element_ids: Vec<String>,
    pub trace_ids: Vec<String>,
    pub blocked_by: Vec<String>,
    pub evidence: Vec<PreparedEvidence>,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub enum WorkKind {
    Gap,
    Task,
    Question,
}

pub fn validate_investigations(snapshot: &Snapshot, view: &PreparedView) -> Vec<Diagnostic> {
    let mut errors = vec![];
    let mut check = |valid: bool, path: &str, message: &str| {
        if !valid {
            errors.push(Diagnostic {
                code: "prepared_invalid".into(),
                source_path: path.into(),
                message: message.into(),
            });
        }
    };
    let members: BTreeSet<_> = view.scope.element_ids.iter().map(String::as_str).collect();
    let scoped_records: BTreeSet<_> = view
        .scope
        .relationship_ids
        .iter()
        .map(String::as_str)
        .collect();
    let records: BTreeMap<_, _> = snapshot
        .relationships
        .iter()
        .map(|r| (r.id.as_str(), r))
        .collect();
    let elements: BTreeSet<_> = snapshot.elements.iter().map(|e| e.id.as_str()).collect();
    let evidence_valid = |e: &PreparedEvidence| match e {
        PreparedEvidence::Element(id) => elements.contains(id.as_str()),
        PreparedEvidence::Relationship(id) => records.contains_key(id.as_str()),
    };
    let mut path_ids = BTreeSet::new();
    if let Some(traces) = &view.traces {
        check(
            !traces.title.trim().is_empty() && !traces.definition.trim().is_empty(),
            "traces",
            "Trace title and definition are required",
        );
        let anchors: BTreeSet<_> = traces.anchor_ids.iter().map(String::as_str).collect();
        check(
            anchors.len() == traces.anchor_ids.len()
                && anchors.iter().all(|id| members.contains(id)),
            "traces.anchorIds",
            "Anchors must be unique scoped elements",
        );
        for path in &traces.paths {
            check(
                !path.id.trim().is_empty() && path_ids.insert(path.id.as_str()),
                "traces.paths.id",
                "Trace IDs must be nonempty and unique",
            );
            check(
                !path.title.trim().is_empty() && !path.explanation.trim().is_empty(),
                "traces.paths",
                "Trace title and explanation are required",
            );
            check(
                !path.element_ids.is_empty()
                    && path
                        .element_ids
                        .iter()
                        .all(|id| members.contains(id.as_str())),
                "traces.paths.elementIds",
                "Paths require known scoped elements",
            );
            check(
                path.element_ids
                    .iter()
                    .any(|id| anchors.contains(id.as_str())),
                "traces.paths.anchor",
                "Every path must contain a declared anchor",
            );
            check(
                path.element_ids.len() == path.relationship_ids.len() + 1,
                "traces.paths.relationshipIds",
                "Each consecutive element pair requires exactly one captured relationship record",
            );
            check(
                path.evidence_state != EvidenceState::Unloaded
                    || path.completeness != TraceCompleteness::Complete,
                "traces.paths.evidenceState",
                "Unloaded evidence cannot establish a complete trace",
            );
            for (i, id) in path.relationship_ids.iter().enumerate() {
                check(
                    scoped_records.contains(id.as_str()),
                    "traces.paths.relationshipIds",
                    "Trace records must belong to the explicit relationship scope",
                );
                if let (Some(record), Some(from), Some(to)) = (
                    records.get(id.as_str()),
                    path.element_ids.get(i),
                    path.element_ids.get(i + 1),
                ) {
                    check(
                        (&record.source == from && &record.target == to)
                            || (&record.source == to && &record.target == from),
                        "traces.paths.relationshipIds",
                        "Trace record does not connect its consecutive endpoints",
                    );
                }
            }
            for e in &path.evidence {
                check(
                    evidence_valid(e),
                    "traces.paths.evidence",
                    "Unknown evidence reference",
                );
            }
        }
    }
    if let Some(work) = &view.work {
        check(
            !work.title.trim().is_empty()
                && !work.definition.trim().is_empty()
                && !work.priority_definition.trim().is_empty(),
            "work",
            "Work title, definition, and priority definition are required",
        );
        let mut lanes = BTreeSet::new();
        for lane in &work.lanes {
            check(
                !lane.id.trim().is_empty()
                    && lanes.insert(lane.id.as_str())
                    && !lane.title.trim().is_empty()
                    && !lane.description.trim().is_empty(),
                "work.lanes",
                "Lanes require unique nonempty IDs, titles, and descriptions",
            );
        }
        let mut items = BTreeSet::new();
        for item in &work.items {
            check(
                !item.id.trim().is_empty() && items.insert(item.id.as_str()),
                "work.items.id",
                "Work item IDs must be nonempty and unique",
            );
            check(
                !item.title.trim().is_empty() && !item.explanation.trim().is_empty(),
                "work.items",
                "Work item title and explanation are required",
            );
            check(
                lanes.contains(item.lane_id.as_str()),
                "work.items.laneId",
                "Unknown lane ID",
            );
            let targets: BTreeSet<_> = item.element_ids.iter().map(String::as_str).collect();
            check(
                !targets.is_empty()
                    && targets.len() == item.element_ids.len()
                    && targets.iter().all(|id| members.contains(id)),
                "work.items.elementIds",
                "Work items require unique scoped target elements",
            );
            let traces: BTreeSet<_> = item.trace_ids.iter().map(String::as_str).collect();
            check(
                traces.len() == item.trace_ids.len()
                    && traces.iter().all(|id| path_ids.contains(id)),
                "work.items.traceIds",
                "Unknown or duplicate trace ID",
            );
            check(
                item.kind != WorkKind::Gap
                    || (item.evidence_state != EvidenceState::Unloaded
                        && !item.evidence.is_empty()),
                "work.items.evidenceState",
                "Gap conclusions require supplied evidence; unloaded evidence is a question, not a gap",
            );
            for e in &item.evidence {
                check(
                    evidence_valid(e),
                    "work.items.evidence",
                    "Unknown evidence reference",
                );
            }
        }
        let order: BTreeSet<_> = work.priority_order.iter().map(String::as_str).collect();
        check(
            order == items && order.len() == work.priority_order.len(),
            "work.priorityOrder",
            "Producer priority order must contain every work item exactly once",
        );
        for item in &work.items {
            let blockers: BTreeSet<_> = item.blocked_by.iter().map(String::as_str).collect();
            check(
                blockers.len() == item.blocked_by.len()
                    && blockers
                        .iter()
                        .all(|id| items.contains(id) && *id != item.id),
                "work.items.blockedBy",
                "Blockers must be unique known work items other than the item itself",
            );
        }
    }
    errors
}
