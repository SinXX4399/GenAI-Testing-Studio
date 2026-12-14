import unittest
import pandas as pd
from studio.evaluation.resume import resume_completed, restore_details


class ResumeTests(unittest.TestCase):
    def test_completed_zero_score(self):
        self.assertTrue(resume_completed("Evaluated",0))
        self.assertFalse(resume_completed("Running",None))
        self.assertFalse(resume_completed("Evaluation Error",None,True))
        self.assertTrue(resume_completed("Evaluation Error",None,False))

    def test_restore(self):
        sheets={"Ground Truth Key Points":pd.DataFrame([{"number":1,"id":"GT1","text":"A"}]),"Point-by-Point Analysis":pd.DataFrame([{"number":1,"gt_id":"GT1","ai_id":"","classification":"FN"}])}
        process=restore_details(sheets,"1")["evaluation_process"]
        self.assertEqual(process["ground_truth_key_points"][0]["id"],"GT1")
        self.assertIsNone(process["point_by_point_analysis"][0]["ai_id"])
