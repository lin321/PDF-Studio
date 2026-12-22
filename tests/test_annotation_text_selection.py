"""Character selection includes CJK and text with a rotated baseline."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf

from pdf_studio.core.document import PdfDocument


class AnnotationTextSelectionTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / "characters.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=420, height=600)
            page.insert_text((50, 100), "中文逐字批注校验", fontname="china-s", fontsize=18)
            page.insert_text((330, 420), "Rotated text range", fontsize=18, rotate=90)
            raw.save(self.path)
        self.document = PdfDocument(self.path)

    def tearDown(self):
        self.document.close()
        self.temp.cleanup()

    def selected_span(self, prefix):
        raw = self.document._page(0).get_text("rawdict")
        for block in raw["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    if "".join(char["c"] for char in span["chars"]).startswith(prefix):
                        return [pdf.recover_char_quad(line["dir"], span, char)
                                for char in span["chars"]]
        self.fail("Fixture text not found")

    @staticmethod
    def endpoints(quads):
        first, last = quads[2], quads[4]
        return (first.ul + (first.ll - first.ul) * .5,
                last.ur + (last.lr - last.ur) * .5)

    def assert_selected_characters(self, prefix):
        chars = self.selected_span(prefix)
        start, end = self.endpoints(chars)
        selected = self.document.text_selection_quads(0, start, end)
        self.assertEqual(len(selected), 1)
        expected = pdf.Quad(chars[2].ul, chars[4].ur, chars[2].ll, chars[4].lr)
        for actual, wanted in zip(selected[0], expected):
            self.assertAlmostEqual(actual.x, wanted.x, places=3)
            self.assertAlmostEqual(actual.y, wanted.y, places=3)
        xref = self.document.annotate(0, "highlight", points=[start, end])
        page = self.document._page(0)
        self.assertEqual(len(page.load_annot(xref).vertices), 4)
        self.document.save()
        with pdf.open(self.path) as reopened:
            page = reopened[0]
            self.assertEqual(len(next(page.annots()).vertices), 4)

    def test_chinese_selection_does_not_expand_to_the_whole_word(self):
        self.assert_selected_characters("中文")

    def test_rotated_glyph_baseline_uses_its_actual_character_quads(self):
        self.assert_selected_characters("Rotated")

    def test_geometry_cache_reuses_preview_and_invalidates_on_edit_and_undo(self):
        points = self.endpoints(self.selected_span("中文"))
        original = pdf.Page.get_text
        with patch.object(pdf.Page, "get_text", autospec=True, side_effect=original) as extract:
            self.document.text_selection_quads(0, *points)
            self.document.text_selection_quads(0, *points)
            self.assertEqual(extract.call_count, 1)
            self.document.annotate(0, "rectangle", rect=(50, 200, 150, 240))
            self.document.text_selection_quads(0, *points)
            self.assertEqual(extract.call_count, 2)
            self.document.undo()
            self.document.text_selection_quads(0, *points)
            self.assertEqual(extract.call_count, 3)
