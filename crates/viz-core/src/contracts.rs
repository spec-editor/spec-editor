use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use ts_rs::TS;

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ElementSummary {
    pub id: String,
    pub aspect: String,
    pub element_type: String,
    pub title: String,
    pub status: String,
    pub parent: Option<String>,
    pub children: Vec<String>,
    pub tags: Vec<String>,
    pub source_path: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct ElementDetail {
    pub element: ElementSummary,
    pub attributes: Value,
    pub provenance: Value,
    pub content: String,
    pub frontmatter: Value,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Relationship {
    pub id: String,
    pub source: String,
    pub target: String,
    pub relationship_type: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub role: String,
    pub origin: String,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub source_ref: String,
    #[serde(default = "empty_metadata", skip_serializing_if = "metadata_is_empty")]
    pub metadata: Value,
    #[serde(default, skip_serializing_if = "is_false")]
    pub unresolved: bool,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Aspect {
    pub id: String,
    pub title: String,
    pub default_diagram: Option<String>,
    pub element_types: Vec<String>,
    pub element_count: u32,
    pub kernel_added: bool,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Diagnostic {
    pub code: String,
    pub source_path: String,
    pub message: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct CaptureInfo {
    pub duration_ms: f64,
    pub files: u32,
    pub parallel_workers: u32,
    pub consistency: String,
    pub operation_references: String,
    pub source_kind: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct Snapshot {
    pub schema_version: u32,
    pub project_name: String,
    pub source_path: String,
    pub revision: String,
    pub methodology_name: String,
    #[schemars(with = "crate::embedding::EffectiveMethodology")]
    pub methodology: Value,
    pub aspects: Vec<Aspect>,
    pub elements: Vec<ElementSummary>,
    pub relationships: Vec<Relationship>,
    pub diagnostics: Vec<Diagnostic>,
    pub capture: CaptureInfo,
}

fn empty_metadata() -> Value {
    serde_json::json!({})
}
fn metadata_is_empty(value: &Value) -> bool {
    value.as_object().is_some_and(|o| o.is_empty())
}
fn is_false(value: &bool) -> bool {
    !value
}

#[cfg(test)]
mod compact_tests {
    use super::*;
    #[test]
    fn optional_relationship_fields_round_trip_without_collapsing_record_identity() {
        let value = serde_json::json!({"id":"one","source":"A","target":"B","relationshipType":"references","origin":"relationship"});
        let first: Relationship = serde_json::from_value(value.clone()).unwrap();
        assert_eq!(first.source_ref, "");
        assert_eq!(first.role, "");
        assert_eq!(first.metadata, serde_json::json!({}));
        assert!(!first.unresolved);
        assert_eq!(serde_json::to_value(&first).unwrap(), value);
        let mut second = first.clone();
        second.id = "two".into();
        second.source_ref = "data/A.md#record-2".into();
        second.role = "owner".into();
        second.metadata = serde_json::json!({"er":{"kind":"composition"}});
        second.unresolved = true;
        let encoded = serde_json::to_value(&second).unwrap();
        let decoded: Relationship = serde_json::from_value(encoded.clone()).unwrap();
        assert_eq!(serde_json::to_value(decoded).unwrap(), encoded);
        assert_ne!(first.id, second.id);
    }
}
