"""Interaction regressions: page turns are driven through the viewport itself."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from statistics import median
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import sys
import time
from unittest.mock import MagicMock, patch

import pymupdf as pdf
from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt, QSettings, QTimer
from PySide6.QtGui import QColor, QImage, QNativeGestureEvent, QPointingDevice, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QInputDialog, QLabel, QMessageBox

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.canvas import PageCanvas
from pdf_studio.ui.icons import ICON_NAMES
from pdf_studio.ui.main_window import MainWindow, PagePlaceholder
from pdf_studio.ui.page_crop import CropPagesDialog


class ReadingModesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        cls.folder = TemporaryDirectory()
        cls.path = Path(cls.folder.name) / "reading.pdf"
        with pdf.open() as doc:
            for n in range(7):
                page = doc.new_page(width=595 if n != 4 else 842, height=842 if n != 4 else 595)
                page.insert_text((55, 65), f"READING TEST / PAGE {n + 1}", fontsize=22)
            doc.save(cls.path)

    @classmethod
    def tearDownClass(cls):
        cls.folder.cleanup()

    def setUp(self):
        self._qt_errors = []
        self._exception_hook = sys.excepthook
        sys.excepthook = lambda kind, error, traceback: self._qt_errors.append(error)
        self.window = MainWindow()
        self.window.show()
        QTest.qWait(100)
        self.window.document = PdfDocument(self.path)
        self.window._rebuild_thumbnails()
        self.window.show_page(0)
        QTest.qWait(100)

    def tearDown(self):
        self.window._cancel_text_annotation()
        self.window._resize_timer.stop()
        self.window._continuous_render_timer.stop()
        self.window._reading_state_timer.stop()
        self.window.document.close()
        self.window.document = None
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        settings = QSettings("PDF Studio", "PDF Studio")
        settings.remove(MainWindow._reading_state_key(self.path))
        settings.sync()
        sys.excepthook = self._exception_hook
        self.assertEqual(self._qt_errors, [], "Qt signal handlers raised an exception")

    def wheel(self, delta=-120, pixels=None, phase=Qt.ScrollPhase.NoScrollPhase):
        viewport = self.window.scroll.viewport()
        position = QPointF(viewport.rect().center())
        event = QWheelEvent(position, QPointF(viewport.mapToGlobal(position.toPoint())),
                            QPoint(0, pixels or 0), QPoint(0, delta),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, phase, False)
        self.app.sendEvent(viewport, event)
        self.app.processEvents()

    def visible_page_rect(self, number):
        canvas = self.window._canvas_by_page[number]
        top = canvas.mapTo(self.window.page_host, canvas.rect().topLeft())
        origin = canvas.page_origin()
        return (top.x() + origin.x(), top.y() + origin.y(),
                canvas.image.width(), canvas.image.height())

    def test_single_scroll_turns_one_page_at_a_time(self):
        w = self.window
        self.assertEqual(w.scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(w._page_group, [0])
        self.wheel()
        self.assertEqual(w.page_number, 1)
        self.assertEqual(w._page_group, [1])
        self.wheel()
        self.assertEqual(w.page_number, 2)
        self.wheel(120)
        self.assertEqual(w.page_number, 1)
        self.assertEqual(w.page_input.text(), "2")

    def test_single_page_prefetch_keeps_next_scroll_out_of_render_path(self):
        w = self.window
        w._page_prefetch_timer.start(1)
        QTest.qWait(100)
        next_zoom = w._single_page_zoom(w.page_number + 1)
        next_key = (w.page_number + 1, round(next_zoom, 6))
        self.assertIn(next_key, w._render_cache)

        with patch.object(w.document, "render_page", wraps=w.document.render_page) as render:
            self.wheel()
        self.assertEqual(w.page_number, 1)
        self.assertFalse(any(call.args[0] == 1 for call in render.call_args_list),
                         "the page being turned to should already be rendered")

    def test_single_page_prefetch_renders_one_neighbor_per_tick(self):
        w = self.window
        w.show_page(1)
        w._page_prefetch_timer.stop()
        keys = []
        for number in (0, 2):
            key = (number, round(w._single_page_zoom(number), 6))
            keys.append(key)
            w._render_cache.pop(key, None)
        with patch.object(w.document, "render_page", wraps=w.document.render_page) as render:
            w._prefetch_single_page_neighbors()
        self.assertEqual(render.call_count, 1)
        self.assertIn(keys[1], w._render_cache)
        self.assertNotIn(keys[0], w._render_cache)
        w._page_prefetch_timer.stop()

    def test_page_navigation_buttons_follow_single_and_double_page_boundaries(self):
        w = self.window
        self.assertFalse(w.first_page_button.isEnabled())
        self.assertFalse(w.previous_page_button.isEnabled())
        self.assertTrue(w.next_page_button.isEnabled())
        self.assertTrue(w.last_page_button.isEnabled())

        w.next_page_button.click()
        self.assertEqual(w.page_number, 1)
        self.assertTrue(w.first_page_button.isEnabled())
        self.assertTrue(w.previous_page_button.isEnabled())

        w.last_page_button.click()
        self.assertEqual(w.page_number, w.document.page_count - 1)
        self.assertFalse(w.next_page_button.isEnabled())
        self.assertFalse(w.last_page_button.isEnabled())
        self.assertTrue(w.previous_page_button.isEnabled())

        w.set_view_mode("double")
        w.first_page_button.click()
        self.assertEqual(w._page_group, [0, 1])
        self.assertFalse(w.first_page_button.isEnabled())
        self.assertFalse(w.previous_page_button.isEnabled())
        self.assertTrue(w.next_page_button.isEnabled())
        w.last_page_button.click()
        self.assertEqual(w._page_group, [6])
        self.assertFalse(w.next_page_button.isEnabled())
        self.assertFalse(w.last_page_button.isEnabled())

    def test_zoom_commands_are_available_and_obey_product_limits(self):
        w = self.window
        tools = {label: button for button, label in w._ribbon_tools}
        self.assertIn("适合宽度", tools)
        self.assertIn("实际大小", tools)

        page = w.page_number
        tools["实际大小"].click()
        self.assertEqual(w.zoom, 1.0)
        self.assertIsNone(w._fit_mode)
        self.assertEqual(w.page_number, page)

        tools["适合宽度"].click()
        self.assertEqual(w._fit_mode, "width")
        sizes = [w.document.page_size(number) for number in w._view_group()]
        margin = 2 * PageCanvas.MARGIN
        available_width = (w.scroll.viewport().width() - margin * len(sizes)
                           - 18 * (len(sizes) - 1) - 8)
        expected = max(.25, min(4.0, available_width / sum(width for width, _ in sizes)))
        self.assertAlmostEqual(w.zoom, expected, places=4)

        self.assertEqual(w.zoom_slider.minimum(), 25)
        w.set_zoom(.1)
        self.assertEqual(w.zoom, .25)
        w.set_zoom(8.)
        self.assertEqual(w.zoom, 4.)

    def test_reading_state_is_saved_on_close_and_restored_on_reopen(self):
        settings = QSettings("PDF Studio", "PDF Studio")
        key = MainWindow._reading_state_key(self.path)
        settings.remove(key)
        w = self.window
        w.show_page(4)
        w.set_view_mode("double")
        w.set_zoom(1.35)
        self.assertTrue(w.close())
        w.document = None

        restored = MainWindow()
        restored.show()
        self.window = restored
        self.assertTrue(restored._open_path(self.path))
        self.assertEqual(restored.page_number, 4)
        self.assertEqual(restored._view_mode, "double")
        self.assertIsNone(restored._fit_mode)
        self.assertAlmostEqual(restored.zoom, 1.35, places=3)
        self.assertEqual(restored.page_input.text(), "5")

    def test_fit_width_and_continuous_state_restore_after_document_shrinks(self):
        short_path = Path(self.folder.name) / "short-read-state.pdf"
        with pdf.open() as original:
            for number in range(7):
                original.new_page(width=595, height=842).insert_text(
                    (55, 65), f"STATE PAGE {number + 1}")
            original.save(short_path)
        settings = QSettings("PDF Studio", "PDF Studio")
        key = MainWindow._reading_state_key(short_path)
        settings.remove(key)
        self.addCleanup(lambda: (settings.remove(key), settings.sync()))
        w = self.window
        w.document.close()
        w.document = PdfDocument(short_path)
        w._rebuild_thumbnails()
        w.show_page(0)
        w.show_page(6)
        w.set_view_mode("continuous")
        w.fit_width()
        self.assertTrue(w.close())
        w.document = None

        with pdf.open() as shorter:
            shorter.new_page(width=595, height=842).insert_text((55, 65), "SHORT DOCUMENT")
            shorter.new_page(width=595, height=842).insert_text((55, 65), "LAST PAGE")
            shorter.save(short_path)

        restored = MainWindow()
        restored.show()
        self.window = restored
        self.assertTrue(restored._open_path(short_path))
        self.assertEqual(restored.page_number, 1)
        self.assertEqual(restored._view_mode, "continuous")
        self.assertEqual(restored._fit_mode, "width")
        self.assertEqual(restored.page_input.text(), "2")

    def test_double_scroll_and_buttons_turn_whole_spread(self):
        w = self.window
        w.set_view_mode("double")
        QTest.qWait(120)
        self.assertEqual(w._page_group, [0, 1])
        self.assertEqual(w.scroll.horizontalScrollBar().maximum(), 0)
        self.assertEqual(w.scroll.verticalScrollBar().maximum(), 0)
        self.wheel()
        self.assertEqual(w._page_group, [2, 3])
        w._turn_by(1)
        self.assertEqual(w._page_group, [4, 5])
        w._turn_by(1)
        self.assertEqual(w._page_group, [6])
        self.wheel()
        self.assertEqual(w._page_group, [6])
        self.wheel(120)
        self.assertEqual(w._page_group, [4, 5])
        w.show_page(3)  # Jump to the right-hand page of a spread.
        self.wheel()
        self.assertEqual(w._page_group, [4, 5])

    def test_continuous_is_vertical_and_can_show_page_boundary(self):
        w = self.window
        w.set_view_mode("continuous")
        QTest.qWait(160)
        first, second = w._canvas_by_page[0], w._canvas_by_page[1]
        top0 = first.mapTo(w.page_host, first.rect().topLeft()).y()
        top1 = second.mapTo(w.page_host, second.rect().topLeft()).y()
        self.assertGreater(top1, top0 + first.height())
        self.assertGreater(w.scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(w.scroll.horizontalScrollBar().maximum(), 0)
        w.scroll.verticalScrollBar().setValue(top1 - w.scroll.viewport().height() // 2)
        QTest.qWait(150)
        viewport_top = w.scroll.verticalScrollBar().value()
        viewport_bottom = viewport_top + w.scroll.viewport().height()
        # Continuous pages are virtualized: re-read the live canvases after
        # scrolling, rather than asserting against replaced page slots.
        first, second = w._canvas_by_page[0], w._canvas_by_page[1]
        self.assertLess(viewport_top, top0 + first.height())
        self.assertGreater(viewport_bottom, top1)
        self.assertFalse(first.image.isNull())
        self.assertFalse(second.image.isNull())
        before = w.scroll.verticalScrollBar().value()
        self.wheel()
        self.assertGreater(w.scroll.verticalScrollBar().value(), before)
        self.assertEqual(w._page_group, list(range(7)))
        w.show_page(5)
        QTest.qWait(120)
        self.assertEqual(w.page_number, 5)
        self.assertEqual(w.page_input.text(), "6")
        self.assertEqual(w.scroll.verticalScrollBar().value(),
                         w._canvas_by_page[5].mapTo(w.page_host, QPoint()).y())

    def test_zoomed_page_scrolls_before_turn_and_reverse_enters_bottom(self):
        w = self.window
        w.set_zoom(1.6)
        QTest.qWait(120)
        bar = w.scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        self.wheel()
        self.assertEqual(w.page_number, 0)
        self.assertGreater(bar.value(), 0)
        bar.setValue(bar.maximum())
        self.wheel()
        self.assertEqual(w.page_number, 1)
        self.assertEqual(bar.value(), bar.minimum())
        self.wheel(120)
        self.assertEqual(w.page_number, 0)
        self.assertEqual(bar.value(), bar.maximum())

    def test_trackpad_momentum_does_not_skip_pages(self):
        w = self.window
        self.wheel(-30, -30, Qt.ScrollPhase.ScrollBegin)
        self.wheel(-40, -40, Qt.ScrollPhase.ScrollUpdate)
        self.assertEqual(w.page_number, 1)
        for _ in range(5):
            self.wheel(-100, -100, Qt.ScrollPhase.ScrollMomentum)
        self.assertEqual(w.page_number, 1)
        self.wheel(-70, -70, Qt.ScrollPhase.ScrollBegin)
        self.assertEqual(w.page_number, 2)

    def test_trackpad_lock_survives_a_pause_before_momentum(self):
        w = self.window
        self.wheel(-70, -70, Qt.ScrollPhase.ScrollBegin)
        self.assertEqual(w.page_number, 1)
        QTest.qWait(420)
        self.wheel(-100, -100, Qt.ScrollPhase.ScrollMomentum)
        self.assertEqual(w.page_number, 1)
        self.wheel(0, 0, Qt.ScrollPhase.ScrollEnd)
        self.wheel(-70, -70, Qt.ScrollPhase.ScrollBegin)
        self.assertEqual(w.page_number, 2)

    def test_momentum_finishes_panning_without_turning(self):
        w = self.window
        w.set_zoom(1.6)
        QTest.qWait(100)
        bar = w.scroll.verticalScrollBar()
        bar.setValue(bar.maximum() - 20)
        self.wheel(-15, -15, Qt.ScrollPhase.ScrollBegin)
        for _ in range(4):
            self.wheel(-100, -100, Qt.ScrollPhase.ScrollMomentum)
        self.assertEqual(bar.value(), bar.maximum())
        self.assertEqual(w.page_number, 0)
        self.wheel(-70, -70, Qt.ScrollPhase.ScrollBegin)
        self.assertEqual(w.page_number, 1)

    def test_deferred_navigation_does_not_override_a_new_scroll(self):
        w = self.window
        w.set_zoom(1.6)
        QTest.qWait(100)
        w.show_page(2)
        self.wheel()  # Before the queued layout settlement runs.
        position = w.scroll.verticalScrollBar().value()
        self.assertGreater(position, 0)
        QTest.qWait(100)
        self.assertEqual(w.scroll.verticalScrollBar().value(), position)

    def test_continuous_page_recycling_keeps_every_slot_in_place(self):
        w = self.window
        w.set_view_mode("continuous")
        QTest.qWait(150)
        expected = list(w._continuous_page_tops)
        for target in (5, 0, 6, 2):
            w.show_page(target)
            QTest.qWait(160)
            actual = [w._canvas_by_page[n].mapTo(w.page_host, QPoint()).y()
                      for n in range(w.document.page_count)]
            self.assertEqual(actual, expected)
            self.assertEqual(w.page_number, target)

    def test_continuous_reflow_preserves_offset_on_mixed_size_page(self):
        w = self.window
        w.set_view_mode("continuous")
        QTest.qWait(150)
        bar = w.scroll.verticalScrollBar()
        bar.setValue(w._continuous_page_tops[4] - 80)
        QTest.qWait(100)
        position, zoom = bar.value(), w.zoom
        self.assertEqual(w.page_number, 4)
        w._reading_resized()
        QTest.qWait(120)
        self.assertEqual(w.zoom, zoom)
        self.assertAlmostEqual(bar.value(), position, delta=1)

    def test_zoom_preserves_the_viewport_center_in_both_axes(self):
        w = self.window
        w.set_view_mode("continuous")
        w.set_zoom(2.)
        QTest.qWait(140)
        w.scroll.verticalScrollBar().setValue(w._continuous_page_tops[2] + 550)
        w.scroll.horizontalScrollBar().setValue(110)
        before = w._capture_reading_anchor()
        w.set_zoom(3.)
        QTest.qWait(140)
        after = w._capture_reading_anchor()
        self.assertEqual(after[0], before[0])
        self.assertAlmostEqual(after[1], before[1], delta=.003)
        self.assertAlmostEqual(after[2], before[2], delta=.003)

    def test_trackpad_pinch_zoom_uses_gesture_position_and_is_coalesced(self):
        w = self.window
        w.set_zoom(2.0)
        QTest.qWait(100)
        point = QPointF(w.scroll.viewport().width() * .63,
                        w.scroll.viewport().height() * .42)
        before = w._capture_reading_anchor(point)
        before_zoom = w.zoom
        event = QNativeGestureEvent(
            Qt.NativeGestureType.ZoomNativeGesture,
            QPointingDevice.primaryPointingDevice(), 2, point, point, point,
            .2, QPointF())
        self.assertTrue(w.scroll.eventFilter(w.scroll.viewport(), event))
        QTest.qWait(35)
        self.assertAlmostEqual(w.zoom, before_zoom * 1.2, places=2)
        after = w._capture_reading_anchor(point)
        self.assertEqual(after[0], before[0])
        self.assertAlmostEqual(after[1], before[1], delta=.01)
        self.assertAlmostEqual(after[2], before[2], delta=.01)

    def test_keyboard_zoom_shortcuts_share_slider_state(self):
        w = self.window
        before = w.zoom
        QTest.keyClick(w.canvas, Qt.Key.Key_Plus, Qt.KeyboardModifier.ControlModifier)
        self.assertGreater(w.zoom, before)
        self.assertEqual(w.zoom_slider.value(), round(w.zoom * 100))
        zoomed_in = w.zoom
        QTest.keyClick(w.canvas, Qt.Key.Key_Minus, Qt.KeyboardModifier.ControlModifier)
        self.assertLess(w.zoom, zoomed_in)
        self.assertEqual(w.zoom_slider.value(), round(w.zoom * 100))

    def test_sustained_scroll_renders_before_the_gesture_ends(self):
        w = self.window
        w.set_view_mode("continuous")
        QTest.qWait(120)
        start = w._continuous_page_tops[3]
        with patch.object(w.document, "render_page", wraps=w.document.render_page) as render:
            for offset in range(0, 200, 10):
                w.scroll.verticalScrollBar().setValue(start + offset)
                QTest.qWait(10)  # Events arrive faster than the render interval.
            self.assertGreater(render.call_count, 0)
        self.assertFalse(w._canvas_by_page[3].image.isNull())

    def test_keyboard_and_fit_after_resize(self):
        w = self.window
        w.set_view_mode("double")
        QTest.qWait(100)
        QTest.keyClick(w.scroll, Qt.Key.Key_PageDown)
        self.assertEqual(w._page_group, [2, 3])
        QTest.keyClick(w.scroll, Qt.Key.Key_PageUp)
        self.assertEqual(w._page_group, [0, 1])
        QTest.keyClick(w.canvas, Qt.Key.Key_Right)
        self.assertEqual(w._page_group, [2, 3])
        QTest.keyClick(w.canvas, Qt.Key.Key_Left)
        self.assertEqual(w._page_group, [0, 1])
        w.resize(1000, 700)
        QTest.qWait(240)
        self.assertEqual(w.scroll.horizontalScrollBar().maximum(), 0)
        self.assertEqual(w.scroll.verticalScrollBar().maximum(), 0)
        self.assertEqual(w._page_group, [0, 1])

    def test_mode_switch_preserves_location_and_releases_offscreen_images(self):
        w = self.window
        w.show_page(5)
        w.set_view_mode("double")
        self.assertEqual(w.page_number, 5)
        self.assertEqual(w._page_group, [4, 5])
        w.set_view_mode("continuous")
        QTest.qWait(180)
        self.assertEqual(w.page_number, 5)
        self.assertEqual(w.page_input.text(), "6")
        self.assertTrue(w._canvas_by_page[0].image.isNull())
        self.assertFalse(w._canvas_by_page[5].image.isNull())
        w.set_view_mode("single")
        self.assertEqual(w._page_group, [5])
        self.assertEqual(w.scroll.verticalScrollBar().maximum(), 0)

    def test_repeated_navigation_does_not_duplicate_edit_signals(self):
        w = self.window
        for _ in range(4):
            w.show_page(1)
            w.show_page(0)
        w.select_region(lambda rect: w._annotate("rectangle", rect))
        canvas = w.canvas
        origin = canvas.page_origin().toPoint()
        start = origin + QPoint(50, 50)
        end = origin + QPoint(110, 100)
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=end)
        self.assertEqual(len(list(w.document._document[0].annots())), 1)

    def test_tool_changes_and_escape_work_in_continuous_mode(self):
        w = self.window
        w.set_view_mode("continuous")
        QTest.qWait(160)
        w.set_canvas_mode("hand")
        self.assertEqual(w._tool_mode, "hand")
        QTest.qWait(120)
        live = [canvas for canvas in w._canvas_by_page.values()
                if hasattr(canvas, "mode")]
        self.assertTrue(live)
        self.assertTrue(all(canvas.mode == "hand" for canvas in live))
        live[0].setFocus()
        QTest.keyClick(live[0], Qt.Key.Key_Escape)
        self.assertEqual(w._tool_mode, "select")
        self.assertTrue(all(canvas.mode == "select" for canvas in live))

    def test_page_manager_rotates_multiple_selected_pages(self):
        w = self.window
        w._switch_tab(3)
        w.page_manager_list.item(0).setSelected(True)
        w.page_manager_list.item(1).setSelected(True)
        w.rotate(90)
        self.assertEqual(w.document.page_rotation(0), 90)
        self.assertEqual(w.document.page_rotation(1), 90)

    def test_page_manager_reorders_pages_by_mouse_drag_with_undo_and_redo(self):
        w = self.window
        w._switch_tab(3)
        self.assertEqual(w.page_manager_title.text(), "页面整理")
        self.assertNotIn("共", w.page_manager_title.text())
        self.assertTrue(w.page_manager_hint.alignment() & Qt.AlignmentFlag.AlignHCenter)

        pages = w.page_manager_list
        source = pages.visualItemRect(pages.item(0)).center()
        destination = pages.visualItemRect(pages.item(3)).center()
        QTest.mousePress(pages.viewport(), Qt.MouseButton.LeftButton, pos=source)
        QTest.mouseMove(pages.viewport(), destination, delay=100)
        QTest.mouseRelease(pages.viewport(), Qt.MouseButton.LeftButton,
                           pos=destination)
        QTest.qWait(50)
        self.assertEqual(w.page_number, 3)

        expected = ["READING TEST / PAGE 2", "READING TEST / PAGE 3",
                    "READING TEST / PAGE 4", "READING TEST / PAGE 1"]
        actual = [w.document._document[index].get_text().splitlines()[0]
                  for index in range(4)]
        self.assertEqual(actual, expected)
        self.assertTrue(w.document.can_undo)

        w.undo()
        self.assertEqual(
            [w.document._document[index].get_text().splitlines()[0]
             for index in range(4)],
            ["READING TEST / PAGE 1", "READING TEST / PAGE 2",
             "READING TEST / PAGE 3", "READING TEST / PAGE 4"])
        w.redo()
        self.assertEqual(
            [w.document._document[index].get_text().splitlines()[0]
             for index in range(4)], expected)

        stale_canvas = w.canvas
        self.assertIsNone(w._workspace_key)
        w._switch_tab(0)
        self.assertIsNot(w.canvas, stale_canvas)
        self.assertIs(w.canvas, w._canvas_by_page[w.page_number])
        expected_image = w._render(w.document.render_page(
            w.page_number, w.zoom, annots=w.annotations_visible))
        self.assertEqual(
            w.canvas.image.toImage().convertToFormat(QImage.Format.Format_RGBA8888),
            expected_image.convertToFormat(QImage.Format.Format_RGBA8888))
        self.assertEqual(w.document.page_count, 7)
        labels = [w.document._document[index].get_text().splitlines()[0]
                  for index in range(w.document.page_count)]
        self.assertEqual(len(set(labels)), w.document.page_count)

    def test_page_manager_reorder_failure_restores_visible_order_and_current_page(self):
        w = self.window
        w._switch_tab(3)
        w.page_number = 2
        w.page_manager_list.setCurrentRow(2)
        pages = w.page_manager_list
        moved = pages.takeItem(0)
        pages.insertItem(pages.count(), moved)
        self.assertEqual(
            [pages.item(index).data(Qt.ItemDataRole.UserRole)
             for index in range(pages.count())],
            [1, 2, 3, 4, 5, 6, 0])

        with patch.object(w.document, "reorder_pages",
                          side_effect=RuntimeError("simulated failure")), patch(
                              "pdf_studio.ui.main_window.QMessageBox.warning"):
            w._reorder_pages([1, 2, 3, 4, 5, 6, 0])

        self.assertEqual(w.page_number, 2)
        self.assertEqual(pages.currentRow(), 2)
        self.assertEqual(
            [pages.item(index).data(Qt.ItemDataRole.UserRole)
             for index in range(pages.count())],
            list(range(w.document.page_count)))

    def test_page_manager_moves_multiselection_as_a_group(self):
        w = self.window
        w._switch_tab(3)
        pages = w.page_manager_list
        pages.item(0).setSelected(True)
        pages.item(1).setSelected(True)
        source = pages.visualItemRect(pages.item(1)).center()
        destination = pages.visualItemRect(pages.item(4)).center()

        QTest.mousePress(pages.viewport(), Qt.MouseButton.LeftButton, pos=source)
        QTest.mouseMove(pages.viewport(), destination, delay=100)
        QTest.mouseRelease(pages.viewport(), Qt.MouseButton.LeftButton,
                           pos=destination)
        QTest.qWait(50)

        self.assertEqual(
            [w.document._document[index].get_text().splitlines()[0]
             for index in range(7)],
            ["READING TEST / PAGE 3", "READING TEST / PAGE 4",
             "READING TEST / PAGE 5", "READING TEST / PAGE 1",
             "READING TEST / PAGE 2", "READING TEST / PAGE 6",
             "READING TEST / PAGE 7"])

    def test_page_card_context_actions_follow_single_or_multi_selection(self):
        w = self.window
        w._switch_tab(3)
        menu = w._page_manager_context_menu_for_row(2)
        labels = [action.text() for action in menu.actions() if not action.isSeparator()]
        self.assertIn("插入空白页", labels)
        self.assertIn("导入页面", labels)
        self.assertIn("提取页面", labels)
        self.assertIn("替换页面", labels)
        self.assertIn("删除页面", labels)
        self.assertEqual([w.page_manager_list.row(item)
                          for item in w.page_manager_list.selectedItems()], [2])
        next(action for action in menu.actions() if action.text() == "向右旋转").trigger()
        self.assertEqual(w.document.page_rotation(2), 90)
        w.document.undo()
        w._after_edit()
        self.assertEqual(w.document.page_rotation(2), 0)

        w.page_manager_list.clearSelection()
        w.page_manager_list.item(0).setSelected(True)
        w.page_manager_list.item(1).setSelected(True)
        menu = w._page_manager_context_menu_for_row(1)
        self.assertEqual({w.page_manager_list.row(item)
                          for item in w.page_manager_list.selectedItems()}, {0, 1})
        next(action for action in menu.actions() if action.text() == "向左旋转").trigger()
        self.assertEqual(w.document.page_rotation(0), 270)
        self.assertEqual(w.document.page_rotation(1), 270)

    def test_page_cards_no_longer_show_or_trigger_action_shortcuts(self):
        w = self.window
        w._switch_tab(3)
        original_count = w.document.page_count
        original_rotations = [w.document.page_rotation(i)
                              for i in range(w.document.page_count)]
        card = w.page_manager_list.visualItemRect(w.page_manager_list.item(1))
        # Click the old positions for both rotate buttons, insert and delete.
        # The card remains a navigation/reordering surface; editing stays in
        # the ribbon and context menu.
        old_positions = [
            QPoint(card.center().x() - 4 * 17 + index * 34 + 17,
                   card.bottom() - 45)
            for index in range(4)
        ]
        with patch(
                "pdf_studio.ui.main_window.InsertBlankPagesDialog.exec",
                return_value=QDialog.DialogCode.Rejected) as insert_dialog, \
             patch(
                "pdf_studio.ui.main_window.QMessageBox.question",
                return_value=QMessageBox.StandardButton.No) as delete_confirmation:
            for position in old_positions:
                QTest.mouseMove(w.page_manager_list.viewport(), position)
                QTest.mouseClick(w.page_manager_list.viewport(),
                                 Qt.MouseButton.LeftButton, pos=position)
        self.assertEqual(w.document.page_count, original_count)
        self.assertEqual([w.document.page_rotation(i)
                          for i in range(w.document.page_count)], original_rotations)
        self.assertFalse(w.document.dirty)
        insert_dialog.assert_not_called()
        delete_confirmation.assert_not_called()

        # The reading-sidebar cards follow the same no-action rule.
        w._set_sidebar("缩略图")
        item = w.thumbnails.item(0)
        card = w.thumbnails.visualItemRect(item)
        position = QPoint(card.center().x(), card.bottom() - 45)
        QTest.mouseClick(w.thumbnails.viewport(), Qt.MouseButton.LeftButton, pos=position)
        self.assertEqual(w.document.page_count, original_count)
        self.assertEqual([w.document.page_rotation(i)
                          for i in range(w.document.page_count)], original_rotations)

    def test_bookmark_sidebar_exposes_bookmark_actions(self):
        w = self.window
        w._set_sidebar("书签")
        self.assertTrue(w.bookmark_actions.isVisible())

    def test_thumbnail_cache_evicts_old_icons_to_stay_within_budget(self):
        w = self.window
        w._thumbnail_timer.stop()
        w._thumbnail_pending = [0, 1]
        w._thumbnail_batch_size = 2
        w._thumbnail_cache_limit = 1

        w._render_thumbnail_batch()

        self.assertEqual(list(w._thumbnail_cache), [1])
        self.assertGreater(w._thumbnail_cache_bytes, w._thumbnail_cache_limit)
        self.assertTrue(w.thumbnails.item(0).icon().isNull())
        self.assertFalse(w.thumbnails.item(1).icon().isNull())

    def test_canvas_text_selection_copies_pdf_text(self):
        w = self.window
        canvas = w.canvas
        origin = canvas.page_origin().toPoint()
        start = origin + QPoint(round(40 * w.zoom), round(35 * w.zoom))
        end = origin + QPoint(round(300 * w.zoom), round(80 * w.zoom))
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=end)
        w.copy_selection()
        self.assertIn("READING TEST", QApplication.clipboard().text())

    def test_free_text_annotation_button_creates_pdf_markup_from_page_selection(self):
        w = self.window
        w.add_freetext_annotation()
        canvas = w.canvas
        origin = canvas.page_origin().toPoint()
        start = origin + QPoint(round(80 * w.zoom), round(140 * w.zoom))
        end = origin + QPoint(round(300 * w.zoom), round(220 * w.zoom))
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=end)
        draft = w._active_text_annotation
        draft.editor.setPlainText("Review note")
        draft.font_size.setValue(14)
        draft.preview_button.setChecked(True)
        self.assertFalse(draft._preview.isNull())
        draft.confirm_button.click()
        entries = w.document.annotation_list()
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["kind"], "FreeText")
        self.assertIn("Review note", w.document._document[0].get_text())
        canvas = w.canvas
        origin = canvas.page_origin().toPoint()
        point = origin + QPoint(round(110 * w.zoom), round(160 * w.zoom))
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=point)
        draft = w._active_text_annotation
        self.assertIsNotNone(draft)
        self.assertEqual(draft.editor.toPlainText(), "Review note")
        draft.editor.setPlainText("Updated review")
        draft.confirm_button.click()
        self.assertEqual(len(w.document.annotation_list()), 1)
        self.assertIn("Updated review", w.document._document[0].get_text())
        w.undo()
        self.assertIn("Review note", w.document._document[0].get_text())

    def test_cancel_free_text_composer_leaves_document_unchanged(self):
        w = self.window
        before = w.document._revision
        w._begin_text_annotation(pdf.Rect(80, 140, 300, 220))
        w._active_text_annotation.editor.setPlainText("discard me")
        w._active_text_annotation.cancelled.emit()
        self.assertEqual(w.document._revision, before)
        self.assertEqual(w.document.annotation_list(), [])

    def test_page_navigation_keeps_pending_text_until_user_discards(self):
        w = self.window
        w._begin_text_annotation(pdf.Rect(80, 140, 300, 220))
        draft = w._active_text_annotation
        draft.editor.setPlainText("draft remains available")
        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Cancel):
            w.show_page(1)
        self.assertIs(w._active_text_annotation, draft)
        self.assertEqual(w.page_number, 0)
        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Discard):
            w.show_page(1)
        self.assertIsNone(w._active_text_annotation)
        self.assertEqual(w.page_number, 1)

    def test_pending_text_survives_same_page_rerender(self):
        w = self.window
        w._begin_text_annotation(pdf.Rect(80, 140, 300, 220))
        draft = w._active_text_annotation
        draft.editor.setPlainText("keep this draft")
        w._workspace_key = None
        w.show_page(0)
        self.assertIsNot(w._active_text_annotation, draft)
        self.assertEqual(w._active_text_annotation.editor.toPlainText(), "keep this draft")
        self.assertEqual(w._active_text_annotation_page, 0)

    def test_900_page_continuous_view_keeps_rendering_bounded(self):
        path = Path(self.folder.name) / "large.pdf"
        with pdf.open() as source:
            for number in range(900):
                page = source.new_page(width=595, height=842)
                page.insert_text((55, 65), f"Large fixture page {number + 1}")
            source.save(path)
        w = self.window
        w.document.close()
        w.document = PdfDocument(path)
        w._rebuild_thumbnails()
        w.page_number = 449
        w.set_view_mode("continuous")
        QTest.qWait(160)
        self.assertEqual(w.page_number, 449)
        self.assertLessEqual(len(w._rendered_pages), 6)
        for target in (700, 449):
            w.show_page(target)
            QTest.qWait(120)
            self.assertEqual(w.page_number, target)
            self.assertLessEqual(len(w._rendered_pages), 6)
            self.assertLessEqual(sum(isinstance(c, PageCanvas)
                                     for c in w._canvas_by_page.values()), 6)
            for number in (0, 449, 700, 899):
                self.assertEqual(w._canvas_by_page[number].mapTo(w.page_host, QPoint()).y(),
                                 w._continuous_page_tops[number])
        self.assertLessEqual(w._render_cache_bytes, w._render_cache_limit)

    def test_crop_selection_applies_and_exits_one_shot_tool(self):
        w = self.window
        old_width, old_height = w.document.page_size(0)
        with patch.object(CropPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(CropPagesDialog, "accepted_specification",
                          return_value={"pages": [0], "margins": [40, 80, 200, 200]}):
            w.select_region(w._crop_region, persistent=False)
            canvas = w.canvas
            origin = canvas.page_origin().toPoint()
            start = origin + QPoint(round(40 * w.zoom), round(80 * w.zoom))
            end = origin + QPoint(round(300 * w.zoom), round(500 * w.zoom))
            QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
            QTest.mouseMove(canvas, end)
            QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=end)
        width, height = w.document.page_size(0)
        self.assertLess(width, old_width)
        self.assertLess(height, old_height)
        self.assertEqual(w._tool_mode, "select")
        self.assertEqual(len(w.document._undo), 1)

    def test_empty_canvas_open_card_is_clickable(self):
        canvas = PageCanvas()
        requested = []
        canvas.open_requested.connect(lambda: requested.append(True))
        canvas.show()
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=canvas.rect().center())
        self.assertEqual(requested, [True])
        canvas.close()

    def test_slideshow_shortcuts_survive_page_canvas_rebuilds(self):
        w = self.window
        w._slideshow = True
        for shortcut in w._slideshow_shortcuts:
            shortcut.setEnabled(True)
        QTest.keyClick(w.canvas, Qt.Key.Key_Right)
        self.assertEqual(w.page_number, 1)
        QTest.keyClick(w.canvas, Qt.Key.Key_Right)
        self.assertEqual(w.page_number, 2)
        QTest.keyClick(w.canvas, Qt.Key.Key_Escape)
        self.assertFalse(w._slideshow)

    def test_exiting_fullscreen_stops_playback_shortcuts(self):
        w = self.window
        for exit_fullscreen in (w.fullscreen_button.click, w.showNormal):
            self.assertTrue(w.start_slideshow())
            self.assertTrue(w._slideshow)
            self.assertTrue(w.isFullScreen())
            exit_fullscreen()
            self.app.processEvents()
            self.assertFalse(w._slideshow)
            self.assertFalse(w.isFullScreen())
            self.assertTrue(all(not shortcut.isEnabled()
                                for shortcut in w._slideshow_shortcuts))

    def test_slideshow_resolves_draft_then_exits_text_tool_before_playing(self):
        w = self.window
        w.add_text()
        w._begin_page_text((80, 140))
        draft = w._active_page_text
        draft.editor.setPlainText("draft must survive canceled playback")
        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Cancel):
            self.assertFalse(w.start_slideshow())
        self.assertIs(w._active_page_text, draft)
        self.assertFalse(w._slideshow)
        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Discard):
            self.assertTrue(w.start_slideshow())
        self.assertIsNone(w._active_page_text)
        self.assertIsNone(w._page_text_toolbar)
        self.assertEqual(w._tool_mode, "select")
        QTest.keyClick(w.canvas, Qt.Key.Key_Escape)
        self.assertFalse(w._slideshow)
        self.assertFalse(w.isFullScreen())

    def test_checkable_tool_state_tracks_canvas_and_can_toggle_off(self):
        w = self.window
        w._switch_tab(4)
        button = next(item for item in w._checkable_tools if item.text() == "随意画" and item.isVisible())
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "ink")
        self.assertTrue(all(item.isChecked() == (item.text() == "随意画")
                            for item in w._checkable_tools))
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "select")
        self.assertFalse(any(item.isChecked() for item in w._checkable_tools))

    def test_region_placement_buttons_show_active_state_and_clear_on_escape(self):
        w = self.window

        def tools_for(key):
            return [button for button, _label in w._ribbon_tools
                    if button.property("toolStateKey") == key]

        scenarios = (
            (2, "形状", "shape_rectangle"),
            (2, "插入图片", "insert_image"),
            (3, "裁剪页面", "crop_pages"),
            (1, "文字批注", "文字批注"),
        )
        for tab, label, key in scenarios:
            with self.subTest(tool=label):
                w.cancel_tool()
                w._switch_tab(tab)
                button = next(button for button, text in w._ribbon_tools
                              if text == label and button.isVisible())
                if key == "insert_image":
                    with patch("pdf_studio.ui.main_window.QFileDialog.getOpenFileName",
                               return_value=(str(Path(self.folder.name) / "picture.png"), "")):
                        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                else:
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)

                self.assertEqual(w._tool_mode, "rectangle" if key == "shape_rectangle" else "region")
                self.assertTrue(button.isChecked())
                self.assertTrue(all(item.isChecked() for item in tools_for(key)))
                QTest.keyClick(w.canvas, Qt.Key.Key_Escape)
                self.assertEqual(w._tool_mode, "select")
                self.assertFalse(any(item.isChecked() for item in tools_for(key)))

    def test_edit_content_button_tracks_edit_mode(self):
        w = self.window
        w._switch_tab(2)
        edit = next(button for button, label in w._ribbon_tools
                    if label == "编辑内容")
        QTest.mouseClick(edit, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "edit")
        self.assertTrue(edit.isChecked())
        QTest.keyClick(w.canvas, Qt.Key.Key_Escape)
        self.assertEqual(w._tool_mode, "select")
        self.assertFalse(edit.isChecked())

    def test_region_tool_cancellation_and_alias_state(self):
        w = self.window
        images = [button for button, _label in w._ribbon_tools
                  if button.property("toolStateKey") == "insert_image"]
        self.assertEqual(len(images), 2)
        w._switch_tab(2)
        with patch("pdf_studio.ui.main_window.QFileDialog.getOpenFileName",
                   return_value=("", "")):
            QTest.mouseClick(images[1], Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "select")
        self.assertFalse(any(button.isChecked() for button in images))

        crops = [button for button, _label in w._ribbon_tools
                 if button.property("toolStateKey") == "crop_pages"]
        self.assertEqual(len(crops), 2)
        w._switch_tab(3)
        QTest.mouseClick(crops[1], Qt.MouseButton.LeftButton)
        self.assertTrue(all(button.isChecked() for button in crops))
        QTest.keyClick(w.canvas, Qt.Key.Key_Escape)
        self.assertFalse(any(button.isChecked() for button in crops))

    def test_region_tool_rolls_back_selection_when_canvas_mode_cannot_start(self):
        w = self.window
        with patch.object(w, "set_canvas_mode", return_value=False):
            self.assertFalse(w.select_region(lambda _rect: None))
        self.assertIsNone(w._selection_action)

    def test_insert_text_tool_rolls_back_toolbar_when_canvas_mode_cannot_start(self):
        w = self.window
        with patch.object(w, "set_canvas_mode", return_value=False):
            self.assertFalse(w.add_text())
        self.assertIsNone(w._page_text_toolbar)

    def test_visual_signature_button_tracks_placement_and_dialog_cancel(self):
        w = self.window
        w._switch_tab(1)
        signature = next(button for button, label in w._ribbon_tools
                         if label == "签名")
        with patch("pdf_studio.ui.main_window.SignatureDialog.exec",
                   return_value=QDialog.DialogCode.Accepted), \
             patch("pdf_studio.ui.main_window.SignatureDialog.image_bytes",
                   return_value=b"image"):
            QTest.mouseClick(signature, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "region")
        self.assertTrue(signature.isChecked())
        QTest.keyClick(w.canvas, Qt.Key.Key_Escape)
        self.assertEqual(w._tool_mode, "select")
        self.assertFalse(signature.isChecked())

        with patch("pdf_studio.ui.main_window.SignatureDialog.exec",
                   return_value=QDialog.DialogCode.Rejected):
            QTest.mouseClick(signature, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "select")
        self.assertFalse(signature.isChecked())

    def test_slideshow_and_zoom_buttons_show_current_state(self):
        w = self.window
        w._switch_tab(0)
        tools = {label: button for button, label in w._ribbon_tools}
        play = tools["播放"]
        fit_page = tools["适合页面"]
        fit_width = tools["适合宽度"]
        actual_size = tools["实际大小"]

        QTest.mouseClick(fit_width, Qt.MouseButton.LeftButton)
        self.assertTrue(fit_width.isChecked())
        self.assertFalse(fit_page.isChecked())
        QTest.mouseClick(actual_size, Qt.MouseButton.LeftButton)
        self.assertTrue(actual_size.isChecked())
        self.assertFalse(fit_width.isChecked())
        QTest.mouseClick(fit_page, Qt.MouseButton.LeftButton)
        self.assertTrue(fit_page.isChecked())
        self.assertFalse(actual_size.isChecked())

        QTest.mouseClick(play, Qt.MouseButton.LeftButton)
        self.assertTrue(w._slideshow)
        self.assertTrue(play.isChecked())
        QTest.keyClick(w.canvas, Qt.Key.Key_Escape)
        self.assertFalse(w._slideshow)
        self.assertFalse(play.isChecked())
        QTest.mouseClick(play, Qt.MouseButton.LeftButton)
        self.assertTrue(play.isChecked())
        QTest.mouseClick(play, Qt.MouseButton.LeftButton)
        self.assertFalse(w._slideshow)
        self.assertFalse(play.isChecked())

    def test_playback_hides_editor_chrome_and_restores_reading_state(self):
        w = self.window
        w.set_view_mode("double")
        w.set_zoom(1.3)
        w._set_sidebar("缩略图")
        self.assertTrue(w.start_slideshow())
        self.app.processEvents()
        self.assertTrue(w._slideshow_bar.isVisible())
        self.assertFalse(w.app_header.isVisible())
        self.assertFalse(w.ribbon_stack.isVisible())
        self.assertFalse(w.side_rail.isVisible())
        self.assertFalse(w.thumb_panel.isVisible())
        self.assertFalse(w.standard_footer.isVisible())
        self.assertEqual(w._view_mode, "single")
        self.assertEqual(w._slideshow_page_label.text(), "1 / 7")
        w._slideshow_next_button.click()
        self.assertEqual(w.page_number, 1)
        self.assertEqual(w._slideshow_page_label.text(), "2 / 7")
        w._slideshow_previous_button.click()
        self.assertEqual(w.page_number, 0)
        self.assertFalse(w._slideshow_previous_button.isEnabled())
        self.assertTrue(w._slideshow_next_button.isEnabled())
        QTest.keyClick(w.canvas, Qt.Key.Key_End)
        self.assertEqual(w.page_number, 6)
        self.assertEqual(w._slideshow_page_label.text(), "7 / 7")
        self.assertFalse(w._slideshow_next_button.isEnabled())
        QTest.keyClick(w.canvas, Qt.Key.Key_Home)
        self.assertEqual(w.page_number, 0)
        QTest.keyClick(w.canvas, Qt.Key.Key_Down)
        self.assertEqual(w.page_number, 1)
        w._stop_slideshow()
        self.assertFalse(w._slideshow_bar.isVisible())
        self.assertTrue(w.app_header.isVisible())
        self.assertTrue(w.ribbon_stack.isVisible())
        self.assertTrue(w.side_rail.isVisible())
        self.assertTrue(w.thumb_panel.isVisible())
        self.assertTrue(w.standard_footer.isVisible())
        self.assertEqual(w._view_mode, "double")
        self.assertEqual(w.page_number, 1)
        self.assertAlmostEqual(w.zoom, 1.3, places=2)
        self.assertIsNone(w._fit_mode)

    def test_speech_controls_are_hidden_from_the_ribbon(self):
        w = self.window
        w._switch_tab(5)
        tools = {label: button for button, label in w._ribbon_tools}
        self.assertNotIn("本地朗读", tools)
        self.assertNotIn("停止朗读", tools)

    def test_canceling_pending_text_restores_canvas_tool_buttons(self):
        w = self.window
        w._begin_text_annotation(pdf.Rect(80, 140, 300, 220))
        w._active_text_annotation.editor.setPlainText("keep this draft")
        hand = w.hand_button
        select = w.select_button
        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Cancel):
            QTest.mouseClick(hand, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "select")
        self.assertFalse(hand.isChecked())
        self.assertTrue(select.isChecked())
        self.assertEqual(w._active_text_annotation.editor.toPlainText(),
                         "keep this draft")

    def test_insert_text_aliases_share_active_state_across_tabs(self):
        w = self.window
        buttons = {button.text(): button for button, _ in w._ribbon_tools
                   if button.property("toolStateKey") == "insert_text"}
        insert = buttons["文字"]
        edit = buttons["插入文字"]
        QTest.mouseClick(insert, Qt.MouseButton.LeftButton)
        self.assertTrue(insert.isChecked())
        self.assertTrue(edit.isChecked())
        w._switch_tab(2)
        self.assertTrue(insert.isChecked())
        self.assertTrue(edit.isChecked())
        QTest.mouseClick(edit, Qt.MouseButton.LeftButton)
        self.assertFalse(insert.isChecked())
        self.assertFalse(edit.isChecked())
        self.assertEqual(w._tool_mode, "select")

    def test_turning_off_insert_text_prompts_before_discarding_draft(self):
        w = self.window
        w._switch_tab(1)
        insert = next(button for button, label in w._ribbon_tools
                      if label == "文字")
        alias = next(button for button, label in w._ribbon_tools
                     if label == "插入文字")
        QTest.mouseClick(insert, Qt.MouseButton.LeftButton)
        self.assertTrue(insert.isChecked())
        self.assertTrue(alias.isChecked())
        w._begin_page_text((80, 140))
        draft = w._active_page_text
        draft.editor.setPlainText("Do not silently discard this")

        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Cancel) as question:
            QTest.mouseClick(insert, Qt.MouseButton.LeftButton)
        question.assert_called_once()
        self.assertIs(w._active_page_text, draft)
        self.assertEqual(draft.editor.toPlainText(), "Do not silently discard this")
        self.assertEqual(w._tool_mode, "insert_text")
        self.assertTrue(insert.isChecked())
        self.assertTrue(alias.isChecked())

        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Discard):
            QTest.mouseClick(insert, Qt.MouseButton.LeftButton)
        self.assertIsNone(w._active_page_text)
        self.assertEqual(w._tool_mode, "select")
        self.assertFalse(insert.isChecked())
        self.assertFalse(alias.isChecked())

    def test_ribbon_reading_mode_buttons_follow_footer_selection(self):
        w = self.window
        buttons = {button.text(): button for button, _ in w._ribbon_tools
                   if button.text() in ("单页", "双页", "连续阅读")}
        modes = (("单页", "single", 0),
                 ("双页", "double", 2),
                 ("连续阅读", "continuous", 1))
        for label, mode, combo_index in modes:
            QTest.mouseClick(buttons[label], Qt.MouseButton.LeftButton)
            self.assertEqual(w._view_mode, mode)
            self.assertEqual(w.view_combo.currentIndex(), combo_index)
            self.assertEqual([button.isChecked() for button in buttons.values()],
                             [button.text() == label for button in buttons.values()])
        w.view_combo.setCurrentIndex(2)
        self.assertTrue(buttons["双页"].isChecked())
        self.assertFalse(buttons["单页"].isChecked())
        self.assertFalse(buttons["连续阅读"].isChecked())

    def test_fullscreen_entries_track_window_state_and_each_other(self):
        w = self.window
        w._switch_tab(5)
        ribbon_button = next(button for button, label in w._ribbon_tools
                             if label == "全屏")
        footer_button = w.fullscreen_button
        self.assertFalse(w.isFullScreen())
        self.assertFalse(footer_button.isChecked())
        self.assertFalse(ribbon_button.isChecked())
        self.assertEqual(footer_button.toolTip(), "进入全屏")

        footer_button.click()
        self.app.processEvents()
        self.assertTrue(w.isFullScreen())
        self.assertTrue(footer_button.isChecked())
        self.assertTrue(ribbon_button.isChecked())
        self.assertEqual(footer_button.toolTip(), "退出全屏")

        ribbon_button.click()
        self.app.processEvents()
        self.assertFalse(w.isFullScreen())
        self.assertFalse(footer_button.isChecked())
        self.assertFalse(ribbon_button.isChecked())
        self.assertEqual(footer_button.toolTip(), "进入全屏")

        w.showFullScreen()
        self.app.processEvents()
        self.assertTrue(footer_button.isChecked())
        self.assertTrue(ribbon_button.isChecked())
        w.showNormal()
        self.app.processEvents()
        self.assertFalse(footer_button.isChecked())
        self.assertFalse(ribbon_button.isChecked())

    def test_non_mode_commands_preserve_or_clear_canvas_tool_state_appropriately(self):
        w = self.window
        w._switch_tab(4)
        ink = next(button for button in w._checkable_tools
                    if button.text() == "随意画" and button.isVisible())
        QTest.mouseClick(ink, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "ink")

        fit_page = next(button for button, label in w._ribbon_tools
                        if label == "适合页面")
        QTest.mouseClick(fit_page, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "ink")
        self.assertTrue(ink.isChecked())

        w._switch_tab(2)
        redact = next(button for button, label in w._ribbon_tools
                      if label == "涂黑")
        QTest.mouseClick(redact, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "region")
        self.assertFalse(ink.isChecked())
        self.assertEqual(w._active_tool_label, "redact")
        self.assertTrue(redact.isCheckable())
        self.assertTrue(redact.isChecked())
        with patch("pdf_studio.ui.main_window.RedactionPreviewDialog.exec",
                   return_value=QDialog.DialogCode.Rejected):
            w._region_selected(pdf.Rect(60, 60, 110, 110), page_number=0)
        self.assertEqual(w._tool_mode, "select")
        self.assertFalse(redact.isChecked())

        QTest.mouseClick(redact, Qt.MouseButton.LeftButton)
        self.assertTrue(redact.isChecked())
        QTest.keyClick(w.canvas, Qt.Key.Key_Escape)
        self.assertEqual(w._tool_mode, "select")
        self.assertFalse(redact.isChecked())

    def test_redaction_tool_does_not_stay_checked_when_region_mode_cannot_start(self):
        w = self.window
        w._switch_tab(2)
        redact = next(button for button, label in w._ribbon_tools
                      if label == "涂黑")
        with patch.object(w, "_resolve_pending_inline_edits", return_value=False):
            QTest.mouseClick(redact, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "select")
        self.assertIsNone(w._active_tool_label)
        self.assertFalse(redact.isChecked())

    def test_rejected_region_mode_clears_stale_selection_callback(self):
        w = self.window
        old_callback = lambda _rect: None
        w._selection_action = old_callback
        with patch.object(w, "_resolve_pending_inline_edits", return_value=True), \
             patch.object(w, "set_canvas_mode", return_value=False):
            self.assertFalse(w.select_region(lambda _rect: None))
        self.assertIsNone(w._selection_action)

    def test_canceling_checkable_commands_does_not_leave_false_active_state(self):
        w = self.window
        w._switch_tab(4)
        replacement = next(button for button, label in w._ribbon_tools
                           if label == "替换符")
        caret = next(button for button, label in w._ribbon_tools
                     if label == "插入符")
        with patch("pdf_studio.ui.main_window.QInputDialog.getMultiLineText",
                   return_value=("", False)):
            QTest.mouseClick(replacement, Qt.MouseButton.LeftButton)
            QTest.mouseClick(caret, Qt.MouseButton.LeftButton)
        self.assertFalse(replacement.isChecked())
        self.assertFalse(caret.isChecked())
        self.assertEqual(w._tool_mode, "select")
        self.assertIsNone(w._active_tool_label)

    def test_form_button_rolls_back_when_document_has_no_fields(self):
        w = self.window
        w._switch_tab(5)
        form = next(button for button, label in w._ribbon_tools
                    if label == "点击表单")
        with patch("pdf_studio.ui.main_window.QMessageBox.information"):
            QTest.mouseClick(form, Qt.MouseButton.LeftButton)
        self.assertEqual(w._tool_mode, "select")
        self.assertFalse(form.isChecked())
        self.assertIsNone(w._active_tool_label)

    def test_escape_exits_tools_from_scroll_and_footer_focus(self):
        w = self.window
        w.activateWindow()
        for label in ("随意画", "高亮文本"):
            with self.subTest(tool=label):
                w._switch_tab(4)
                button = next(button for button, text in w._ribbon_tools
                              if text == label and button.isVisible())
                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                w.scroll.setFocus()
                QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Escape)
                self.assertEqual(w._tool_mode, "select")
                self.assertFalse(button.isChecked())

                QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                w.zoom_slider.setFocus()
                QTest.keyClick(w.zoom_slider, Qt.Key.Key_Escape)
                self.assertEqual(w._tool_mode, "select")
                self.assertFalse(button.isChecked())

    def test_escape_in_annotation_editor_cancels_without_shortcut_conflicts(self):
        w = self.window
        w._begin_text_annotation(pdf.Rect(80, 140, 300, 220))
        w._active_text_annotation.editor.setPlainText("cancel with Escape")
        QTest.keyClick(w._active_text_annotation.editor, Qt.Key.Key_Escape)
        self.assertIsNone(w._active_text_annotation)
        self.assertFalse(w.document.dirty)

    def test_modal_escape_closes_dialog_without_canceling_canvas_tool(self):
        w = self.window
        w.start_ink()
        dialog = QDialog(w)
        dialog.setWindowModality(Qt.WindowModality.WindowModal)
        dialog.show()
        self.app.processEvents()
        QTest.keyClick(dialog, Qt.Key.Key_Escape)
        self.assertFalse(dialog.isVisible())
        self.assertEqual(w._tool_mode, "ink")
        dialog.deleteLater()

    def test_annotation_commands_reveal_hidden_annotations(self):
        w = self.window
        for label in ("随意画", "高亮文本", "下划线", "删除线", "矩形框",
                      "区域高亮", "插入符", "替换符", "文字批注", "注解"):
            with self.subTest(tool=label):
                w.cancel_tool()
                w._switch_tab(4)
                if w.annotations_visible:
                    w.toggle_annotations()
                button = next(button for button, text in w._ribbon_tools
                              if text == label and button.isVisible())
                with patch("pdf_studio.ui.main_window.QInputDialog.getMultiLineText",
                           return_value=("annotation text", True)):
                    QTest.mouseClick(button, Qt.MouseButton.LeftButton)
                self.assertTrue(w.annotations_visible)
                visibility = next(button for button, text in w._ribbon_tools
                                  if text == "批注显示")
                self.assertTrue(visibility.isChecked())

    def test_visibility_toggle_is_safe_without_document_in_continuous_mode(self):
        empty = MainWindow()
        try:
            empty.set_view_mode("continuous")
            empty.toggle_annotations()
            self.assertFalse(empty.annotations_visible)
            empty.toggle_annotations()
            self.assertTrue(empty.annotations_visible)
        finally:
            empty.close()
            empty.deleteLater()

    def test_canceled_content_mode_keeps_draft_and_existing_status(self):
        w = self.window
        w.add_text()
        w._begin_page_text((80, 140))
        w._active_page_text.editor.setPlainText("keep this text")
        previous_status = w.status_message.text()
        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Cancel):
            self.assertFalse(w.edit_content())
        self.assertEqual(w._tool_mode, "insert_text")
        self.assertEqual(w.status_message.text(), previous_status)
        w._cancel_page_text()

    def test_text_export_button_handles_cancel_success_and_write_failure(self):
        w = self.window
        w._switch_tab(5)
        button = next(button for button, label in w._ribbon_tools
                      if label == "提取文本")
        output = Path(self.folder.name) / "exported-ui.txt"
        with patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                   return_value=("", "")), \
             patch("pdf_studio.ui.main_window.export_document_text") as export:
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            export.assert_not_called()
        with patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                   return_value=(str(output), "")):
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertIn("READING TEST / PAGE 7", output.read_text(encoding="utf-8"))
        before = output.read_bytes()
        with patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                   return_value=(str(output), "")), \
             patch("pdf_studio.core.text_export.os.replace", side_effect=OSError("写入失败")), \
             patch("pdf_studio.ui.main_window.QMessageBox.warning") as warning:
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            warning.assert_called_once()
        self.assertEqual(output.read_bytes(), before)

    def test_text_export_rejects_restricted_pdf_before_opening_picker(self):
        restricted_path = Path(self.folder.name) / "restricted-text-ui.pdf"
        with pdf.open(self.path) as source:
            source.save(restricted_path, encryption=pdf.PDF_ENCRYPT_AES_256,
                        user_pw="reader", owner_pw="owner", permissions=pdf.PDF_PERM_PRINT)
        w = self.window
        w.document.close()
        w.document = PdfDocument(restricted_path)
        self.assertTrue(w.document.authenticate("reader"))
        with patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName") as picker, \
             patch("pdf_studio.ui.main_window.QMessageBox.warning") as warning:
            w.extract_text()
            picker.assert_not_called()
            warning.assert_called_once()

    def test_reading_theme_menu_updates_pages_and_keeps_selection_visible(self):
        w = self.window
        button = next(item for item, label in w._ribbon_tools
                      if label == "阅读模式")
        actions = w._reading_theme_actions
        self.assertEqual(button.popupMode().name, "InstantPopup")
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        QTest.qWait(20)
        self.assertTrue(button.menu().isVisible())
        self.assertFalse(button.isChecked())
        button.menu().hide()
        self.assertEqual(set(actions), {
            "standard", "eye_care", "warm", "paper", "gray",
            "blue", "night",
        })
        self.assertFalse(button.isChecked())
        for theme in ("eye_care", "warm", "paper", "gray",
                      "blue", "night", "standard"):
            actions[theme].trigger()
            self.assertEqual(w.reading_theme, theme)
            self.assertEqual(w.night_mode, theme == "night")
            self.assertEqual(button.isChecked(), theme != "standard")
            self.assertTrue(all(canvas.reading_theme == theme
                                for canvas in w._canvas_by_page.values()))
            self.assertEqual(actions[theme].isChecked(), True)
            self.assertIn(actions[theme].text(), button.toolTip())

        # The same choice must reach lazy continuous-reading slots and canvases.
        w.set_view_mode("continuous")
        QTest.qWait(100)
        actions["blue"].trigger()
        self.assertEqual(len(w._canvas_by_page), w.document.page_count)
        self.assertTrue(all(canvas.reading_theme == "blue"
                            for canvas in w._canvas_by_page.values()))
        number = next((page for page, canvas in w._canvas_by_page.items()
                       if not isinstance(canvas, PagePlaceholder)), None)
        if number is not None:
            w._dematerialize_continuous_page(number)
            self.assertEqual(w._canvas_by_page[number].reading_theme, "blue")
            w._materialize_continuous_page(number)
            self.assertEqual(w._canvas_by_page[number].reading_theme, "blue")

    def test_reading_theme_tints_pdf_page_and_night_mode_inverts_it(self):
        w = self.window
        canvas = w._canvas_by_page[w.page_number]
        origin = canvas.page_origin()
        sample = (round(origin.x() + 8), round(origin.y() + 8))

        def sample_color(theme):
            w.set_reading_theme(theme)
            image = QImage(canvas.size(), QImage.Format.Format_ARGB32)
            image.fill(Qt.GlobalColor.transparent)
            canvas.render(image)
            return image.pixelColor(*sample)

        standard = sample_color("standard")
        green = sample_color("eye_care")
        night = sample_color("night")
        self.assertGreater(green.green(), green.red())
        self.assertGreater(green.green(), green.blue())
        self.assertLess(max(night.red(), night.green(), night.blue()), 40)
        self.assertGreater(standard.red(), 240)

    def test_annotation_visibility_state_tracks_repeated_clicks_and_reopening(self):
        w = self.window
        w._switch_tab(4)
        button = next(item for item, label in w._ribbon_tools
                      if label == "批注显示")
        self.assertTrue(button.isChecked())
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertFalse(w.annotations_visible)
        self.assertFalse(button.isChecked())
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertTrue(w.annotations_visible)
        self.assertTrue(button.isChecked())

        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.assertFalse(button.isChecked())
        self.assertTrue(w._open_path(str(self.path)))
        self.assertTrue(w.annotations_visible)
        self.assertTrue(button.isChecked())

    def test_search_is_incremental_and_new_query_replaces_old_scan(self):
        w = self.window
        w._search_batch_size = 1
        w.search_box.setText("PAGE 6")
        w.search_text()
        self.assertTrue(w._search_timer.isActive())
        w.step_search(1)
        w.search_box.setText("PAGE 2")
        w.search_text()
        self.assertTrue(w._search_timer.isActive())
        QTest.qWait(100)
        self.assertFalse(w._search_timer.isActive())
        self.assertIn("第 2 页", w.search_count.text())
        self.assertIn("1/1 处", w.search_count.text())
        self.assertEqual(w.page_number, 1)
        self.assertIn(1, w.search_hits)
        self.assertNotIn(5, w.search_hits)
        w.document.set_metadata(title="Edited during session")
        w._after_edit()
        self.assertEqual(w.search_hits, {})
        self.assertEqual(w._search_matches, [])
        self.assertEqual(w.search_count.text(), "")

    def test_search_yields_after_time_budget_on_slow_pages(self):
        w = self.window
        w._search_batch_size = 20
        w.search_box.setText("PAGE")
        w.search_text()
        w._search_timer.stop()
        calls = []
        original = w.document.search_page_match_details

        def slow_page(*args, **kwargs):
            time.sleep(.005)
            calls.append(args[0])
            return original(*args, **kwargs)

        with patch.object(w.document, "search_page_match_details",
                          side_effect=slow_page):
            w._search_batch()

        self.assertGreaterEqual(len(calls), 1)
        self.assertLess(len(calls), 20)
        self.assertEqual(w._search_page, len(calls))
        self.assertTrue(w._search_timer.isActive())

    def test_mode_buttons_align_with_the_ribbon_tool_groups(self):
        w = self.window

        def icon_visual_center(button):
            pixmap = button.icon().pixmap(button.iconSize())
            image = pixmap.toImage()
            painted_rows = [
                y for y in range(image.height())
                if any(image.pixelColor(x, y).alpha() > 0
                       for x in range(image.width()))
            ]
            if not painted_rows:
                return None
            return (painted_rows[0] + painted_rows[-1]) / 2

        for index, ribbon in enumerate(w._ribbons):
            w._switch_tab(index)
            self.app.processEvents()
            buttons = [button for button, _label in w._ribbon_tools
                       if ribbon.isAncestorOf(button)]
            with self.subTest(tab=index):
                self.assertIs(buttons[0].parentWidget(), buttons[1].parentWidget())
                self.assertEqual({button.mapTo(ribbon, QPoint()).y()
                                  for button in buttons}, {7})
                self.assertEqual(len({button.height() for button in buttons}), 1)
                centers = {button: icon_visual_center(button) for button in buttons}
                typical_icon_center = median(center for center in centers.values()
                                             if center is not None)
                for button in buttons[:2]:
                    self.assertIsNotNone(centers[button])
                    self.assertLessEqual(
                        abs(centers[button] - typical_icon_center), 1.5,
                        f"{button.text()} icon baseline drifted in ribbon {index}")
        w.resize(1100, 760)
        QTest.qWait(100)
        for index, ribbon in enumerate(w._ribbons):
            w._switch_tab(index)
            self.app.processEvents()
            viewport = w.ribbon_stack.widget(index).viewport()
            for caption in ribbon.findChildren(QLabel):
                with self.subTest(tab=index, caption=caption.text()):
                    self.assertLessEqual(caption.mapTo(viewport,
                        caption.rect().bottomLeft()).y(), viewport.height())

    def test_every_ribbon_action_has_a_named_icon_mapping(self):
        missing = sorted({label for _button, label in self.window._ribbon_tools}
                         - set(ICON_NAMES))
        self.assertEqual(missing, [])
        for button, label in self.window._ribbon_tools:
            with self.subTest(label=label):
                self.assertFalse(button.icon().isNull())

    def test_empty_reading_mode_clicks_keep_the_welcome_preview_in_place(self):
        empty = MainWindow()
        try:
            empty.show()
            QTest.qWait(100)
            def geometry():
                return (empty.geometry(), empty.scroll.geometry(),
                        empty.scroll.viewport().geometry(), empty.canvas.size(),
                        empty.canvas.mapTo(empty.scroll.viewport(), QPoint()))
            before = geometry()
            policy = empty.scroll.verticalScrollBarPolicy()
            buttons = {label: button for button, label in empty._ribbon_tools
                       if label in ("单页", "双页", "连续阅读")}
            for label, mode, index in (("双页", "double", 2),
                                       ("连续阅读", "continuous", 1),
                                       ("单页", "single", 0),
                                       ("连续阅读", "continuous", 1)):
                with self.subTest(mode=mode):
                    QTest.mouseClick(buttons[label], Qt.MouseButton.LeftButton)
                    QTest.qWait(50)
                    self.assertEqual(empty._view_mode, mode)
                    self.assertEqual(empty.view_combo.currentIndex(), index)
                    self.assertTrue(buttons[label].isChecked())
                    self.assertEqual(empty.scroll.verticalScrollBarPolicy(), policy)
                    self.assertEqual(geometry(), before)
            empty.view_combo.setCurrentIndex(2)
            QTest.qWait(50)
            self.assertTrue(buttons["双页"].isChecked())
            self.assertEqual(geometry(), before)
        finally:
            empty.close()
            empty.deleteLater()

    def test_clicking_the_current_reading_mode_preserves_zoom_and_scroll(self):
        w = self.window
        for mode, label in (("single", "单页"), ("continuous", "连续阅读")):
            w.set_view_mode(mode)
            w.show_page(3)
            w.set_zoom(1.6)
            QTest.qWait(120)
            w.scroll.verticalScrollBar().setValue(200)
            QTest.qWait(60)
            before = (w.zoom, w._fit_mode, w.scroll.verticalScrollBar().value(),
                      w._workspace_key, w._navigation_generation)
            button = next(button for button, text in w._ribbon_tools if text == label)
            QTest.mouseClick(button, Qt.MouseButton.LeftButton)
            QTest.qWait(60)
            with self.subTest(mode=mode):
                self.assertEqual((w.zoom, w._fit_mode,
                                  w.scroll.verticalScrollBar().value(),
                                  w._workspace_key, w._navigation_generation), before)

    def test_switching_reading_modes_keeps_the_page_point_under_viewport_center(self):
        w = self.window
        w.fit_page()
        w.show_page(3)
        QTest.qWait(100)
        before = w._capture_reading_anchor()
        self.assertEqual(before[0], 3)
        self.assertAlmostEqual(before[1], .5, delta=.025)

        w.set_view_mode("continuous")
        QTest.qWait(100)
        continuous = w._capture_reading_anchor()
        self.assertEqual(continuous[0], before[0])
        self.assertAlmostEqual(continuous[1], before[1], delta=.025)
        self.assertAlmostEqual(continuous[2], before[2], delta=.025)

        w.set_view_mode("single")
        QTest.qWait(100)
        self.assertEqual(w.page_number, before[0])

    def test_search_controls_remain_in_place_during_scan_cancel_and_long_counts(self):
        w = self.window
        w.focus_search()
        self.app.processEvents()
        widgets = (w.search_field, w.search_box, w.search_case_toggle,
                   w.search_word_toggle, w.search_regex_toggle,
                   w.search_action_button, w.search_previous, w.search_next)
        before = {widget: widget.geometry() for widget in widgets}
        compact_height = w.search_controls.height()
        self.assertTrue(w.search_count.isHidden())
        self.assertTrue(w.search_cancel_button.isHidden())
        w._search_batch_size = 1
        w.search_box.setText("PAGE")
        QTest.mouseClick(w.search_action_button, Qt.MouseButton.LeftButton)
        w._search_timer.stop()
        self.app.processEvents()
        self.assertTrue(w.search_cancel_button.isVisible())
        self.assertTrue(w.search_count.isVisible())
        self.assertGreater(w.search_controls.height(), compact_height)
        self.assertEqual({widget: widget.geometry() for widget in widgets}, before)
        QTest.mouseClick(w.search_cancel_button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertFalse(w.search_cancel_button.isVisible())
        self.assertTrue(w.search_count.isHidden())
        self.assertLessEqual(
            w.search_controls.height(), compact_height,
            f"controls={w.search_controls.size().toTuple()}, "
            f"count={w.search_count.geometry().getRect()}/hidden={w.search_count.isHidden()}, "
            f"cancel={w.search_cancel_button.geometry().getRect()}/hidden={w.search_cancel_button.isHidden()}, "
            f"layout={w.search_controls.layout().sizeHint().toTuple()}")
        self.assertEqual({widget: widget.geometry() for widget in widgets}, before)
        w._set_search_count("第 10000 页 · 10000/100000 处 · 共 100000 页")
        self.app.processEvents()
        self.assertEqual({widget: widget.geometry() for widget in widgets}, before)
        self.assertLessEqual(w.search_count.heightForWidth(w.search_count.width()),
                             w.search_count.height())

    def test_search_rows_fit_sidebar_at_narrow_and_wide_window_sizes(self):
        w = self.window
        w.focus_search()
        w._set_search_count("正在搜索 0/7 页")
        w.search_cancel_button.show()
        for width in (1100, 1440):
            w.resize(width, 850)
            QTest.qWait(100)
            with self.subTest(width=width):
                self.assertEqual(w.search_field.y(), w.search_action_button.y())
                self.assertEqual(w.search_field.height(), w.search_action_button.height())
                self.assertGreaterEqual(w.search_box.width(), 150)
                self.assertGreaterEqual(w.search_action_button.x() -
                                        w.search_field.geometry().right() - 1, 6)
                self.assertGreater(w.search_previous.y(),
                                   w.search_field.geometry().bottom())
                row = (w.search_previous, w.search_next)
                for widget in row:
                    self.assertEqual(widget.y(), w.search_previous.y())
                    self.assertTrue(w.search_controls.rect().contains(widget.geometry()))
                for left, right in zip(row, row[1:]):
                    self.assertGreaterEqual(right.x() - left.geometry().right() - 1, 5)
                centers = [
                    widget.mapTo(w.search_controls, QPoint()).x() + widget.width() / 2
                    for widget in row
                ]
                self.assertAlmostEqual(sum(centers) / len(centers),
                                       w.search_controls.width() / 2, delta=1)
                for widget in (w.search_count, w.search_cancel_button):
                    self.assertTrue(w.search_controls.rect().contains(widget.geometry()))
                toggles = (w.search_case_toggle, w.search_word_toggle,
                           w.search_regex_toggle)
                for toggle in toggles:
                    self.assertTrue(w.search_field.rect().contains(toggle.geometry()))

    def test_search_navigation_chevrons_are_large_centered_and_icon_only(self):
        for button in (self.window.search_previous, self.window.search_next):
            with self.subTest(button=button.toolTip()):
                self.assertEqual(button.toolButtonStyle(),
                                 Qt.ToolButtonStyle.ToolButtonIconOnly)
                self.assertEqual(button.text(), "")
                self.assertGreaterEqual(button.iconSize().width(), 22)
                self.assertGreaterEqual(button.iconSize().height(), 22)
                image = button.icon().pixmap(button.iconSize()).toImage()
                painted = [
                    (x, y)
                    for y in range(image.height())
                    for x in range(image.width())
                    if image.pixelColor(x, y).alpha() > 0
                ]
                self.assertTrue(painted)
                left = min(x for x, _y in painted)
                right = max(x for x, _y in painted)
                top = min(y for _x, y in painted)
                bottom = max(y for _x, y in painted)
                self.assertGreaterEqual(right - left + 1, 9)
                self.assertGreaterEqual(bottom - top + 1, 14)
                self.assertAlmostEqual((left + right) / 2,
                                       (image.width() - 1) / 2, delta=1)
                self.assertAlmostEqual((top + bottom) / 2,
                                       (image.height() - 1) / 2, delta=1)

    def test_search_results_show_pages_and_navigation_keeps_layout_stable(self):
        w = self.window
        w._search_batch_size = 20
        w.search_box.setText("PAGE")
        w.search_text()
        QTest.qWait(100)

        self.assertEqual(w.search_results_list.count(), 7)
        self.assertEqual(
            [w.search_results_list.itemWidget(w.search_results_list.item(row)).heading.text()
             for row in range(w.search_results_list.count())],
            [f"第 {page} 页   ·   1 处" for page in range(1, 8)],
        )
        self.assertIn("共 7 页", w.search_count.text())
        self.assertIs(w.sidebar_stack.currentWidget(), w.search_panel)
        self.assertIs(w.search_controls.parentWidget(), w.search_panel)
        self.assertIs(w.search_results_list.parentWidget(), w.search_panel)
        self.assertTrue(w.search_panel.isVisible())
        self.assertGreater(w.search_box.width(), 0)
        self.assertGreater(w.search_action_button.width(), 0)
        self.assertEqual(w.search_field.y(), w.search_action_button.y())
        self.assertGreater(w.search_previous.y(), w.search_field.y())
        self.assertEqual(w.search_previous.y(), w.search_next.y())
        self.assertEqual(w.search_case_toggle.text(), "Aa")
        self.assertEqual(w.search_word_toggle.text(), "ab")
        self.assertEqual(w.search_regex_toggle.text(), ".*")
        self.assertIs(w.search_box.parentWidget(), w.search_field)
        for toggle in (w.search_case_toggle, w.search_word_toggle,
                       w.search_regex_toggle):
            self.assertIs(toggle.parentWidget(), w.search_field)
        self.assertTrue(w.search_previous.isEnabled())
        self.assertTrue(w.search_next.isEnabled())
        self.assertTrue(w._sidebar_buttons["搜索"].isChecked())

        item = w.search_results_list.item(2)
        QTest.mouseClick(w.search_results_list.viewport(), Qt.MouseButton.LeftButton,
                         pos=w.search_results_list.visualItemRect(item).center())
        self.assertEqual(w.page_number, 2)
        self.assertEqual(w.search_results_list.currentRow(), 2)
        self.assertIn("第 3 页", w.search_count.text())
        row_widget = w.search_results_list.itemWidget(item)
        self.assertIn("TEST / PAGE 3", row_widget.excerpts.text())

        class EnabledChangeSpy(QObject):
            def __init__(self):
                super().__init__()
                self.events = []

            def eventFilter(self, _obj, event):
                if event.type() == QEvent.Type.EnabledChange:
                    self.events.append(event.type())
                return False

        spy = EnabledChangeSpy()
        for button, _label in w._ribbon_tools:
            button.installEventFilter(spy)
        ribbon_index = w.ribbon_stack.currentIndex()
        checked = [button.isChecked() for button, _label in w._ribbon_tools]
        geometry = {widget: widget.geometry() for widget in
                    (w.ribbon_stack, w.search_panel, w.search_controls,
                     w.search_results_list, w.document_title.parentWidget())}
        w.step_search(1)
        self.app.processEvents()
        self.assertEqual(w.page_number, 3)
        self.assertEqual(w.ribbon_stack.currentIndex(), ribbon_index)
        self.assertEqual([button.isChecked() for button, _label in w._ribbon_tools], checked)
        self.assertEqual({widget: widget.geometry() for widget in geometry}, geometry)
        self.assertEqual(spy.events, [])

    def test_search_results_show_one_excerpt_per_page_without_overlapping_text(self):
        w = self.window
        w._search_matches = [
            (0, pdf.Rect(10, 10, 20, 20)),
            (0, pdf.Rect(30, 10, 40, 20)),
            (0, pdf.Rect(50, 10, 60, 20)),
        ]
        w._search_match_snippets = [
            "first short excerpt",
            "second short excerpt",
            "third short excerpt",
        ]

        w._refresh_search_result_pages()

        self.assertEqual(w.search_results_list.count(), 1)
        item = w.search_results_list.item(0)
        row = w.search_results_list.itemWidget(item)
        self.assertEqual(item.text(), "")
        self.assertEqual(row.heading.text(), "第 1 页   ·   3 处")
        self.assertEqual(row.excerpts.text(), "first short excerpt")
        self.assertEqual(item.toolTip(),
                         "first short excerpt\nsecond short excerpt\nthird short excerpt")

    def test_deferred_search_scroll_ignores_closed_or_replaced_document(self):
        w = self.window
        w._search_batch_size = 20
        w.search_box.setText("PAGE")
        w.search_text()
        QTest.qWait(100)
        self.assertTrue(w._search_matches)

        document = w.document
        w._go_to_search_match()
        w.document = None
        QTest.qWait(1)
        w.document = document
        self.assertEqual(self._qt_errors, [])

        w._go_to_search_match()
        w._navigation_generation += 1
        QTest.qWait(1)
        self.assertEqual(self._qt_errors, [])

    def test_search_panel_stays_hidden_until_a_document_is_open(self):
        empty_window = MainWindow()
        try:
            self.assertTrue(empty_window.thumb_panel.isHidden())
            self.assertFalse(empty_window._sidebar_buttons["搜索"].isChecked())
        finally:
            empty_window.close()
            empty_window.deleteLater()

    def test_search_results_append_without_rebuilding_existing_pages(self):
        w = self.window
        w._search_batch_size = 1
        w.search_box.setText("PAGE")
        w.search_text()
        w._search_timer.stop()
        removals = []
        w.search_results_list.model().rowsRemoved.connect(
            lambda *_args: removals.append(True))

        w._search_batch()
        self.assertEqual(w.search_results_list.count(), 1)
        first_page = w.search_results_list.itemWidget(
            w.search_results_list.item(0)).heading.text()
        removals_after_first_result = len(removals)
        w._search_timer.stop()

        w._search_batch()
        self.assertEqual(w.search_results_list.count(), 2)
        self.assertEqual(w.search_results_list.itemWidget(
            w.search_results_list.item(0)).heading.text(), first_page)
        self.assertEqual(len(removals), removals_after_first_result)
        w._cancel_search()

    def test_sidebar_panel_buttons_show_the_active_panel(self):
        w = self.window
        self.assertFalse(w.thumb_zoom.isVisible())
        w._set_sidebar("缩略图")
        self.assertTrue(w._sidebar_buttons["缩略图"].isChecked())
        self.assertTrue(w.thumb_zoom.isVisible())
        self.assertFalse(w._sidebar_buttons["书签"].isChecked())
        w._set_sidebar("书签")
        self.assertTrue(w._sidebar_buttons["书签"].isChecked())
        self.assertFalse(w.thumb_zoom.isVisible())
        self.assertFalse(w._sidebar_buttons["缩略图"].isChecked())
        w._set_sidebar("搜索")
        self.assertTrue(w._sidebar_buttons["搜索"].isChecked())
        self.assertFalse(w.thumb_zoom.isVisible())
        self.assertFalse(w._sidebar_buttons["书签"].isChecked())
        w._close_sidebar_panel()
        self.assertFalse(any(button.isChecked()
                             for button in w._sidebar_buttons.values()))
        w._switch_tab(3)
        w._switch_tab(0)
        self.assertFalse(w.thumb_panel.isVisible())
        self.assertFalse(any(button.isChecked()
                             for button in w._sidebar_buttons.values()))

    def test_inline_search_options_rerun_case_word_and_regex_rules(self):
        w = self.window

        def click_toggle(toggle):
            QTest.mouseClick(toggle, Qt.MouseButton.LeftButton)
            QTest.qWait(80)

        w._search_batch_size = 20
        w.search_box.setText("age")
        w.search_text()
        QTest.qWait(80)
        self.assertEqual(len(w._search_matches), 7)

        click_toggle(w.search_word_toggle)
        self.assertTrue(w.search_word_toggle.isChecked())
        self.assertEqual(w._search_matches, [])

        w.search_box.setText("page")
        w.search_text()
        QTest.qWait(80)
        self.assertEqual(len(w._search_matches), 7)
        click_toggle(w.search_case_toggle)
        self.assertTrue(w.search_case_toggle.isChecked())
        self.assertEqual(w._search_matches, [])
        click_toggle(w.search_case_toggle)
        self.assertFalse(w.search_case_toggle.isChecked())
        self.assertEqual(len(w._search_matches), 7)

        w.search_box.setText(r"PAGE \d")
        click_toggle(w.search_regex_toggle)
        self.assertTrue(w.search_regex_toggle.isChecked())
        self.assertEqual(len(w._search_matches), 7)

        w.search_box.setText("[")
        w.search_text()
        self.assertIn("正则表达式无效", w.search_count.text())
        self.assertFalse(w._search_timer.isActive())

    def test_search_can_be_canceled_and_discards_partial_results(self):
        w = self.window
        w.search_box.setText("PAGE 6")
        w.search_text()
        self.assertTrue(w._search_timer.isActive())
        self.assertTrue(w.search_cancel_button.isVisible())
        w.search_hits[0] = []
        w._search_matches.append((0, pdf.Rect(0, 0, 1, 1)))
        w.search_cancel_button.click()
        self.assertFalse(w._search_timer.isActive())
        self.assertEqual(w.search_hits, {})
        self.assertEqual(w._search_matches, [])
        self.assertFalse(w.search_cancel_button.isVisible())
        self.assertEqual(w.search_count.text(), "")

    def test_clearing_search_query_removes_highlights_and_stops_scan(self):
        w = self.window
        w._search_batch_size = 20
        w.search_box.setText("PAGE")
        w.search_text()
        QTest.qWait(100)
        self.assertTrue(w.canvas.highlights)

        w.search_box.clear()
        self.assertEqual(w.search_hits, {})
        self.assertEqual(w._search_matches, [])
        self.assertEqual(w.canvas.highlights, [])
        self.assertFalse(w.search_previous.isEnabled())
        self.assertFalse(w.search_next.isEnabled())

        w.search_box.setText("PAGE 6")
        w.search_text()
        self.assertTrue(w._search_timer.isActive())
        w.search_box.clear()
        self.assertFalse(w._search_timer.isActive())
        self.assertEqual(w.search_hits, {})
        self.assertEqual(w._search_matches, [])
        self.assertEqual(w.canvas.highlights, [])

    def test_opening_another_pdf_discards_old_search_hits(self):
        w = self.window
        w.search_box.setText("PAGE 6")
        w._search_batch_size = 20
        w.search_text()
        QTest.qWait(60)
        self.assertTrue(w.search_hits)
        other = self.folder.name + "/other.pdf"
        with pdf.open() as doc:
            doc.new_page().insert_text((72, 72), "A different file")
            doc.save(other)
        self.assertTrue(w._open_path(other))
        self.assertEqual(w.search_hits, {})
        self.assertEqual(w._search_matches, [])
        self.assertEqual(w.document.page_count, 1)

    def test_insert_text_selection_survives_save_and_reopen(self):
        w = self.window
        w.add_text()
        canvas = w.canvas
        origin = canvas.page_origin().toPoint()
        start = origin + QPoint(round(100 * w.zoom), round(180 * w.zoom))
        end = origin + QPoint(round(420 * w.zoom), round(240 * w.zoom))
        QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=start)
        QTest.mouseMove(canvas, end)
        QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=end)
        self.assertIsNotNone(w._active_page_text)
        w._active_page_text.editor.setPlainText("Inserted by workflow test")
        w._page_text_toolbar.commit_button.click()
        normalize = lambda value: value.replace("\ufb02", "fl")
        self.assertIn("Inserted by workflow test", normalize(w.document._document[0].get_text()))
        output = Path(self.folder.name) / "inserted.pdf"
        w.document.save(output)
        reopened = PdfDocument(output)
        self.assertIn("Inserted by workflow test", normalize(reopened._document[0].get_text()))
        reopened.close()


if __name__ == "__main__":
    unittest.main()
