"""The reviewed record of what each tool declares, and the ceiling for what a skill may name.

Pure functions over plain data; nothing here imports from ``app``. A
manifest maps each tool name to its ``namespace`` and the permission fields
its ``ToolSchema`` declares, with tuples as lists. The schema on the tool is
what runs (``app.mcp.policy.authorize_tool_call``); ``tools.yaml`` is the
copy a reviewer reads, so a permission change shows up as a diff there
(OWASP ASI02, ADR-0071).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping
    from pathlib import Path

#: The permission fields a tool declares, in the order the record lists them.
FIELDS = (
    "risk",
    "read_only",
    "destructive",
    "open_world",
    # Read at runtime: the generator runs two calls at once only when both are idempotent.
    "idempotent",
    "requires_confirmation",
    "required_scopes",
    "allowed_roles",
    "scope_exempt_roles",
)
RISK_ORDER = ("low", "medium", "high", "critical")
#: What a tool declares when it says nothing: the ``ToolSchema`` defaults. Fixed here, so
#: one tool's change never rewrites the defaults block and every entry under it.
DEFAULTS: dict[str, Any] = {
    "risk": "low",
    "read_only": True,
    "destructive": False,
    "open_world": False,
    "idempotent": True,
    "requires_confirmation": False,
    "required_scopes": [],
    "allowed_roles": [],
    "scope_exempt_roles": [],
}

HEADER = """\
# What each tool served outside production declares about its permissions (OWASP
# ASI02, ADR-0071); production serves a subset, without the simulator connectors.
# The tool's ToolSchema is what runs: app.mcp.policy.authorize_tool_call enforces it.
# This file is the reviewed record of those declarations, so a permission change
# shows up here as a diff. A tool lists its namespace and each field that differs
# from the defaults. Regenerate it, never edit it by hand, from App/backend:
#   PYTHONPATH=. python -m app.permissions --write
# CI fails when it and the served tools differ (App/tests/agents/test_agent_assets_in_sync.py).
"""

Manifest = dict[str, dict[str, Any]]


def snapshot(schemas: Iterable[Any]) -> Manifest:
    """The manifest of *schemas*, read by attribute (``name``, ``namespace`` and :data:`FIELDS`)."""
    manifest: Manifest = {}
    for schema in sorted(schemas, key=lambda s: s.name):
        entry: dict[str, Any] = {"namespace": schema.namespace}
        for field in FIELDS:
            value = getattr(schema, field)
            entry[field] = list(value) if isinstance(value, tuple) else value
        manifest[schema.name] = entry
    return manifest


def load(path: Path) -> Manifest:
    """The manifest a file written by :func:`dump` records, defaults filled in."""
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    defaults = doc.get("defaults") or {}
    return {name: {**defaults, **(entry or {})} for name, entry in (doc.get("tools") or {}).items()}


def _text(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return f"[{', '.join(map(str, value))}]"
    return str(value)


def dump(manifest: Manifest) -> str:
    """Deterministic YAML: :data:`HEADER`, :data:`DEFAULTS`, then each tool with what differs."""
    defaults = DEFAULTS
    lines = [HEADER.rstrip("\n"), "defaults:"]
    lines += [f"  {field}: {_text(defaults[field])}" for field in FIELDS]
    lines.append("tools:")
    for name in sorted(manifest):
        entry = manifest[name]
        lines += [f"  {name}:", f"    namespace: {entry['namespace']}"]
        lines += [f"    {field}: {_text(entry[field])}" for field in FIELDS if entry[field] != defaults[field]]
    return "\n".join(lines) + "\n"


def diff(recorded: Manifest, live: Manifest) -> list[str]:
    """One readable line per difference: ``calculate_vat: risk low -> medium``."""
    lines: list[str] = []
    for name in sorted(recorded.keys() | live.keys()):
        if name not in recorded:
            lines.append(f"{name}: not recorded")
            continue
        if name not in live:
            lines.append(f"{name}: recorded but not served")
            continue
        old, new = recorded[name], live[name]
        keys = ["namespace", *FIELDS]
        keys += sorted((old.keys() | new.keys()) - set(keys))
        for key in keys:
            # Types too: Python counts 1 == True, and the record must say what the tool says.
            if (type(old.get(key)), old.get(key)) != (type(new.get(key)), new.get(key)):
                before = _text(old[key]) if key in old else "absent"
                after = _text(new[key]) if key in new else "absent"
                lines.append(f"{name}: {key} {before} -> {after}")
    return lines


def over_ceiling(
    skill_tools: Mapping[str, Iterable[str]],
    tools: Manifest,
    ceiling: Mapping[str, Any],
    workflows: Iterable[str],
) -> list[str]:
    """One line for each tool a skill names above *ceiling*, or that is neither recorded nor a workflow.

    A skill never approves a tool (ADR-0022, ADR-0069): the ceiling only
    bounds what a procedure may put in front of the model. A missing key
    reads as the strict value, and a ``max_risk`` outside :data:`RISK_ORDER`
    raises ``ValueError``.
    """
    unknown = sorted(set(ceiling) - {"max_risk", "read_only", "guided_workflows"})
    if unknown:
        raise ValueError(f"the ceiling holds an unknown key: {', '.join(map(str, unknown))}")
    for key in ("read_only", "guided_workflows"):
        # A quoted 'false' is a non-empty string, which reads as true.
        if not isinstance(ceiling.get(key, False), bool):
            raise ValueError(f"the ceiling's {key} is true or false")
    limit = RISK_ORDER.index(ceiling.get("max_risk", "low"))
    read_only = ceiling.get("read_only", True)
    allowed_workflows = set(workflows) if ceiling.get("guided_workflows", False) else set()
    lines: list[str] = []
    for skill, names in sorted(skill_tools.items()):
        for tool in names:
            if tool in allowed_workflows:
                continue
            entry = tools.get(tool)
            if entry is None:
                lines.append(f"{skill}: names {tool}, which is neither a recorded tool nor a guided workflow")
            elif entry["risk"] not in RISK_ORDER[: limit + 1]:
                lines.append(f"{skill}: names {tool}, whose risk {entry['risk']} is above {RISK_ORDER[limit]}")
            elif read_only and entry["read_only"] is not True:
                lines.append(f"{skill}: names {tool}, which is not read-only")
    return lines
