# Root workspace and copy migration

Task 9 supersedes the nested Cargo workspace and the earlier source-reader integration folder. Copy files at one accepted commit without rewriting their contents.

| Development location | Receiving location | Contents |
| --- | --- | --- |
| `crates/viz-core/` | `crates/viz-core/` | The single shared graph contract, projections, profiles, validation and WASM entry points. |
| `crates/viz-source-spec-editor/` | `crates/viz-source-spec-editor/` | Shared Markdown/YAML reader, its resources and its own fixtures. The name is retained. |
| `crates/tracestorage/` | `crates/tracestorage/` | Unified normalized storage, read/write queries, aggregates, search and OTLP ingest; replaces the previous storage member. |
| `crates/se-model-index/` | `crates/se-model-index/` | Generic model index and incremental reads. |
| `crates/se-core-py/` | `crates/se-core-py/` | Python extension, bridge packages, wheel configuration and license texts. |
| `plugins/atlas/` | `plugins/atlas/` | TypeScript, harness, plugin journeys, documentation, assets and the speech crate. |
| `.cargo/config.toml` | `.cargo/config.toml` | Required bundled SQLite flags; copy verbatim. |
| `docs/core/workspace-fragment.toml` | Root `Cargo.toml`, merged with existing members | All workspace settings, including serde `derive,rc`; only members differ. |
| `Cargo.lock` | Root `Cargo.lock`, resolved for merged members | Pinned Rust dependencies. |

The separately owned adapters and standalone directory are outside both open copy sets. Their source-specific installation instructions belong to the receiving handover, outside this plugin tree. No adapter code remains in the Markdown reader.

Replace the old Atlas copy as one tree rather than overlaying the new files. Retire its old Cargo workspace manifests/lockfile and the old shared-crate copies under the plugin before merging the new root workspace; preserve host-owned data outside the copied tree. The resulting repository has one `viz-core` package.

Merge the supplied root workspace fragment from the development checkout's `docs/core/workspace-fragment.toml`. Keep the receiving root's existing member and add the five shared crates and `plugins/atlas/crates/viz-speech`. There is no `plugins/atlas/Cargo.toml` workspace. The existing edition-2021 member keeps its explicit edition; the new members inherit edition 2024 and resolver 3. The journal crate uses the receiving workspace's SQLite binding version, avoiding competing native link providers.

Run browser commands from `plugins/atlas/`. Shared crate and target paths come from `cargo metadata`; a custom `CARGO_TARGET_DIR` is supported. The type exporter writes to `plugins/atlas/src/generated`, and WASM is built from the root `viz-core`. Harness dependencies come from the receiving `packages/frontend`, with `VIZ_HOST_FRONTEND` available for a separate development checkout.

Build the native wheel from the receiving root:

```sh
maturin build --manifest-path crates/se-core-py/Cargo.toml --release --locked --out dist-core
```

Maturin reads the adjacent `crates/se-core-py/pyproject.toml`; its Python packages and legal files are contained in that crate. No root Python packaging configuration or plugin dependency is required.

`npm run check:public` audits the root `crates/` and `plugins/atlas/` copy sets independently. Only locale data under `plugins/atlas/src/voice/locales/` is exempt from the Cyrillic rule. The receiving audit owns the corresponding locale allowance.

`npm run build` builds the plugin; `npm run build:harness` builds the test host. The full development checkout additionally provides `npm run dev`, `npm run build:standalone` and `npm run test:e2e`, which use the separate standalone directory. Its app and HTTP port are separate from the shared canvas and source interface. Port and frozen-capture environment variables retain their documented defaults; relative capture paths now resolve from `plugins/atlas/`.

## Receiving build setup

Install the CLI version matching the pinned Rust WASM dependency in receiving CI and local build environments:

```sh
cargo install wasm-bindgen-cli --version 0.2.129 --locked
```

The build requires exactly `wasm-bindgen 0.2.129`; `VIZ_WASM_BINDGEN` can point to that executable when it is outside `PATH`.

The development root `.gitignore` is outside the copy sets. Add these directory entries to the receiving repository's `.gitignore` so generated outputs, caches and local captures stay out of source control. Unanchored entries apply within both `crates/` and `plugins/atlas/`, including nested crates:

```gitignore
dist/
dist-plugin/
dist-harness/
test-results*/
playwright-report/
node_modules/
target/
.local/
__pycache__/
.vite/
```

The public-tree audit excludes these directories independently in both Git and filesystem listings, including tracked outputs. It continues to honor `.gitignore` and checks tracked source files. The copied audit therefore works before receiving ignore rules have been added.

The Task 13 regression copies the audit into a foreign repository without ignore rules and exercises both listing methods, both copy sets, nested output directories, and tracked/untracked artifacts. A receiving-copy check on 2026-10-18 with actual plugin/harness bundles and graph captures reproduced 40 findings before the fix and zero afterward; a planted tracked source finding still failed the audit.
