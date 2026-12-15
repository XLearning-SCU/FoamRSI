"""Actionable output-limit recovery, scoped to tool editing and coordination."""

from rsi.protocol.anthropic import AnthropicTransformer
from rsi.cc_usage import CountedTransformer

RECOVERY_VERSION = "local-action-v1"
MARKER = "Output token limit hit."


def transformer_factory(kind, counted=False):
    base = CountedTransformer if counted else AnthropicTransformer

    class HarnessEvolutionTransformer(base):
        def transform_request(self, body):
            request = super().transform_request(body)
            messages = request.get("messages", [])
            if not messages or messages[-1].get("role") != "user":
                return request
            content = messages[-1].get("content")
            if not isinstance(content, str) or not content.startswith(MARKER):
                return request
            if kind == "tool":
                action = (
                    "Work on ONE current tool only. If no draft exists, use Write now to save "
                    "its small syntactically valid interface, JSON entry point and genuine test fixtures; "
                    "mark unfinished implementation explicitly with NotImplementedError. "
                    "Then fill one function at a time with Edit. If a draft exists, repair or complete "
                    "its next missing function or concrete validation failure. Read only that draft "
                    "or the specific source needed for this action. Do not redesign the whole tool batch. "
                    "A scaffold is unfinished work and cannot be accepted; all promised functionality "
                    "and existing acceptance tests must be completed before submission."
                )
            else:
                action = (
                    "Apply ONE pending necessary correction to an affected skill or retained tool with Edit. "
                    "If necessary corrections are complete, do not polish prose to meet advisory size references; Write "
                    "the compact final manifest. Preserve physical relationships, applicability, "
                    "failure handling and required verification. Do not rewrite settled files, "
                    "reopen broad research or implement new tools."
                )
            messages[-1] = dict(
                messages[-1],
                content=content + "\n\nCollaborative Harness Evolution recovery: "
                "The previous response reached its output limit without a saved intermediate result. "
                "Resume from files and validation feedback, not from an assumed preserved thought. "
                + action
                + " Keep this next action small. All original budgets and validation rules remain.",
            )
            return request

    return HarnessEvolutionTransformer
