#!/usr/bin/env bash
#
# @implements REQ-222 -- one command: run the e2e suite on sn1 with 12-16
# workers against a snapshot of the working tree, bring back summary.md and
# the report, and state the wall time next to the 1.5 h serial time.
#
# @implements REQ-310 -- the runner leaves out the screenshot specs
# (E2E_SKIP_SCREENSHOTS=1); compare-pass-rates.mjs bounds the runner/local gap.
#
# The snapshot is rsynced straight from the working tree (uncommitted changes
# included) to sn1 over ssh — nothing is pushed to the public origin.
#
# Usage:
#   ./run-sn1.sh [--workers N] [-- <extra playwright args, e.g. --grep S4>]
#   E2E_SN1_HOST=sn1 E2E_SN1_DIR=spec-editor-e2e-snapshot  (overrides)
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
REPO="$(cd ../.. && pwd)"

HOST="${E2E_SN1_HOST:-sn1}"
REMOTE_DIR="${E2E_SN1_DIR:-spec-editor-e2e-snapshot}"
WORKERS=14
SERIAL_SECONDS=5400 # 1.5 h serial run
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --workers) WORKERS="$2"; shift 2 ;;
    --) shift; ARGS=("$@"); break ;;
    *) ARGS+=("$1"); shift ;;
  esac
done
if ! [[ "$WORKERS" =~ ^[0-9]+$ ]] || [ "$WORKERS" -lt 12 ] || [ "$WORKERS" -gt 16 ]; then
  echo "workers must be between 12 and 16 (got '$WORKERS')" >&2
  exit 2
fi

START=$(date +%s)
echo "snapshot -> $HOST:$REMOTE_DIR"
rsync -az --delete \
  --exclude '.git/' --exclude 'node_modules/' --exclude '.next/' --exclude '.venv/' \
  --exclude 'packages/e2e/runs/' --exclude 'packages/e2e/.fixture/' \
  "$REPO/" "$HOST:$REMOTE_DIR/" || { echo "snapshot upload failed" >&2; exit 1; }

# Quote extra args for the remote shell.
QARGS=""
for a in ${ARGS[@]+"${ARGS[@]}"}; do QARGS+=" $(printf '%q' "$a")"; done
ssh "$HOST" "set -e; cd $REMOTE_DIR/packages/frontend && npm ci --silent; \
  cd ../e2e-kit && npm ci --silent; cd ../e2e && npm ci --silent && \
  E2E_SKIP_SCREENSHOTS=1 E2E_WORKERS=$WORKERS CI=1 ./run.sh --no-report$QARGS"
STATUS=$?
END=$(date +%s)
WALL=$((END - START))

# Bring back the newest run folder (summary.md + report).
REMOTE_RUN="$(ssh "$HOST" "cd $REMOTE_DIR/packages/e2e/runs && ls -1d 20* | tail -n 1")"
if [ -z "$REMOTE_RUN" ]; then
  echo "no run folder found on $HOST" >&2
  exit "$([ "$STATUS" -ne 0 ] && echo "$STATUS" || echo 1)"
fi
mkdir -p runs
rsync -az "$HOST:$REMOTE_DIR/packages/e2e/runs/$REMOTE_RUN/" "runs/$REMOTE_RUN/" || { echo "fetching run folder failed" >&2; exit 1; }

fmt() { printf '%dh %02dm %02ds' $(($1 / 3600)) $(($1 % 3600 / 60)) $(($1 % 60)); }
LINE="Wall time on $HOST with $WORKERS workers: $(fmt $WALL) (serial run: 1.5 h = $(fmt $SERIAL_SECONDS))"
{ echo; echo "## Wall time"; echo; echo "$LINE"; } >> "runs/$REMOTE_RUN/summary.md"
echo "$LINE" > "runs/$REMOTE_RUN/wall-time.txt"
# The HTML report carries the same line as a banner above the Playwright app.
REPORT_HTML="runs/$REMOTE_RUN/report/index.html"
if [ -f "$REPORT_HTML" ]; then
  WALL_LINE="$LINE" perl -0pi -e 's{<body([^>]*)>}{<body$1><div id="e2e-wall-time" style="padding:8px 16px;font:600 14px sans-serif;background:#fff3cd;color:#3d2e00">$ENV{WALL_LINE}</div>}' "$REPORT_HTML"
fi

echo "$LINE"
echo "run folder:   runs/$REMOTE_RUN"
echo "summary:      runs/$REMOTE_RUN/summary.md"
echo "report:       npx playwright show-report runs/$REMOTE_RUN/report"
exit $STATUS
