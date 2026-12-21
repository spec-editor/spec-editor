---
aspect: business
bpmn_task_kind: manual
derived_from:
- SRC-001
element_type: business_activity
id: ACTV-007
parent: PRC-003
raci:
  A: ROL-005
  C: ROL-007
  I: ROL-002
  R: ROL-005
relationships:
  access:
  - target: OBJ-003
    role: read_write
  triggering:
  - target: GTW-003
    role: next
status: reviewed
title: Verify Fleet Compliance and Safety Credentials
---

Audits operating license, cargo insurance coverage, and safety records.
