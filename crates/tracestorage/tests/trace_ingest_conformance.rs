//! Conformance tests for the language-agnostic runtime trace ingest protocol.
//!
//! @implements COM-3160

use serde_json::{Value, json};
use std::collections::HashMap;
use tracestorage::{
    receiver_transport::{
        HTTP_INGEST_CONTRACT_PATH, HTTP_INGEST_PATH, HTTP_INGEST_SHORT_PATH,
        TRACE_INGEST_SCHEMA_VERSION, parse_trace_ingest_payload, trace_ingest_contract,
        validate_trace_ingest_schema_version,
    },
    storage::Store,
};

#[test]
fn trace_ingest_conformance_fixture_parser_and_store() {
    let raw_fixture = include_str!("trace_ingest_conformance.json");
    let fixture: Value =
        serde_json::from_str(raw_fixture).expect("conformance fixture must be valid JSON");
    let contract = trace_ingest_contract();
    let contract_json = serde_json::to_value(&contract).expect("serialize contract descriptor");

    assert_eq!(
        fixture["schema_version"].as_u64(),
        Some(u64::from(TRACE_INGEST_SCHEMA_VERSION))
    );
    assert_eq!(
        fixture["supported_schema_versions"],
        contract_json["supported_schema_versions"]
    );
    assert_eq!(fixture["component"].as_str(), Some("COM-3160"));
    assert_eq!(contract.component, "COM-3160");
    assert_eq!(
        fixture["endpoints"]["canonical"].as_str(),
        Some(HTTP_INGEST_PATH)
    );
    assert_eq!(
        fixture["endpoints"]["short"].as_str(),
        Some(HTTP_INGEST_SHORT_PATH)
    );
    assert_eq!(
        fixture["endpoints"]["contract"].as_str(),
        Some(HTTP_INGEST_CONTRACT_PATH)
    );
    assert_eq!(fixture["endpoints"], contract_json["endpoints"]);
    assert_eq!(fixture["storage_target"], contract_json["storage_target"]);
    assert_eq!(fixture["limits"], contract_json["limits"]);
    assert_eq!(
        fixture["canonical_event_fields"],
        contract_json["canonical_event_fields"]
    );

    assert_eq!(
        validate_trace_ingest_schema_version(None).expect("omitted defaults to current"),
        TRACE_INGEST_SCHEMA_VERSION
    );
    assert_eq!(
        validate_trace_ingest_schema_version(Some(&json!(TRACE_INGEST_SCHEMA_VERSION)))
            .expect("explicit current version"),
        TRACE_INGEST_SCHEMA_VERSION
    );
    for invalid in [json!(0), json!(99), json!("v1"), json!(true), json!(-1)] {
        assert!(
            validate_trace_ingest_schema_version(Some(&invalid)).is_err(),
            "expected schema_version {invalid} to be rejected"
        );
    }

    let element_id = fixture["element_id"]
        .as_str()
        .expect("fixture must specify element_id");
    let unique = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let root = std::env::temp_dir().join(format!(
        "trace-ingest-conformance-{}-{}",
        std::process::id(),
        unique
    ));
    let _ = std::fs::remove_dir_all(&root);
    let mut store = Store::create(&root).expect("create tracestorage store");
    store
        .sync_model(&[(element_id.to_owned(), None)])
        .expect("sync model leaf");
    store.finish_migration().expect("finish migration");

    let cases = fixture["cases"]
        .as_array()
        .expect("fixture must have cases array");
    assert!(!cases.is_empty());

    let mut committed_seqs: HashMap<String, Vec<i64>> = HashMap::new();

    for case in cases {
        let id = case["id"].as_str().expect("case id");
        let auth = case["auth"].as_str().unwrap_or("");
        let parser_expect_ok = case["parser_expect_ok"].as_bool().unwrap_or(true);
        let store_expect_ok = case["store_expect_ok"].as_bool().unwrap_or(false);

        let body_bytes: Vec<u8> = match &case["body"] {
            Value::String(s) => s.as_bytes().to_vec(),
            other => serde_json::to_vec(other).expect("serialize fixture body"),
        };

        let parsed = parse_trace_ingest_payload(&body_bytes);
        if !parser_expect_ok {
            assert!(
                parsed.is_err(),
                "case {id}: expected parse_trace_ingest_payload to fail"
            );
            continue;
        }
        let batch = parsed.unwrap_or_else(|e| panic!("case {id}: unexpected parse error: {e}"));
        let expected_schema_version = case["expected_schema_version"]
            .as_u64()
            .map(|v| v as u32)
            .unwrap_or(TRACE_INGEST_SCHEMA_VERSION);
        assert_eq!(
            batch.schema_version, expected_schema_version,
            "case {id}: schema_version mismatch"
        );

        // Auth-only rejection cases test HTTP auth, not Store persistence.
        if auth == "missing" || auth == "invalid" {
            continue;
        }

        let req_id = case["request_id_header"]
            .as_str()
            .map(str::to_owned)
            .or(batch.request_id)
            .unwrap_or_else(|| format!("fixture-{id}"));

        let store_res = store.append_operations_idempotent(&req_id, batch.events);
        if store_expect_ok {
            let persisted = store_res
                .unwrap_or_else(|e| panic!("case {id}: expected store persist to succeed: {e}"));
            if let Some(expected_accepted) = case["expected_accepted"].as_u64() {
                assert_eq!(
                    persisted.len() as u64,
                    expected_accepted,
                    "case {id}: accepted count mismatch"
                );
            }
            let seqs: Vec<i64> = persisted
                .iter()
                .map(|ev| ev["seq"].as_i64().expect("persisted event seq"))
                .collect();
            if let Some(orig_id) = case["idempotent_of"].as_str() {
                assert_eq!(
                    committed_seqs.get(orig_id),
                    Some(&seqs),
                    "case {id}: idempotent replay must return identical seqs"
                );
            } else {
                committed_seqs.insert(id.to_owned(), seqs);
            }
        } else {
            assert!(
                store_res.is_err(),
                "case {id}: expected store persist to fail"
            );
        }
    }

    let _ = std::fs::remove_dir_all(&root);
}
