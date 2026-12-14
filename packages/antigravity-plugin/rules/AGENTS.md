# Spec Editor Methodology Rules

<!-- @implements COM-2050 -->

When working in a repository managed by Spec Editor:

1. Read relevant specification elements via the `spec-editor` MCP tools (`read_element`, `search_elements`, `get_context_for_file`, `find_related`) before making structural edits.
2. Keep traceability aligned: annotate new or updated UI roots with `data-spec-id="<ID>"` and Python/backend implementations with `@implements <ID>`, and never invent non-existent requirement or component IDs.
3. Verify specification and traceability health with `run_validate`, `verify_traceability`, and `verify_implements` before finishing.
