"""Regression tests for pure logic, without API credentials."""
import unittest
from studio.core.api import openai_endpoint
from studio.evaluation.validation import validate_hybrid
from studio.evaluation.client import build_evaluation_request


class CoreTests(unittest.TestCase):
    def test_endpoint(self):
        self.assertEqual(openai_endpoint("https://example.com/v1/models"), "https://example.com/v1/chat/completions")

    def test_answer_only_payload(self):
        row = dict(number=1, question="Q", expected_answer="A", generated_answer="A", expected_reference="PRIVATE_REF_1", generated_reference="PRIVATE_REF_2", generation_status="Success")
        for api in ("Softnix Default API", "OpenAI Compatible API"):
            _, payload = build_evaluation_request(row, "https://example.com/v1", api, include_reference=False)
            self.assertNotIn("PRIVATE_REF_1", str(payload))
            self.assertNotIn("PRIVATE_REF_2", str(payload))

    def test_perfect_key_point(self):
        result = dict(evaluation_process=dict(generated_instructions="", ground_truth_key_points=[dict(id="GT1",text="A")], ai_key_points=[dict(id="AI1",text="A")], point_by_point_analysis=[dict(gt_id="GT1",ai_id="AI1",classification="TP",reason="matches")]), precision_reason="", recall_reason="", f1_reason="", summary="")
        validated = validate_hybrid(result, {})
        self.assertEqual(validated["f1_score"], 1.0)


if __name__ == "__main__":
    unittest.main()
