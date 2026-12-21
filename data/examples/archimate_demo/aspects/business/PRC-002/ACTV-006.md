---
aspect: business
bpmn_task_kind: business_rule
derived_from:
- SRC-001
element_type: business_activity
id: ACTV-006
parent: PRC-002
raci:
  A: ROL-004
  C: ROL-006
  I: ROL-002
  R: ROL-003
relationships:
  access:
  - target: OBJ-002
    role: read_write
status: reviewed
title: Approve Shipper Claim Settlement
---

Evaluates tariff coverage rules and authorizes merchant claim payout.
