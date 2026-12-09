# Element Statuses

## Lifecycle

<!-- @implements COM-2397 COM-2399 REQ-274 -->
Criteria settle an element as `tested`. Only live evidence after its shipping
promotion settles it as `confirmed`; fixtures and evidence from earlier builds
cannot confirm it. Each sweep compares declared signals with the live host and
reopens failures with one evidence source per open failure. Expected times come
from operation triggers or observed frequency, never a manually typed deadline.

```
                    ┌──→ tested ─────────→ confirmed
                    │   (criteria passed)  (seen working in the running system)
draft ──→ reviewed ─┤        │ no live signal in time
(analysis   (ready for       └──→ back to reviewed, with the evidence
 agents)   implementation)
                    └──→ blocked ──→ draft (re-analysis)
                        (implementation failed repeatedly)
```

| Status | Meaning | Who picks up | Who sets |
|--------|---------|-------------|----------|
| `draft` | Needs analysis/rework | **Analysis agents** | Element creation, or a plugin's refine step after `blocked` |
| `reviewed` | Ready for implementation | A plugin-provided workflow | Analysis agents after rework |
| `tested` | Implemented, acceptance criteria passed; not yet seen working in the running system | The live-evidence watcher | A plugin-provided workflow, when the criteria pass |
| `confirmed` | Seen working in the running system: its live signal arrived after the release that shipped it — an event of its own operation with an ok outcome, a KPI inside its target, or an invariant holding on the live model | — (final while the signal holds) | A plugin-provided workflow, on the live signal |
| `blocked` | Unfixable, needs analysis | **Analysis agents** | A plugin, after repeated implementation failures |
| `deprecated` | Irrelevant / auto-closed | — | Auto-detect `## RESOLVED`, or a plugin |

The OSS core defines the `draft`/`reviewed`/`tested`/`confirmed`/`blocked`/`deprecated`
enum (`src/storage/models.py::ElementStatus`) and the multi-agent debate that
produces and reviews elements. Passing tests is not the end: an element is
`confirmed` only when the running system shows it working, and a `tested`
element whose live signal does not arrive in its expected time (derived from
its trigger or past frequency), or a `confirmed` one whose KPI or invariant
breaks, goes back to `reviewed` with the evidence. Automatically driving an
element from `reviewed` through `tested` to `confirmed` (or back to
`blocked`/`draft`) requires something that can implement, test and watch a
change — that automation, plus the bug/change-request tags it uses along the
way, lives in the private plugin. See
[PLUGINS.md](PLUGINS.md) and the "plugin" section of the
[README](../README.md#plugin).

## Source lifecycle

<!-- @implements REQ-274 -->
A source (for example a `SRC-BUG-*`) follows one of four cases (COM-119):

1. **Fully delivered** — the source is deprecated after the quiet window.
2. **Partly delivered** — the source is reviewed with one refine/close question.
3. **Wrong or obsolete** — the source is deprecated by an explicit decision.
4. **Cleanup** — deletes only deprecated sources that have a confirmed linked requirement.

## Code references

- `src/storage/models.py:ElementStatus` — enum
- a plugin may drive further status transitions (e.g. `reviewed`→`tested`→`confirmed`, `tested`→`reviewed`, `reviewed`→`blocked`)
