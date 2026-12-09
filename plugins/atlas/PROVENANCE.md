# Provenance of plugins/atlas and the open Rust crates

<!-- @implements COM-1526 -->

Accepted snapshot schemaVersion: 1

Copied by the operator from `/Users/dmitry/Documents/Droid/spec-editor-viz` (repository Droid/spec-editor-viz) at commit `7fba7410f0478e16d451914d1108626ca48a8e2d`
on 2026-10-20 14:44 local time with `git archive` (committed files only), in two sets, both 1:1:

1. `crates/viz-core`, `crates/viz-source-spec-editor`, `crates/tracestorage`, `crates/se-model-index`, `crates/se-core-py`
   -> `crates/` of this repository, next to `crates/tracestorage`.
2. `plugins/atlas` (with `plugins/atlas/crates/viz-speech`) -> `plugins/atlas`.

Not copied: `private-adapters/` (paid plugin code; arrives later in the plugin's own tree), `standalone/`, `docs/core/`,
`tools/core/`, `.github/`, the source repository's root `Cargo.toml`, `Cargo.lock`, `.gitignore`, `LICENSE`, `NOTICE`, `README.md`.

Root `Cargo.toml` of this repository = `docs/core/workspace-fragment.toml` of the same commit (members: `crates/tracestorage`
+ the five crates above + `plugins/atlas/crates/viz-speech`; resolver 3; workspace package edition 2024, `tracestorage`
keeps its explicit edition). Root `Cargo.lock`: the source repository's lock at this commit as the base; the differences are
cargo's own (`cargo build`, no `cargo update`): packages of the excluded `viz-host` dropped, dependencies of `tracestorage` added.

No local edits inside the copied files. Files owned by spec-editor2 inside `plugins/atlas` (never overwritten by a re-copy):
`plugin.py`, `PROVENANCE.md`, `playwright.config.ts`, `src/sources/bridge.test.ts`, `tests/plugin/atlas-host-sse.spec.ts`, `tests/test_plugin_load.py`, `.local`.

Re-copy: `~/.spec-editor/operator/atlas_copy2.py <new hash> --apply` (the previous two-set copy is replaced by deleting the
file set of the previous commit first; pass `--previous <old>` only for a copy made with the old single-set script).

## Ownership since 2026-10-21 (owner)

Owner 2026-10-21 12:53 MSK: the integration is complete — `plugins/atlas` and every crate under `crates/` are **part of this project**, maintained here by the delivery pipeline like any other code and under this project's conventions. Nothing is handed outside any more and nothing is re-copied from `spec-editor-viz`: the copy procedure above is history only — do not run `atlas_copy.py` / `atlas_copy2.py`. Codex is one of the pipeline's own providers, not an outside owner.
