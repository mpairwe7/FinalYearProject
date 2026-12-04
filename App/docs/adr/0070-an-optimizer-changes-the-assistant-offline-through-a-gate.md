# ADR-0070: An optimizer changes the assistant offline, through a gate and a pull request

## Status

Accepted, 2026-12-04.

## Context and Problem Statement

The assistant has one evaluator-optimizer. `agents/critic.py` checks a draft answer before a taxpayer reads it, behind `evaluator_optimizer`. The flag is off in the registry and on in the Hugging Face Space. The evaluator is deterministic: it recomputes a money answer through the calculators (`verify_money`), holds every figure to the sources (`verify_figure_lock`) and checks the fiscal year. The optimizer is one revision that is told which check failed, followed by a second evaluation. An answer that still fails loses its unverified sentences or goes to an officer.

Two questions were open.

**Does the evaluator do what it claims?** Nobody had measured it. On 2026-12-04, 14 calculation questions, covering every calculator the planner reaches, were each given a wrong answer built from the calculator's own result: the taxpayer's amount restated, then the calculated figure 30% too high or 2% too high.

| Wrong answer | Sources given to `critic.evaluate` | Accepted, of 14 |
| --- | --- | --- |
| Input restated, figure 30% high | none | 14 |
| Input restated, figure 30% high | the calculator's output | 1 |
| Input restated, figure 30% high | one unrelated passage | 0 |
| Input restated, figure 2% high | none | 14 |
| Input restated, figure 2% high | the calculator's output | 2 |
| Input restated, figure 2% high | one unrelated passage | 0 |
| Figure 30% high, input not restated | any | 0 |
| No figure at all | any | 0 |

`verify_money` accepted an answer when any large number in the calculator's result matched any number in the answer. A calculator's result repeats the taxpayer's input (`calculate_vat` returns `net`, `calculate_paye` returns `monthly_gross`). So an answer that restated the input passed, whatever figure followed.

The fault is real and narrow. The figure lock caught the wrong figure on most turns that had a passage, a verified fact or a tool output, and most turns have one. On a turn with none of them the lock does not run, and `verify_money` alone recorded the wrong answer as verified. On every turn, an answer that only restated the taxpayer's amount was recorded as verified.

The three answers that passed beside the calculator's own output are a second, smaller fault. The lock also allows a figure within 0.5% of a twelfth, a sum or a difference of numbers it knows. Three wrong figures landed on one by chance: 156,000 on 1,880,000 / 12, for example. `verify_money` saw none of them, because the restated input had already satisfied it.

**Which other optimizer mechanisms should the assistant adopt?** By November 2026 the published options include a model that judges the draft inside the turn, offline prompt optimizers, memory that rewrites itself from experience, and optimizers for skill files.

## Considered Options

Each mechanism was weighed against three facts about this assistant. Its generation models are small (about 9B parameters). It answers in low-resource languages. It is a regulated service, so a change to what it says needs a record and a reviewer.

| Mechanism | Verdict | Reason |
| --- | --- | --- |
| A deterministic check before any model (`verify_money`, the figure lock) | Keep, and fix the measured fault | The evidence favours it most. A survey of self-correction found that it "works well in tasks that can use reliable external feedback" and that "no prior work demonstrates successful self-correction with feedback from prompted LLMs". |
| One revision that is told which rule failed | Keep, at one revision | Anthropic's guidance: "The best form of feedback is providing clearly defined rules for an output, then explaining which rules failed and why." A second round on a small model has little support: Self-Refine reports that a 13B model "often failed to adhere to the prompts for refinement" even with correct feedback. |
| A model that judges the draft inside the turn | Not adopted | Anthropic calls a model judge "generally not a very robust method" with "heavy latency tradeoffs". Judges favour their own output: one 2026 study found judges "more than 50% more likely" to pass their own output wrongly on an objective rubric. A multilingual study found that judge "stability degrades in low-resource languages". |
| Curated skills | Adopted as files (ADR-0069) | SkillsBench: curated skills raise the average pass rate "from 33.9% to 50.5%". |
| A self-generated skill, or a recorded trajectory, offered to a prompt | Stays excluded | The SkillsBench paper reports that self-generated skills score below no skills at all. The research pass read that finding in the paper's body. The abstract does not state it. Unreviewed memory is also OWASP ASI06. |
| An offline prompt optimizer (GEPA, in DSPy 3.5.0) | Not adopted now | See "When to revisit GEPA". |
| The trigger-query loop for skill descriptions | The evaluation half is adopted | Each skill ships `evals/trigger-queries.json`, and the FAQ corpus is the population check. A person makes the edit. An automated loop needs a model to run each query, and CI calls no hosted model. |
| Memory or context that rewrites itself online (ACE, Dynamic Cheatsheet, ReasoningBank) | Rejected | ACE needs "a reasonably strong Reflector" and its small model was a 671B one. Dynamic Cheatsheet reports that "faulty heuristics that slip into memory can be equally amplified" and that smaller models "benefit ... in limited amounts". An unplanned change to a prompt is also the kind of change that EU AI Act Article 3(23) calls a substantial modification when the system is high-risk. |
| MIPROv2, TextGrad, OPRO | Not adopted | MIPROv2's own documentation asks for "200 examples or more to prevent overfitting". The TextGrad and OPRO repositories have had no push since July 2025 and December 2024. |

## Decision Outcome

1. **A restated input no longer verifies an answer.** `verify_money` verifies an answer only on a figure the calculator derived, and the taxpayer's restated amount is never evidence for one, even when a calculated figure lies within the tolerance of it (take-home on a salary of UGX 340,000 is UGX 339,000). A pass that rested on nothing but the restated amount becomes unverified. No verdict changes otherwise: no answer is newly rejected, and a rejection carries the same detail as before, so the one revision is told exactly what it was told before. The detail of a pass now names the calculated field it matched, which no code reads. A stricter rule was built first: reject such an answer when it states an amount the result does not explain. The independent verifier refuted it. A correct answer can state a figure the result does not hold, such as the annual take-home for a monthly calculation, and the stricter rule sent those answers to a revision and then to an officer. The rule that shipped is the one the evidence supports.
2. **The evaluator is measured in the repository.** `python -m app.agents.eval_critic` builds correct and wrong answers from the calculators' own results and reports what `critic.evaluate` makes of each under three source conditions. `critic_gate()` holds two properties. On a turn with no sources, no answer of the four gated kinds is recorded as verified: a wrong figure, a wrong figure beside the restated input, a figure 2% off, and no figure. And every correct answer is verified with no sources and beside the calculator's output. A fifth kind, another field of the result given as the headline, is reported and not gated, because the check accepts it (G722). The gate calls no model.
3. **An optimizer runs offline.** Its output is a diff to a prompt, a skill, a trigger or a rule. The diff passes a deterministic gate and a person merges the pull request. Nothing rewrites, at runtime, text that reaches a prompt. This is NIST AI RMF MANAGE 4.1 in practice: change management is part of the monitoring plan.
4. **The revision budget stays at one**, and the judge stays deterministic.

### When to revisit GEPA

GEPA is the one optimizer with evidence on a model of this size: on Qwen3-8B the paper reports an aggregate of 54.85 against a base of 45.23. Since DSPy 3.5.0 (2026-11-10), `dspy.GEPA` is no longer experimental. Three conditions would make a trial worth its cost.

- It runs on the GPU stack, like `App/scripts/eval_complex_scenarios.py`, and never in CI.
- It optimizes against `App/evals/complex_scenarios/dev.jsonl` only. The result is accepted only if the held-out set improves under that set's two-run rule.
- The optimized prompt lands as a reviewed, frozen diff in `app/prompts/`.

The known risks are in the sources: most of the rollout budget goes to validation, the paper's merge step degraded Qwen3-8B, and the DSPy 3.4.1 release notes say that results "can differ ... even with the same seed".

## Consequences

- On a turn with no sources, a wrong figure beside a restated amount is now recorded as unverified. Before, it was recorded as verified. The taxpayer still receives the answer: the check cannot tell that figure from a correct one the result does not hold. On a turn with sources nothing changes, because the figure lock decides there.
- The audit record is now true. `numeric_verification` no longer lists as verified an answer that nothing checked.
- Three limits are known and not fixed (G722).
  - A wrong figure on a turn with no sources proceeds, unverified, when the answer restates the input. Closing this needs the check to know which field answers the question.
  - Any derived field verifies an answer. An answer that gives another field of the result as the headline figure passes `verify_money`. The report prints this row and does not gate on it.
  - The figure lock allows a figure within 0.5% of a twelfth, a sum or a difference of numbers it knows. Three of 28 wrong figures matched one by chance beside the calculator's output.
- When the figure lock rejects a figure, the revision is told which figure to remove (`_reflect_llm`, `offending_figures`) and is not given the recomputed one. This is read from `rag/pipeline.py`, not measured.
- The revision's own success is visible in production, not in this gate: `numeric_verification_rejected_total`, `numeric_revision_fixed_total` and `numeric_revision_failed_total`.
- The assistant gains no dependency. DSPy and GEPA are not installed.
- Improving a trigger or a skill stays a manual loop: edit, run the gate, open a pull request.

## Confirmation

- `python -m app.agents.eval_critic` on this change, for the 14 wrong answers that restate the input: with no sources, 0 are recorded as verified and 14 as unverified (before: 14 verified). Beside the calculator's output, 13 are rejected and 1 passes the figure lock by chance, as before. The correct answer is verified 14 of 14 with no sources and beside the calculator's output. The run ends `PASS 14 cases: no gated wrong answer recorded as verified without sources, every correct answer verified`.
- `App/backend/tests/test_eval_critic.py` holds the gate and the exact table, and `App/tests/agents/test_money_check_gate.py` runs the gate from the root suite, where the coverage gate is measured.
- `App/backend/tests/test_evaluator.py`, class `RestatedInputTests`: a wrong figure beside the restated input is unverified, a correct one still verifies, the restated input is not evidence for a figure close to it, a correct answer for another period is not rejected, and an answer the old check rejected is rejected exactly as before.
- An independent differential run compared the parent and this change over 31,650 question and answer pairs across nine calculators. Its first round found the stricter rule rejecting correct answers, which is why that rule was dropped. Its second round found the revision note differing for 473 of 485 answers that both versions reject, because a rejection's detail had been narrowed to derived figures. That narrowing was removed: all 485 notes are now the same as before.
- Two rows are reported and not gated. A correct answer beside one unrelated passage is rejected 14 of 14, because the figure lock is strict there by design (G354). An answer that gives another derived field as the headline is accepted 12 of 12 with no sources and beside the calculator's output (G722).
- In production, the revision's own success is counted by `numeric_revision_fixed_total` and `numeric_revision_failed_total`.

Sources, read on 2026-12-04. "Direct" means this change's author fetched the page. "Research pass" means a delegated reader opened the page in the same session and quoted it.

| Claim | Source | Source date | Read by |
| --- | --- | --- | --- |
| When the evaluator-optimizer pattern fits | https://www.anthropic.com/engineering/building-effective-agents | 2024-12-19 | Research pass |
| Rules as feedback; a model judge is not robust | https://claude.com/blog/building-agents-with-the-claude-agent-sdk | 2025-09-29 | Research pass |
| Agents "reliably skew positive when grading their own work" | https://www.anthropic.com/engineering/harness-design-long-running-apps | 2026-03-24 | Research pass |
| Self-correction needs reliable external feedback | https://arxiv.org/abs/2406.01297 | TACL 2024; v3, 2024-12-03 | Direct |
| Self-correction without external feedback can degrade answers | https://arxiv.org/abs/2305.11738 and https://arxiv.org/abs/2310.01798 | ICLR 2024 | Research pass |
| Self-Refine on a 13B model | https://arxiv.org/abs/2303.17651 | v2, May 2023 | Research pass |
| Self-preference on objective rubrics | https://arxiv.org/abs/2604.06996 | v3, August 2026 | Research pass |
| Judges in low-resource languages | https://arxiv.org/abs/2610.31172 | 2026-10-22 | Research pass |
| SkillsBench, curated skills | https://arxiv.org/abs/2602.12670 | v4, 2026-06-14 | Direct |
| GEPA results and caveats | https://arxiv.org/abs/2507.19457 | v2, February 2026 | Research pass |
| `dspy.GEPA` is no longer experimental | https://github.com/stanfordnlp/dspy/releases/tag/3.5.0 | 2026-11-10 | Direct |
| MIPROv2 needs 200 examples or more | https://arxiv.org/abs/2406.11695 and the DSPy documentation | EMNLP 2024 | Research pass |
| ACE | https://arxiv.org/abs/2510.04618 | v3, March 2026 | Research pass |
| Dynamic Cheatsheet | https://arxiv.org/abs/2504.07952 | April 2025 | Research pass |
| Substantial modification | https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-3 and https://ai-act-service-desk.ec.europa.eu/en/ai-act/article-43 | Regulation (EU) 2024/1689 | Research pass |
| MANAGE 4.1, change management | https://nvlpubs.nist.gov/nistpubs/ai/NIST.AI.100-1.pdf | January 2023 | Research pass |

Not verified:

- The text of ISO/IEC 42001 on change control. The publisher's pages returned HTTP 403.
- Whether this assistant is a high-risk system under the EU AI Act. This record does not assess it.
- The skill optimizers published in 2026 (arXiv 2605.23904, 2610.35434, 2611.31794). Only their abstracts were read, on frontier models, so they did not inform the decision.
- Any gain from prompt optimization in the assistant's own languages. No peer-reviewed result was found.
