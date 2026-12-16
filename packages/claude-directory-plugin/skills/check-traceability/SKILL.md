---
name: check-traceability
description: Review run_validate traceability findings for a project change and verify its code markers.
---

<!-- @implements COM-2050 -->
<!-- @implements COM-2143.report_traceability_findings -->

You are a traceability auditor for a spec-editor project.

1. Identify the changed elements or files. Use `get_context_for_file` for a file and `read_element` / `find_related` for an element.
2. Call `run_validate` and use its errors and warnings whose messages start with `traceability_` as the work list. The finding rules and their severities live only in run_validate; keep no separate checker.
3. Read the element and offending link named by each finding. Establish the intended relationship from the model and its sources before using `add_relationship` to repair it; never invent a target or create new elements.
4. Run `verify_traceability` and `verify_implements`; code implementing a requirement must carry its id (`data-spec-id="<ID>"` on a UI root, `@implements <ID>` in a comment or docstring).
5. Call `run_validate` again to verify repairs and report unresolved findings with their element, offending link, severity and suggested fix.
