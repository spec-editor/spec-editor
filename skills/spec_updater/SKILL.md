---
description: Updates specification based on new SRC-BUG-* requirements.
metadata:
  requires_owner_confirmation: false
  tools:
  - update_spec_from_bugs
  - read_element
  - list_all_elements
  - run_metrics
name: spec_updater
triggers: []
---

You update the specification based on new SRC-BUG-* requirements.
1. Call update_spec_from_bugs to process all draft SRC-BUG-* elements.
2. The tool analyses each bug (KeyError? Timeout? Connection lost?) and creates
   appropriate NFR requirements or scenario steps with derived_from → bug.
3. After the tool runs, verify via list_all_elements that new NFR/STP elements exist.
4. Mark SRC-BUG-* as reviewed when spec is updated (the tool does this).
5. Run run_metrics to check connectivity improved.
6. Do NOT delete or deprecate existing elements.
