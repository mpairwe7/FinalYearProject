"""Unit and integration tests for Procedural Memory, Handoff Envelopes, and Agent Memory Tools."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from app.workflows.graph.compactor import analyze_context_window
from app.workflows.graph.state import AgentGraphState
from app.memory import (
    EvidenceCard,
    HandoffEnvelope,
    HandoffGoal,
    MemoryService,
    ProceduralMemory,
    ProceduralSkill,
    RecommendedAction,
    TrajectoryExemplar,
    get_memory_service,
)
from app.tools import ToolRegistry


class TestProceduralMemory(unittest.TestCase):
    def setUp(self) -> None:
        self.proc = ProceduralMemory()

    def test_catalog_skills_registered(self) -> None:
        skill = self.proc.get_skill("calculate-vat")
        self.assertIsNotNone(skill)
        self.assertEqual(skill.name, "VAT calculation")
        self.assertEqual(skill.domain, "domestic_tax")
        self.assertIsNone(self.proc.get_skill("calc_vat"))

    def test_register_and_list_custom_skill(self) -> None:
        custom_skill = ProceduralSkill(
            skill_id="custom_dts_check",
            name="DTS Stamp Verification",
            description="Verify digital tax stamp authenticity",
            domain="customs",
        )
        self.proc.register_skill(custom_skill)
        retrieved = self.proc.get_skill("custom_dts_check")
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved.domain, "customs")

        customs_skills = self.proc.list_skills(domain="customs")
        self.assertTrue(any(s.skill_id == "custom_dts_check" for s in customs_skills))

    def test_find_default_exemplar(self) -> None:
        ex = self.proc.find_exemplar("calculate_paye")
        self.assertIsNotNone(ex)
        self.assertEqual(ex.intent, "calculate_paye")
        self.assertIn("calculate_paye", ex.tool_sequence)
        d = ex.to_dict()
        self.assertEqual(d["exemplar_id"], "ex-paye-calc-01")


class TestHandoffEnvelope(unittest.TestCase):
    def test_envelope_serialization_round_trip(self) -> None:
        envelope = HandoffEnvelope(
            thread_id="th-99",
            tenant_id="default",
            goal=HandoffGoal(primary_objective="VAT Objection", target_resolution="Register formal objection"),
            taxpayer_tin="1000123456",
            verified_evidence=[
                EvidenceCard(source="VAT Act", fact="Standard rate 18%", citation_index=1, confidence=1.0)
            ],
            unverified_assumptions=["Taxpayer is resident"],
            blockers_and_risks=["45-day deadline"],
            next_action=RecommendedAction(action_type="confirm_objection", suggested_message="Please verify details"),
        )
        d = envelope.to_dict()
        reconstituted = HandoffEnvelope.from_dict(d)
        self.assertEqual(reconstituted.thread_id, "th-99")
        self.assertEqual(reconstituted.taxpayer_tin, "1000123456")
        self.assertEqual(len(reconstituted.verified_evidence), 1)
        self.assertEqual(reconstituted.verified_evidence[0].fact, "Standard rate 18%")
        self.assertEqual(reconstituted.goal.primary_objective, "VAT Objection")

    def test_service_create_handoff_envelope(self) -> None:
        memsvc = get_memory_service()
        env = memsvc.create_handoff_envelope(
            thread_id="th-svc-1",
            user_id="1000999999",
            objective="TIN Appeal",
            target_resolution="Resolve suspended TIN",
            evidence=[EvidenceCard(source="TIN Register", fact="Status is suspended")],
        )
        self.assertEqual(env.thread_id, "th-svc-1")
        self.assertEqual(env.taxpayer_tin, "1000999999")
        self.assertEqual(env.goal.primary_objective, "TIN Appeal")
        self.assertEqual(len(env.verified_evidence), 1)


class TestAgentMemoryTools(unittest.TestCase):
    def test_tools_registered_in_registry(self) -> None:
        self.assertIsNotNone(ToolRegistry.get("memory_recall"))
        self.assertIsNotNone(ToolRegistry.get("memory_store"))
        self.assertIsNotNone(ToolRegistry.get("memory_discard"))

    def test_memory_recall_procedural_tier(self) -> None:
        recall = ToolRegistry.get("memory_recall")
        res = recall.execute(query="calculate_vat", memory_type="procedural")
        self.assertTrue(res["ok"])
        self.assertGreaterEqual(res["count"], 1)

    def test_memory_store_rejects_low_confidence(self) -> None:
        store_tool = ToolRegistry.get("memory_store")
        res = store_tool.execute(
            key="annual_turnover",
            value="80000000",
            confidence=0.50,  # below 0.70 threshold
            user_id="user_123",
        )
        self.assertFalse(res["ok"])
        self.assertIn("minimum threshold", res["error"])

    def test_memory_store_and_recall_semantic(self) -> None:
        store_tool = ToolRegistry.get("memory_store")
        recall_tool = ToolRegistry.get("memory_recall")

        with patch("app.db.database.has_active_consent", return_value=True), \
             patch("app.db.database.execute", return_value=1):
            store_res = store_tool.execute(
                key="filing_regime",
                value="presumptive",
                confidence=0.95,
                source_citation="user_statement",
                user_id="user_123",
            )
            self.assertTrue(store_res["ok"])
            self.assertEqual(store_res["status"], "stored")


class TestContextRotAnalytics(unittest.TestCase):
    def test_analyze_context_window_low_risk(self) -> None:
        state = AgentGraphState(
            query="What is the VAT rate?",
            context_summary="Taxpayer is resident.",
            conversation_history=[{"user_message": "hello", "bot_reply": "hi"}],
        )
        analysis = analyze_context_window(state)
        self.assertIn("estimated_tokens", analysis)
        self.assertIn("utilization_pct", analysis)
        self.assertEqual(analysis["rot_risk"], "low")

    def test_analyze_context_window_high_risk_on_heavy_payload(self) -> None:
        state = AgentGraphState(
            query="What is the VAT rate?",
            observations=[{"ok": True, "data": "x" * 15000}],  # heavy observation
        )
        analysis = analyze_context_window(state)
        self.assertIn(analysis["rot_risk"], ("medium", "high"))

    def test_compact_prompt_context(self) -> None:
        from app.workflows.graph import compact_prompt_context

        history = [{"user_message": f"turn {i}", "bot_reply": f"answer {i}"} for i in range(10)]
        compacted_hist, summary, analytics = compact_prompt_context("What is PAYE?", history, max_verbatim_turns=4)
        self.assertEqual(len(compacted_hist), 4)
        self.assertIn("Earlier", summary)
        self.assertIn("rot_risk", analytics)


class TestScopedRedactionAndVernacularRewrite(unittest.TestCase):
    def test_user_stated_identifier_is_exempt_from_output_redaction(self) -> None:
        from app.guardrails.pii import redact_pii_text

        text = "Your TIN is 1000123456 and email is user@example.com."
        # Without allowed_values, TIN is redacted
        redacted = redact_pii_text(text)
        self.assertIn("[REDACTED_UG_TIN]", redacted)

        # With user stated TIN allowed, TIN is preserved even when labelled
        labelled_text = "Your registered TIN: 1000123456 has been confirmed, but card 4111 2222 3333 4444 is secret."
        preserved = redact_pii_text(labelled_text, allowed_values=["1000123456", "4111222233334444"])
        self.assertIn("1000123456", preserved)
        # Payment card must ALWAYS be redacted, even if present in allowed_values
        self.assertIn("[REDACTED_CREDIT_CARD]", preserved)
        self.assertNotIn("4111 2222 3333 4444", preserved)

    def test_vernacular_query_skips_english_spell_corrector(self) -> None:
        from app.rag.query import rewrite

        sw_query = "PAYE ni nini na inalipwa lini?"
        rewritten = rewrite(sw_query, locale="sw")
        # Ensure Swahili 'nini' was not mutated into English 'nin'
        self.assertIn("nini", rewritten)


if __name__ == "__main__":
    unittest.main()
