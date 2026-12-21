# Example: Aurora Parcel Logistics (ArchiMate 3.2)

Fictional regional parcel logistics organisation modeled in the English ArchiMate 3.2 methodology (`data/methodologies/archimate.yaml`) with BPMN 2.0 process detail and RACI role-to-activity assignments.

## What Is Modeled

- **Motivation**: stakeholders, drivers, 3 strategic goals, and measurable outcomes
- **Strategy**: 5 capabilities and an end-to-end parcel fulfillment value stream
- **Business**:
  - 3 internal organisational units and 2 external counterparty organisations
  - 4 internal staff positions and 1 counterparty position
  - 5 internal business roles and 2 counterparty business roles
  - 3 business processes (*Parcel Booking and Dispatch*, *Delivery Exception and Claims Handling*, *Regional Carrier Onboarding*) with BPMN 2.0 start events, activities, exclusive gateways, business objects, and RACI assignments
- **Application**: 4 application components, 4 application services, and 3 data objects
- **Technology**: 1 regional cloud cluster node hosting the applications
- **Sources (Kernel)**: 1 architecture charter source anchor (`SRC-001`)

All names and identifiers are fictional and contain no real personal data.

## Validate

```bash
spec-editor validate -p data/examples/archimate_demo
```
