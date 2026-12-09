//! Source-mapped logical data model. Knowledge-link cardinality is not an
//! instance multiplicity, and a reference is not automatically a foreign key.
use crate::{Diagnostic, Project, uml::UmlDocument};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};
use ts_rs::TS;

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct ErDocument {
    pub profile_id: String,
    pub source_revision: String,
    pub entities: Vec<ErEntity>,
    pub relationships: Vec<ErRelationship>,
    pub omitted_records: Vec<ErOmittedRecord>,
    pub diagnostics: Vec<Diagnostic>,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct ErEntity {
    pub id: String,
    pub name: String,
    pub table_name: Option<String>,
    pub status: String,
    pub fields: Vec<ErField>,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct ErField {
    pub id: String,
    pub name: String,
    pub data_type: Option<String>,
    pub required: Option<bool>,
    pub unique: Option<bool>,
    pub primary_key: Option<bool>,
    pub foreign_key: Option<bool>,
    pub status: String,
}
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub enum ErRelationshipKind {
    Association,
    Aggregation,
    Composition,
    Generalization,
    Dependency,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct ErRelationship {
    pub source_record_id: String,
    pub source: String,
    pub target: String,
    pub source_endpoint_id: String,
    pub target_endpoint_id: String,
    pub relationship_type: String,
    pub role: String,
    pub kind: ErRelationshipKind,
    pub source_multiplicity: Option<String>,
    pub target_multiplicity: Option<String>,
    pub source_role: Option<String>,
    pub target_role: Option<String>,
    pub source_navigable: Option<bool>,
    pub target_navigable: Option<bool>,
    pub methodology_cardinality: Option<String>,
}
#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct ErOmittedRecord {
    pub source_record_id: String,
    pub reason: String,
}

fn string(value: &Value, key: &str) -> Option<String> {
    value[key]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .map(str::to_owned)
}
// Preserve a valid interval's exact bounds. '*' denotes 0..* in UML. Do not
// convert a nonstandard bounded interval to one of four Crow's Foot symbols.
fn multiplicity(
    value: &Value,
    key: &str,
    source: &str,
    diagnostics: &mut Vec<Diagnostic>,
) -> Option<String> {
    let raw = value.get(key)?;
    if raw.is_null() {
        return None;
    }
    let text = raw.as_str().map(|s| s.trim().to_owned());
    let valid = text.as_deref().is_some_and(|s| {
        if s == "*" {
            return true;
        }
        if let Some((lower, upper)) = s.split_once("..") {
            lower
                .parse::<u32>()
                .is_ok_and(|n| upper == "*" || upper.parse::<u32>().is_ok_and(|m| m >= n))
        } else {
            s.parse::<u32>().is_ok()
        }
    });
    if valid {
        text
    } else {
        diagnostics.push(Diagnostic {
            code: "er_multiplicity".into(),
            source_path: source.into(),
            message: format!("Invalid er.{key}; endpoint multiplicity remains unspecified"),
        });
        None
    }
}

/// @implements REQ-010: ER flags use the current schema without old field aliases.
pub fn compile_er(project: &Project, uml: &UmlDocument) -> ErDocument {
    if uml.profile_id == "generic-v1" {
        return ErDocument {
            profile_id: "generic-v1".into(),
            source_revision: project.snapshot.revision.clone(),
            entities: vec![],
            relationships: vec![],
            omitted_records: vec![],
            diagnostics: vec![],
        };
    }
    let mut diagnostics = vec![];
    let mut entities: BTreeMap<String, ErEntity> = project
        .details
        .values()
        .filter(|d| d.element.aspect == "data_entities" && d.element.element_type == "entity")
        .map(|d| {
            (
                d.element.id.clone(),
                ErEntity {
                    id: d.element.id.clone(),
                    name: d.element.title.clone(),
                    table_name: string(&d.attributes, "table_name"),
                    status: d.element.status.clone(),
                    fields: vec![],
                },
            )
        })
        .collect();
    let mut owners = BTreeMap::<String, String>::new();
    for d in project
        .details
        .values()
        .filter(|d| d.element.aspect == "data_entities" && d.element.element_type == "field")
    {
        let owner = uml
            .elements
            .iter()
            .find(|e| e.id == d.element.id)
            .and_then(|e| e.parent.as_ref())
            .filter(|id| entities.contains_key(*id));
        if let Some(owner) = owner {
            let a = &d.attributes;
            let extension = &d.frontmatter["er"];
            owners.insert(d.element.id.clone(), owner.clone());
            entities.get_mut(owner).unwrap().fields.push(ErField {
                id: d.element.id.clone(),
                name: d.element.title.clone(),
                data_type: string(a, "data_type"),
                required: a["required"].as_bool(),
                unique: a["unique"].as_bool(),
                primary_key: extension["primaryKey"].as_bool(),
                foreign_key: extension["foreignKey"].as_bool(),
                status: d.element.status.clone(),
            });
        } else {
            diagnostics.push(Diagnostic {
                code: "er_field_owner".into(),
                source_path: d.element.source_path.clone(),
                message: format!(
                    "{} has no unique entity owner; retained as a knowledge element",
                    d.element.id
                ),
            });
        }
    }
    let types: BTreeMap<String, String> = project.snapshot.methodology["aspects"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|a| a["name"] == "data_entities")
        .flat_map(|a| a["relationship_types"].as_array().into_iter().flatten())
        .filter_map(|r| {
            Some((
                r["name"].as_str()?.into(),
                r["cardinality"].as_str()?.into(),
            ))
        })
        .collect();
    let endpoint = |id: &String| {
        if entities.contains_key(id) {
            Some(id.clone())
        } else {
            owners.get(id).cloned()
        }
    };
    let mut relationships = vec![];
    let mut omitted_records = vec![];
    for r in &project.snapshot.relationships {
        let source = endpoint(&r.source);
        let target = endpoint(&r.target);
        let data_source = project
            .details
            .get(&r.source)
            .is_some_and(|d| d.element.aspect == "data_entities");
        let data_target = project
            .details
            .get(&r.target)
            .is_some_and(|d| d.element.aspect == "data_entities");
        if !data_source || !data_target {
            continue;
        }
        let reason = if ["parent", "child", "consists_of"].contains(&r.relationship_type.as_str())
            && (owners.get(&r.source) == Some(&r.target)
                || owners.get(&r.target) == Some(&r.source))
        {
            Some("Entity/field membership is shown by the attribute compartment")
        } else if source.is_none() || target.is_none() {
            Some("Endpoint has no unique entity owner")
        } else if source == target
            && (owners.contains_key(&r.source) || owners.contains_key(&r.target))
            && r.metadata["er"].is_null()
        {
            Some(
                "Reference to an entity's own field is a knowledge link, not an inferred recursive data association",
            )
        } else {
            None
        };
        if let Some(reason) = reason {
            omitted_records.push(ErOmittedRecord {
                source_record_id: r.id.clone(),
                reason: reason.into(),
            });
            continue;
        }
        let extension = &r.metadata["er"];
        let explicit = extension["kind"].as_str();
        let mut kind = match explicit {
            Some("association") => ErRelationshipKind::Association,
            Some("aggregation") => ErRelationshipKind::Aggregation,
            Some("composition") => ErRelationshipKind::Composition,
            Some("generalization") => ErRelationshipKind::Generalization,
            Some("dependency") => ErRelationshipKind::Dependency,
            None if r.relationship_type == "references" => ErRelationshipKind::Association,
            None => ErRelationshipKind::Dependency,
            Some(_) => {
                diagnostics.push(Diagnostic {
                    code: "er_relationship_kind".into(),
                    source_path: r.source_ref.clone(),
                    message: "Unsupported er.kind; retained as a typed knowledge dependency".into(),
                });
                ErRelationshipKind::Dependency
            }
        };
        if matches!(
            kind,
            ErRelationshipKind::Aggregation
                | ErRelationshipKind::Composition
                | ErRelationshipKind::Generalization
        ) && (!entities.contains_key(&r.source) || !entities.contains_key(&r.target))
        {
            kind = ErRelationshipKind::Dependency;
            diagnostics.push(Diagnostic{code:"er_classifier_endpoints".into(),source_path:r.source_ref.clone(),message:"Classifier aggregation/composition/generalization requires entity endpoints; field reference retained as a knowledge dependency".into()});
        }
        let source_multiplicity = multiplicity(
            extension,
            "sourceMultiplicity",
            &r.source_ref,
            &mut diagnostics,
        );
        let target_multiplicity = multiplicity(
            extension,
            "targetMultiplicity",
            &r.source_ref,
            &mut diagnostics,
        );
        if kind == ErRelationshipKind::Composition
            && source_multiplicity.as_deref().is_some_and(|m| {
                let upper = m.split_once("..").map_or(m, |(_, upper)| upper);
                upper == "*" || upper.parse::<u32>().is_ok_and(|n| n > 1)
            })
        {
            kind = ErRelationshipKind::Dependency;
            diagnostics.push(Diagnostic{code:"er_composition_multiplicity".into(),source_path:r.source_ref.clone(),message:"A composite part cannot have multiple simultaneous wholes; retained as a knowledge dependency".into()});
        }
        if kind == ErRelationshipKind::Generalization
            && (source_multiplicity.is_some() || target_multiplicity.is_some())
        {
            diagnostics.push(Diagnostic{code:"er_generalization".into(),source_path:r.source_ref.clone(),message:"Generalization has no association-end multiplicity; supplied bounds are retained but not drawn".into()});
        }
        relationships.push(ErRelationship {
            source_record_id: r.id.clone(),
            source: source.unwrap(),
            target: target.unwrap(),
            source_endpoint_id: r.source.clone(),
            target_endpoint_id: r.target.clone(),
            relationship_type: r.relationship_type.clone(),
            role: r.role.clone(),
            kind,
            source_multiplicity,
            target_multiplicity,
            source_role: string(extension, "sourceRole"),
            target_role: string(extension, "targetRole"),
            source_navigable: extension["sourceNavigable"].as_bool(),
            target_navigable: extension["targetNavigable"].as_bool(),
            methodology_cardinality: types.get(&r.relationship_type).cloned(),
        });
    }
    // Graph inheritance cycles and self inheritance are invalid UML semantics.
    // Keep the captured record available, drawing a dependency with a diagnostic.
    let hierarchy: Vec<_> = relationships
        .iter()
        .filter(|r| r.kind == ErRelationshipKind::Generalization)
        .map(|r| (r.source.clone(), r.target.clone()))
        .collect();
    for r in &mut relationships {
        if r.kind != ErRelationshipKind::Generalization {
            continue;
        }
        let mut stack = vec![r.target.clone()];
        let mut seen = BTreeSet::new();
        let mut cycle = false;
        while let Some(id) = stack.pop() {
            if id == r.source {
                cycle = true;
                break;
            }
            if seen.insert(id.clone()) {
                stack.extend(
                    hierarchy
                        .iter()
                        .filter(|(s, _)| s == &id)
                        .map(|(_, t)| t.clone()),
                );
            }
        }
        if cycle {
            r.kind = ErRelationshipKind::Dependency;
            diagnostics.push(Diagnostic {
                code: "er_generalization_cycle".into(),
                source_path: r.source_record_id.clone(),
                message: "Cyclic generalization retained as a knowledge dependency".into(),
            });
        }
    }
    ErDocument {
        profile_id: "spec-editor-logical-er-v1".into(),
        source_revision: project.snapshot.revision.clone(),
        entities: entities.into_values().collect(),
        relationships,
        omitted_records,
        diagnostics,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::uml::compile_uml;
    use serde_json::json;
    fn project() -> Project {
        let mut details = BTreeMap::new();
        for (id, kind, parent, attributes) in [
            ("A", "entity", None, json!({"table_name":"orders"})),
            ("B", "entity", None, json!({})),
            (
                "F",
                "field",
                Some("A"),
                json!({"data_type":"uuid","required":true,"unique":true}),
            ),
        ] {
            details.insert(id.into(),serde_json::from_value(json!({"element":{"id":id,"aspect":"data_entities","elementType":kind,"title":id,"status":"confirmed","parent":parent,"children":[],"tags":[],"sourcePath":id},"attributes":attributes,"frontmatter":{"er":{"primaryKey":id=="F"}},"provenance":null,"content":""})).unwrap());
        }
        let mut snapshot:crate::Snapshot=serde_json::from_value(json!({"schemaVersion":1,"projectName":"test","sourcePath":"/p","revision":"r","methodologyName":"waterfall","methodology":{"domain":"software","aspects":[{"name":"data_entities","relationship_types":[{"name":"references","cardinality":"many-to-many"}]}]},"elements":[],"relationships":[],"aspects":[],"diagnostics":[],"capture":{"durationMs":0,"files":0,"parallelWorkers":1,"consistency":"test","operationReferences":"not_loaded","sourceKind":"test"}})).unwrap();
        snapshot.elements = details
            .values()
            .map(|d: &crate::ElementDetail| d.element.clone())
            .collect();
        for (id, source, target, metadata) in [
            ("r1", "A", "B", json!({})),
            (
                "r2",
                "A",
                "B",
                json!({"er":{"sourceMultiplicity":"0..1","targetMultiplicity":"1..*","sourceRole":"owner","targetRole":"items"}}),
            ),
            ("field", "F", "B", json!({})),
            ("own", "A", "F", json!({})),
        ] {
            snapshot.relationships.push(serde_json::from_value(json!({"id":id,"source":source,"target":target,"relationshipType":"references","role":"uses","origin":"relationship","sourceRef":id,"metadata":metadata,"unresolved":false})).unwrap());
        }
        Project { snapshot, details }
    }
    #[test]
    fn typed_fields_exact_parallel_records_and_unknown_domain_cardinality() {
        let p = project();
        let er = compile_er(&p, &compile_uml(&p));
        let e = &er.entities[0];
        assert_eq!(e.table_name.as_deref(), Some("orders"));
        assert_eq!(e.fields[0].data_type.as_deref(), Some("uuid"));
        assert_eq!(e.fields[0].primary_key, Some(true));
        assert_eq!(er.relationships.len(), 3);
        assert!(er.relationships[0].target_multiplicity.is_none());
        assert_eq!(
            er.relationships[0].methodology_cardinality.as_deref(),
            Some("many-to-many")
        );
        assert_eq!(
            er.relationships[1].target_multiplicity.as_deref(),
            Some("1..*")
        );
        assert_eq!(er.relationships[2].source_endpoint_id, "F");
        assert_eq!(er.relationships[2].source, "A");
        assert_eq!(er.omitted_records[0].source_record_id, "own");
    }
    #[test]
    fn current_er_keys_do_not_read_retired_fields() {
        let mut p = project();
        for er in [
            Value::Null,
            json!({"primaryKey":"true","foreignKey":null}),
            json!({"primaryKey":false,"foreignKey":true}),
        ] {
            p.details.get_mut("F").unwrap().frontmatter =
                json!({"er":er,"primary_key":true,"foreign_key":false});
            let document = compile_er(&p, &compile_uml(&p));
            let field = &document.entities[0].fields[0];
            assert_eq!(field.primary_key, er["primaryKey"].as_bool());
            assert_eq!(field.foreign_key, er["foreignKey"].as_bool());
        }
    }
    #[test]
    fn invalid_bounds_and_cyclic_generalization_do_not_become_false_standard_symbols() {
        let mut p = project();
        p.snapshot.relationships[0].metadata =
            json!({"er":{"kind":"generalization","sourceMultiplicity":"9..2"}});
        p.snapshot.relationships[1].source = "B".into();
        p.snapshot.relationships[1].target = "A".into();
        p.snapshot.relationships[1].metadata = json!({"er":{"kind":"generalization"}});
        let er = compile_er(&p, &compile_uml(&p));
        assert_eq!(er.relationships[0].kind, ErRelationshipKind::Dependency);
        assert_eq!(er.relationships[1].kind, ErRelationshipKind::Dependency);
        assert!(er.diagnostics.iter().any(|d| d.code == "er_multiplicity"));
        assert_eq!(
            er.diagnostics
                .iter()
                .filter(|d| d.code == "er_generalization_cycle")
                .count(),
            2
        );
    }
    #[test]
    fn declared_classifier_links_remain_distinct_and_invalid_composition_is_diagnosed() {
        let mut p = project();
        p.snapshot.relationships[0].metadata = json!({"er":{"kind":"composition","sourceMultiplicity":"1","targetMultiplicity":"0..*"}});
        p.snapshot.relationships[1].metadata = json!({"er":{"kind":"aggregation"}});
        p.snapshot.relationships[2].metadata = json!({"er":{"kind":"generalization"}});
        let er = compile_er(&p, &compile_uml(&p));
        assert_eq!(er.relationships[0].kind, ErRelationshipKind::Composition);
        assert_eq!(er.relationships[1].kind, ErRelationshipKind::Aggregation);
        assert_eq!(er.relationships[2].kind, ErRelationshipKind::Dependency);
        assert!(
            er.diagnostics
                .iter()
                .any(|d| d.code == "er_classifier_endpoints")
        );
        p.snapshot.relationships[0].metadata["er"]["sourceMultiplicity"] = json!("2..*");
        let er = compile_er(&p, &compile_uml(&p));
        assert_eq!(er.relationships[0].kind, ErRelationshipKind::Dependency);
        assert!(
            er.diagnostics
                .iter()
                .any(|d| d.code == "er_composition_multiplicity")
        );
    }
}
