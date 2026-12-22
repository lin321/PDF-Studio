"""End-to-end checks for page text placement, typography and Chinese dialogs."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import sys
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QFileDialog, QInputDialog, QMessageBox

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.localization import describe_error, install_chinese_ui
from pdf_studio.ui.main_window import MainWindow


class PageTextTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        install_chinese_ui(cls.app)

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.path = Path(self.temp.name) / "文字测试.pdf"
        with pdf.open() as document:
            for rotation in (0, 90):
                page = document.new_page(width=500, height=700)
                page.insert_text((30, 50), "KEEP ORIGINAL")
                page.set_rotation(rotation)
            document.save(self.path)
        self.errors = []
        self.old_hook = sys.excepthook
        sys.excepthook = lambda kind, error, traceback: self.errors.append(error)
        self.window = MainWindow()
        self.recovery = Path(self.temp.name) / "recovery"
        self.recovery.mkdir()
        self.recovery_patch = patch.object(self.window, "_recovery_directory", return_value=self.recovery)
        self.recovery_patch.start()
        self.window.show()
        self.app.processEvents()
        self.assertTrue(self.window._open_path(self.path))
        self.app.processEvents()

    def tearDown(self):
        w = self.window
        w._cancel_text_annotation()
        w._cancel_page_text()
        if w.document:
            w.document.close()
            w.document = None
        w.close()
        w.deleteLater()
        self.app.processEvents()
        self.recovery_patch.stop()
        sys.excepthook = self.old_hook
        self.temp.cleanup()
        self.assertEqual(self.errors, [])

    def click_page(self, x=80, y=140):
        canvas = self.window.canvas
        origin = canvas.page_origin().toPoint()
        QTest.mouseClick(canvas, Qt.MouseButton.LeftButton,
                         pos=origin + QPoint(round(x * canvas.scale), round(y * canvas.scale)))
        self.app.processEvents()
        return self.window._active_page_text

    def test_text_tool_opens_fixed_format_bar_before_page_click(self):
        w = self.window
        w.tab_bar.setCurrentIndex(1)
        button = next(b for b in w._checkable_tools if b.text() == "文字")
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        self.app.processEvents()
        self.assertTrue(w.page_text_context.isVisible())
        self.assertIsNone(w._active_page_text)
        toolbar = w._page_text_toolbar
        toolbar.font_size.setValue(18)
        toolbar.bold.setChecked(True)
        draft = self.click_page()
        self.assertIsNotNone(draft)
        self.assertEqual(draft.values()["fontsize"], 18)
        self.assertTrue(draft.values()["bold"])
        self.assertFalse(toolbar.commit_button.isEnabled())
        self.assertFalse(toolbar.preview_button.isEnabled())
        self.assertTrue(draft.editor.hasFocus())
        self.assertLess(toolbar.mapTo(w, QPoint()).y(), draft.mapTo(w, QPoint()).y())

    def test_chinese_styles_preview_undo_save_and_reopen(self):
        w = self.window
        w.add_text()
        draft = self.click_page()
        draft.editor.setPlainText("中文文字测试")
        toolbar = w._page_text_toolbar
        toolbar.font_size.setValue(18)
        toolbar.bold.setChecked(True)
        toolbar.italic.setChecked(True)
        toolbar.underline.setChecked(True)
        toolbar.border_width.setValue(2.25)
        toolbar.background.setChecked(True)
        toolbar.background_color = QColor("#f0e040")
        toolbar.color = QColor("#b03040")
        toolbar.format_changed.emit()
        before = w.document._revision
        toolbar.preview_button.click()
        self.assertFalse(draft._preview.isNull())
        self.assertEqual(w.document._revision, before)
        toolbar.commit_button.click()
        self.assertIsNone(w._active_page_text)
        spans = w.document.editable_text_spans(0)
        added = next(s for s in spans if "中文文字测试" in s["text"])
        self.assertAlmostEqual(added["size"], 18, delta=.1)
        self.assertTrue(added["flags"] & 16, added)
        self.assertEqual(added["color"], 0xb03040)
        self.assertIn("KEEP ORIGINAL", w.document._document[0].get_text())
        marker = w.document.editable_page_texts(0)[0]
        rect = marker["rect"]
        pixel = w.document._document[0].get_pixmap(clip=pdf.Rect(rect.x1 - 12, rect.y1 - 12,
                                                                 rect.x1 - 10, rect.y1 - 10))
        self.assertEqual(tuple(pixel.samples[:3]), (240, 224, 64))
        w.undo()
        self.assertNotIn("中文文字测试", w.document._document[0].get_text())
        w.redo()
        w.save_pdf()
        with pdf.open(self.path) as reopened:
            self.assertIn("中文文字测试", reopened[0].get_text())
            self.assertIn("KEEP ORIGINAL", reopened[0].get_text())
        self.assertFalse(w.document.dirty)

    def test_password_protection_commits_inline_text_before_encrypting(self):
        w = self.window
        w.add_text()
        draft = self.click_page()
        draft.editor.setPlainText("Protected inline text")
        output = self.path.with_name("protected-inline-text.pdf")

        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Save), \
             patch("pdf_studio.ui.password_dialog.PasswordDialog.exec",
                   return_value=QDialog.DialogCode.Accepted), \
             patch("pdf_studio.ui.password_dialog.PasswordDialog.values",
                   return_value=("long-enough-password", "long-enough-password")), \
             patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                   return_value=(str(output), "PDF 文件 (*.pdf)")), \
             patch("pdf_studio.ui.main_window.QMessageBox.information"):
            w.protect_document()

        self.assertIsNone(w._active_page_text)
        with pdf.open(output) as protected:
            self.assertTrue(protected.authenticate("long-enough-password"))
            self.assertIn("Protected inline text", protected[0].get_text())

    def test_header_undo_redo_tracks_text_draft_and_committed_page_text(self):
        w = self.window
        self.assertFalse(w.header_undo_button.isEnabled())
        self.assertFalse(w.header_redo_button.isEnabled())

        w.add_text()
        draft = self.click_page()
        QTest.keyClicks(draft.editor, "draft text")
        self.app.processEvents()
        self.assertTrue(w.header_undo_button.isEnabled())
        self.assertEqual(w.header_undo_button.isEnabled(), w.action_undo.isEnabled())
        QTest.mouseClick(w.header_undo_button, Qt.MouseButton.LeftButton)
        self.assertEqual(draft.editor.toPlainText(), "")
        self.assertFalse(w.document.can_undo)
        self.assertEqual(w.header_undo_button.isEnabled(), w.action_undo.isEnabled())

        draft.editor.setPlainText("committed text")
        w._page_text_toolbar.commit_button.click()
        self.assertIn("committed text", w.document._document[0].get_text())
        self.assertTrue(w.header_undo_button.isEnabled())
        QTest.mouseClick(w.header_undo_button, Qt.MouseButton.LeftButton)
        self.assertNotIn("committed text", w.document._document[0].get_text())
        self.assertTrue(w.header_redo_button.isEnabled())
        QTest.mouseClick(w.header_redo_button, Qt.MouseButton.LeftButton)
        self.assertIn("committed text", w.document._document[0].get_text())

    def test_next_click_commits_previous_text_and_starts_another_box(self):
        w = self.window
        w.add_text()
        self.click_page().editor.setPlainText("第一处文字")
        second = self.click_page(90, 280)
        self.assertEqual(second.editor.toPlainText(), "")
        self.assertIn("第一处文字", w.document._document[0].get_text())
        second.editor.setPlainText("第二处文字")
        w._page_text_toolbar.commit_button.click()
        self.assertIn("第二处文字", w.document._document[0].get_text())
        self.assertIn("第一处文字", w.document._document[0].get_text())

    def test_escape_cancels_draft_without_mutating_pdf(self):
        w = self.window
        w.add_text()
        draft = self.click_page()
        draft.editor.setPlainText("不应写入")
        QTest.keyClick(draft.editor, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertIsNone(w._active_page_text)
        self.assertFalse(w.page_text_context.isVisible())
        self.assertFalse(w.document.dirty)

    def test_zoom_preserves_text_box_content_style_and_pdf_size(self):
        w = self.window
        w.add_text()
        draft = self.click_page()
        draft.editor.setPlainText("缩放后继续输入")
        draft.resize(round(310 * draft.scale), round(100 * draft.scale))
        expected = draft.values()["rect"]
        w._page_text_toolbar.font_size.setValue(20)
        w.set_zoom(1.4)
        self.app.processEvents()
        draft = w._active_page_text
        self.assertEqual(draft.editor.toPlainText(), "缩放后继续输入")
        self.assertEqual(draft.values()["fontsize"], 20)
        for old, new in zip(expected, draft.values()["rect"]):
            self.assertAlmostEqual(old, new, delta=2)

    def test_overflow_keeps_draft_and_original_document(self):
        w = self.window
        w.add_text()
        draft = self.click_page()
        draft.editor.setPlainText("长段中文文字" * 200)
        revision = w.document._revision
        w._commit_page_text()
        self.assertIs(w._active_page_text, draft)
        self.assertEqual(w.document._revision, revision)
        self.assertIn("文本框", w.status_message.text())
        self.assertIn("KEEP ORIGINAL", w.document._document[0].get_text())

    def test_rotated_page_text_stays_upright_and_inside_clicked_area(self):
        w = self.window
        w.show_page(1)
        w.add_text()
        draft = self.click_page(100, 100)
        draft.editor.setPlainText("旋转页面文字")
        w._commit_page_text()
        span = next(s for s in w.document.editable_text_spans(1) if "旋转页面文字" in s["text"])
        display = w.document.display_rect(1, span["rect"])
        self.assertGreaterEqual(display.x0, 98)
        self.assertLess(display.x1, 360)
        self.assertGreaterEqual(display.y0, 98)
        self.assertLess(display.y1, 182)

    def test_freetext_annotation_toolbar_styles_preview_commit_and_reopens(self):
        w = self.window
        rect = pdf.Rect(180, 210, 390, 300)
        w._begin_text_annotation(rect, number=0)
        draft = w._active_text_annotation
        self.assertIsNotNone(draft)
        draft.editor.setPlainText("批注样式验证")
        draft.font_size.setValue(18)
        draft.font_family_combo.setCurrentText("系统字体")
        draft.bold_button.setChecked(True)
        draft.italic_button.setChecked(True)
        draft.color = QColor("#9b1c31")
        draft.fill_color = QColor("#f0e040")
        draft.fill_enabled.setChecked(True)
        draft.preview_button.setChecked(True)
        w._preview_text_annotation()
        self.assertFalse(draft._preview.isNull())
        revision = w.document._revision
        draft.confirm_button.click()
        self.assertIsNone(w._active_text_annotation)
        self.assertEqual(w.document._revision, revision + 1)

        values = w.document.editable_freetext_annotations(0)
        self.assertEqual(len(values), 1)
        self.assertEqual(values[0]["font_family"], "系统字体")
        self.assertTrue(values[0]["bold"])
        self.assertTrue(values[0]["italic"])
        for actual, expected in zip(values[0]["fill_color"],
                                    (240 / 255, 224 / 255, 64 / 255)):
            self.assertAlmostEqual(actual, expected, places=5)
        self.assertIn("批注样式验证", w.document._document[0].get_text())
        QTest.mouseClick(w.header_undo_button, Qt.MouseButton.LeftButton)
        self.assertEqual(w.document.annotation_list(), [])
        self.assertTrue(w.header_redo_button.isEnabled())
        QTest.mouseClick(w.header_redo_button, Qt.MouseButton.LeftButton)
        display = w.document.display_rect(0, values[0]["rect"])
        self.assertIsNone(w._select_text_annotation(
            ((display.x0 + display.x1) / 2, (display.y0 + display.y1) / 2), 0))
        restored_draft = w._active_text_annotation
        self.assertIsNotNone(restored_draft)
        self.assertTrue(restored_draft.bold_button.isChecked())
        self.assertTrue(restored_draft.italic_button.isChecked())
        self.assertTrue(restored_draft.fill_enabled.isChecked())
        restored_draft.editor.setPlainText("已修改批注")
        w._commit_text_annotation()
        self.assertIsNone(w._active_text_annotation, restored_draft.hint.text())
        self.assertEqual(len(w.document.annotation_list()), 1)
        self.assertEqual(w.document.annotation_list()[0]["content"], "已修改批注")
        self.assertIn("已修改批注", w.document._document[0].get_text())
        self.assertTrue(w.document.editable_freetext_annotations(0)[0]["bold"])
        w.undo()
        self.assertIn("批注样式验证", w.document._document[0].get_text())
        w.redo()
        w.document.save()

        w.document.close()
        w.document = PdfDocument(self.path)
        reopened = w.document.editable_freetext_annotations(0)
        self.assertEqual(len(reopened), 1)
        self.assertTrue(reopened[0]["bold"])
        self.assertTrue(reopened[0]["italic"])
        for actual, expected in zip(reopened[0]["fill_color"],
                                    (240 / 255, 224 / 255, 64 / 255)):
            self.assertAlmostEqual(actual, expected, places=5)
        self.assertIn("已修改批注", w.document._document[0].get_text())

    def test_cancel_navigation_keeps_pending_page_text(self):
        w = self.window
        w.add_text()
        draft = self.click_page()
        draft.editor.setPlainText("尚未提交")
        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Cancel):
            w.show_page(1)
        self.assertIs(w._active_page_text, draft)
        self.assertEqual(w.page_number, 0)

    def test_saved_text_is_clickable_and_editable_without_erasing_underlying_content(self):
        w = self.window
        w.add_text()
        draft = self.click_page(20, 30)
        draft.editor.setPlainText("覆盖上方的新增文字")
        w._commit_page_text()
        w.document.save()
        w.document.close()
        w.document = PdfDocument(self.path)
        w._workspace_key = None
        w.show_page(0)
        w.set_canvas_mode("select")
        draft = self.click_page(30, 40)
        self.assertIsNotNone(draft)
        self.assertEqual(draft.editor.toPlainText(), "覆盖上方的新增文字")
        self.assertIsNotNone(draft.object_id)
        draft.editor.setPlainText("修改后的新增文字")
        w._commit_page_text()
        page = w.document._document[0]
        self.assertIn("修改后的新增文字", page.get_text())
        self.assertNotIn("覆盖上方的新增文字", page.get_text())
        self.assertIn("KEEP ORIGINAL", page.get_text())
        self.assertEqual(len(w.document.editable_page_texts(0)), 1)
        w.undo()
        self.assertIn("覆盖上方的新增文字", w.document._document[0].get_text())
        self.assertIn("KEEP ORIGINAL", w.document._document[0].get_text())

    def test_delete_text_object_is_undoable_and_keeps_page_content(self):
        w = self.window
        w.add_text()
        draft = self.click_page(20, 30)
        draft.editor.setPlainText("需要删除的文字")
        w._commit_page_text()
        point = (25, 35)
        self.assertTrue(w._select_page_text(point, 0))
        self.assertTrue(w._page_text_toolbar.delete_button.isEnabled())
        w._page_text_toolbar.delete_button.click()
        self.assertNotIn("需要删除的文字", w.document._document[0].get_text())
        self.assertIn("KEEP ORIGINAL", w.document._document[0].get_text())
        w.undo()
        self.assertIn("需要删除的文字", w.document._document[0].get_text())
        self.assertIn("KEEP ORIGINAL", w.document._document[0].get_text())

    def test_new_text_object_can_be_dragged_undone_and_reopened_on_rotated_pages(self):
        w = self.window
        for number in (0, 1):
            with self.subTest(page_rotation=w.document.page_rotation(number)):
                w.show_page(number)
                identifier = w.document.add_styled_text(
                    number, (100, 140, 230, 200), "可移动文字对象", 16,
                    family="系统字体", color=(.1, .2, .3), bold=True,
                    fill_color=(.94, .9, .55))
                later_identifier = w.document.add_styled_text(
                    number, (300, 140, 450, 205), "后置图层", 16,
                    family="系统字体", color=(.2, .2, .2))
                stream_order = [item["id"] for item in w.document.editable_page_texts(number)]
                w.show_page(number)
                self.app.processEvents()
                w.edit_content()
                canvas = w._canvas_by_page[number]
                original = next(item for item in w.document.editable_page_texts(number)
                                if item["id"] == identifier)
                displayed = w.document.display_rect(number, original["rect"])
                origin = canvas.page_origin()
                point = QPoint(round(origin.x() + (displayed.x0 + displayed.x1) / 2 * canvas.scale),
                               round(origin.y() + (displayed.y0 + displayed.y1) / 2 * canvas.scale))

                QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=point)
                self.assertEqual(canvas.text_object_selection["id"], identifier)
                revision = w.document._revision
                delta = QPoint(24, 18)
                QTest.mousePress(canvas, Qt.MouseButton.LeftButton, pos=point)
                QTest.mouseMove(canvas, point + delta, 15)
                QTest.mouseRelease(canvas, Qt.MouseButton.LeftButton, pos=point + delta)

                moved = next(item for item in w.document.editable_page_texts(number)
                             if item["id"] == identifier)
                moved_display = w.document.display_rect(number, moved["rect"])
                self.assertEqual([item["id"] for item in w.document.editable_page_texts(number)],
                                 stream_order)
                self.assertEqual(w.document._revision, revision + 1)
                self.assertAlmostEqual(moved_display.x0, displayed.x0 + delta.x() / canvas.scale, delta=1)
                self.assertAlmostEqual(moved_display.y0, displayed.y0 + delta.y() / canvas.scale, delta=1)
                self.assertTrue(w.document.can_undo)
                extracted = w.document._document[number].get_text().replace("\n", "")
                self.assertIn("可移动文字对象", extracted)
                self.assertIn("KEEP ORIGINAL", w.document._document[number].get_text())

                w.undo()
                restored = next(item for item in w.document.editable_page_texts(number)
                                if item["id"] == identifier)
                self.assertEqual(tuple(restored["rect"]), tuple(original["rect"]))
                w.redo()
                final = next(item for item in w.document.editable_page_texts(number)
                             if item["id"] == identifier)
                saved = Path(self.temp.name) / f"移动文字-第{number + 1}页.pdf"
                w.document.save(saved)
                with pdf.open(saved) as reopened:
                    objects = PdfDocument._page_text_records(reopened[number])
                    persisted = next(values for _, values in objects if values["id"] == identifier)
                    self.assertEqual(tuple(persisted["rect"]), tuple(final["rect"]))
                    self.assertEqual([values["id"] for _, values in objects], stream_order)
                    self.assertTrue(any(values["id"] == later_identifier for _, values in objects))
                    extracted = reopened[number].get_text().replace("\n", "")
                    self.assertIn("可移动文字对象", extracted)
                    self.assertIn("KEEP ORIGINAL", reopened[number].get_text())

                revision = w.document._revision
                with self.assertRaises(ValueError):
                    w.document.move_page_text(number, identifier, pdf.Rect(-2, 140, 128, 200))
                self.assertEqual(w.document._revision, revision)

    def test_cancel_edit_restores_saved_object_without_creating_revision(self):
        w = self.window
        w.add_text()
        draft = self.click_page()
        draft.editor.setPlainText("原有新增文字")
        w._commit_page_text()
        revision = w.document._revision
        rect = w.document.editable_page_texts(0)[0]["rect"]
        hit = (rect.x0 + 3, rect.y0 + 4)
        self.assertTrue(w._select_page_text(hit, 0))
        self.assertEqual(w._active_page_text.editor.toPlainText(), "原有新增文字")
        w._active_page_text.editor.setPlainText("取消后的临时文字")
        w._cancel_page_text()
        self.assertEqual(w.document._revision, revision)
        self.assertIn("原有新增文字", w.document._document[0].get_text())
        self.assertNotIn("取消后的临时文字", w.document._document[0].get_text())

    def test_clicking_a_new_file_exits_the_old_text_tool(self):
        w = self.window
        w.add_text()
        other = Path(self.temp.name) / "other.pdf"
        with pdf.open() as document:
            document.new_page(width=400, height=600)
            document.save(other)
        self.assertTrue(w._open_path(other))
        self.assertFalse(w.page_text_context.isVisible())
        self.assertIsNone(w._page_text_toolbar)
        self.assertEqual(w._tool_mode, "select")

    def test_standard_dialog_buttons_and_file_labels_are_chinese(self):
        box = QMessageBox()
        box.setStandardButtons(QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                               | QMessageBox.StandardButton.Cancel)
        box.show()
        self.app.processEvents()
        self.assertEqual({b.text() for b in box.buttons()}, {"保存", "不保存", "取消"})
        box.close()
        dialog = QInputDialog()
        dialog.show()
        self.app.processEvents()
        self.assertEqual(dialog.okButtonText(), "确定")
        self.assertEqual(dialog.cancelButtonText(), "取消")
        dialog.close()
        files = QFileDialog()
        files.show()
        self.app.processEvents()
        self.assertEqual(files.labelText(QFileDialog.DialogLabel.Accept), "打开")
        self.assertEqual(files.labelText(QFileDialog.DialogLabel.Reject), "取消")
        self.assertEqual(files.labelText(QFileDialog.DialogLabel.FileName), "文件名：")
        files.close()

    def test_english_backend_error_has_chinese_user_message(self):
        self.assertIn("密码", describe_error(ValueError("invalid password")))
        self.assertIn("字体", describe_error(RuntimeError("font unavailable")))
        self.assertNotIn("backend", describe_error(RuntimeError("backend failed")))


if __name__ == "__main__":
    unittest.main()
