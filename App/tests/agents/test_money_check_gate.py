"""The money check, from the root suite as well as the backend one (G721, ADR-0070).

``App/tests/AGENTS.md``: the coverage gate is measured from this tree, so new
backend behaviour wants a case here beside its unit tests in
``App/backend/tests/test_evaluator.py`` and ``test_eval_critic.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT / "App" / "backend"))

from app.agents import eval_critic  # noqa: E402
from app.agents.critic import evaluate, verify_money  # noqa: E402


def test_the_gate_holds_over_every_calculator_the_planner_reaches() -> None:
    ok, why = eval_critic.critic_gate()
    assert ok, why


def test_a_restated_amount_is_not_evidence_for_a_wrong_figure() -> None:
    query, wrong = "Calculate PAYE for 340,000", "On UGX 340,000 the PAYE is UGX 45,000."
    verdict, detail = verify_money(query, wrong, eval_critic._recompute)
    assert verdict is None, detail
    turn = evaluate(query, wrong, call_tool=eval_critic._recompute)
    assert turn.accepted
    assert "numerically_consistent" in turn.unverified


def test_a_correct_figure_beside_the_restated_amount_still_verifies() -> None:
    verdict, detail = verify_money(
        "Calculate PAYE for 340,000", "On UGX 340,000 you take home UGX 339,000.", eval_critic._recompute
    )
    assert verdict is True
    assert detail["matched_field"] == "net_take_home"
