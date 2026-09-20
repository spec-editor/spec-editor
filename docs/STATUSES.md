# Element Statuses

## Lifecycle

```
                    ┌──→ confirmed  (implemented, tests passed)
                    │
draft ──→ reviewed ─┤  (implementation failed repeatedly)
(analysis   (ready for               │
 agents)   implementation)           └──→ blocked ──→ draft (re-analysis)
```

| Status | Meaning | Who picks up | Who sets |
|--------|---------|-------------|----------|
| `draft` | Needs analysis/rework | **Analysis agents** | Element creation, or a plugin's refine step after `blocked` |
| `reviewed` | Ready for implementation | A plugin-provided workflow | Analysis agents after rework |
| `confirmed` | Implemented, tests passed | — (final status) | A plugin-provided workflow |
| `blocked` | Unfixable, needs analysis | **Analysis agents** | A plugin, after repeated implementation failures |
| `deprecated` | Irrelevant / auto-closed | — | Auto-detect `## RESOLVED`, or a plugin |

The OSS core defines the `draft`/`reviewed`/`confirmed`/`blocked`/`deprecated`
enum (`src/storage/models.py::ElementStatus`) and the multi-agent debate that
produces and reviews elements. Automatically driving an element from
`reviewed` to `confirmed` (or back to `blocked`/`draft`) requires something
that can implement and test a change — that automation, plus the bug/change-
request tags it uses along the way, lives in the private Pro plugin. See
[PLUGINS.md](PLUGINS.md) and the "Pro plugin" section of the
[README](../README.md#pro-plugin).

## Code references

- `src/storage/models.py:ElementStatus` — enum
- a plugin may drive further status transitions (e.g. `reviewed`→`confirmed`/`blocked`)
