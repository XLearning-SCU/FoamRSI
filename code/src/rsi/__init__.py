"""FoamRSI: Dual-level Harness Evolution for agentic CFD simulation."""

import os
from pathlib import Path

os.environ.setdefault("RSI_METHOD", "foamrsi")

# Keep the original rsi.<module> imports and python -m entry points.
# Solver containers mount src/ alone. Host runs also load the evolution modules.
_package = Path(__file__).resolve().parent
_method = _package.parents[1] / "runs/method"
__path__.extend(str(_package / name) for name in ("agent", "models", "runtime", "results"))
if _method.is_dir():
    __path__.append(str(_method))
    __path__.extend(
        str(_method / name)
        for name in ("workflow", "induction", "reflection", "integration", "rollouts", "generation")
    )
