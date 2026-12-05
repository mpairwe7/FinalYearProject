"""CI/CD supply-chain policy (ADR-0011), enforced offline in the root suite.

Replaces the string checks that lived in the journey-copilot tests, which
looked for six retired SHAs and two spellings of ``NODE_VERSION: 20``. The
invariants here are structural, so they hold for pins nobody has seen yet:

* every action is pinned to a full commit SHA carrying a version comment,
  and one action resolves to one SHA across the whole repo;
* every checkout makes an explicit ``persist-credentials`` decision, and
  only the jobs that push a commit keep the token;
* no workflow input or event text is spliced into a shell or JS body;
* container images are version + digest pinned, never ``:latest`` — in
  workflows and in every Dockerfile, whose directories Dependabot watches;
* Node and Bun come from one version file each, and the Dockerfiles that
  ship the frontend use the same majors, digest-pinned;
* every Dependabot ecosystem waits out a cooldown, the frontend is updated
  through its real lockfile (``bun``), and auto-merge is enabled only where
  the base branch requires status checks;
* the OpenTelemetry family moves in lockstep, and the backend lockfile
  satisfies the requirements it was compiled from;
* cosign verification is pinned to this repository's signing workflow.

``zizmor`` (actions-security.yml) audits the same tree more deeply in CI.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
COMPOSITES = sorted((ROOT / ".github" / "actions").glob("*/action.yml"))
FRONTEND = ROOT / "App" / "frontend"

#: Workflows whose job commits back to the repo and so must keep the token.
PUSHING_WORKFLOWS = {"scheduled-crawl.yml", "ura-chatbot-roll-hf-space.yml"}
#: Reviewed workflow_run consumers (they never check out the triggering head).
WORKFLOW_RUN_ALLOWED = {"lighthouse-live.yml"}
#: Pins retired by ADR-0011 (Node 20 runtimes) and the #621 refresh.
RETIRED_PINS = (
    "setup-python@a26af69b",
    "download-artifact@d3f86a10",
    "build-push-action@4f58ea79",
    "checkout@34e11487",
    "cache@0057852b",
    "github-script@f28e40c7",
    "codecov-action@b9fd7d16",
    "fetch-metadata@d7267f60",
    "action-baseline@2b5fc7f9",
    "scorecard-action@2d114668",
    "cache@27d5ce7f",
)

_USES_LINE = re.compile(r"^\s*-?\s*uses:\s*(?P<ref>[^\s#]+)(?P<rest>.*)$", re.M)
_PINNED = re.compile(r"^(?P<action>[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)(?:/[^@]+)?@(?P<sha>[0-9a-f]{40})$")
_VERSION_COMMENT = re.compile(r"#\s*v?\d+(\.\d+)*\b")
_UNTRUSTED_EXPR = re.compile(r"\$\{\{\s*(inputs\.|github\.event\.|github\.head_ref|github\.base_ref)")
#: The refs build-push signs from; verification accepts no other.
_SIGNER_REFS = "@refs/(heads/(dev|main)|tags/v[^/]+)$"
_SIGN_IF = "github.ref == 'refs/heads/dev' || github.ref == 'refs/heads/main' || startsWith(github.ref, 'refs/tags/v')"
_DIGEST_IMAGE = re.compile(r"^[^\s:@]+:[A-Za-z0-9_.-]+@sha256:[0-9a-f]{64}$")
#: Our own image, rolled to an immutable ``sha-`` tag by ura-chatbot-roll-hf-space.yml.
SELF_ROLLED = {"App/deploy/hf-space/Dockerfile": "landwind/ura-chatbot:sha-"}
_SKIP_DIRS = {"node_modules", "CosyVoice"}


def _dockerfiles() -> list[Path]:
    """Return all tracked Dockerfiles in the repository."""
    return sorted(
        p
        for p in ROOT.rglob("Dockerfile*")
        if p.is_file()
        and p.suffix != ".dockerignore"
        and not any(part.startswith(".") or part in _SKIP_DIRS for part in p.relative_to(ROOT).parts[:-1])
    )


def _load(path: Path) -> dict[str, Any]:
    """Parse a YAML file into a dictionary."""
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _steps(doc: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Yield ``(job_name, step)`` pairs for a workflow or composite action."""
    if "runs" in doc:  # composite action
        return [("composite", s) for s in doc["runs"].get("steps", []) or []]
    out = []
    for job_name, job in (doc.get("jobs") or {}).items():
        out.extend((job_name, s) for s in job.get("steps", []) or [])
    return out


def _triggers(doc: dict[str, Any]) -> set[str]:
    """Return the set of event trigger names for a workflow document."""
    # PyYAML reads the bare key `on` as boolean True.
    on = doc.get("on", doc.get(True))
    if isinstance(on, str):
        return {on}
    if isinstance(on, list):
        return set(on)
    return set(on or {})


@pytest.mark.parametrize("path", WORKFLOWS + COMPOSITES, ids=lambda p: p.parent.name + "/" + p.name)
def test_every_action_is_sha_pinned_with_a_version_comment(path: Path):
    """Every external GitHub Action uses a 40-char commit SHA and version comment."""
    for m in _USES_LINE.finditer(path.read_text(encoding="utf-8")):
        ref = m.group("ref").strip("'\"")
        if ref.startswith("./"):
            continue
        assert _PINNED.match(ref), f"{path.name}: `{ref}` is not pinned to a 40-char commit SHA"
        assert _VERSION_COMMENT.search(m.group("rest")), (
            f"{path.name}: `{ref}` needs a `# vX.Y.Z` comment so Dependabot can track it"
        )
    text = path.read_text(encoding="utf-8")
    for retired in RETIRED_PINS:
        assert retired not in text, f"{path.name} still uses retired pin {retired}"


def test_one_action_resolves_to_one_sha_across_the_repo():
    """Each external action is pinned to the same commit SHA in every workflow."""
    seen: dict[str, dict[str, str]] = {}
    for path in WORKFLOWS + COMPOSITES:
        for m in _USES_LINE.finditer(path.read_text(encoding="utf-8")):
            pinned = _PINNED.match(m.group("ref").strip("'\""))
            if pinned:
                seen.setdefault(pinned.group("action"), {})[pinned.group("sha")] = path.name
    drift = {action: shas for action, shas in seen.items() if len(shas) > 1}
    assert not drift, f"same action pinned to different SHAs: {json.dumps(drift, indent=2)}"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_checkouts_decide_persist_credentials_explicitly(path: Path):
    """Every actions/checkout step sets persist-credentials explicitly."""
    for job, step in _steps(_load(path)):
        if "actions/checkout@" not in str(step.get("uses", "")):
            continue
        with_block = step.get("with") or {}
        assert "persist-credentials" in with_block, (
            f"{path.name}:{job}: checkout must set persist-credentials (false unless the job pushes)"
        )
        if with_block["persist-credentials"] is not False:
            assert path.name in PUSHING_WORKFLOWS, (
                f"{path.name}:{job}: only workflows that push a commit may keep the checkout token"
            )


@pytest.mark.parametrize("path", WORKFLOWS + COMPOSITES, ids=lambda p: p.parent.name + "/" + p.name)
def test_no_untrusted_expression_is_spliced_into_a_script(path: Path):
    """Untrusted workflow inputs and event fields are passed via env: instead of inline."""
    for job, step in _steps(_load(path)):
        bodies = [str(step.get("run") or ""), str((step.get("with") or {}).get("script") or "")]
        for body in bodies:
            hit = _UNTRUSTED_EXPR.search(body)
            assert hit is None, (
                f"{path.name}:{job}:{step.get('name', '?')}: pass `{hit.group(0)}…` through env: "
                "and reference the variable instead (template injection)"
            )


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_triggers_that_run_with_repo_trust_are_reviewed(path: Path):
    """Forbid pull_request_target and restrict workflow_run to reviewed workflows."""
    triggers = _triggers(_load(path))
    assert "pull_request_target" not in triggers, f"{path.name}: pull_request_target is not allowed"
    if "workflow_run" in triggers:
        assert path.name in WORKFLOW_RUN_ALLOWED, f"{path.name}: unreviewed workflow_run trigger"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: p.name)
def test_container_images_are_digest_pinned(path: Path):
    """Workflow container and service images are pinned by tag and sha256 digest."""
    for job_name, job in (_load(path).get("jobs") or {}).items():
        images = []
        container = job.get("container")
        if isinstance(container, dict) and container.get("image"):
            images.append(container["image"])
        elif isinstance(container, str):
            images.append(container)
        for svc in (job.get("services") or {}).values():
            if isinstance(svc, dict) and svc.get("image"):
                images.append(svc["image"])
        for image in images:
            assert ":latest" not in image, f"{path.name}:{job_name}: {image} uses :latest"
            assert _DIGEST_IMAGE.match(image), f"{path.name}:{job_name}: {image} must be pinned by digest"



@pytest.mark.parametrize("path", _dockerfiles(), ids=lambda p: str(p.relative_to(ROOT)))
def test_dockerfile_images_are_digest_pinned(path: Path):
    """A tag alone is mutable: ``python:3.11-slim-bookworm`` and ``uv:0.7``
    were rebuilt underneath this repo between two identical builds."""
    assert not _DIGEST_IMAGE.match("python@sha256:" + "a" * 64), "tagless digest references must be rejected"
    name = str(path.relative_to(ROOT))
    text = path.read_text(encoding="utf-8")
    stages = {s.lower() for s in re.findall(r"^FROM\s+\S+\s+AS\s+(\S+)", text, re.M | re.I)}
    images = re.findall(r"^FROM\s+(?:--platform=\S+\s+)?(\S+)", text, re.M | re.I)
    images += [
        line.split("--from=", 1)[1].split()[0]
        for line in text.splitlines()
        if line.lstrip().upper().startswith("COPY") and "--from=" in line
    ]
    assert images, f"{name}: no base image found"
    for image in images:
        if image.lower() in stages or image.isdigit():
            continue
        if name in SELF_ROLLED and image.startswith(SELF_ROLLED[name]):
            continue
        assert "$" not in image, f"{name}: {image} — Dependabot cannot see an ARG-built image reference"
        assert _DIGEST_IMAGE.match(image), f"{name}: {image} must be pinned by tag and digest"

def test_node_and_bun_come_from_one_version_file_each():
    """Workflows read Node and Bun versions from .nvmrc and .bun-version."""
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"^\s*NODE_VERSION:", text, re.M), f"{path.name}: use App/frontend/.nvmrc"
        assert not re.search(r"^\s*BUN_VERSION:", text, re.M), f"{path.name}: use App/frontend/.bun-version"
        for job, step in _steps(_load(path)):
            uses, with_block = str(step.get("uses", "")), step.get("with") or {}
            if "actions/setup-node@" in uses:
                assert with_block.get("node-version-file") == "App/frontend/.nvmrc", f"{path.name}:{job}"
                assert "node-version" not in with_block, f"{path.name}:{job}: literal node-version"
            if "oven-sh/setup-bun@" in uses:
                assert with_block.get("bun-version-file") == "App/frontend/.bun-version", f"{path.name}:{job}"
                assert "bun-version" not in with_block, f"{path.name}:{job}: literal bun-version"


def test_shipped_frontend_runtimes_match_ci_and_are_digest_pinned():
    """Frontend Dockerfiles use the same Node/Bun versions as CI, pinned by digest."""
    node_major = (FRONTEND / ".nvmrc").read_text(encoding="utf-8").strip()
    bun_version = (FRONTEND / ".bun-version").read_text(encoding="utf-8").strip()
    assert re.fullmatch(r"\d+", node_major), ".nvmrc holds a bare Node major"
    assert int(node_major) >= 24, "Node 20 is EOL and removed from GitHub runners"
    engines = json.loads((FRONTEND / "package.json").read_text(encoding="utf-8"))["engines"]["node"]
    assert engines == f">={node_major}.0.0", "package.json engines.node must match .nvmrc"

    dockerfiles = {
        "App/frontend/Dockerfile": FRONTEND / "Dockerfile",
        "App/Dockerfile.cranecloud": ROOT / "App" / "Dockerfile.cranecloud",
    }
    for name, path in dockerfiles.items():
        text = path.read_text(encoding="utf-8")
        froms = re.findall(r"^FROM\s+(\S+)", text, re.M)
        node_froms = [f for f in froms if f.startswith("node:")]
        bun_froms = [f for f in froms if f.startswith("oven/bun:")]
        assert node_froms or bun_froms, f"{name}: no Node/Bun base image found"
        for image in node_froms:
            assert image.startswith(f"node:{node_major}-"), f"{name}: {image} != Node {node_major} (.nvmrc)"
            assert _DIGEST_IMAGE.match(image), f"{name}: {image} must be pinned by digest"
        for image in bun_froms:
            assert image.startswith(f"oven/bun:{bun_version}-"), f"{name}: {image} != Bun {bun_version}"
            assert _DIGEST_IMAGE.match(image), f"{name}: {image} must be pinned by digest"
        for image in re.findall(r"^COPY\s+--from=(\S*[:/]\S*)", text, re.M):
            assert not image.startswith(("node:", "oven/bun:")), (
                f"{name}: copy Node/Bun from a named FROM stage so Dependabot sees the pin"
            )
            assert _DIGEST_IMAGE.match(image), f"{name}: COPY --from={image} must be pinned by digest"
        instructions = "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#"))
        assert "setup_2" not in instructions and "nodesource" not in instructions, (
            f"{name}: no curl | bash Node installer"
        )


def test_dependabot_cooldown_and_coverage():
    """Dependabot enforces a >=7-day cooldown and covers every Dockerfile directory."""
    config = _load(ROOT / ".github" / "dependabot.yml")
    ecosystems: dict[str, list[str]] = {}
    for update in config["updates"]:
        eco = update["package-ecosystem"]
        dirs = update.get("directories") or [update["directory"]]
        ecosystems.setdefault(eco, []).extend(dirs)
        cooldown = update.get("cooldown") or {}
        assert int(cooldown.get("default-days", 0)) >= 7, f"{eco} {dirs}: cooldown under 7 days"
    assert "npm" not in ecosystems, "the frontend lockfile is bun.lock; npm updates skip it"
    assert "/App/frontend" in ecosystems.get("bun", [])
    for needed in ("/App", "/App/frontend"):  # no Dockerfile is left at the root (ADR-0064)
        assert needed in ecosystems.get("docker", []), f"Dependabot docker does not cover {needed}"
    # A digest pin nobody bumps goes stale, so every Dockerfile's directory is watched.
    for path in _dockerfiles():
        name = str(path.relative_to(ROOT))
        if name in SELF_ROLLED:
            continue
        rel = path.parent.relative_to(ROOT).as_posix()
        directory = "/" if rel == "." else f"/{rel}"
        assert directory in ecosystems.get("docker", []), f"Dependabot docker does not watch {directory} ({name})"


def test_signatures_are_verified_against_this_repository_only():
    """Cosign verification and signing are restricted to protected refs of this repository."""
    for path in WORKFLOWS:
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"certificate-identity-regexp=[\"']?\.\*[\"']?(\s|\\|$)", text), (
            f"{path.name}: cosign verify must pin the signer identity, not accept any workflow"
        )
        # Any ref of this repo is not enough: a branch anyone can push to would
        # sign as this workflow. Only the protected refs build-push signs from.
        for pattern in re.findall(r"certificate-identity-regexp=\"([^\"]+)\"", text):
            assert pattern.endswith(_SIGNER_REFS), f"{path.name}: {pattern} must end in {_SIGNER_REFS}"
    build = _load(ROOT / ".github" / "workflows" / "ura-chatbot-build-push.yml")
    sign = build["jobs"]["sign"]
    assert sign["uses"] == "./.github/workflows/container-sign-provenance.yml"
    assert "build" in ([sign["needs"]] if isinstance(sign["needs"], str) else sign["needs"])
    assert sign["if"] == _SIGN_IF, "sign only what can be deployed: dev, main and v* tags"
    # The image name contains the Docker Hub username, a secret, so a job
    # output carrying it is dropped ("Skip output ... may contain secret") and
    # the first real run signed nothing. It must be a literal.
    env = build["env"]
    assert sign["with"]["image"] == f"{env['REGISTRY']}/{env['IMAGE_NAME']}"
    for name, value in (build["jobs"]["build"].get("outputs") or {}).items():
        assert "IMAGE_NAME" not in str(value) and "image_ref" not in str(value), (
            f"build output {name} would carry the secret-masked image name"
        )
    # G233(a): Deploy dispatches must depend on `sign` as well as `build` so no
    # unsigned image rolls out to Crane Cloud or the HF Space.
    for deploy_job in ("dispatch-deploy", "dispatch-hf-space-roll"):
        needs = build["jobs"][deploy_job].get("needs") or []
        needs_set = {needs} if isinstance(needs, str) else set(needs)
        assert {"build", "sign", "scan"} <= needs_set, (
            f"{deploy_job} must depend on 'build', 'sign' and 'scan' (got {sorted(needs_set)})"
        )
    # G725: the image that ships is scanned before it deploys. The Trivy gate in
    # security-trivy.yml scans other images, so this job is the only one that
    # reads the Space's image, and it must be able to stop the roll.
    scan = build["jobs"]["scan"]
    assert scan["needs"] == "build"
    trivy = next(s for s in scan["steps"] if str(s.get("uses", "")).startswith("aquasecurity/trivy-action@"))
    assert trivy["with"]["image-ref"] == (
        f"{env['REGISTRY']}/{env['IMAGE_NAME']}@${{{{ needs.build.outputs.digest }}}}"
    ), "scan the exact digest the build pushed"
    assert str(trivy["with"]["exit-code"]) == "1", "a finding must fail the job, or the roll goes ahead"
    assert set(trivy["with"]["severity"].split(",")) >= {"CRITICAL", "HIGH"}


def _requirement_lines(path: Path) -> list[str]:
    """Return non-empty, non-comment requirement lines from a requirements file."""
    return [
        line.split("#", 1)[0].strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.split("#", 1)[0].strip() and not line.lstrip().startswith(("-", "--"))
    ]


_OTEL_REQUIREMENTS = (
    ROOT / "App" / "requirements.txt",
    ROOT / "App" / "backend" / "requirements.txt",
    ROOT / "App" / "backend" / "requirements-cranecloud.txt",
)
_OTEL_CORE = ("opentelemetry-api", "opentelemetry-sdk", "opentelemetry-exporter-otlp-proto-grpc")
_OTEL_CONTRIB = ("opentelemetry-instrumentation-fastapi", "opentelemetry-instrumentation-httpx")


def _otel_contrib_for(core: str) -> str:
    """Core ``1.Y.Z`` ships with contrib ``0.(Y+21)bZ``, which pins the core exactly."""
    _, minor, patch = (int(part) for part in core.split("."))
    return f"0.{minor + 21}b{patch}"


@pytest.mark.parametrize("path", _OTEL_REQUIREMENTS, ids=lambda p: str(p.relative_to(ROOT)))
def test_opentelemetry_family_moves_in_lockstep(path: Path):
    """#633 bumped the core to 1.45.1 and left contrib on 0.66b0, which pins
    ``opentelemetry-api==1.45.0``: every backend install became unresolvable
    while the root suite, which installs 1.45.0, stayed green."""
    lines = {re.split(r"[<>=!~ ;\[]", line, maxsplit=1)[0].lower(): line for line in _requirement_lines(path)}
    floors = set()
    for name in _OTEL_CORE:
        match = re.fullmatch(rf"{name}>=(\d+\.\d+\.\d+),<\d+\.\d+", lines.get(name, ""))
        assert match, f"{path.name}: {name} must be pinned as >=1.Y.Z,<1.(Y+1)"
        floors.add(match.group(1))
    assert len(floors) == 1, f"{path.name}: the core packages disagree: {sorted(floors)}"
    contrib = _otel_contrib_for(floors.pop())
    for name in _OTEL_CONTRIB:
        assert lines.get(name) == f"{name}=={contrib}", f"{path.name}: {name} must be =={contrib}"


def test_backend_lockfile_satisfies_its_requirements():
    """The lock is compiled from requirements.txt and requirements-receptionist.txt (see its
    header). Dependabot edits it in place, and it had drifted below its own floors
    (Pillow 12.3.0 under ``Pillow>=13.0.0``, contrib 0.66b0 under api 1.45.1)."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    lock_text = (ROOT / "App" / "backend" / "requirements.lock.txt").read_text(encoding="utf-8")
    pinned = {
        canonicalize_name(name): version
        for name, version in re.findall(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)", lock_text, re.M)
    }
    env = {"python_version": "3.14", "python_full_version": "3.14.0", "sys_platform": "linux",
           "platform_system": "Linux", "platform_machine": "x86_64", "os_name": "posix",
           "implementation_name": "cpython", "platform_python_implementation": "CPython", "extra": ""}
    semconv = pinned.get("opentelemetry-semantic-conventions")
    assert semconv == _otel_contrib_for(pinned["opentelemetry-api"]), "lock: OpenTelemetry contrib/core mismatch"
    backend = ROOT / "App" / "backend"
    lists = ("requirements.txt", "requirements-receptionist.txt", "requirements-overrides.txt")
    for line in (line for name in lists for line in _requirement_lines(backend / name)):
        req = Requirement(line)
        if req.marker is not None and not req.marker.evaluate(env):
            continue
        version = pinned.get(canonicalize_name(req.name))
        assert version is not None, f"lock is missing {req.name}"
        assert req.specifier.contains(version, prereleases=True), f"lock pins {req.name}=={version}, outside {req}"


def test_the_api_image_installs_only_its_hashed_lock():
    """The API image installed ranges from two lists, and its lock described another
    torch build (PyPI's CUDA 13, where the image took CUDA 12.6) and was never installed (G690)."""
    dockerfile = (ROOT / "App" / "Dockerfile").read_text(encoding="utf-8")
    install = re.search(r"uv pip install --require-hashes -r requirements\.lock\.txt (.+)", dockerfile)
    assert install, "the API image must install its lock with --require-hashes"
    for ranges in ("-r requirements.txt", "-r requirements-receptionist.txt", "--override"):
        assert ranges not in dockerfile, f"the API image must not resolve again ({ranges})"

    lock = (ROOT / "App" / "backend" / "requirements.lock.txt").read_text(encoding="utf-8")
    header = lock.split("\n", 2)[1]
    # The install fetches from the indexes the lock was compiled against, or the hashes and torch build differ.
    index_options = re.compile(r"--(index-url|extra-index-url|default-index|index|find-links|index-strategy)[ =](\S+)")
    installed_from = set(index_options.findall(install.group(1)))
    assert installed_from == set(index_options.findall(header)), "the install and the lock name different indexes"
    assert ("index-strategy", "unsafe-best-match") in installed_from
    for source in ("requirements.txt", "requirements-receptionist.txt", "--override App/backend/requirements-overrides.txt"):
        assert source in header, f"the lock header does not compile {source}"
    index = re.search(r"/whl/(\w+)", install.group(1)).group(1)
    assert re.search(rf"^torch==\S+\+{index} ", lock, re.M), f"torch in the lock is not the {index} build"
    blocks = re.split(r"\n(?=[A-Za-z0-9])", lock)
    unhashed = [b.splitlines()[0] for b in blocks if re.match(r"^[A-Za-z0-9_.-]+==", b) and "--hash=sha256:" not in b]
    assert unhashed == []


def test_dependabot_automerge_waits_for_required_checks():
    """``gh pr merge --auto`` waits only for required checks; with none it merges at once."""
    doc = _load(ROOT / ".github" / "workflows" / "dependabot-automerge.yml")
    steps = doc["jobs"]["dependabot-automerge"]["steps"]
    gate = next(step for step in steps if step.get("id") == "gate")
    assert "required_status_checks" in gate["run"]
    for step in steps:
        if "gh pr merge" in str(step.get("run", "")):
            assert "steps.gate.outputs.required == 'true'" in str(step.get("if", "")), (
                f"{step.get('name')}: auto-merge must be gated on the base branch requiring checks"
            )


def test_dependabot_automerge_never_takes_a_major():
    """Three groups carry no update-types (vitest, next, hf-cluster), so a grouped pull request
    can hold a major. The step exempted grouped pull requests through `package-group`, an output
    fetch-metadata does not have, so the exemption never applied. It is gone, so that correcting
    the name cannot switch it on."""
    steps = _load(ROOT / ".github" / "workflows" / "dependabot-automerge.yml")["jobs"]["dependabot-automerge"]["steps"]
    merging = [step for step in steps if "gh pr merge" in str(step.get("run", ""))]
    assert merging
    for step in merging:
        condition = " ".join(str(step.get("if", "")).split())
        assert "steps.metadata.outputs.update-type != 'version-update:semver-major'" in condition
        assert "||" not in condition and "group" not in condition, f"{step.get('name')}: no exemption from the major rule"


def test_crane_cloud_requirements_install_on_the_python_they_ship_with():
    """#633 raised numpy to >=2.5.4, which needs Python 3.12, in a file the
    production image and CI install on 3.11 — so neither could install it."""
    from packaging.requirements import Requirement

    dockerfile = (ROOT / "App" / "Dockerfile.cranecloud").read_text(encoding="utf-8")
    image_python = set(re.findall(r"^FROM\s+python:(\d+\.\d+)", dockerfile, re.M))
    ci_python = _load(ROOT / ".github" / "workflows" / "ci-ml-pipeline.yml")["env"]["PYTHON_VERSION"]
    assert image_python == {str(ci_python)}, "the Crane Cloud image and CI must test the same Python"
    if image_python == {"3.11"}:
        lines = _requirement_lines(ROOT / "App" / "backend" / "requirements-cranecloud.txt")
        numpy = Requirement(next(line for line in lines if line.lower().startswith("numpy")))
        assert not numpy.specifier.contains("2.5.0"), f"{numpy}: numpy 2.5 requires Python 3.12"


_IMAGE_REQUIREMENTS = ROOT / "App" / "backend" / "requirements-cranecloud.txt"
_IMAGE_LOCK = ROOT / "App" / "backend" / "requirements-cranecloud.lock.txt"


def _image_lock() -> dict[str, str]:
    """Package to pinned version, as the production image installs them."""
    from packaging.utils import canonicalize_name

    return {
        canonicalize_name(name): version
        for name, version in re.findall(r"^([A-Za-z0-9_.-]+)==([^\s;\\]+)", _IMAGE_LOCK.read_text(encoding="utf-8"), re.M)
    }


def test_the_production_image_installs_only_its_hashed_lock():
    """The image installed version ranges with no hashes, so two builds of one commit
    could ship different packages, and nothing checked a downloaded file (ADR-0066)."""
    dockerfile = (ROOT / "App" / "Dockerfile.cranecloud").read_text(encoding="utf-8")
    assert "pip install --require-hashes --only-binary :all: -r requirements-cranecloud.lock.txt" in dockerfile
    assert "-r requirements-cranecloud.txt" not in dockerfile, "the ranges file must not be installed"
    context = (ROOT / "App" / "Dockerfile.cranecloud.dockerignore").read_text(encoding="utf-8")
    assert "!App/backend/requirements-cranecloud.lock.txt" in context, "the lock must reach the build context"
    build = (ROOT / ".github" / "workflows" / "ura-chatbot-build-push.yml").read_text(encoding="utf-8")
    assert '"App/backend/requirements-cranecloud.lock.txt"' in build, "a lock change must rebuild the image"


def test_the_production_lock_satisfies_its_requirements_and_hashes_every_package():
    """A range raised without a new lock, or a hand-edited pin, fails here."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    pinned = _image_lock()
    for line in _requirement_lines(_IMAGE_REQUIREMENTS):
        req = Requirement(line)
        version = pinned.get(canonicalize_name(req.name))
        assert version is not None, f"the lock is missing {req.name}"
        assert req.specifier.contains(version, prereleases=True), f"the lock pins {req.name}=={version}, outside {req}"
    blocks = re.split(r"\n(?=[A-Za-z0-9])", _IMAGE_LOCK.read_text(encoding="utf-8"))
    unhashed = [b.splitlines()[0] for b in blocks if re.match(r"^[A-Za-z0-9_.-]+==", b) and "--hash=sha256:" not in b]
    assert unhashed == []
    assert len(pinned) >= 80, "the lock holds the whole dependency closure, not only the top level"


def test_ci_tests_run_on_the_versions_the_image_ships():
    """CI tested numpy 1.26.4 while the image shipped 2.4.6; four more packages differed too."""
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    ci = (ROOT / ".github" / "workflows" / "ci-ml-pipeline.yml").read_text(encoding="utf-8")
    constrained = "-r App/requirements.txt -c App/backend/requirements-cranecloud.lock.txt"
    assert ci.count(constrained) == ci.count("-r App/requirements.txt"), "every root install is constrained by the lock"
    assert "--require-hashes -r App/backend/requirements-cranecloud.lock.txt" in ci
    assert "-r App/backend/requirements-cranecloud.txt" not in ci, "CI must install the lock, not the ranges"
    pinned = _image_lock()
    excluded = {}
    for line in _requirement_lines(ROOT / "App" / "requirements.txt"):
        req = Requirement(line)
        version = pinned.get(canonicalize_name(req.name))
        if version is not None and not req.specifier.contains(version, prereleases=True):
            excluded[req.name] = f"{req.specifier} excludes the shipped {version}"
    assert excluded == {}, "a root pin that excludes a shipped version makes the constrained install fail"


def test_each_requirements_file_is_audited_on_the_python_it_ships_on():
    """On the wrong Python pip-audit cannot resolve the file and scans nothing."""
    audit = _load(ROOT / ".github" / "workflows" / "devsecops-sast-dast.yml")["jobs"]["pip-audit"]
    pairs = {(entry["requirements"], str(entry["python"])) for entry in audit["strategy"]["matrix"]["include"]}
    ci_python = str(_load(ROOT / ".github" / "workflows" / "ci-ml-pipeline.yml")["env"]["PYTHON_VERSION"])
    api_python = set(re.findall(r"^FROM\s+python:(\d+\.\d+)", (ROOT / "App" / "Dockerfile").read_text(encoding="utf-8"), re.M))
    # The call receptionist's stack ships in the production Space, whose base
    # image is the Crane Cloud one (ADR-0041, G598).
    space_python = set(
        re.findall(r"^FROM\s+python:(\d+\.\d+)", (ROOT / "App" / "Dockerfile.cranecloud").read_text(encoding="utf-8"), re.M)
    )
    assert len(space_python) == 1, space_python
    api, space = api_python.pop(), space_python.pop()
    assert pairs == {
        ("App/requirements.txt", ci_python),
        ("App/backend/requirements.txt", api),
        ("App/ml/requirements-crawl.txt", str(_load(ROOT / ".github" / "workflows" / "scheduled-crawl.yml")["env"]["PYTHON_VERSION"])),
        # Installed in every image: audited on each Python it is installed on.
        ("App/backend/requirements-receptionist.txt", space),
        ("App/backend/requirements-receptionist.txt", api),
        # What production runs, audited as pinned rather than re-resolved (ADR-0066).
        ("App/backend/requirements-cranecloud.lock.txt", space),
    }
    locked = [entry for entry in audit["strategy"]["matrix"]["include"] if entry["requirements"].endswith(".lock.txt")]
    assert [entry.get("locked") for entry in locked] == [True], "the lock is audited as it stands, not re-resolved"


CRAWL_WORKFLOW = ROOT / ".github" / "workflows" / "scheduled-crawl.yml"


def _crawl_job(name: str) -> dict[str, Any]:
    return _load(CRAWL_WORKFLOW)["jobs"][name]


def test_the_job_that_parses_the_web_cannot_write():
    """A parser exploit in the crawl job must have nothing to steal (ADR-0023)."""
    job = _crawl_job("crawl")
    assert job["permissions"]["contents"] == "read"
    assert "pull-requests" not in job["permissions"] or job["permissions"]["pull-requests"] == "read"
    checkout = next(step for step in job["steps"] if "actions/checkout@" in str(step.get("uses", "")))
    assert checkout["with"]["persist-credentials"] is False
    assert "git push" not in json.dumps(job)


def test_the_job_that_can_write_executes_nothing_from_the_crawl():
    """It copies named data files. It must never run a parser, or anything it downloaded."""
    job = _crawl_job("publish")
    assert job["permissions"]["contents"] == "write"
    body = "\n".join(str(step.get("run", "")) for step in job["steps"])
    ran = re.findall(r"\b(python3?|pip|bash|sh|source|npm|bun|node)\b\s", body)
    assert not ran, f"publish must not run {ran}"
    assert "actions/setup-python@" not in json.dumps(job)


def test_the_artifact_is_checked_before_it_is_copied():
    body = "\n".join(str(step.get("run", "")) for step in _crawl_job("publish")["steps"])
    assert "-type l" in body, "a symlink in the artifact could point anywhere"
    assert "-regex" in body, "file names are checked before they reach the branch"


def test_crawled_content_reaches_dev_only_through_a_pull_request():
    """AGENTS.md: never push directly to dev. A crawl is not an exception."""
    text = CRAWL_WORKFLOW.read_text(encoding="utf-8")
    pushes = [line.strip() for line in text.splitlines() if line.strip().startswith("git push")]
    assert pushes == ['git push --force origin "$CANDIDATE_BRANCH"']
    assert _load(CRAWL_WORKFLOW)["env"]["CANDIDATE_BRANCH"] == "data/crawl-candidate"
    assert "gh pr create --base dev" in text
    assert "gh pr merge" not in text, "a person merges: that merge is what builds and rolls"


def test_crawl_dependencies_are_installed_from_a_hash_lock():
    """The old job ran an unpinned pip install with a write token on disk."""
    steps = json.dumps(_crawl_job("crawl"))
    assert "--require-hashes -r App/ml/requirements-crawl.txt" in steps
    lock = (ROOT / "App" / "ml" / "requirements-crawl.txt").read_text(encoding="utf-8")
    pinned = re.findall(r"^([a-z0-9][a-z0-9._-]*)==", lock, re.M)
    assert pinned, "the lock names its packages"
    for block in re.split(r"\n(?=[a-z0-9])", lock):
        if re.match(r"^[a-z0-9][a-z0-9._-]*==", block):
            assert "--hash=sha256:" in block, f"unhashed requirement: {block.splitlines()[0]}"


def test_a_crawl_is_never_cancelled_by_the_next_one():
    assert _load(CRAWL_WORKFLOW)["concurrency"]["cancel-in-progress"] is False


def test_the_crawl_lock_is_watched_by_dependabot():
    config = _load(ROOT / ".github" / "dependabot.yml")
    assert "/App/ml" in {update.get("directory") for update in config["updates"] if update["package-ecosystem"] == "pip"}


_MANIFESTS = {"pip": "requirements*.txt", "docker": "Dockerfile*", "bun": "package.json", "npm": "package.json"}


def test_dependabot_watches_folders_that_hold_a_manifest():
    """ADR-0064 moved `ml/` and the root requirements under App/. Dependabot kept watching
    `/ml` and `/`, found nothing there and said nothing, and the old test asserted the string."""
    config = _load(ROOT / ".github" / "dependabot.yml")
    empty = []
    for update in config["updates"]:
        pattern = _MANIFESTS.get(update["package-ecosystem"])
        if pattern is None:
            continue
        for directory in [update["directory"]] if "directory" in update else update["directories"]:
            if not list((ROOT / directory.lstrip("/")).glob(pattern)):
                empty.append(f"{update['package-ecosystem']}: {directory}")
    assert empty == []


def test_packages_the_root_list_pins_exactly_move_only_with_it():
    """CI installs App/requirements.txt with the production lock as constraints. The /App/backend
    job moved fastapi, uvicorn and pydantic in the backend files alone (#785), and the root's
    exact pins made the install unresolvable. The /App job edits both, so it owns them."""
    from fnmatch import fnmatch

    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    updates = _load(ROOT / ".github" / "dependabot.yml")["updates"]
    backend = next(u for u in updates if u["package-ecosystem"] == "pip" and u.get("directory") == "/App/backend")
    ignored = [i["dependency-name"] for i in backend.get("ignore", []) if not ({"versions", "update-types"} & i.keys())]
    shipped = _image_lock()
    pinned = [Requirement(line) for line in _requirement_lines(ROOT / "App" / "requirements.txt")]
    shared = [canonicalize_name(r.name) for r in pinned if any(s.operator == "==" for s in r.specifier) and canonicalize_name(r.name) in shipped]
    assert shared, "the root list shares exact pins with the production lock"
    assert [name for name in shared if not any(fnmatch(name, pattern) for pattern in ignored)] == []


def test_the_freshness_check_can_fail():
    """It compared files no checkout holds, took "missing" as a pass, and was always green."""
    text = (ROOT / ".github" / "workflows" / "index-freshness.yml").read_text(encoding="utf-8")
    assert "app.ingestion.crawl_gate slo" in text
    assert "exit 0\n" not in text.split("app.ingestion.crawl_gate slo")[0]


def test_blog_nextjs_stays_in_step_with_frontend():
    """#630 bumped App/frontend to next 16.4.1 (fixing GHSA-2464-fhr4-w9xw,
    GHSA-673q-mjm6-r5xr, CVE-2026-94482) while App/blog stayed on 16.3.8."""
    frontend_pkg = json.loads((ROOT / "App" / "frontend" / "package.json").read_text(encoding="utf-8"))
    blog_pkg = json.loads((ROOT / "App" / "blog" / "package.json").read_text(encoding="utf-8"))
    blog_lock = (ROOT / "App" / "blog" / "pnpm-lock.yaml").read_text(encoding="utf-8")
    frontend_next = frontend_pkg["dependencies"]["next"]
    assert blog_pkg["dependencies"]["next"] == frontend_next
    assert f"next@{frontend_next}" in blog_lock


def test_a_next_bump_does_not_hold_the_other_frontend_updates():
    """No Dependabot job covers App/blog, so a next bump for the frontend fails the test above
    until the blog gets the same bump by hand. In the shared group that one failure held eight
    other updates (#814)."""
    from fnmatch import fnmatch

    bun = next(u for u in _load(ROOT / ".github" / "dependabot.yml")["updates"] if u["package-ecosystem"] == "bun")
    assert not any(u.get("directory") == "/App/blog" for u in _load(ROOT / ".github" / "dependabot.yml")["updates"])
    names = ("next", "eslint-config-next", "@next/third-parties", "vitest", "zustand")
    first = {name: next(g for g, group in bun["groups"].items() if any(fnmatch(name, p) for p in group["patterns"])) for name in names}
    assert first == {
        "next": "next",
        "eslint-config-next": "next",
        "@next/third-parties": "next",
        "vitest": "vitest",
        "zustand": "minor-and-patch",
    }
    assert "update-types" not in bun["groups"]["next"], "a major must move next and its lint config together too"


def test_the_blog_lock_holds_every_override_the_manifest_declares():
    """pnpm 11.20 regenerated the lock without the `overrides` block: it no longer reads
    `pnpm.overrides` from package.json, printed one warning, and nanoid resolved from 6.0.1 to 3.3.20."""
    declared = json.loads((ROOT / "App" / "blog" / "package.json").read_text(encoding="utf-8"))["pnpm"]["overrides"]
    lock = _load(ROOT / "App" / "blog" / "pnpm-lock.yaml")
    assert declared and lock["overrides"] == declared



def test_the_declared_python_floor_is_the_oldest_python_a_lock_targets():
    """Dependabot resolves with the lowest Python that ``requires-python`` admits. At >=3.10 its
    /App job ran on 3.10, could not find soupsieve 4 (which needs 3.11.5) for the crawl lock,
    and failed."""
    import tomllib

    from packaging.specifiers import SpecifierSet
    from packaging.version import Version

    declared = SpecifierSet(tomllib.loads((ROOT / "App" / "pyproject.toml").read_text(encoding="utf-8"))["project"]["requires-python"])
    locks = ("App/ml/requirements-crawl.txt", "App/backend/requirements-cranecloud.lock.txt", "App/backend/requirements.lock.txt")
    targets = {
        lock: Version(re.search(r"--python-version (\S+)", (ROOT / lock).read_text(encoding="utf-8")).group(1)) for lock in locks
    }
    for lock, target in targets.items():
        assert declared.contains(target), f"{lock} targets Python {target}, which requires-python excludes"
    floor = next(Version(spec.version) for spec in declared if spec.operator == ">=")
    assert floor == min(targets.values()), f"requires-python starts at {floor}, the oldest lock targets {min(targets.values())}"


def test_dependabot_does_not_propose_what_cannot_install():
    """Two pull requests could never go green. #790 wrote lingua-language-detector 2.2.0, which
    needs Python 3.12, into the lock compiled for 3.11. #798 moved transformers and datasets,
    which each need huggingface-hub 1.31 or newer, without the huggingface-hub the root list pins.
    datasets 5.2.0 also needs pyarrow 24, a major above the pin."""
    from fnmatch import fnmatch

    from packaging.version import Version

    updates = _load(ROOT / ".github" / "dependabot.yml")["updates"]
    backend = next(u for u in updates if u["package-ecosystem"] == "pip" and u.get("directory") == "/App/backend")
    lock = (ROOT / "App" / "backend" / "requirements-cranecloud.lock.txt").read_text(encoding="utf-8")
    lock_python = Version(re.search(r"--python-version (\S+)", lock).group(1))
    held = {"dependency-name": "lingua-language-detector", "versions": [">=2.2"]} in backend.get("ignore", [])
    assert held == (lock_python < Version("3.12")), "the rule lasts exactly as long as the lock targets a Python below 3.12"

    root = next(u for u in updates if u["package-ecosystem"] == "pip" and u.get("directory") == "/App")
    names = ("transformers", "datasets", "huggingface-hub", "sentence-transformers", "pyarrow", "fastapi", "loguru")
    first = {name: next(g for g, group in root["groups"].items() if any(fnmatch(name, p) for p in group["patterns"])) for name in names}
    assert first == {
        "transformers": "hf-cluster",
        "datasets": "hf-cluster",
        "huggingface-hub": "hf-cluster",
        "sentence-transformers": "hf-cluster",
        "pyarrow": "hf-cluster",
        "fastapi": "fastapi-stack",
        "loguru": "minor-and-patch",
    }
    assert "update-types" not in root["groups"]["hf-cluster"], "a huggingface-hub or pyarrow major must be able to move with them"


def test_dependabot_does_not_propose_what_a_policy_test_rejects():
    """Two kinds of pull request could never go green. A Node major for one image (#768, #769)
    fails the test that holds the shipped runtime to `.nvmrc`. A vitest plugin bumped without
    vitest (#771) passes while running a plugin whose peer range is another vitest major."""
    updates = _load(ROOT / ".github" / "dependabot.yml")["updates"]
    for update in updates:
        if update["package-ecosystem"] != "docker":
            continue
        folders = [update["directory"]] if "directory" in update else update["directories"]
        if not any("FROM node:" in f.read_text(encoding="utf-8") for d in folders for f in (ROOT / d.lstrip("/")).glob("Dockerfile*")):
            continue
        assert {"dependency-name": "node", "update-types": ["version-update:semver-major"]} in update.get("ignore", []), folders
    for update in updates:
        if update["package-ecosystem"] != "docker":
            continue
        folders = [update["directory"]] if "directory" in update else update["directories"]
        froms = " ".join(f.read_text(encoding="utf-8") for d in folders for f in (ROOT / d.lstrip("/")).glob("Dockerfile*"))
        ignored = {rule["dependency-name"]: rule.get("update-types") for rule in update.get("ignore", [])}
        if "FROM oven/bun:" in froms:
            # The shipped Bun is `.bun-version`; one image bumped alone fails the runtime test (#805).
            assert "oven/bun" in ignored and ignored["oven/bun"] is None, folders
        if "FROM python:" in froms:
            # The locks are compiled for one Python minor, and CI audits on it (#807).
            # Exactly these two: with a patch added, 3.14.8 to 3.14.9 would stop being proposed.
            assert sorted(ignored.get("python") or []) == ["version-update:semver-major", "version-update:semver-minor"], folders
    bun = next(update for update in updates if update["package-ecosystem"] == "bun")
    groups = list(bun["groups"].items())
    first_for_vitest = next(name for name, group in groups if any(p in ("vitest", "*") for p in group["patterns"]))
    assert first_for_vitest == "vitest" and "@vitest/*" in bun["groups"]["vitest"]["patterns"]
    assert "update-types" not in bun["groups"]["vitest"], "a major must move the pair together too"
