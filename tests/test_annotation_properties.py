"""Insertion/replacement markup and editable annotation properties."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf as pdf

from pdf_studio.core.document import PdfDocument


class AnnotationPropertiesTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / "markup.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=420, height=600)
            page.insert_text((60, 100), "replace this text", fontsize=18)
            raw.save(self.path)
        self.document = PdfDocument(self.path)

    def tearDown(self):
        self.document.close()
        self.temp.cleanup()

    def test_caret_and_replacement_markup_keep_suggested_text_and_type(self):
        caret = self.document.annotate(
            0, "caret", rect=pdf.Rect(170, 88, 171, 89), text="new wording",
            style={"stroke": (0, .2, .8), "opacity": .6, "width": 2,
                   "author": "Reviewer"})
        match = self.document.search("replace this text")[0][1][0]
        replacement = self.document.annotate(
            0, "replace", rect=match, text="revised wording",
            style={"stroke": (.8, .1, .2), "opacity": .75, "width": 1.25,
                   "author": "Reviewer"})
        values = self.document.annotation_list()
        self.assertEqual([item["type_label"] for item in values], ["插入符", "替换符"])
        self.assertEqual(values[0]["content"], "new wording")
        self.assertEqual(values[1]["content"], "revised wording")
        self.assertEqual(values[0]["xref"], caret)
        self.assertEqual(values[1]["xref"], replacement)
        self.assertIn("replace this text", self.document._document[0].get_text())

    def test_properties_update_undo_redo_and_saved_reopen(self):
        bounds = self.document.search("replace this text")[0][1][0]
        xref = self.document.annotate(0, "rectangle", rect=bounds)
        self.document.update_annotation(0, xref, {
            "stroke": (.1, .3, .9), "fill": None, "opacity": .55,
            "width": 2.5, "author": "Proofreader", "content": "Check source",
        })
        current = self.document.annotation_properties(0, xref)
        self.assertEqual(current["author"], "Proofreader")
        self.assertEqual(current["content"], "Check source")
        self.assertAlmostEqual(current["opacity"], .55, delta=.02)
        self.assertAlmostEqual(current["width"], 2.5, delta=.1)
        self.document.undo()
        self.assertEqual(self.document.annotation_properties(0, xref)["content"], "")
        self.document.redo()
        self.document.save()
        reopened = PdfDocument(self.path)
        try:
            item = reopened.annotation_list()[0]
            values = reopened.annotation_properties(item["page"], item["xref"])
            self.assertEqual(values["author"], "Proofreader")
            self.assertEqual(values["content"], "Check source")
            self.assertAlmostEqual(values["opacity"], .55, delta=.02)
        finally:
            reopened.close()

    def test_partial_style_update_preserves_values_and_none_clears_fill(self):
        bounds = self.document.search("replace this text")[0][1][0]
        xref = self.document.annotate(0, "rectangle", rect=bounds)
        self.document.update_annotation(0, xref, {
            "stroke": (.1, .3, .9), "fill": (1, .8, .1), "opacity": .55,
            "width": 2.5, "author": "Proofreader", "content": "Check source",
        })

        self.document.update_annotation(0, xref, {"opacity": .3})
        current = self.document.annotation_properties(0, xref)
        for actual, expected in zip(current["stroke"], (.1, .3, .9)):
            self.assertAlmostEqual(actual, expected, delta=.001)
        for actual, expected in zip(current["fill"], (1, .8, .1)):
            self.assertAlmostEqual(actual, expected, delta=.001)
        self.assertEqual(current["author"], "Proofreader")
        self.assertEqual(current["content"], "Check source")
        self.assertAlmostEqual(current["width"], 2.5, delta=.1)
        self.assertAlmostEqual(current["opacity"], .3, delta=.02)

        self.document.update_annotation(0, xref, {"fill": None})
        self.assertIsNone(self.document.annotation_properties(0, xref)["fill"])

    def test_area_highlight_keeps_text_visible_at_full_opacity(self):
        bounds = self.document.search("replace this text")[0][1][0]
        xref = self.document.annotate(
            0, "area_highlight", rect=bounds,
            style={"fill": (1, .86, .12), "opacity": 1.0})
        self.assertEqual(self.document._document.xref_get_key(xref, "BM"),
                         ("name", "/Multiply"))

        page = self.document._document[0]
        pixmap = page.get_pixmap(alpha=False)
        x0, x1 = max(0, int(bounds.x0)), min(pixmap.width, int(bounds.x1) + 1)
        y0, y1 = max(0, int(bounds.y0)), min(pixmap.height, int(bounds.y1) + 1)
        dark_pixels = [pixmap.pixel(x, y) for y in range(y0, y1)
                       for x in range(x0, x1)
                       if all(channel < 40 for channel in pixmap.pixel(x, y))]
        self.assertTrue(dark_pixels, "text under the highlight should remain readable")


if __name__ == "__main__":
    unittest.main()
