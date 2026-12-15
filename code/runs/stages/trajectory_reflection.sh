#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/launch.bash"
run_python -u -m rsi.evolution_cli trajectory_reflection "$@"
