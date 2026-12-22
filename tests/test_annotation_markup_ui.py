"""Text markup is exercised through the ribbon and actual canvas drags."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QPoint, Qt, QSettings
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QMessageBox

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.annotations_dialog import AnnotationsDialog
from pdf_studio.ui.annotation_properties import AnnotationPropertiesDialog


class AnnotationMarkupUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / "markup.pdf"
        with pdf.open() as raw:
            for rotation in (0, 90, 180, 270):
                page = raw.new_page(width=420, height=600)
                page.insert_text((50, 100), "firstword secondword", fontsize=16)
                page.insert_text((50, 140), "thirdword fourthword", fontsize=16)
                page.set_rotation(rotation)
            raw.save(self.path)
        self.errors = []
        self.old_hook = sys.excepthook
        sys.excepthook = lambda kind, error, trace: self.errors.append(error)
        self.warning = patch.object(QMessageBox, "warning",
                                    side_effect=lambda *args: self.errors.append(args[1:]))
        self.warning.start()
        self.window = MainWindow()
        self.window.show()
        self.window.document = PdfDocument(self.path)
        self.window._rebuild_thumbnails()
        self.window.show_page(0)
        self.window._switch_tab(4)
        QTest.qWait(80)

    def tearDown(self):
        window = self.window
        window._cancel_text_annotation()
        for name in ("_resize_timer", "_continuous_render_timer", "_reading_state_timer",
                     "_thumbnail_timer", "_search_timer", "_recovery_timer"):
            timer = getattr(window, name, None)
            if timer is not None:
                timer.stop()
        document = window.document
        window.document = None
        document.close()
        window.close()
        window.deleteLater()
        self.app.processEvents()
        settings = QSettings("PDF Studio", "PDF Studio")
        settings.remove(MainWindow._reading_state_key(self.path))
        self.warning.stop()
        sys.excepthook = self.old_hook
        self.temp.cleanup()
        self.assertEqual(self.errors, [], "Qt callback or warning failed")

    def button(self, label):
        return next(button for button, text in self.window._ribbon_tools
                    if text == label and button.isVisible())

    def drag(self, start, end, number=0):
        canvas = self.window._canvas_by_page[number]
        def widget(point):
            value = pdf.Point(point) * self.window.document._page(number).rotation_matrix
            origin = canvas.page_origin()
            return QPoint(round(origin.x() + value.x * canvas.scale),
                          round(origin.y() + value.y * canvas.scale))
        first, last = widget(start), widget(end)
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=first)
        QTest.mouseMove(canvas, last, 15)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=last)
        self.app.processEvents()

    def characters(self, number=0, line=0):
        raw = self.window.document._page(number).get_text("rawdict")
        lines = [item for block in raw["blocks"] if block.get("type") == 0
                 for item in block["lines"]]
        return lines[line]["spans"][0]["chars"]

    def endpoints(self, number=0):
        chars = self.characters(number)
        # Only characters 2 through 5 within the first word. Same-height
        # endpoints reproduce ordinary highlighting without a region box.
        return pdf.Point(chars[2]["bbox"][0], 95), pdf.Point(chars[5]["bbox"][2], 95)

    def test_all_text_markup_buttons_accept_horizontal_partial_word_drag(self):
        document = self.window.document
        for label, kind in (("高亮文本", "Highlight"), ("下划线", "Underline"),
                            ("删除线", "StrikeOut"), ("替换符", "StrikeOut")):
            with self.subTest(tool=label):
                button = self.button(label)
                with patch.object(QInputDialog, "getMultiLineText", return_value=("改为新词", True)):
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.assertTrue(button.isChecked())
                self.drag(*self.endpoints())
                page = document._page(0)
                annotation = next(page.annots())
                self.assertEqual(annotation.type[1], kind)
                vertices = annotation.vertices
                chars = self.characters()
                self.assertAlmostEqual(min(point[0] for point in vertices), chars[2]["bbox"][0], delta=1.5)
                self.assertAlmostEqual(max(point[0] for point in vertices), chars[5]["bbox"][2], delta=1.5)
                if label == "替换符":
                    self.assertEqual(annotation.info["content"], "改为新词")
                self.assertTrue(button.isChecked())
                QTest.mouseClick(self.window.header_undo_button, Qt.MouseButton.LeftButton)
                self.assertEqual(document.annotation_list(), [])
                QTest.mouseClick(self.window.header_redo_button, Qt.MouseButton.LeftButton)
                self.assertEqual(len(document.annotation_list()), 1)
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.assertFalse(button.isChecked())
                document.undo()
                self.window._after_edit()

    def test_reverse_multiline_drag_follows_text_and_persists(self):
        document = self.window.document
        first = self.characters()
        second = self.characters(line=1)
        start = pdf.Point(second[4]["bbox"][2], 135)
        end = pdf.Point(first[4]["bbox"][0], 95)
        QTest.mouseClick(self.button("高亮文本"), Qt.MouseButton.LeftButton)
        self.drag(start, end)
        page = document._page(0)
        annotation = next(page.annots())
        vertices = annotation.vertices
        self.assertEqual(len(vertices), 8)
        self.assertAlmostEqual(vertices[0][0], first[4]["bbox"][0], delta=1.5)
        self.assertAlmostEqual(vertices[1][0], first[-1]["bbox"][2], delta=1.5)
        self.assertAlmostEqual(vertices[4][0], second[0]["bbox"][0], delta=1.5)
        self.assertAlmostEqual(vertices[5][0], second[4]["bbox"][2], delta=1.5)
        output = Path(self.temp.name) / "saved.pdf"
        document.save(output)
        with pdf.open(output) as reopened:
            page = reopened[0]
            self.assertEqual(next(page.annots()).vertices, vertices)
            self.assertIn("firstword secondword", page.get_text())

    def test_text_drag_works_on_each_page_rotation(self):
        for number in range(4):
            with self.subTest(rotation=number * 90):
                self.window.cancel_tool()
                self.window.show_page(number)
                QTest.qWait(40)
                QTest.mouseClick(self.button("下划线"), Qt.MouseButton.LeftButton)
                self.drag(*self.endpoints(number), number=number)
                page = self.window.document._page(number)
                self.assertEqual([annotation.type[1] for annotation in page.annots() or ()], ["Underline"])

    def test_empty_area_does_not_add_history_or_annotations(self):
        document = self.window.document
        QTest.mouseClick(self.button("高亮文本"), Qt.MouseButton.LeftButton)
        with patch.object(QMessageBox, "warning", return_value=QMessageBox.StandardButton.Ok):
            self.drag((100, 300), (180, 300))
        self.assertEqual(document.annotation_list(), [])
        self.assertFalse(document.can_undo)
        self.assertTrue(self.button("高亮文本").isChecked())

    def test_drag_previews_character_selection_before_commit_and_escape_clears_it(self):
        QTest.mouseClick(self.button("高亮文本"), Qt.MouseButton.LeftButton)
        canvas = self.window._canvas_by_page[0]
        first, last = self.endpoints()
        origin = canvas.page_origin()
        def widget(point):
            return QPoint(round(origin.x() + point.x * canvas.scale),
                          round(origin.y() + point.y * canvas.scale))
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=widget(first))
        QTest.mouseMove(canvas, widget(last), 20)
        self.assertEqual(len(canvas.markup_quads), 1)
        self.assertEqual(self.window.document.annotation_list(), [])
        self.assertFalse(self.window.document.can_undo)
        quad = canvas.markup_quads[0]
        self.assertAlmostEqual(quad.ul.x, first.x, delta=1.5)
        self.assertAlmostEqual(quad.ur.x, last.x, delta=1.5)
        QTest.keyClick(canvas, Qt.Key.Key_Escape)
        self.assertEqual(canvas.markup_quads, [])
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=widget(last))
        self.assertEqual(self.window.document.annotation_list(), [])

    def test_markup_survives_continuous_reading_lazy_page_creation(self):
        self.window.set_view_mode("continuous")
        QTest.mouseClick(self.button("高亮文本"), Qt.MouseButton.LeftButton)
        self.window.scroll.verticalScrollBar().setValue(self.window._continuous_page_tops[3])
        QTest.qWait(180)
        self.assertEqual(self.window._canvas_by_page[3].mode, "markup")
        self.drag(*self.endpoints(3), number=3)
        entries = self.window.document.annotation_list()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["page"], 3)
        self.assertEqual(entries[0]["kind"], "Highlight")
        self.assertTrue(self.button("高亮文本").isChecked())

    def test_area_highlight_rectangle_and_ellipse_have_persistent_state(self):
        for label, kind in (("区域高亮", "Square"), ("矩形框", "Square"), ("椭圆", "Circle")):
            with self.subTest(tool=label):
                button = self.button(label)
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.drag((80, 180), (190, 230))
                page = self.window.document._page(0)
                annotation = next(page.annots())
                self.assertEqual(annotation.type[1], kind)
                if label == "区域高亮":
                    self.assertTrue(annotation.colors["fill"])
                    self.assertLess(annotation.opacity, 1)
                self.assertTrue(button.isChecked())
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.assertFalse(button.isChecked())
                QTest.mouseClick(self.window.header_undo_button, Qt.MouseButton.LeftButton)
                self.assertEqual(self.window.document.annotation_list(), [])

    def test_freetext_and_caret_commit_then_global_undo_and_save(self):
        QTest.mouseClick(self.button("文字批注"), Qt.MouseButton.LeftButton)
        self.drag((60, 200), (300, 300))
        draft = self.window._active_text_annotation
        self.assertIsNotNone(draft)
        draft.editor.setPlainText("Review comment")
        QTest.mouseClick(draft.confirm_button, Qt.MouseButton.LeftButton)
        self.assertIsNone(self.window._active_text_annotation)
        self.assertEqual(self.window.document.annotation_list()[0]["kind"], "FreeText")
        QTest.mouseClick(self.window.header_undo_button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.document.annotation_list(), [])
        QTest.mouseClick(self.window.header_redo_button, Qt.MouseButton.LeftButton)
        with patch.object(QInputDialog, "getMultiLineText", return_value=("建议补充", True)):
            QTest.mouseClick(self.button("插入符"), Qt.MouseButton.LeftButton)
        self.drag((80, 110), (80, 110))
        self.assertEqual([item["kind"] for item in self.window.document.annotation_list()],
                         ["FreeText", "Caret"])
        output = Path(self.temp.name) / "comments-saved.pdf"
        self.window.document.save(output)
        reopened = PdfDocument(output)
        try:
            entries = reopened.annotation_list()
            self.assertEqual([item["content"] for item in entries], ["Review comment", "建议补充"])
        finally:
            reopened.close()

    def test_visibility_and_manager_delete_are_connected_to_the_document(self):
        self.window.document.annotate(0, "rectangle", rect=(80, 200, 190, 240))
        self.window._after_edit()
        button = self.button("批注显示")
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertFalse(self.window.annotations_visible)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertTrue(self.window.annotations_visible)
        def manage(dialog):
            self.assertIsInstance(dialog, AnnotationsDialog)
            QTest.mouseClick(dialog.select_visible, Qt.MouseButton.LeftButton)
            QTest.mouseClick(dialog.remove, Qt.MouseButton.LeftButton)
            self.assertEqual(dialog.listing.count(), 0)
            return QDialog.DialogCode.Rejected
        with patch.object(AnnotationsDialog, "exec", manage), \
                patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            QTest.mouseClick(self.button("批注管理"), Qt.MouseButton.LeftButton)
        self.assertEqual(self.window.document.annotation_list(), [])
        QTest.mouseClick(self.window.header_undo_button, Qt.MouseButton.LeftButton)
        self.assertEqual(len(self.window.document.annotation_list()), 1)

    def test_default_style_width_and_fill_can_be_changed_and_applied(self):
        def configure(dialog):
            self.assertTrue(dialog.width.isEnabled())
            self.assertTrue(dialog.fill_enabled.isEnabled())
            dialog.width.setValue(4)
            dialog.fill_enabled.setChecked(True)
            self.assertTrue(dialog.fill_button.isEnabled())
            dialog.author.setText("Reviewer")
            dialog.opacity.setValue(60)
            return QDialog.DialogCode.Accepted
        with patch.object(AnnotationPropertiesDialog, "exec", configure):
            QTest.mouseClick(self.button("批注样式"), Qt.MouseButton.LeftButton)
        QTest.mouseClick(self.button("矩形框"), Qt.MouseButton.LeftButton)
        self.drag((70, 180), (210, 260))
        page = self.window.document._page(0)
        annotation = next(page.annots())
        self.assertAlmostEqual(annotation.border["width"], 4)
        self.assertTrue(annotation.colors["fill"])
        self.assertAlmostEqual(annotation.opacity, .6, delta=.01)
        self.assertEqual(annotation.info["title"], "Reviewer")

    def test_edit_mode_can_select_and_move_rectangle_annotation(self):
        document = self.window.document
        document.annotate(0, "rectangle", rect=(80, 180, 190, 240))
        self.window._after_edit()
        self.assertTrue(self.window.edit_content())
        canvas = self.window._canvas_by_page[0]
        entry = document.annotation_list()[0]
        rect = entry["rect"]
        origin = canvas.page_origin()

        def widget(point):
            value = pdf.Point(point) * self.window.document._page(0).rotation_matrix
            return QPoint(round(origin.x() + value.x * canvas.scale),
                          round(origin.y() + value.y * canvas.scale))

        center = pdf.Point((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=widget(center))
        self.assertIsNotNone(canvas.annotation_selection)
        self.assertEqual(canvas.annotation_selection["xref"], entry["xref"])
        moved_center = center + (35, 24)
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=widget(center))
        QTest.mouseMove(canvas, widget(moved_center), 20)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=widget(moved_center))
        self.app.processEvents()
        moved = document.annotation_list()[0]["rect"]
        self.assertAlmostEqual(moved.x0, rect.x0 + 35, delta=2)
        self.assertAlmostEqual(moved.y0, rect.y0 + 24, delta=2)
        self.assertTrue(document.can_undo)
        document.undo()
        self.assertAlmostEqual(document.annotation_list()[0]["rect"].x0, rect.x0, delta=2)

    def test_edit_mode_moves_rectangle_using_display_coordinates_on_rotated_page(self):
        document = self.window.document
        number = 1
        document.annotate(number, "rectangle", rect=(80, 180, 190, 240))
        self.window._after_edit()
        self.window.show_page(number)
        self.assertTrue(self.window.edit_content())
        canvas = self.window._canvas_by_page[number]
        entry = next(item for item in document.annotation_list() if item["page"] == number)
        rect = entry["rect"]
        display = document.display_rect(number, rect)
        origin = canvas.page_origin()

        def widget(point):
            return QPoint(round(origin.x() + point.x * canvas.scale),
                          round(origin.y() + point.y * canvas.scale))

        center = pdf.Point((display.x0 + display.x1) / 2, (display.y0 + display.y1) / 2)
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=widget(center))
        moved_center = center + (22, 17)
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=widget(center))
        QTest.mouseMove(canvas, widget(moved_center), 20)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=widget(moved_center))
        moved = next(item for item in document.annotation_list() if item["page"] == number)["rect"]
        expected = document.page_rect(number, pdf.Rect(display) + (22, 17, 22, 17))
        self.assertAlmostEqual(moved.x0, expected.x0, delta=2)
        self.assertAlmostEqual(moved.y0, expected.y0, delta=2)


if __name__ == "__main__":
    unittest.main()
