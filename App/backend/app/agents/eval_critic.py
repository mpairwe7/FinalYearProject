"""Critic eval: measure what the money check makes of a wrong figure.

The unit tests in ``test_evaluator.py`` pin single cases. This harness
asks the question across every calculator the planner reaches: given
the calculator's own result, which answers does :func:`critic.evaluate`
accept as verified, accept unverified, or reject?

The answers are built from the result itself, so the harness needs no
model and no network. The recomputation goes through the MCP client
exactly as ``ChatModel._recompute_for_verification`` does; this module
must not import ``rag.pipeline`` (only transports do).

It holds the fix for G721: a calculator result echoes the taxpayer's
input, and an answer that restated the input was recorded as verified
whatever figure followed it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..tax.calculator_router import plan_calculation
from . import critic

#: (question, the result field an answer to it states).  Each question
#: must plan a calculation with nothing missing; the run raises if one
#: stops doing so.  The first six are the plannable ``GOLDEN_SET`` cases.
CASES: list[tuple[str, str]] = [
    ("How much VAT on UGX 50,000?", "vat"),
    ("Calculate PAYE for 500k", "paye"),
    ("How much corporation tax on 500M?", "tax"),
    ("work out the withholding on 2 million for services", "withholding_tax"),
    ("VAT on 500000", "vat"),
    ("what will I owe on 5m rental income", "tax"),
    ("Calculate capital gains tax if I sold land for 50 million and bought it for 30 million", "tax"),
    ("Calculate import duty on goods with a CIF value of UGX 10,000,000", "duty"),
    ("Calculate excise duty on a mobile money withdrawal of UGX 1,000,000", "excise_duty"),
    ("Do I need to register for VAT with turnover of UGX 200,000,000?", "threshold"),
    ("Calculate my take-home pay on a salary of UGX 2,000,000", "net_take_home"),
    ("How much VAT is included in a VAT-inclusive price of UGX 1,180,000?", "vat"),
    ("Calculate rental tax for a company with UGX 60,000,000 rent", "tax"),
    ("Calculate PAYE on an annual salary of UGX 24,000,000", "paye"),
]

#: Answer kinds that state a wrong figure, or none: none may be recorded as verified.
WRONG_KINDS = ("wrong", "wrong_restating_input", "wrong_by_two_percent", "no_figure")
#: Reported, never gated: the check accepts another derived field by design (G722).
REPORT_ONLY_KINDS = ("another_field_as_the_answer",)
KINDS = ("correct", *WRONG_KINDS, *REPORT_ONLY_KINDS)

#: A passage about something else.  The figure lock is strict here by design (G354).
UNRELATED_PASSAGE = (
    "A Taxpayer Identification Number is issued free of charge after online "
    "registration on the URA portal."
)
CONDITIONS = ("none", "calculator_output", "unrelated_passage")
OUTCOMES = ("accepted", "accepted_unverified", "rejected")


def _recompute(tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
    from ..mcp import get_client

    payload = getattr(get_client().call_tool(tool, arguments, user_role="public"), "result", None)
    return payload if isinstance(payload, dict) else {"ok": False}


def _answers(query: str, headline_field: str) -> tuple[dict[str, str], dict[str, Any]]:
    """Each answer kind for *query*, built from its calculator's result."""
    plan = plan_calculation(query)
    if plan is None or plan.missing:
        raise ValueError(f"{query!r} no longer plans a complete calculation")
    result = _recompute(plan.tool, dict(plan.params))
    headline = result.get(headline_field)
    if not isinstance(headline, (int, float)) or headline < critic.MIN_VERIFIABLE_AMOUNT:
        raise ValueError(f"{query!r}: {plan.tool} returned no {headline_field} to state")
    supplied = {float(v) for v in plan.params.values()
                if isinstance(v, (int, float)) and not isinstance(v, bool)}
    given = max(supplied)
    answers = {
        "correct": f"On UGX {given:,.0f} the amount is UGX {headline:,.0f}.",
        "wrong": f"The amount is UGX {headline * 1.30:,.0f}.",
        "wrong_restating_input": f"On UGX {given:,.0f} the amount is UGX {headline * 1.30:,.0f}.",
        "wrong_by_two_percent": f"On UGX {given:,.0f} the amount is UGX {headline * 1.02:,.0f}.",
        "no_figure": "The amount depends on the rate that applies to you.",
    }
    other = next((value for key, value in critic._numeric_fields(result)
                  if key != headline_field and value not in supplied and value != headline), None)
    if other is not None:
        answers["another_field_as_the_answer"] = f"On UGX {given:,.0f} the amount is UGX {other:,.0f}."
    return answers, result


def _outcome(verdict: critic.Verdict) -> str:
    if not verdict.accepted:
        return "rejected"
    if "numerically_consistent" in verdict.unverified:
        return "accepted_unverified"
    return "accepted"


@dataclass(frozen=True)
class CriticReport:
    cases: int
    #: kind -> condition -> outcome -> count
    table: dict[str, dict[str, dict[str, int]]]

    def render(self) -> str:
        lines = [
            f"critic eval over {self.cases} calculation questions",
            "| answer | sources | accepted | accepted unverified | rejected |",
            "| --- | --- | --- | --- | --- |",
        ]
        for kind in KINDS:
            for condition in CONDITIONS:
                row = self.table[kind][condition]
                lines.append(
                    f"| {kind} | {condition} | {row['accepted']} | "
                    f"{row['accepted_unverified']} | {row['rejected']} |"
                )
        return "\n".join(lines)


def run_critic_eval(cases: list[tuple[str, str]] | None = None) -> CriticReport:
    cases = CASES if cases is None else cases
    table = {kind: {condition: dict.fromkeys(OUTCOMES, 0) for condition in CONDITIONS}
             for kind in KINDS}
    for query, headline_field in cases:
        answers, result = _answers(query, headline_field)
        sources: dict[str, dict[str, Any]] = {
            "none": {},
            "calculator_output": {"tool_outputs": [result]},
            "unrelated_passage": {"passages": [UNRELATED_PASSAGE]},
        }
        for kind, answer in answers.items():
            for condition, extra in sources.items():
                verdict = critic.evaluate(query, answer, call_tool=_recompute, **extra)
                table[kind][condition][_outcome(verdict)] += 1
    return CriticReport(cases=len(cases), table=table)


def critic_gate(report: CriticReport | None = None) -> tuple[bool, str]:
    """No answer of the gated wrong kinds is recorded as verified with no sources, and every correct one is.

    The gated kinds are :data:`WRONG_KINDS`. :data:`REPORT_ONLY_KINDS` is not gated:
    the check accepts another field of the result as the headline figure (G722).

    With no sources the money check stands alone, so that row is its own
    measure. Beside a source the figure lock also speaks, and its rows are
    reported: it rejects most wrong figures and passes a few by chance (G722).
    """
    report = report or run_critic_eval()
    failures = [
        f"{kind} under none: {report.table[kind]['none']['accepted']} recorded as verified"
        for kind in WRONG_KINDS
        if report.table[kind]["none"]["accepted"]
    ]
    failures += [
        f"correct under {condition}: {report.cases - report.table['correct'][condition]['accepted']} not verified"
        for condition in ("none", "calculator_output")
        if report.table["correct"][condition]["accepted"] != report.cases
    ]
    if failures:
        return False, "; ".join(failures)
    return True, (
        f"{report.cases} cases: no gated wrong answer recorded as verified without sources, "
        "every correct answer verified"
    )


def main() -> int:  # pragma: no cover - CLI
    report = run_critic_eval()
    print(report.render())
    ok, why = critic_gate(report)
    print(("PASS " if ok else "FAIL ") + why)
    return 0 if ok else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
