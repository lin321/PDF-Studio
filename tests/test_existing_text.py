"""Safe editing of foreign PDF text, including backgrounds and UI submission."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow, TextObjectDialog


class ExistingTextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def make_source(self, image=False, indirect_annots=False, rotation=0):
        path = self.root / f"text-{image}-{indirect_annots}-{rotation}.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=500, height=400)
            page.draw_rect(page.rect, fill=(.3, .7, .9), color=None)
            if image:
                background = pdf.Pixmap(pdf.csRGB, (0, 0, 100, 80), False)
                for y in range(background.height):
                    for x in range(background.width):
                        background.set_pixel(x, y, (50 + x, 80 + y, 200))
                page.insert_image(page.rect, pixmap=background)
            page.insert_text((60, 150), "Adjacent text stays", fontsize=12)
            page.insert_text((310, 100.25), "Right neighbor", fontsize=12)
            page.set_rotation(rotation)
            without_target = page.get_pixmap(annots=False)
            page.insert_text((60, 100.25), "Original colorful title", fontsize=18.25,
                             color=(.8, .1, .2))
            target = page.search_for("Original colorful title")[0]
            page.insert_link({"kind": pdf.LINK_URI, "from": target,
                              "uri": "https://example.invalid/local-research"})
            page.add_highlight_annot(target)
            page.add_text_annot(pdf.Point(300, 170), "Keep review note")
            widget = pdf.Widget()
            widget.field_type = pdf.PDF_WIDGET_TYPE_TEXT
            widget.field_name = "reviewer"
            widget.field_value = "Local reviewer"
            widget.rect = pdf.Rect(60, 210, 240, 240)
            page.add_widget(widget)
            if indirect_annots:
                kind, contents = raw.xref_get_key(page.xref, "Annots")
                self.assertEqual(kind, "array")
                array = raw.get_new_xref()
                raw.update_object(array, contents)
                raw.xref_set_key(page.xref, "Annots", f"{array} 0 R")
            raw.save(path)
        return path, without_target

    def open_document(self, path):
        document = PdfDocument(path)
        self.addCleanup(document.close)
        return document

    @staticmethod
    def target(document):
        return next((index, span) for index, span in enumerate(document.editable_text_spans(0))
                    if span["text"] == "Original colorful title")

    @staticmethod
    def pdf_objects(document):
        raw = document._document
        return [(raw.xref_object(xref), raw.xref_stream(xref) if raw.xref_is_stream(xref) else None)
                for xref in range(1, raw.xref_length())]

    def assert_retained_objects(self, document, original_annotations):
        page = document._document[0]
        self.assertEqual([(item["kind"], tuple(item["from"]), item["uri"])
                          for item in page.get_links()], original_annotations[0])
        self.assertEqual([(a.type, a.info["content"]) for a in page.annots()],
                         original_annotations[1])
        self.assertEqual([(w.field_name, w.field_value) for w in page.widgets()],
                         [("reviewer", "Local reviewer")])

    def test_replace_preserves_background_baseline_links_annotations_and_saved_result(self):
        for image, indirect in [(False, False), (True, True)]:
            with self.subTest(image=image, indirect=indirect):
                path, expected_background = self.make_source(image, indirect)
                document = self.open_document(path)
                index, span = self.target(document)
                page = document._document[0]
                original = page.get_pixmap(annots=False)
                annotations = ([(a["kind"], tuple(a["from"]), a["uri"]) for a in page.get_links()],
                               [(a.type, a.info["content"]) for a in page.annots()])
                document.replace_text_span(0, index, "New title")
                changed = next(s for s in document.editable_text_spans(0) if s["text"] == "New title")
                self.assertEqual(changed["origin"], span["origin"])
                self.assertEqual(changed["size"], 18.25)
                self.assertEqual(changed["color"], span["color"])
                self.assert_retained_objects(document, annotations)
                after = document._document[0].get_pixmap(annots=False)
                # Everything to the right of the shorter new title, including
                # the removed old glyphs, must exactly match the bare background.
                for y in range(70, 120):
                    start, end = (y * after.width + 160) * 3, (y * after.width + 300) * 3
                    self.assertEqual(after.samples[start:end], expected_background.samples[start:end])
                for clip in [pdf.Rect(0, 0, 500, 70), pdf.Rect(0, 120, 500, 400),
                             pdf.Rect(300, 70, 500, 120)]:
                    self.assertEqual(document._document[0].get_pixmap(clip=clip).samples,
                                     self.render_source_clip(path, clip))
                self.assertTrue(document.dirty)
                document.undo()
                self.assertFalse(document.can_undo)
                self.assertFalse(document.dirty)
                self.assertEqual(document._document[0].get_pixmap(annots=False).samples, original.samples)
                document.redo()
                document.save()
                reopened = self.open_document(path)
                self.assertIn("New title", reopened._document[0].get_text())
                self.assertNotIn("Original colorful title", reopened._document[0].get_text())
                self.assert_retained_objects(reopened, annotations)
                self.assertEqual(reopened._document[0].get_pixmap(annots=False).samples, after.samples)

    @staticmethod
    def render_source_clip(path, clip):
        with pdf.open(path) as raw:
            return raw[0].get_pixmap(clip=clip).samples

    def test_delete_reveals_exact_color_and_image_backgrounds(self):
        for image in (False, True):
            with self.subTest(image=image):
                path, expected = self.make_source(image)
                document = self.open_document(path)
                index, _ = self.target(document)
                document.delete_text_span(0, index)
                # Compare only above the form, which was added after the baseline.
                after = document._document[0].get_pixmap(annots=False)
                self.assertEqual(after.samples[:200 * after.stride], expected.samples[:200 * expected.stride])
                self.assertIn("Adjacent text stays", document._document[0].get_text())
                document.undo()
                self.assertIn("Original colorful title", document._document[0].get_text())

    def test_preview_matches_application_without_mutating_source_or_history(self):
        path, _ = self.make_source(True, True, rotation=90)
        document = self.open_document(path)
        index, _ = self.target(document)
        before_objects = self.pdf_objects(document)
        before, after = document.preview_text_span_replacement(0, index, "Preview", 17.5, (.1, .2, .3))
        self.assertNotEqual(before.samples, after.samples)
        self.assertEqual(self.pdf_objects(document), before_objects)
        self.assertFalse(document.dirty)
        self.assertFalse(document.can_undo)
        document.replace_text_span(0, index, "Preview", 17.5, (.1, .2, .3))
        self.assertEqual(document._document[0].get_pixmap(
            matrix=pdf.Matrix(2, 2), clip=pdf.Rect(after.irect) / pdf.Matrix(2, 2),
            alpha=False, annots=False).samples,
            after.samples)

    def test_unsafe_text_is_rejected_without_document_or_history_changes(self):
        for scenario, message in [("overlap", "重叠"), ("rotate", "旋转"),
                                  ("opacity", "透明"), ("stroke", "描边"),
                                  ("cover", "覆盖"), ("redact", "涂黑")]:
            with self.subTest(scenario=scenario):
                path = self.root / f"unsafe-{scenario}.pdf"
                with pdf.open() as raw:
                    page = raw.new_page(width=500, height=400)
                    options = {"rotate": 90} if scenario == "rotate" else {}
                    if scenario == "opacity":
                        options["fill_opacity"] = .5
                    if scenario == "stroke":
                        options["render_mode"] = 1
                    origin = (90, 300) if scenario == "rotate" else (90, 150)
                    page.insert_text(origin, "Original colorful title", fontsize=18.25, **options)
                    if scenario == "overlap":
                        page.insert_text((92, 150), "overlap", fontsize=10)
                    if scenario == "cover":
                        page.draw_rect(pdf.Rect(90, 130, 100, 155), fill=(1, 1, 1), color=None)
                    if scenario == "redact":
                        page.add_redact_annot(pdf.Rect(350, 300, 380, 330))
                    raw.save(path)
                document = self.open_document(path)
                index, _ = self.target(document)
                objects = self.pdf_objects(document)
                for operation in (document.replace_text_span, document.preview_text_span_replacement):
                    with self.assertRaisesRegex(ValueError, message):
                        operation(0, index, "Short")
                self.assertEqual(self.pdf_objects(document), objects)
                self.assertFalse(document.dirty)
                self.assertFalse(document.can_undo)

    def test_invalid_input_does_not_mutate_or_clear_redo(self):
        path, _ = self.make_source()
        document = self.open_document(path)
        index, _ = self.target(document)
        document.replace_text_span(0, index, "Short")
        document.undo()
        for text, size, color, message in [("Long text " * 30, 18.25, None, "超出"),
                                           ("Two\nlines", 12, None, "单行"),
                                           ("Short", 3, None, "字号"),
                                           ("Short", 12, (2, 0, 0), "颜色"),
                                           ("中文", 12, None, "字形")]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                document.replace_text_span(0, index, text, size, color)
        self.assertFalse(document.dirty)
        self.assertFalse(document.can_undo)
        self.assertTrue(document.can_redo)
        document.redo()
        self.assertIn("Short", document._document[0].get_text())

    def test_courier_italic_replacement_keeps_italic_style(self):
        path = self.root / "italic.pdf"
        with pdf.open() as raw:
            page = raw.new_page()
            page.insert_text((60, 100), "Monospaced original", fontname="coit", fontsize=18)
            raw.save(path)
        document = self.open_document(path)
        document.replace_text_span(0, 0, "Short")
        span = document.editable_text_spans(0)[0]
        self.assertTrue(span["flags"] & 2)
        self.assertFalse(span["flags"] & 16)
        self.assertEqual(span["origin"], (60, 100))

    def test_dialog_debounce_overflow_cancel_and_final_validation(self):
        path, _ = self.make_source(True)
        document = self.open_document(path)
        index, span = self.target(document)
        dialog = TextObjectDialog(None, span, document, 0, index)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        save = dialog.buttons.button(QDialogButtonBox.StandardButton.Save)
        self.assertTrue(save.isEnabled())
        self.assertEqual(dialog.font_size.value(), 18.25)
        self.assertFalse(dialog.before_preview.pixmap().isNull())
        self.assertFalse(dialog.after_preview.pixmap().isNull())
        dialog.text.setText("Too long " * 40)
        self.assertFalse(save.isEnabled())
        dialog.accept()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        self.assertTrue(dialog.isVisible())
        self.assertIn("超出", dialog.validation.text())
        self.assertEqual(dialog.text.text(), "Too long " * 40)
        dialog.text.setText("Short")
        QTest.qWait(180)
        self.assertTrue(save.isEnabled())
        self.assertFalse(document.dirty)
        dialog.text.setText("Pending")
        dialog.reject()
        self.assertFalse(dialog.preview_timer.isActive())
        self.assertFalse(document.can_undo)

    def test_main_window_edits_text_above_background_image_and_saves(self):
        path, _ = self.make_source(True)
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        def close_window():
            if window.document:
                window.document.close()
                window.document = None
            window.close()
        self.addCleanup(close_window)
        with patch.object(window, "_recovery_directory", return_value=self.root / "recovery"):
            self.assertTrue(window._open_path(path))
            window.edit_content()
            entered = []
            def edit_dialog(dialog):
                entered.append(dialog)
                dialog.show()
                dialog.text.selectAll()
                QTest.keyClicks(dialog.text, "UI title")
                QTest.qWait(180)
                QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save),
                                 Qt.MouseButton.LeftButton)
                return dialog.result()
            with patch.object(TextObjectDialog, "exec", edit_dialog):
                window._edit_object_at((100, 94), 0)
            self.assertEqual(len(entered), 1)
            self.assertIn("UI title", window.document._document[0].get_text())
            self.assertNotIn("Original colorful title", window.document._document[0].get_text())
            window.undo()
            self.assertIn("Original colorful title", window.document._document[0].get_text())
            window.redo()
            window.save_pdf()
            with pdf.open(path) as raw:
                self.assertIn("UI title", raw[0].get_text())
                self.assertEqual(len(raw[0].get_links()), 1)
            self.assertFalse(window.document.dirty)

    def test_image_painted_above_text_remains_selectable(self):
        path, _ = self.make_source(True)
        document = self.open_document(path)
        page = document._document[0]
        image = document.image_objects(0)[0]
        page.insert_image(page.rect, xref=image["xref"])
        window = MainWindow()
        window.document = document
        self.addCleanup(window.deleteLater)
        self.addCleanup(lambda: setattr(window, "document", None))
        window._tool_mode = "edit"
        with patch.object(TextObjectDialog, "exec") as edit_dialog:
            window._edit_object_at((100, 94), 0)
        edit_dialog.assert_not_called()
        self.assertIn("图片已选中", window.status_message.text())


if __name__ == "__main__":
    unittest.main()
