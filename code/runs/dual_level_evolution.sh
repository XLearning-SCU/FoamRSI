#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/stages/launch.bash"
run_python -u "$RSI_ROOT/runs/experiments/run_plan.py" "$@"
