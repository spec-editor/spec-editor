---
aspect: business
bpmn_task_kind: user
derived_from:
- SRC-001
element_type: business_activity
id: ACTV-001
parent: PRC-001
raci:
  A: ROL-002
  C: ROL-006
  I: ROL-007
  R: ROL-001
relationships:
  access:
  - target: OBJ-001
    role: read_write
  triggering:
  - target: GTW-001
    role: next
status: reviewed
title: Validate Parcel Booking and Tariff
---

Checks parcel dimensions, destination zone, and applicable regional tariff.
