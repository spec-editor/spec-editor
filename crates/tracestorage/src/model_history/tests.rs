use super::*;
use crate::storage::Store;
use std::path::{Path, PathBuf};

fn fixture() -> (PathBuf, EmbeddedBackend) {
    let root = std::env::temp_dir().join(format!(
        "model-history-{}-{}",
        std::process::id(),
        crate::next_generation()
    ));
    let store = Store::create(&root).unwrap();
    store.initialize_history().unwrap();
    store.finish_migration().unwrap();
    drop(store);
    let backend = EmbeddedBackend::open(&root).unwrap();
    (root, backend)
}
fn append(root: &Path, seq: i64, kind: &str, payload: Value, run: Value) {
    let mut store = Store::open(root).unwrap();
    store
        .import_journal(
            json!({"seq":seq,"ts":if seq==2 {"2020-01-01T00:00:00Z"}else{"2026-01-01T00:00:00Z"},
        "kind":kind,"payload":payload,"agent":"test","run_id":run,"elements":[]}),
            "fixture",
            seq % 2 == 0,
            "",
        )
        .unwrap();
    store.finish_migration().unwrap();
}
fn text(backend: &dyn Backend, body: &str) -> String {
    backend.put_blob("blobs", ".md", body.as_bytes()).unwrap()
}
fn change(id: &str, action: &str, before: Value, after: Value) -> Value {
    json!({"element_id":id,"action":action,"before_hash":before,"after_hash":after,
        "path":format!("data/{id}.md"),"status":"draft"})
}
#[test]
fn first_deletion_with_text_has_an_unverified_base_and_textless_tombstone() {
    let (root, backend) = fixture();
    let a = text(&backend, "known");
    append(
        &root,
        1,
        "element/changed",
        change("other", "created", Value::Null, json!(a)),
        Value::Null,
    );
    let deleted = text(&backend, "---\nid: OLD\n---\npre-delete\n");
    append(
        &root,
        3,
        "element/changed",
        change("OLD", "deleted", json!(deleted), Value::Null),
        json!("delete-run"),
    );
    append(
        &root,
        4,
        "element/changed",
        change("fixture", "deleted", json!("0".repeat(64)), Value::Null),
        Value::Null,
    );
    let folded: State = decode(fold(&backend).unwrap().value).unwrap();
    assert_eq!(folded.counts.accepted, 2);
    assert_eq!(folded.counts.implicit_bases, 1);
    assert_eq!(folded.counts.tombstones, 1);
    assert_eq!(folded.counts.foreign, 1);
    let base = element_version(&backend, "OLD", 0).unwrap().unwrap();
    assert_eq!(base["implicit_base"], true);
    assert_eq!(base["unverified_before_seq"], 3);
    assert_eq!(base["text"], "---\nid: OLD\n---\npre-delete\n");
    assert!(base["agent"].is_null());
    let tombstone = element_version(&backend, "OLD", 1).unwrap().unwrap();
    assert_eq!(tombstone["deleted"], true);
    assert!(tombstone["text"].is_null());
    assert_eq!(
        element_history(&backend, "OLD", 10).unwrap()["versions"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    timeline::checkpoint(&backend, Some(vec![]), 4096).unwrap();
    let earlier = timeline::state_at(&backend, Some(2), None).unwrap();
    let old = earlier["elements"]
        .as_array()
        .unwrap()
        .iter()
        .find(|e| e["element_id"] == "OLD")
        .unwrap();
    assert_eq!(old["version"], 0);
    assert_eq!(old["unverified_before_seq"], 3);
    assert!(
        !timeline::state_at(&backend, Some(3), None).unwrap()["elements"]
            .as_array()
            .unwrap()
            .iter()
            .any(|e| e["element_id"] == "OLD")
    );
    append(
        &root,
        5,
        "element/changed",
        change("OLD", "created", Value::Null, json!(a)),
        Value::Null,
    );
    fold(&backend).unwrap();
    assert_eq!(
        element_version(&backend, "OLD", 2).unwrap().unwrap()["action"],
        "created"
    );
}

#[test]
fn verified_tombstone_recreation_and_merged_survivor_are_versions() {
    let (root, backend) = fixture();
    let a = text(&backend, "a");
    let b = text(&backend, "b");
    let c = text(&backend, "c");
    append(
        &root,
        1,
        "element/changed",
        change("E", "created", Value::Null, json!(a)),
        json!("r"),
    );
    append(
        &root,
        2,
        "element/changed",
        change("E", "updated", json!(a), json!(b)),
        json!("r"),
    );
    append(
        &root,
        3,
        "element/changed",
        change("E", "deleted", json!(b), Value::Null),
        json!("r"),
    );
    append(
        &root,
        4,
        "element/changed",
        change("E", "created", Value::Null, json!(a)),
        json!("r2"),
    );
    let mut merged = change("E", "merged", json!(a), json!(c));
    merged["attempted_id"] = json!("discarded");
    append(&root, 5, "element/changed", merged, json!("r2"));
    let folded = fold(&backend).unwrap();
    let state: State = decode(folded.value.clone()).unwrap();
    assert_eq!(state.counts.accepted, 5);
    assert_eq!(state.counts.tombstones, 1);
    let deleted = element_version(&backend, "E", 3).unwrap().unwrap();
    assert_eq!(deleted["deleted"], true);
    assert!(deleted["text"].is_null());
    assert_eq!(deleted["path"], "data/E.md");
    assert_eq!(
        element_version(&backend, "E", 5).unwrap().unwrap()["attempted_id"],
        "discarded"
    );
    assert_eq!(
        element_version(&backend, "E", 5).unwrap().unwrap()["text"],
        "c"
    );
    assert!(element_version(&backend, "discarded", 1).unwrap().is_none());
    assert_eq!(fold(&backend).unwrap().value, folded.value);
    assert_eq!(
        backend.sequence_at("2021-01-01T00:00:00Z", 5).unwrap(),
        Some(2)
    );
}
#[test]
fn rejected_events_remain_metadata_and_never_advance_chain() {
    let (root, backend) = fixture();
    let a = text(&backend, "a");
    let b = text(&backend, "b");
    let absent = "0".repeat(64);
    let changes = [
        change("E", "created", Value::Null, json!(a)),
        change("E", "updated", json!(a), json!(absent)),
        change("E", "updated", json!(b), json!(b)),
        change("E", "deleted", Value::Null, Value::Null),
        change("foreign", "deleted", json!(absent), Value::Null),
        {
            let mut v = change("E", "updated", json!(a), json!(b));
            v.as_object_mut().unwrap().remove("before_hash");
            v
        },
        {
            let mut v = change("E", "updated", json!(a), json!(b));
            v["reason"] = json!("rebased");
            v
        },
    ];
    for (i, p) in changes.into_iter().enumerate() {
        append(&root, i as i64 + 1, "element/changed", p, Value::Null);
    }
    let s: State = decode(fold(&backend).unwrap().value).unwrap();
    assert_eq!(
        (
            s.counts.accepted,
            s.counts.foreign,
            s.counts.chain_break,
            s.counts.before_missing,
            s.counts.before_null,
            s.counts.rebased
        ),
        (2, 2, 1, 1, 1, 1)
    );
    assert_eq!(s.heads["E"].after_hash, Some(b));
    assert_eq!(
        element_history(&backend, "E", 10).unwrap()["metadata"]
            .as_array()
            .unwrap()
            .len(),
        4
    );
}
#[test]
fn cold_tail_and_bulk_events_preserve_all_ids_and_run_annotations() {
    let (root, backend) = fixture();
    let a = text(&backend, "a");
    let b = text(&backend, "b");
    append(
        &root,
        1,
        "status/transition",
        json!({"element_id":"E","reason":"review","new_status":"reviewed"}),
        json!("r"),
    );
    append(
        &root,
        2,
        "element/changed",
        change("E", "created", Value::Null, json!(a)),
        json!("r"),
    );
    fold(&backend).unwrap();
    append(
        &root,
        3,
        "relationship/reverified",
        json!({"source_id":"E","target_id":"F","reason":"test"}),
        json!("r"),
    );
    append(
        &root,
        4,
        "element/changed",
        json!({"changes":[change("E","updated",json!(a),json!(b)),change("F","created",Value::Null,json!(a))]}),
        json!("r"),
    );
    let tail = fold(&backend).unwrap();
    assert_eq!(
        element_version(&backend, "E", 2).unwrap().unwrap()["annotations"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert_eq!(
        element_version(&backend, "F", 1).unwrap().unwrap()["seq"],
        4
    );
    let state: State = decode(tail.value).unwrap();
    assert_eq!(state.counts.accepted, 3);
    assert!(state.annotation_kinds.contains("relationship/reverified"));
    let (cold_root, cold_backend) = fixture();
    text(&cold_backend, "a");
    text(&cold_backend, "b");
    for event in backend
        .tail_events(&TailQuery {
            after: 0,
            through: 4,
            kinds: None,
            limit: 10,
        })
        .unwrap()
    {
        append(
            &cold_root,
            event["seq"].as_i64().unwrap(),
            event["kind"].as_str().unwrap(),
            event["payload"].clone(),
            event["run_id"].clone(),
        );
    }
    assert_eq!(fold(&cold_backend).unwrap().value, encode(&state).unwrap());
}
#[test]
fn duplicate_bulk_id_refuses_atomic_publication() {
    let (root, backend) = fixture();
    let a = text(&backend, "a");
    append(
        &root,
        1,
        "element/changed",
        json!({"changes":[change("E","created",Value::Null,json!(a)),change("E","updated",json!(a),json!(a))]}),
        Value::Null,
    );
    assert!(fold(&backend).unwrap_err().contains("Duplicate"));
    assert!(backend.projection_state(PROJECTION).unwrap().is_none());
}

#[test]
fn missing_run_does_not_invent_an_annotation_correlation() {
    let (root, backend) = fixture();
    let a = text(&backend, "a");
    append(
        &root,
        1,
        "element/changed",
        change("E", "created", Value::Null, json!(a)),
        Value::Null,
    );
    append(
        &root,
        2,
        "status/transition",
        json!({"element_id":"E","reason":"no known run"}),
        Value::Null,
    );
    fold(&backend).unwrap();
    assert_eq!(
        element_version(&backend, "E", 1).unwrap().unwrap()["annotations"],
        json!([])
    );
    assert_eq!(
        element_history(&backend, "E", 10).unwrap()["unattributed_annotations"]
            .as_array()
            .unwrap()
            .len(),
        1
    );
}

#[test]
fn unrelated_unfolded_events_do_not_block_readonly_state_at() {
    let (root, backend) = fixture();
    let a = text(&backend, "a");
    append(
        &root,
        1,
        "element/changed",
        change("E", "created", Value::Null, json!(a)),
        Value::Null,
    );
    fold(&backend).unwrap();
    timeline::checkpoint(&backend, Some(vec![]), 128).unwrap();
    append(&root, 2, "task/end", json!({"outcome":"done"}), Value::Null);
    let result = timeline::state_at(&backend, None, Some("2021-01-01T00:00:00Z")).unwrap();
    assert_eq!(result["seq"], 2);
    assert_eq!(result["elements"][0]["hash"], a);
    assert_eq!(
        backend.projection_state(PROJECTION).unwrap().unwrap().seq,
        1
    );
    append(
        &root,
        3,
        "element/changed",
        change("E", "updated", json!(a), json!(a)),
        Value::Null,
    );
    assert!(
        timeline::state_at(&backend, Some(3), None)
            .unwrap_err()
            .contains("unapplied")
    );
}

#[test]
fn checkpoints_replay_status_relationships_and_exclude_tombstones() {
    let (root, backend) = fixture();
    let a = text(&backend, "---\nid: E\nstatus: draft\n---\nhello\n");
    let b = text(
        &backend,
        "---\nid: E\nstatus: reviewed\nrelationships:\n  uses: [F]\n---\nhello\n",
    );
    let untouched = text(&backend, "---\nid: U\n---\nunchanged\n");
    append(
        &root,
        1,
        "element/changed",
        change("E", "created", Value::Null, json!(a)),
        json!("r"),
    );
    append(
        &root,
        2,
        "element/changed",
        change("E", "updated", json!(a), json!(b)),
        json!("r"),
    );
    append(
        &root,
        3,
        "element/changed",
        change("E", "deleted", json!(b), Value::Null),
        json!("r"),
    );
    fold(&backend).unwrap();
    timeline::checkpoint(
        &backend,
        Some(vec![timeline::ElementRef {
            element_id: "U".into(),
            path: json!("data/U.md"),
            hash: untouched,
            version: None,
            unverified_before_seq: None,
            path_inferred: false,
        }]),
        2,
    )
    .unwrap();
    let before = timeline::state_at(&backend, Some(0), None).unwrap();
    assert_eq!(before["status"], "before-history");
    let first = timeline::state_at(&backend, Some(1), None).unwrap();
    assert_eq!(first["elements"][0]["hash"], a);
    assert_eq!(first["elements"][1]["unverified_before_seq"], 3);
    let second = timeline::state_at(&backend, None, Some("2021-01-01T00:00:00Z")).unwrap();
    assert_eq!(second["seq"], 2);
    assert_eq!(second["elements"][0]["hash"], b);
    assert_eq!(second["replayed_versions"], 0);
    let deleted = timeline::state_at(&backend, Some(3), None).unwrap();
    assert_eq!(deleted["elements"].as_array().unwrap().len(), 1);
    assert_eq!(deleted["elements"][0]["element_id"], "U");
    append(
        &root,
        4,
        "element/changed",
        change("E", "created", Value::Null, json!(a)),
        json!("r2"),
    );
    fold(&backend).unwrap();
    timeline::checkpoint(&backend, None, 2).unwrap();
    assert_eq!(
        timeline::state_at(&backend, Some(4), None).unwrap()["elements"]
            .as_array()
            .unwrap()
            .len(),
        2
    );
    assert_eq!(timeline::state_at(&backend, Some(1), None).unwrap(), first);
    assert!(timeline::state_at(&backend, Some(5), None).is_err());
}
