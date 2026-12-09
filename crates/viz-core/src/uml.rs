//! Typed, reversible UML projection of the software knowledge model.
use crate::code_locations::{CodeLocation, declared_code_locations};
use crate::{Diagnostic, Project};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use ts_rs::TS;

/// Standard UML stereotypes are shown unprefixed; custom ones keep `spec::`.
/// @implements REQ-340
const STANDARD_STEREOTYPES: [&str; 2] = ["subsystem", "component"];

fn qualified_stereotype(name: &str) -> String {
    if STANDARD_STEREOTYPES.contains(&name) {
        name.to_string()
    } else {
        format!("spec::{name}")
    }
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub enum UmlKind {
    Package,
    Component,
    Class,
    Property,
    UseCase,
    Activity,
    Action,
    Artifact,
    Interface,
    Node,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub enum UmlRelationshipKind {
    Dependency,
    Association,
    ControlFlow,
    Containment,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct UmlMember {
    pub id: String,
    pub source_element_id: String,
    pub name: String,
    pub type_name: Option<String>,
    pub constraints: Vec<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct UmlElement {
    pub id: String,
    pub aspect: String,
    pub name: String,
    pub kind: UmlKind,
    pub stereotype: Option<String>,
    pub parent: Option<String>,
    pub properties: Vec<UmlMember>,
    pub operations: Vec<UmlMember>,
    pub code_locations: Vec<CodeLocation>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct UmlRelationship {
    pub source_record_id: String,
    pub source: String,
    pub target: String,
    pub kind: UmlRelationshipKind,
    pub label: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS, JsonSchema)]
#[serde(rename_all = "camelCase")]
pub struct UmlDocument {
    pub profile_id: String,
    pub standard: String,
    pub source_revision: String,
    pub elements: Vec<UmlElement>,
    pub relationships: Vec<UmlRelationship>,
    pub diagnostics: Vec<Diagnostic>,
}

type Profile = crate::embedding::NotationProfile;

pub fn compile_uml(project: &Project) -> UmlDocument {
    let profile = crate::profiles::resolve(&project.snapshot, None);
    compile_uml_with_profile(project, profile.as_ref())
}

pub fn compile_uml_with_profile(project: &Project, selected: Option<&Profile>) -> UmlDocument {
    let generic = Profile {
        id: "generic-v1".into(),
        standard: "Knowledge graph".into(),
        methodology_names: vec![],
        node_kinds: BTreeMap::new(),
        extensions: BTreeMap::new(),
    };
    let profile = selected.unwrap_or(&generic);
    let software = selected.is_some();
    let mut diagnostics = vec![];
    let mut parents = BTreeMap::<String, String>::new();
    let mut claims = BTreeMap::<String, BTreeSet<String>>::new();
    for detail in project.details.values() {
        let e = &detail.element;
        if let Some(parent) = &e.parent
            && project
                .details
                .get(parent)
                .is_some_and(|p| p.element.aspect == e.aspect && parent != &e.id)
        {
            parents.insert(e.id.clone(), parent.clone());
        }
        for child in &e.children {
            if project
                .details
                .get(child)
                .is_some_and(|c| c.element.aspect == e.aspect && child != &e.id)
            {
                claims
                    .entry(child.clone())
                    .or_default()
                    .insert(e.id.clone());
            }
        }
    }
    // A data field may declare ownership through consists_of rather than parent.
    for edge in &project.snapshot.relationships {
        if edge.relationship_type == "consists_of"
            && project.details.get(&edge.source).is_some_and(|d| {
                d.element.aspect == "data_entities" && d.element.element_type == "entity"
            })
            && project.details.get(&edge.target).is_some_and(|d| {
                d.element.aspect == "data_entities" && d.element.element_type == "field"
            })
        {
            claims
                .entry(edge.target.clone())
                .or_default()
                .insert(edge.source.clone());
        }
    }
    for (child, candidates) in claims {
        if !parents.contains_key(&child) && candidates.len() == 1 {
            parents.insert(child, candidates.into_iter().next().unwrap());
        }
    }
    // Break only the visualization's cyclic containment, preserving raw records.
    for id in project.details.keys() {
        let mut seen = BTreeSet::new();
        let mut current = id.clone();
        while let Some(parent) = parents.get(&current).cloned() {
            if !seen.insert(current.clone()) {
                parents.remove(&current);
                diagnostics.push(Diagnostic {
                    code: "uml_containment_cycle".into(),
                    source_path: id.clone(),
                    message:
                        "Cyclic containment detached in the projection; source records retained"
                            .into(),
                });
                break;
            }
            current = parent;
        }
    }
    let mut elements: BTreeMap<String, UmlElement> = project
        .details
        .values()
        .map(|detail| {
            let e = &detail.element;
            let rule = software
                .then(|| {
                    profile
                        .node_kinds
                        .get(&format!("{}.{}", e.aspect, e.element_type))
                })
                .flatten();
            let mut operations = vec![];
            if let Some(items) = detail.attributes["operations"].as_array() {
                for (i, operation) in items.iter().enumerate() {
                    if let Some(name) = operation.get("name").and_then(serde_json::Value::as_str) {
                        operations.push(UmlMember {
                            id: format!("{}#operations/{i}", e.id),
                            source_element_id: e.id.clone(),
                            name: format!("{name}()"),
                            type_name: None,
                            constraints: vec![],
                        });
                    }
                }
            }
            (
                e.id.clone(),
                UmlElement {
                    id: e.id.clone(),
                    aspect: e.aspect.clone(),
                    name: e.title.clone(),
                    kind: rule.map_or(UmlKind::Artifact, |r| r.kind.clone()),
                    stereotype: if selected.is_none() {
                        None
                    } else if e.aspect == "implementation"
                        && detail.attributes["change_request"].is_object()
                    {
                        Some("spec::changeRequest".into())
                    } else {
                        rule.map_or_else(
                            || Some(format!("spec::{}", e.element_type)),
                            |r| r.stereotype.as_ref().map(|s| qualified_stereotype(s)),
                        )
                    },
                    parent: parents.get(&e.id).cloned(),
                    properties: vec![],
                    operations,
                    code_locations: declared_code_locations(detail, &project.snapshot.source_path),
                },
            )
        })
        .collect();
    let fields: Vec<_> = elements
        .values()
        .filter(|e| e.kind == UmlKind::Property)
        .cloned()
        .collect();
    for field in fields {
        if let Some(owner) = field.parent.as_ref().and_then(|id| elements.get(id))
            && owner.kind == UmlKind::Class
        {
            let owner_id = owner.id.clone();
            let attributes = &project.details[&field.id].attributes;
            let mut constraints = vec![];
            if attributes["required"].as_bool() == Some(true) {
                constraints.push("spec::required".into());
            }
            if attributes["unique"].as_bool() == Some(true) {
                constraints.push("spec::uniqueValue".into());
            }
            elements
                .get_mut(&owner_id)
                .unwrap()
                .properties
                .push(UmlMember {
                    id: field.id.clone(),
                    source_element_id: field.id.clone(),
                    name: field.name,
                    type_name: attributes["data_type"].as_str().map(str::to_owned),
                    constraints,
                });
        } else {
            let orphan = elements.get_mut(&field.id).unwrap();
            orphan.kind = UmlKind::Artifact;
            orphan.stereotype = Some("spec::field".into());
            diagnostics.push(Diagnostic {
                code: "uml_unowned_field".into(),
                source_path: field.id,
                message: "Field has no unique class owner; shown as its knowledge artifact".into(),
            });
        }
    }
    let relationships = project
        .snapshot
        .relationships
        .iter()
        .map(|edge| {
            let source = elements.get(&edge.source);
            let target = elements.get(&edge.target);
            let kind = if edge.relationship_type == "references"
                && source.is_some_and(|e| e.kind == UmlKind::Class && e.aspect == "data_entities")
                && target.is_some_and(|e| e.kind == UmlKind::Class && e.aspect == "data_entities")
            {
                UmlRelationshipKind::Association
            } else if edge.relationship_type == "next_step"
                && source.is_some_and(|e| e.kind == UmlKind::Action)
                && target.is_some_and(|e| e.kind == UmlKind::Action)
            {
                UmlRelationshipKind::ControlFlow
            } else if ["parent", "child", "consists_of"].contains(&edge.relationship_type.as_str())
                && (parents.get(&edge.source) == Some(&edge.target)
                    || parents.get(&edge.target) == Some(&edge.source))
            {
                UmlRelationshipKind::Containment
            } else {
                UmlRelationshipKind::Dependency
            };
            UmlRelationship {
                source_record_id: edge.id.clone(),
                source: edge.source.clone(),
                target: edge.target.clone(),
                kind,
                label: edge.relationship_type.clone(),
            }
        })
        .collect();
    UmlDocument {
        profile_id: profile.id.clone(),
        standard: profile.standard.clone(),
        source_revision: project.snapshot.revision.clone(),
        elements: elements.into_values().collect(),
        relationships,
        diagnostics,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{Aspect, CaptureInfo, ElementDetail, ElementSummary, Relationship, Snapshot};
    use serde_json::json;

    fn model() -> Project {
        let mut details = BTreeMap::new();
        for (id, kind, parent, attrs) in [
            ("ENT-1", "entity", None, json!({})),
            ("ENT-2", "entity", None, json!({})),
            (
                "FIE-1",
                "field",
                Some("ENT-1"),
                json!({"data_type":"string", "required":true, "unique":true}),
            ),
        ] {
            let e = ElementSummary {
                id: id.into(),
                aspect: "data_entities".into(),
                element_type: kind.into(),
                title: id.into(),
                status: "draft".into(),
                parent: parent.map(str::to_owned),
                children: vec![],
                tags: vec![],
                source_path: format!("{id}.md"),
            };
            details.insert(
                id.into(),
                ElementDetail {
                    element: e,
                    attributes: attrs,
                    provenance: json!(null),
                    content: String::new(),
                    frontmatter: json!({}),
                },
            );
        }
        let mut edges = vec![];
        for (id, source, target, kind, role) in [
            ("r1", "ENT-1", "ENT-2", "references", "first"),
            ("r2", "ENT-1", "ENT-2", "references", "second"),
            ("r3", "ENT-1", "FIE-1", "consists_of", "child"),
            ("r4", "ENT-1", "ENT-2", "implements", "trace"),
        ] {
            edges.push(Relationship {
                id: id.into(),
                source: source.into(),
                target: target.into(),
                relationship_type: kind.into(),
                role: role.into(),
                origin: "relationship".into(),
                source_ref: id.into(),
                metadata: json!({}),
                unresolved: false,
            });
        }
        Project {
            snapshot: Snapshot {
                schema_version: 1,
                project_name: "test".into(),
                source_path: String::new(),
                revision: "rev".into(),
                methodology_name: "waterfall".into(),
                methodology: json!({"domain":"software"}),
                aspects: Vec::<Aspect>::new(),
                elements: details.values().map(|d| d.element.clone()).collect(),
                relationships: edges,
                diagnostics: vec![],
                capture: CaptureInfo {
                    duration_ms: 0.,
                    files: 3,
                    parallel_workers: 1,
                    consistency: String::new(),
                    operation_references: "not_loaded".into(),
                    source_kind: "fixture".into(),
                },
            },
            details,
        }
    }
    #[test]
    /// @implements REQ-340
    fn modules_and_submodules_use_standard_stereotypes_and_custom_ones_keep_namespace() {
        let mut project = model();
        for (id, kind, parent) in [
            ("MOD-1", "module", None),
            ("MOD-2", "module", Some("MOD-1")),
            ("COM-1", "component", Some("MOD-2")),
        ] {
            let mut detail = project.details["ENT-1"].clone();
            detail.element.id = id.into();
            detail.element.aspect = "modules".into();
            detail.element.element_type = kind.into();
            detail.element.parent = parent.map(str::to_owned);
            project.details.insert(id.into(), detail);
        }
        let profile = crate::profiles::builtin();
        let plugin_profile: serde_json::Value = serde_json::from_str(include_str!(
            "../../../plugins/atlas/profiles/software-waterfall-uml.json"
        ))
        .unwrap();
        assert_eq!(serde_json::to_value(&profile).unwrap(), plugin_profile);
        let doc = compile_uml_with_profile(&project, Some(&profile));
        for (id, stereotype) in [
            ("MOD-1", "subsystem"),
            ("MOD-2", "subsystem"),
            ("COM-1", "component"),
        ] {
            let element = doc.elements.iter().find(|e| e.id == id).unwrap();
            assert_eq!(element.kind, UmlKind::Component);
            assert_eq!(element.stereotype.as_deref(), Some(stereotype));
        }
        let mut custom = profile;
        custom
            .node_kinds
            .get_mut("modules.module")
            .unwrap()
            .stereotype = Some("service".into());
        let doc = compile_uml_with_profile(&project, Some(&custom));
        assert_eq!(
            doc.elements
                .iter()
                .find(|e| e.id == "MOD-2")
                .unwrap()
                .stereotype
                .as_deref(),
            Some("spec::service")
        );
    }

    #[test]
    fn folds_fields_with_source_identity_and_keeps_parallel_records() {
        let doc = compile_uml(&model());
        let class = doc.elements.iter().find(|e| e.id == "ENT-1").unwrap();
        assert_eq!(class.kind, UmlKind::Class);
        assert_eq!(class.properties[0].source_element_id, "FIE-1");
        assert_eq!(class.properties[0].type_name.as_deref(), Some("string"));
        assert_eq!(
            class.properties[0].constraints,
            ["spec::required", "spec::uniqueValue"]
        );
        assert_eq!(doc.relationships.len(), 4);
        assert_eq!(
            doc.relationships
                .iter()
                .filter(|e| e.kind == UmlRelationshipKind::Association)
                .count(),
            2
        );
        assert_eq!(doc.relationships[3].kind, UmlRelationshipKind::Dependency);
    }

    #[test]
    fn cyclic_source_containment_produces_an_acyclic_projection_with_a_diagnostic() {
        let mut project = model();
        project.details.get_mut("ENT-1").unwrap().element.parent = Some("ENT-2".into());
        project.details.get_mut("ENT-2").unwrap().element.parent = Some("ENT-1".into());
        let doc = compile_uml(&project);
        assert!(
            doc.diagnostics
                .iter()
                .any(|d| d.code == "uml_containment_cycle")
        );
        let by_id: BTreeMap<_, _> = doc.elements.iter().map(|e| (&e.id, e)).collect();
        for element in &doc.elements {
            let mut seen = BTreeSet::new();
            let mut current = element;
            while let Some(parent) = &current.parent {
                assert!(
                    seen.insert(&current.id),
                    "Projected ownership must be acyclic"
                );
                current = by_id[parent];
            }
        }
        assert_eq!(
            doc.relationships.len(),
            project.snapshot.relationships.len()
        );
    }

    #[test]
    fn control_flows_require_actions_and_metric_references_remain_dependencies() {
        let mut project = model();
        for (id, aspect, kind) in [
            ("STE-1", "user_scenarios", "step"),
            ("STE-2", "user_scenarios", "step"),
            ("GAU-1", "metrics", "gauge"),
            ("GAU-2", "metrics", "gauge"),
        ] {
            let mut detail = project.details["ENT-1"].clone();
            detail.element.id = id.into();
            detail.element.aspect = aspect.into();
            detail.element.element_type = kind.into();
            project.details.insert(id.into(), detail);
        }
        for (id, source, target, kind) in [
            ("r5", "STE-1", "STE-2", "next_step"),
            ("r6", "STE-1", "ENT-1", "next_step"),
            ("r7", "GAU-1", "GAU-2", "references"),
        ] {
            let mut edge = project.snapshot.relationships[0].clone();
            edge.id = id.into();
            edge.source = source.into();
            edge.target = target.into();
            edge.relationship_type = kind.into();
            project.snapshot.relationships.push(edge);
        }
        let doc = compile_uml(&project);
        assert_eq!(doc.relationships[4].kind, UmlRelationshipKind::ControlFlow);
        assert_eq!(doc.relationships[5].kind, UmlRelationshipKind::Dependency);
        assert_eq!(doc.relationships[6].kind, UmlRelationshipKind::Dependency);
    }

    #[test]
    fn code_locations_use_declared_evidence_and_keep_multiple_files_and_inference() {
        let mut project = model();
        let mut detail = project.details["ENT-1"].clone();
        detail.element.id = "CA-1".into();
        detail.element.aspect = "implementation".into();
        detail.element.element_type = "code_artifact".into();
        detail.attributes =
            json!({"acceptance":[{"command":"grep -q example src/not_a_binding.py"}]});
        detail.content = "Mentions src/not_a_binding.py without a code declaration.".into();
        project.details.insert("CA-1".into(), detail);
        let doc = compile_uml(&project);
        assert!(
            doc.elements
                .iter()
                .find(|e| e.id == "CA-1")
                .unwrap()
                .code_locations
                .is_empty()
        );
        project.details.get_mut("CA-1").unwrap().content =
            "Provenance: `src/main.py:20-45`, tests/test_main.py (inferred)".into();
        let doc = compile_uml(&project);
        let locations = &doc
            .elements
            .iter()
            .find(|e| e.id == "CA-1")
            .unwrap()
            .code_locations;
        assert_eq!(locations.len(), 2);
        assert_eq!(locations[0].path, "src/main.py");
        assert_eq!(locations[0].end_line, Some(45));
        assert!(locations[1].inferred);
    }
}
