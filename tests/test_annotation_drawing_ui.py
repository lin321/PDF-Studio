"""Annotation placement follows directed drags and page clicks from the ribbon."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from contextlib import closing
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow


class AnnotationDrawingUITest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "drawing.pdf"
        with pdf.open() as raw:
            for rotation in (0, 90, 180, 270):
                page = raw.new_page(width=420, height=600)
                page.set_rotation(rotation)
            raw.save(self.source)
        self.window = MainWindow()
        self.window.resize(1440, 900)
        self.window.show()
        self.window.document = PdfDocument(self.source)
        self.window._rebuild_thumbnails()
        self.window.set_view_mode("single")
        self.window.show_page(0)
        self.window._switch_tab(4)
        QTest.qWait(50)

    def tearDown(self):
        window = self.window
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
        self.temp.cleanup()

    def activate(self, label):
        self.window._switch_tab(4)
        button = next(button for button, text in self.window._ribbon_tools
                      if text == label and button.isVisible())
        with patch("pdf_studio.ui.main_window.QInputDialog.getMultiLineText",
                   return_value=("Review this location", True)):
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertTrue(button.isChecked(), label)
        return button

    @staticmethod
    def widget_point(canvas, point):
        origin = canvas.page_origin()
        return QPoint(round(origin.x() + point[0] * canvas.scale),
                      round(origin.y() + point[1] * canvas.scale))

    def draw(self, start, end, number=0):
        canvas = self.window._canvas_by_page[number]
        a, b = self.widget_point(canvas, start), self.widget_point(canvas, end)
        origin = canvas.page_origin()
        expected = [self.window.document.page_point(number,
                    ((point.x() - origin.x()) / canvas.scale,
                     (point.y() - origin.y()) / canvas.scale)) for point in (a, b)]
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=a)
        QTest.mouseMove(canvas, b, 20)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=b)
        self.app.processEvents()
        return expected

    def annotations(self, number=0, document=None):
        page = (document or self.window.document)._page(number)
        return [dict(kind=item.type[1], vertices=item.vertices,
                     ends=item.line_ends, rect=tuple(item.rect),
                     content=item.info.get("content")) for item in page.annots() or []]

    def assert_endpoints(self, annotation, expected):
        self.assertEqual(annotation["kind"], "Line")
        self.assertEqual(len(annotation["vertices"]), 2)
        for actual, point in zip(annotation["vertices"], expected):
            self.assertAlmostEqual(actual[0], point.x, delta=.01)
            self.assertAlmostEqual(actual[1], point.y, delta=.01)

    def test_horizontal_and_vertical_lines_repeat_undo_redo_and_reopen(self):
        button = self.activate("直线")
        for start, end in (((80, 120), (260, 120)), ((140, 240), (140, 100))):
            expected = self.draw(start, end)
            self.assert_endpoints(self.annotations()[-1], expected)
            self.assertEqual(self.window._tool_mode, "line")
            self.assertTrue(button.isChecked())
        self.assertEqual(len(self.annotations()), 2)
        QTest.mouseClick(self.window.header_undo_button, Qt.MouseButton.LeftButton)
        self.assertEqual(len(self.annotations()), 1)
        QTest.mouseClick(self.window.header_redo_button, Qt.MouseButton.LeftButton)
        self.assertEqual(len(self.annotations()), 2)
        output = self.root / "lines-saved.pdf"
        self.window.document.save(output)
        with closing(PdfDocument(output)) as reopened:
            self.assertEqual(len(self.annotations(document=reopened)), 2)
            self.assert_endpoints(self.annotations(document=reopened)[-1], expected)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertFalse(button.isChecked())
        self.assertEqual(self.window._tool_mode, "select")

    def test_arrow_keeps_drag_direction_including_reverse_and_axis_aligned(self):
        self.activate("箭头")
        for start, end in (((280, 250), (100, 100)), ((100, 250), (280, 100)),
                           ((280, 100), (100, 250)), ((100, 100), (280, 250)),
                           ((280, 120), (100, 120)), ((100, 250), (100, 100))):
            with self.subTest(start=start, end=end):
                expected = self.draw(start, end)
                annotation = self.annotations()[-1]
                self.assert_endpoints(annotation, expected)
                self.assertEqual(annotation["ends"], (0, 4))
        self.assertEqual(len(self.annotations()), 6)

    def test_large_document_annotation_keeps_thumbnail_items_and_canvas(self):
        path = self.root / "large-annotation.pdf"
        with pdf.open() as raw:
            for number in range(900):
                raw.new_page(width=595, height=842).insert_text(
                    (55, 65), f"Annotation fixture page {number + 1}")
            raw.save(path)
        self.window.document.close()
        self.window.document = PdfDocument(path)
        self.window._rebuild_thumbnails()
        self.window.show_page(449)
        canvas = self.window.canvas
        thumbnail_count = self.window.thumbnails.count()
        self.activate("箭头")

        with patch.object(self.window, "_rebuild_thumbnails",
                          wraps=self.window._rebuild_thumbnails) as rebuild:
            self.draw((80, 120), (260, 180), number=449)

        self.assertEqual(rebuild.call_count, 0)
        self.assertEqual(self.window.thumbnails.count(), thumbnail_count)
        self.assertIs(self.window.canvas, canvas)
        self.assertEqual(len(self.annotations(449)), 1)
        self.assertEqual(self.window._workspace_key,
                         self.window._workspace_signature())
        self.window.document.undo()
        self.window._after_edit()
        self.assertEqual(self.annotations(449), [])
        self.window.document.redo()
        self.window._after_edit()
        self.assertEqual(len(self.annotations(449)), 1)

    def test_annotation_only_invalidates_edited_page_render_in_spread(self):
        self.window.set_view_mode("double")
        self.window.show_page(0)
        untouched_keys = [key for key in self.window._render_cache if key[0] == 1]
        self.assertTrue(untouched_keys)
        self.activate("箭头")
        self.window._thumbnail_timer.stop()

        with patch.object(self.window, "_schedule_thumbnail_render"), \
             patch.object(self.window.document, "render_page",
                          wraps=self.window.document.render_page) as render:
            self.draw((80, 120), (260, 180))

        self.assertEqual([call.args[0] for call in render.call_args_list], [0])
        self.assertTrue(any(key[0] == 1 for key in self.window._render_cache))

    def test_rectangle_and_ellipse_preview_match_final_shape(self):
        for number, (label, mode, annotation_kind) in enumerate((
                ("矩形框", "rectangle", "Square"),
                ("椭圆", "ellipse", "Circle"))):
            with self.subTest(shape=label):
                self.activate(label)
                self.window.show_page(number)
                canvas = self.window._canvas_by_page[number]
                # Reverse drag must normalize the preview and saved bounds.
                a = self.widget_point(canvas, (260, 250))
                b = self.widget_point(canvas, (80, 90))
                QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=a)
                QTest.mouseMove(canvas, b, 20)
                self.app.processEvents()
                preview = canvas.grab().toImage()
                left, right = sorted((a.x(), b.x()))
                top, bottom = sorted((a.y(), b.y()))
                corner = preview.pixelColor(left, top)
                center = preview.pixelColor((left + right) // 2, (top + bottom) // 2)
                self.assertGreater(center.red() + center.green() + center.blue(), 500)
                if mode == "ellipse":
                    self.assertGreater(corner.green(), 180, "椭圆预览角落应保持页面底色")
                    self.assertGreater(corner.blue(), 180)
                else:
                    self.assertGreater(corner.red(), corner.blue() + 25,
                                       "矩形预览应使用红色批注轮廓")

                QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=b)
                self.app.processEvents()
                annotation = self.annotations(number)[-1]
                self.assertEqual(annotation["kind"], annotation_kind)
                self.assertGreater(annotation["rect"][2], annotation["rect"][0])
                self.assertGreater(annotation["rect"][3], annotation["rect"][1])
                self.assertEqual(self.window._tool_mode, mode)
                self.assertTrue(next(button for button, text in self.window._ribbon_tools
                                     if text == label).isChecked())

    def test_shape_preview_uses_the_selected_annotation_style(self):
        style = {"stroke": (.1, .3, .9), "fill": None,
                 "opacity": .6, "width": 3.0, "author": "Review"}
        with patch("pdf_studio.ui.main_window.AnnotationPropertiesDialog") as dialog_type:
            dialog = dialog_type.return_value
            dialog.exec.return_value = QDialog.DialogCode.Accepted
            dialog.values.return_value = style
            self.window.annotation_defaults()

        self.activate("矩形框")
        canvas = self.window._canvas_by_page[0]
        a = self.widget_point(canvas, (80, 90))
        b = self.widget_point(canvas, (260, 250))
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=a)
        QTest.mouseMove(canvas, b, 20)
        self.app.processEvents()
        preview = canvas.grab().toImage()
        color = preview.pixelColor((a.x() + b.x()) // 2, a.y())
        self.assertGreater(color.blue(), color.red(), "预览轮廓应采用设置的蓝色")
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=b)
        annotation = self.window.document.annotation_list()[-1]
        saved_style = self.window.document.annotation_properties(
            annotation["page"], annotation["xref"])
        for actual, expected in zip(saved_style["stroke"], style["stroke"]):
            self.assertAlmostEqual(actual, expected, delta=.01)
        self.assertAlmostEqual(saved_style["opacity"], style["opacity"], delta=.02)

    def test_shapes_clamp_at_page_edges_and_keep_rotated_page_coordinates(self):
        self.activate("矩形框")
        for number in range(4):
            with self.subTest(rotation=number * 90):
                self.window.show_page(number)
                canvas = self.window._canvas_by_page[number]
                origin = canvas.page_origin()
                # Start on-page and drag beyond the bottom-right page edge.
                a = self.widget_point(canvas, (70, 80))
                start = ((a.x() - origin.x()) / canvas.scale,
                         (a.y() - origin.y()) / canvas.scale)
                end = (canvas._page_size.width() / canvas.scale,
                       canvas._page_size.height() / canvas.scale)
                expected = self.window.document.page_rect(
                    number, (start[0], start[1], end[0], end[1]))
                b = QPoint(round(origin.x() + canvas._page_size.width() + 50),
                           round(origin.y() + canvas._page_size.height() + 50))
                QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=a)
                QTest.mouseMove(canvas, b, 20)
                QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=b)
                self.app.processEvents()
                annotation = self.annotations(number)[-1]
                self.assertEqual(annotation["kind"], "Square")
                for actual, wanted in zip(annotation["rect"], expected):
                    self.assertAlmostEqual(actual, wanted, delta=2.5)
                self.assertEqual(self.window._tool_mode, "rectangle")

        # A drag beginning in the page margin must not add an annotation.
        self.window.show_page(0)
        count = len(self.annotations(0))
        canvas = self.window._canvas_by_page[0]
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=QPoint(3, 3))
        QTest.mouseMove(canvas, self.widget_point(canvas, (130, 140)), 20)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton,
                           pos=self.widget_point(canvas, (130, 140)))
        self.assertEqual(len(self.annotations(0)), count)

    def test_rotated_pages_keep_displayed_line_endpoints(self):
        self.activate("箭头")
        expected_by_page = {}
        for number in range(4):
            with self.subTest(rotation=number * 90):
                self.window.show_page(number)
                expected = self.draw((260, 200), (90, 120), number)
                self.assert_endpoints(self.annotations(number)[-1], expected)
                expected_by_page[number] = expected
        output = self.root / "rotated-arrows.pdf"
        self.window.document.save(output)
        with closing(PdfDocument(output)) as reopened:
            for number, expected in expected_by_page.items():
                self.assert_endpoints(self.annotations(number, reopened)[-1], expected)

    def test_click_and_page_margin_do_not_create_zero_length_lines(self):
        button = self.activate("直线")
        canvas = self.window._canvas_by_page[0]
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton,
                         pos=self.widget_point(canvas, (120, 120)))
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=QPoint(3, 3))
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton,
                           pos=self.widget_point(canvas, (120, 120)))
        self.assertEqual(self.annotations(), [])
        self.assertFalse(self.window.document.can_undo)
        self.assertTrue(button.isChecked())
        QTest.keyClick(canvas, Qt.Key.Key_Escape)
        self.assertFalse(button.isChecked())
        self.assertEqual(self.window._tool_mode, "select")

    def test_note_uses_single_click_continues_and_undo_redo_reopen(self):
        button = self.activate("注解")
        self.assertEqual(self.window._tool_mode, "note")
        for position in ((90, 120), (180, 200)):
            canvas = self.window._canvas_by_page[0]
            QTest.mouseClick(canvas, Qt.MouseButton.LeftButton,
                             pos=self.widget_point(canvas, position))
            self.app.processEvents()
            self.assertEqual(self.window._canvas_by_page[0].mode, "note")
            self.assertTrue(button.isChecked())
        entries = self.annotations()
        self.assertEqual([item["kind"] for item in entries], ["Text", "Text"])
        self.assertEqual([item["content"] for item in entries],
                         ["Review this location", "Review this location"])
        QTest.mouseClick(self.window.header_undo_button, Qt.MouseButton.LeftButton)
        self.assertEqual(len(self.annotations()), 1)
        QTest.mouseClick(self.window.header_redo_button, Qt.MouseButton.LeftButton)
        self.assertEqual(len(self.annotations()), 2)
        output = self.root / "notes-saved.pdf"
        self.window.document.save(output)
        with closing(PdfDocument(output)) as reopened:
            self.assertEqual([item["content"] for item in self.annotations(document=reopened)],
                             ["Review this location", "Review this location"])
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertFalse(button.isChecked())
        self.assertEqual(self.window._tool_mode, "select")

    def test_note_ignores_page_margin_and_drag_and_cancel_restores_old_tool(self):
        self.activate("注解")
        canvas = self.window._canvas_by_page[0]
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=QPoint(3, 3))
        self.draw((90, 120), (180, 200))
        self.assertEqual(self.annotations(), [])
        self.assertEqual(canvas.mode, "note")
        QTest.keyClick(canvas, Qt.Key.Key_Escape)
        self.assertEqual(self.window._tool_mode, "select")
        button = next(button for button, text in self.window._ribbon_tools if text == "注解")
        with patch("pdf_studio.ui.main_window.QInputDialog.getMultiLineText",
                   return_value=("", False)):
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertEqual(self.window._tool_mode, "select")
        self.assertFalse(button.isChecked())
        self.assertFalse(self.window.document.can_undo)

    def test_arrow_mode_reaches_lazy_continuous_page_and_keeps_page_identity(self):
        self.window.set_view_mode("continuous")
        self.activate("箭头")
        self.window.scroll.verticalScrollBar().setValue(self.window._continuous_page_tops[3])
        QTest.qWait(180)
        self.assertEqual(self.window._canvas_by_page[3].mode, "arrow")
        expected = self.draw((260, 200), (90, 120), 3)
        self.assert_endpoints(self.annotations(3)[-1], expected)
        self.assertEqual(self.annotations(0), [])
        self.assertEqual(self.window.page_number, 3)


if __name__ == "__main__":
    unittest.main()
