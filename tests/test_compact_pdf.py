import unittest
from studio.reports.compact_pdf import build_compact_card_html, verify_page_count
from io import BytesIO
from pypdf import PdfWriter


class CompactPDFTests(unittest.TestCase):
    def test_one_article_per_card(self):
        card = {"number": 1, "question": "<script>", "generated_answer": "x"*5000}
        html = build_compact_card_html([(card,{})]*600,{})
        self.assertEqual(html.count('<article class="page">'),600)
        self.assertIn("Card 600 / 600",html)
        self.assertIn("[excerpt]",html)
        self.assertNotIn("<script>",html)

    def test_pdf_page_count(self):
        writer = PdfWriter()
        writer.add_blank_page(width=595,height=842)
        buf = BytesIO()
        writer.write(buf)
        self.assertEqual(verify_page_count(buf.getvalue(),1),buf.getvalue())
        with self.assertRaises(ValueError):
            verify_page_count(buf.getvalue(),2)
