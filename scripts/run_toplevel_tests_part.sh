#!/usr/bin/env bash
# @implements REQ-216: run three serial, isolated parts of sorted tests/*.py.
# Each part has its own command: bash scripts/run_toplevel_tests_part.sh K
# Check coverage alone with --check-coverage; no argument runs all three parts.
set -uo pipefail
k="${1:-all}"
if [ "$#" -gt 1 ]; then
  echo "usage: run_toplevel_tests_part.sh <0|1|2|all|--check-coverage>" >&2
  exit 2
fi
case "$k" in
  0|1|2|all|--check-coverage) ;;
  *) echo "part must be 0, 1 or 2 (or all / --check-coverage)" >&2; exit 2 ;;
esac
cd "$(dirname "$0")/.." || exit 1

shopt -s nullglob
test_files=(tests/*.py)
if [ "${#test_files[@]}" -eq 0 ]; then
  echo "no tests/*.py files found" >&2
  exit 1
fi
export LC_ALL=C
files=$(printf '%s\n' "${test_files[@]}" | sort) || exit 1
select_part() {
  printf '%s\n' "$files" | awk -v k="$1" '(NR-1)%3==k'
}
# Compare sorted multisets, retaining duplicates so omissions and overlaps fail.
covered=$(for part in 0 1 2; do select_part "$part" || exit 1; done | sort) || exit 1
if [ "$covered" != "$files" ]; then
  echo "parts do not cover tests/*.py exactly once" >&2
  exit 1
fi
echo "Coverage: ${#test_files[@]} files, each in exactly one of three parts"
if [ "$k" = --check-coverage ]; then
  exit 0
fi
if [ "$k" = all ]; then
  for part in 0 1 2; do
    bash scripts/run_toplevel_tests_part.sh "$part" || exit $?
  done
  exit 0
fi

reg="${HOME}/.spec-editor/projects.json"
registry_checksum() {
  if [ -e "$reg" ] || [ -L "$reg" ]; then
    shasum -a 256 "$reg"
  else
    echo absent
  fi
}
before=$(registry_checksum) || exit 1
part_files=()
while IFS= read -r file; do
  part_files+=("$file")
done < <(select_part "$k")
if [ "${#part_files[@]}" -eq 0 ]; then
  echo "part $k is empty" >&2
  exit 1
fi
isolation=$(mktemp -d) || exit 1
echo "Part $k: ${#part_files[@]} files; real registry before: $before"
started=$SECONDS
SPEC_EDITOR_HOME="$isolation" SPEC_EDITOR_LOOP_STATE_DIR="$isolation" \
  SPEC_EDITOR_QUEUE_URL="file://$isolation/queue" PYTEST_ADDOPTS= \
  python -m pytest -q -p no:xdist -p no:cacheprovider -o addopts= -rfE --tb=line \
    --durations=10 "${part_files[@]}" 2>&1 | tee "$isolation/pytest.log"
rc=${PIPESTATUS[0]}
elapsed=$((SECONDS - started))
after=$(registry_checksum) || exit 1
if [ "$before" != "$after" ]; then
  echo "projects.json of the real home changed" >&2
  exit 1
fi
echo "Part $k: ${elapsed}s, pytest exit $rc; real registry unchanged: $after"
if grep -Eq '[0-9]+ (failed|errors?)|RuntimeError: process project is not bound' "$isolation/pytest.log"; then
  echo "part $k reported failed tests, errors or an unbound process project" >&2
  if [ "$rc" -eq 0 ]; then rc=1; fi
fi
if [ "$elapsed" -gt 600 ]; then
  echo "part $k exceeded the 600 s acceptance timeout" >&2
  exit 1
fi
exit "$rc"
