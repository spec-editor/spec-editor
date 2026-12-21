---
aspect: business
bpmn_task_kind: service
derived_from:
- SRC-001
element_type: business_activity
id: ACTV-002
parent: PRC-001
raci:
  A: ROL-002
  C: ROL-007
  I: ROL-006
  R: ROL-001
relationships:
  access:
  - target: OBJ-001
    role: write
  triggering:
  - target: ACTV-003
    role: next
status: reviewed
title: Assign Hub Sortation and Linehaul Slot
---

Allocates sortation wave and linehaul departure slot on the waybill dossier.
