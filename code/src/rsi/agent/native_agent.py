"""FoamRSI adapters around the bundled unchanged miniSWE DefaultAgent."""

import json
import os
import shlex
import time
from pathlib import Path

from minisweagent.agents.default import DefaultAgent
from minisweagent.environments.local import LocalEnvironment
from minisweagent.exceptions import FormatError, TimeExceeded
from minisweagent.models.utils.actions_toolcall import BASH_TOOL
from rsi.common import read, write
from rsi.history import History
from rsi.native_tools import registry, validate_arguments
from rsi.transport import Client

SUBMIT = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
PROTOCOL = (
    "Every response must include at least one tool call. Each bash command runs in a new subshell. "
    "Finish by issuing exactly `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` alone through bash."
)


class Model:
    def __init__(self, cfg, output, registered):
        self.client = Client(
            os.environ["OPENAI_BASE_URL"],
            "local-route-only",
            cfg["model"],
            output / "api_calls",
            cfg["max_output_tokens"],
            cfg["context_tokens"],
            temperature=cfg.get("temperature", 0.6),
        )
        self.registered = registered
        self.tools = [BASH_TOOL] + [v["schema"] for v in registered.values()]
        self.history = History(cfg, output, self.tools, record_views=False)
        self.turns = 0

    def query(self, messages):
        self.turns += 1
        clean = [{k: v for k, v in m.items() if k != "extra"} for m in messages]
        view = self.history.prepare(clean, self.turns)
        response = self.client.complete(view, self.tools)
        choice = response.choices[0]
        msg = choice.message.model_dump(exclude_none=True)
        actions = []
        try:
            if choice.finish_reason not in {"stop", "tool_calls"}:
                raise ValueError("Incomplete model response")
            for call in choice.message.tool_calls or []:
                args = json.loads(call.function.arguments)
                name = call.function.name
                if not isinstance(args, dict):
                    raise ValueError("Tool arguments must be an object")
                if name == "bash":
                    if not isinstance(args.get("command"), str):
                        raise ValueError("bash requires a string command")
                elif name in self.registered:
                    validate_arguments(self.registered[name], args)
                else:
                    raise ValueError(f"Unknown tool: {name}")
                actions.append({"tool": name, "arguments": args, "tool_call_id": call.id})
            if not actions:
                raise ValueError("Missing tool call")
            if (
                any(
                    a["tool"] == "bash" and a["arguments"]["command"].strip() == SUBMIT
                    for a in actions
                )
                and len(actions) != 1
            ):
                raise ValueError("Submit must be a standalone call")
        except Exception as error:
            raise FormatError(
                {"role": "assistant", "content": msg.get("content") or "[Invalid tool response]"},
                {
                    "role": "user",
                    "content": f"No tools executed: {error}. Return a valid tool call.",
                },
            ) from error
        return msg | {"extra": {"actions": actions}}

    def format_message(self, **kwargs):
        return kwargs

    def format_observation_messages(self, message, outputs, template_vars=None):
        return [
            {
                "role": "tool",
                "tool_call_id": action["tool_call_id"],
                "content": json.dumps(result, ensure_ascii=False),
            }
            for action, result in zip(message["extra"]["actions"], outputs)
        ]

    def get_template_vars(self):
        return {}

    def serialize(self):
        return {}


class Environment(LocalEnvironment):
    """Dispatch registered helpers like the base FoamEnvironment; keep its base executor."""

    def __init__(self, cfg, policy, output, registered, case):
        super().__init__(cwd=str(case), timeout=cfg["command_timeout"])
        self.policy, self.output, self.registered = policy, output, registered
        self.observation_chars = cfg.get("observation_chars", 10000)
        self.deadline = time.monotonic() + cfg["task_timeout"]
        self.in_helper = False

    def _check_finished(self, output):
        # Evolved helpers cannot submit merely by printing the sentinel.
        if self.in_helper:
            return
        super()._check_finished(output)

    def execute(self, action, cwd="", *, timeout=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeExceeded(
                {
                    "role": "exit",
                    "content": "Task timeout",
                    "extra": {"exit_status": "TimeExceeded"},
                }
            )
        name, args = action["tool"], action["arguments"]
        if name == "bash":
            command = args["command"]
        else:
            validate_arguments(self.registered[name], args)
            script = self.policy / self.registered[name]["path"]
            command = shlex.join(["python", str(script), json.dumps(args, ensure_ascii=False)])
        return self._execute(command, cwd, timeout or self.config.timeout, helper=name != "bash")

    def _execute(self, command, cwd, timeout, helper):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeExceeded(
                {
                    "role": "exit",
                    "content": "Task timeout",
                    "extra": {"exit_status": "TimeExceeded"},
                }
            )
        self.in_helper = helper
        try:
            result = super().execute({"command": command}, cwd=cwd, timeout=min(timeout, remaining))
        finally:
            self.in_helper = False
        from io import BytesIO
        from rsi.observations import render_output

        raw = result.get("output", "").encode()
        result.update(
            render_output(
                BytesIO(raw), len(raw), self.observation_chars, 2048, self.output / "tool_outputs"
            )
        )
        return result


class Agent(DefaultAgent):
    """Only output serialization is adapted; run/query/step/execute_actions are inherited."""

    def serialize(self, *extra_dicts):
        data = super().serialize(*extra_dicts)
        status = data["info"].get("exit_status") or "running"
        status = {
            "Submitted": "submitted",
            "LimitsExceeded": "turn_limit",
            "TimeExceeded": "time_limit",
        }.get(status, status)
        data.update(status=status, turns=self.n_calls)
        return data


def run(
    work=Path("/workspace/task"),
    output=Path("/workspace/task/agent"),
    runtime=Path("/runtime"),
    policy=Path("/policy"),
):
    cfg = read(runtime / "limits.json")
    files = (
        {p.relative_to(policy).as_posix(): p.read_text() for p in (policy / "tools").glob("*.py")}
        if policy.exists()
        else {}
    )
    registered = registry(files)
    prompt = (
        "You are a helpful assistant that can interact with a computer.\n"
        + (runtime / "prompt.txt").read_text()
    )
    if policy.exists():
        prompt += "\n" + (policy / "skills/general.md").read_text()
        prompt += (
            "\nAvailable domain skills (read the matching files yourself):\n"
            + (policy / "skills/index.md").read_text()
        )
        prompt += (
            "\nPolicy files are under /policy. Registered policy tools are directly callable tools."
        )
    task = (work / "prompt.txt").read_text() + "\n\n" + PROTOCOL
    model = Model(cfg, output, registered)
    env = Environment(cfg, policy, output, registered, work / "case")
    # Pass content as template values, so braces in tasks/skills remain literal.
    agent = Agent(
        model,
        env,
        system_template="{{ system_prompt }}",
        instance_template="{{ task }}",
        step_limit=cfg["max_turns"],
        cost_limit=0,
        wall_time_limit_seconds=cfg["task_timeout"],
        output_path=output / "trajectory.json",
    )
    started = time.monotonic()
    try:
        agent.run(task=task, system_prompt=prompt)
    finally:
        trace = agent.serialize()
        write(
            output / "agent_result.json",
            {
                "status": trace["status"],
                "turns": agent.n_calls,
                "seconds": time.monotonic() - started,
                "history_mode": model.history.cfg["mode"],
                "history_events": model.history.events,
                "compaction_calls": model.history.summary_calls,
                "implementation": "foamrsi-miniswe-native-tools-v1",
                "registered_tools": [s["function"]["name"] for s in model.tools],
            },
        )
        model.client.client.close()
    return 0 if trace["status"] == "submitted" else 1


if __name__ == "__main__":
    raise SystemExit(run())
