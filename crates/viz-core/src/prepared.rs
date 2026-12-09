//! Versioned prepared investigations. Validation does not perform analytics.
use crate::{Diagnostic, Snapshot};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use ts_rs::TS;

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedView {
    pub schema_version: u32,
    pub id: String,
    pub title: String,
    pub summary: String,
    pub project_id: String,
    pub source_revision: String,
    pub request_id: Option<String>,
    pub producer: PreparedProducer,
    pub scope: PreparedScope,
    pub lenses: Vec<PreparedLens>,
    pub findings: Vec<PreparedFinding>,
    pub initial_focus: Option<String>,
    /// Optional additive v1 capability; old prepared documents remain valid.
    #[serde(default)]
    pub coverage: Option<crate::coverage::PreparedCoverage>,
    #[serde(default)]
    pub traces: Option<crate::investigations::PreparedTraces>,
    #[serde(default)]
    pub work: Option<crate::investigations::PreparedWork>,
    #[serde(default)]
    pub narration: Option<crate::voice::PreparedNarration>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedRequestContext {
    pub schema_version: u32,
    pub project_id: String,
    pub source_revision: String,
    pub view_id: Option<String>,
    pub selected_element_ids: Vec<String>,
    pub selected_relationship_ids: Vec<String>,
    pub selected_mapping_ids: Vec<String>,
    pub selected_trace_ids: Vec<String>,
    pub selected_trace_hop: Option<u32>,
    pub selected_work_item_ids: Vec<String>,
    pub representation: String,
    #[serde(default)]
    pub data_notation: Option<String>,
    pub scope: PreparedRequestScope,
    pub lens_id: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(
    tag = "kind",
    content = "definition",
    rename_all = "camelCase",
    deny_unknown_fields
)]
pub enum PreparedRequestScope {
    Project,
    Prepared(PreparedScope),
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedProducer {
    pub name: String,
    pub kind: ProducerKind,
    pub description: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub enum ProducerKind {
    Fixture,
    External,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedScope {
    pub label: String,
    pub description: String,
    pub completeness: PreparedCompleteness,
    pub element_ids: Vec<String>,
    pub relationship_ids: Vec<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub enum PreparedCompleteness {
    Complete,
    Partial,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedLens {
    pub id: String,
    pub title: String,
    pub description: String,
    pub states: Vec<PreparedState>,
    pub annotations: Vec<PreparedAnnotation>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedState {
    pub id: String,
    pub label: String,
    pub color: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedAnnotation {
    pub element_id: String,
    pub state_id: String,
    pub explanation: String,
    pub evidence: Vec<PreparedEvidence>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(
    tag = "kind",
    content = "id",
    rename_all = "camelCase",
    deny_unknown_fields
)]
pub enum PreparedEvidence {
    Element(String),
    Relationship(String),
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedFinding {
    pub id: String,
    pub title: String,
    pub explanation: String,
    pub element_ids: Vec<String>,
    pub evidence: Vec<PreparedEvidence>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct PreparedValidation {
    pub view: Option<PreparedView>,
    pub diagnostics: Vec<Diagnostic>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct PreparedFixture {
    pub id: String,
    pub title: String,
    pub validation: PreparedValidation,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct PreparedCatalog {
    pub schema_version: u32,
    pub project_id: String,
    pub project_name: String,
    pub source_revision: String,
    pub fixtures: Vec<PreparedFixture>,
}

pub fn validate_prepared(snapshot: &Snapshot, view: PreparedView) -> PreparedValidation {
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
    check(
        view.schema_version == 1,
        "schemaVersion",
        "Supported prepared-view schemaVersion is 1",
    );
    check(
        view.project_id == snapshot.source_path,
        "projectId",
        "Prepared view belongs to a different project",
    );
    check(
        view.source_revision == snapshot.revision,
        "sourceRevision",
        "Prepared view does not match the captured source revision",
    );
    if let Some(request_id) = &view.request_id {
        check(
            !request_id.trim().is_empty(),
            "requestId",
            "Supplied requestId must not be empty",
        );
    }
    for (path, text) in [
        ("id", &view.id),
        ("title", &view.title),
        ("summary", &view.summary),
        ("producer.name", &view.producer.name),
        ("producer.description", &view.producer.description),
        ("scope.label", &view.scope.label),
        ("scope.description", &view.scope.description),
    ] {
        check(
            !text.trim().is_empty(),
            path,
            "Required text must not be empty",
        );
    }
    let elements: BTreeSet<_> = snapshot.elements.iter().map(|e| e.id.as_str()).collect();
    let records: BTreeMap<_, _> = snapshot
        .relationships
        .iter()
        .map(|r| (r.id.as_str(), r))
        .collect();
    let members: BTreeSet<_> = view.scope.element_ids.iter().map(String::as_str).collect();
    check(
        members.len() == view.scope.element_ids.len(),
        "scope.elementIds",
        "Duplicate scoped element ID",
    );
    for id in &members {
        check(
            elements.contains(id),
            "scope.elementIds",
            &format!("Unknown element: {id}"),
        );
    }
    let links: BTreeSet<_> = view
        .scope
        .relationship_ids
        .iter()
        .map(String::as_str)
        .collect();
    check(
        links.len() == view.scope.relationship_ids.len(),
        "scope.relationshipIds",
        "Duplicate scoped relationship ID",
    );
    for id in links {
        if let Some(record) = records.get(id) {
            check(
                members.contains(record.source.as_str())
                    && members.contains(record.target.as_str()),
                "scope.relationshipIds",
                &format!("Both endpoints must belong to scope: {id}"),
            );
        } else {
            check(
                false,
                "scope.relationshipIds",
                &format!("Unknown relationship: {id}"),
            );
        }
    }
    if let Some(id) = &view.initial_focus {
        check(
            members.contains(id.as_str()),
            "initialFocus",
            "Initial focus must belong to scope",
        );
    }
    let evidence_valid = |reference: &PreparedEvidence| match reference {
        PreparedEvidence::Element(id) => elements.contains(id.as_str()),
        PreparedEvidence::Relationship(id) => records.contains_key(id.as_str()),
    };
    let mut lens_ids = BTreeSet::new();
    for lens in &view.lenses {
        check(
            !lens.id.trim().is_empty() && lens_ids.insert(&lens.id),
            "lenses.id",
            "Lens IDs must be nonempty and unique",
        );
        check(
            !lens.title.trim().is_empty() && !lens.description.trim().is_empty(),
            "lenses",
            "Lens title and description are required",
        );
        let mut states = BTreeSet::new();
        for state in &lens.states {
            check(
                !state.id.trim().is_empty() && states.insert(state.id.as_str()),
                "lenses.states.id",
                "State IDs must be nonempty and unique within a lens",
            );
            check(
                !state.label.trim().is_empty(),
                "lenses.states.label",
                "State label is required",
            );
            check(
                state.color.len() == 7
                    && state.color.starts_with('#')
                    && state.color.as_bytes()[1..]
                        .iter()
                        .all(u8::is_ascii_hexdigit),
                "lenses.states.color",
                "Color must be a six-digit hex color",
            );
        }
        let mut annotated = BTreeSet::new();
        for annotation in &lens.annotations {
            check(
                members.contains(annotation.element_id.as_str())
                    && annotated.insert(&annotation.element_id),
                "lenses.annotations.elementId",
                "Annotation must refer to a scoped element once per lens",
            );
            check(
                states.contains(annotation.state_id.as_str()),
                "lenses.annotations.stateId",
                "Unknown lens state",
            );
            check(
                !annotation.explanation.trim().is_empty(),
                "lenses.annotations.explanation",
                "An explanation is required",
            );
            for reference in &annotation.evidence {
                check(
                    evidence_valid(reference),
                    "lenses.annotations.evidence",
                    "Unknown evidence reference",
                );
            }
        }
    }
    let mut finding_ids = BTreeSet::new();
    for finding in &view.findings {
        check(
            !finding.id.trim().is_empty() && finding_ids.insert(&finding.id),
            "findings.id",
            "Finding IDs must be nonempty and unique",
        );
        check(
            !finding.title.trim().is_empty() && !finding.explanation.trim().is_empty(),
            "findings",
            "Finding title and explanation are required",
        );
        for id in &finding.element_ids {
            check(
                members.contains(id.as_str()),
                "findings.elementIds",
                "Finding target must belong to scope",
            );
        }
        for reference in &finding.evidence {
            check(
                evidence_valid(reference),
                "findings.evidence",
                "Unknown evidence reference",
            );
        }
    }
    if let Some(coverage) = &view.coverage {
        errors.extend(crate::coverage::validate_coverage(
            snapshot, &members, coverage,
        ));
    }
    errors.extend(crate::investigations::validate_investigations(
        snapshot, &view,
    ));
    if let Some(narration) = &view.narration {
        if narration.follow_ups.len() > 8 {
            errors.push(Diagnostic {
                code: "prepared_invalid".into(),
                source_path: "narration.followUps".into(),
                message: "Supply at most eight follow-up questions".into(),
            });
        }
        let mut ids = BTreeSet::new();
        if narration.summary.trim().is_empty() || narration.summary.len() > 2000 {
            errors.push(Diagnostic {
                code: "prepared_invalid".into(),
                source_path: "narration.summary".into(),
                message: "Narration summary must contain 1–2000 bytes".into(),
            });
        }
        for follow_up in &narration.follow_ups {
            if follow_up.id.trim().is_empty()
                || !ids.insert(&follow_up.id)
                || follow_up.question.trim().is_empty()
                || follow_up.question.len() > 500
                || follow_up.utterance.trim().is_empty()
                || follow_up.utterance.len() > 500
            {
                errors.push(Diagnostic{code:"prepared_invalid".into(),source_path:"narration.followUps".into(),message:"Follow-ups require unique IDs and nonempty questions/utterances up to 500 bytes".into()});
            }
        }
    }
    PreparedValidation {
        view: errors.is_empty().then_some(view),
        diagnostics: errors,
    }
}

/// Only fixture binding happens here: use the current capture's identity and
/// exact incident record IDs. Sample annotations remain explicitly illustrative.
pub fn fixture_catalog(snapshot: &Snapshot) -> PreparedCatalog {
    let templates = [
        include_str!("../fixtures/prepared-views/scenario-context.json"),
        include_str!("../fixtures/prepared-views/review-sample.json"),
        include_str!("../fixtures/prepared-views/coverage-sample.json"),
        include_str!("../fixtures/prepared-views/scenario-investigation.json"),
    ];
    let fixtures = templates
        .into_iter()
        .map(|template| {
            let mut view: PreparedView = serde_json::from_str(template)
                .expect("Checked-in prepared fixture must match the contract");
            view.project_id.clone_from(&snapshot.source_path);
            view.source_revision.clone_from(&snapshot.revision);
            let members: BTreeSet<_> = view.scope.element_ids.iter().map(String::as_str).collect();
            view.scope.relationship_ids = snapshot
                .relationships
                .iter()
                .filter(|r| {
                    members.contains(r.source.as_str()) && members.contains(r.target.as_str())
                })
                .map(|r| r.id.clone())
                .collect();
            // Fixture-only binding by exact source reference; ambiguity remains
            // invalid instead of silently choosing a parallel record.
            let bind_record = |id: &mut String| {
                if let Some(reference) = id.strip_prefix("$RECORD:") {
                    let matches: Vec<_> = snapshot
                        .relationships
                        .iter()
                        .filter(|r| r.source_ref == reference)
                        .collect();
                    if let [record] = matches.as_slice() {
                        id.clone_from(&record.id);
                    }
                }
            };
            if let Some(traces) = &mut view.traces {
                for path in &mut traces.paths {
                    for id in &mut path.relationship_ids {
                        bind_record(id);
                    }
                }
            }
            PreparedFixture {
                id: view.id.clone(),
                title: view.title.clone(),
                validation: validate_prepared(snapshot, view),
            }
        })
        .collect();
    PreparedCatalog {
        schema_version: 1,
        project_id: snapshot.source_path.clone(),
        project_name: snapshot.project_name.clone(),
        source_revision: snapshot.revision.clone(),
        fixtures,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn snapshot() -> Snapshot {
        let element = |id: &str| json!({"id":id,"aspect":"modules","elementType":"component","title":id,"status":"confirmed","parent":null,"children":[],"tags":[],"sourcePath":id});
        let record = |id: &str| json!({"id":id,"source":"A","target":"B","relationshipType":"implements","role":id,"origin":"relationship","sourceRef":id,"metadata":{},"unresolved":false});
        serde_json::from_value(json!({"schemaVersion":1,"projectName":"test","sourcePath":"/test","revision":"revision-1","methodologyName":"test","methodology":{},"aspects":[],"elements":[element("A"),element("B"),element("C")],"relationships":[record("r1"),record("r2")],"diagnostics":[],"capture":{"durationMs":0,"files":0,"parallelWorkers":1,"consistency":"test","operationReferences":"not_loaded","sourceKind":"test"}})).unwrap()
    }
    fn view() -> PreparedView {
        serde_json::from_value(json!({"schemaVersion":1,"id":"view","title":"Review","summary":"Supplied result","projectId":"/test","sourceRevision":"revision-1","producer":{"name":"test","kind":"external","description":"Supplied evidence"},"scope":{"label":"Two elements","description":"Explicit members and one of two parallel records","completeness":"partial","elementIds":["A","B"],"relationshipIds":["r2"]},"initialFocus":"A","lenses":[{"id":"review","title":"Review","description":"Supplied states","states":[{"id":"unknown","label":"Unknown evidence","color":"#697b88"}],"annotations":[{"elementId":"A","stateId":"unknown","explanation":"No supplied evidence","evidence":[{"kind":"element","id":"C"},{"kind":"relationship","id":"r2"}]}]}],"findings":[{"id":"f1","title":"Review this","explanation":"Producer explanation","elementIds":["A"],"evidence":[{"kind":"relationship","id":"r2"}]}]})).unwrap()
    }
    #[test]
    fn supplied_membership_parallel_record_identity_and_external_evidence_are_preserved() {
        let result = validate_prepared(&snapshot(), view());
        assert!(result.diagnostics.is_empty());
        let supplied = result.view.unwrap();
        assert_eq!(supplied.scope.relationship_ids, ["r2"]);
        assert_eq!(supplied.lenses[0].annotations.len(), 1);
        // An unannotated element is not converted into an unknown or gap state.
        assert_eq!(supplied.scope.element_ids.len(), 2);
    }
    #[test]
    fn rejects_wrong_identity_version_references_duplicates_and_inconsistent_annotations() {
        let mut invalid = view();
        invalid.schema_version = 2;
        invalid.project_id = "/other".into();
        invalid.source_revision = "old".into();
        invalid.scope.element_ids = vec!["A".into(), "A".into(), "missing".into()];
        invalid.scope.relationship_ids.push("missing-record".into());
        invalid.lenses[0].states[0].color = "url(unsafe)".into();
        invalid.lenses[0].annotations[0].state_id = "missing-state".into();
        invalid.lenses[0].annotations[0]
            .evidence
            .push(PreparedEvidence::Element("unknown".into()));
        let duplicate = invalid.lenses[0].annotations[0].clone();
        invalid.lenses[0].annotations.push(duplicate);
        let result = validate_prepared(&snapshot(), invalid);
        assert!(result.view.is_none());
        for path in [
            "schemaVersion",
            "projectId",
            "sourceRevision",
            "scope.elementIds",
            "scope.relationshipIds",
            "lenses.states.color",
            "lenses.annotations.elementId",
            "lenses.annotations.stateId",
            "lenses.annotations.evidence",
        ] {
            assert!(
                result.diagnostics.iter().any(|d| d.source_path == path),
                "Missing diagnostic for {path}"
            );
        }
        let mut unknown_field = serde_json::to_value(view()).unwrap();
        unknown_field["unsupportedField"] = json!(true);
        assert!(serde_json::from_value::<PreparedView>(unknown_field).is_err());
        let mut unknown_evidence = serde_json::to_value(view()).unwrap();
        unknown_evidence["lenses"][0]["annotations"][0]["evidence"][0]["unsupportedSemantics"] =
            json!(true);
        assert!(serde_json::from_value::<PreparedView>(unknown_evidence).is_err());
    }
    #[test]
    fn empty_prepared_results_are_valid_without_diagnosing_a_gap() {
        let mut empty = view();
        empty.scope.element_ids.clear();
        empty.scope.relationship_ids.clear();
        empty.initial_focus = None;
        empty.lenses.clear();
        empty.findings.clear();
        assert!(validate_prepared(&snapshot(), empty).view.is_some());
        assert!(
            fixture_catalog(&snapshot())
                .fixtures
                .iter()
                .all(|f| f.validation.view.is_none())
        );
    }

    #[test]
    fn narration_is_optional_bounded_and_strict_without_executing_producer_text() {
        let mut supplied = view();
        supplied.narration = Some(crate::voice::PreparedNarration {
            summary: "Prepared summary".into(),
            follow_ups: vec![crate::voice::PreparedFollowUp {
                id: "first".into(),
                question: "Show gaps?".into(),
                utterance: "show gaps".into(),
            }],
        });
        assert!(
            validate_prepared(&snapshot(), supplied.clone())
                .view
                .is_some()
        );
        let duplicate = supplied.narration.as_ref().unwrap().follow_ups[0].clone();
        supplied
            .narration
            .as_mut()
            .unwrap()
            .follow_ups
            .push(duplicate);
        assert!(
            validate_prepared(&snapshot(), supplied.clone())
                .view
                .is_none()
        );
        supplied.narration.as_mut().unwrap().follow_ups.clear();
        supplied.narration.as_mut().unwrap().summary.clear();
        assert!(validate_prepared(&snapshot(), supplied).view.is_none());
    }

    fn coverage_view() -> PreparedView {
        let mut supplied = view();
        supplied.scope.element_ids.push("C".into());
        supplied.coverage = Some(serde_json::from_value(json!({
            "title":"Requirements to code", "definition":"Supplied assessment, not link presence",
            "source":{"title":"Requirements","elementIds":["A","B"]},
            "target":{"title":"Code","elementIds":["C"]},
            "assessments":[
                {"elementId":"A","status":"covered","evidenceState":"current","explanation":"Supplied covered result","evidence":[{"kind":"element","id":"C"}]},
                {"elementId":"B","status":"unknown","evidenceState":"unloaded","explanation":"Evidence not loaded","evidence":[]}
            ],
            "mappings":[
                {"id":"m1","sourceId":"A","targetId":"C","label":"implements","explanation":"Supplied mapping","evidenceState":"current","evidence":[{"kind":"relationship","id":"r1"}]},
                {"id":"m2","sourceId":"A","targetId":"C","label":"verifies","explanation":"Independent mapping","evidenceState":"current","evidence":[{"kind":"relationship","id":"r2"}]}
            ],
            "metric":{"covered":1,"eligible":2,"definition":"Current fully covered / eligible source elements"}
        })).unwrap());
        supplied
    }

    fn investigation_view() -> PreparedView {
        let mut supplied = view();
        supplied.scope.element_ids.push("C".into());
        supplied.scope.relationship_ids.push("r1".into());
        supplied.traces = Some(serde_json::from_value(json!({"title":"Scenario traces","definition":"Exact walks; no coverage assertion","anchorIds":["A"],"paths":[
            {"id":"walk","title":"Cycle","explanation":"Forward r1, reverse r2","completeness":"complete","evidenceState":"current","elementIds":["A","B","A"],"relationshipIds":["r1","r2"],"evidence":[{"kind":"element","id":"C"}]},
            {"id":"parallel","title":"Parallel record","explanation":"Independent role","completeness":"partial","evidenceState":"current","elementIds":["A","B"],"relationshipIds":["r2"],"evidence":[]}
        ]})).unwrap());
        supplied.work = Some(serde_json::from_value(json!({"title":"Supplied work","definition":"Explicit findings","lanes":[{"id":"review","title":"Review","description":"Awaiting review"}],"priorityDefinition":"Producer order, no automatic ranking","priorityOrder":["question","gap"],"items":[
            {"id":"gap","title":"Supplied gap","explanation":"Producer evidence","kind":"gap","laneId":"review","evidenceState":"current","elementIds":["B"],"traceIds":["walk"],"blockedBy":["question"],"evidence":[{"kind":"element","id":"C"}]},
            {"id":"question","title":"Unloaded evidence","explanation":"No conclusion","kind":"question","laneId":"review","evidenceState":"unloaded","elementIds":["A"],"traceIds":[],"blockedBy":[],"evidence":[]}
        ]})).unwrap());
        supplied
    }

    #[test]
    fn exact_trace_walks_preserve_reverse_parallel_and_cycle_records_and_supplied_work_order() {
        let supplied = validate_prepared(&snapshot(), investigation_view())
            .view
            .unwrap();
        let traces = supplied.traces.unwrap();
        assert_eq!(traces.paths[0].element_ids, ["A", "B", "A"]);
        assert_eq!(traces.paths[0].relationship_ids, ["r1", "r2"]);
        assert_eq!(traces.paths[1].relationship_ids, ["r2"]);
        assert_eq!(supplied.work.unwrap().priority_order, ["question", "gap"]);
        let mut empty = investigation_view();
        let traces = empty.traces.as_mut().unwrap();
        traces.paths.clear();
        traces.anchor_ids.clear();
        let work = empty.work.as_mut().unwrap();
        work.items.clear();
        work.priority_order.clear();
        work.lanes.clear();
        assert!(validate_prepared(&snapshot(), empty).view.is_some());
    }

    #[test]
    fn rejects_disconnected_traces_invalid_priorities_and_gap_conclusions_from_unloaded_evidence() {
        let mut supplied = investigation_view();
        let traces = supplied.traces.as_mut().unwrap();
        traces.anchor_ids = vec!["missing".into()];
        traces.paths[0].element_ids = vec!["A".into(), "C".into(), "B".into()];
        traces.paths[0].evidence_state = crate::coverage::EvidenceState::Unloaded;
        traces.paths[1].id = "walk".into();
        let work = supplied.work.as_mut().unwrap();
        work.priority_order = vec!["gap".into(), "gap".into()];
        work.items[0].lane_id = "unknown".into();
        work.items[0].evidence_state = crate::coverage::EvidenceState::Unloaded;
        work.items[0].trace_ids = vec!["unknown".into()];
        work.items[0].blocked_by = vec!["gap".into(), "missing".into()];
        work.items[0]
            .evidence
            .push(PreparedEvidence::Element("missing".into()));
        let result = validate_prepared(&snapshot(), supplied);
        assert!(result.view.is_none());
        for path in [
            "traces.anchorIds",
            "traces.paths.anchor",
            "traces.paths.id",
            "traces.paths.relationshipIds",
            "traces.paths.evidenceState",
            "work.priorityOrder",
            "work.items.laneId",
            "work.items.traceIds",
            "work.items.blockedBy",
            "work.items.evidenceState",
            "work.items.evidence",
        ] {
            assert!(
                result.diagnostics.iter().any(|d| d.source_path == path),
                "Missing diagnostic for {path}"
            );
        }
        let mut malformed = serde_json::to_value(investigation_view()).unwrap();
        malformed["traces"]["paths"][0]["inferMissingEdges"] = json!(true);
        assert!(serde_json::from_value::<PreparedView>(malformed).is_err());
        let mut malformed = serde_json::to_value(investigation_view()).unwrap();
        malformed["work"]["items"][0]["writeSourceStatus"] = json!(true);
        assert!(serde_json::from_value::<PreparedView>(malformed).is_err());
    }

    #[test]
    fn coverage_counts_sources_once_retains_parallel_mappings_and_distinguishes_freshness() {
        use crate::coverage::EvidenceState;
        let supplied = validate_prepared(&snapshot(), coverage_view())
            .view
            .unwrap();
        let coverage = supplied.coverage.unwrap();
        assert_eq!(coverage.mappings.len(), 2);
        assert_eq!(coverage.metric.covered, 1);
        assert_eq!(
            coverage.assessments[1].evidence_state,
            EvidenceState::Unloaded
        );
        let mut stale = coverage_view();
        let coverage = stale.coverage.as_mut().unwrap();
        coverage.assessments[0].evidence_state = EvidenceState::Stale;
        coverage.metric.covered = 0;
        assert!(validate_prepared(&snapshot(), stale).view.is_some());
        // Empty eligible axes are a valid empty result, not a diagnosed gap.
        let mut empty = coverage_view();
        let coverage = empty.coverage.as_mut().unwrap();
        coverage.source.element_ids.clear();
        coverage.target.element_ids.clear();
        coverage.assessments.clear();
        coverage.mappings.clear();
        coverage.metric.covered = 0;
        coverage.metric.eligible = 0;
        assert!(validate_prepared(&snapshot(), empty).view.is_some());
    }

    #[test]
    fn rejects_coverage_with_inconsistent_denominators_missing_assessments_and_unknown_evidence() {
        let mut supplied = coverage_view();
        let coverage = supplied.coverage.as_mut().unwrap();
        coverage.metric.covered = 2; // Two mappings are not two covered source elements.
        coverage.metric.eligible = 3;
        coverage.assessments.pop();
        coverage.assessments[0].evidence_state = crate::coverage::EvidenceState::Unloaded;
        let duplicate = coverage.mappings[0].clone();
        coverage.mappings.push(duplicate);
        coverage.mappings[0].target_id = "A".into();
        coverage.mappings[1]
            .evidence
            .push(PreparedEvidence::Element("missing".into()));
        coverage.source.element_ids.push("not-in-scope".into());
        let result = validate_prepared(&snapshot(), supplied);
        assert!(result.view.is_none());
        for path in [
            "coverage.metric",
            "coverage.assessments",
            "coverage.assessments.evidenceState",
            "coverage.mappings.id",
            "coverage.mappings",
            "coverage.mappings.evidence",
            "coverage.source.elementIds",
        ] {
            assert!(
                result.diagnostics.iter().any(|d| d.source_path == path),
                "Missing diagnostic for {path}"
            );
        }
        let mut unknown_field = serde_json::to_value(coverage_view()).unwrap();
        unknown_field["coverage"]["metric"]["unsupportedUnit"] = json!("edges");
        assert!(serde_json::from_value::<PreparedView>(unknown_field).is_err());
    }
}
