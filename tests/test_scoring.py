import unittest
from studio.evaluation.scoring import score_result
from studio.evaluation.controller import evaluation_fingerprint


class ScoringTests(unittest.TestCase):
    def test_weighted(self):
        self.assertEqual(score_result({"correctness":100,"completeness":50,"review_required":False,"critical_mismatch":False},"Evaluated",{"correctness":50,"completeness":50},True,False,True,80),(75.0,"Not pass"))

    def test_f1(self):
        self.assertEqual(score_result({"f1_score":1.0,"review_required":False,"critical_mismatch":False},"Evaluated",{},True,True,True,80),(100.0,"Pass"))

    def test_pending(self):
        self.assertEqual(score_result({},"Pending",{},True,False,True,80),(None,""))

    def test_reference_cache_separation(self):
        args=({}, "Hybrid NLG", "API", "https://example.com", "", "", "key")
        self.assertNotEqual(evaluation_fingerprint(*args,True),evaluation_fingerprint(*args,False))
