"""Page-extraction workflows: output integrity and source-document rollback."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pymupdf as pdf
from PySide6.QtWidgets import QApplication

from pdf_studio.core.document import PdfDocument


class PageExtractionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "source.pdf"
        with pdf.open() as raw:
            for number in range(1, 6):
                page = raw.new_page(width=500, height=700)
                page.insert_text((72, 90), f"PAGE {number} research", fontsize=18)
            raw.set_toc([
                [1, "序言", 2],
                [2, "项目背景", 2],
                [1, "第一章", 3],
                [1, "第二章", 5],
            ])
            raw.save(self.source)
        self.document = PdfDocument(self.source)

    def tearDown(self):
        self.document.close()
        self.temp.cleanup()

    def test_bookmark_groups_follow_top_level_outline_boundaries(self):
        self.assertEqual(self.document.top_level_bookmark_groups(), [
            ("前置页面", [0]),
            ("序言", [1]),
            ("第一章", [2, 3]),
            ("第二章", [4]),
        ])

    def test_single_output_keeps_requested_page_order_and_source_is_unchanged(self):
        output = self.root / "selected.pdf"
        self.document.extract_page_outputs([(output, [3, 1])])
        self.assertEqual(self.document.page_count, 5)
        self.assertFalse(self.document.dirty)
        with pdf.open(output) as reopened:
            self.assertEqual(reopened.page_count, 2)
            self.assertIn("PAGE 4", reopened[0].get_text())
            self.assertIn("PAGE 2", reopened[1].get_text())

    def test_watermark_is_added_only_to_extracted_copy_and_survives_reopen(self):
        output = self.root / "watermarked.pdf"
        self.document.extract_page_outputs([(output, [0, 4])], watermark="仅供研究")
        self.assertFalse(self.document.dirty)
        with pdf.open(output) as reopened:
            self.assertEqual(reopened.page_count, 2)
            self.assertIn("仅供研究", reopened[0].get_text())
            self.assertIn("PAGE 5", reopened[1].get_text())
            self.assertIn("仅供研究", reopened[1].get_text())

    def test_configured_watermark_style_is_managed_in_export_without_dirtying_source(self):
        output = self.root / "styled-watermark.pdf"
        watermark = {
            "label": "导出标记", "text": "EXPORT ONLY",
            "font": "宋体", "fontsize": 28,
            "color": [.75, .12, .2], "opacity": .6,
            "angle": 0, "placement": "上方",
            "overlay": False, "pages": [0, 1],
            "all_pages": False, "page_filter": "全部页面",
        }
        self.document.extract_page_outputs([(output, [0, 4])], watermark=watermark)
        self.assertFalse(self.document.dirty)
        self.assertFalse(self.document.can_undo)
        self.assertNotIn("EXPORT ONLY", self.document._document[0].get_text())
        reopened = PdfDocument(output)
        try:
            self.assertEqual(reopened.page_count, 2)
            for page in reopened._document:
                self.assertIn("EXPORT ONLY", page.get_text())
            saved, = reopened.watermark_list()
            self.assertEqual(saved["pages"], [0, 1])
            self.assertEqual(saved["text"], "EXPORT ONLY")
            self.assertEqual(saved["spec"]["font"], "宋体")
            self.assertEqual(saved["spec"]["fontsize"], 28)
            self.assertEqual(saved["spec"]["placement"], "上方")
            self.assertFalse(saved["spec"]["overlay"])
            self.assertAlmostEqual(saved["spec"]["opacity"], .6)
        finally:
            reopened.close()

    def test_image_watermark_is_embedded_in_each_extracted_output_page(self):
        image_path = self.root / "logo.png"
        image = pdf.Pixmap(pdf.csRGB, (0, 0, 48, 32), False)
        for y in range(32):
            for x in range(48):
                image.set_pixel(x, y, (220, 40, 60) if x < 24 else (30, 80, 220))
        image.save(image_path)
        output = self.root / "image-watermark.pdf"
        watermark = {
            "label": "导出图样", "text": "", "source_type": "image",
            "image_path": str(image_path), "image_name": image_path.name,
            "image_scale": 35, "opacity": 1, "angle": 0,
            "placement": "居中", "overlay": True,
            "pages": [0, 1], "all_pages": False,
        }
        original = self.document.render_page(1).samples
        self.document.extract_page_outputs([(output, [1, 3])], watermark=watermark)
        image_path.unlink()
        reopened = PdfDocument(output)
        try:
            self.assertEqual(reopened.page_count, 2)
            self.assertNotEqual(reopened.render_page(0).samples, original)
            saved, = reopened.watermark_list()
            self.assertEqual(saved["spec"]["source_type"], "image")
            self.assertEqual(saved["pages"], [0, 1])
            self.assertTrue(saved["spec"]["image_data"])
        finally:
            reopened.close()

    def test_image_only_extraction_flattens_page_and_keeps_source_unchanged(self):
        source_page = self.document._document[1]
        source_page.insert_link({
            "kind": pdf.LINK_URI, "from": pdf.Rect(50, 120, 230, 145),
            "uri": "https://example.invalid/image-only",
        })
        source_page.add_text_annot((60, 170), "Visible note before flattening")
        output = self.root / "image-only.pdf"
        progress_values = []
        self.document.extract_page_outputs(
            [(output, [1, 3])], watermark="IMAGE ONLY",
            image_only=True, image_dpi=144,
            progress_callback=lambda value, total: (
                progress_values.append((value, total)) or True),
        )
        self.assertEqual(progress_values, [
            (1, 6), (2, 6), (3, 6), (4, 6), (5, 6), (6, 6),
        ])
        self.assertEqual(self.document.page_count, 5)
        self.assertFalse(self.document.dirty)
        self.assertFalse(self.document.can_undo)
        with pdf.open(output) as flattened:
            self.assertEqual(flattened.page_count, 2)
            self.assertEqual(flattened.get_toc(simple=True), [[1, "序言", 1], [2, "项目背景", 1]])
            for page in flattened:
                self.assertEqual(page.get_text().strip(), "")
                self.assertTrue(page.get_images(full=True))
                self.assertEqual(page.get_links(), [])
                self.assertEqual(list(page.annots() or []), [])
            self.assertAlmostEqual(flattened[0].rect.width, source_page.rect.width)
            self.assertAlmostEqual(flattened[0].rect.height, source_page.rect.height)

        invalid = self.root / "invalid-image-only.pdf"
        with self.assertRaisesRegex(ValueError, "72 到 300 DPI"):
            self.document.extract_page_outputs(
                [(invalid, [0])], image_only=True, image_dpi=600)
        self.assertFalse(invalid.exists())

    def test_canceling_image_only_extraction_discards_staging_and_preserves_target(self):
        output = self.root / "existing-image-only.pdf"
        original = b"keep existing output"
        output.write_bytes(original)
        progress_values = []

        def cancel_during_copy(value, total):
            progress_values.append((value, total))
            return value < 1

        with self.assertRaisesRegex(InterruptedError, "已取消图片型 PDF 提取"):
            self.document.extract_page_outputs(
                [(output, [0, 1, 2])], overwrite=True, image_only=True,
                progress_callback=cancel_during_copy,
            )
        self.assertEqual(progress_values, [(3, 6)])
        self.assertEqual(output.read_bytes(), original)
        self.assertEqual(self.document.page_count, 5)
        self.assertFalse(self.document.dirty)
        self.assertFalse(any(self.root.glob(".pdf-studio-extract-*.pdf")))

    def test_canceling_regular_extraction_discards_staging_and_preserves_target(self):
        source = self.root / "many-pages.pdf"
        with pdf.open() as raw:
            for number in range(30):
                page = raw.new_page(width=500, height=700)
                page.insert_text((72, 90), f"PAGE {number + 1}", fontsize=18)
            raw.save(source)

        document = PdfDocument(source)
        output = self.root / "existing-regular.pdf"
        original_output = b"keep existing regular extraction"
        original_source = source.read_bytes()
        output.write_bytes(original_output)
        progress_values = []

        def cancel_after_first_chunk(value, total):
            progress_values.append((value, total))
            return value < 25

        try:
            with self.assertRaisesRegex(InterruptedError, "已取消页面提取"):
                document.extract_page_outputs(
                    [(output, list(range(document.page_count)))], overwrite=True,
                    progress_callback=cancel_after_first_chunk,
                )
            self.assertEqual(progress_values, [(25, 30)])
            self.assertEqual(output.read_bytes(), original_output)
            self.assertEqual(source.read_bytes(), original_source)
            self.assertEqual(document.page_count, 30)
            self.assertFalse(document.dirty)
            self.assertFalse(any(self.root.glob(".pdf-studio-extract-*.pdf")))
        finally:
            document.close()

    def test_regular_extraction_copies_large_range_in_chunks_with_navigation(self):
        source = self.root / "chunked-pages.pdf"
        with pdf.open() as raw:
            for number in range(30):
                page = raw.new_page(width=500, height=700)
                page.insert_text((72, 90), f"PAGE {number + 1}", fontsize=18)
            raw[0].insert_link({
                "kind": pdf.LINK_GOTO, "from": pdf.Rect(50, 120, 220, 145),
                "page": 28, "to": pdf.Point(72, 90),
            })
            raw.set_toc([[1, "开篇", 1], [2, "后半部分", 27]])
            raw.save(source)

        document = PdfDocument(source)
        output = self.root / "chunked-output.pdf"
        progress_values = []
        try:
            document.extract_page_outputs(
                [(output, list(range(30)))],
                progress_callback=lambda value, total: (
                    progress_values.append((value, total)) or True),
            )
            self.assertEqual(progress_values, [(25, 30), (30, 30)])
            self.assertEqual(document.page_count, 30)
            self.assertFalse(document.dirty)
            with pdf.open(output) as result:
                self.assertEqual(result.page_count, 30)
                self.assertIn("PAGE 1", result[0].get_text())
                self.assertIn("PAGE 26", result[25].get_text())
                self.assertIn("PAGE 30", result[29].get_text())
                self.assertEqual(result.get_toc(), [[1, "开篇", 1], [2, "后半部分", 27]])
                link, = result[0].get_links()
                self.assertEqual(link["page"], 28)
        finally:
            document.close()

    def test_image_only_extraction_preserves_displayed_rotation_crop_and_pixels(self):
        for number, rotation in enumerate((0, 90, 180, 270)):
            page = self.document._document[number]
            page.set_cropbox(pdf.Rect(20, 30, 480, 670))
            page.set_rotation(rotation)
        output = self.root / "rotated-image-only.pdf"
        self.document.extract_page_outputs(
            [(output, [0, 1, 2, 3])], image_only=True, image_dpi=72)
        with pdf.open(output) as flattened:
            for index, page in enumerate(flattened):
                source = self.document._document[index]
                self.assertEqual(tuple(page.rect), tuple(source.rect))
                self.assertEqual(page.rotation, 0)
                self.assertEqual(page.get_pixmap(alpha=False).samples,
                                 source.get_pixmap(alpha=False).samples)

    def test_disjoint_rotated_pages_keep_links_notes_form_values_and_outline(self):
        raw = self.document._document
        page = raw[1]
        page.insert_link({
            "kind": pdf.LINK_GOTO, "from": pdf.Rect(40, 110, 220, 135),
            "page": 3, "to": pdf.Point(70, 180),
        })
        page.insert_link({
            "kind": pdf.LINK_URI, "from": pdf.Rect(40, 145, 220, 170),
            "uri": "https://example.org/research",
        })
        page.insert_link({
            "kind": pdf.LINK_GOTO, "from": pdf.Rect(40, 180, 220, 205),
            "page": 4, "to": pdf.Point(30, 50),
        })
        page.add_text_annot((45, 230), "保留批注内容")
        field = pdf.Widget()
        field.field_name = "reviewer"
        field.field_type = pdf.PDF_WIDGET_TYPE_TEXT
        field.field_value = "Local tester"
        field.rect = pdf.Rect(40, 260, 220, 290)
        page.add_widget(field)
        page.set_rotation(90)
        raw[3].set_rotation(270)
        # Reload so links and destination coordinates reflect both rotations.
        page = raw.reload_page(page)
        original_links = page.get_links()
        output = self.root / "preserved-objects.pdf"
        self.document.extract_page_outputs([(output, [1, 3])])
        with pdf.open(output) as result:
            self.assertEqual(result.page_count, 2)
            self.assertEqual([p.rotation for p in result], [90, 270])
            links = result[0].get_links()
            self.assertEqual(len(links), 2)
            jump = next(link for link in links if link["kind"] == pdf.LINK_GOTO)
            original_jump = next(link for link in original_links
                                 if link["kind"] == pdf.LINK_GOTO and link["page"] == 3)
            self.assertEqual(jump["page"], 1)
            for actual, expected in zip(jump["from"], original_jump["from"]):
                self.assertAlmostEqual(actual, expected, places=3)
            self.assertLess(abs(jump["to"] - original_jump["to"]), 0.01)
            uri = next(link for link in links if link["kind"] == pdf.LINK_URI)
            self.assertEqual(uri["uri"], "https://example.org/research")
            self.assertEqual(list(result[0].annots())[0].info["content"], "保留批注内容")
            widgets = list(result[0].widgets())
            self.assertEqual(widgets[0].field_value, "Local tester")
            self.assertEqual(result.get_toc(), [[1, "序言", 1], [2, "项目背景", 1]])

    def test_second_output_write_failure_leaves_no_partial_files(self):
        first = self.root / "first.pdf"
        second = self.root / "second.pdf"
        original_save = pdf.Document.save
        writes = 0

        def save_or_fail(document, path, *args, **kwargs):
            nonlocal writes
            writes += 1
            if writes == 2:
                raise OSError("simulated disk failure")
            return original_save(document, path, *args, **kwargs)

        with patch.object(pdf.Document, "save", new=save_or_fail):
            with self.assertRaisesRegex(OSError, "simulated disk failure"):
                self.document.extract_page_outputs([(first, [0]), (second, [1])])
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())
        self.assertFalse(any(self.root.glob(".pdf-studio-*.pdf")))
        self.assertFalse(self.document.dirty)

    def test_multiple_outputs_are_staged_and_bookmark_pages_keep_their_content(self):
        outputs = [
            (self.root / "01-preface.pdf", [1]),
            (self.root / "02-chapter.pdf", [2, 3]),
        ]
        self.document.extract_page_outputs(outputs)
        with pdf.open(outputs[0][0]) as first, pdf.open(outputs[1][0]) as second:
            self.assertEqual(first.page_count, 1)
            self.assertIn("PAGE 2", first[0].get_text())
            self.assertEqual(second.page_count, 2)
            self.assertIn("PAGE 3", second[0].get_text())
            self.assertIn("PAGE 4", second[1].get_text())

    def test_extract_then_delete_is_one_undoable_edit_and_saves_reopenably(self):
        output = self.root / "page-three.pdf"
        saved = self.root / "source-after-extraction.pdf"
        self.document.extract_page_outputs([(output, [2])], delete_source=True)
        self.assertEqual(self.document.page_count, 4)
        self.assertTrue(self.document.can_undo)
        self.assertTrue(self.document.dirty)
        self.document.save(saved)
        with pdf.open(saved) as reopened:
            self.assertEqual(reopened.page_count, 4)
            self.assertNotIn("PAGE 3", "\n".join(page.get_text() for page in reopened))
        with pdf.open(output) as extracted:
            self.assertEqual(extracted.page_count, 1)
            self.assertIn("PAGE 3", extracted[0].get_text())
        self.document.undo()
        self.assertEqual(self.document.page_count, 5)

    def test_failure_while_removing_source_restores_existing_output(self):
        output = self.root / "existing.pdf"
        original = b"previous output must survive"
        output.write_bytes(original)
        with patch.object(self.document, "delete_pages", side_effect=RuntimeError("simulated failure")):
            with self.assertRaisesRegex(RuntimeError, "simulated failure"):
                self.document.extract_page_outputs(
                    [(output, [1])], delete_source=True, overwrite=True
                )
        self.assertEqual(output.read_bytes(), original)
        self.assertEqual(self.document.page_count, 5)
        self.assertFalse(self.document.dirty)
        self.assertFalse(any(self.root.glob(".pdf-studio-*.pdf")))

    def test_existing_output_is_not_overwritten_without_explicit_choice(self):
        output = self.root / "existing.pdf"
        output.write_bytes(b"keep this file")
        with self.assertRaises(FileExistsError):
            self.document.extract_page_outputs([(output, [0])])
        self.assertEqual(output.read_bytes(), b"keep this file")


if __name__ == "__main__":
    unittest.main()
