"""Model selection and private credential routing for FoamRSI."""

import os
from pathlib import Path
import sys


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from rsi.model_credentials import DEFAULT_MODEL, resolve_generation_credentials
from rsi.multimodel import MODELS


def launch_args(argv):
    command = []
    model = None
    args = iter(argv)
    for arg in args:
        if arg == "--":
            command.extend([arg, *args])
            break
        if arg == "--model":
            value = next(args, None)
            if value is None:
                raise ValueError("--model requires a model name")
        elif arg.startswith("--model="):
            value = arg.split("=", 1)[1]
        else:
            command.append(arg)
            continue
        if value not in MODELS:
            raise ValueError("Supported --model values: " + ", ".join(MODELS))
        if model is not None:
            raise ValueError("Pass --model only once")
        model = value
    if not command:
        raise ValueError("Missing command")
    return command, model


def main():
    try:
        command, model = launch_args(sys.argv[1:])
    except ValueError as error:
        raise SystemExit(str(error)) from None
    selected = model or os.getenv("RSI_MODEL") or DEFAULT_MODEL
    os.environ["RSI_MODEL"] = selected
    os.environ["RSI_EVOLUTION_MODEL"] = os.getenv("RSI_EVOLUTION_MODEL") or DEFAULT_MODEL
    if "--help" in command or "-h" in command:
        print(
            f"Solver option: --model {{{', '.join(MODELS)}}}\n"
            f"Default evolution model: {DEFAULT_MODEL} (override with RSI_EVOLUTION_MODEL).",
            flush=True,
        )
    else:
        try:
            base, key = resolve_generation_credentials(selected, root=ROOT)
        except ValueError as error:
            raise SystemExit(str(error)) from None
        os.environ["RSI_API_KEY"] = key
        os.environ["RSI_BASE_URL"] = base + "/v1"
        os.environ["RSI_CREDENTIAL_MODEL"] = selected
    # Secrets remain in the process environment, never in cfg / manifests / argv.
    os.execvpe(command[0], command, os.environ)


if __name__ == "__main__":
    main()
