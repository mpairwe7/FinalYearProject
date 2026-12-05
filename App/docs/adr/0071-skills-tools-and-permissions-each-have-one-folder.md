# ADR-0071: Skills, tools and permissions each have one folder, and a gate keeps them in step

## Status

Accepted, 2026-12-04. Amends ADR-0069: the skill folders move, and a skill's domain is its group folder.

## Context and Problem Statement

The request was a standard layout for the assistant's agent assets: one folder for skills with sub-skills, one for tools, one for permissions, each isolated and each wired into the project.

Three things were true on the parent commit.

- **The skills sat inside `memory/`.** ADR-0069 made each curated procedure an Agent Skills folder under `App/backend/app/memory/skills/`, flat, with its domain typed into each file's metadata.
- **The tools were already in one place.** `App/backend/app/tools/` holds the tool modules and `App/backend/app/mcp/servers/` the servers. The MCP client serves 79 tools in 19 namespaces.
- **The permissions had no single view.** Each tool declares its own permissions on its `ToolSchema` (`risk`, `read_only`, `requires_confirmation`, `allowed_roles`, `required_scopes`), and `mcp/policy.authorize_tool_call` enforces them. That design is sound, and OWASP asks for exactly it. But the declarations are spread over the tool modules. A lowered risk tier is one line inside a tool's diff, and no file shows the whole surface: 57 tools at low risk, 16 at medium, 5 at high and 1 at critical.

The standards were read before the layout was chosen, because "standard structure" is easy to assert. No standard prescribes a repository-level `skills/`, `tools/` or `permissions/` folder.

- Agent Skills defines the inside of a skill folder. Its guide for agent builders says the specification "does not mandate where skill directories live". Category folders and sub-skills are open proposals, not part of the format.
- The Model Context Protocol, revision 2026-07-28, defines what a tool declares, and says a client must treat annotations as untrusted unless the server is trusted.
- AGENTS.md says nothing about these folders.
- The OWASP Top 10 for Agentic Applications asks, under ASI02, for "per-tool least-privilege profiles" expressed as "policy stanzas attached to each tool, rather than relying on ad-hoc conventions". The OWASP Agentic Skills Top 10, an incubator project, asks under AST03 that skills "declare a permission manifest".
- Vendor practice puts a `skills/` folder beside the agent: Google ADK calls that "the recommended way", and a Claude Code plugin holds `skills/<name>/SKILL.md` at its root.

## Considered Options

1. Add `skills/`, `tools/` and `permissions/` folders that point at the code with a README each.
2. Move the tools into a folder per namespace as well.
3. Make a permissions file the source of truth, and have each tool read its permissions from it.
4. Move the skills to a top-level package grouped by domain, leave the tools where they are, add a permissions folder that records what each tool declares, and hold all three with one gate.

## Decision Outcome

Option 4.

- **`app/skills/` is a top-level package.** `skills/catalog.py` is the loader that was `memory/skill_catalog.py`. Each procedure is `skills/<group>/<name>/`, with the same two files as before. `memory/procedural.py` imports the catalog and nothing in `skills/` imports the rest of the application.
- **A group folder is a domain.** The five groups are `domestic-tax`, `compliance`, `onboarding`, `mda-ntr` and `customs`. A group name holds no digit. A skill's domain is its group's name, so the `ura-domain` line is gone from every file and the loader refuses it. The group is this repository's convention for sub-skills. The skill folder itself still meets the specification: its name equals its folder.
- **`app/tools/` and `app/mcp/servers/` stay.** They are already one folder each for the tools and the servers.
- **`app/permissions/` holds the record.**
  - `tools.yaml` lists what each served tool declares. A `defaults` block holds the common case, and each tool lists only what differs. `python -m app.permissions --write` regenerates it.
  - `skills.yaml` holds the ceiling for a skill: it may name a guided workflow, or a tool that is low risk and read-only.
  - The declaration on the tool is still what runs. The record is what a reviewer reads. Nothing at runtime reads `permissions/`: the command and the gate do.
  - The record lists the 79 tools served outside production. Production registers 56 of them, because the simulator connectors load only outside it, so the command refuses to run with `APP_ENV=production`.
- **One gate keeps them in step.** `App/tests/agents/test_agent_assets_in_sync.py` fails when the record and the live registry differ in either direction, when a skill names a tool above the ceiling, or when `skills/` or `tools/` imports another of the three folders. Only the permissions command imports both the skills and the tool registry. `python -m app.permissions --check` runs the same comparison from a shell.

Option 1 is what ADR-0064 removed: folders that held a README and no code. Option 2 moves 79 tools and every import of them for a tidier tree and no change in behaviour. ADR-0067 moved modules in phases with a codemod because such moves break things. Option 3 takes the permission off the tool, which is where OWASP ASI02 says to attach it and where `authorize_tool_call` reads it. It would also let a tool exist with no permission until someone edits a second file.

## Consequences

- A change to any tool's risk tier, roles, scopes, confirmation or read-only flag now shows twice in a pull request: in the tool, and as one line in `permissions/tools.yaml`. A reviewer who reads only that file sees every permission change.
- A new tool fails CI until it is recorded. The command that records it is in the failure message.
- A skill cannot name a tool that writes, or one above low risk, without a change to `skills.yaml` that a reviewer sees.
- The record can go stale only between a tool edit and the next CI run. It is not read at runtime, so a stale record changes no behaviour.
- The group folder is not part of the Agent Skills format. A client that scans one level deep would not find these skills. This runtime is the only reader today.
- Nothing at runtime changes: the same twelve procedures, the same outlines, the same tool listing and the same authorization decisions.

## Confirmation

- `App/tests/agents/test_agent_assets_in_sync.py` is the gate:
  - the record equals the served tools as they declare themselves, in both directions, checked in a fresh process
  - the file is in its canonical form, and its defaults are what a tool declares when it says nothing
  - the record holds every permission field the runtime reads, `idempotent` among them, and the ceiling file is read strictly: a quoted `true` or `false`, or an unknown key, fails
  - every tool a skill names is a guided workflow or recorded at or under the ceiling
  - no module under `skills/` imports the rest of the application, `permissions/manifest.py` imports nothing from it, and no module under `tools/` imports `skills` or `permissions`
- The gate bites. With `payment_generate_prn` recorded at low risk, the check exits 1 and prints `payment_generate_prn: risk low -> medium`. A fake skill that names that tool is reported under the real ceiling. A planted import in each folder fails its test.
- Nothing at runtime changed. On the parent and on this change, `ProceduralMemory()` holds the same twelve exemplars with identical `to_dict()` output, and `find_exemplar` and `retrieve_exemplars` return the same results for all 1,120 FAQ rows.
- `App/tests/agents/test_skill_catalog.py` and `App/tests/agents/test_autonomy_gate_contract.py` pass on the moved files.

Sources, read on 2026-12-04 by a delegated reader in the same session, from each project's own repository or site.

| Claim | Source | Source date |
| --- | --- | --- |
| A skill is a folder with `SKILL.md`, and its name equals the folder | `docs/specification.mdx` in https://github.com/agentskills/agentskills | 2026-08-04 |
| The specification does not mandate where skill folders live; scan depth of 4 to 6 levels | `docs/client-implementation/adding-skills-support.mdx`, same repository | 2026-03-10 |
| Namespace folders, recursive discovery and skill bundles are open proposals | Issues 59, 115 and 28, and pull request 521, same repository | 2026-01 to 2026-08 |
| The current MCP revision is 2026-07-28; annotations are untrusted unless the server is trusted | https://modelcontextprotocol.io/specification/2026-07-28/server/tools | 2026-07-28 |
| ASI02 and ASI03 | OWASP Top 10 for Agentic Applications, version 2026, on https://genai.owasp.org/ | December 2025 |
| AST03, a permission manifest for skills | https://owasp.org/www-project-agentic-skills-top-10/ | Incubator project; the AST03 page is dated March 2026 |
| A `skills/` folder beside the agent | https://adk.dev/skills and https://code.claude.com/docs/en/plugins/manifest-reference | Undated living documents |
| AGENTS.md prescribes no such folders | https://github.com/agentsmd/agents.md | 2026-09-10 |

Not verified: Cedar and Open Policy Agent were read as alternatives for the record's format and were not tried. The OpenAI Agents SDK's layout was not checked.
