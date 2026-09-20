#!/usr/bin/env bash
#
# The one way to run this suite — mirrors AgentsPodium's
# apps/account/e2e/run.sh (see packages/e2e-kit/README.md's origin note).
#
# Everything a run produces lives in one folder: packages/e2e/runs/<time
# stamp>/ — screenshots per step (inside its Playwright HTML report),
# mp4 + poster per demo scenario, the HTML report itself, and a
# summary.md table. This script runs the tests, points at that folder, and
# — when a person is watching — opens the report at the end.
#
# Usage:
#   ./run.sh                      # checks (tests/), ~20s
#   ./run.sh --grep "S4"          # one scenario's check
#   ./run.sh --no-report          # never open the report (CI, or a quick check)
#   ./run.sh --demo               # film the demo clips (demos/), ~3.5 min for all 8
#   ./run.sh --demo --grep "S1"   # film just one scenario
#
# Exit code is the test run's own: the report must never turn a red run green.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

OPEN_REPORT=auto
PROJECT=e2e
ARGS=()
for arg in "$@"; do
  case "$arg" in
    --no-report) OPEN_REPORT=no ;;
    --report)    OPEN_REPORT=yes ;;
    --demo)      PROJECT=demo ;;
    --project=*) PROJECT="${arg#--project=}" ;;
    *)           ARGS+=("$arg") ;;
  esac
done

# The kit is built before every run — the demo/checks import the already
# built package (file:../e2e-kit), and a forgotten build would look like
# "module not found", not "not built".
KIT=../e2e-kit
if [ -d "$KIT" ] && [ -n "$(find "$KIT/src" -newer "$KIT/dist/index.js" -name '*.ts' 2>/dev/null || echo rebuild)" ]; then
  (cd "$KIT" && npm run --silent build) || { echo "e2e-kit build failed"; exit 1; }
fi

npx playwright test --project="$PROJECT" ${ARGS[@]+"${ARGS[@]}"}
STATUS=$?

# playwright.config.ts picks a fresh runs/<timestamp>/ at load time and points
# `E2E_RUN_DIR` at it; `runs/latest` is flipped to it by global-teardown.ts
# once the run (pass or fail) is over — read it back rather than
# recomputing the timestamp here, so this always names the folder Playwright
# actually used.
RUN_DIR="$(readlink runs/latest 2>/dev/null || true)"
[ -n "$RUN_DIR" ] && [ ! -d "$RUN_DIR" ] && RUN_DIR="runs/$RUN_DIR"

echo
if [ -n "$RUN_DIR" ]; then
  echo "run folder:   $RUN_DIR"
  echo "summary:      $RUN_DIR/summary.md"
  [ "$PROJECT" = demo ] && echo "videos:       $RUN_DIR/*.mp4 (+ *.jpg posters; web only, no vertical re-encode)"
  REPORT_DIR="$RUN_DIR/report"
else
  echo "no run folder found — did global-setup even start?"
  REPORT_DIR=""
fi

# `show-report` serves the report and blocks until Ctrl+C, which is right for
# a person and wrong for anything unattended — a CI job or an agent would
# hang there forever. So: only when a terminal is actually attached.
if [ "$OPEN_REPORT" = no ] || { [ "$OPEN_REPORT" = auto ] && { [ ! -t 1 ] || [ -n "${CI:-}" ]; }; }; then
  [ -n "$REPORT_DIR" ] && echo "report:       npx playwright show-report $REPORT_DIR"
  exit $STATUS
fi

if [ -z "$REPORT_DIR" ] || [ ! -f "$REPORT_DIR/index.html" ]; then
  echo "no report was written (did the run start?)"
  exit $STATUS
fi

echo
echo "opening the Playwright report — Ctrl+C to close it"
npx playwright show-report "$REPORT_DIR"
exit $STATUS
