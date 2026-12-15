"""Private model routing and credentials live only in the workspace key file."""

import json
import os
from pathlib import Path


DEFAULT_MODEL = "DeepSeek-V4.1-Flash-1017"


def shared_credentials(root, *, required=True):
    from rsi.common import storage_root

    path = storage_root(root) / "key"
    if not required and not path.exists():
        return {}
    try:
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            raise ValueError()
        return value
    except (OSError, ValueError):
        raise ValueError("Configure the workspace key file; see key.example") from None


def provider_model(model, *, root):
    shared = shared_credentials(root, required=False)
    if model == "evaluation":
        return shared.get("evaluation", {}).get("model", model)
    routes = shared.get("generation_routes", {})
    return routes.get("models", {}).get(model, {}).get("model", model)


def resolve_generation_credentials(model, *, root, environ=None):
    env = os.environ if environ is None else environ
    same_model = env.get("RSI_CREDENTIAL_MODEL") in (None, model)
    base = env.get("RSI_BASE_URL") if same_model else None
    key = env.get("RSI_API_KEY") if same_model else None
    if not base or not key:
        shared = shared_credentials(root)
        routes = shared.get("generation_routes", {})
        if model == "evaluation":
            route = shared.get("evaluation", {})
            key = key or route.get("api_key")
        else:
            route = routes.get("models", {}).get(model, routes.get("default", {}))
            key = key or shared.get(route.get("key_name", "generation_api_key"))
        base = base or route.get("base_url")
    if (
        not isinstance(base, str)
        or not base.startswith(("https://", "http://"))
        or not isinstance(key, str)
        or not key.strip()
    ):
        raise ValueError("Missing model endpoint or credential in workspace key file for " + model)
    return base.rstrip("/").removesuffix("/v1"), key.strip()
