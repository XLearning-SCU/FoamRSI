"""FoamRSI generation model, separate from the fixed Trajectory Generation solving model."""

import os

from rsi.model_credentials import DEFAULT_MODEL


def generation_model(cfg):
    return os.environ.get("RSI_EVOLUTION_MODEL") or cfg.get("evolution_model") or DEFAULT_MODEL


def generation_config(cfg):
    model = generation_model(cfg)
    return dict(cfg, model=model, evolution_model=model)
