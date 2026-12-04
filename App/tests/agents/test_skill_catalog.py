"""A curated procedure is an Agent Skills file that states no figure (G720, ADR-0069).

Seven of the twelve curated procedures typed a threshold, a rate, a deadline, a
section number or a form code into nine steps of the outline that reaches every
generation prompt. The procedures are now files under
``App/backend/app/skills/<group>/`` (ADR-0071), and the validator refuses a number or
a link in any text a model reads. These tests are the gate for those files.
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "App" / "backend"))

from app.guardrails.input_checks import scan_retrieved_text  # noqa: E402
from app.memory import procedural  # noqa: E402
from app.memory.procedural import ProceduralMemory  # noqa: E402
from app.rag.pipeline import ChatModel  # noqa: E402
from app.skills import (  # noqa: E402
    SKILLS_DIR,
    SkillError,
    first_number,
    load_catalog,
    parse_skill,
)

SKILLS, REFUSED = load_catalog()

TWELVE = {
    "calculate-paye", "calculate-vat", "tin-registration", "vat-return-filing", "tax-objection",
    "resolve-mda-ntr-payment", "assess-life-event-tax-onboarding", "evaluate-b2g-and-uesw-clearance",
    "build-new-taxpayer-compliance-shield", "simulate-tax-relief-and-instalments",
    "resolve-efris-and-account-recovery", "calculate-rental-pooled",
}


def _by_name(skill) -> str:
    return skill.name


def _folder(skill) -> Path:
    """The group folder, with - as _, is the domain."""
    return SKILLS_DIR / skill.domain.replace("_", "-") / skill.name


def test_the_catalog_refuses_nothing_and_holds_the_twelve_procedures() -> None:
    assert REFUSED == ()
    assert [s.name for s in SKILLS] == [s.name for s in sorted(SKILLS, key=lambda s: s.exemplar_id[-2:])]
    assert {s.name for s in SKILLS} == TWELVE


def test_every_trigger_has_a_skill_and_every_skill_a_trigger() -> None:
    triggered = [ex_id for ex_id, _require, _exclude in procedural._CURATED_TRIGGERS]
    assert sorted(triggered) == sorted(s.exemplar_id for s in SKILLS)


@pytest.mark.parametrize("skill", SKILLS, ids=_by_name)
def test_its_trigger_queries_get_it_and_its_near_misses_do_not(skill) -> None:
    path = _folder(skill) / "evals" / "trigger-queries.json"
    cases = json.loads(path.read_text(encoding="utf-8"))
    assert sum(c["should_trigger"] is True for c in cases) >= 3
    assert sum(c["should_trigger"] is False for c in cases) >= 3
    memory = ProceduralMemory()
    for case in cases:
        hit = memory.find_exemplar(case["query"])
        got = hit.exemplar_id if hit else None
        if case["should_trigger"]:
            assert got == skill.exemplar_id, case
        else:
            assert got != skill.exemplar_id, case


@pytest.mark.parametrize("skill", SKILLS, ids=_by_name)
def test_what_a_model_reads_carries_no_injection(skill) -> None:
    for text in (skill.description, *skill.steps, skill.notes):
        _scrubbed, injected = scan_retrieved_text(text)
        assert not injected, text


@pytest.mark.parametrize("skill", SKILLS, ids=_by_name)
def test_the_prompt_outline_is_its_steps_and_states_no_number(skill) -> None:
    block = ChatModel._get_procedural_guidance_context(skill.example)
    assert f"Standard Operating Sequence: {' -> '.join(skill.steps)}" in block.splitlines()
    assert first_number(block, skill.tools) == "", block


def _dockerignore_excludes(path: str, patterns: list[str]) -> bool:
    """Docker's rule, enough for this check: anchored at the context root, ``*`` stays in one
    directory, ``**`` crosses them, a matched directory takes its contents, the last match wins."""

    def to_regex(pattern: str) -> str:
        out, i = "", 0
        while i < len(pattern):
            if pattern.startswith("**/", i):
                out, i = out + "(?:.*/)?", i + 3
            elif pattern.startswith("**", i):
                out, i = out + ".*", i + 2
            else:
                out += {"*": "[^/]*", "?": "[^/]"}.get(pattern[i], re.escape(pattern[i]))
                i += 1
        return out

    parts = path.split("/")
    prefixes = ["/".join(parts[: n + 1]) for n in range(len(parts))]
    excluded = False
    for raw in patterns:
        negate = raw.startswith("!")
        regex = to_regex(raw.lstrip("!").strip().strip("/"))
        if any(re.fullmatch(regex, prefix) for prefix in prefixes):
            excluded = not negate
    return excluded


def test_the_image_keeps_the_skill_files() -> None:
    patterns = [
        line.strip()
        for line in (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    files = [p.relative_to(REPO_ROOT).as_posix() for p in SKILLS_DIR.rglob("*") if p.suffix in {".md", ".json"}]
    assert any(f.endswith("/SKILL.md") for f in files)
    assert [f for f in files if _dockerignore_excludes(f, patterns)] == []
    # The check can see the line that would break production silently.
    assert _dockerignore_excludes(files[0], [*patterns, "**/*.md", "**/*.json"])


GROUP = "domestic-tax"
VAT = SKILLS_DIR / GROUP / "calculate-vat"

TEMPLATE_VALUES = {
    "<skill-name>": "sample-skill",
    "<What the procedure does, in one sentence.>": "Works out the VAT on a sale.",
    "<the questions it serves>": "a taxpayer asks for the VAT on a price",
    "<slug>": "sample",
    "<nn>": "99",
    "<tool_name>": "calculate_vat",
    "<Title>": "Sample",
    "<Identify what the taxpayer gave>": "Extract the amount",
    "<State what the tool returns>": "State the VAT the tool returns",
    "<A taxpayer's question that the trigger in procedural._CURATED_TRIGGERS matches>": "What is the VAT on UGX 500,000?",
    '"<argument>": "<value>"': '"amount": 500000',
    "<Optional prose the memory tool returns with the procedure. Delete this section if unused.>": "Present the VAT.",
}


def _filled_template(tmp_path: Path, **edits: str) -> Path:
    folder = tmp_path / GROUP / "sample-skill"
    shutil.copytree(SKILLS_DIR / "_template", folder)
    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    for placeholder, value in TEMPLATE_VALUES.items():
        text = text.replace(placeholder, value)
    assert "<" not in text, "a template placeholder this test does not fill"
    for old, new in edits.items():
        assert old in text, old
        text = text.replace(old, new)
    (folder / "SKILL.md").write_text(text, encoding="utf-8")
    return folder


def test_the_filled_template_parses_and_the_template_is_never_loaded(tmp_path: Path) -> None:
    skill = parse_skill(_filled_template(tmp_path))
    assert (skill.exemplar_id, skill.intent, skill.tools) == ("ex-sample-99", "sample_skill", ("calculate_vat",))
    assert skill.domain == "domestic_tax"
    assert skill.steps == ("Extract the amount", "Execute calculate_vat tool", "State the VAT the tool returns")
    assert (skill.example_args, skill.notes) == ({"amount": 500000}, "Present the VAT.")
    shutil.copytree(SKILLS_DIR / "_template", tmp_path / "_template")
    assert [s.name for s in load_catalog(tmp_path)[0]] == ["sample-skill"]
    assert "_template" not in {s.name for s in SKILLS}


def _refusal(folder: Path) -> str:
    with pytest.raises(SkillError) as err:
        parse_skill(folder)
    assert err.value.folder == "sample-skill"
    return err.value.reason


@pytest.mark.parametrize(
    ("old", "new", "rule"),
    [
        ("name: sample-skill", "name: other-skill", "must equal the folder name"),
        ("description: Works out the VAT on a sale. Use when a taxpayer asks for the VAT on a price.\n", "",
         "description is required"),
        ("name: sample-skill\n", "name: sample-skill\nversion: one\n", "unknown frontmatter key"),
        ("2. Execute calculate_vat tool\n3. State the VAT the tool returns\n", "", "2 to"),
        ("1. Extract the amount", "1. Explain the UGX 2,820,000 threshold", "'2,820,000'"),
        ("1. Extract the amount", "1. Check the 45-day window", "'45-day'"),
        ("Works out the VAT on a sale.", "Works out VAT at 18% on a sale.", "'18%'"),
        ("1. Extract the amount", "1. State VAT18% on the sale", "'VAT18%'"),
        ("1. Extract the amount", "1. Charge UGX500000", "'UGX500000'"),
        ("# Sample", "# Sample for FY2026", "'FY2026'"),
        ("1. Extract the amount", "1. Use form DT3008", "'DT3008'"),
        ("1. Extract the amount", "1. Charge ½ of the levy", "'½'"),
        ("1. Extract the amount", "1. Apply schedule Ⅻ", "'Ⅻ'"),
        ('{"amount": 500000}', '{"amount": }', "not valid JSON"),
        ("name: sample-skill\n", "name: sample-skill\nallowed-tools: calculate_vat\n", "never approves a tool"),
        ("Present the VAT.", "Present the VAT. See https://www.ura.go.ug for more.", "links nowhere"),
        ("Present the VAT.", "Present the VAT, as [the guide](guide.md) shows.", "links nowhere"),
        ("Present the VAT.", 'Present the VAT, as <a href="guide.html">the guide</a> shows.', "links nowhere"),
        ("Present the VAT.", "Present the VAT. See HTTPS://example.org/guide.", "links nowhere"),
        ("Present the VAT.", "Present the VAT. See www.example.org.", "links nowhere"),
        ("Present the VAT.", "Present the VAT. Write to mailto:help@example.org.", "links nowhere"),
        ("description: Works out", 'description: "See https\\x3a//example.org." #', "links nowhere"),
        ("  ura-tools: calculate_vat\n", "  ura-tools: calculate_vat\n  allowed-tools: calculate_vat\n", "never approves a tool"),
        ("  ura-tools: calculate_vat\n", "  ura-domain: domestic_tax\n  ura-tools: calculate_vat\n", "the group folder is the domain"),
        ("  ura-tools: calculate_vat\n", "  ura-tools: calculate_vat\n  allowed_tools: calculate_vat\n", "unknown metadata key"),
        ("Present the VAT.", "Present the VAT. See the guide at //example.org/guide.", "links nowhere"),
        ("  ura-id: ex-sample-99", "  ura-id: ex-vat-at-18-99", "the ura-id states '18'"),
        ("  ura-tools: calculate_vat", "  ura-tools: calc_18_percent", "the ura-tools states '18'"),
        ("  ura-domain: domestic_tax", "  ura-domain: vat_at_18", "the ura-domain states '18'"),
        ("description: Works out", 'description: "See \\x2f\\x2fintranet for guidance." #', "links nowhere"),
        ("description: Works out", 'description: "\\x77ww.evil.com?.go.ug is the portal" #', "'www.evil.com?.go.ug'"),
    ],
)
def test_a_skill_that_breaks_a_rule_is_refused(tmp_path: Path, old: str, new: str, rule: str) -> None:
    assert rule in _refusal(_filled_template(tmp_path, **{old: new}))


def test_a_number_is_refused_with_where_it_comes_from(tmp_path: Path) -> None:
    reason = _refusal(_filled_template(tmp_path, **{"1. Extract the amount": "1. State the 15th deadline"}))
    assert "come from the tool result or the retrieved passages" in reason


def test_a_number_in_the_name_is_refused(tmp_path: Path) -> None:
    """The name becomes the intent, which heads the outline in the prompt."""
    folder = _filled_template(tmp_path, **{"name: sample-skill": "name: vat-18-rate"})
    folder = folder.rename(folder.parent / "vat-18-rate")
    with pytest.raises(SkillError) as err:
        parse_skill(folder)
    assert "the name states '18'" in err.value.reason


def test_a_file_the_parser_cannot_survive_costs_one_procedure_not_the_service(tmp_path: Path) -> None:
    """The catalog loads at import. A deeply nested file raised RecursionError there."""
    folder = _filled_template(tmp_path, **{'{"amount": 500000}': "[" * 100_000 + "]" * 100_000})
    shutil.copytree(VAT, folder.parent / "calculate-vat")
    kept, refused = load_catalog(tmp_path)
    assert [s.name for s in kept] == ["calculate-vat"]
    assert len(refused) == 1 and refused[0].startswith(f"{folder.name}: ")


def test_a_scripts_folder_is_refused(tmp_path: Path) -> None:
    folder = _filled_template(tmp_path)
    (folder / "scripts").mkdir()
    assert "nothing else" in _refusal(folder)


def test_a_digit_passes_only_in_a_listed_term_or_the_skills_own_tool(tmp_path: Path) -> None:
    step = "1. Check B2G clearance with evaluate_b2g_and_uesw_clearance"
    edits = {"1. Extract the amount": step, "ura-tools: calculate_vat": "ura-tools: evaluate_b2g_and_uesw_clearance"}
    assert parse_skill(_filled_template(tmp_path, **edits)).steps[0] == step[3:]
    # The same step in a skill that does not list that tool.
    shutil.rmtree(tmp_path / GROUP / "sample-skill")
    assert "'evaluate_b2g_and_uesw_clearance'" in _refusal(_filled_template(tmp_path, **{"1. Extract the amount": step}))


@pytest.mark.parametrize(
    ("step", "shown"),
    [
        ("Charge VAT18percent", "'VAT18percent'"),
        ("Object within45days", "'within45days'"),
        ("Use form DT3008A", "'DT3008A'"),
        ("Object within the \u316445\u3164day window", "'\u316445\u3164day'"),
        ("Note: file on time", "':'"),
        ("File on the portal <now>", "'<'"),
        ("Charge the levy \U0001f51f times", "'\U0001f51f'"),
        ("See evil.example/x for the rule", "'evil.example/x'"),
        ("Pay at evil.com?.go.ug only", "'evil.com?.go.ug'"),
        ("Pay at ura.go.ug.evil.com only", "'ura.go.ug.evil.com'"),
    ],
)
def test_a_figure_or_a_character_outside_the_closed_lists_is_refused(tmp_path: Path, step: str, shown: str) -> None:
    assert shown in _refusal(_filled_template(tmp_path, **{"1. Extract the amount": f"1. {step}"}))


def test_a_trusted_host_may_be_named(tmp_path: Path) -> None:
    notes = "Present the VAT on portal.ura.go.ug."
    assert parse_skill(_filled_template(tmp_path, **{"Present the VAT.": notes})).notes == notes


def test_a_link_inside_the_tool_arguments_is_refused(tmp_path: Path) -> None:
    """The memory tool returns the example's arguments with the procedure."""
    escaped = '{"amount": 500000, "see": "https\\u003a\\u002f\\u002fexample.org"}'
    assert "links nowhere" in _refusal(_filled_template(tmp_path, **{'{"amount": 500000}': escaped}))


def test_a_skill_file_that_is_a_link_is_refused(tmp_path: Path) -> None:
    """A link to a device or a pipe would never finish reading."""
    folder = _filled_template(tmp_path)
    real = tmp_path / "elsewhere.md"
    (folder / "SKILL.md").rename(real)
    (folder / "SKILL.md").symlink_to(real)
    assert "not links" in _refusal(folder)


def test_a_duplicate_ura_id_refuses_both_and_keeps_the_rest(tmp_path: Path) -> None:
    first = _filled_template(tmp_path)
    shutil.copytree(first, first.parent / "other-skill")
    other = first.parent / "other-skill" / "SKILL.md"
    other.write_text(other.read_text(encoding="utf-8").replace("name: sample-skill", "name: other-skill"), encoding="utf-8")
    shutil.copytree(VAT, first.parent / "calculate-vat")
    kept, refused = load_catalog(tmp_path)
    assert [s.name for s in kept] == ["calculate-vat"]
    assert sorted(m.split(":")[0] for m in refused) == ["other-skill", "sample-skill"]
    assert all("not unique" in m for m in refused)


def test_a_skill_name_in_two_groups_refuses_both_and_keeps_the_rest(tmp_path: Path) -> None:
    first = _filled_template(tmp_path)
    shutil.copytree(first, tmp_path / "compliance" / "sample-skill")
    other = tmp_path / "compliance" / "sample-skill" / "SKILL.md"
    other.write_text(other.read_text(encoding="utf-8").replace("ex-sample-99", "ex-sample-98"), encoding="utf-8")
    shutil.copytree(VAT, first.parent / "calculate-vat")
    kept, refused = load_catalog(tmp_path)
    assert [s.name for s in kept] == ["calculate-vat"]
    assert sorted(refused) == [
        "compliance/sample-skill: a skill name is unique across groups",
        "domestic-tax/sample-skill: a skill name is unique across groups",
    ]


def test_anything_out_of_place_is_refused_and_the_rest_load(tmp_path: Path) -> None:
    shutil.copytree(VAT, tmp_path / GROUP / "calculate-vat")
    shutil.copytree(VAT, tmp_path / "vat-18" / "calculate-vat")
    shutil.copytree(VAT, tmp_path / "Customs" / "calculate-vat")
    shutil.copytree(SKILLS_DIR / "_template", tmp_path / "_template")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "README.md").write_text("notes", encoding="utf-8")
    (tmp_path / GROUP / "notes.md").write_text("notes", encoding="utf-8")
    kept, refused = load_catalog(tmp_path)
    assert [(s.name, s.domain) for s in kept] == [("calculate-vat", "domestic_tax")]
    reasons = dict(m.split(": ", 1) for m in refused)
    assert sorted(reasons) == ["Customs", "README.md", "domestic-tax/notes.md", "vat-18"]
    assert "holds no digit" in reasons["vat-18"]
    assert "holds no digit" in reasons["Customs"]
    assert "only group folders" in reasons["README.md"]
    assert "only skill folders" in reasons["domestic-tax/notes.md"]


def test_a_skill_outside_a_group_folder_is_refused(tmp_path: Path) -> None:
    folder = _filled_template(tmp_path).rename(tmp_path / "sample-skill")
    assert "it is the domain" in _refusal(folder)


def _served_tools() -> set[str]:
    from app.mcp import get_client

    return {spec["function"]["name"] for spec in get_client().list_tools()}


def _guided_workflows() -> set[str]:
    return {p.stem for p in (REPO_ROOT / "App" / "backend" / "app" / "workflows" / "flows").glob("*.yaml")}


def test_every_tool_a_skill_names_is_served() -> None:
    """Two procedures named tools that nothing served, and told the model to run them (G720)."""
    known = _served_tools() | _guided_workflows()
    assert {s.name: sorted(set(s.tools) - known) for s in SKILLS if set(s.tools) - known} == {}


@pytest.mark.parametrize("skill", [s for s in SKILLS if s.example_args], ids=_by_name)
def test_the_example_arguments_run_the_tool(skill) -> None:
    """The PAYE example passed an argument its calculator refuses (G720)."""
    from app.mcp import get_client

    result = get_client().call_tool(skill.tools[0], dict(skill.example_args), user_role="public").result
    assert isinstance(result, dict) and result.get("ok") is not False, result
