"""Evaluator-optimizer: deterministic verification of money answers.

The behaviour worth pinning is the distinction the previous
single-pass reflection could not make — between an answer that was
*checked and passed*, one that was *checked and failed*, and one that
*could not be checked at all*. Collapsing the third into the first is
how a wrong figure reaches a taxpayer looking verified.
"""

from __future__ import annotations

import unittest

from app.agents.critic import (
    MIN_VERIFIABLE_AMOUNT,
    RevisionBudget,
    Verdict,
    evaluate,
    verify_money,
    verify_rate_currency,
)


class _Recorder:
    """Stands in for the MCP client, and records what it was asked."""

    def __init__(self, result: object) -> None:
        self.result = result
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, tool: str, args: dict) -> object:
        self.calls.append((tool, args))
        return self.result


class VerdictTests(unittest.TestCase):
    def test_all_checks_passing_is_accepted(self) -> None:
        self.assertTrue(Verdict().accepted)

    def test_any_failure_rejects(self) -> None:
        for field in (
            "grounded",
            "numerically_consistent",
            "cites_effective_year",
            "tone_appropriate",
            "actionable",
        ):
            self.assertFalse(Verdict(**{field: False}).accepted, field)

    def test_failures_are_reported_numeric_first(self) -> None:
        verdict = Verdict(numerically_consistent=False, tone_appropriate=False)
        self.assertEqual(verdict.failures()[0], "numerically_consistent")


class RevisionBudgetTests(unittest.TestCase):
    def test_money_answer_may_be_revised(self) -> None:
        allowed, _why = RevisionBudget().may_revise(
            carries_money=True, escalation_bound=False
        )
        self.assertTrue(allowed)

    def test_escalation_bound_answer_may_be_revised(self) -> None:
        allowed, _why = RevisionBudget().may_revise(
            carries_money=False, escalation_bound=True
        )
        self.assertTrue(allowed)

    def test_ordinary_answer_is_not_worth_a_second_generation(self) -> None:
        allowed, why = RevisionBudget().may_revise(
            carries_money=False, escalation_bound=False
        )
        self.assertFalse(allowed)
        self.assertIn("money", why)

    def test_budget_is_spent_after_one_revision(self) -> None:
        budget = RevisionBudget()
        budget.spend()
        allowed, why = budget.may_revise(carries_money=True, escalation_bound=True)
        self.assertFalse(allowed)
        self.assertIn("budget spent", why)

    def test_the_loop_cannot_run_away(self) -> None:
        """The property that makes this safe to enable at all."""
        budget = RevisionBudget()
        spent = 0
        for _ in range(50):
            allowed, _why = budget.may_revise(carries_money=True, escalation_bound=True)
            if not allowed:
                break
            budget.spend()
            spent += 1
        self.assertEqual(spent, 1)

    def test_ceiling_is_configurable(self) -> None:
        budget = RevisionBudget(max_revisions=3)
        for _ in range(3):
            allowed, _ = budget.may_revise(carries_money=True, escalation_bound=False)
            self.assertTrue(allowed)
            budget.spend()
        allowed, _ = budget.may_revise(carries_money=True, escalation_bound=False)
        self.assertFalse(allowed)


class VerifyMoneyTests(unittest.TestCase):
    QUERY = "How much VAT on UGX 500,000?"

    def test_matching_figure_passes(self) -> None:
        tool = _Recorder({"ok": True, "vat_amount": 90000.0, "total": 590000.0})
        verdict, detail = verify_money(
            self.QUERY, "The VAT is UGX 90,000 on that amount. [1]", tool
        )
        self.assertTrue(verdict)
        self.assertEqual(detail["matched_value"], 90000.0)

    def test_any_field_of_the_result_may_be_the_one_quoted(self) -> None:
        """An answer may quote the total rather than the tax component."""
        tool = _Recorder({"ok": True, "vat_amount": 90000.0, "total": 590000.0})
        verdict, detail = verify_money(self.QUERY, "That comes to UGX 590,000. [1]", tool)
        self.assertTrue(verdict)
        self.assertEqual(detail["matched_value"], 590000.0)

    def test_citation_markers_are_not_read_as_figures(self) -> None:
        """``[1]`` parses as the amount 1 unless it is stripped first.

        Left in, an answer stating no figure at all looks like one
        stating several, and the reviser is told the wrong thing: that
        its number disagreed rather than that it never gave one.
        """
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict, detail = verify_money(
            self.QUERY, "VAT applies at the standard rate. [1][2]", tool
        )
        self.assertFalse(verdict)
        self.assertIn("no figure", detail["reason"])

    def test_wrong_figure_is_rejected(self) -> None:
        """The failure this whole phase exists to catch."""
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict, detail = verify_money(self.QUERY, "The VAT is UGX 75,000. [1]", tool)
        self.assertFalse(verdict)
        self.assertIn("no stated figure matches", detail["reason"])

    def test_rounding_in_prose_is_accepted(self) -> None:
        tool = _Recorder({"ok": True, "vat_amount": 90000.40})
        verdict, _detail = verify_money(self.QUERY, "About UGX 90,000. [1]", tool)
        self.assertTrue(verdict)

    def test_a_one_percent_error_is_still_caught(self) -> None:
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict, _detail = verify_money(self.QUERY, "UGX 95,000. [1]", tool)
        self.assertFalse(verdict)

    def test_answer_with_no_figure_is_rejected(self) -> None:
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict, detail = verify_money(self.QUERY, "VAT applies at the standard rate. [1]", tool)
        self.assertFalse(verdict)
        self.assertIn("no figure", detail["reason"])

    def test_non_calculation_question_is_unverified_not_passed(self) -> None:
        """The distinction that matters: None is not True."""
        tool = _Recorder({"ok": True})
        verdict, detail = verify_money(
            "What is a TIN?", "A TIN is a taxpayer identification number. [1]", tool
        )
        self.assertIsNone(verdict)
        self.assertIn("skipped", detail)
        self.assertEqual(tool.calls, [])

    def test_incomplete_question_does_not_recompute(self) -> None:
        tool = _Recorder({"ok": True})
        verdict, _detail = verify_money("How much PAYE do I pay?", "It depends. [1]", tool)
        self.assertIsNone(verdict)
        self.assertEqual(tool.calls, [])

    def test_calculator_failure_is_unverified_not_a_rejection(self) -> None:
        """A broken verifier must not reject an answer that may be fine."""
        tool = _Recorder({"ok": False, "error": "boom"})
        verdict, detail = verify_money(self.QUERY, "UGX 90,000. [1]", tool)
        self.assertIsNone(verdict)
        self.assertIn("skipped", detail)

    def test_an_exception_never_breaks_the_turn(self) -> None:
        def explode(_tool: str, _args: dict) -> object:
            raise RuntimeError("transport down")

        verdict, detail = verify_money(self.QUERY, "UGX 90,000. [1]", explode)
        self.assertIsNone(verdict)
        self.assertIn("skipped", detail)

    def test_small_numbers_are_not_used_as_evidence(self) -> None:
        """Single digits collide with years and section numbers."""
        tool = _Recorder({"ok": True, "bands_used": 3, "rate": 18})
        verdict, detail = verify_money(self.QUERY, "Under section 3 of the Act. [1]", tool)
        self.assertIsNone(verdict)
        self.assertIn("no verifiable figure", detail["skipped"])

    def test_the_recomputation_uses_the_planned_tool(self) -> None:
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verify_money(self.QUERY, "UGX 90,000. [1]", tool)
        self.assertEqual(len(tool.calls), 1)
        self.assertIn("vat", tool.calls[0][0])

    def test_min_amount_threshold_is_meaningful(self) -> None:
        self.assertGreaterEqual(MIN_VERIFIABLE_AMOUNT, 1000)


class RateCurrencyTests(unittest.TestCase):
    def test_rate_with_its_fiscal_year_passes(self) -> None:
        self.assertTrue(
            verify_rate_currency("VAT is 18% for FY2026-27. [1]", "FY2026-27")
        )

    def test_bare_year_satisfies_the_check(self) -> None:
        self.assertTrue(verify_rate_currency("VAT is 18% in 2026. [1]", "FY2026-27"))

    def test_rate_without_a_year_is_rejected(self) -> None:
        """A percentage a taxpayer cannot date is one they cannot check."""
        self.assertFalse(verify_rate_currency("VAT is charged at 18%. [1]", "FY2026-27"))

    def test_answer_quoting_no_rate_is_unverified(self) -> None:
        self.assertIsNone(verify_rate_currency("Register at ura.go.ug. [1]", "FY2026-27"))

    def test_no_effective_year_configured_does_not_reject(self) -> None:
        self.assertTrue(verify_rate_currency("VAT is 18%. [1]", ""))


class EvaluateTests(unittest.TestCase):
    QUERY = "How much VAT on UGX 500,000?"

    def test_a_correct_answer_is_accepted(self) -> None:
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict = evaluate(
            self.QUERY,
            "The VAT is 18%, so UGX 90,000, for FY2026-27. [1]",
            call_tool=tool,
            effective_year="FY2026-27",
            faithfulness=0.9,
        )
        self.assertTrue(verdict.accepted, verdict.failures())
        self.assertEqual(verdict.unverified, ())

    def test_an_answer_quoting_no_rate_leaves_that_check_unverified(self) -> None:
        """Passing and not-applicable must stay distinguishable."""
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict = evaluate(
            self.QUERY,
            "The VAT is UGX 90,000. [1]",
            call_tool=tool,
            effective_year="FY2026-27",
            faithfulness=0.9,
        )
        self.assertTrue(verdict.accepted)
        self.assertIn("cites_effective_year", verdict.unverified)

    def test_a_wrong_figure_is_rejected_with_the_right_number(self) -> None:
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict = evaluate(
            self.QUERY,
            "The VAT is UGX 75,000 for FY2026-27. [1]",
            call_tool=tool,
            effective_year="FY2026-27",
            faithfulness=0.9,
        )
        self.assertFalse(verdict.accepted)
        self.assertIn("numerically_consistent", verdict.failures())
        self.assertIn("90,000", verdict.revision_note)

    def test_the_revision_note_says_what_to_do(self) -> None:
        """A critique the reviser must interpret is a second chance to err."""
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict = evaluate(
            self.QUERY, "It is UGX 75,000. [1]", call_tool=tool, faithfulness=0.9
        )
        self.assertIn("use that number", verdict.revision_note)

    def test_low_faithfulness_rejects(self) -> None:
        verdict = evaluate(self.QUERY, "Something. [1]", faithfulness=0.2)
        self.assertFalse(verdict.accepted)
        self.assertIn("grounded", verdict.failures())

    def test_unrunnable_checks_are_reported_not_silently_passed(self) -> None:
        verdict = evaluate("What is a TIN?", "A TIN identifies a taxpayer. [1]")
        self.assertTrue(verdict.accepted)
        self.assertIn("numerically_consistent", verdict.unverified)
        self.assertIn("grounded", verdict.unverified)

    def test_undated_rate_rejects_and_says_why(self) -> None:
        verdict = evaluate(
            "What is the VAT rate?",
            "VAT is charged at 18%. [1]",
            effective_year="FY2026-27",
            faithfulness=0.9,
        )
        self.assertFalse(verdict.accepted)
        self.assertIn("1 July", verdict.revision_note)

    def test_model_judged_axes_default_to_passing(self) -> None:
        """An unavailable judge must not block a sound answer."""
        verdict = evaluate(self.QUERY, "UGX 90,000. [1]")
        self.assertTrue(verdict.tone_appropriate)
        self.assertTrue(verdict.actionable)

    def test_accepted_answer_carries_no_revision_note(self) -> None:
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict = evaluate(self.QUERY, "UGX 90,000. [1]", call_tool=tool, faithfulness=0.9)
        self.assertEqual(verdict.revision_note, "")


class RestatedInputTests(unittest.TestCase):
    """A calculator result echoes the taxpayer's own amount (G721).

    Matching that echo verified any answer that restated the input,
    whatever figure followed it. An echo now proves nothing either way.
    """

    QUERY = "How much VAT on UGX 500,000?"
    RESULT = {"ok": True, "direction": "add", "net": 500000.0, "rate": 0.18,
              "vat": 90000.0, "gross": 590000.0}
    WRONG = "On UGX 500,000 the VAT is UGX 117,000. [1]"

    def test_a_wrong_figure_beside_the_restated_input_is_not_verified(self) -> None:
        verdict, detail = verify_money(self.QUERY, self.WRONG, _Recorder(self.RESULT))
        self.assertIsNone(verdict)
        self.assertIn("restates the input", detail["skipped"])

    def test_the_turn_records_it_as_unverified(self) -> None:
        verdict = evaluate(self.QUERY, self.WRONG, call_tool=_Recorder(self.RESULT))
        self.assertTrue(verdict.accepted)
        self.assertIn("numerically_consistent", verdict.unverified)

    def test_a_correct_figure_beside_the_restated_input_still_verifies(self) -> None:
        verdict, detail = verify_money(
            self.QUERY, "On UGX 500,000 the VAT is UGX 90,000. [1]", _Recorder(self.RESULT)
        )
        self.assertTrue(verdict)
        self.assertEqual(detail["matched_field"], "vat")

    def test_a_correct_answer_for_another_period_is_not_rejected(self) -> None:
        """An annual figure for a monthly calculation is not in the result, and is not wrong."""
        tool = _Recorder({"ok": True, "monthly_gross": 3000000.0, "paye": 938250.0,
                          "net_take_home": 2061750.0})
        verdict, _detail = verify_money(
            "Calculate PAYE for 3,000,000",
            "On UGX 3,000,000 a month, you take home UGX 24,741,000 a year. [1]",
            tool,
        )
        self.assertIsNone(verdict)

    def test_a_figure_the_calculation_did_not_ask_for_is_not_rejected(self) -> None:
        tool = _Recorder({"ok": True, "monthly_gross": 300000.0, "chargeable_monthly": 300000.0,
                          "paye": 0.0, "net_take_home": 300000.0})
        verdict, _detail = verify_money(
            "Calculate PAYE for 300,000",
            "On UGX 300,000 a month no PAYE is due. Your NSSF contribution is UGX 15,000 a month. [1]",
            tool,
        )
        self.assertIsNone(verdict)

    def test_a_non_answer_is_rejected_exactly_as_before(self) -> None:
        verdict, detail = verify_money(
            self.QUERY, "VAT applies at the standard rate. [1]", _Recorder(self.RESULT)
        )
        self.assertFalse(verdict)
        self.assertEqual(detail, {
            "tool": "calculate_vat", "reason": "answer states no figure",
            "expected": {"gross": 590000.0, "net": 500000.0, "vat": 90000.0},
        })

    def test_an_answer_that_only_restates_the_input_is_unverified(self) -> None:
        verdict, detail = verify_money(
            self.QUERY, "On UGX 500,000, VAT applies at the standard rate. [1]", _Recorder(self.RESULT)
        )
        self.assertIsNone(verdict)
        self.assertIn("restates the input", detail["skipped"])

    def test_a_rounded_echo_of_the_input_is_still_the_input(self) -> None:
        """A calculator rounds its echo to the cent: 500,000.125 comes back as 500,000.13."""
        tool = _Recorder({"ok": True, "net": 500000.13, "vat": 90000.02, "gross": 590000.15})
        verdict, _detail = verify_money(
            "How much VAT on UGX 500,000.125?", "On UGX 500,000.125 the VAT is UGX 117,000. [1]", tool
        )
        self.assertIsNone(verdict)

    def test_the_restated_input_is_not_evidence_for_a_figure_close_to_it(self) -> None:
        """Take-home on a salary just over the threshold is within the tolerance of the salary."""
        tool = _Recorder({"ok": True, "monthly_gross": 340000.0, "paye": 1000.0, "net_take_home": 339000.0})
        query = "Calculate PAYE for 340,000"
        wrong, _detail = verify_money(query, "On UGX 340,000 the PAYE is UGX 45,000. [1]", tool)
        self.assertIsNone(wrong)
        right, detail = verify_money(query, "On UGX 340,000 you take home UGX 339,000. [1]", tool)
        self.assertTrue(right)
        self.assertEqual(detail["matched_field"], "net_take_home")

    def test_an_answer_the_old_check_rejected_is_rejected_exactly_as_before(self) -> None:
        """Only a pass that rested on the restated input changes. A rejection keeps its detail,
        so the revision is told what it was told before."""
        verdict, detail = verify_money(self.QUERY, "The VAT is UGX 117,000. [1]", _Recorder(self.RESULT))
        self.assertFalse(verdict)
        self.assertEqual(detail, {
            "tool": "calculate_vat", "reason": "no stated figure matches the recomputation",
            "expected": {"gross": 590000.0, "net": 500000.0, "vat": 90000.0},
            "stated": [117000.0],
        })


if __name__ == "__main__":
    unittest.main()


class ServiceWiringTests(unittest.TestCase):
    """The evaluator has to be reachable from the live path, not just importable."""

    def test_recompute_goes_through_the_mcp_client(self) -> None:
        """Verification must exercise the path that produced the answer.

        Calling the calculator directly would check a different code
        path than the agent's own call — different routing, different
        validation — and could pass an answer the real path would fail.
        """
        from app.rag.pipeline import ChatModel

        result = ChatModel._recompute_for_verification(
            "calculate_vat", {"amount": 500000, "direction": "add"}
        )
        self.assertIsInstance(result, dict)
        self.assertTrue(result)

    def test_recompute_result_verifies_a_correct_answer(self) -> None:
        from app.rag.pipeline import ChatModel

        verdict, detail = verify_money(
            "How much VAT on UGX 500,000?",
            "The VAT is UGX 90,000. [1]",
            ChatModel._recompute_for_verification,
        )
        self.assertTrue(verdict, detail)

    def test_recompute_result_catches_a_wrong_answer(self) -> None:
        from app.rag.pipeline import ChatModel

        verdict, _detail = verify_money(
            "How much VAT on UGX 500,000?",
            "The VAT is UGX 75,000. [1]",
            ChatModel._recompute_for_verification,
        )
        self.assertFalse(verdict)

    def test_confirmed_mismatch_escalates(self) -> None:
        from app.rag.pipeline import ChatModel

        escalate, reason = ChatModel._escalate_on_numeric_mismatch(
            {"accepted": False, "failures": ["numerically_consistent"], "unverified": []},
            False,
            "",
        )
        self.assertTrue(escalate)
        self.assertIn("calculator", reason)

    def test_unverified_does_not_escalate(self) -> None:
        """Treating "could not check" as "wrong" would flood the queue."""
        from app.rag.pipeline import ChatModel

        escalate, reason = ChatModel._escalate_on_numeric_mismatch(
            {"accepted": True, "failures": [], "unverified": ["numerically_consistent"]},
            False,
            "",
        )
        self.assertFalse(escalate)
        self.assertEqual(reason, "")

    def test_absent_verification_leaves_the_decision_alone(self) -> None:
        from app.rag.pipeline import ChatModel

        self.assertEqual(
            ChatModel._escalate_on_numeric_mismatch(None, True, "prior reason"),
            (True, "prior reason"),
        )

    def test_other_failures_do_not_escalate_on_this_rule(self) -> None:
        from app.rag.pipeline import ChatModel

        escalate, _reason = ChatModel._escalate_on_numeric_mismatch(
            {"accepted": False, "failures": ["cites_effective_year"], "unverified": []},
            False,
            "",
        )
        self.assertFalse(escalate)


class RevisionWiringTests(unittest.TestCase):
    """The revision path: budgeted, instructed, and re-verified.

    The property that matters most is the last one. A revision that did
    not fix the figure must not be published just because it is newer —
    the budget is spent either way, so the only open question is which
    of the two texts is right.
    """

    QUERY = "How much VAT on UGX 500,000?"

    def test_the_revision_note_carries_the_recomputed_figure(self) -> None:
        """An optimizer tells the reviser the answer; a retry does not."""
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict = evaluate(self.QUERY, "It is UGX 75,000. [1]", call_tool=tool)
        self.assertIn("90,000", verdict.revision_note)
        self.assertIn("calculate_vat", verdict.revision_note)

    def test_a_revision_that_fixes_the_figure_re_verifies_clean(self) -> None:
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        bad = evaluate(self.QUERY, "It is UGX 75,000. [1]", call_tool=tool)
        self.assertFalse(bad.numerically_consistent)
        good = evaluate(self.QUERY, "It is UGX 90,000. [1]", call_tool=tool)
        self.assertTrue(good.numerically_consistent)
        self.assertEqual(good.revision_note, "")

    def test_a_revision_that_does_not_fix_it_still_fails(self) -> None:
        """Newer text is not better text."""
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        still_wrong = evaluate(self.QUERY, "Sorry — it is UGX 80,000. [1]", call_tool=tool)
        self.assertFalse(still_wrong.numerically_consistent)

    def test_only_one_revision_is_ever_affordable(self) -> None:
        budget = RevisionBudget()
        first, _ = budget.may_revise(carries_money=True, escalation_bound=False)
        budget.spend()
        second, why = budget.may_revise(carries_money=True, escalation_bound=False)
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertIn("budget spent", why)

    def test_a_verified_answer_never_enters_the_revision_path(self) -> None:
        tool = _Recorder({"ok": True, "vat_amount": 90000.0})
        verdict = evaluate(self.QUERY, "It is UGX 90,000. [1]", call_tool=tool)
        self.assertTrue(verdict.numerically_consistent)
        self.assertEqual(verdict.revision_note, "")

    def test_an_unverifiable_answer_never_enters_the_revision_path(self) -> None:
        """Revising what could not be checked spends budget for nothing."""
        tool = _Recorder({"ok": True})
        verdict = evaluate("What is a TIN?", "A TIN identifies a taxpayer. [1]", call_tool=tool)
        self.assertTrue(verdict.numerically_consistent)
        self.assertIn("numerically_consistent", verdict.unverified)

    def test_service_still_escalates_when_the_revision_fails(self) -> None:
        """The escalation rule reads the post-revision verdict."""
        from app.rag.pipeline import ChatModel

        escalate, reason = ChatModel._escalate_on_numeric_mismatch(
            {"accepted": False, "failures": ["numerically_consistent"], "unverified": []},
            False,
            "",
        )
        self.assertTrue(escalate)

    def test_service_does_not_escalate_when_the_revision_succeeded(self) -> None:
        from app.rag.pipeline import ChatModel

        escalate, _reason = ChatModel._escalate_on_numeric_mismatch(
            {"accepted": True, "failures": [], "unverified": []}, False, ""
        )
        self.assertFalse(escalate)
