//! Validate the envelope atomically and element entries independently. The
//! generated schema is the same strict contract that is published to hosts.
use crate::embedding::{EmbeddingElement, HostSnapshot};
use crate::{Diagnostic, ElementSummary, Relationship};
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};
use std::sync::OnceLock;

fn validator<T: schemars::JsonSchema>() -> crate::schema_validation::Validator {
    crate::schema_validation::Validator::new(
        serde_json::to_value(schemars::schema_for!(T)).unwrap(),
    )
    .expect("generated element schema must use supported validation keywords")
}

pub fn parse(input: &str) -> Result<HostSnapshot, String> {
    static SUMMARY: OnceLock<crate::schema_validation::Validator> = OnceLock::new();
    static DATA: OnceLock<crate::schema_validation::Validator> = OnceLock::new();
    static RELATIONSHIP: OnceLock<crate::schema_validation::Validator> = OnceLock::new();
    let mut raw: Value =
        serde_json::from_str(input).map_err(|e| format!("Snapshot envelope: {e}"))?;
    // Missing or non-array element collections are envelope errors, not empty models.
    let summaries = raw
        .pointer_mut("/snapshot/elements")
        .filter(|v| v.is_array())
        .ok_or("Snapshot envelope: snapshot.elements must be an array")?
        .take();
    let entries = raw
        .get_mut("elements")
        .filter(|v| v.is_array())
        .ok_or("Snapshot envelope: elements must be an array")?
        .take();
    let relationships = raw
        .pointer_mut("/snapshot/relationships")
        .filter(|v| v.is_array())
        .ok_or("Snapshot envelope: snapshot.relationships must be an array")?
        .take();
    raw["snapshot"]["elements"] = serde_json::json!([]);
    raw["elements"] = serde_json::json!([]);
    raw["snapshot"]["relationships"] = serde_json::json!([]);
    let mut packet: HostSnapshot =
        serde_json::from_value(raw).map_err(|e| format!("Snapshot envelope: {e}"))?;
    if packet.schema_version != 2 || packet.snapshot.schema_version != 1 {
        return Err("Snapshot envelope: unsupported host snapshot version".into());
    }
    let mut rejected = BTreeSet::new();
    let mut summary_ids = BTreeMap::<String, usize>::new();
    let mut data_ids = BTreeMap::<String, usize>::new();
    for (label, rows, check) in [
        (
            "/snapshot/elements",
            summaries.as_array().unwrap(),
            SUMMARY.get_or_init(validator::<ElementSummary>),
        ),
        (
            "/elements",
            entries.as_array().unwrap(),
            DATA.get_or_init(validator::<EmbeddingElement>),
        ),
    ] {
        let ids = if label == "/elements" {
            &mut data_ids
        } else {
            &mut summary_ids
        };
        for (index, row) in rows.iter().enumerate() {
            let id = row
                .get("id")
                .and_then(Value::as_str)
                .unwrap_or("<missing id>");
            for error in check.errors(row) {
                rejected.insert(id.to_owned());
                packet.snapshot.diagnostics.push(Diagnostic {
                    code: "invalid_element".into(),
                    source_path: format!("{label}/{index}{}", error.path),
                    message: format!("{id}: {}", error.message),
                });
            }
            if id != "<missing id>" && ids.insert(id.to_owned(), index).is_some() {
                rejected.insert(id.to_owned());
                packet.snapshot.diagnostics.push(Diagnostic {
                    code: "invalid_element".into(),
                    source_path: format!("{label}/{index}/id"),
                    message: format!("{id}: duplicate element entry"),
                });
            }
        }
    }
    for id in summary_ids
        .keys()
        .chain(data_ids.keys())
        .collect::<BTreeSet<_>>()
    {
        if !summary_ids.contains_key(id) || !data_ids.contains_key(id) {
            rejected.insert(id.clone());
            packet.snapshot.diagnostics.push(Diagnostic {
                code: "invalid_element".into(),
                source_path: "/elements".into(),
                message: format!("{id}: requires both a canonical summary and a projection entry"),
            });
        }
    }
    for row in summaries.as_array().unwrap() {
        if row["id"].as_str().is_some_and(|id| !rejected.contains(id)) {
            packet
                .snapshot
                .elements
                .push(serde_json::from_value(row.clone()).map_err(|e| e.to_string())?);
        }
    }
    for row in entries.as_array().unwrap() {
        if row["id"].as_str().is_some_and(|id| !rejected.contains(id)) {
            packet
                .elements
                .push(serde_json::from_value(row.clone()).map_err(|e| e.to_string())?);
        }
    }
    for (index, row) in relationships.as_array().unwrap().iter().enumerate() {
        let id = row
            .get("id")
            .and_then(Value::as_str)
            .unwrap_or("<missing id>");
        let errors = RELATIONSHIP
            .get_or_init(validator::<Relationship>)
            .errors(row);
        if errors.is_empty() {
            packet
                .snapshot
                .relationships
                .push(serde_json::from_value(row.clone()).map_err(|e| e.to_string())?);
        } else {
            for error in errors {
                packet.snapshot.diagnostics.push(Diagnostic {
                    code: "invalid_relationship".into(),
                    source_path: format!("/snapshot/relationships/{index}{}", error.path),
                    message: format!("{id}: schema: {}", error.message),
                });
            }
        }
    }
    // Rejected sources cannot produce edges. Keep incoming records as explicit
    // unresolved targets so a partial view never invents a replacement endpoint.
    packet
        .snapshot
        .relationships
        .retain(|r| !rejected.contains(&r.source));
    for relationship in &mut packet.snapshot.relationships {
        if rejected.contains(&relationship.target) {
            relationship.unresolved = true;
        }
    }
    if !rejected.is_empty() {
        for aspect in &mut packet.snapshot.aspects {
            aspect.element_count = packet
                .snapshot
                .elements
                .iter()
                .filter(|e| e.aspect == aspect.id)
                .count() as u32;
        }
    }
    repair_consistency(&mut packet);
    Ok(packet)
}

/// Isolate typed consistency defects for both JSON and native callers. Duplicate
/// identities are rejected as a group: choosing one would invent ownership.
pub fn repair_consistency(packet: &mut HostSnapshot) {
    let mut summary_counts = BTreeMap::new();
    let mut data_counts = BTreeMap::new();
    for value in &packet.snapshot.elements {
        *summary_counts.entry(value.id.clone()).or_insert(0usize) += 1;
    }
    for value in &packet.elements {
        *data_counts.entry(value.id.clone()).or_insert(0usize) += 1;
    }
    let mut rejected = BTreeSet::new();
    for id in summary_counts
        .keys()
        .chain(data_counts.keys())
        .collect::<BTreeSet<_>>()
    {
        let rule = if summary_counts.get(id).copied().unwrap_or(0) > 1
            || data_counts.get(id).copied().unwrap_or(0) > 1
        {
            Some("element.unique_id")
        } else if !summary_counts.contains_key(id) || !data_counts.contains_key(id) {
            Some("element.summary_projection_pair")
        } else {
            None
        };
        if let Some(rule) = rule {
            rejected.insert(id.clone());
            packet.snapshot.diagnostics.push(Diagnostic {
                code: "invalid_element".into(),
                source_path: "/elements".into(),
                message: format!("{id}: {rule}: element omitted"),
            });
        }
    }
    packet
        .snapshot
        .elements
        .retain(|e| !rejected.contains(&e.id));
    packet.elements.retain(|e| !rejected.contains(&e.id));
    let known: BTreeSet<_> = packet
        .snapshot
        .elements
        .iter()
        .map(|e| e.id.clone())
        .collect();
    let mut counts = BTreeMap::new();
    for record in &packet.snapshot.relationships {
        *counts.entry(record.id.clone()).or_insert(0usize) += 1;
    }
    packet.snapshot.relationships.retain_mut(|record| {
        let rule=if counts[&record.id]>1 {Some("relationship.unique_id")}
            else if !known.contains(&record.source) {Some("relationship.source_loaded")} else {None};
        if let Some(rule)=rule {
            packet.snapshot.diagnostics.push(Diagnostic {code:"invalid_relationship".into(),source_path:format!("/snapshot/relationships/{}",record.id),message:format!("{}: {rule}: relationship omitted",record.id)});
            return false;
        }
        let unresolved=!known.contains(&record.target);
        if record.unresolved!=unresolved {
            packet.snapshot.diagnostics.push(Diagnostic {code:"invalid_relationship".into(),source_path:format!("/snapshot/relationships/{}/unresolved",record.id),message:format!("{}: relationship.unresolved_matches_target: target {} is {}; marked unresolved={unresolved}",record.id,record.target,if unresolved {"not loaded"} else {"loaded"})});
            record.unresolved=unresolved;
        }
        true
    });
    for aspect in &mut packet.snapshot.aspects {
        aspect.element_count = packet
            .snapshot
            .elements
            .iter()
            .filter(|e| e.aspect == aspect.id)
            .count() as u32;
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn collects_every_violation_and_only_rejects_affected_elements() {
        let mut packet: Value =
            serde_json::from_str(include_str!("../fixtures/snapshot.example.json")).unwrap();
        let id = packet["elements"][0]["id"].as_str().unwrap().to_owned();
        packet["elements"][0]["projection"] =
            serde_json::json!({"kind":"bad","primaryKey":"bad","foreignKey":3});
        let parsed = parse(&packet.to_string()).unwrap();
        assert!(!parsed.elements.iter().any(|e| e.id == id));
        assert!(!parsed.snapshot.elements.iter().any(|e| e.id == id));
        let violations = parsed
            .snapshot
            .diagnostics
            .iter()
            .filter(|d| d.code == "invalid_element")
            .collect::<Vec<_>>();
        assert_eq!(violations.len(), 3);
        assert!(violations.iter().any(|d| d.source_path.ends_with("/kind")));
        assert!(violations.iter().all(|d| d.message.starts_with(&id)));
        assert!(
            violations
                .iter()
                .any(|d| d.source_path.ends_with("/primaryKey"))
        );
        crate::browser::compile(&parsed).unwrap();
    }
    #[test]
    fn envelope_errors_still_refuse_the_entire_snapshot() {
        let original: Value =
            serde_json::from_str(include_str!("../fixtures/snapshot.example.json")).unwrap();
        for pointer in [
            "/schemaVersion",
            "/snapshot/projectName",
            "/snapshot/elements",
            "/elements",
        ] {
            let mut packet = original.clone();
            *packet.pointer_mut(pointer).unwrap() = Value::Null;
            assert!(
                parse(&packet.to_string())
                    .unwrap_err()
                    .contains("Snapshot envelope")
            );
        }
        let mut packet = original;
        packet["schemaVersion"] = 999.into();
        assert!(parse(&packet.to_string()).is_err());
    }
    #[test]
    fn relationship_defects_keep_the_remaining_model_and_identify_each_rule() {
        let mut raw: Value =
            serde_json::from_str(include_str!("../fixtures/snapshot.example.json")).unwrap();
        let first = raw["snapshot"]["relationships"][0].clone();
        let rows = raw["snapshot"]["relationships"].as_array_mut().unwrap();
        let mut missing = first.clone();
        missing["id"] = "DEPLOY-1:commit:abc1234:0".into();
        missing["target"] = "not-loaded".into();
        missing["unresolved"] = false.into();
        rows.push(missing);
        let mut dangling = first.clone();
        dangling["id"] = "dangling-source".into();
        dangling["source"] = "not-loaded".into();
        rows.push(dangling);
        let mut duplicate = first.clone();
        duplicate["id"] = "duplicate".into();
        rows.push(duplicate.clone());
        rows.push(duplicate);
        let mut malformed = first;
        malformed["id"] = "bad-field".into();
        malformed["source"] = 42.into();
        rows.push(malformed);
        let parsed = parse(&raw.to_string()).unwrap();
        let compiled = crate::browser::compile(&parsed).unwrap();
        assert_eq!(
            compiled.snapshot.elements.len(),
            raw["snapshot"]["elements"].as_array().unwrap().len()
        );
        let record = compiled
            .snapshot
            .relationships
            .iter()
            .find(|r| r.id == "DEPLOY-1:commit:abc1234:0")
            .unwrap();
        assert!(record.unresolved);
        assert!(
            !compiled.snapshot.relationships.iter().any(|r| [
                "dangling-source",
                "duplicate",
                "bad-field"
            ]
            .contains(&r.id.as_str()))
        );
        for rule in [
            "unresolved_matches_target",
            "source_loaded",
            "unique_id",
            "schema",
        ] {
            assert!(
                compiled
                    .snapshot
                    .diagnostics
                    .iter()
                    .any(|d| d.code == "invalid_relationship" && d.message.contains(rule)),
                "{rule}"
            );
        }
    }
    #[test]
    fn duplicate_elements_are_omitted_without_choosing_a_winner() {
        let mut raw: Value =
            serde_json::from_str(include_str!("../fixtures/snapshot.example.json")).unwrap();
        let duplicate = raw["snapshot"]["elements"][0].clone();
        let id = duplicate["id"].as_str().unwrap().to_owned();
        raw["snapshot"]["elements"]
            .as_array_mut()
            .unwrap()
            .push(duplicate);
        let parsed = parse(&raw.to_string()).unwrap();
        let compiled = crate::browser::compile(&parsed).unwrap();
        assert!(!compiled.snapshot.elements.iter().any(|e| e.id == id));
        assert!(
            compiled
                .snapshot
                .diagnostics
                .iter()
                .any(|d| d.message.contains(&id) && d.message.contains("duplicate"))
        );
    }
}
