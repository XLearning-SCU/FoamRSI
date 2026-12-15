#!/usr/bin/env bash
set -euo pipefail
RSI_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export RSI_METHOD=foamrsi
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="${RSI_ROOT}/src${PYTHONPATH:+:${PYTHONPATH}}"
cd -- "$RSI_ROOT"
exec python -m rsi.cli "$@"
