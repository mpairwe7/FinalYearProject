# ADR-0069: A curated procedure is an Agent Skills file that states no figure

## Status

Accepted, 2026-12-04. Amended by ADR-0071: the skill folders are now `App/backend/app/skills/<group>/<name>/`, the loader is `skills/catalog.py`, and a skill's domain is its group folder. The paths below are the ones this decision was made with.

## Context and Problem Statement

The assistant keeps twelve curated procedures in procedural memory. When a question satisfies a procedure's reviewed trigger, the procedure's steps reach the generation prompt as a "Procedure Outline" (`ChatModel._get_procedural_guidance_context`). G245 set the rule for that text: an outline carries procedure, not law, because the answer contract tells the model to cite what it is given.

On the parent commit the procedures were Python literals in `memory/procedural.py`, and the rule was held by one test that looked for five known strings. Four things followed.

- **Seven of the twelve procedures typed a figure.** Nine steps named a threshold, a rate, a deadline, a section number or a form code. Examples:
  - "Explain single annual UGX 2,820,000 threshold across all pooled buildings and 12% individual rental tax"
  - "Check 45-day statutory window under Section 24 TPCA"
  - "Verify UGX 2,000,000 FY2026-27 30-day threshold and compute 5% refund of embedded 18% VAT"

  The outline ends by telling the model to take figures from the retrieved passages, never from the outline. The outline then gave it figures. A rate changes on 1 July. A string in a prompt does not.
- **Two steps disagreed with their own tool.** Each tool was called with its procedure's example arguments on 2026-12-04. `resolve_mda_ntr_payment` does not return "DT-3008" for a payment that is not reflecting. The tool gives that form only for a wrong-head or expired PRN. `resolve_efris_and_account_recovery` does not return "18%".
- **Two procedures named a tool that nothing serves.** The objection procedure listed `check_objection_validity` and the pooled rental procedure told the model to "Execute calculate_rental_pooled tool". The MCP client answers "Unknown tool" to both. The tools that do the work are `objection_requirements` and `calculate_rental_tax`. The PAYE example passed `monthly_salary`, which `calculate_paye` refuses: the argument is `monthly_gross`.
- **Nothing stopped the next one.** A new procedure was a new literal, and no check read it.

The four `ProceduralSkill` entries beside the procedures were stubs. The memory tool listed them and nothing ran them. Two of their descriptions typed a figure ("standard 18% VAT", "FY2026-27").

The request behind this change was a skills layer in the current standard. Agent Skills is that standard: a folder with a `SKILL.md` file, YAML frontmatter with a required `name` and `description`, and Markdown instructions. Anthropic gave the standard to the Agentic AI Foundation, under the Linux Foundation, on 2026-10-22. The specification has no version number and no normative change in 2026. Its guide for agent builders says that built-in skills "can be packaged as static assets within the agent's deployment artifact", which is what an assistant with no filesystem tool needs.

## Considered Options

1. Keep the literals and add a check for figures.
2. Skill folders, with each trigger written inside its skill file.
3. Skill folders, with each trigger kept in code.
4. Skill folders, with the model choosing a skill from a catalog of descriptions. This is the standard's usual activation.

## Decision Outcome

Option 3.

- **One procedure is one folder.** `App/backend/app/memory/skills/<name>/` holds `SKILL.md` and `evals/trigger-queries.json`, and nothing else. `memory/skill_catalog.py` parses the folders at import, and `procedural.py` builds the curated exemplars and the skill listing from what it parsed. The `_template/` folder is the starting point for a new procedure and is never loaded. See [How to add a procedure skill](../runbooks/add-a-procedure-skill.md).
- **The validator holds the standard's rules.** `name` is 1 to 64 characters of `a-z`, `0-9` and hyphens and equals the folder name. `description` is 1 to 1024 characters. `metadata` maps strings to strings. An unknown frontmatter key is refused. The file stays under 500 lines.
- **The validator holds the rules of this assistant as closed lists.** Each says what is allowed, and refuses the rest. They are a reviewer's aid, not a boundary. A skill changes only through a reviewed pull request, and three independent verification rounds each found a spelling that an earlier version of these rules let through. What stands between a skill and a taxpayer is the review, and on the answer side the link guard, the figure lock and the money check.
  - **Characters.** The name, the description, the title, every step and the notes hold only ASCII letters, digits, spaces and `' ( ) + , - . / > ; ? ! & _`. That leaves out the colon, the square and curly brackets, the opening angle bracket, the backslash and every non-ASCII character.
  - **No numeral.** A word in that text may hold a digit only if it is a listed term, today "B2G", or one of the skill's own tool names. "45-day", "UGX500000" and "within45days" are refused. The same holds for the id's slug, the domain and the tool names. The two digits that end the id are its place in the catalog. A threshold, a rate, a deadline, a section number or a form code comes from the tool result or the retrieved passages. The example question is exempt, because it is a taxpayer's own words.
  - **No link, and a dot inside a word only in a listed host.** A document that a skill points at becomes part of the skill's instructions (OWASP Agentic Skills Top 10, AST05). The raw file holds no `//`, `www.`, `mailto:` or link syntax, and neither does the decoded text of what a model reads: the name, the description, the title, the steps, the notes, the example and its tool arguments. The `license` and `compatibility` fields are decoded and never read by a model, so a link hidden in one of them by a YAML escape is not checked. A word with a dot inside it must be on a closed list of hosts, today `portal.ura.go.ug`.
  - **No other file.** A skill folder has no `scripts/`, `references/` or `assets/`, and `SKILL.md` is a regular file, not a link. A study of 31,132 public skills found that skills with scripts were 2.12 times more likely to hold a vulnerability.
  - **No `allowed-tools`, and no metadata key beyond `ura-id`, `ura-domain` and `ura-tools`.** The standard defines `allowed-tools` as tools "pre-approved to run". Here a tool's risk tier decides what runs (ADR-0022), and a skill never approves a tool.
- **The trigger stays in code.** `procedural._CURATED_TRIGGERS` still decides which question gets which procedure, and this change does not edit it. A trigger is a regex over chat text. CodeQL checks a regex only in source (ADR-0057), so a regex in a data file would leave that check.
- **Every skill carries its trigger queries.** `evals/trigger-queries.json` lists questions that must get the procedure and near misses that must not, in the shape the standard's guide uses. The gate runs them on every change.
- **Ten steps change.** Nine are reworded to remove a figure, and each now points at the tool result or the passages. The tenth, in the pooled rental procedure, names the tool that exists. For example, "Explain that one annual threshold applies across all pooled buildings, with the threshold and the rental tax the tool returns".
- **Every skill names a tool that exists.** The objection procedure names `objection_requirements`. The pooled rental procedure names `calculate_rental_tax` and runs it on the pooled gross rent, as the scenario planner already does. The PAYE example passes `monthly_gross`. The gate asks the MCP client for each name, accepts a guided workflow in `workflows/flows/` as well, and calls each tool with its example arguments.
- **The stubs are removed.** The listing shows the twelve procedures. `calc_withholding` and `lookup_rate` had no procedure behind them and are not replaced.

Option 1 fixes the figures and leaves the procedures where only a programmer reads them. Option 2 hides the regexes from CodeQL. Option 4 is refused because G245 measured what a loose match costs. The old rule, any two shared words, put a procedure in 82% of FAQ prompts, and about 19 in 20 of those were the wrong procedure. The reviewed triggers offer a procedure to 3% of FAQ questions. A small generation model choosing from twelve descriptions has no such measurement behind it.

This change deliberately does not do four things.

- It adds no procedure beyond the twelve. A new outline changes answers and needs its own evidence.
- It installs no skill at runtime. Skills ship in the image and change through a pull request.
- It offers no self-generated skill to a prompt. A recorded trajectory stays unreviewed memory (OWASP ASI06).
- It adds no dependency. The reference validator `skills-ref` says it is "intended for demonstration purposes only".

## Consequences

- A person who knows the procedure can read and correct it without reading Python. Adding one still needs a trigger in code, which a reviewer sees.
- For the seven reworded procedures the model no longer reads a figure in its outline, and for two of them the outline now names a tool the model can call. A figure is meant to reach the answer from the tool result, the verified facts or a passage, which are what the figure lock reads. On a turn where none of those carries the figure, the outline no longer supplies one. Whether an unsupported figure is then withheld depends on the figure lock, which enforces on the reasoning tier and under `evaluator_optimizer` and only measures elsewhere.
- The memory tool's `procedural` recall changes with the files: the plan of seven procedures, the tool of two, and the demonstration turn, which no longer carries the typed strings `statutory_deadline` and "18% VAT". Its listing shows twelve procedures in place of four stubs, so a search for "rate" or "take-home" that matched a stub now matches nothing. The example question and its tool arguments still hold amounts, as before: they are a taxpayer's own words, and the rule exempts them.
- The files follow the standard, so another runtime that reads Agent Skills can read them. The triggers do not travel with them.
- The no-numeral rule reads digits, not words. It refuses "45-day" and lets "forty-five days" and "Section XXIV" through, so a figure spelled in letters is the reviewer's to catch. A word list was not added: it would refuse ordinary prose such as "one annual threshold" and still miss the next phrasing. The rule is a reviewer's aid. The controls on a figure in an answer are the figure lock and the money check.
- The closed character list is blunt. A step cannot hold a colon or a quotation mark. The author rewords the step.
- A bad skill file costs its own procedure, not the memory service: the loader logs it and leaves it out, whatever the parser raises. Two files that share an id are both left out. A question that matches a left-out procedure's trigger gets no outline, and a later trigger is not tried for it: no procedure is better than a less specific one. CI is where a bad file fails.

## Confirmation

- `App/tests/agents/test_skill_catalog.py` is the gate:
  - the catalog refuses nothing and holds the twelve procedures
  - every trigger has a skill, and every skill has a trigger
  - each skill's trigger queries get that skill, and its near misses do not
  - no description, step or note carries an injection (`scan_retrieved_text`)
  - each rendered outline is the skill's steps and holds no digit outside a listed term or its own tool name
  - every tool a skill names is served, and its example arguments run
  - the template parses once filled, and is never loaded
  - a wrong name, a number in the name, the id or a tool name, a missing description, an unknown key, one step, a figure, a figure inside a word, a character outside the list, a link, a foreign host, a link inside the tool arguments, a `scripts/` folder, a linked `SKILL.md`, `allowed-tools`, malformed arguments and a duplicate id are each refused
  - the root `.dockerignore` keeps the files in the image
- Which question gets which procedure is the same on both commits. Over the 1,113 distinct FAQ questions, 35 get a procedure on the parent and 35 on this change, each the same one. The 12 example questions and the 72 trigger queries agree too. The triggers were not edited.
- `App/tests/agents/test_procedural_memory_safety.py` passes unchanged.

Sources, read on 2026-12-04. "Direct" means this change's author fetched the page. "Research pass" means a delegated reader opened the page in the same session and quoted it.

| Claim | Source | Source date | Read by |
| --- | --- | --- | --- |
| Frontmatter fields, limits, folder layout, the 500-line guidance | https://agentskills.io/specification | Source file last committed 2026-08-04; no version number | Research pass |
| Built-in skills as static assets; catalog and activation guidance | https://agentskills.io/client-implementation/adding-skills-support | 2026-03-10 | Research pass |
| Trigger queries: about 20, near misses, a train and validation split | https://agentskills.io/skill-creation/optimizing-descriptions | 2026-04-19 | Research pass |
| `skills-ref` is for demonstration only | `skills-ref/README.md` in https://github.com/agentskills/agentskills | 2026-08-03 | Research pass |
| The standard moved to the Agentic AI Foundation | https://www.anthropic.com/news/donating-agent-skills-to-the-agentic-ai-foundation | 2026-10-22; `GOVERNANCE.md` adopted 2026-11-04 | Research pass |
| 26.1% of 31,132 skills hold a vulnerability; 2.12 times with scripts | https://arxiv.org/abs/2601.10338 | 2026-01-15 | Research pass |
| A skill file "is not passive documentation but operational text" | https://arxiv.org/abs/2605.11418 | 2026-05-12 | Research pass |
| OWASP Agentic Skills Top 10, AST05 (incubator project, version 1.0-2026) | https://owasp.org/www-project-agentic-skills-top-10/ | Whitepaper V1, 2026-08-11 | Research pass |
| Curated skills raise the average pass rate by 16.6 points | https://arxiv.org/abs/2602.12670 | v4, 2026-06-14 | Direct |
| `*.md` in `.dockerignore` matches the context root only | https://docs.docker.com/build/concepts/context/ | No date shown | Direct |

Not verified:

- The standard's reference validator, `skills-ref`, has not been run on these folders. `parse_skill` holds the specification's rules, and its refusal tests hold `parse_skill`.
- No runtime other than this one has read these files.
- The mitigations listed under each item of the OWASP Top 10 for Agentic Applications. That document was not opened.
