"""Local PDF insertion and merge behavior with a staged page-source list."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf as pdf

from pdf_studio.core.document import PdfDocument


class PageInsertionTest(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.destination = self.root / "destination.pdf"
        self.first_source = self.root / "first.pdf"
        self.second_source = self.root / "second.pdf"
        with pdf.open() as raw:
            for label in ("D1", "D2", "D3"):
                page = raw.new_page(width=500, height=700)
                page.insert_text((60, 80), label, fontsize=20)
            raw.set_toc([[1, "Current document", 1], [1, "End matter", 3]])
            raw.save(self.destination)
        with pdf.open() as raw:
            for label in ("A1", "A2", "A3"):
                page = raw.new_page(width=500, height=700)
                page.insert_text((60, 80), label, fontsize=20)
            raw[0].insert_link({
                "kind": pdf.LINK_GOTO,
                "from": pdf.Rect(50, 100, 180, 125),
                "page": 2,
                "to": pdf.Point(60, 80),
            })
            raw[0].add_text_annot((60, 140), "source note")
            widget = pdf.Widget()
            widget.field_name = "source_field"
            widget.field_type = pdf.PDF_WIDGET_TYPE_TEXT
            widget.field_value = "from first source"
            widget.rect = pdf.Rect(60, 180, 220, 205)
            raw[0].add_widget(widget)
            raw.set_toc([[1, "Opening", 1], [1, "Closing", 3]])
            raw.save(self.first_source)
        with pdf.open() as raw:
            for label in ("B1", "B2"):
                page = raw.new_page(width=500, height=700)
                page.insert_text((60, 80), label, fontsize=20)
            raw.save(self.second_source)
        self.document = PdfDocument(self.destination)

    def tearDown(self):
        self.document.close()
        self.temp.cleanup()

    def test_multiple_files_and_ranges_insert_in_order_as_one_undoable_edit(self):
        self.document.insert_pdf_sources([
            {"path": self.first_source, "pages": [0, 2]},
            {"path": self.second_source, "pages": [1]},
        ], before=1)
        self.assertEqual(self.document.page_count, 6)
        self.assertEqual(len(self.document._undo), 1)
        self.assertTrue(self.document.dirty)
        output = self.root / "merged.pdf"
        self.document.save(output)
        with pdf.open(output) as reopened:
            expected = ["D1", "A1", "A3", "B2", "D2", "D3"]
            for page, text in zip(reopened, expected):
                self.assertIn(text, page.get_text())
            links = reopened[1].get_links()
            self.assertEqual(len(links), 1)
            self.assertEqual(links[0]["page"], 2)
            self.assertEqual(list(reopened[1].annots())[0].info["content"], "source note")
            self.assertEqual(list(reopened[1].widgets())[0].field_value, "from first source")
            self.assertIn([1, "Current document", 1], reopened.get_toc())
            self.assertIn([1, "End matter", 6], reopened.get_toc())
            self.assertIn([1, "first", 2], reopened.get_toc())
            self.assertIn([2, "Opening", 2], reopened.get_toc())
            self.assertIn([2, "Closing", 3], reopened.get_toc())
        self.document.undo()
        self.assertEqual(self.document.page_count, 3)
        self.document.redo()
        self.assertEqual(self.document.page_count, 6)

    def test_canceling_large_page_import_rolls_back_partial_chunks(self):
        source = self.root / "long-source.pdf"
        with pdf.open() as raw:
            for index in range(55):
                page = raw.new_page(width=500, height=700)
                page.insert_text((60, 80), f"page {index + 1}")
            raw.save(source)

        progress = []
        with self.assertRaises(InterruptedError):
            self.document.insert_pdf_sources(
                [{"path": source}], 1,
                progress_callback=lambda value, total: (
                    progress.append((value, total)) or value < 25),
            )

        self.assertEqual(progress, [(25, 55)])
        self.assertEqual(self.document.page_count, 3)
        self.assertFalse(self.document.dirty)
        self.assertFalse(self.document.can_undo)

    def test_partial_range_keeps_nested_bookmarks_and_rebases_missing_ancestors(self):
        source = self.root / "partial-source.pdf"
        with pdf.open() as raw:
            for _ in range(3):
                raw.new_page(width=500, height=700)
            raw.set_toc([
                [1, "Volume", 1],
                [2, "Chapter", 1],
                [3, "Section", 1],
                [4, "Selected child", 2],
                [4, "Selected sibling", 2],
                [3, "Other section", 3],
            ])
            raw.save(source)

        self.document.insert_pdf_sources([{"path": source, "pages": [1]}], before=1)
        entries = self.document._document.get_toc(simple=True)
        self.assertIn([1, "partial-source", 2], entries)
        self.assertIn([2, "Selected child", 2], entries)
        self.assertIn([2, "Selected sibling", 2], entries)
        self.assertEqual(self.document.page_count, 4)

    def test_merging_preserves_existing_bookmark_destination_and_zoom(self):
        target = self.root / "detailed-bookmark-target.pdf"
        with pdf.open() as raw:
            for _ in range(3):
                raw.new_page(width=500, height=700)
            raw.set_toc([[
                1, "Detailed marker", 2,
                {"kind": pdf.LINK_GOTO, "page": 1,
                 "to": pdf.Point(210, 460), "zoom": 1.8},
            ]])
            raw.save(target)

        document = PdfDocument(target)
        try:
            document.insert_pdf_sources([{"path": self.second_source, "pages": [0]}], before=1)
            entry = document._document.get_toc(simple=False)[0]
            self.assertEqual(entry[2], 3)
            self.assertEqual(entry[3]["to"], pdf.Point(210, 460))
            self.assertAlmostEqual(entry[3]["zoom"], 1.8, places=5)

            output = self.root / "detailed-bookmark-result.pdf"
            document.save(output)
            with pdf.open(output) as reopened:
                entry = reopened.get_toc(simple=False)[0]
                self.assertEqual(entry[2], 3)
                self.assertEqual(entry[3]["to"], pdf.Point(210, 460))
                self.assertAlmostEqual(entry[3]["zoom"], 1.8, places=5)

            document.undo()
            entry = document._document.get_toc(simple=False)[0]
            self.assertEqual(entry[2], 2)
            self.assertEqual(entry[3]["to"], pdf.Point(210, 460))
            self.assertAlmostEqual(entry[3]["zoom"], 1.8, places=5)
            document.redo()
            entry = document._document.get_toc(simple=False)[0]
            self.assertEqual(entry[2], 3)
            self.assertEqual(entry[3]["to"], pdf.Point(210, 460))
            self.assertAlmostEqual(entry[3]["zoom"], 1.8, places=5)
        finally:
            document.close()

    def test_invalid_range_rolls_back_before_document_mutation(self):
        with self.assertRaisesRegex(ValueError, "页码超出范围"):
            self.document.insert_pdf_sources([
                {"path": self.first_source, "pages": [0, 3]},
            ], before=1)
        self.assertEqual(self.document.page_count, 3)
        self.assertFalse(self.document.dirty)
        self.assertFalse(self.document.can_undo)

    def test_current_document_cannot_be_a_source(self):
        with self.assertRaisesRegex(ValueError, "当前文档作为来源"):
            self.document.insert_pdf_sources([
                {"path": self.destination, "pages": [0]},
            ], before=1)
        self.assertEqual(self.document.page_count, 3)
        self.assertFalse(self.document.dirty)


if __name__ == "__main__":
    unittest.main()
