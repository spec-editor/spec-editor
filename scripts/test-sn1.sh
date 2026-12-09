#!/usr/bin/env bash
#
# @implements REQ-224 -- one command: run the core and plugin pytest
# suites on sn1 with 12-16 xdist workers against a snapshot of the working
# tree, bring back the junit report, and print the parallel wall time next to
# the serial run wall time.
#
# The snapshot is rsynced straight from the working tree (uncommitted changes
# included) to sn1 over ssh -- nothing is pushed to the public origin.
#
# Usage:
#   scripts/test-sn1.sh [--workers N] [--measure-serial] [-- <extra pytest args>]
#   --measure-serial  also run the suites serially on sn1 and record its wall time
#   SN1_HOST=sn1 SN1_DIR=spec-editor-pytest-snapshot SN1_SERIAL_SECONDS=<s>  (overrides)
#   SN1_LIVE_PYTHON=3.14  minor version of the live installation the run must match
#   SN1_OUT_DIR=<dir>     where the logs and reports go (default runs/pytest-sn1)
set -uo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

HOST="${SN1_HOST:-sn1}"
REMOTE_DIR="${SN1_DIR:-spec-editor-pytest-snapshot}"
LIVE_PYTHON="${SN1_LIVE_PYTHON:-3.14}"
OUT_DIR="${SN1_OUT_DIR:-$REPO/runs/pytest-sn1}"
SERIAL_FILE="$OUT_DIR/serial-seconds"
SUITES="tests $(ls -d plugins/*/tests 2>/dev/null | tr '\n' ' ')"  # operator 22.10: every plugin suite, the public tree names none
WORKERS=16
MEASURE_SERIAL=0
ARGS=()
while [ $# -gt 0 ]; do
  case "$1" in
    --workers) WORKERS="${2:-}"; shift 2 ;;
    --measure-serial) MEASURE_SERIAL=1; shift ;;
    --) shift; ARGS=("$@"); break ;;
    *) ARGS+=("$1"); shift ;;
  esac
done
if ! [[ "$WORKERS" =~ ^[0-9]+$ ]] || [ "$WORKERS" -lt 12 ] || [ "$WORKERS" -gt 16 ]; then
  echo "workers must be between 12 and 16 (got '$WORKERS')" >&2
  exit 2
fi

QARGS=""
for a in ${ARGS[@]+"${ARGS[@]}"}; do QARGS+=" $(printf '%q' "$a")"; done

mkdir -p "$OUT_DIR"
rm -f "$OUT_DIR/python-version" "$OUT_DIR/python-mismatch.txt"
echo "snapshot -> $HOST:$REMOTE_DIR"
rsync -az --delete \
  --exclude '.git/' --exclude 'node_modules/' --exclude '.venv/' --exclude '.next/' \
  --exclude 'target/' --exclude 'dist/' --exclude 'dist-native/' --exclude '__pycache__/' \
  --exclude 'runs/' --exclude 'packages/e2e/runs/' \
  "$REPO/" "$HOST:$REMOTE_DIR/" || { echo "snapshot upload failed" >&2; exit 1; }

# Run pytest remotely; the wall time of the pytest run itself is measured on sn1.
# $1 = label, $2 = xdist option ("-n N" or "-n 0"). Prints "PYTHON <version>" and "WALL <seconds>".
# @implements REQ-473 -- the environment is built with python3.14 -m venv (the OS-package CPython
# next to the untouched system Python, no uv); a .venv of another Python is rebuilt.
# @implements REQ-474 -- the remote run prints the Python version it runs with.
remote_run() {
  ssh "$HOST" "set -u; cd $REMOTE_DIR \
    && { [ -x .venv/bin/python3.14 ] || { rm -rf .venv && python3.14 -m venv .venv; }; } \
    && echo \"PYTHON \$(.venv/bin/python -c 'import platform; print(platform.python_version())')\" \
    && .venv/bin/pip install -q -e '.[dev]' \
    && s=\$(date +%s) \
    && { .venv/bin/python -m pytest $SUITES $2 -p no:cacheprovider --junitxml=junit-$1.xml$QARGS; rc=\$?; } \
    ; e=\$(date +%s); echo \"WALL \$((e - s))\"; exit \${rc:-1}"
}

wall_of() { sed -n 's/^WALL \([0-9]*\)$/\1/p' "$1" | tail -n 1; }

remote_run parallel "-n $WORKERS" 2>&1 | tee "$OUT_DIR/parallel.log"
STATUS=${PIPESTATUS[0]}
PAR_WALL="$(wall_of "$OUT_DIR/parallel.log")"
rsync -az "$HOST:$REMOTE_DIR/junit-parallel.xml" "$OUT_DIR/junit-parallel.xml" \
  || { echo "fetching junit report failed" >&2; exit 1; }

if [ "$MEASURE_SERIAL" = 1 ]; then
  remote_run serial "-n 0" 2>&1 | tee "$OUT_DIR/serial.log"
  wall_of "$OUT_DIR/serial.log" > "$SERIAL_FILE"
  rsync -az "$HOST:$REMOTE_DIR/junit-serial.xml" "$OUT_DIR/junit-serial.xml" || true
fi
SERIAL_WALL="${SN1_SERIAL_SECONDS:-$(cat "$SERIAL_FILE" 2>/dev/null || true)}"

fmt() { printf '%dh %02dm %02ds' $(($1 / 3600)) $(($1 % 3600 / 60)) $(($1 % 60)); }
if [ -n "$SERIAL_WALL" ] && [ -n "$PAR_WALL" ]; then
  LINE="Wall time on $HOST: parallel ($WORKERS workers) $(fmt "$PAR_WALL") | serial $(fmt "$SERIAL_WALL")"
else
  LINE="Wall time on $HOST: parallel ($WORKERS workers) ${PAR_WALL:+$(fmt "$PAR_WALL")} | serial not measured (rerun with --measure-serial or set SN1_SERIAL_SECONDS)"
fi
echo "$LINE" | tee "$OUT_DIR/wall-time.txt"
echo "junit report: $OUT_DIR/junit-parallel.xml"

# @implements REQ-474 -- record the verification's Python version and report a run on another
# minor version than the live installation's as a mismatch; such a run never exits 0.
RUN_PYTHON="$(sed -n 's/^PYTHON \([0-9][0-9.]*\)$/\1/p' "$OUT_DIR/parallel.log" | tail -n 1)"
echo "${RUN_PYTHON:-unknown}" > "$OUT_DIR/python-version"
RUN_MINOR="$(echo "$RUN_PYTHON" | cut -d. -f1-2)"
if [ "$RUN_MINOR" = "$LIVE_PYTHON" ]; then
  echo "Python on $HOST: $RUN_PYTHON (live installation $LIVE_PYTHON)"
else
  echo "PYTHON VERSION MISMATCH on $HOST: verification ran ${RUN_PYTHON:-an unknown Python}, live installation runs $LIVE_PYTHON" | tee "$OUT_DIR/python-mismatch.txt" >&2
  [ "$STATUS" = 0 ] && STATUS=3
fi
exit $STATUS
