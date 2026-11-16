#!/usr/bin/env bash
# Rerun everything with fixed seeds:  bash scripts/run_all.sh [--quick]
#   --quick: fast tests only, 24 h closed loops, no GRU retraining.
# The PlantSim (stack) steps need STACK_ROOT = a checkout of origin/mayssam/multi-node, e.g.
#   git worktree add --detach ../../stack_b795ab6 b795ab6 && export STACK_ROOT=$(realpath ../../stack_b795ab6)
#   uv pip install --python .venv/bin/python -e "$STACK_ROOT/security" paho-mqtt
set -euo pipefail
cd "$(dirname "$0")/.."
PY=${PY:-.venv/bin/python}
export PYTHONPATH=.
HOURS=48; QUICK=0
if [[ "${1:-}" == "--quick" ]]; then HOURS=24; QUICK=1; MARK=(-m "not slow"); else MARK=(); fi

echo "== tests"
$PY -m pytest -q "${MARK[@]}"

if [[ $QUICK == 0 ]]; then
  echo "== B3-B5: train + benchmark the GRUs (seed 0)"
  $PY tools/train_gru.py demand
  if [[ -n "${STACK_ROOT:-}" ]]; then $PY tools/train_gru.py ambient; else echo "   (ambient GRU skipped: STACK_ROOT not set)"; fi
fi

echo "== A7 on the twin: rule vs MPC + persistence vs MPC + GRU (${HOURS} h, jittered demand)"
$PY examples/closed_loop.py --hours "$HOURS" --policies rule,mpc_persistence,mpc_gru --out "results/B_A7_twin_${HOURS}h"

if [[ -n "${STACK_ROOT:-}" ]]; then
  echo "== A7 on the stack simulator (PlantSim, rig_model.py): fixed plan vs MPC x 3 forecasters (${HOURS} h)"
  $PY -m edge_ai.harness --hours "$HOURS" --policies fixed,mpc,mpc:seasonal_naive,mpc:gru --out "results/B_A7_plantsim_${HOURS}h"
else
  echo "== PlantSim comparison skipped: STACK_ROOT not set"
fi

echo "== C3: dry run, fake publisher -> rig logger -> replay (6 h, no network)"
rm -rf results/C3_dry_run
NATS_PASS_PLANNER=dry-run NATS_PASS_DEVWATCH=dry-run $PY tools/dry_run.py --hours 6 --out results/C3_dry_run
