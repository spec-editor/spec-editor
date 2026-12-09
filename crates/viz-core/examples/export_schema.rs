fn main() -> Result<(), Box<dyn std::error::Error>> {
    let schema = schemars::schema_for!(viz_core::embedding::HostSnapshot);
    let mut schema = serde_json::to_value(schema)?;
    schema["$id"] = serde_json::json!("https://spec-editor.local/contracts/atlas/snapshot-v2");
    let all = serde_json::json!([
        "atlas", "UML", "BPMN", "ER", "coverage", "traces", "editing"
    ]);
    for (definition, views) in [
        ("Snapshot", all.clone()),
        ("ElementSummary", all.clone()),
        ("Relationship", all.clone()),
        ("Diagnostic", all.clone()),
        ("CaptureInfo", serde_json::json!(["atlas"])),
        (
            "EffectiveMethodology",
            serde_json::json!(["atlas", "UML", "BPMN", "ER", "editing"]),
        ),
        (
            "MethodologyAspect",
            serde_json::json!(["atlas", "UML", "BPMN", "ER", "editing"]),
        ),
        (
            "ElementTypeDefinition",
            serde_json::json!(["atlas", "UML", "ER", "editing"]),
        ),
        (
            "AttributeDefinition",
            serde_json::json!(["UML", "ER", "editing"]),
        ),
        (
            "RelationshipDefinition",
            serde_json::json!(["atlas", "UML", "BPMN", "ER", "editing"]),
        ),
        (
            "NotationProfile",
            serde_json::json!(["atlas", "UML", "BPMN", "ER"]),
        ),
        ("NodeRule", serde_json::json!(["UML"])),
        ("ProjectionInputs", serde_json::json!(["UML", "ER"])),
        (
            "EmbeddingElement",
            serde_json::json!(["atlas", "UML", "ER", "editing"]),
        ),
        (
            "CodeLocation",
            serde_json::json!(["atlas", "UML", "coverage", "traces"]),
        ),
    ] {
        if let Some(properties) = schema
            .get_mut("$defs")
            .and_then(|defs| defs.get_mut(definition))
            .and_then(|value| value.get_mut("properties"))
            .and_then(|value| value.as_object_mut())
        {
            for property in properties.values_mut() {
                if !property.is_object() {
                    *property = serde_json::json!({"allOf":[property.clone()]});
                }
                property["x-atlas-views"] = views.clone();
            }
        }
    }
    for (field, views) in [
        ("schemaVersion", all.clone()),
        ("snapshot", all),
        (
            "elements",
            serde_json::json!(["atlas", "UML", "ER", "editing"]),
        ),
        (
            "notationProfile",
            serde_json::json!(["atlas", "UML", "BPMN", "ER"]),
        ),
    ] {
        schema["properties"][field]["x-atlas-views"] = views;
    }
    for (definition, field, views) in [
        (
            "Snapshot",
            "methodology",
            vec!["atlas", "UML", "BPMN", "ER", "editing"],
        ),
        (
            "Snapshot",
            "relationships",
            vec![
                "atlas", "UML", "BPMN", "ER", "coverage", "traces", "editing",
            ],
        ),
        (
            "Snapshot",
            "revision",
            vec![
                "atlas", "UML", "BPMN", "ER", "coverage", "traces", "editing",
            ],
        ),
        ("EmbeddingElement", "projection", vec!["UML", "ER"]),
        (
            "EmbeddingElement",
            "codeLocations",
            vec!["atlas", "UML", "coverage", "traces"],
        ),
    ] {
        let property = &mut schema["$defs"][definition]["properties"][field];
        if !property.is_object() {
            *property = serde_json::json!({"allOf":[property.clone()]});
        }
        property["x-atlas-views"] = serde_json::json!(views);
    }
    if std::env::args().any(|arg| arg == "--patch") {
        let mut patch = serde_json::to_value(schemars::schema_for!(
            viz_core::embedding::WriteAcknowledgement
        ))?;
        patch["$id"] = serde_json::json!("https://spec-editor.local/contracts/atlas/patch-v2");
        println!("{}", serde_json::to_string_pretty(&patch)?);
        return Ok(());
    }
    println!("{}", serde_json::to_string_pretty(&schema)?);
    Ok(())
}
