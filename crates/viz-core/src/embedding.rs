//! Revision-bound browser input. The host owns parsing and storage; the core
//! consumes the effective methodology and canonical source records verbatim.
use crate::code_locations::{CodeLocation, declared_code_locations};
use crate::uml::UmlKind;
use crate::{Project, Snapshot};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::BTreeMap;
use ts_rs::TS;

#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
pub struct AttributeDefinition {
    pub name: String,
    pub title: String,
    #[serde(rename = "type", default = "string_type")]
    pub value_type: String,
    #[serde(default)]
    pub required: bool,
    #[serde(default)]
    pub values: Option<Vec<String>>,
    #[serde(flatten)]
    pub extensions: BTreeMap<String, Value>,
}
fn string_type() -> String {
    "string".into()
}
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
pub struct RelationshipDefinition {
    pub name: String,
    pub title: String,
    pub source_aspects: Vec<String>,
    pub target_aspects: Vec<String>,
    #[serde(default = "many")]
    pub cardinality: String,
    #[serde(default)]
    pub required: bool,
    #[serde(default)]
    pub source_types: Vec<String>,
    #[serde(default)]
    pub target_types: Vec<String>,
    #[serde(flatten)]
    pub extensions: BTreeMap<String, Value>,
}
fn many() -> String {
    "many-to-many".into()
}
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
pub struct ElementTypeDefinition {
    pub name: String,
    pub title: String,
    #[serde(default)]
    pub parent: Option<String>,
    #[serde(default)]
    pub attributes: Vec<AttributeDefinition>,
    #[serde(default)]
    pub relationship_types: Vec<RelationshipDefinition>,
    #[serde(flatten)]
    pub extensions: BTreeMap<String, Value>,
}
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
pub struct MethodologyAspect {
    pub name: String,
    pub title: String,
    pub element_types: Vec<ElementTypeDefinition>,
    #[serde(default)]
    pub relationship_types: Vec<RelationshipDefinition>,
    #[serde(default)]
    pub default_diagram: Option<String>,
    #[serde(default)]
    pub visual: Value,
    #[serde(flatten)]
    pub extensions: BTreeMap<String, Value>,
}
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
pub struct EffectiveMethodology {
    pub name: String,
    pub aspects: Vec<MethodologyAspect>,
    #[serde(default)]
    pub common_attributes: Vec<AttributeDefinition>,
    #[serde(default)]
    pub relationship_types: Vec<RelationshipDefinition>,
    #[serde(flatten)]
    pub extensions: BTreeMap<String, Value>,
}
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
#[serde(rename_all = "camelCase")]
pub struct NodeRule {
    pub kind: UmlKind,
    pub stereotype: Option<String>,
}
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
#[serde(rename_all = "camelCase")]
pub struct NotationProfile {
    pub id: String,
    pub standard: String,
    #[serde(default)]
    pub methodology_names: Vec<String>,
    #[serde(default)]
    pub node_kinds: BTreeMap<String, NodeRule>,
    #[serde(flatten)]
    pub extensions: BTreeMap<String, Value>,
}
/// Only inputs consumed by notation compilers. Complete source data is loaded
/// separately through loadElement; unknown attributes never cross this boundary.
#[derive(Clone, Debug, Default, Serialize, Deserialize, JsonSchema, TS)]
#[serde(deny_unknown_fields)]
pub struct ProjectionInputs {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub operations: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub data_type: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub required: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub unique: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub table_name: Option<Value>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub change_request: Option<Value>,
    #[serde(
        rename = "primaryKey",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    pub primary_key: Option<bool>,
    #[serde(
        rename = "foreignKey",
        default,
        skip_serializing_if = "Option::is_none"
    )]
    pub foreign_key: Option<bool>,
}
impl ProjectionInputs {
    /// @implements REQ-010: only the current ER schema supplies key flags.
    pub fn from_detail(d: &crate::ElementDetail) -> Self {
        let a = &d.attributes;
        Self {
            operations: a.get("operations").cloned(),
            data_type: a.get("data_type").cloned(),
            required: a.get("required").cloned(),
            unique: a.get("unique").cloned(),
            table_name: a.get("table_name").cloned(),
            change_request: a.get("change_request").cloned(),
            primary_key: d.frontmatter["er"]["primaryKey"].as_bool(),
            foreign_key: d.frontmatter["er"]["foreignKey"].as_bool(),
        }
    }
    fn is_empty(&self) -> bool {
        self.operations.is_none()
            && self.data_type.is_none()
            && self.required.is_none()
            && self.unique.is_none()
            && self.table_name.is_none()
            && self.change_request.is_none()
            && self.primary_key.is_none()
            && self.foreign_key.is_none()
    }
    fn attributes(&self) -> Value {
        let mut value = serde_json::to_value(self).expect("JSON projection inputs");
        value.as_object_mut().unwrap().remove("primaryKey");
        value.as_object_mut().unwrap().remove("foreignKey");
        value
    }
    fn frontmatter(&self) -> Value {
        let mut er = serde_json::Map::new();
        if let Some(value) = self.primary_key {
            er.insert("primaryKey".into(), value.into());
        }
        if let Some(value) = self.foreign_key {
            er.insert("foreignKey".into(), value.into());
        }
        serde_json::json!({"er":er})
    }
}
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct EmbeddingElement {
    pub id: String,
    #[serde(default, skip_serializing_if = "ProjectionInputs::is_empty")]
    pub projection: ProjectionInputs,
    /// Structured host evidence; an omitted list explicitly declares none loaded.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub code_locations: Vec<CodeLocation>,
}
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct HostSnapshot {
    #[schemars(range(min = 2, max = 2))]
    pub schema_version: u32,
    pub snapshot: Snapshot,
    pub elements: Vec<EmbeddingElement>,
    pub notation_profile: Option<NotationProfile>,
}
/// Atomic change set relative to WriteAcknowledgement.basedOnRevision. Lists
/// replace complete entries by stable id, never merge partial attribute objects.
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct HostPatch {
    #[schemars(range(min = 2, max = 2))]
    pub schema_version: u32,
    pub source_path: String,
    pub revision: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub upserted_summaries: Vec<crate::ElementSummary>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub upserted_projections: Vec<EmbeddingElement>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub removed_element_ids: Vec<String>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub added_relationships: Vec<crate::Relationship>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub removed_relationship_ids: Vec<String>,
    /// Replaces the complete diagnostic list when affected by the transaction.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub diagnostics: Option<Vec<crate::Diagnostic>>,
}
#[derive(Clone, Debug, Serialize, Deserialize, JsonSchema, TS)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct WriteAcknowledgement {
    pub based_on_revision: String,
    pub patch: HostPatch,
}
impl HostSnapshot {
    pub fn from_project(project: &Project) -> Self {
        Self {
            schema_version: 2,
            snapshot: project.snapshot.clone(),
            elements: project
                .details
                .values()
                .map(|d| EmbeddingElement {
                    id: d.element.id.clone(),
                    projection: ProjectionInputs::from_detail(d),
                    code_locations: declared_code_locations(d, &project.snapshot.source_path),
                })
                .collect(),
            notation_profile: crate::profiles::resolve(&project.snapshot, None),
        }
    }
    pub fn project(&self) -> Result<Project, String> {
        self.validated_project().or_else(|_| {
            let mut repaired = self.clone();
            crate::snapshot_validation::repair_consistency(&mut repaired);
            repaired.validated_project()
        })
    }
    fn validated_project(&self) -> Result<Project, String> {
        if self.schema_version != 2 || self.snapshot.schema_version != 1 {
            return Err("Unsupported host snapshot version".into());
        }
        serde_json::from_value::<EffectiveMethodology>(self.snapshot.methodology.clone())
            .map_err(|e| format!("Effective methodology: {e}"))?;
        let canonical: BTreeMap<_, _> = self.snapshot.elements.iter().map(|e| (&e.id, e)).collect();
        if canonical.len() != self.snapshot.elements.len() {
            return Err("Duplicate canonical element id".into());
        }
        let mut details = BTreeMap::new();
        for data in &self.elements {
            let id = &data.id;
            let Some(summary) = canonical.get(id) else {
                return Err(format!("Element data without canonical summary: {id}"));
            };
            if details
                .insert(
                    id.clone(),
                    crate::ElementDetail {
                        element: (*summary).clone(),
                        attributes: data.projection.attributes(),
                        frontmatter: data.projection.frontmatter(),
                        provenance: Value::Null,
                        content: String::new(),
                    },
                )
                .is_some()
            {
                return Err(format!("Duplicate element data: {id}"));
            }
        }
        if details.len() != canonical.len() {
            return Err("Every canonical element requires a projection entry".into());
        }
        let mut records = std::collections::BTreeSet::new();
        for r in &self.snapshot.relationships {
            if !records.insert(&r.id) {
                return Err(format!("Duplicate relationship record: {}", r.id));
            }
            if !canonical.contains_key(&r.source) {
                return Err(format!("Relationship source not loaded: {}", r.source));
            }
            if r.unresolved == canonical.contains_key(&r.target) {
                return Err(format!("Inconsistent unresolved target: {}", r.id));
            }
        }
        Ok(Project {
            snapshot: self.snapshot.clone(),
            details,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    fn example() -> HostSnapshot {
        serde_json::from_str(include_str!("../fixtures/snapshot.example.json")).unwrap()
    }
    /// @implements COM-1585
    #[test]
    fn exported_fixture_snapshot_loads() {
        let Ok(path) = std::env::var("VIZ_FIXTURE_SNAPSHOT") else {
            return;
        };
        let snapshot: Snapshot =
            serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let elements = snapshot
            .elements
            .iter()
            .map(|e| EmbeddingElement {
                id: e.id.clone(),
                projection: ProjectionInputs::default(),
                code_locations: vec![],
            })
            .collect();
        let packet = HostSnapshot {
            schema_version: 2,
            snapshot,
            elements,
            notation_profile: None,
        };
        let project = packet.project().unwrap();
        assert!(
            project
                .snapshot
                .relationships
                .iter()
                .any(|r| r.source == "DEPLOY-1" && r.unresolved)
        );
    }
    #[test]
    fn real_excerpt_preserves_attribute_data_parallel_records_and_unresolved_targets() {
        let packet = example();
        let project = packet.project().unwrap();
        assert_eq!(
            project.snapshot.relationships.len(),
            packet.snapshot.relationships.len()
        );
        assert!(project.snapshot.relationships.iter().any(|r| r.unresolved));
        let mut pairs = BTreeMap::new();
        for r in &project.snapshot.relationships {
            *pairs
                .entry((&r.source, &r.target, &r.relationship_type))
                .or_insert(0) += 1;
        }
        assert!(pairs.values().any(|n| *n > 1));
        for data in &packet.elements {
            assert_eq!(
                project.details[&data.id].attributes,
                data.projection.attributes()
            );
        }
    }
    #[test]
    fn extracts_only_projection_inputs_and_uses_current_er_keys() {
        let mut detail: crate::ElementDetail = serde_json::from_value(serde_json::json!({
            "element": example().snapshot.elements[0],
            "attributes":{"operations":[{"name":"save","visibility":"public"}],
                "data_type":"uuid","required":false,"unique":true,"table_name":"orders",
                "change_request":{"id":"CR-1"},"large_unknown":{"keep":"only in details"}},
            "frontmatter":{"er":{"primaryKey":false,"foreignKey":true},"primary_key":true,"foreign_key":false},
            "provenance":{"actor":"author"},"content":"source body"
        }))
        .unwrap();
        let p = ProjectionInputs::from_detail(&detail);
        assert_eq!(p.primary_key, Some(false));
        assert_eq!(p.foreign_key, Some(true));
        assert_eq!(p.required, Some(Value::Bool(false)));
        assert!(p.attributes().get("large_unknown").is_none());
        assert_eq!(p.attributes()["operations"][0]["visibility"], "public");
        for er in [
            Value::Null,
            serde_json::json!({"primaryKey":"true","foreignKey":null}),
        ] {
            detail.frontmatter = serde_json::json!({"er":er,"primary_key":true,"foreign_key":true});
            let p = ProjectionInputs::from_detail(&detail);
            assert_eq!(p.primary_key, None);
            assert_eq!(p.foreign_key, None);
        }
        let empty = EmbeddingElement {
            id: "empty".into(),
            projection: ProjectionInputs::default(),
            code_locations: vec![],
        };
        assert_eq!(
            serde_json::to_value(empty).unwrap(),
            serde_json::json!({"id":"empty"})
        );
    }
    #[test]
    fn isolates_unknown_element_data_and_duplicate_record_ids() {
        let mut packet = example();
        packet.elements[0].id = "missing-id".into();
        let project = packet.project().unwrap();
        assert!(
            project
                .snapshot
                .diagnostics
                .iter()
                .any(|d| d.message.contains("summary_projection_pair"))
        );
        let mut packet = example();
        packet
            .snapshot
            .relationships
            .push(packet.snapshot.relationships[0].clone());
        let id = packet.snapshot.relationships[0].id.clone();
        let project = packet.project().unwrap();
        assert!(!project.snapshot.relationships.iter().any(|r| r.id == id));
        assert!(
            project
                .snapshot
                .diagnostics
                .iter()
                .any(|d| d.message.contains("relationship.unique_id"))
        );
    }
}
