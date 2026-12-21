#!/usr/bin/env bash
# verify.sh - one verification entry point for The Agency.
#
# Usage (from the repository root):
#   scripts/verify.sh --fast             lint + quick checks (ruff check, node UI tests)
#   scripts/verify.sh --full             every check that can run on this host
#   scripts/verify.sh --changed <path>..  scoped lint/format + matching pytest for changed paths
#   scripts/verify.sh --bench [args]     run scripts/bench.py (performance baseline; args pass through)
#
# Exit codes: 0 every required check passed; 1 a required check failed;
#             2 usage/environment error; 3 --bench harness missing.
#
# Environment:
#   AGENCY_PYTHON   Python interpreter to use (default: .venv/Scripts/python.exe,
#                   .venv/bin/python, then python3/python on PATH)
#   AGENCY_E2E=1    run the Playwright e2e suite in --full (otherwise it is
#                   enumerated and skipped: the committed config starts ~28 servers)
#   VERIFY_LOG_DIR  directory for per-check logs (default: $TMPDIR/agency-verify)
#
# Requirements: bash (Git Bash on Windows: "C:\Program Files\Git\bin\bash.exe"),
# Python with the dev extra installed (pytest, ruff, mypy), Node for the UI tests,
# npm for the GUI build. Checks whose tool is missing are reported SKIP, never PASS.
set -u

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT" || exit 2

usage() { awk 'NR > 1 && /^#/ { sub(/^# ?/, ""); print; next } NR > 1 { exit }' "$0"; }

MODE=""
declare -a CHANGED=()
declare -a BENCH_ARGS=()
case "${1:-}" in
  --fast) MODE=fast ;;
  --full) MODE=full ;;
  --bench)
    MODE=bench
    shift
    BENCH_ARGS=("$@")
    ;;
  --changed)
    MODE=changed
    shift
    CHANGED=("$@")
    if [ ${#CHANGED[@]} -eq 0 ]; then
      echo "verify: --changed needs at least one path" >&2
      exit 2
    fi
    ;;
  "" | -h | --help) usage; exit 0 ;;
  *)
    echo "verify: unknown option '$1' (try --help)" >&2
    exit 2
    ;;
esac

LOG_DIR="${VERIFY_LOG_DIR:-${TMPDIR:-/tmp}/agency-verify}"
mkdir -p "$LOG_DIR" || exit 2

find_python() {
  if [ -n "${AGENCY_PYTHON:-}" ]; then
    if [ -x "$AGENCY_PYTHON" ] || command -v "$AGENCY_PYTHON" >/dev/null 2>&1; then
      echo "$AGENCY_PYTHON"
      return 0
    fi
    echo "verify: AGENCY_PYTHON='$AGENCY_PYTHON' is not executable" >&2
    return 1
  fi
  local candidate
  for candidate in .venv/Scripts/python.exe .venv/bin/python; do
    if [ -x "$candidate" ]; then echo "$candidate"; return 0; fi
  done
  for candidate in python3 python; do
    # The Windows Store alias exists on PATH but fails when run - reject it.
    if command -v "$candidate" >/dev/null 2>&1 && "$candidate" --version >/dev/null 2>&1; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

PY="$(find_python)" || {
  echo "verify: no usable Python interpreter. Set AGENCY_PYTHON (e.g. to a venv python)." >&2
  exit 2
}
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONIOENCODING=utf-8

if [ "$MODE" = bench ]; then
  BENCH="$ROOT/scripts/bench.py"
  if [ ! -f "$BENCH" ]; then
    echo "bench: not available - no benchmark harness exists in this repository yet."
    echo "       (documented in docs/refactor/SKIPPED.md; exit code 3 is reserved for this)"
    exit 3
  fi
  if [ ${#BENCH_ARGS[@]} -gt 0 ]; then
    exec "$PY" "$BENCH" "${BENCH_ARGS[@]}"
  fi
  exec "$PY" "$BENCH"
fi

NPM=""
if command -v npm >/dev/null 2>&1; then NPM=npm
elif command -v npm.cmd >/dev/null 2>&1; then NPM=npm.cmd
fi

declare -a RESULT_NAMES=() RESULT_STATUS=() RESULT_SECS=() RESULT_NOTE=()
FAILS=0
TOTAL_START=$(date +%s)

record() { # name status seconds [note]
  RESULT_NAMES+=("$1")
  RESULT_STATUS+=("$2")
  RESULT_SECS+=("$3")
  RESULT_NOTE+=("${4:-}")
  [ "$2" = FAIL ] && FAILS=$((FAILS + 1))
  return 0
}

run_check() { # name command...
  local name="$1" start end rc
  shift
  start=$(date +%s)
  echo "==> $name: $*"
  "$@" 2>&1 | tee "$LOG_DIR/$name.log"
  rc=${PIPESTATUS[0]}
  end=$(date +%s)
  if [ "$rc" -eq 0 ]; then
    record "$name" PASS $((end - start))
  else
    record "$name" FAIL $((end - start)) "exit $rc - log: $LOG_DIR/$name.log"
  fi
}

skip_check() { # name reason
  echo "==> $1: SKIP ($2)"
  record "$1" SKIP 0 "$2"
}

summary() {
  local i total
  total=$(($(date +%s) - TOTAL_START))
  echo
  echo "== verify summary ($MODE) =="
  for i in "${!RESULT_NAMES[@]}"; do
    printf '%-4s %-20s %5ss  %s\n' \
      "${RESULT_STATUS[$i]}" "${RESULT_NAMES[$i]}" "${RESULT_SECS[$i]}" "${RESULT_NOTE[$i]}"
  done
  echo "total: ${total}s   logs: $LOG_DIR"
  if [ "$FAILS" -gt 0 ]; then
    echo "RESULT: FAIL ($FAILS check(s) failed)"
    exit 1
  fi
  echo "RESULT: PASS"
  exit 0
}

check_lint() { run_check ruff-check "$PY" -m ruff check src/ tests/; }
check_format() { run_check ruff-format "$PY" -m ruff format --check src/ tests/; }
check_mypy() { run_check mypy "$PY" -m mypy src/; }
check_pytest() { run_check pytest "$PY" -m pytest tests -q -p no:cacheprovider; }

check_node() {
  if command -v node >/dev/null 2>&1; then
    run_check node-ui-tests node --test tests/*.test.mjs
  else
    skip_check node-ui-tests "node is not installed"
  fi
}

check_gui_build() {
  local before=$FAILS
  if [ -z "$NPM" ]; then skip_check gui-build "npm is not installed"; return; fi
  if [ ! -d gui/node_modules ]; then
    run_check gui-deps "$NPM" --prefix gui ci
    if [ "$FAILS" -gt "$before" ]; then
      skip_check gui-build "npm ci failed"
      return
    fi
  fi
  run_check gui-build "$NPM" --prefix gui run build
}

check_gui_e2e() {
  if [ -z "$NPM" ] || [ ! -d gui/node_modules ]; then
    skip_check gui-e2e "npm or gui/node_modules missing"
    return
  fi
  run_check gui-e2e-config "$NPM" --prefix gui exec -- playwright test --list
  if [ "${AGENCY_E2E:-0}" = "1" ]; then
    run_check gui-e2e "$NPM" --prefix gui run test:e2e
  else
    skip_check gui-e2e "AGENCY_E2E not set (the committed config starts ~28 servers)"
  fi
}

check_packaging() {
  if command -v uv >/dev/null 2>&1; then
    run_check packaging-wheel uv build --wheel
  else
    skip_check packaging-wheel "uv is not installed"
  fi
}

run_changed() {
  local p rel first expr
  local -a py_paths=() test_paths=() mjs_paths=() keys=()
  for p in "${CHANGED[@]}"; do
    if [ ! -e "$p" ]; then
      skip_check "changed:$p" "path does not exist"
    elif [ "${p%.py}" != "$p" ]; then
      py_paths+=("$p")
      case "$p" in tests/*) test_paths+=("$p") ;; esac
    elif [ "${p%.test.mjs}" != "$p" ]; then
      mjs_paths+=("$p")
    else
      skip_check "changed:$p" "not a Python file or .test.mjs - no scoped check"
    fi
  done
  if [ ${#py_paths[@]} -eq 0 ] && [ ${#mjs_paths[@]} -eq 0 ]; then
    # Fail closed: a scoped gate that ran nothing is not a pass.
    record changed-scope FAIL 0 "no runnable path (pass .py or .test.mjs files)"
  fi
  if [ ${#py_paths[@]} -gt 0 ]; then
    run_check changed-ruff-check "$PY" -m ruff check "${py_paths[@]}"
    run_check changed-ruff-format "$PY" -m ruff format --check "${py_paths[@]}"
  fi
  if [ ${#mjs_paths[@]} -gt 0 ]; then
    if command -v node >/dev/null 2>&1; then
      run_check changed-node-tests node --test "${mjs_paths[@]}"
    else
      skip_check changed-node-tests "node is not installed"
    fi
  fi
  if [ ${#test_paths[@]} -gt 0 ]; then
    run_check changed-pytest "$PY" -m pytest "${test_paths[@]}" -q -p no:cacheprovider
  elif [ ${#py_paths[@]} -gt 0 ]; then
    for p in "${py_paths[@]}"; do
      rel="${p#src/agency/}"
      first="${rel%%/*}"
      [ "$first" = "$rel" ] && first="$(basename "$rel" .py)"
      keys+=("$first")
    done
    expr="$(printf '%s or ' "${keys[@]}")"
    expr="${expr% or }"
    # pytest exit 5 (nothing selected) counts as FAIL: a scoped run with no tests is not a pass.
    run_check changed-pytest "$PY" -m pytest tests -q -p no:cacheprovider -k "$expr"
  fi
}

case "$MODE" in
  fast)
    check_lint
    check_node
    ;;
  full)
    check_lint
    check_format
    check_mypy
    check_pytest
    check_node
    check_gui_build
    check_gui_e2e
    check_packaging
    ;;
  changed) run_changed ;;
esac

summary
