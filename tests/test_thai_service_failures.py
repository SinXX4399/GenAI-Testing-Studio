import unittest
from unittest.mock import patch

from studio.core.answers import answer_error_reason, response_failure
from studio.evaluation.controller import generation_status_for_evaluation
from studio.generation.workbook import imported_testing_row
from studio.generation.worker import Job


LENGTH_WARNING = "ข้อความหรือข้อมูลที่คุณส่งเข้าระบบมีขนาดยาวเกินไป"
FULL_NOTICE = (
    LENGTH_WARNING + " slightly เกินความจุที่ระบบรับได้ แนะนำให้ลองตัดข้อความ部分ที่ไม่จำเป็นออกแล้วส่งใหม่อีกครั้ง "
    "หากยังมีปัญหาอยู่ ให้ติดต่อผู้ดูแลระบบเพื่อขอความช่วยเหลือเพิ่มเติมครับ"
)


class ThaiServiceFailures(unittest.TestCase):
    def test_notices(self):
        for answer in (
            "ไม่สามารถเชื่อมต่อบริการ AI ได้ชั่วคราว (ต้นทางตอบกลับผิดพลาด) กรุณาลองใหม่อีกครั้งในอีกสักครู่",
            "ขณะนี้ระบบมีปัญหาการตั้งค่าภายใน ทำให้ไม่สามารถทำงานได้ตามปกติครับ",
            "ขออภัยค่ะ ระบบกำลังมีปัญหาภายในชั่วคราว ทำให้ไม่สามารถทำงานต่อได้ในขณะนี้ กรุณาลองใหม่อีกครั้งในอีกสักครู่ หากยังไม่หาย กรุณาติดต่อผู้ดูแลระบบ",
            "ระบบขัดข้องชั่วคราวจากปัญหาการตั้งค่าภายใน ทำให้ไม่สามารถให้บริการได้ในขณะนี้ กรุณาลองใหม่อีกครั้งในภายหลัง หากยังใช้ไม่ได้ กรุณาติดต่อผู้ดูแลระบบ",
            "ขณะนี้ระบบขัดข้องเล็กน้อยจากปัญหาการตั้งค่าภายในครับ ขออภัยในความไม่สะดวก\n\nกรุณาลองใหม่อีกครั้งในอีกสักครู่ หากยังใช้งานไม่ได้ กรุณาติดต่อผู้ดูแลระบบ",
            "ขณะนี้ระบบมีการตั้งค่าซ้ำกัน ทำให้ใช้งานไม่ได้ชั่วคราวค่ะ",
            "ระบบกำลังมีปัญหาเล็กน้อยจากฝั่งของเรา ทำให้ใช้งานต่อไม่ได้ในตอนนี้ค่ะ\n\nกรุณาลองส่งข้อความใหม่อีกครั้งสักครู่ หากยังใช้งานไม่ได้ กรุณาติดต่อผู้ดูแลระบบเพื่อตรวจสอบให้ค่ะ",
            "กรุณาลองใหม่อีกครั้งในอีกสักครู่ หากยังใช้ไม่ได้ กรุณาติดต่อผู้ดูแลระบบ",
            "กรุณาลองใหม่อีกครั้งในภายหลัง หรือติดต่อผู้ดูแลระบบเพื่อช่วยตรวจสอบ",
        ):
            with self.subTest(answer=answer):
                self.assertTrue(response_failure(answer))
                row = imported_testing_row(["Answer", "Status"], [answer, "Success"])
                admin = "กรุณาติดต่อผู้ดูแลระบบ"
                expected = ("Error", answer, admin) if admin in answer else ("Fail", answer, answer)
                self.assertEqual((row["status"], row["answer"], row["error"]), expected)

    def test_length_warning_takes_priority_over_support_advice(self):
        for answer in (LENGTH_WARNING, FULL_NOTICE):
            with self.subTest(answer=answer):
                self.assertEqual(answer_error_reason(answer), LENGTH_WARNING)
                row = imported_testing_row(["Answer", "Status"], [answer, "Success"])
                self.assertEqual((row["status"], row["answer"], row["error"]), ("Error", answer, LENGTH_WARNING))
                for saved in ("", "Success", "Review"):
                    self.assertEqual(generation_status_for_evaluation(answer, saved), "Error")

    def test_length_variants(self):
        for answer in (
            "ข้อความที่คุณส่งเข้ามามีความยาวมากเกินไป",
            "ข้อความที่คุณส่ง进去ยาวเกินไป",
            "ข้อมูลที่คุณส่งเข้าสู่ระบบมีขนาดยาวเกินไป",
            "ขออภัยค่ะ **ข้อความหรือข้อมูลที่คุณส่งเข้าระบบ**\u200bมีขนาด\nยาวมาก เกินไป",
        ):
            with self.subTest(answer=answer):
                self.assertTrue(answer_error_reason(answer))
                self.assertEqual(generation_status_for_evaluation(answer), "Error")

    def test_http_success_with_length_warning(self):
        job = Job(["Q"], ["question"], [["Q"]], [0])
        with patch("studio.generation.worker.requests.post") as post, patch.object(job, "save"):
            response = post.return_value.__enter__.return_value
            response.status_code = 200
            response.json.return_value = {"answer": LENGTH_WARNING}
            job.run("https://example.invalid", "", "", 1, 0, "Softnix Default API", "", False,
                    policy={"max_retries": 0})
        row = job.snapshot()[0]
        self.assertEqual((row["status"], row["answer"]), ("Error", LENGTH_WARNING))
        self.assertIn(LENGTH_WARNING, row["error"])

    def test_normal_length_answers_and_pending_rows(self):
        for answer in ("ข้อความหรือข้อมูลที่คุณส่งเข้าระบบมีขนาด 20 KB",
                       "ข้อความที่คุณส่งมีความยาวไม่เกิน 100 ตัวอักษร", "ชื่อเอกสารยาวเกินไป"):
            with self.subTest(answer=answer):
                self.assertFalse(answer_error_reason(answer))
                self.assertEqual(generation_status_for_evaluation(answer), "Success")
        for status in ("Pending", "Running"):
            self.assertEqual(generation_status_for_evaluation("", status), status)

    def test_normal_answers(self):
        for answer in ("ขออภัยค่ะ ข้อมูลอยู่ในข้อ 2", "กรุณาติดต่อผู้ดูแลระบบ", "หากระบบขัดข้องชั่วคราว ให้ตรวจสอบเครือข่าย"):
            self.assertFalse(response_failure(answer))
