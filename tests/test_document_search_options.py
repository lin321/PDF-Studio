"""Search options match text-layer occurrences and word boundaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf as pdf

from pdf_studio.core.document import PdfDocument


class SearchOptionsTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.source = Path(self.temp.name).resolve() / "search.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=420, height=300)
            page.insert_text((40, 70), "Cat catalog CAT")
            page.insert_text((40, 120), "Alpha beta")
            raw.save(self.source)

    def tearDown(self):
        self.temp.cleanup()

    def test_case_sensitive_and_whole_word_matching(self):
        document = PdfDocument(self.source)
        self.assertEqual(len(document.search_page_matches(0, "cat")), 3)
        self.assertEqual(len(document.search_page_matches(0, "cat", whole_words=True)), 2)
        exact = document.search_page_matches(
            0, "CAT", match_case=True, whole_words=True)
        self.assertEqual(len(exact), 1)
        self.assertEqual(len(document.search_page_matches(0, "cat", match_case=True)), 1)
        self.assertEqual(len(document.search_page_matches(0, "alpha beta")), 1)
        document.close()

    def test_match_details_include_context_and_regex_respects_word_boundaries(self):
        document = PdfDocument(self.source)
        try:
            details = document.search_page_match_details(0, "CAT")
            self.assertEqual(len(details), 3)
            self.assertIn("Cat catalog CAT", details[0]["excerpt"])
            self.assertEqual(details[0]["match"], "Cat")

            whole_words = document.search_page_match_details(
                0, r"c.t", whole_words=True, regex=True)
            self.assertEqual([item["match"] for item in whole_words],
                             ["Cat", "CAT"])
            self.assertTrue(all(item["rects"] for item in whole_words))

            with self.assertRaisesRegex(ValueError, "正则表达式无效"):
                document.search_page_match_details(0, "[", regex=True)
        finally:
            document.close()


if __name__ == "__main__":
    unittest.main()
