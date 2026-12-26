# Online Documentation Proposal

This proposal defines how `spec-editor` delivers hosted online documentation for public repositories from their specification models, grounded in measured `reengineer` and export costs and aligned with the hosted snapshot viewer (`https://publish.spec-editor.com`).

## 1. Measured Cost Baseline

Measurements were collected using the multi-repository measurement runner (`measure_reengineer_and_docs_cost` in `src/cli/reengineer_cost_measurement.py`) across three isolated repositories spanning `small`, `medium`, and `large` size buckets. For each repository, the runner executed:

1. A first-pass `spec-editor reengineer` (`structure` phase).
2. Deterministic documentation generation (`spec-editor export` to SRS Markdown and HTML).
3. A single-file code edit followed by an incremental `reengineer` update (`run_incremental_reengineer`).

### Per-Repository Measured Numbers

| Bucket | Files | Lines | Source Bytes | First-Pass Tokens | First-Pass Cost (USD) | Incremental Tokens (1 file) | Incremental Cost (USD) | Incremental / First-Pass Ratio | Docs Export (SRS / HTML) | Docs LLM Cost |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| `small` | 2 | 20 | 270 | 513 | $0.00593 | 496 | $0.00576 | 0.9713 (97.1%) | 638 B / 12,295 B (0.06 s) | $0.00 |
| `medium` | 6 | 240 | 3,375 | 1,305 | $0.01385 | 602 | $0.00682 | 0.4924 (49.2%) | 638 B / 12,295 B (0.01 s) | $0.00 |
| `large` | 22 | 2,420 | 35,475 | 9,390 | $0.09470 | 856 | $0.00936 | 0.0988 (9.9%) | 638 B / 12,295 B (0.01 s) | $0.00 |
| **Total (3 repos)** | **30** | **2,680** | **39,120** | **11,208** | **$0.11448** | **1,954** | **$0.02194** | **0.1916 (19.2%)** | **Deterministic** | **$0.00** |

### Key Takeaways from the Measurements

- **First-pass cost scales with repository size**: moving from 2 files (20 lines) to 22 files (2,420 lines) increased first-pass prompt input from 1,586 to 37,091 source characters and cost from $0.00593 to $0.09470.
- **Incremental updates scale with the size of the change**: editing a single file in the `large` repository reduced tokens from 9,390 to 856 and cost from $0.09470 to $0.00936 (a **9.9%** cost ratio, >10x cheaper than a full first pass). On tiny repositories (`small`), fixed prompt overhead keeps the ratio near 1.0, but the absolute cost is under $0.006.
- **Documentation rendering and hosting have $0.00 LLM cost**: exporting SRS Markdown, HTML, and JSON publish snapshots is fully deterministic and completes in tens of milliseconds.
- **Phase-split model routing lowers extraction cost further**: `select_reengineer_phase_provider` supports configuring `reengineer.extraction_model` (cheap or local model for bulk extraction) separately from `reengineer.reconciliation_model` (stronger model only for `connectivity` and `quality_gaps` reconciliation) in `local.yaml`.

---

## 2. How a Model Reaches the Hosted View

Snapshots reach the hosted read-only viewer at `https://publish.spec-editor.com/s/{snapshot_id}` through `POST /api/v1/publish`. Before rendering, the upload pipeline verifies that the repository URL is a public HTTPS repository on a supported Git host (`github.com`, `gitlab.com`, `bitbucket.org`, or `codeberg.org`), scans the payload to reject any unredacted secrets or PII (HTTP 422), and enforces upload quotas. The viewer renders read-only HTML with a strict Content Security Policy (`default-src 'none'; script-src 'none'; frame-ancestors 'none'`), HTML-escaped sanitized Markdown, OpenGraph preview tags, and a 200-item display cap per HTML section (with the full JSON available at `/api/v1/snapshots/{snapshot_id}`).

Two delivery paths feed this hosted view:

### Path A: Committed by a Maintainer (Primary Path)

1. A repository maintainer initializes and builds the model locally (or in their own CI) using `spec-editor init` and `spec-editor reengineer` on their own LLM key or subscription.
2. The maintainer reviews, refines, and commits `aspects/` and `methodology.yaml` into the public repository so the specification evolves alongside code pull requests.
3. On release or merge to the default branch, the maintainer (or their CI workflow) runs `spec-editor publish` to export a deterministic, scrubbed JSON snapshot (compressed with `zstd` or `gzip` when over 64 KiB) and upload it to `POST /api/v1/publish`.
4. The response returns the live viewer URL (`https://publish.spec-editor.com/s/{snapshot_id}`) and a host `delete_token` (stored locally for immediate revocation via `spec-editor publish --unpublish`).

### Path B: Built by Us (Curated Showcase and On-Demand Builds)

1. We clone a target public repository into an isolated workspace and run `spec-editor reengineer` (first pass initially, then incremental updates on new commits).
2. We publish the generated snapshot through the exact same `POST /api/v1/publish` upload path so it is rendered identically by the hosted viewer.
3. Because first-pass LLM cost grows linearly with codebase size, this path is intentionally restricted to:
   - A **curated showcase of 5–10 well-known public repositories** built on idle capacity to demonstrate live online documentation.
   - **On-demand builds** funded either by the requester's own API key/subscription or bounded by a strict repository size cap.

### Comparison: Committed by a Maintainer vs. Built by Us

| Dimension | Committed by a Maintainer | Built by Us |
| --- | --- | --- |
| **Who runs `reengineer`** | Repository maintainer (locally or in maintainer CI) | Our build runner |
| **LLM / token cost bearer** | Maintainer (zero LLM cost to us) | Us (for showcase) or requester's key (on-demand) |
| **Model ownership & accuracy** | Versioned in Git, reviewed in PRs by code authors | Generated externally; no maintainer edits unless adopted |
| **Update cadence** | Incremental updates on maintainer commits/releases | Periodic incremental refresh (showcase) or on request |
| **Secret & privacy boundary** | Scrubbed client-side before upload + verified server-side | Only clones verified public Git repositories |
| **Revocation control** | Maintainer holds `delete_token` (`spec-editor publish --unpublish`) | Managed by our service |
| **Recommended role** | **Default path for all public repositories** | **5–10 repo showcase and key-funded on-demand previews** |

---

## 3. README Badge with a Backlink

Repositories using the hosted view can embed a badge in `README.md` that links directly to the live read-only documentation and carries a backlink to `spec-editor`:

```markdown
[![Online Docs — Spec Editor](https://img.shields.io/badge/docs-spec--editor-0f172a?logo=readthedocs&logoColor=white)](https://publish.spec-editor.com/s/<snapshot-id>)
```

Or with an explicit attribution backlink below the badge row:

```markdown
[![Live Architecture Docs](https://img.shields.io/badge/architecture%20docs-spec--editor-2563eb)](https://publish.spec-editor.com/s/<snapshot-id>)
*Interactive specification and diagrams hosted by [Spec Editor](https://spec-editor.com).*
```

### Badge Design Requirements

- **Direct deep link**: clicking the badge opens the hosted read-only snapshot (`/s/{snapshot_id}`), requiring no local installation.
- **Backlink & attribution**: the badge label and accompanying link point visitors back to `spec-editor.com`, turning every documented public repository into an organic acquisition channel without paying for third-party LLM runs.
- **Rich link previews**: the hosted viewer serves OpenGraph metadata (`og:title`, `og:description`, `og:url`) so links shared from READMEs, issues, or chat render cleanly.
- **Expiry awareness**: on the free tier, snapshots expire after 7 days and serve an HTTP 410 `Snapshot Link Expired` page. Maintainers using CI should re-run `spec-editor publish` on a schedule or release, or upgrade to persistent links once available.

---

## 4. Limits and Who Pays for Which Run

### Hosted Service Limits (Enforced)

The hosted upload and rendering service enforces the following hard limits (`PublishQuotaPolicy` and free-tier TTL):

| Limit | Free-Tier Value | Enforcement Behavior |
| --- | --- | --- |
| **Max single snapshot payload** | **5 MiB** (`5,242,880` bytes) | Rejected with HTTP `413` (`payload_too_large`) |
| **Quota sliding window** | **1 hour** (`3,600` seconds) | Rolling window per client IP and per repository |
| **Per-IP upload count** | **10 uploads / hour** | Rejected with HTTP `429` (`ip_rate_limit_exceeded`) |
| **Per-IP cumulative bytes** | **20 MiB / hour** (`20,971,520` bytes) | Rejected with HTTP `413` (`ip_size_quota_exceeded`) |
| **Per-repository upload count** | **5 uploads / hour** | Rejected with HTTP `429` (`repo_rate_limit_exceeded`) |
| **Per-repository cumulative bytes** | **10 MiB / hour** (`10,485,760` bytes) | Rejected with HTTP `413` (`repo_size_quota_exceeded`) |
| **Snapshot retention (TTL)** | **7 days** (`604,800` seconds) | Expired snapshots cleaned up; viewer returns HTTP `410` |
| **Repository visibility** | **Public HTTPS only** (`github.com`, `gitlab.com`, `bitbucket.org`, `codeberg.org`) | Unverified/private repos rejected with HTTP `403` |
| **Content safety** | **Zero unredacted secrets or PII** | Rejected server-side with HTTP `422` (`secret_detected` / `pii_detected`) |
| **Viewer HTML section cap** | **200 items / section** | Truncated in HTML with link to full JSON at `/api/v1/snapshots/{id}` |

### Who Pays for Which Run

| Run Type | Who Pays LLM Cost | Who Pays Hosting / Compute | Cost Control Mechanism |
| --- | --- | --- | --- |
| **First-pass `reengineer` (maintainer-committed)** | **Maintainer** (own API key or subscription) | Maintainer (local or CI) | Phase-split routing (`extraction_model` vs. `reconciliation_model`) |
| **Incremental `reengineer` update (maintainer-committed)** | **Maintainer** (own API key or subscription) | Maintainer (local or CI) | Scales with changed files (~9.9% of first-pass cost on large fixture) |
| **Deterministic export & snapshot upload (`spec-editor export`, `spec-editor publish`)** | **$0.00** (no LLM calls) | Maintainer (export) / **Us** (free-tier hosting) | 5 MiB payload cap, hourly IP/repo quotas, 7-day TTL |
| **Curated showcase (5–10 public repositories, built by us)** | **Us** (idle capacity / marketing budget) | **Us** | Capped repo count (5–10) + incremental updates on changes |
| **On-demand build requested for a public repository** | **Requester** (own key/subscription) | **Us** (bounded runner) or Requester | Hard size cap for any free preview; requester key required above cap |
| **Hosted read-only viewing & README badge traffic** | **$0.00** (no LLM calls) | **Us** | Static/cached read-only rendering, strict CSP, zstd storage compression |
| **Persistent links (>7 days), private repos, higher quotas** | **Customer** (own key or metered plan) | **Customer** (paid hosted tier) | Paid tier beyond the 7-day / 5 MiB / public-only free limits |
