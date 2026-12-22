"""Freehand drawing goes from canvas mouse events into an undoable PDF ink annotation."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import pymupdf as pdf
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow


class FreehandInkTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "freehand.pdf"
        with pdf.open() as raw:
            raw.new_page(width=595, height=842)
            raw.save(self.source)

        self.window = MainWindow()
        self.window.show()
        self.app.processEvents()
        self.window.document = PdfDocument(self.source)
        self.window._rebuild_thumbnails()
        self.window.show_page(0)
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
        if document is not None:
            document.close()
        window.close()
        window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def test_canvas_stroke_is_saved_as_undoable_ink_annotation(self):
        window = self.window
        document = window.document
        self.assertTrue(window.start_ink())
        canvas = window._canvas_by_page[0]
        self.assertEqual(canvas.mode, "ink")

        origin = canvas.page_origin()
        stroke = [
            QPoint(round(origin.x() + 100), round(origin.y() + 100)),
            QPoint(round(origin.x() + 132), round(origin.y() + 138)),
            QPoint(round(origin.x() + 175), round(origin.y() + 112)),
        ]
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=stroke[0])
        QTest.mouseMove(canvas, stroke[1], 20)
        QTest.mouseMove(canvas, stroke[2], 20)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=stroke[2])
        self.app.processEvents()

        page = document._page(0)
        annotations = list(page.annots() or [])
        self.assertEqual([annotation.type[1] for annotation in annotations], ["Ink"])
        self.assertTrue(document.can_undo)
        self.assertTrue(document.dirty)
        self.assertTrue(window.header_undo_button.isEnabled())
        self.assertFalse(window.header_redo_button.isEnabled())

        QTest.mouseClick(window.header_undo_button, Qt.MouseButton.LeftButton)
        page = document._page(0)
        self.assertEqual(list(page.annots() or []), [])
        self.assertTrue(window.header_redo_button.isEnabled())
        QTest.mouseClick(window.header_redo_button, Qt.MouseButton.LeftButton)
        page = document._page(0)
        self.assertEqual([annotation.type[1] for annotation in page.annots() or []], ["Ink"])

        output = self.root / "freehand-saved.pdf"
        document.save(output)
        reopened = PdfDocument(output)
        try:
            page = reopened._page(0)
            self.assertEqual([annotation.type[1] for annotation in page.annots() or []], ["Ink"])
        finally:
            reopened.close()

    def test_ribbon_freehand_survives_lazy_page_materialization_in_continuous_mode(self):
        window = self.window
        window.document.close()
        with pdf.open() as raw:
            for _ in range(4):
                raw.new_page(width=595, height=842)
            raw.save(self.source)
        window.document = PdfDocument(self.source)
        window._rebuild_thumbnails()
        window.show_page(0)
        window.set_view_mode("continuous")
        QTest.qWait(100)

        window._switch_tab(4)
        ink_button = next(button for button, label in window._ribbon_tools
                          if label == "随意画")
        QTest.mouseClick(ink_button, Qt.MouseButton.LeftButton)
        self.assertEqual(window._tool_mode, "ink")
        self.assertEqual(window._canvas_by_page[0].mode, "ink")

        # Page 4 is created only after scrolling into its virtualized slot.
        window.scroll.verticalScrollBar().setValue(window._continuous_page_tops[3])
        QTest.qWait(160)
        canvas = window._canvas_by_page[3]
        self.assertEqual(canvas.mode, "ink")
        origin = canvas.page_origin()
        stroke = [
            QPoint(round(origin.x() + 100), round(origin.y() + 100)),
            QPoint(round(origin.x() + 132), round(origin.y() + 138)),
            QPoint(round(origin.x() + 175), round(origin.y() + 112)),
        ]
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=stroke[0])
        QTest.mouseMove(canvas, stroke[1], 20)
        QTest.mouseMove(canvas, stroke[2], 20)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=stroke[2])
        self.app.processEvents()

        self.assertEqual(window.page_number, 3)
        self.assertEqual([annotation.type[1]
                          for annotation in window.document._page(3).annots() or []],
                         ["Ink"])
        self.assertEqual(list(window.document._page(0).annots() or []), [])

    def test_freehand_ignores_strokes_started_outside_page(self):
        window = self.window
        document = window.document
        self.assertTrue(window.start_ink())
        canvas = window._canvas_by_page[0]
        origin = canvas.page_origin()
        outside = QPoint(round(origin.x() - 8), round(origin.y() + 100))
        inside = QPoint(round(origin.x() + 100), round(origin.y() + 100))

        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=outside)
        QTest.mouseMove(canvas, inside, 20)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=inside)
        self.app.processEvents()

        self.assertEqual(list(document._page(0).annots() or []), [])
        self.assertFalse(document.can_undo)
        self.assertEqual(canvas.mode, "ink")

    def test_freehand_drag_is_clipped_to_visible_page_bounds(self):
        window = self.window
        document = window.document
        self.assertTrue(window.start_ink())
        canvas = window._canvas_by_page[0]
        origin = canvas.page_origin()
        page_right = origin.x() + canvas._page_size.width()
        start = QPoint(round(page_right - 18), round(origin.y() + 180))
        outside = QPoint(round(page_right + 20), round(origin.y() + 200))

        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, outside, 20)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=outside)
        self.app.processEvents()

        page = document._page(0)
        annotations = list(page.annots() or [])
        self.assertEqual([annotation.type[1] for annotation in annotations], ["Ink"])
        right = page.rect.x1
        coordinate_tolerance = 1 / canvas.scale + .01
        for stroke in annotations[0].vertices:
            for x, y in stroke:
                self.assertLessEqual(x, right + coordinate_tolerance)
                self.assertGreaterEqual(x, -coordinate_tolerance)
                self.assertGreaterEqual(y, -coordinate_tolerance)
                self.assertLessEqual(y, page.rect.y1 + coordinate_tolerance)


if __name__ == "__main__":
    unittest.main()
