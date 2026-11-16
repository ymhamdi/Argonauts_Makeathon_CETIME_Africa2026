#!/usr/bin/env bash
# Rerun everything with fixed seeds:  bash scripts/run_all.sh [--quick]
#   --quick: fast tests only and a 24 h closed loop (instead of all tests + 48 h).
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
export PYTHONPATH=.
HOURS=48
if [[ "${1:-}" == "--quick" ]]; then HOURS=24; MARK=(-m "not slow"); else MARK=(); fi

echo "== tests"
$PY -m pytest -q "${MARK[@]}"

echo "== A7: closed loop, rule vs MPC + persistence (${HOURS} h, jittered demand)"
$PY examples/closed_loop.py --hours "$HOURS" --policies rule,mpc_persistence --out results/A7_closed_loop
