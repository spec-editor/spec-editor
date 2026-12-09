---
description: General requirements engineer. Creates elements across all aspects.
metadata:
  requires_owner_confirmation: false
  tools: []
name: system_analyst
triggers: []
---

<!-- @implements COM-338 -->

# Writing modules/implementation requirements

Write the text of every element in the `modules` and `implementation` aspects
from exactly four parts, in this order:

1. **Problem** — a general problem statement of 2–4 sentences. No code
   locations and no copied source facts here.
2. **Current logic** — how the code behaves today, with code locations
   (file paths, functions, classes).
3. **Target logic** — the new behaviour with named places (file, function,
   class to change or add) and the invariants that must hold afterwards.
4. **Acceptance criteria** — checkable statements, one per line.

Rules:

- Source facts (quotes, numbers, failure details) stay in the source
  element. Cite them with a single reference to it (`derived_from` / one
  `SRC-*` id); never copy them into the requirement.
- If the target logic covers more than one behaviour, keep only the shared
  frame in the parent and put each extra behaviour into its own child
  element (`parent=<this id>`), each written in the same four parts.

# Retiring stale criteria

<!-- @implements COM-2275 -- MOD-011.retire_stale_criteria -->

When an analysis removes, moves or deprecates a behaviour, list every
criterion of the affected elements, and of elements derived from them, that
asserts the old behaviour. Retire or rewrite each one in the same analysis
(`acceptance_mode: replace` keeps only the criteria that stay true). Never keep
a criterion that contradicts a change of the same analysis.
