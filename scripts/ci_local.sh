#!/usr/bin/env bash
# Pre-push local CI runner in an Ubuntu 24.04 + Python 3.12 + Node 22 + Chromium
# Docker container mirroring GitHub Actions (`ubuntu-latest`).
#
# Always clones committed HEAD from the repository read-only, so untracked or
# ignored local files (plugins/, local.yaml, runtime/, .venv/) never leak into
# the test run.
#
# Usage:
#   scripts/ci_local.sh                       # run all Linux CI jobs
#   scripts/ci_local.sh fast                  # lint + ui-checks + wheel-smoke + frontend
#   scripts/ci_local.sh lint frontend         # run selected job(s)
#   scripts/ci_local.sh --rebuild lint        # rebuild Docker image first
#   scripts/ci_local.sh --list                # list available jobs
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
IMAGE="${SPEC_EDITOR_CI_IMAGE:-se-ci-local:latest}"
DOCKERFILE="${REPO_ROOT}/scripts/Dockerfile.ci"

ALL_JOBS=(lint ui-checks wheel-smoke frontend oss-core-only test312 public-tree)
FAST_JOBS=(lint ui-checks wheel-smoke frontend)

REBUILD=0
JOBS=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    --rebuild)
      REBUILD=1
      shift
      ;;
    --list)
      printf '%s\n' "${ALL_JOBS[@]}"
      exit 0
      ;;
    -h|--help)
      sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'
      exit 0
      ;;
    fast)
      JOBS+=("${FAST_JOBS[@]}")
      shift
      ;;
    all)
      JOBS+=("${ALL_JOBS[@]}")
      shift
      ;;
    *)
      JOBS+=("$1")
      shift
      ;;
  esac
done

if [[ ${#JOBS[@]} -eq 0 ]]; then
  JOBS=("${ALL_JOBS[@]}")
fi

if [[ -n "$(git -C "$REPO_ROOT" status --porcelain)" ]]; then
  echo "WARNING: working tree has uncommitted changes; ci_local.sh tests committed HEAD ($(git -C "$REPO_ROOT" rev-parse --short HEAD))." >&2
fi

if [[ "$REBUILD" -eq 1 ]] || ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
  echo "=== Building Docker CI image ${IMAGE} ==="
  docker build -t "$IMAGE" -f "$DOCKERFILE" "$REPO_ROOT/scripts"
fi

# Inner container script runs one job against a clean clone of HEAD.
read -r -d '' INNER_SCRIPT <<'EOS' || true
set -euo pipefail
JOB="$1"

rm -rf /tmp/ci-work
mkdir -p /tmp/ci-work/runner_temp /tmp/ci-work/cargo
export RUNNER_TEMP=/tmp/ci-work/runner_temp
export CARGO_HOME=/tmp/ci-work/cargo
export PATH="/opt/cargo/bin:${PATH}"

echo "=== [${JOB}] Cloning committed HEAD from /repo ==="
git clone --quiet /repo /tmp/ci-work/repo
cd /tmp/ci-work/repo
git log -1 --oneline

install_core() {
  if python -c "import pytest, pydantic, click, yaml, frontmatter, structlog" 2>/dev/null; then
    pip install --no-deps --no-build-isolation -q -e .
  else
    pip install --no-cache-dir -q -e ".[dev]"
  fi
}

case "$JOB" in
  lint)
    install_core
    ruff check src tests plugins/atlas
    ruff format --check src tests plugins/atlas
    mypy src --ignore-missing-imports
    python scripts/check_e2e_no_tmp_specs.py
    python scripts/lint_plugin_references.py
    ruff check --select F401,F821 --no-cache src tests
    ;;

  ui-checks)
    install_core
    python -m pytest tests/test_ui_checks.py tests/test_ui_language_scan.py -v --tb=short
    python -m src.ui.scan
    ;;

  wheel-smoke)
    python -m build --wheel --outdir "$RUNNER_TEMP/wheelhouse" .
    python -m venv "$RUNNER_TEMP/smoke-venv"
    smoke_python="$RUNNER_TEMP/smoke-venv/bin/python"
    smoke_cli="$RUNNER_TEMP/smoke-venv/bin/spec-editor"
    "$smoke_python" -m pip install --no-cache-dir -q "$RUNNER_TEMP"/wheelhouse/*.whl
    "$smoke_python" -c 'import importlib.metadata as m; assert m.version("spec-editor")'
    expected="$(tr -d '[:space:]' < VERSION)"
    actual="$(cd "$RUNNER_TEMP" && SPEC_EDITOR_HOME="$RUNNER_TEMP/smoke-home" "$smoke_cli" --version | awk '{print $NF}')"
    if [[ "$actual" != "$expected" ]]; then
      echo "spec-editor --version printed '$actual', VERSION is '$expected'" >&2
      exit 1
    fi
    mkdir -p "$RUNNER_TEMP/smoke-project"
    (
      cd "$RUNNER_TEMP"
      SPEC_EDITOR_HOME="$RUNNER_TEMP/smoke-home" "$smoke_cli" mcp install --help >/dev/null
      SPEC_EDITOR_HOME="$RUNNER_TEMP/smoke-home" "$smoke_cli" init --path "$RUNNER_TEMP/smoke-project" --non-interactive --methodology lean
    )
    test -n "$(ls -A "$RUNNER_TEMP/smoke-project")"
    ;;

  frontend)
    install_core
    (cd packages/frontend && npm ci --silent)
    node scripts/check-spec-id-markup.mjs --no-built
    node scripts/check-no-stub-controls.mjs
    node scripts/check-no-cyrillic-ui.mjs
    node scripts/check-frontend-test-placement.mjs
    (cd packages/frontend && npm test)
    (cd packages/frontend && npm run export)
    node scripts/check-spec-id-markup.mjs
    python -m pytest tests/test_e2e_spec_id_production_build.py -v --tb=short
    SPEC_EDITOR_FRONTEND_DIR=/tmp/ci-work/repo/packages/frontend/out \
      python -m pytest tests/test_new_project_from_zero.py -q -rA
    ;;

  oss-core-only)
    export SPEC_EDITOR_PROFILE=oss
    install_core
    python - <<'PY'
import sys
from pathlib import Path
from src.hooks import active_profile, get_plugin_origins

profile = active_profile()
assert profile.name == "oss", f"expected oss, got {profile.name!r}"
origins = get_plugin_origins()
outside = [o for o in origins if o.source != "builtin"]
assert not outside, f"oss profile loaded non-core plugins: {outside}"
plugins_root = Path("plugins").resolve()
leaked = sorted(
    name for name, mod in list(sys.modules.items())
    if getattr(mod, "__file__", None) and plugins_root in Path(mod.__file__).resolve().parents
)
assert not leaked, f"modules imported from plugins/ under oss: {leaked}"
print("oss boundary check OK")
PY
    python -m pytest tests/ -q --tb=short
    for package in e2e-kit e2e frontend; do
      (cd "packages/$package" && npm ci --silent)
    done
    (
      cd packages/e2e
      export PLAYWRIGHT_BROWSERS_PATH=/tmp/pw-node
      npx playwright install chromium >/dev/null
      SPEC_EDITOR_PROFILE=oss ./run.sh --no-report --grep @oss-e2e
    )
    ;;

  oss-e2e)
    export SPEC_EDITOR_PROFILE=oss
    install_core
    for package in e2e-kit e2e frontend; do
      (cd "packages/$package" && npm ci --silent)
    done
    (
      cd packages/e2e
      export PLAYWRIGHT_BROWSERS_PATH=/tmp/pw-node
      npx playwright install chromium >/dev/null
      SPEC_EDITOR_PROFILE=oss ./run.sh --no-report --grep @oss-e2e
    )
    ;;

  test312)
    install_core
    python scripts/check_llm_gateway_chokepoint.py
    python -m pytest tests/cli/test_mcp_install.py -q --tb=short
    python -m pytest tests/ -q --tb=short --cov=src --cov-report=term-missing:skip-covered
    ;;

  public-tree)
    install_core
    python scripts/check_public_tree.py
    python scripts/check_publication_snapshot.py --export "$RUNNER_TEMP/snapshot"
    cd "$RUNNER_TEMP/snapshot"
    install_core
    python -c "import src"
    python -m src --help >/dev/null
    ruff check src tests plugins/atlas
    ruff format --check src tests plugins/atlas
    mypy src --ignore-missing-imports
    for package in e2e-kit e2e frontend vscode-extension; do
      (cd "packages/$package" && npm ci --silent)
    done
    python -m pytest tests/ -q --tb=short
    ;;

  *)
    echo "Unknown job: ${JOB}" >&2
    exit 2
    ;;
esac

echo "=== JOB ${JOB} PASSED ==="
EOS

FAILED=()
for job in "${JOBS[@]}"; do
  echo ""
  echo "========================================================================"
  echo "Running CI job: ${job} (image: ${IMAGE})"
  echo "========================================================================"
  if ! docker run --rm --shm-size=2g \
    -e GIT_CONFIG_COUNT=1 \
    -e GIT_CONFIG_KEY_0=safe.directory \
    -e GIT_CONFIG_VALUE_0='*' \
    -v "${REPO_ROOT}:/repo:ro" \
    "$IMAGE" \
    bash -lc "$INNER_SCRIPT" _ "$job"; then
    FAILED+=("$job")
  fi
done

echo ""
echo "========================================================================"
if [[ ${#FAILED[@]} -eq 0 ]]; then
  echo "ALL LOCAL CI JOBS PASSED: ${JOBS[*]}"
  exit 0
else
  echo "FAILED LOCAL CI JOBS: ${FAILED[*]}" >&2
  exit 1
fi
