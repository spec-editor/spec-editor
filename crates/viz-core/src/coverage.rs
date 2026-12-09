//! Supplied coverage results, independent of canonical relationship presence.
use crate::{Diagnostic, Snapshot, prepared::PreparedEvidence};
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;
use ts_rs::TS;

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct PreparedCoverage {
    pub title: String,
    pub definition: String,
    pub source: CoverageAxis,
    pub target: CoverageAxis,
    pub assessments: Vec<CoverageAssessment>,
    pub mappings: Vec<CoverageMapping>,
    pub metric: CoverageMetric,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct CoverageAxis {
    pub title: String,
    pub element_ids: Vec<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub enum CoverageStatus {
    Covered,
    Partial,
    Gap,
    Unknown,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, PartialEq, Eq)]
#[serde(rename_all = "camelCase")]
pub enum EvidenceState {
    Current,
    Stale,
    Unloaded,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct CoverageAssessment {
    pub element_id: String,
    pub status: CoverageStatus,
    pub evidence_state: EvidenceState,
    pub explanation: String,
    pub evidence: Vec<PreparedEvidence>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct CoverageMapping {
    pub id: String,
    pub source_id: String,
    pub target_id: String,
    pub label: String,
    pub explanation: String,
    pub evidence_state: EvidenceState,
    pub evidence: Vec<PreparedEvidence>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct CoverageMetric {
    /// Current, fully covered source elements, counted once regardless of mappings.
    pub covered: u32,
    /// All eligible source elements, including unknown/stale/unloaded assessments.
    pub eligible: u32,
    pub definition: String,
}

pub fn validate_coverage(
    snapshot: &Snapshot,
    members: &BTreeSet<&str>,
    coverage: &PreparedCoverage,
) -> Vec<Diagnostic> {
    let mut errors = vec![];
    let mut check = |valid: bool, path: &str, message: &str| {
        if !valid {
            errors.push(Diagnostic {
                code: "prepared_invalid".into(),
                source_path: format!("coverage.{path}"),
                message: message.into(),
            });
        }
    };
    for (path, text) in [
        ("title", &coverage.title),
        ("definition", &coverage.definition),
        ("source.title", &coverage.source.title),
        ("target.title", &coverage.target.title),
        ("metric.definition", &coverage.metric.definition),
    ] {
        check(
            !text.trim().is_empty(),
            path,
            "Required text must not be empty",
        );
    }
    let source: BTreeSet<_> = coverage
        .source
        .element_ids
        .iter()
        .map(String::as_str)
        .collect();
    let target: BTreeSet<_> = coverage
        .target
        .element_ids
        .iter()
        .map(String::as_str)
        .collect();
    for (path, axis, ids) in [
        ("source.elementIds", &coverage.source, &source),
        ("target.elementIds", &coverage.target, &target),
    ] {
        check(
            ids.len() == axis.element_ids.len(),
            path,
            "Duplicate eligible element ID",
        );
        for id in ids {
            check(
                members.contains(id),
                path,
                &format!("Eligible element must belong to prepared scope: {id}"),
            );
        }
    }
    let elements: BTreeSet<_> = snapshot.elements.iter().map(|e| e.id.as_str()).collect();
    let records: BTreeSet<_> = snapshot
        .relationships
        .iter()
        .map(|r| r.id.as_str())
        .collect();
    let evidence_valid = |e: &PreparedEvidence| match e {
        PreparedEvidence::Element(id) => elements.contains(id.as_str()),
        PreparedEvidence::Relationship(id) => records.contains(id.as_str()),
    };
    let mut assessed = BTreeSet::new();
    for assessment in &coverage.assessments {
        check(
            source.contains(assessment.element_id.as_str())
                && assessed.insert(assessment.element_id.as_str()),
            "assessments.elementId",
            "Each eligible source must have exactly one assessment",
        );
        check(
            !assessment.explanation.trim().is_empty(),
            "assessments.explanation",
            "Assessment explanation is required",
        );
        check(
            assessment.evidence_state != EvidenceState::Unloaded
                || assessment.status == CoverageStatus::Unknown,
            "assessments.evidenceState",
            "Unloaded evidence must have unknown coverage status",
        );
        check(
            assessment.status != CoverageStatus::Covered || !assessment.evidence.is_empty(),
            "assessments.evidence",
            "Covered assessments require an evidence reference",
        );
        for e in &assessment.evidence {
            check(
                evidence_valid(e),
                "assessments.evidence",
                "Unknown evidence reference",
            );
        }
    }
    check(
        assessed == source,
        "assessments",
        "Every eligible source must have an explicit assessment, including unknown results",
    );
    let mut mapping_ids = BTreeSet::new();
    for mapping in &coverage.mappings {
        check(
            !mapping.id.trim().is_empty() && mapping_ids.insert(&mapping.id),
            "mappings.id",
            "Mapping IDs must be nonempty and unique; parallel mappings have separate IDs",
        );
        check(
            source.contains(mapping.source_id.as_str())
                && target.contains(mapping.target_id.as_str()),
            "mappings",
            "Mapping endpoints must belong to the respective eligible axes",
        );
        check(
            !mapping.label.trim().is_empty() && !mapping.explanation.trim().is_empty(),
            "mappings",
            "Mapping label and explanation are required",
        );
        check(
            mapping.evidence_state != EvidenceState::Current || !mapping.evidence.is_empty(),
            "mappings.evidence",
            "Current mappings require an evidence reference",
        );
        for e in &mapping.evidence {
            check(
                evidence_valid(e),
                "mappings.evidence",
                "Unknown evidence reference",
            );
        }
    }
    let covered = coverage
        .assessments
        .iter()
        .filter(|a| {
            a.status == CoverageStatus::Covered && a.evidence_state == EvidenceState::Current
        })
        .count();
    check(
        coverage.metric.eligible as usize == source.len()
            && coverage.metric.covered as usize == covered,
        "metric",
        "Metric must count current fully covered source elements once over all eligible source elements",
    );
    errors
}
