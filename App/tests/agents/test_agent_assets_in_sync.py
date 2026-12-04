"""The skills, the tools and the permissions record stay in step and stay apart (ADR-0071, G724).

``app/permissions/tools.yaml`` is the reviewed record of what each served tool
declares; the tool's ``ToolSchema`` is what runs. A permission change that
lands without its line in the record fails here, and so does a curated
procedure that names a tool above the ceiling in ``skills.yaml`` (OWASP ASI02,
Agentic Skills AST03). The three folders do not import each other: only
``python -m app.permissions`` reads the registry and the skills together.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
APP = REPO_ROOT / "App" / "backend" / "app"
sys.path.insert(0, str(APP.parent))

from app.permissions import manifest  # noqa: E402
from app.permissions.__main__ import (  # noqa: E402
    SKILLS_FILE,
    TOOLS_FILE,
    WRITE_COMMAND,
    skills_over_ceiling,
)


def test_the_record_holds_exactly_the_served_tools_as_they_declare_themselves() -> None:
    """In a fresh process: tests in this one register, unregister and reload tools."""
    check = subprocess.run(  # noqa: S603 - the current interpreter on a fixed module
        [sys.executable, "-m", "app.permissions", "--check"],
        cwd=APP.parent,
        env={**os.environ, "APP_ENV": "development", "PYTHONPATH": str(APP.parent)},
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert (check.returncode, check.stdout) == (0, ""), check.stdout or check.stderr[-3000:]


def test_the_record_is_in_its_canonical_form() -> None:
    assert manifest.dump(manifest.load(TOOLS_FILE)) == TOOLS_FILE.read_text(encoding="utf-8"), WRITE_COMMAND


def test_every_tool_a_skill_names_is_a_guided_workflow_or_under_the_ceiling() -> None:
    assert skills_over_ceiling(manifest.load(TOOLS_FILE)) == []


def test_the_ceiling_reports_a_skill_that_names_a_write_tool() -> None:
    recorded = manifest.load(TOOLS_FILE)
    ceiling = yaml.safe_load(SKILLS_FILE.read_text(encoding="utf-8"))
    fake = {"fake-skill": ("payment_generate_prn",)}

    read_only_only = manifest.over_ceiling(fake, recorded, {"max_risk": "critical", "read_only": True}, ())
    assert read_only_only == ["fake-skill: names payment_generate_prn, which is not read-only"]
    assert manifest.over_ceiling(fake, recorded, ceiling, ()) == [
        "fake-skill: names payment_generate_prn, whose risk medium is above low"
    ]
    assert manifest.over_ceiling({"fake-skill": ("no_such_tool",)}, recorded, ceiling, ()) == [
        "fake-skill: names no_such_tool, which is neither a recorded tool nor a guided workflow"
    ]
    assert manifest.over_ceiling({"fake-skill": ("return_filing",)}, recorded, ceiling, ("return_filing",)) == []


def _schema(name: str = "calculate_vat", **declared: object) -> SimpleNamespace:
    fields = {
        "namespace": "tax_calculator",
        "risk": "low",
        "read_only": True,
        "destructive": False,
        "open_world": False,
        "idempotent": True,
        "requires_confirmation": False,
        "required_scopes": (),
        "allowed_roles": (),
        "scope_exempt_roles": (),
    }
    return SimpleNamespace(name=name, **{**fields, **declared})


@pytest.mark.parametrize(
    ("recorded", "live", "lines"),
    [
        ([_schema()], [_schema(risk="medium")], ["calculate_vat: risk low -> medium"]),
        ([_schema(risk="high")], [_schema(risk="low")], ["calculate_vat: risk high -> low"]),
        ([], [_schema("new_tool")], ["new_tool: not recorded"]),
        ([_schema("old_tool")], [], ["old_tool: recorded but not served"]),
        (
            [_schema(allowed_roles=("ura_staff",))],
            [_schema(allowed_roles=("ura_staff", "ura_admin"))],
            ["calculate_vat: allowed_roles [ura_staff] -> [ura_staff, ura_admin]"],
        ),
    ],
    ids=["raised risk", "lowered risk", "new tool", "removed tool", "changed roles"],
)
def test_diff_says_what_changed(recorded: list, live: list, lines: list[str]) -> None:
    assert manifest.diff(manifest.snapshot(recorded), manifest.snapshot(live)) == lines


def _imports(path: Path) -> set[str]:
    """Every module or name *path* imports, relative imports resolved within ``app``."""
    package = ["app", *path.relative_to(APP).parts[:-1]]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = package[: len(package) - node.level + 1] if node.level else []
            module = ".".join([*base, *(node.module.split(".") if node.module else [])])
            found |= {f"{module}.{alias.name}" for alias in node.names}
        elif isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) in (
            "import_module", "__import__",
        ):
            # importlib.import_module("app.tools") is an import too.
            found |= {a.value for a in node.args[:1] if isinstance(a, ast.Constant) and isinstance(a.value, str)}
    return found


def _within(name: str, package: str) -> bool:
    return name == package or name.startswith(f"{package}.")


def _modules(folder: str) -> list[Path]:
    return [p for p in (APP / folder).rglob("*.py") if "__pycache__" not in p.parts]


def test_the_skills_import_nothing_else_from_app() -> None:
    leaks = {
        str(p.relative_to(APP)): sorted(n for n in _imports(p) if _within(n, "app") and not _within(n, "app.skills"))
        for p in _modules("skills")
    }
    assert {path: names for path, names in leaks.items() if names} == {}


def test_the_manifest_imports_nothing_from_app() -> None:
    assert sorted(n for n in _imports(APP / "permissions" / "manifest.py") if _within(n, "app")) == []


def test_the_tools_import_neither_the_skills_nor_the_permissions() -> None:
    leaks = {
        str(p.relative_to(APP)): sorted(
            n for n in _imports(p) if _within(n, "app.skills") or _within(n, "app.permissions")
        )
        for p in _modules("tools")
    }
    assert {path: names for path, names in leaks.items() if names} == {}


def test_only_the_permissions_cli_reads_the_skills_and_the_tool_registry_together() -> None:
    both = set()
    for path in _modules("."):
        names = _imports(path)
        reads_skills = any(_within(n, "app.skills") for n in names)
        reads_registry = any(_within(n, "app.tools") or _within(n, "app.mcp") for n in names)
        if reads_skills and reads_registry:
            both.add(str(path.relative_to(APP)))
    assert both == {"permissions/__main__.py"}


def test_the_records_defaults_are_what_a_tool_declares_when_it_says_nothing() -> None:
    from app.tools import ToolSchema

    schema = ToolSchema(name="tool", description="says nothing about its permissions")
    assert manifest.snapshot([schema])["tool"] == {"namespace": schema.namespace, **manifest.DEFAULTS}


def test_an_import_by_name_is_seen(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The probe lives outside the package, so an interrupted run leaves nothing in app/skills.
    monkeypatch.setattr(sys.modules[__name__], "APP", tmp_path)
    module = tmp_path / "skills" / "probe.py"
    module.parent.mkdir()
    module.write_text('import importlib\nimportlib.import_module("app.tools")\n', encoding="utf-8")
    assert "app.tools" in _imports(module)


def test_the_ceiling_is_read_strictly() -> None:
    """A quoted 'false' is a non-empty string, and a misspelt key would fall back to a default."""
    for ceiling in ({"guided_workflows": "false"}, {"read_only": "true"}, {"max_rsik": "critical"}):
        with pytest.raises(ValueError):
            manifest.over_ceiling({}, {}, ceiling, [])


def test_the_record_holds_what_the_runtime_reads_to_overlap_calls() -> None:
    assert "idempotent" in manifest.FIELDS
