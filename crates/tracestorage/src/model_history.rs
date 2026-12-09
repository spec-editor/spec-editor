//! Verified model history. This algorithm depends only on Backend; file loading,
//! ownership, storage codecs and publication scheduling belong to its caller.
use crate::{Result, backend::*};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet, HashMap};
pub mod timeline;

// v2 changes admission of first deletions. Rebuild derived rows rather than
// silently retaining v1 rejections behind an already-advanced cursor.
pub const PROJECTION: &str = "model_history_v2";
pub const VERSIONS: &str = "model_history.v2.versions";
pub const METADATA: &str = "model_history.v2.metadata";
const BASES: &str = "model_history.v2.implicit_bases";
const LOOKUP: &str = "model_history.v2.version_lookup";
const RUNS: &str = "model_history.v2.runs";
const ANNOTATIONS: &str = "model_history.v2.annotations";

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct Counts {
    pub accepted: u64,
    pub foreign: u64,
    pub chain_break: u64,
    pub before_missing: u64,
    pub before_null: u64,
    pub invalid: u64,
    pub rebased: u64,
    pub tombstones: u64,
    pub annotations: u64,
    pub implicit_bases: u64,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Version {
    pub element_id: String,
    pub version: u64,
    pub seq: i64,
    pub ts: Value,
    pub action: String,
    pub path: Value,
    pub status: Value,
    pub agent: Value,
    pub run_id: Value,
    pub reason: Value,
    pub before_hash: Option<String>,
    pub after_hash: Option<String>,
    pub deleted: bool,
    pub attempted_id: Value,
}
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct State {
    pub heads: BTreeMap<String, Version>,
    pub counts: Counts,
    pub first_hashed_seq: Option<i64>,
    pub annotation_kinds: BTreeSet<String>,
}
fn encode<T: Serialize>(value: &T) -> Result<Value> {
    serde_json::to_value(value).map_err(|e| e.to_string())
}
fn decode<T: serde::de::DeserializeOwned>(value: Value) -> Result<T> {
    serde_json::from_value(value).map_err(|e| e.to_string())
}
fn row(collection: &str, key: String, seq: i64, value: Value) -> ProjectionRow {
    ProjectionRow {
        collection: collection.into(),
        key,
        seq,
        value,
    }
}
fn tuple_key(id: &str, value: &Value) -> String {
    json!([id, value]).to_string()
}
fn hash(value: &Value) -> Option<String> {
    value
        .as_str()
        .filter(|s| {
            s.len() == 64
                && s.bytes()
                    .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
        })
        .map(str::to_owned)
}
fn has_text(backend: &dyn Backend, cache: &mut HashMap<String, bool>, sha: &str) -> Result<bool> {
    if let Some(exists) = cache.get(sha) {
        return Ok(*exists);
    }
    // A corrupt blob is a hard error, not evidence that the text never existed.
    let exists = backend
        .blob_aliases("blobs", sha)?
        .iter()
        .any(|suffix| suffix == ".md")
        && backend.get_blob(sha)?.is_some();
    cache.insert(sha.into(), exists);
    Ok(exists)
}
fn inherited(payload: &Value, field: &str, previous: Option<&Version>) -> Value {
    payload.get(field).cloned().unwrap_or_else(|| {
        previous.map_or(Value::Null, |v| {
            if field == "path" {
                v.path.clone()
            } else {
                v.status.clone()
            }
        })
    })
}

fn change(
    backend: &dyn Backend,
    state: &mut State,
    event: &Value,
    payload: &Value,
    rows: &mut Vec<ProjectionRow>,
    cache: &mut HashMap<String, bool>,
) -> Result<()> {
    let Some(id) = payload["element_id"].as_str().filter(|s| !s.is_empty()) else {
        state.counts.invalid += 1;
        rows.push(row(
            METADATA,
            format!("@invalid:{}", event["seq"]),
            event["seq"].as_i64().unwrap(),
            json!({"seq":event["seq"],"class":"invalid","reason":"missing element_id"}),
        ));
        return Ok(());
    };
    let seq = event["seq"]
        .as_i64()
        .ok_or("History event lacks an integer sequence")?;
    let action = payload["action"].as_str().unwrap_or("unknown");
    let before = hash(&payload["before_hash"]);
    let after = hash(&payload["after_hash"]);
    let head = state.heads.get(id);
    let mut class = "accepted";
    if !matches!(action, "created" | "updated" | "merged" | "deleted") {
        class = "invalid";
    } else if action == "deleted" {
        // A first deletion can prove its pre-delete text without a prior event.
        // It establishes an explicitly unverified base; the tombstone has no text.
        if head.is_some_and(|h| h.deleted) {
            class = "foreign";
        } else if !payload
            .as_object()
            .is_some_and(|p| p.contains_key("before_hash"))
        {
            class = "before-missing";
        } else if payload["before_hash"].is_null() {
            class = "before-null";
        } else if before.is_none()
            || head.is_some_and(|h| before != h.after_hash)
            || !payload["after_hash"].is_null()
        {
            class = "chain-break";
        } else if !has_text(
            backend,
            cache,
            before.as_deref().ok_or("Invalid deletion hash")?,
        )? {
            class = "foreign";
        }
    } else if after.is_none() || !has_text(backend, cache, after.as_deref().unwrap())? {
        class = "foreign";
    } else if !payload
        .as_object()
        .is_some_and(|p| p.contains_key("before_hash"))
    {
        class = "before-missing";
    } else if let Some(head) = head {
        if head.deleted {
            if action != "created" || !payload["before_hash"].is_null() {
                class = "chain-break";
            }
        } else if payload["before_hash"].is_null() {
            class = "before-null";
        } else if before != head.after_hash {
            class = "chain-break";
        }
    }
    let version = Version {
        element_id: id.into(),
        version: head.map_or(1, |h| h.version + 1),
        seq,
        ts: event["ts"].clone(),
        action: action.into(),
        path: inherited(payload, "path", head),
        status: inherited(payload, "status", head),
        agent: event["agent"].clone(),
        run_id: event["run_id"].clone(),
        reason: payload["reason"].clone(),
        before_hash: before,
        after_hash: after,
        deleted: action == "deleted",
        attempted_id: payload["attempted_id"].clone(),
    };
    let mut value = encode(&version)?;
    value["class"] = class.into();
    if class != "accepted" {
        value["version"] = Value::Null;
        match class {
            "foreign" => state.counts.foreign += 1,
            "chain-break" => state.counts.chain_break += 1,
            "before-missing" => state.counts.before_missing += 1,
            "before-null" => state.counts.before_null += 1,
            _ => state.counts.invalid += 1,
        }
        rows.push(row(METADATA, id.into(), seq, value));
        return Ok(());
    }
    if version.deleted && head.is_none() {
        let mut base = encode(&version)?;
        base["version"] = json!(0);
        base["action"] = json!("implicit-base");
        base["implicit_base"] = json!(true);
        base["unverified_before_seq"] = json!(seq);
        base["before_hash"] = Value::Null;
        base["after_hash"] = json!(version.before_hash);
        base["deleted"] = json!(false);
        // No earlier timestamp, author or run was observed for this text.
        for field in ["ts", "agent", "run_id", "reason", "attempted_id"] {
            base[field] = Value::Null;
        }
        rows.push(row(BASES, id.into(), seq, base));
        state.counts.implicit_bases += 1;
    }
    state.counts.accepted += 1;
    state.counts.tombstones += u64::from(version.deleted);
    state.counts.rebased += u64::from(version.reason == "rebased");
    state.first_hashed_seq.get_or_insert(seq);
    rows.push(row(VERSIONS, id.into(), seq, value));
    rows.push(row(
        LOOKUP,
        tuple_key(id, &json!(version.version)),
        seq,
        json!({"seq":seq}),
    ));
    rows.push(row(
        RUNS,
        tuple_key(id, &version.run_id),
        seq,
        json!({"element_id":id,"version":version.version}),
    ));
    state.heads.insert(id.into(), version);
    Ok(())
}

/// Publish bounded seq pages atomically. A page never splits a bulk event.
/// Caller must hold its owning-process write authorization. Readers never fold.
pub fn fold(backend: &dyn Backend) -> Result<ProjectionState> {
    let through = backend.journal_head()?;
    let existing = backend.projection_state(PROJECTION)?;
    let mut cursor = existing.as_ref().map_or(0, |s| s.seq);
    if cursor > through {
        return Err("History journal moved behind its committed cursor".into());
    }
    let mut state: State = existing
        .as_ref()
        .map_or(Ok(State::default()), |s| decode(s.value.clone()))?;
    let mut previous = existing.as_ref().map(|s| s.seq);
    let mut kinds = vec!["element/changed".into(), "status/transition".into()];
    kinds.extend(
        backend
            .journal_kinds()?
            .into_iter()
            .filter(|k| k.starts_with("relationship/")),
    );
    let mut cache = HashMap::new();
    loop {
        let events = backend.tail_events(&TailQuery {
            after: cursor,
            through,
            kinds: Some(kinds.clone()),
            limit: 512,
        })?;
        let mut rows = vec![];
        if events.is_empty() {
            cursor = through;
        }
        for event in &events {
            let seq = event["seq"].as_i64().ok_or("History event lacks seq")?;
            if seq <= cursor {
                return Err("History tail is not strictly sequence ordered".into());
            }
            cursor = seq;
            let payload = &event["payload"];
            if event["kind"] == "element/changed" {
                if let Some(changes) = payload["changes"].as_array() {
                    let mut ids = BTreeSet::new();
                    for item in changes {
                        if !ids.insert(item["element_id"].as_str()) {
                            return Err("Duplicate element in bulk history change".into());
                        }
                        change(backend, &mut state, event, item, &mut rows, &mut cache)?;
                    }
                } else {
                    change(backend, &mut state, event, payload, &mut rows, &mut cache)?;
                }
            } else {
                let mut ids = BTreeSet::new();
                if let Some(id) = payload["element_id"].as_str() {
                    ids.insert(id);
                }
                if let Some(id) = payload["source_id"].as_str() {
                    ids.insert(id);
                }
                if let Some(elements) = event["elements"].as_array() {
                    ids.extend(elements.iter().filter_map(Value::as_str));
                }
                for id in ids {
                    // Only metadata required for who/why. No element text or full payload copy.
                    let mut annotation = json!({"seq":seq,"ts":event["ts"],"kind":event["kind"],
                        "element_id":id,"run_id":event["run_id"],"agent":event["agent"],"details":{}});
                    for key in [
                        "by",
                        "reason",
                        "old_status",
                        "new_status",
                        "target_id",
                        "relationship_type",
                        "role",
                        "verdict",
                        "attempted_id",
                        "caused_by",
                    ] {
                        if let Some(value) = payload.get(key) {
                            annotation["details"][key] = value.clone();
                        }
                    }
                    rows.push(row(
                        ANNOTATIONS,
                        tuple_key(id, &event["run_id"]),
                        seq,
                        annotation,
                    ));
                    state.counts.annotations += 1;
                }
                if let Some(kind) = event["kind"].as_str() {
                    state.annotation_kinds.insert(kind.into());
                }
            }
        }
        if previous != Some(cursor) {
            backend.commit_projection(&ProjectionCommit {
                name: PROJECTION.into(),
                previous,
                state: ProjectionState {
                    seq: cursor,
                    value: encode(&state)?,
                },
                rows,
                checkpoints: vec![],
            })?;
            previous = Some(cursor);
        }
        if events.is_empty() || cursor == through {
            return Ok(ProjectionState {
                seq: cursor,
                value: encode(&state)?,
            });
        }
    }
}

pub fn state(backend: &dyn Backend) -> Result<ProjectionState> {
    backend
        .projection_state(PROJECTION)?
        .ok_or_else(|| "Model history has not been initialized by its owner".into())
}
pub fn rows(
    backend: &dyn Backend,
    collection: &str,
    key: Option<String>,
    through: i64,
) -> Result<Vec<ProjectionRow>> {
    let mut result = vec![];
    let mut after = None;
    loop {
        let page = backend.projection_rows(&RowQuery {
            collection: collection.into(),
            key: key.clone(),
            after,
            through,
            limit: 2048,
            reverse: false,
        })?;
        if page.is_empty() {
            return Ok(result);
        }
        let last = page.last().unwrap();
        after = Some(RowCursor {
            seq: last.seq,
            key: last.key.clone(),
        });
        result.extend(page);
    }
}
pub fn element_history(backend: &dyn Backend, id: &str, limit: usize) -> Result<Value> {
    if limit == 0 || limit > 8192 {
        return Err("History limit must be 1..8192".into());
    }
    let state = state(backend)?;
    let read = |collection: &str| {
        backend
            .projection_rows(&RowQuery {
                collection: collection.into(),
                key: Some(id.into()),
                after: None,
                through: state.seq,
                limit,
                reverse: true,
            })
            .map(|v| v.into_iter().map(|r| r.value).collect::<Vec<_>>())
    };
    let mut versions = read(VERSIONS)?;
    if versions.len() < limit {
        versions.extend(read(BASES)?.into_iter().take(limit - versions.len()));
    }
    let mut annotations: HashMap<String, Value> = HashMap::new();
    for version in &mut versions {
        let run = &version["run_id"];
        let attached = if run.is_null() {
            json!([])
        } else {
            let key = tuple_key(id, run);
            if let Some(found) = annotations.get(&key) {
                found.clone()
            } else {
                let found = json!(
                    rows(backend, ANNOTATIONS, Some(key.clone()), state.seq)?
                        .into_iter()
                        .map(|r| r.value)
                        .collect::<Vec<_>>()
                );
                annotations.insert(key, found.clone());
                found
            }
        };
        version["annotations"] = attached;
        version["annotation_scope"] = "element-run".into();
    }
    let unattributed = backend.projection_rows(&RowQuery {
        collection: ANNOTATIONS.into(),
        key: Some(tuple_key(id, &Value::Null)),
        after: None,
        through: state.seq,
        limit,
        reverse: true,
    })?;
    Ok(
        json!({"element_id":id,"last_seq":state.seq,"versions":versions,"metadata":read(METADATA)?,
        "unattributed_annotations":unattributed.into_iter().map(|r|r.value).collect::<Vec<_>>()}),
    )
}
pub fn element_version(backend: &dyn Backend, id: &str, version: u64) -> Result<Option<Value>> {
    let state = state(backend)?;
    if version == 0 {
        let bases = backend.projection_rows(&RowQuery {
            collection: BASES.into(),
            key: Some(id.into()),
            after: None,
            through: state.seq,
            limit: 1,
            reverse: false,
        })?;
        if let Some(base) = bases.into_iter().next() {
            let mut value = base.value;
            let hash = value["after_hash"]
                .as_str()
                .ok_or("Implicit base lacks hash")?;
            let bytes = backend
                .get_blob(hash)?
                .ok_or("Implicit base text is missing")?;
            value["text"] = String::from_utf8(bytes).map_err(|e| e.to_string())?.into();
            return Ok(Some(value));
        }
        return Ok(None);
    }
    let lookup = backend.projection_rows(&RowQuery {
        collection: LOOKUP.into(),
        key: Some(tuple_key(id, &json!(version))),
        after: None,
        through: state.seq,
        limit: 1,
        reverse: false,
    })?;
    let Some(found) = lookup.first() else {
        return Ok(None);
    };
    let mut values = backend.projection_rows(&RowQuery {
        collection: VERSIONS.into(),
        key: Some(id.into()),
        after: None,
        through: found.seq,
        limit: 1,
        reverse: true,
    })?;
    let mut value = values.pop().ok_or("Missing indexed history version")?.value;
    if value["deleted"] == true {
        value["text"] = Value::Null;
    } else {
        let hash = value["after_hash"]
            .as_str()
            .ok_or("Accepted version lacks hash")?;
        let bytes = backend
            .get_blob(hash)?
            .ok_or("Accepted version text disappeared")?;
        value["text"] = String::from_utf8(bytes)
            .map_err(|_| "Element version text is not UTF-8")?
            .into();
    }
    let annotations = if value["run_id"].is_null() {
        vec![]
    } else {
        rows(
            backend,
            ANNOTATIONS,
            Some(tuple_key(id, &value["run_id"])),
            state.seq,
        )?
    };
    value["annotations"] = json!(annotations.into_iter().map(|r| r.value).collect::<Vec<_>>());
    value["annotation_scope"] = "element-run".into();
    Ok(Some(value))
}

#[cfg(test)]
mod tests;
