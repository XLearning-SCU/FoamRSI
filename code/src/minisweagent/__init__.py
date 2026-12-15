"""Vendored mini-swe-agent runtime used by the Foam harness.

This intentionally contains only the runtime pieces exercised by the three
FoamBench evaluation scripts.  The public module layout is kept compatible so
the external and vendored implementations can be selected through PYTHONPATH.
"""

from typing import Any, Protocol

__version__ = "2.4.6"


class Model(Protocol):
    config: Any

    def query(self, messages: list[dict[str, str]], **kwargs) -> dict: ...
    def format_message(self, **kwargs) -> dict: ...
    def format_observation_messages(self, message: dict, outputs: list[dict], template_vars=None) -> list[dict]: ...
    def get_template_vars(self, **kwargs) -> dict[str, Any]: ...
    def serialize(self) -> dict: ...


class Environment(Protocol):
    config: Any

    def execute(self, action: dict, cwd: str = "") -> dict[str, Any]: ...
    def get_template_vars(self, **kwargs) -> dict[str, Any]: ...
    def serialize(self) -> dict: ...
