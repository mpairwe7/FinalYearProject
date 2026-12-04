"""``python -m app.permissions --check | --write`` (ADR-0071).

The one module that reads the tool registry and the skills together.
``--check`` exits 1 and prints one line per difference when ``tools.yaml``
and the served tools differ, or when a skill names a tool above the ceiling
in ``skills.yaml``. ``--write`` regenerates ``tools.yaml``.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import yaml

from ..mcp import get_client
from ..skills import load_catalog
from ..tools import ToolRegistry
from . import manifest

HERE = Path(__file__).parent
TOOLS_FILE = HERE / "tools.yaml"
SKILLS_FILE = HERE / "skills.yaml"
FLOWS_DIR = HERE.parent / "workflows" / "flows"
WRITE_COMMAND = "cd App/backend && PYTHONPATH=. python -m app.permissions --write"


def served_tools() -> manifest.Manifest:
    """The manifest of exactly the tools the MCP client lists."""
    names = [spec["function"]["name"] for spec in get_client().list_tools()]
    return manifest.snapshot(ToolRegistry.get(name).schema for name in names)


def skills_over_ceiling(recorded: manifest.Manifest) -> list[str]:
    skills, _refused = load_catalog()
    ceiling = yaml.safe_load(SKILLS_FILE.read_text(encoding="utf-8"))
    workflows = {path.stem for path in FLOWS_DIR.glob("*.yaml")}
    return manifest.over_ceiling({s.name: s.tools for s in skills}, recorded, ceiling, workflows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.permissions", description=__doc__.splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="exit 1 when tools.yaml or a skill is out of step")
    mode.add_argument("--write", action="store_true", help="regenerate tools.yaml from the served tools")
    args = parser.parse_args(argv)
    if os.getenv("APP_ENV", "development").lower() == "production":
        parser.error("run outside production: production does not register the simulator connector tools")
    if args.write:
        TOOLS_FILE.write_text(manifest.dump(served_tools()), encoding="utf-8")
        return 0
    recorded = manifest.load(TOOLS_FILE)
    drift = manifest.diff(recorded, served_tools())
    lines = drift + skills_over_ceiling(recorded)
    if drift:
        lines.append(f"tools.yaml is out of step with the served tools; review the lines above, then run: {WRITE_COMMAND}")
    elif manifest.dump(recorded) != TOOLS_FILE.read_text(encoding="utf-8"):
        # A reordered key or a quoted value loads the same and reads differently in a diff.
        lines.append(f"tools.yaml is not in its canonical form; run: {WRITE_COMMAND}")
    sys.stdout.write("".join(f"{line}\n" for line in lines))
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
