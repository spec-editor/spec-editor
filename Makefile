# Spec Editor — monorepo build system
# @implements CA-019
# =============================================================================

VERSION := $(shell cat VERSION)
MCP_PORT := 8088
EDITOR_PACKAGES_OUT ?= dist/editors

.PHONY: build-editor-packages build-vscode build-zed build-jetbrains test-editor-packages

.PHONY: test-sn1 test-e2e-sn1 check-e2e-no-tmp-specs help dev candidate-browser buildtest test-router lint check-llm-gateway lint-plugin-references check-spec-markup check-spec-markup-built check-frontend-test-placement check-ui-language build-atlas native-core clean release

help: ## Show this help
	@awk 'BEGIN {FS = ":.*##"; printf "\n  \033[36m%-24s\033[0m %s\n", "COMMAND", "DESCRIPTION"} /^[a-zA-Z_-]+:.*##/ { printf "  \033[36m%-24s\033[0m %s\n", $$1, $$2 }' Makefile

# =============================================================================
# Development
# =============================================================================

dev: ## Start MCP server in dev mode (stdio)
	.venv/bin/python -m src.main mcp

# @implements COM-128 -- the local stand's MCP server always runs under its
# own external supervisor (`--supervised`): the supervisor process lives
# outside the server, so a deploy that shipped server code can ask the engine
# for a graceful restart (COM-130), let the server exit with code 87, and get
# a fresh process that re-imports src/ and plugins/*/src from disk. Nothing
# applies new code by killing a pid or a port: no `lsof -ti tcp:$(MCP_PORT)`
# here or in the stand's own deploy command, so a docker proxy or any other
# listener on the same port is never a casualty of a restart (SRC-BUG-066).
dev-http: ## Start MCP server over HTTP on $(MCP_PORT), supervised (auto-restart on exit code 87)
	.venv/bin/python -m src.main mcp --transport http --port $(MCP_PORT) --supervised

# @implements COM-1600 -- the candidate launcher's smoke drives the browser of the venv's
# Playwright package (check_smoke_browser, smoke_atlas_view); install it for that package.
candidate-browser: ## Install the Chromium of the venv's Playwright for the candidate smoke
	.venv/bin/python -m pip install playwright
	.venv/bin/python -m playwright install chromium

# =============================================================================
# Build
# =============================================================================

build: build-core ## Build all packages

build-core: ## Build Python core package
	.venv/bin/python -m build

build-editor-packages: ## Build all editor packages from PINNED_BUILD and print each revision
	.venv/bin/python -m src.editor_packages --pinned-build "$(PINNED_BUILD)" --output "$(EDITOR_PACKAGES_OUT)"

build-vscode: ## Build a VSIX from PINNED_BUILD (requires npm)
	.venv/bin/python -m src.editor_packages --pinned-build "$(PINNED_BUILD)" --output "$(EDITOR_PACKAGES_OUT)" --editors vscode

build-zed: ## Build a Zed package from PINNED_BUILD (requires cargo and wasm32-wasip1)
	.venv/bin/python -m src.editor_packages --pinned-build "$(PINNED_BUILD)" --output "$(EDITOR_PACKAGES_OUT)" --editors zed

build-jetbrains: ## Build a JetBrains package from PINNED_BUILD (requires npm and JDK 17+)
	.venv/bin/python -m src.editor_packages --pinned-build "$(PINNED_BUILD)" --output "$(EDITOR_PACKAGES_OUT)" --editors jetbrains

test-editor-packages: ## Verify that all editor packages use and report one pinned revision
	.venv/bin/python -m pytest tests/release/test_editor_packages.py -q

# @implements REQ-044 -- the static placement check runs first, as a real
# prerequisite rather than a step someone has to remember: a test file under
# packages/frontend/src/pages is reported as a placement violation and the
# build below never runs, instead of failing later on "Collecting page data"
# with no reason recorded (SRC-BUG-105).
check-frontend-test-placement: ## Static check: no test files under the frontend pages directory (REQ-044)
	node scripts/check-frontend-test-placement.mjs

include $(dir $(lastword $(MAKEFILE_LIST)))scripts/frontend-build-lock.env

# @implements COM-745 -- lockf, or flock on Linux CI; failures of the lock/npm are environment (COM-746)
build-frontend: check-frontend-test-placement ## Build Next.js frontend (fails, with build output, if the static export breaks)
	@# @implements COM-745 -- operator 2026-10-04 (SRC-BUG-228): one build at a time in the shared tree, and `npm ci` only when
	@# node_modules is missing or older than the lockfile. Concurrent `npm ci` runs of the done-evidence gate
	@# wiped node_modules under each other (npm: Cannot read properties of null) -- 21 refusals in 17 minutes.
	cd packages/frontend && if command -v lockf >/dev/null 2>&1; then LOCK='lockf -t 900 $(FRONTEND_BUILD_LOCK)'; \
	elif command -v flock >/dev/null 2>&1; then LOCK='flock -w 900 $(FRONTEND_BUILD_LOCK)'; else LOCK=; fi; \
	$$LOCK sh -c '{ [ -d node_modules ] && [ ! package-lock.json -nt node_modules/.package-lock.json ] || npm ci; } && STATIC_EXPORT=1 npm run build'

dev-frontend: ## Start frontend dev server
	cd packages/frontend && npm run dev

# ==============================================================================
# Test
# =============================================================================

test: ## Run all tests
	.venv/bin/python -m pytest tests/ -v

.PHONY: release-check check-release-versions

# @implements COM-2054
check-release-versions: ## Check core and extension versions against VERSION
	.venv/bin/python scripts/check_release_versions.py

# @implements COM-2225
# First-sweep time of a migrated candidate (fails above 120 s):
#   make release-check CANDIDATE=<project dir>
release-check: check-release-versions ## Package versions, slow memory-budget tests, first-sweep time (COM-2054, REQ-151, COM-2225)
	$(if $(CANDIDATE),.venv/bin/python scripts/release_check_first_sweep.py --candidate $(CANDIDATE))
	.venv/bin/python -m pytest -q -p no:xdist -o addopts= -m slow tests/test_journal_incremental_cache.py

test-parallel: ## Run all tests in parallel (one worker per CPU core)
	.venv/bin/python -m pytest tests/ -v -n auto --dist loadgroup

test-cov: ## Run tests with coverage
	.venv/bin/python -m pytest tests/ -v --cov=src --cov-report=term

test-router: ## Run the router's suites (MOD-016)
	.venv/bin/python -m pytest \
		tests/model_router \
		tests/routing \
		-v

test-quick: ## Run only new/changed test files
	.venv/bin/python -m pytest tests/test_editor_adapters.py tests/test_mcp_server.py -v

test-plugins: ## Run each installed plugin's own test suite (if any)
	@found=0; \
	for d in plugins/*/tests; do \
		if [ -d "$$d" ]; then \
			found=1; \
			.venv/bin/python -m pytest "$$d" -v || exit 1; \
		fi; \
	done; \
	if [ "$$found" = "0" ]; then echo "no plugin test suites"; fi

test-frontend: ## Run the web UI's own (vitest) suite — includes the REQ-006 markup tests
	cd packages/frontend && npm test

test-plugins-ui: ## Run each installed plugin's own UI (vitest) suite (if any)
	@found=0; \
	for d in plugins/*/ui; do \
		if [ -f "$$d/package.json" ]; then \
			found=1; \
			(cd "$$d" && npm test) || exit 1; \
		fi; \
	done; \
	if [ "$$found" = "0" ]; then echo "no plugin UI test suites"; fi

test-e2e: ## Run the OSS Playwright e2e/demo suite (Diagram + Trace map only)
	cd packages/e2e && ./run.sh --no-report

test-sn1: ## Run the core and cycle-plugin pytest suites on sn1 with 12-16 xdist workers from a working-tree snapshot (REQ-224)
	./scripts/test-sn1.sh

test-e2e-sn1: ## Run the e2e suite on sn1 with 12-16 workers from a working-tree snapshot (REQ-222)
	cd packages/e2e && ./run-sn1.sh

test-plugins-e2e: ## Run each installed plugin's own pytest-driven Playwright e2e suite (if any)
	@found=0; \
	for d in plugins/*/tests/e2e; do \
		if [ -d "$$d" ]; then \
			found=1; \
			.venv/bin/python -m pytest "$$d" -v || exit 1; \
		fi; \
	done; \
	if [ "$$found" = "0" ]; then echo "no plugin test suites"; fi

# =============================================================================
# Lint
# =============================================================================

lint: check-spec-markup check-llm-gateway lint-plugin-references check-e2e-no-tmp-specs ## Lint and format check
	.venv/bin/python -m ruff check src/ tests/
	.venv/bin/python -m ruff format --check src/ tests/

# @implements COM-133 -- the same walk tests/test_llm_gateway_chokepoint.py
# asserts, as a command: a role that imports, constructs or spawns a provider
# client of its own -- or calls one it was handed instead of opening a gateway
# run -- and so leaves the run recorder behind, is named here before it is
# pushed.
check-llm-gateway: ## Static check: no provider client outside the gateway (COM-133)
	.venv/bin/python scripts/check_llm_gateway_chokepoint.py

lint-plugin-references: ## Config references must point to a plugin present under plugins/ (COM-997.lint_plugin_references)
	.venv/bin/python scripts/lint_plugin_references.py

check-e2e-no-tmp-specs: ## No tmp-named spec files in packages/e2e/tests (REQ-207)
	python3 scripts/check_e2e_no_tmp_specs.py

check-spec-markup: ## Check the web UI's data-spec-id markup against the model (REQ-006)
	node scripts/check-spec-id-markup.mjs --no-built

check-spec-markup-built: build-frontend ## The same markers, rendered from the production build (REQ-006)
	node scripts/check-spec-id-markup.mjs
	.venv/bin/python -m pytest tests/test_e2e_spec_id_production_build.py -v

# @implements REQ-055 -- the same two commands the ui-checks CI job runs, so
# a screen mixing interface languages, a self-embedding stand panel (REQ-054)
# or a loading indicator that never ends (CON-020) is found before the push.
# Committed files only: no network, no browser, no stand.
check-ui-language: ## The UI contract suite + the interface-language scan (REQ-054/REQ-055/CON-020)
	.venv/bin/python -m pytest tests/test_ui_checks.py tests/test_ui_language_scan.py -v
	.venv/bin/python -m src.ui.scan

format: ## Auto-format code
	.venv/bin/python -m ruff format src/ tests/
	.venv/bin/python -m ruff check --fix src/ tests/

# =============================================================================
# Clean
# =============================================================================

build-atlas: ## Build and test the Atlas plugin: wasm32 artefact and dist-plugin (COM-1527); needs wasm-bindgen-cli 0.2.129 (or VIZ_WASM_BINDGEN)
	cargo test --workspace
	cd plugins/atlas && npm ci && npm run check && npm run test:wasm && npm run build:plugin && npm run build:harness \
		&& CI=1 VIZ_HARNESS_PORT=$${VIZ_HARNESS_PORT:-5401} VIZ_PLUGIN_PORT=$${VIZ_PLUGIN_PORT:-5402} npm run test:plugin \
		&& npm run check:public

# @implements COM-1537
native-core: ## Build the spec-editor-core wheel (Rust components selected by native_core) into dist-native/
	python -m pip install maturin==1.15.0
	maturin build --release --manifest-path crates/se-core-py/Cargo.toml --out dist-native

clean: ## Remove build artifacts and caches
	find . -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name .pytest_cache -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name spec_editor.egg-info -exec rm -rf {} + 2>/dev/null || true
	rm -rf dist/ build/

# =============================================================================
# Docker
# =============================================================================

docker-build: ## Build Docker images
	docker compose build

docker-up: ## Start MCP server + frontend (production)
	docker compose up -d

docker-down: ## Stop all containers
	docker compose down

docker-dev: ## Start in dev mode with hot reload
	docker compose -f docker-compose.dev.yml up

docker-logs: ## View container logs
	docker compose logs -f

docker-clean: ## Remove containers, images, volumes
	docker compose down -v --rmi local

# @implements COM-2024
.PHONY: test-e2e-vscode
test-e2e-vscode: ## Build the .vsix from PINNED_BUILD, install it as a user would and smoke every webview section (screenshot per section; requires display)
	@set -eu; \
	test -n "$(PINNED_BUILD)" || { echo 'PINNED_BUILD is required' >&2; exit 1; }; \
	pinned_build="$$(.venv/bin/python -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve(strict=True))' "$(PINNED_BUILD)")"; \
	revision="$$(.venv/bin/python -c 'import json, sys; print(json.load(open(sys.argv[1]))["revision"])' "$$pinned_build/.blue-revision.json")"; \
	output="$$(.venv/bin/python -c 'from pathlib import Path; import sys; print(Path(sys.argv[1]).resolve())' "$(EDITOR_PACKAGES_OUT)")"; \
	$(MAKE) -f "$(abspath $(firstword $(MAKEFILE_LIST)))" build-vscode PINNED_BUILD="$$pinned_build" EDITOR_PACKAGES_OUT="$$output"; \
	cd packages/vscode-extension && SPEC_EDITOR_VSIX="$$output/$$revision/spec-editor-vscode-$$revision.vsix" npm run test-sections-vsix
