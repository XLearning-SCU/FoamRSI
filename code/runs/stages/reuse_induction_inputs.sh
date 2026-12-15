#!/usr/bin/env bash
set -euo pipefail
source "$(dirname -- "${BASH_SOURCE[0]}")/launch.bash"
run_python -m rsi.reuse_initial_inputs "$@"
