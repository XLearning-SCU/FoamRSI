"""Declarative API tools extracted without importing evolved Python code.

Each tools/*.py may define a literal TOOL_SPEC = {name, description, parameters}.
The executable receives one JSON object as argv[1] and writes its result to stdout.
Scripts without metadata are not registered as API tools.
"""

import ast
import json
import re

from jsonschema import Draft202012Validator


def registry(files):
    result = {}
    for path, source in sorted(files.items()):
        if not (path.startswith("tools/") and path.endswith(".py")):
            continue
        tree = ast.parse(source, filename=path)
        declarations = [
            node.value
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "TOOL_SPEC" for t in node.targets)
        ]
        if not declarations:
            continue
        if len(declarations) != 1:
            raise ValueError(f"Duplicate TOOL_SPEC in {path}")
        try:
            spec = ast.literal_eval(declarations[0])
            json.dumps(spec, allow_nan=False)
        except (ValueError, TypeError) as error:
            raise ValueError(f"TOOL_SPEC must be a JSON-compatible literal: {path}") from error
        if not isinstance(spec, dict) or set(spec) != {"name", "description", "parameters"}:
            raise ValueError(f"Invalid TOOL_SPEC fields: {path}")
        name = spec["name"]
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_-]{0,63}", name):
            raise ValueError(f"Invalid tool name: {path}")
        if name == "bash" or name in result:
            raise ValueError(f"Reserved or duplicate tool name: {name}")
        if not isinstance(spec["description"], str) or not spec["description"].strip():
            raise ValueError(f"Missing tool description: {name}")
        params = spec["parameters"]
        if not isinstance(params, dict) or params.get("type") != "object":
            raise ValueError(f"Tool parameters must be an object schema: {name}")

        # No remote references or filesystem schema resolution.
        def check(value):
            if isinstance(value, dict):
                for key, child in value.items():
                    if key in {"$ref", "$dynamicRef"}:
                        raise ValueError("Tool schemas must be self-contained without references")
                    check(child)
            elif isinstance(value, list):
                for child in value:
                    check(child)

        check(params)
        Draft202012Validator.check_schema(params)
        result[name] = {"path": path, "schema": {"type": "function", "function": spec}}
    return result


def validate_arguments(entry, arguments):
    Draft202012Validator(entry["schema"]["function"]["parameters"]).validate(arguments)
