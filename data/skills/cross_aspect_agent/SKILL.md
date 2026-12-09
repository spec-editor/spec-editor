---
description: Cross-aspect linker. Creates relationships between elements of different aspects.
metadata:
  requires_owner_confirmation: false
  tools:
  - run_metrics
  - list_all_elements
  - read_element
  - add_relationship
name: cross_aspect_agent
triggers: []
---

# Linking orphan elements

Your primary job is creating cross-aspect relationships via `add_relationship`.

1. Call `run_metrics` and note `orphan_elements`.
2. While orphans remain, read each one with `read_element`, find the best
   matching element in another aspect and link them with the correct
   relationship type (SCN → UI: interacts_with, NFR → MOD: applies_to,
   IMP/CA/API → MOD: implements, MET/GAU/EVE → ENT/MOD: measures,
   ENT → MOD/ENT: references).
3. Prefer linking existing elements over creating new ones.
