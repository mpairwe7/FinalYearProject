"""The critic eval: no wrong figure recorded as verified, every correct one verified (G721).

The exact table is pinned so a change in what the check accepts shows as
a diff, including the report-only rows the gate does not hold.
"""

from __future__ import annotations

import pytest
from app.agents import eval_critic

N = len(eval_critic.CASES)

# (answer kind, sources, accepted, accepted unverified, rejected)
EXPECTED_ROWS = [
    ("correct", "none", N, 0, 0),
    ("correct", "calculator_output", N, 0, 0),
    # The figure lock is strict beside an unrelated passage by design (G354).
    ("correct", "unrelated_passage", 0, 0, N),
    *[("wrong", condition, 0, 0, N) for condition in eval_critic.CONDITIONS],
    # A restated input proves nothing: unverified, where it used to be verified (G721).
    ("wrong_restating_input", "none", 0, N, 0),
    # Beside a source the figure lock decides. It passes three of 28 wrong figures by
    # chance, through its twelfth, sum and difference expansion (G722).
    ("wrong_restating_input", "calculator_output", 1, 0, N - 1),
    ("wrong_restating_input", "unrelated_passage", 0, 0, N),
    ("wrong_by_two_percent", "none", 0, N, 0),
    ("wrong_by_two_percent", "calculator_output", 2, 0, N - 2),
    ("wrong_by_two_percent", "unrelated_passage", 0, 0, N),
    *[("no_figure", condition, 0, 0, N) for condition in eval_critic.CONDITIONS],
    # Any derived field verifies an answer: open gap G722. Two cases have no second field.
    ("another_field_as_the_answer", "none", N - 2, 0, 0),
    ("another_field_as_the_answer", "calculator_output", N - 2, 0, 0),
    ("another_field_as_the_answer", "unrelated_passage", 0, 0, N - 2),
]


@pytest.fixture(scope="module")
def report() -> eval_critic.CriticReport:
    return eval_critic.run_critic_eval()


def test_the_gate_passes(report: eval_critic.CriticReport) -> None:
    ok, why = eval_critic.critic_gate(report)
    assert ok, why


def test_the_table_is_exact(report: eval_critic.CriticReport) -> None:
    rows = [
        (kind, condition, *(report.table[kind][condition][o] for o in eval_critic.OUTCOMES))
        for kind in eval_critic.KINDS
        for condition in eval_critic.CONDITIONS
    ]
    assert rows == EXPECTED_ROWS


def test_the_cases_cover_every_calculator_the_planner_reaches() -> None:
    from app.tax.calculator_router import plan_calculation

    tools = {plan_calculation(query).tool for query, _field in eval_critic.CASES}
    assert tools == {
        "calculate_vat", "calculate_paye", "calculate_corporation_tax", "calculate_withholding",
        "calculate_rental_tax", "calculate_capital_gains", "calculate_customs_duty",
        "calculate_excise_duty", "check_vat_registration",
    }
    assert N >= 12


def test_a_case_that_stops_planning_fails_the_run() -> None:
    with pytest.raises(ValueError, match="no longer plans"):
        eval_critic.run_critic_eval([("What is a TIN?", "tax")])


def test_the_gate_names_a_wrong_answer_recorded_as_verified(report: eval_critic.CriticReport) -> None:
    table = {kind: {c: dict(row) for c, row in by_c.items()} for kind, by_c in report.table.items()}
    table["wrong_restating_input"]["none"] = {"accepted": N, "accepted_unverified": 0, "rejected": 0}
    ok, why = eval_critic.critic_gate(eval_critic.CriticReport(cases=N, table=table))
    assert not ok
    assert f"wrong_restating_input under none: {N} recorded as verified" in why


def test_the_gate_wants_a_correct_answer_verified_not_merely_accepted(report: eval_critic.CriticReport) -> None:
    table = {kind: {c: dict(row) for c, row in by_c.items()} for kind, by_c in report.table.items()}
    table["correct"]["calculator_output"] = {"accepted": 0, "accepted_unverified": N, "rejected": 0}
    ok, why = eval_critic.critic_gate(eval_critic.CriticReport(cases=N, table=table))
    assert not ok
    assert f"correct under calculator_output: {N} not verified" in why
