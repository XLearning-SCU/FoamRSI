# Shared setup for the two FoamRSI workflows and their individual stages.
RSI_ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd -P)"
export RSI_METHOD=foamrsi
export PYTHONDONTWRITEBYTECODE=1
unset RSI_TRAJECTORY_GENERATION_MULTIMODEL RSI_TRAJECTORY_GENERATION_ASSIGNMENT_FILE

run_cli() {
    exec python "$RSI_ROOT/runs/launch_model.py" "$RSI_ROOT/run.sh" "$@"
}

run_python() {
    export PYTHONPATH="$RSI_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
    exec python "$RSI_ROOT/runs/launch_model.py" python "$@"
}
