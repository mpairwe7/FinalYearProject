"""Curated procedures as Agent Skills files (ADR-0069, ADR-0071).

A curated procedure is one folder under ``skills/<group>/``: ``SKILL.md`` in
the Agent Skills format and ``evals/trigger-queries.json``, the queries that
should and should not get it. The group folder is the procedure's domain.
:mod:`app.memory.procedural` builds its curated exemplars from these files.
Which question gets which procedure stays in
``procedural._CURATED_TRIGGERS``, beside the code that runs the regexes
(ADR-0057).

A procedure carries procedure, not law (G245). Its steps reach every
generation prompt, so its name, description, title, steps and notes state no
numeral and link nowhere: figures, deadlines, section numbers and form codes come from the
tool result or the retrieved passages (G720).
"""

from __future__ import annotations

import json
import logging
import re
import string
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Iterable
from typing import Any

import yaml

logger = logging.getLogger(__name__)

SKILLS_DIR = Path(__file__).parent

#: Limits on a procedure. :mod:`app.memory.procedural` holds recorded trajectories to the same ones.
MAX_PLAN_STEPS = 12
MAX_STEP_CHARS = 300
TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")

_FRONTMATTER_KEYS = frozenset({"name", "description", "metadata", "license", "compatibility"})
_METADATA_KEYS = frozenset({"ura-id", "ura-tools"})
_MAX_BYTES = 64 * 1024
_EDGE = "'()+,-./>;?!&"
#: Every character the name, description, title, steps and notes may hold. A closed list:
#: no colon, bracket, angle-open, backslash or non-ASCII character can form a link, a tag
#: or a figure the reader sees and the rule does not.
_PROSE = frozenset(string.ascii_letters + string.digits + " _" + _EDGE)
#: The example is a taxpayer's own question, so it may also hold a percent sign.
_EXAMPLE = _PROSE | {"%"}
#: Terms that hold a digit and state no number. A closed list: a new one is added here, in review.
TERMS_WITH_DIGITS = frozenset({"b2g"})
#: The hosts a procedure may name. A closed list, for the same reason: a rule that reads a
#: host out of a word loses to the next spelling ("evil.com?.go.ug").
HOSTS = frozenset({"portal.ura.go.ug"})
_NAME_CHARS = frozenset("abcdefghijklmnopqrstuvwxyz0123456789-")
_MAX_LINES = 500
_SECTION_ORDERS = (["Steps", "Example"], ["Steps", "Example", "Notes"])
_NO_LINK = "links nowhere: a linked document becomes part of the instructions"
_NO_NUMBER = (
    "figures, deadlines, section numbers and form codes come from the tool result "
    "or the retrieved passages"
)
_GROUP_RULE = "a group folder is named like a skill and holds no digit; with - as _ it is the domain"
_ROOT_EXTRAS = frozenset({"_template", "__pycache__"})


class SkillError(ValueError):
    """A skill folder that breaks a rule; names the folder and the rule."""

    def __init__(self, folder: str, reason: str) -> None:
        super().__init__(f"{folder}: {reason}")
        self.folder = folder
        self.reason = reason


@dataclass(frozen=True)
class SkillFile:
    name: str
    title: str
    description: str
    exemplar_id: str
    domain: str
    tools: tuple[str, ...]
    steps: tuple[str, ...]
    example: str
    example_args: dict[str, Any]
    notes: str

    @property
    def intent(self) -> str:
        return self.name.replace("-", "_")


def first_number(text: str, allowed: Iterable[str] = ()) -> str:
    """The first word of *text* that holds a digit and is not an allowed term, or ``""``.

    A digit is allowed in :data:`TERMS_WITH_DIGITS` ("B2G") and in *allowed*, the
    skill's own tool names (``evaluate_b2g_and_uesw_clearance``). Nothing else:
    "45-day", "UGX500000", "VAT18percent" and "within45days" each state a number.
    """
    terms = TERMS_WITH_DIGITS | {term.lower() for term in allowed}
    for word in text.split():
        if any(ch.isdigit() for ch in word) and word.strip(_EDGE).lower() not in terms:
            return word
    return ""


def _stray(text: str, permitted: frozenset[str]) -> str:
    """The first character of *text* outside *permitted*, or ``""``."""
    return next((ch for ch in text if ch not in permitted), "")


def _foreign_host(text: str) -> str:
    """The first word of *text* with a dot inside it that is not a listed host, or ``""``.

    A dot inside a word is how a host is written, so it is allowed only in
    :data:`HOSTS`. A full stop at the end of a word is edge punctuation.
    """
    for word in text.split():
        core = word.strip(_EDGE).lower()
        if "." in core and core not in HOSTS:
            return word
    return ""


def _strings(value: Any) -> Iterable[str]:
    """Every key and string inside a parsed JSON value."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield str(key)
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _is_group(name: str) -> bool:
    """The skill-name rule, no digit at all, and with - as _ a snake_case domain."""
    return (
        set(name) <= _NAME_CHARS and not name.endswith("-") and "--" not in name
        and not any(ch.isdigit() for ch in name) and bool(TOOL_NAME_RE.match(name.replace("-", "_")))
    )


def _links(line: str) -> bool:
    stripped, lowered = line.lstrip(), line.lower()
    return (
        "//" in lowered
        or "www." in lowered
        or "mailto:" in lowered
        or "href" in lowered
        or "<a " in lowered
        or "](" in line
        or (stripped.startswith("[") and "]:" in stripped)
    )


def parse_skill(folder: Path) -> SkillFile:
    """Read and validate one skill folder; :class:`SkillError` names the rule it breaks."""
    def refuse(reason: str) -> SkillError:
        return SkillError(folder.name, reason)

    try:
        evals = folder / "evals"
        layout_ok = sorted(p.name for p in folder.iterdir()) == ["SKILL.md", "evals"] and (
            evals.is_dir() and [p.name for p in evals.iterdir()] == ["trigger-queries.json"]
        )
        if not layout_ok:
            raise refuse(
                "a skill folder holds SKILL.md and evals/trigger-queries.json and nothing else "
                "(no scripts/, references/ or assets/)"
            )
        skill_md = folder / "SKILL.md"
        # A link to a device or a pipe would never finish reading.
        if skill_md.is_symlink() or not skill_md.is_file() or evals.is_symlink():
            raise refuse("SKILL.md and evals/ are a regular file and a real folder, not links")
        if skill_md.stat().st_size > _MAX_BYTES:
            raise refuse(f"SKILL.md is at most {_MAX_BYTES} bytes")
        lines = skill_md.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as exc:
        raise refuse(f"cannot be read: {exc}") from exc

    if len(lines) >= _MAX_LINES:
        raise refuse(f"SKILL.md must be under {_MAX_LINES} lines")
    if any(_links(line) for line in lines):
        raise refuse(f"SKILL.md {_NO_LINK}")

    # -- frontmatter ----------------------------------------------------------
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), 0)
    if not lines or lines[0].strip() != "---" or not end:
        raise refuse("SKILL.md starts with YAML frontmatter between --- lines")
    try:
        meta = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as exc:
        raise refuse(f"frontmatter is not valid YAML: {exc}") from exc
    if not isinstance(meta, dict):
        raise refuse("frontmatter must be a mapping")
    if "allowed-tools" in meta:
        raise refuse("allowed-tools is refused: a skill never approves a tool; the tool's own risk tier does (ADR-0022)")
    unknown = sorted(str(key) for key in meta if key not in _FRONTMATTER_KEYS)
    if unknown:
        raise refuse(f"unknown frontmatter key: {', '.join(unknown)}")

    name = meta.get("name")
    if not (
        isinstance(name, str) and 1 <= len(name) <= 64 and set(name) <= _NAME_CHARS
        and not name.startswith("-") and not name.endswith("-") and "--" not in name
    ):
        raise refuse("name is 1 to 64 characters of a-z, 0-9 and -, with no leading, trailing or double hyphen")
    if name != folder.name:
        raise refuse(f"name {name!r} must equal the folder name")
    description = meta.get("description")
    if not isinstance(description, str) or not 1 <= len(description.strip()) <= 1024:
        raise refuse("description is required, 1 to 1024 characters")
    description = description.strip()
    if "compatibility" in meta and not (
        isinstance(meta["compatibility"], str) and 1 <= len(meta["compatibility"]) <= 500
    ):
        raise refuse("compatibility is 1 to 500 characters")
    if not isinstance(meta.get("license", ""), str):
        raise refuse("license is a string")
    metadata = meta.get("metadata", {})
    if not isinstance(metadata, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in metadata.items()
    ):
        raise refuse("metadata maps string keys to string values")
    if "allowed-tools" in metadata:
        raise refuse("allowed-tools is refused: a skill never approves a tool; the tool's own risk tier does (ADR-0022)")
    if "ura-domain" in metadata:
        raise refuse("metadata ura-domain is refused: the group folder is the domain")
    unknown = sorted(key for key in metadata if key not in _METADATA_KEYS)
    if unknown:
        raise refuse(f"unknown metadata key: {', '.join(unknown)}")
    if not _is_group(folder.parent.name):
        raise refuse(_GROUP_RULE)

    exemplar_id = metadata.get("ura-id", "")
    slug, number = exemplar_id[3:-3], exemplar_id[-2:]
    if not (
        exemplar_id.startswith("ex-") and exemplar_id[-3:-2] == "-" and slug
        and set(slug) <= _NAME_CHARS and number.isascii() and number.isdigit()
    ):
        raise refuse("metadata ura-id is shaped ex-<slug>-NN")
    domain = folder.parent.name.replace("-", "_")
    tools = tuple(metadata.get("ura-tools", "").split())
    if not tools or not all(TOOL_NAME_RE.match(t) for t in tools):
        raise refuse("metadata ura-tools names one or more tools, each a snake_case identifier")
    if not TOOL_NAME_RE.match(name.replace("-", "_")):
        raise refuse("the name, with - as _, must be a snake_case intent")

    # -- body -----------------------------------------------------------------
    body = lines[end + 1 :]
    starts = [i for i, line in enumerate(body) if line.strip()]
    if not starts or not body[starts[0]].startswith("# "):
        raise refuse("the body starts with a '# Title' line")
    title = body[starts[0]][2:].strip()
    sections: dict[str, list[str]] = {}
    for line in body[starts[0] + 1 :]:
        if line.startswith("#"):
            heading = line[3:].strip() if line.startswith("## ") else line
            if heading in sections:
                raise refuse(f"section {line!r} appears twice")
            sections[heading] = []
        elif sections:
            sections[list(sections)[-1]].append(line.strip())
        elif line.strip():
            raise refuse("nothing goes between the title and ## Steps")
    if list(sections) not in _SECTION_ORDERS:
        raise refuse("the body has ## Steps, ## Example and an optional ## Notes, in that order, and no other heading")

    steps: list[str] = []
    for line in filter(None, sections["Steps"]):
        number_text, dot, step = line.partition(". ")
        if not dot or number_text != str(len(steps) + 1) or not step.strip():
            raise refuse(f"steps are a numbered list, 1. 2. 3., one step per line: {line!r}")
        steps.append(step.strip())
    if not 2 <= len(steps) <= MAX_PLAN_STEPS:
        raise refuse(f"a procedure has 2 to {MAX_PLAN_STEPS} steps")
    if any(len(step) > MAX_STEP_CHARS for step in steps):
        raise refuse(f"a step is at most {MAX_STEP_CHARS} characters")

    example_lines = list(filter(None, sections["Example"]))
    if not example_lines:
        raise refuse("## Example starts with the taxpayer's question")
    example, fence = example_lines[0], example_lines[1:]
    example_args: Any = {}
    if fence:
        if fence[0] != "```json" or fence[-1] != "```" or len(fence) < 3 or any(
            line.startswith("```") for line in fence[1:-1]
        ):
            raise refuse("after the question, ## Example holds only a fenced json block of tool arguments")
        try:
            example_args = json.loads("\n".join(fence[1:-1]))
        except json.JSONDecodeError as exc:
            raise refuse(f"the tool arguments are not valid JSON: {exc}") from exc
        if not isinstance(example_args, dict):
            raise refuse("the tool arguments are a JSON object")
    notes = " ".join(filter(None, sections.get("Notes", [])))

    # The name becomes the intent, which heads the outline in the prompt. The id and the
    # tool names are returned with the procedure by the memory tool.
    model_visible = [("name", name.replace("-", " ")), ("description", description), ("title", title), ("notes", notes)]
    model_visible += [(f"step {i}", step) for i, step in enumerate(steps, 1)]
    listed = [("ura-id", slug.replace("-", " ")), ("ura-domain", domain.replace("_", " "))]
    for where, text in [*listed, *(("ura-tools", tool.replace("_", " ")) for tool in tools)]:
        stated = first_number(text)
        if stated:
            raise refuse(f"the {where} states {stated!r}: {_NO_NUMBER}")
    for where, text in model_visible:
        stated = first_number(text, tools)
        if stated:
            raise refuse(f"the {where} states {stated!r}: {_NO_NUMBER}")
        stray = _stray(text, _PROSE)
        if stray:
            raise refuse(f"the {where} holds {stray!r}: only letters, spaces and {_EDGE} _ are allowed")
        host = _foreign_host(text)
        if host:
            raise refuse(f"the {where} names {host!r}: a dot inside a word is allowed only in a listed host")
        if _links(text):  # the decoded text, where a YAML escape cannot hide a link
            raise refuse(f"the {where} {_NO_LINK}")
    # The memory tool returns the example and its arguments with the procedure.
    for where, text in [("example", example), *(("tool arguments", s) for s in _strings(example_args))]:
        stray = _stray(text, _EXAMPLE)
        if stray or _links(text) or _foreign_host(text):
            raise refuse(f"the {where} holds {stray or _foreign_host(text) or 'a link'!r}: {_NO_LINK}")

    return SkillFile(
        name=name,
        title=title,
        description=description,
        exemplar_id=exemplar_id,
        domain=domain,
        tools=tools,
        steps=tuple(steps),
        example=example,
        example_args=example_args,
        notes=notes,
    )


def _entries(folder: Path, refused: list[str]) -> list[tuple[Path, bool]]:
    """``(path, is_dir)`` for each entry of *folder*, sorted; a read error becomes a refusal."""
    try:
        return sorted((p, p.is_dir()) for p in folder.iterdir())
    except OSError as exc:
        refused.append(f"{folder.name}: cannot be read: {exc}")
        return []


def load_catalog(root: Path = SKILLS_DIR) -> tuple[tuple[SkillFile, ...], tuple[str, ...]]:
    """The skills under ``root/<group>/`` in ``ura-id`` order, and one message per folder refused.

    Never raises. A refused folder is logged at error level and left out, so a
    bad file costs one procedure and never the memory service; CI is where a
    bad file fails (``App/tests/agents/test_skill_catalog.py``). The root holds
    group folders, ``_template`` (never loaded), Python files and
    ``__pycache__``; a group folder holds skill folders; a skill name is unique
    across groups.
    """
    skills: list[SkillFile] = []
    refused: list[str] = []
    folders: list[Path] = []
    for entry, is_dir in _entries(root, refused):
        if entry.name in _ROOT_EXTRAS or (entry.suffix == ".py" and not is_dir):
            continue
        if not is_dir:
            refused.append(f"{entry.name}: the skills directory holds only group folders, _template and Python files")
        elif not _is_group(entry.name):
            refused.append(f"{entry.name}: {_GROUP_RULE}")
        else:
            for folder, folder_is_dir in _entries(entry, refused):
                if folder_is_dir:
                    folders.append(folder)
                else:
                    refused.append(f"{entry.name}/{folder.name}: a group folder holds only skill folders")
    for folder in folders:
        try:
            skills.append(parse_skill(folder))
        except SkillError as exc:
            refused.append(str(exc))
        except Exception as exc:  # this runs at import: no file may take the memory service down
            refused.append(f"{folder.name}: cannot be parsed: {type(exc).__name__}")
    ids = Counter(skill.exemplar_id for skill in skills)
    names = Counter(skill.name for skill in skills)
    refused += [f"{s.name}: ura-id {s.exemplar_id} is not unique" for s in skills if ids[s.exemplar_id] > 1]
    refused += [
        f"{s.domain.replace('_', '-')}/{s.name}: a skill name is unique across groups"
        for s in skills
        if names[s.name] > 1
    ]
    for message in refused:
        logger.error("curated procedure refused: %s", message)
    kept = sorted(
        (s for s in skills if ids[s.exemplar_id] == names[s.name] == 1), key=lambda s: (s.exemplar_id[-2:], s.name)
    )
    return tuple(kept), tuple(refused)
