# Runbook: add or change a curated procedure

Use this guide to add a curated procedure to procedural memory, or to change one.
A curated procedure is the operating sequence the assistant puts into the
generation prompt when a question satisfies its trigger (ADR-0069).

Each procedure is an Agent Skills folder under `App/backend/app/skills/<group>/`.
The group folder is the procedure's domain: `domestic-tax`, `compliance`,
`onboarding`, `mda-ntr` or `customs` (ADR-0071). `app/skills/catalog.py` reads the
folders when the service starts.
`procedural._CURATED_TRIGGERS` decides which question gets which procedure.

## Before you start

- A new procedure changes answers. Bring the evidence that it helps: the
  questions it should serve and what the answer lacks without it.
- The procedure holds no numeral and no link. A threshold, rate, deadline,
  section number or form code comes from a tool result or a retrieved passage.
  The validator refuses a digit in the name, the description, the title, a step
  or the notes, unless the word is a listed term ("B2G") or one of the skill's
  own tool names (G720). A figure spelled in letters is yours to keep out.
- Those texts hold only ASCII letters, digits, spaces and `' ( ) + , - . / > ; ? ! & _`.
  Reword a step that needs a colon or a quotation mark. A word with a dot
  inside it must be a listed host (`HOSTS` in the catalog module, today
  `portal.ura.go.ug`).
- A skill never approves a tool. The tool's own risk tier does (ADR-0022), so the
  validator refuses `allowed-tools`.

## Add a procedure

1. Pick the group folder for the procedure's domain. A new group needs a reason: its
   name follows the skill-name rule, holds no digit, and with `-` as `_` becomes
   the domain of every procedure in it. Copy the template into the group. The folder
   name is the skill's `name`: lowercase letters, digits and single hyphens, unique
   across groups.

   ```bash
   cp -r App/backend/app/skills/_template App/backend/app/skills/<group>/<name>
   ```

2. Fill `SKILL.md`. Replace every `<...>` placeholder.
   - `name` equals the folder name.
   - `description` says what the procedure does and when to use it, in at most
     1024 characters.
   - `metadata.ura-id` is `ex-<slug>-NN`. Use the next free `NN`; it orders the catalog.
   - Each name in `metadata.ura-tools` is a snake_case identifier. There is no
     `ura-domain`: the group folder is the domain, and the validator refuses the key.
     Name a tool that the MCP client serves, or a guided workflow in
     `App/backend/app/workflows/flows/`. The gate refuses any other name, and it
     calls the first tool with the example's arguments. A tool must also be at or
     under the ceiling in `App/backend/app/permissions/skills.yaml`: risk `low` and
     read-only, as `permissions/tools.yaml` records it. The ceiling is not an approval:
     the tool's own risk tier still decides each call (ADR-0022, ADR-0071).
   - `## Steps` is a numbered list, one step per line, two to twelve steps.
   - `## Example` holds one taxpayer question, then an optional fenced `json`
     block of tool arguments. The example may state figures.
   - `## Notes` is optional prose that the memory tool returns with the procedure.
     Delete the section if you do not use it.

3. Add the trigger to `_CURATED_TRIGGERS` in `App/backend/app/memory/procedural.py`,
   keyed by the `ura-id`. Put a more specific trigger before a broader one. Each
   regex follows the rule in `App/backend/AGENTS.md` (ADR-0057). Keep the regexes
   in Python, where CodeQL reads them.

4. Write `evals/trigger-queries.json`: at least three questions that must get the
   procedure (`"should_trigger": true`) and three near misses on the same topic
   that must not (`"should_trigger": false`). "What is PAYE?" is a near miss for
   `calculate-paye`.

5. Update the list of twelve names in `test_skill_catalog.py`, and update the
   procedure count in `App/docs/RAG_ARCHITECTURE.md`.

6. Run the gate and the procedural memory tests:

   ```bash
   PYTHONPATH=App/backend python -m pytest App/tests/agents/test_skill_catalog.py \
     App/tests/agents/test_procedural_memory_safety.py \
     App/tests/agents/test_agent_assets_in_sync.py -q
   ```

## Change a procedure

Edit its `SKILL.md`, then run step 6. A change to its trigger also needs new
trigger queries. `test_procedural_memory_safety.py` holds the share of FAQ questions
that get any procedure at or under 6%.

## When the service refuses a file

A refused folder is left out and logged at error level as
`curated procedure refused: <folder>: <rule>`. The other procedures still load.
`test_skill_catalog.py` fails in CI on the same file, so a refusal in production
means the image differs from the reviewed tree. Check that the image contains
`app/skills/`. A `**/*.md` line in the root `.dockerignore` would drop it,
which `test_the_image_keeps_the_skill_files` checks.
