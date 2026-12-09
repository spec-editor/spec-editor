//! Source-mapped BPMN task/sequence-flow subset for the software scenario profile.
use crate::{Diagnostic, Snapshot};
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use ts_rs::TS;

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct BpmnTask {
    pub id: String,
    pub name: String,
    pub status: String,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct BpmnSequenceFlow {
    pub source_record_id: String,
    pub source: String,
    pub target: String,
    pub role: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub condition: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct BpmnProcess {
    pub id: String,
    pub name: String,
    pub tasks: Vec<BpmnTask>,
    pub flows: Vec<BpmnSequenceFlow>,
    pub diagnostics: Vec<Diagnostic>,
}

#[derive(Clone, Debug, Serialize, Deserialize, TS)]
#[serde(rename_all = "camelCase")]
pub struct BpmnDocument {
    pub profile_id: String,
    pub standard: String,
    pub source_revision: String,
    pub processes: Vec<BpmnProcess>,
    pub diagnostics: Vec<Diagnostic>,
}

fn diagnostic(code: &str, source: &str, message: &str) -> Diagnostic {
    Diagnostic {
        code: code.into(),
        source_path: source.into(),
        message: message.into(),
    }
}

pub fn compile_bpmn(snapshot: &Snapshot) -> BpmnDocument {
    let profile = crate::profiles::resolve(snapshot, None);
    compile_bpmn_with_profile(snapshot, profile.as_ref())
}
pub fn compile_bpmn_with_profile(
    snapshot: &Snapshot,
    profile: Option<&crate::embedding::NotationProfile>,
) -> BpmnDocument {
    let mut document = BpmnDocument {
        profile_id: "software-scenario-bpmn-v1".into(),
        standard: "BPMN 2.0.2 task/sequence-flow subset".into(),
        source_revision: snapshot.revision.clone(),
        processes: vec![],
        diagnostics: vec![],
    };
    if !crate::profiles::feature(profile, "bpmn") {
        return document;
    }
    let mut processes: BTreeMap<_, _> = snapshot
        .elements
        .iter()
        .filter(|e| e.aspect == "user_scenarios" && e.element_type == "detailed_scenario")
        .map(|e| {
            (
                e.id.clone(),
                BpmnProcess {
                    id: e.id.clone(),
                    name: e.title.clone(),
                    tasks: vec![],
                    flows: vec![],
                    diagnostics: vec![],
                },
            )
        })
        .collect();
    let mut owners = BTreeMap::new();
    for step in snapshot
        .elements
        .iter()
        .filter(|e| e.aspect == "user_scenarios" && e.element_type == "step")
    {
        let explicit = step
            .parent
            .as_ref()
            .filter(|id| processes.contains_key(*id));
        let claims: BTreeSet<_> = snapshot
            .elements
            .iter()
            .filter(|e| processes.contains_key(&e.id) && e.children.contains(&step.id))
            .map(|e| &e.id)
            .chain(snapshot.relationships.iter().filter_map(|r| {
                (r.relationship_type == "consists_of"
                    && r.target == step.id
                    && processes.contains_key(&r.source))
                .then_some(&r.source)
            }))
            .collect();
        let owner = explicit.or_else(|| (claims.len() == 1).then(|| *claims.first().unwrap()));
        if let Some(owner) = owner {
            owners.insert(step.id.clone(), owner.clone());
            processes.get_mut(owner).unwrap().tasks.push(BpmnTask {
                id: step.id.clone(),
                name: step.title.clone(),
                status: step.status.clone(),
            });
        } else {
            document.diagnostics.push(diagnostic(
                "bpmn_step_ownership",
                &step.id,
                "Step has no unique scenario owner; retained in the knowledge map",
            ));
        }
    }
    for record in snapshot
        .relationships
        .iter()
        .filter(|r| r.relationship_type == "next_step")
    {
        match (owners.get(&record.source), owners.get(&record.target)) {
            (Some(source), Some(target)) if source == target => {
                processes.get_mut(source).unwrap().flows.push(BpmnSequenceFlow {
                    source_record_id: record.id.clone(),
                    source: record.source.clone(),
                    target: record.target.clone(),
                    role: record.role.clone(),
                    condition: record.metadata["bpmn"]["condition"].as_str().map(str::to_owned),
                });
            }
            _ => document.diagnostics.push(diagnostic(
                "bpmn_invalid_sequence_flow",
                &record.source_ref,
                "Sequence flow requires two steps in the same process; source record remains inspectable",
            )),
        }
    }
    for process in processes.values_mut() {
        // Every declared same-process next_step is visible, including branches
        // and joins. Neither fan-out nor fan-in establishes gateway semantics.
        let mut pending: BTreeSet<_> = process.tasks.iter().map(|t| t.id.as_str()).collect();
        let mut components = 0;
        while let Some(start) = pending.pop_first() {
            components += 1;
            let mut queue = vec![start];
            while let Some(id) = queue.pop() {
                for flow in &process.flows {
                    let neighbor = if flow.source == id {
                        Some(flow.target.as_str())
                    } else if flow.target == id {
                        Some(flow.source.as_str())
                    } else {
                        None
                    };
                    if let Some(neighbor) = neighbor
                        && pending.remove(neighbor)
                    {
                        queue.push(neighbor);
                    }
                }
            }
        }
        if components > 1 {
            process.diagnostics.push(diagnostic(
                "bpmn_disconnected_steps",
                &process.id,
                &format!("{components} disconnected step groups; no connecting flow is declared"),
            ));
        }
        process.tasks.sort_by(|a, b| a.id.cmp(&b.id));
    }
    document.processes = processes.into_values().collect();
    document
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn model() -> Snapshot {
        let element = |id: &str, kind: &str, parent: Option<&str>| json!({"id":id,"aspect":"user_scenarios","elementType":kind,"title":id,"status":"confirmed","parent":parent,"children":[],"tags":[],"sourcePath":id});
        let flow = |id: &str, source: &str, target: &str, kind: &str| json!({"id":id,"source":source,"target":target,"relationshipType":kind,"role":id,"origin":"relationship","sourceRef":id,"metadata":{},"unresolved":false});
        serde_json::from_value(json!({
            "schemaVersion":1,"projectName":"test","sourcePath":".","revision":"r1","methodologyName":"waterfall","methodology":{"domain":"software"},"aspects":[],"diagnostics":[],
            "capture":{"durationMs":0,"files":0,"parallelWorkers":1,"consistency":"test","operationReferences":"not_loaded","sourceKind":"test"},
            "elements":[element("DSC-1","detailed_scenario",None),element("DSC-2","detailed_scenario",None),element("STE-Z","step",Some("DSC-1")),element("STE-A","step",Some("DSC-1")),element("STE-B","step",None),element("STE-C","step",Some("DSC-2"))],
            "relationships":[flow("membership","DSC-1","STE-B","consists_of"),flow("r1","STE-Z","STE-A","next_step"),flow("parallel","STE-Z","STE-A","next_step"),flow("trace","STE-A","STE-B","interacts_with"),flow("cross","STE-A","STE-C","next_step"),flow("missing","STE-A","unknown","next_step")]
        })).unwrap()
    }

    #[test]
    fn preserves_parallel_flow_records_and_membership_without_inventing_connections() {
        let doc = compile_bpmn(&model());
        let process = &doc.processes[0];
        assert_eq!(process.tasks.len(), 3);
        assert_eq!(process.flows.len(), 2);
        assert_eq!(process.flows[1].source_record_id, "parallel");
        assert_eq!(process.flows[1].role, "parallel");
        assert_eq!(process.flows[0].source, "STE-Z");
        assert_eq!(process.flows[0].target, "STE-A");
        assert_eq!(doc.diagnostics.len(), 2);
        assert_eq!(process.diagnostics[0].code, "bpmn_disconnected_steps");
    }

    #[test]
    fn branches_remain_visible_without_gateway_semantics_and_ambiguous_owners_are_diagnosed() {
        let mut snapshot = model();
        snapshot.elements[1].children.push("STE-B".into());
        snapshot.relationships[0].relationship_type = "next_step".into();
        // STE-B now belongs to DSC-2 through children, so all cross-process
        // flows are invalid. Then add a real branch inside DSC-1.
        snapshot.elements[5].parent = Some("DSC-1".into());
        let mut branch = snapshot.relationships[1].clone();
        branch.id = "branch".into();
        branch.target = "STE-C".into();
        snapshot.relationships.push(branch);
        let doc = compile_bpmn(&snapshot);
        assert!(
            !doc.processes[0]
                .diagnostics
                .iter()
                .any(|d| d.code == "bpmn_branch_semantics")
        );
        assert_eq!(
            doc.processes[0]
                .flows
                .iter()
                .filter(|f| f.source == "STE-Z")
                .count(),
            3
        );
        assert!(doc.processes[0].flows.iter().all(|f| f.condition.is_none()));
        let mut ambiguous = model();
        ambiguous.elements[1].children.push("STE-B".into());
        assert!(
            compile_bpmn(&ambiguous)
                .diagnostics
                .iter()
                .any(|d| d.code == "bpmn_step_ownership")
        );
    }
    #[test]
    fn branch_join_fixture_retains_every_record_and_only_explicit_condition_text() {
        let packet: crate::embedding::HostSnapshot =
            serde_json::from_str(include_str!("../fixtures/bpmn-branches.snapshot.json")).unwrap();
        let doc = crate::browser::compile(&packet).unwrap().bpmn;
        assert!(doc.diagnostics.is_empty());
        let process = &doc.processes[0];
        assert!(process.diagnostics.is_empty());
        assert_eq!(process.tasks.len(), 5);
        assert_eq!(process.flows.len(), 7);
        assert_eq!(
            process
                .flows
                .iter()
                .filter(|f| f.source == "STE-START")
                .count(),
            3
        );
        assert_eq!(
            process
                .flows
                .iter()
                .filter(|f| f.target == "STE-JOIN")
                .count(),
            3
        );
        assert_eq!(
            process
                .flows
                .iter()
                .filter(|f| f.condition.is_some())
                .count(),
            1
        );
        assert_eq!(
            process
                .flows
                .iter()
                .find(|f| f.source_record_id == "branch-alt")
                .unwrap()
                .condition
                .as_deref(),
            Some("Retry requested")
        );
    }
}
