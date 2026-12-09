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
#   ./run.sh --no-report --grep @mcp-write-delete # specs calling write_element/delete_element (REQ-213)
#   ./run.sh --demo               # film screencasts 1-2 (REQ-284/285), no separate model-browsing film
#   ./run.sh --demo --grep @release-gallery # 12 release screenshots (REQ-201)
#   ./run.sh --demo --grep @release-demo-main-path # screencast 1 only (REQ-284); -traces: screencast 2 (REQ-285)
#   ./run.sh --demo --grep @release-gallery-videos # films the videos, then the gallery page listing them (REQ-286)
#   ./run.sh --demo --narrate --grep @release-demo-main-path # paced by its voice-over, + runs/<run>/voiceover/main-path.mp4
#                                 (narration/main-path.yaml; key: ELEVENLABS_API_KEY or ELEVENLABS_API_KEY_FILE)
#
# Exit code is the test run's own: the report must never turn a red run green.
# The one exception is the REQ-239 release gate below: a full, unfiltered
# checks run that passes at least 95 percent exits 0 and says so.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

# @implements REQ-207 -- refuse scratch specs before starting Playwright or
# building the fixture, even when the caller has not run make lint.
python3 ../../scripts/check_e2e_no_tmp_specs.py || exit $?

OPEN_REPORT=auto
PROJECT=e2e
ARGS=()
for arg in "$@"; do
  case "$arg" in
    --no-report) OPEN_REPORT=no ;;
    --report)    OPEN_REPORT=yes ;;
    --demo)      PROJECT=demo ;; # @implements REQ-200 -- Atlas recording + MP4/poster via Film
    --narrate)   export SCREENCAST_NARRATION=1 ;; # @implements REQ-284 @implements REQ-285 -- voice-over, demos/demo-helpers.ts
    --project=*) PROJECT="${arg#--project=}" ;;
    *)           ARGS+=("$arg") ;;
  esac
done

# @implements REQ-200 @implements REQ-284 @implements REQ-285 @implements REQ-286
# The unfiltered demo records the two screencasts (no separate model-browsing film) and publishes their gallery.
if [ "$PROJECT" = demo ] && [ "${#ARGS[@]}" -eq 0 ]; then
  # @implements REQ-284 @implements REQ-285 -- the two screencasts and the
  # gallery page listing both videos (file order = run order, one worker).
  ARGS=(main-path.spec.ts traceability.spec.ts video-gallery.spec.ts)
fi

# @implements REQ-284 @implements REQ-285 @implements REQ-286 -- a bare demo
# tag selects that tag only: `--grep @release-demo` must not also film
# @release-demo-main-path/-traces, nor `--grep @release-gallery` the video page.
# The video gallery page lists the films of its own run, so a run selecting
# only @release-gallery-videos films them first into the same run folder;
# @release-demo-last-frame (REQ-285) checks the frames of the two screencasts;
# @release-demo-set (REQ-285) checks the run folder holds the traceability film and no main-path file.
FILMS=()
if [ "$PROJECT" = demo ]; then
  for i in "${!ARGS[@]}"; do
    TAG="${ARGS[$i]#--grep=}"
    [ "${ARGS[$i]}" = --grep ] && TAG="${ARGS[$((i + 1))]:-}"
    case "$TAG" in
      @release-gallery-videos) FILMS=(main-path.spec.ts traceability.spec.ts) ;;
      @release-demo-last-frame) FILMS=(main-path.spec.ts traceability.spec.ts) ;;
      @release-demo-set) FILMS=(traceability.spec.ts) ;; # @implements REQ-285 -- traceability film only, no main-path file
      @release-demo-traces-set) FILMS=(traceability.spec.ts) ;; # @implements REQ-285
    esac
    case "${ARGS[$i]}" in
      --grep=@*) [[ "${ARGS[$i]#--grep=}" =~ ^@[A-Za-z0-9_-]+$ ]] && ARGS[$i]="${ARGS[$i]}(?![\\w-])" ;;
      @*) [ "$i" -gt 0 ] && [ "${ARGS[$((i - 1))]}" = --grep ] \
            && [[ "${ARGS[$i]}" =~ ^@[A-Za-z0-9_-]+$ ]] && ARGS[$i]="${ARGS[$i]}(?![\\w-])" ;;
    esac
  done
fi

# @implements WID-046 -- the acceptance commands select scenarios by spec file
# and --grep tag through this script.
# @implements WID-012 -- AC-26/AC-27 run this script as separate, possibly
# overlapping processes. Every run shares packages/frontend/.next and
# .fixture/ (the frontend build), so two at once break each other's
# `next build` / teardown. One run at a time: a later run waits on this
# mkdir lock (atomic; flock is absent on macOS), and a lock whose holder PID
# is dead is taken over.
LOCK=runs/.run.lock
mkdir -p runs
until mkdir "$LOCK" 2>/dev/null; do
  holder="$(cat "$LOCK/pid" 2>/dev/null || true)"
  if [ -n "$holder" ] && ! kill -0 "$holder" 2>/dev/null; then
    rm -rf "$LOCK"
    continue
  fi
  sleep 1
done
echo $$ > "$LOCK/pid"
LOCK_HELD=yes
release_lock() {
  # The EXIT trap may run after another invocation has acquired this lock.
  if [ "$LOCK_HELD" = yes ]; then
    LOCK_HELD=no
    if [ "$(cat "$LOCK/pid" 2>/dev/null)" = "$$" ]; then
      rm -f "$LOCK/pid"
      rmdir "$LOCK"
    fi
  fi
}
trap release_lock EXIT
trap 'exit 130' INT TERM

# @implements REQ-200 -- own the output folder before starting Playwright.
# A failed setup may never update runs/latest, and a subsequent run may update
# it before this script prints its report. Neither can change this run's path.
RUN_DIR="$(mktemp -d "$PWD/runs/$(date -u +%Y-%m-%d_%H-%M-%S)-XXXXXX")" || exit 1
export E2E_RUN_DIR="$RUN_DIR"

# The kit is built before every run — the demo/checks import the already
# built package (file:../e2e-kit), and a forgotten build would look like
# "module not found", not "not built".
KIT=../e2e-kit
if [ -d "$KIT" ] && [ -n "$(find "$KIT/src" -newer "$KIT/dist/index.js" -name '*.ts' 2>/dev/null || echo rebuild)" ]; then
  (cd "$KIT" && npm run --silent build) || { echo "e2e-kit build failed"; exit 1; }
fi

# @implements MOD-011.classify_verify_environment (COM-1028) -- a global-setup crash exits
# with its own code (87) and one marker line, not the generic test failure 1.
rm -f .setup-error
# @implements REQ-221 -- the serial recording project runs on one worker.
WORKERS_ARG=()
[ "$PROJECT" = demo ] && WORKERS_ARG=(--workers=1)
# @implements REQ-239 -- only known execution/reporting options preserve a full
# check run. Filters, early stopping, alternate configs and snapshot updates
# keep Playwright's own exit code. Unknown options cannot opt into the gate.
FULL_RUN=no
if [ "$PROJECT" = e2e ]; then
  FULL_RUN=yes
  VALUE_NEXT=no
  for arg in ${ARGS[@]+"${ARGS[@]}"}; do
    if [ "$VALUE_NEXT" = yes ]; then VALUE_NEXT=no; continue; fi
    case "$arg" in
      -j|--workers|--reporter|--add-reporter|--retries|--timeout|--repeat-each|--trace|--global-timeout|--output|--tsconfig) VALUE_NEXT=yes ;;
      --workers=*|--reporter=*|--add-reporter=*|--retries=*|--timeout=*|--repeat-each=*|--trace=*|--global-timeout=*|--output=*|--tsconfig=*|-j[0-9]*) ;;
      --headed|--forbid-only|--fully-parallel|--quiet|--fail-on-flaky-tests) ;;
      *) FULL_RUN=no ;;
    esac
  done
fi
FILM_STATUS=0
if [ "${#FILMS[@]}" -gt 0 ]; then
  npx playwright test --project=demo --workers=1 "${FILMS[@]}"
  FILM_STATUS=$?
fi
if [ "$FILM_STATUS" -eq 0 ] && [ "$FULL_RUN" = yes ]; then
  # --add-reporter preserves both configured and explicitly selected reporters.
  # @implements REQ-239 -- --reporter=list replaces the configured reporters;
  # restore the summary AC-3 reads, including skipped tests in its denominator.
  # Structured outcomes still decide the process exit status separately.
  GATE_REPORTER="$PWD/reporters/req239-gate.ts"
  EXTRA_REPORTERS="$GATE_REPORTER"
  REPORTER_OVERRIDE=no
  for i in ${!ARGS[@]}; do
    case "${ARGS[$i]}" in
      --reporter|--reporter=*) REPORTER_OVERRIDE=yes ;;
      --add-reporter) EXTRA_REPORTERS="${ARGS[$((i + 1))]:-},$GATE_REPORTER" ;;
      --add-reporter=*) EXTRA_REPORTERS="${ARGS[$i]#--add-reporter=},$GATE_REPORTER" ;;
    esac
  done
  if [ "$REPORTER_OVERRIDE" = yes ]; then
    EXTRA_REPORTERS="$PWD/reporters/summary-reporter.ts,$EXTRA_REPORTERS"
  fi
  [ -t 1 ] && export FORCE_COLOR="${FORCE_COLOR:-1}"
  npx playwright test --project="$PROJECT" ${WORKERS_ARG[@]+"${WORKERS_ARG[@]}"} ${ARGS[@]+"${ARGS[@]}"} \
    --forbid-only --add-reporter="$EXTRA_REPORTERS" 2>&1 \
    | tee "$RUN_DIR/playwright-output.log"
  STATUS=${PIPESTATUS[0]}
elif [ "$FILM_STATUS" -eq 0 ]; then
  npx playwright test --project="$PROJECT" ${WORKERS_ARG[@]+"${WORKERS_ARG[@]}"} ${ARGS[@]+"${ARGS[@]}"}
  STATUS=$?
else
  # A gallery must never publish recordings from an incomplete filming pass.
  STATUS=$FILM_STATUS
fi
if [ -s .setup-error ]; then
  STATUS=87
  echo "E2E_SETUP_FAILED: $(head -n 1 .setup-error)"
fi
# The report viewer below can block for as long as it is open; free the lock first.
release_lock

echo
echo "run folder:   $RUN_DIR"
echo "summary:      $RUN_DIR/summary.md"
[ "$PROJECT" = demo ] && echo "videos:       $RUN_DIR/*.mp4 (+ *.jpg posters; web only, no vertical re-encode)"
# @implements REQ-201 -- expose the folder of stable release image names.
[ -d "$RUN_DIR/gallery" ] && echo "gallery:      $RUN_DIR/gallery/"
REPORT_DIR="$RUN_DIR/report"

# `show-report` serves the report and blocks until Ctrl+C, which is right for
# a person and wrong for anything unattended — a CI job or an agent would
# hang there forever. So: only when a terminal is actually attached.
if [ "$OPEN_REPORT" = no ] || { [ "$OPEN_REPORT" = auto ] && { [ ! -t 1 ] || [ -n "${CI:-}" ]; }; }; then
  [ -n "$REPORT_DIR" ] && echo "report:       npx playwright show-report $REPORT_DIR"
  exit $STATUS
fi

if [ ! -f "$REPORT_DIR/index.html" ]; then
  echo "no report was written (did the run start?)"
  exit $STATUS
fi

echo
echo "opening the Playwright report — Ctrl+C to close it"
npx playwright show-report "$REPORT_DIR"
exit $STATUS
