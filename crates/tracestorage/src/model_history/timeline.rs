//! Historical checkpoints contain hash references, never a second current model.
use super::*;

pub const TIMELINE: &str = "model_history.timeline_v2";
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct ElementRef {
    pub element_id: String,
    pub path: Value,
    pub hash: String,
    pub version: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub unverified_before_seq: Option<i64>,
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub path_inferred: bool,
}
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Timeline {
    pub begins_at_seq: i64,
    pub migration_seq: i64,
    pub interval: u64,
    pub since_checkpoint: u64,
    pub unknown_before_first: BTreeMap<String, i64>,
}
fn apply(elements: &mut BTreeMap<String, ElementRef>, version: &Version) -> Result<()> {
    if version.deleted {
        elements.remove(&version.element_id);
    } else {
        elements.insert(
            version.element_id.clone(),
            ElementRef {
                element_id: version.element_id.clone(),
                path: version.path.clone(),
                hash: version
                    .after_hash
                    .clone()
                    .ok_or("Version lacks text hash")?,
                version: Some(version.version),
                unverified_before_seq: None,
                path_inferred: false,
            },
        );
    }
    Ok(())
}
fn load(
    backend: &dyn Backend,
    seq: i64,
    through: i64,
) -> Result<(BTreeMap<String, ElementRef>, i64, usize)> {
    let checkpoint = backend
        .projection_checkpoint(TIMELINE, seq)?
        .ok_or("History checkpoint missing")?;
    let mut elements: BTreeMap<String, ElementRef> = decode(checkpoint.value)?;
    let mut after = Some(RowCursor {
        seq: checkpoint.seq,
        key: String::new(),
    });
    let mut replayed = 0;
    loop {
        let page = backend.projection_rows(&RowQuery {
            collection: VERSIONS.into(),
            key: None,
            after,
            through: seq.min(through),
            limit: 2048,
            reverse: false,
        })?;
        if page.is_empty() {
            return Ok((elements, checkpoint.seq, replayed));
        }
        let last = page.last().unwrap();
        after = Some(RowCursor {
            seq: last.seq,
            key: last.key.clone(),
        });
        for row in page.into_iter().filter(|r| r.seq > checkpoint.seq) {
            apply(&mut elements, &decode(row.value)?)?;
            replayed += 1;
        }
    }
}
/// On initial migration only, baseline comes from the Rust loader's exact files.
/// Their raw text must already be in CAS. No synthetic event is emitted.
pub fn checkpoint(
    backend: &dyn Backend,
    baseline: Option<Vec<ElementRef>>,
    interval: u64,
) -> Result<ProjectionState> {
    if interval == 0 {
        return Err("Checkpoint interval must be positive".into());
    }
    let folded = state(backend)?;
    let history: State = decode(folded.value)?;
    let existing = backend.projection_state(TIMELINE)?;
    if let Some(old) = &existing {
        let timeline: Timeline = decode(old.value.clone())?;
        if timeline.interval != interval {
            return Err(
                "Checkpoint interval is immutable; rebuild derived history to change it".into(),
            );
        }
        if old.seq == folded.seq {
            return Ok(old.clone());
        }
    }
    let previous = existing.as_ref().map(|s| s.seq);
    let versions = if let Some(previous) = previous {
        let mut found = vec![];
        let mut after = Some(RowCursor {
            seq: previous,
            key: String::new(),
        });
        loop {
            let page = backend.projection_rows(&RowQuery {
                collection: VERSIONS.into(),
                key: None,
                after,
                through: folded.seq,
                limit: 2048,
                reverse: false,
            })?;
            if page.is_empty() {
                break;
            }
            let last = page.last().unwrap();
            after = Some(RowCursor {
                seq: last.seq,
                key: last.key.clone(),
            });
            found.extend(page.into_iter().filter(|r| r.seq > previous));
        }
        found
    } else {
        rows(backend, VERSIONS, None, folded.seq)?
    };
    let (mut timeline, mut elements, after, mut checkpoints) = if let Some(old) = &existing {
        let timeline: Timeline = decode(old.value.clone())?;
        let (elements, _, _) = load(backend, old.seq, old.seq)?;
        (timeline, elements, old.seq, vec![])
    } else {
        let begins = history
            .first_hashed_seq
            .ok_or("No accepted hashed history exists")?;
        let mut elements = BTreeMap::new();
        let mut baseline_ids = BTreeSet::new();
        for mut element in baseline.ok_or("Initial history needs a migration file baseline")? {
            if backend.get_blob(&element.hash)?.is_none() {
                return Err("Migration baseline text is missing".into());
            }
            if !baseline_ids.insert(element.element_id.clone()) {
                return Err("Duplicate baseline element id".into());
            }
            if !history.heads.contains_key(&element.element_id) {
                element.version = None;
                element.unverified_before_seq = Some(folded.seq);
                elements.insert(element.element_id.clone(), element);
            }
        }
        let mut first = BTreeSet::new();
        let mut unknown = BTreeMap::new();
        for row in &versions {
            let v: Version = decode(row.value.clone())?;
            if !first.insert(v.element_id.clone()) {
                continue;
            }
            if v.action == "created" {
                continue;
            }
            if let Some(hash) = &v.before_hash
                && backend.get_blob(hash)?.is_some()
            {
                elements.insert(
                    v.element_id.clone(),
                    ElementRef {
                        element_id: v.element_id,
                        path: v.path,
                        hash: hash.clone(),
                        version: v.deleted.then_some(0),
                        unverified_before_seq: Some(v.seq),
                        path_inferred: true,
                    },
                );
            } else {
                unknown.insert(v.element_id, v.seq);
            }
        }
        let initial = ProjectionState {
            seq: begins - 1,
            value: encode(&elements)?,
        };
        (
            Timeline {
                begins_at_seq: begins,
                migration_seq: folded.seq,
                interval,
                since_checkpoint: 0,
                unknown_before_first: unknown,
            },
            elements,
            begins - 1,
            vec![initial],
        )
    };
    // Group by event seq: checkpoints must never expose a partial 300-file rebase.
    let mut pending = versions.into_iter().filter(|r| r.seq > after).peekable();
    while let Some(row) = pending.next() {
        let seq = row.seq;
        apply(&mut elements, &decode(row.value)?)?;
        timeline.since_checkpoint += 1;
        while pending.peek().is_some_and(|r| r.seq == seq) {
            apply(&mut elements, &decode(pending.next().unwrap().value)?)?;
            timeline.since_checkpoint += 1;
        }
        if timeline.since_checkpoint >= interval {
            checkpoints.push(ProjectionState {
                seq,
                value: encode(&elements)?,
            });
            timeline.since_checkpoint = 0;
        }
    }
    let state = ProjectionState {
        seq: folded.seq,
        value: encode(&timeline)?,
    };
    backend.commit_projection(&ProjectionCommit {
        name: TIMELINE.into(),
        previous,
        state: state.clone(),
        rows: vec![],
        checkpoints,
    })?;
    Ok(state)
}
pub fn state_at(backend: &dyn Backend, seq: Option<i64>, ts: Option<&str>) -> Result<Value> {
    if seq.is_some() == ts.is_some() {
        return Err("Specify exactly one of seq or ts".into());
    }
    let published = match backend.projection_state(TIMELINE)? {
        Some(published) => published,
        None => {
            let history = state(backend)?;
            if history.value["first_hashed_seq"].is_null() {
                return Ok(
                    json!({"status":"empty-history","history_begins_at_seq":null,"elements":null}),
                );
            }
            return Err("History checkpoints not initialized".into());
        }
    };
    let timeline: Timeline = decode(published.value)?;
    let head = backend.journal_head()?;
    let seq = match seq {
        Some(seq) => seq,
        None => backend.sequence_at(ts.unwrap(), head)?.unwrap_or(0),
    };
    if seq < timeline.begins_at_seq {
        return Ok(
            json!({"status":"before-history","history_begins_at_seq":timeline.begins_at_seq,"seq":seq,"elements":null}),
        );
    }
    if seq > head {
        return Err(format!("Journal ends at seq {head}"));
    }
    if seq > published.seq
        && !backend
            .tail_events(&TailQuery {
                after: published.seq,
                through: seq,
                kinds: Some(vec!["element/changed".into()]),
                limit: 1,
            })?
            .is_empty()
    {
        return Err(format!(
            "History folded only through seq {}; unapplied element changes exist",
            published.seq
        ));
    }
    let (elements, checkpoint_seq, replayed) = load(backend, seq, published.seq)?;
    Ok(
        json!({"status":"ok","seq":seq,"history_begins_at_seq":timeline.begins_at_seq,
        "migration_seq":timeline.migration_seq,"checkpoint_seq":checkpoint_seq,"replayed_versions":replayed,
        "unknown_elements":timeline.unknown_before_first.into_iter().filter(|(_,first)|seq<*first).collect::<BTreeMap<_,_>>(),
        "elements":elements.into_values().collect::<Vec<_>>()}),
    )
}
