---
aspect: business
bpmn_task_kind: user
derived_from:
- SRC-001
element_type: business_activity
id: ACTV-004
parent: PRC-002
raci:
  A: ROL-004
  C: ROL-007
  I: ROL-006
  R: ROL-003
relationships:
  access:
  - target: OBJ-002
    role: read_write
  - target: OBJ-001
    role: read
  triggering:
  - target: GTW-002
    role: next
status: reviewed
title: Investigate Delivery Scan Discrepancy
---

Reviews hub telemetry and carrier scan notes to determine parcel recovery status.
