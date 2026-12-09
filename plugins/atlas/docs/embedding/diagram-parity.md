# Diagram coverage and the state decision

Reviewed against Spec Editor's `packages/frontend/src/config/diagram-types.json` on 2026-10-18 and the full effective waterfall methodology in the real harness capture (3,050 elements, 15,510 relationship records).

| Graph Editor type | Atlas delivery |
| --- | --- |
| graph | Nested methodology atlas, typed directed links, full canonical connection browser; generic cards for an unknown methodology. |
| flowchart | BPMN task/sequence-flow subset for declared software scenarios; no inferred order or gateways. Creation respects methodology cardinality. |
| class | UML classifiers, properties and operations; custom stereotypes preserve source identity. |
| er | Logical ER entities/fields, Crow's Foot or UML presentation, explicit endpoint metadata and exact association records. |
| mindmap | Nested spatial atlas and semantic zoom cover hierarchy exploration. |
| sequence | Remains in the other Spec Editor view, per owner decision. |
| state | Deferred under the owner's “if it fits” condition; see evidence below. |
| gantt, timeline, pie, sankey | Excluded by the owner; no implementations added. |

The effective ontology declares source, module, component, scenario, step, UI, entity, field, requirement, code, host, deployment, metric and decision types. It declares no state/pseudostate or transition type, trigger, guard, effect, initial/final state or state-machine ownership. `next_step` is a scenario sequence-flow relationship; `navigates_to` is screen navigation. Neither is evidence of a UML state transition. Proposed/confirmed/deprecated are knowledge-element lifecycle statuses and are not system states.

A state renderer would require a profile-bound state-machine input with exact source mappings, initial/final/composite states and declared transition semantics, plus creation rules for those types. The receiving session should enable it only with that data contract. No state machine is fabricated from statuses in this delivery. This is the only optional diagram addition left unimplemented; it does not block the owner's stated graph/class/ER/flow replacement scope.
