"""Workflow checks for page-operation dialogs and transactional insertion."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QSettings
from PySide6.QtTest import QTest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.localization import install_chinese_ui
from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.page_replacement import ReplacePagesDialog
from pdf_studio.ui.page_operations import (
    AddPagesDialog, ExtractPagesDialog, InsertBlankPagesDialog,
    PageSizeDialog, SplitDocumentDialog, SplitPageDialog,
)
from pdf_studio.ui.watermark_dialog import WatermarkDialog


class PageOperationsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        install_chinese_ui(cls.app)

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "source.pdf"
        self.extra_settings_paths = []
        with pdf.open() as raw:
            raw.new_page(width=500, height=700)
            raw.new_page(width=600, height=800)
            raw.new_page(width=400, height=600)
            raw.save(self.path)

    def tearDown(self):
        settings = QSettings("PDF Studio", "PDF Studio")
        settings.remove(MainWindow._reading_state_key(self.path))
        for path in self.extra_settings_paths:
            settings.remove(MainWindow._reading_state_key(path))
        settings.sync()
        self.temp.cleanup()

    def test_blank_page_dialog_returns_paper_count_and_insertion_positions(self):
        dialog = InsertBlankPagesDialog(6, 2, (595, 842))
        self.assertEqual(dialog.paper_size.currentText(), "默认页面大小")
        self.assertEqual(dialog.insertion_spec()["anchors"], [2])
        self.assertFalse(dialog.insertion_spec()["before"])
        dialog.paper_size.setCurrentText("A4")
        dialog.paper_orientation.setCurrentText("横向")
        dialog.count.setValue(3)
        dialog.page_numbers.setText("1,3-4")
        dialog.position.setCurrentText("之前")
        spec = dialog.insertion_spec()
        self.assertEqual(spec["anchors"], [0, 2, 3])
        self.assertTrue(spec["before"])
        self.assertEqual(spec["count"], 3)
        self.assertGreater(spec["width"], spec["height"])
        dialog.deleteLater()
        self.app.processEvents()

    def test_blank_page_dialog_supports_start_end_and_custom_size(self):
        dialog = InsertBlankPagesDialog(2, 0, (500, 700))
        dialog.at_beginning.setChecked(True)
        self.assertEqual(dialog.insertion_spec()["anchors"], [0])
        dialog.at_end.setChecked(True)
        self.assertEqual(dialog.insertion_spec()["anchors"], [2])
        dialog.paper_size.setCurrentText("自定义")
        dialog.width_mm.setValue(230)
        dialog.height_mm.setValue(180)
        self.assertAlmostEqual(dialog.insertion_spec()["width"], 230 * 72 / 25.4)
        self.assertAlmostEqual(dialog.insertion_spec()["height"], 180 * 72 / 25.4)
        dialog.deleteLater()
        self.app.processEvents()

    def test_page_size_dialog_matches_rotated_page_orientation_and_previews(self):
        rotated = self.root / "rotated.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=595, height=842)
            page.insert_text((70, 100), "Rotated page")
            page.set_rotation(90)
            raw.new_page(width=600, height=800)
            raw.save(rotated)
        document = PdfDocument(rotated)
        dialog = PageSizeDialog(document, 0)
        self.assertEqual(dialog.paper.currentText(), "跟随当前页")
        self.assertEqual(dialog.orientation.currentText(), "横向")
        self.assertGreater(dialog.width_mm.value(), dialog.height_mm.value())
        spec = dialog.specification()
        self.assertEqual(spec["pages"], [0, 1])
        self.assertGreater(spec["width"], spec["height"])
        for _ in range(20):
            if (not dialog.before_preview.pixmap().isNull()
                    and not dialog.after_preview.pixmap().isNull()):
                break
            QTest.qWait(50)
        self.assertFalse(dialog.before_preview.pixmap().isNull())
        self.assertFalse(dialog.after_preview.pixmap().isNull())

        dialog.paper.setCurrentText("A4")
        dialog.orientation.setCurrentText("纵向")
        self.assertLess(dialog.width_mm.value(), dialog.height_mm.value())
        self.assertAlmostEqual(dialog.specification()["width"],
                               dialog.width_mm.value() * 72 / 25.4)
        dialog.all_pages.setChecked(False)
        dialog.page_range.setText("2")
        self.assertEqual(dialog.specification()["pages"], [1])
        dialog.page_range.setText("2-9")
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertIn("页码必须", dialog.summary.text())
        dialog.reject()
        document.close()
        self.app.processEvents()

    def test_replace_pages_dialog_pairs_previews_and_rejects_mismatched_ranges(self):
        incoming = self.root / "incoming.pdf"
        with pdf.open() as raw:
            for label in ("incoming A", "incoming B", "incoming C"):
                page = raw.new_page(width=500, height=700)
                page.insert_text((60, 90), label)
            raw.save(incoming)
        document = PdfDocument(self.path)
        dialog = ReplacePagesDialog(document, [0, 2])
        dialog.load_source(incoming)
        self.assertTrue(dialog.apply_button.isEnabled())
        self.assertEqual(dialog.pair.maximum(), 2)
        self.assertEqual(dialog.specification()["sources"], [0, 1])
        dialog._refresh_preview()
        self.assertFalse(dialog.before_preview.pixmap().isNull())
        self.assertFalse(dialog.after_preview.pixmap().isNull())
        dialog.pair.setValue(2)
        dialog.source_range.setText("3,1")
        self.assertEqual(dialog.specification()["sources"], [2, 0])
        dialog.target_range.setText("1")
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertIn("页数必须一致", dialog.summary.text())
        dialog.reject()
        document.close()
        self.app.processEvents()

    def test_insert_blank_custom_size_is_one_undoable_edit_and_survives_save(self):
        document = PdfDocument(self.path)
        original_count = document.page_count
        document.insert_blank(1, 420, 595)
        self.assertEqual(document.page_count, original_count + 1)
        self.assertEqual(document.page_size(1), (420, 595))
        self.assertTrue(document.can_undo)
        document.undo()
        self.assertEqual(document.page_count, original_count)
        with document.batch_edit():
            document.insert_blank(1, 420, 595)
            document.insert_blank(2, 420, 595)
            document.insert_blank(3, 420, 595)
        self.assertEqual(document.page_count, original_count + 3)
        self.assertTrue(document.can_undo)
        output = self.root / "with-blanks.pdf"
        document.save(output)
        with pdf.open(output) as reopened:
            self.assertEqual(reopened.page_count, original_count + 3)
            self.assertEqual(tuple(reopened[1].rect)[2:], (420, 595))
        document.undo()
        self.assertEqual(document.page_count, original_count)
        document.close()

    def test_insert_blank_dialog_cancel_leaves_document_unchanged(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        original_count = window.document.page_count
        with patch.object(InsertBlankPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Rejected):
            window.insert_blank()
        self.assertEqual(window.document.page_count, original_count)
        self.assertFalse(window.document.dirty)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_delete_selected_pages_is_confirmed_single_undoable_edit(self):
        source_path = self.root / "delete-with-links.pdf"
        self.extra_settings_paths.append(source_path)
        with pdf.open() as raw:
            for label, size in (("PAGE-1", (500, 700)), ("PAGE-2", (600, 800)),
                                ("PAGE-3", (400, 600)), ("PAGE-4", (450, 650))):
                page = raw.new_page(width=size[0], height=size[1])
                page.insert_text((60, 90), label)
            raw[0].insert_link({
                "kind": pdf.LINK_GOTO, "from": pdf.Rect(60, 60, 180, 90),
                "page": 3, "to": pdf.Point(72, 72),
            })
            raw.set_toc([[1, "Last page", 4]])
            raw.save(source_path)
        window = MainWindow()
        window.document = PdfDocument(source_path)
        window._rebuild_thumbnails()
        source = window.thumbnails
        source.clearSelection()
        source.item(1).setSelected(True)
        source.item(2).setSelected(True)
        self.assertEqual(window._selected_pages(), [1, 2])
        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Yes):
            window.delete_pages()
        self.assertEqual(window.document.page_count, 2)
        self.assertEqual([window.document._document[n].get_text().splitlines()[0]
                          for n in range(2)], ["PAGE-1", "PAGE-4"])
        self.assertEqual(window.document._document[0].get_links()[0]["page"], 1)
        self.assertEqual(window.document._document.get_toc()[0][2], 2)
        self.assertTrue(window.document.can_undo)
        window.undo()
        self.assertEqual(window.document.page_count, 4)
        self.assertEqual(window.document._document[0].get_links()[0]["page"], 3)
        self.assertEqual(window.document._document.get_toc()[0][2], 4)
        window.redo()
        self.assertEqual(window.document.page_count, 2)
        output = self.root / "deleted-pages.pdf"
        window.document.save(output)
        with pdf.open(output) as reopened:
            self.assertEqual(reopened.page_count, 2)
            self.assertEqual(reopened[0].get_links()[0]["page"], 1)
            self.assertEqual(reopened.get_toc()[0][2], 2)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window._reading_state_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_delete_bookmarked_page_removes_dangling_entry_and_preserves_undo_redo(self):
        source = self.root / "delete-bookmark-target.pdf"
        with pdf.open() as raw:
            for _ in range(4):
                raw.new_page(width=500, height=700)
            raw.set_toc([
                [1, "Deleted parent", 2,
                 {"kind": pdf.LINK_GOTO, "page": 1,
                  "to": pdf.Point(180, 520), "zoom": 1.6}],
                [2, "Surviving child", 3,
                 {"kind": pdf.LINK_GOTO, "page": 2,
                  "to": pdf.Point(210, 460), "zoom": 1.8}],
                [2, "Surviving sibling", 4,
                 {"kind": pdf.LINK_GOTO, "page": 3,
                  "to": pdf.Point(240, 400), "zoom": 1.4}],
            ])
            raw.save(source)

        document = PdfDocument(source)
        try:
            document.delete_pages([1])
            self.assertEqual(document.page_count, 3)
            toc = document._document.get_toc(simple=False)
            self.assertEqual([(entry[0], entry[1], entry[2]) for entry in toc], [
                (1, "Surviving child", 2), (1, "Surviving sibling", 3),
            ])
            self.assertEqual(toc[0][3]["to"], pdf.Point(210, 460))
            self.assertAlmostEqual(toc[0][3]["zoom"], 1.8, places=5)

            output = self.root / "deleted-bookmark-target-output.pdf"
            document.save(output)
            with pdf.open(output) as reopened:
                self.assertEqual(reopened.page_count, 3)
                self.assertEqual([entry[1] for entry in reopened.get_toc()],
                                 ["Surviving child", "Surviving sibling"])
                self.assertEqual(reopened.get_toc(simple=False)[0][3]["to"],
                                 pdf.Point(210, 460))

            document.undo()
            self.assertEqual(document.page_count, 4)
            toc = document._document.get_toc(simple=False)
            self.assertEqual([(entry[0], entry[1], entry[2]) for entry in toc], [
                (1, "Deleted parent", 2),
                (2, "Surviving child", 3),
                (2, "Surviving sibling", 4),
            ])
            document.redo()
            toc = document._document.get_toc(simple=False)
            self.assertEqual([(entry[0], entry[1], entry[2]) for entry in toc], [
                (1, "Surviving child", 2), (1, "Surviving sibling", 3),
            ])
            self.assertEqual(toc[0][3]["to"], pdf.Point(210, 460))
            self.assertAlmostEqual(toc[0][3]["zoom"], 1.8, places=5)
        finally:
            document.close()

    def test_delete_cancel_and_last_page_guard_preserve_document(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        window._rebuild_thumbnails()
        original = window.document.page_count
        window.thumbnails.clearSelection()
        window.thumbnails.item(1).setSelected(True)
        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.No):
            window.delete_pages()
        self.assertEqual(window.document.page_count, original)
        self.assertFalse(window.document.dirty)

        window.thumbnails.clearSelection()
        for row in range(original):
            window.thumbnails.item(row).setSelected(True)
        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Yes), \
             patch("pdf_studio.ui.main_window.QMessageBox.warning") as warning:
            window.delete_pages()
        self.assertEqual(window.document.page_count, original)
        self.assertFalse(window.document.dirty)
        warning.assert_called_once()
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window._reading_state_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_delete_respects_canceled_pending_inline_edit(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        window._rebuild_thumbnails()
        original = window.document.page_count
        with patch.object(window, "_resolve_pending_inline_edits", return_value=False), \
             patch("pdf_studio.ui.main_window.QMessageBox.question") as confirm:
            window.delete_pages()
        confirm.assert_not_called()
        self.assertEqual(window.document.page_count, original)
        self.assertFalse(window.document.dirty)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window._reading_state_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_extract_dialog_defaults_to_selected_pages_and_validates_output_choices(self):
        dialog = ExtractPagesDialog(6, [1, 3, 4], bookmark_count=2)
        self.assertEqual(dialog.page_range.text(), "2,4-5")
        self.assertEqual(dialog.specification(), {
            "pages": [1, 3, 4], "mode": 0, "watermark": "",
            "add_watermark": False, "image_only": False,
            "image_dpi": 150, "delete_source": False,
        })
        dialog.output_mode.setCurrentIndex(1)
        self.assertIn("3 个 PDF 文件", dialog.summary.text())
        dialog.output_mode.setCurrentIndex(2)
        self.assertIn("一级书签", dialog.summary.text())
        dialog.add_watermark.setChecked(True)
        self.assertTrue(dialog.continue_button.isEnabled())
        self.assertIn("本地图片水印", dialog.summary.text())
        dialog.watermark_text.setText("内部研究")
        self.assertTrue(dialog.continue_button.isEnabled())
        self.assertEqual(dialog.specification()["watermark"], "内部研究")
        dialog.image_only.setChecked(True)
        self.assertTrue(dialog.image_dpi.isEnabled())
        dialog.image_dpi.setValue(220)
        self.assertEqual(dialog.specification()["image_dpi"], 220)
        self.assertIn("文字不可搜索或复制", dialog.summary.text())
        self.assertIn("水印会一起扁平化", dialog.summary.text())
        dialog.deleteLater()
        self.app.processEvents()

    def test_extract_dialog_disables_bookmarks_and_prevents_deleting_all_pages(self):
        dialog = ExtractPagesDialog(3, [0], bookmark_count=0)
        self.assertFalse(dialog.output_mode.model().item(2).isEnabled())
        dialog.remove_source.setChecked(True)
        dialog.page_range.setText("1-3")
        self.assertFalse(dialog.continue_button.isEnabled())
        self.assertIn("至少要在当前文档中保留一页", dialog.summary.text())
        dialog.deleteLater()
        self.app.processEvents()

    def test_extract_pages_dialog_and_save_selection_create_requested_pdf(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        window.page_number = 1
        output = self.root / "selected-pages.pdf"
        specification = {
            "pages": [1, 2], "mode": 0, "watermark": "", "delete_source": False,
        }
        with patch.object(ExtractPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(ExtractPagesDialog, "specification",
                          return_value=specification), \
             patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                   return_value=(str(output), "")):
            window.extract_pages()
        self.assertEqual(window.document.page_count, 3)
        with pdf.open(output) as extracted:
            self.assertEqual(extracted.page_count, 2)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_extract_pages_applies_configured_watermark_only_to_exported_copy(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        output = self.root / "styled-export.pdf"
        watermark = {
            "label": "导出水印", "text": "REVIEW COPY",
            "font": "宋体", "fontsize": 24,
            "color": [.6, .1, .2], "opacity": .4,
            "angle": 0, "placement": "下方",
            "overlay": True, "pages": [1],
            "all_pages": False, "page_filter": "全部页面",
        }
        specification = {
            "pages": [1], "mode": 0, "watermark": "REVIEW COPY",
            "delete_source": False,
        }
        with patch.object(ExtractPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(ExtractPagesDialog, "specification",
                          return_value=specification), \
             patch.object(WatermarkDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(WatermarkDialog, "accepted_specification",
                          return_value=watermark), \
             patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                   return_value=(str(output), "")), \
             patch("pdf_studio.ui.main_window.QMessageBox.warning") as warning:
            window.extract_pages()
        self.assertFalse(warning.called,
                         f"页面提取显示了错误对话框：{warning.call_args}")
        self.assertEqual(window.document.page_count, 3)
        self.assertFalse(window.document.dirty)
        with pdf.open(output) as exported:
            self.assertEqual(exported.page_count, 1)
            self.assertIn("REVIEW COPY", exported[0].get_text())
        result = PdfDocument(output)
        try:
            saved, = result.watermark_list()
            self.assertEqual(saved["pages"], [0])
            self.assertEqual(saved["spec"]["font"], "宋体")
            self.assertEqual(saved["spec"]["placement"], "下方")
        finally:
            result.close()
            window.document.close()
            window.document = None
            window._recovery_timer.stop()
            window._reading_state_timer.stop()
            window.close()
            window.deleteLater()
            self.app.processEvents()

    def test_canceling_extract_watermark_settings_stops_before_output_selection(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        output = self.root / "should-not-exist.pdf"
        specification = {
            "pages": [0], "mode": 0, "watermark": "",
            "add_watermark": True,
            "delete_source": False,
        }
        with patch.object(ExtractPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(ExtractPagesDialog, "specification",
                          return_value=specification), \
             patch.object(WatermarkDialog, "exec",
                          return_value=QDialog.DialogCode.Rejected), \
             patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                   return_value=(str(output), "")) as choose_output:
            window.extract_pages()
        choose_output.assert_not_called()
        self.assertFalse(output.exists())
        self.assertEqual(window.document.page_count, 3)
        self.assertFalse(window.document.dirty)
        self.assertFalse(window.document.can_undo)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window._reading_state_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_image_only_extraction_shows_progress_and_writes_flattened_output(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        output = self.root / "window-image-only.pdf"
        specification = {
            "pages": [0, 2], "mode": 0, "watermark": "",
            "add_watermark": False, "image_only": True,
            "image_dpi": 96, "delete_source": False,
        }

        class Progress:
            def __init__(self):
                self.values = []
                self.closed = False

            def setWindowTitle(self, _value): pass
            def setWindowModality(self, _value): pass
            def setMinimumDuration(self, _value): pass
            def setAutoClose(self, _value): pass
            def setAutoReset(self, _value): pass
            def setLabelText(self, _value): pass
            def setValue(self, value): self.values.append(value)
            def wasCanceled(self): return False
            def close(self): self.closed = True
            def deleteLater(self): pass

        progress = Progress()
        with patch.object(ExtractPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(ExtractPagesDialog, "specification",
                          return_value=specification), \
             patch("pdf_studio.ui.main_window.QProgressDialog",
                   return_value=progress), \
             patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                   return_value=(str(output), "")):
            window.extract_pages()
        self.assertTrue(progress.closed)
        self.assertEqual(progress.values, [1, 2, 3, 4])
        self.assertEqual(window.document.page_count, 3)
        self.assertFalse(window.document.dirty)
        with pdf.open(output) as flattened:
            self.assertEqual(flattened.page_count, 2)
            self.assertEqual(flattened[0].get_text().strip(), "")
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window._reading_state_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_canceling_image_only_extraction_cleans_target_and_preserves_document(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        output = self.root / "canceled-image-only.pdf"
        specification = {
            "pages": [0, 1], "mode": 0, "watermark": "",
            "add_watermark": False, "image_only": True,
            "image_dpi": 96, "delete_source": False,
        }

        class Progress:
            def setWindowTitle(self, _value): pass
            def setWindowModality(self, _value): pass
            def setMinimumDuration(self, _value): pass
            def setAutoClose(self, _value): pass
            def setAutoReset(self, _value): pass
            def setLabelText(self, _value): pass
            def setValue(self, _value): pass
            def wasCanceled(self): return True
            def close(self): self.closed = True
            def deleteLater(self): pass

        progress = Progress()
        progress.closed = False
        with patch.object(ExtractPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(ExtractPagesDialog, "specification",
                          return_value=specification), \
             patch("pdf_studio.ui.main_window.QProgressDialog",
                   return_value=progress), \
             patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                   return_value=(str(output), "")):
            window.extract_pages()
        self.assertTrue(progress.closed)
        self.assertFalse(output.exists())
        self.assertEqual(window.document.page_count, 3)
        self.assertFalse(window.document.dirty)
        self.assertFalse(window.document.can_undo)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window._reading_state_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_split_dialog_configures_interval_and_explicit_ranges(self):
        dialog = SplitDocumentDialog(10)
        self.assertEqual([(a, b) for a, b, _ in dialog.specification()["groups"]],
                         [(1, 10)])
        dialog.interval.setValue(4)
        self.assertEqual([(a, b) for a, b, _ in dialog.specification()["groups"]],
                         [(1, 4), (5, 8), (9, 10)])
        dialog.mode.setCurrentIndex(1)
        dialog.ranges.setText("1-3,5,7-10")
        groups = dialog.specification()["groups"]
        self.assertEqual([(a, b) for a, b, _ in groups], [(1, 3), (5, 5), (7, 10)])
        self.assertEqual([pages for _, _, pages in groups],
                         [[0, 1, 2], [4], [6, 7, 8, 9]])
        self.assertIn("3 个 PDF", dialog.summary.text())
        dialog.ranges.setText("1-4,4-6")
        self.assertFalse(dialog.continue_button.isEnabled())
        self.assertIn("不能重复", dialog.summary.text())
        dialog.ranges.setText("0,3-20")
        self.assertFalse(dialog.continue_button.isEnabled())
        dialog.deleteLater()
        self.app.processEvents()

    def test_split_page_dialog_previews_adjustable_display_oriented_regions(self):
        source = self.root / "rotated-split-preview.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=500, height=700)
            page.insert_text((60, 90), "Preview top")
            page.insert_text((60, 600), "Preview bottom")
            page.set_rotation(90)
            raw.save(source)
        document = PdfDocument(source)
        dialog = SplitPageDialog(document, 0)
        self.assertFalse(dialog.overview.pixmap().isNull())
        self.assertFalse(dialog.first_preview.pixmap().isNull())
        self.assertFalse(dialog.second_preview.pixmap().isNull())
        self.assertEqual(dialog.first_caption.text(), "左页预览")
        dialog.percent.setValue(40)
        self.assertEqual(dialog.specification(), {
            "direction": "vertical", "position": 0.4,
        })
        dialog.direction.setCurrentText("上下拆分")
        self.assertEqual(dialog.first_caption.text(), "上页预览")
        self.assertEqual(dialog.specification()["direction"], "horizontal")
        dialog.reject()
        self.assertEqual(document.page_count, 1)
        self.assertFalse(document.dirty)
        dialog.deleteLater()
        document.close()
        self.app.processEvents()

    def test_split_page_dialog_adds_removes_lines_and_previews_each_region(self):
        document = PdfDocument(self.path)
        dialog = SplitPageDialog(document, 0)
        dialog.add_vertical.click()
        dialog.add_horizontal.click()
        self.assertEqual(dialog.specification(), {
            "vertical": [0.25, 0.5], "horizontal": [0.5],
        })
        self.assertEqual(dialog.preview_index.maximum(), 5)
        dialog.preview_index.setValue(3)
        self.assertIn("分区 3", dialog.first_caption.text())
        dialog.selector.setCurrentIndex(1)
        dialog.percent.setValue(45)
        self.assertEqual(dialog.specification()["vertical"], [0.45, 0.5])
        dialog.remove_line.click()
        self.assertEqual(dialog.specification()["vertical"], [0.5])
        dialog.percent.setValue(1)
        dialog.add_vertical.click()
        dialog.percent.setValue(50)
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertIn("重合", dialog.summary.text())
        dialog.remove_line.click()
        self.assertTrue(dialog.apply_button.isEnabled())
        drag_line = next(index for index, line in enumerate(dialog.lines) if line[0] == "vertical")
        dialog.selector.setCurrentIndex(drag_line)
        start = QPoint(round((dialog.overview.width() - dialog.overview.base.width()) / 2
                             + dialog.overview.base.width() * dialog.lines[drag_line][1] / 100),
                       dialog.overview.height() // 2)
        QTest.mousePress(dialog.overview, Qt.MouseButton.LeftButton,
                         Qt.KeyboardModifier.NoModifier, start)
        QTest.mouseMove(dialog.overview, start + QPoint(32, 0), 30)
        QTest.mouseRelease(dialog.overview, Qt.MouseButton.LeftButton,
                           Qt.KeyboardModifier.NoModifier, start + QPoint(32, 0))
        self.assertNotEqual(dialog.lines[drag_line][1], 45)
        dialog.deleteLater()
        document.close()
        self.app.processEvents()

    def test_opening_shorter_pdf_in_page_manager_refreshes_cards_and_selection(self):
        longer = self.root / "manager-five-pages.pdf"
        shorter = self.root / "manager-two-pages.pdf"
        for path, count in ((longer, 5), (shorter, 2)):
            with pdf.open() as raw:
                for number in range(count):
                    page = raw.new_page(width=500, height=700)
                    page.insert_text((50, 60), f"{path.stem} / page {number + 1}")
                raw.save(path)
            self.extra_settings_paths.append(path)

        window = MainWindow()
        window.show()
        self.app.processEvents()
        self.assertTrue(window._open_path(longer))
        window._switch_tab(3)
        window.page_manager_list.setCurrentRow(4)
        self.assertEqual(window.page_manager_list.count(), 5)

        self.assertTrue(window._open_path(shorter))
        self.app.processEvents()

        self.assertEqual(window.document.page_count, 2)
        self.assertEqual(window.page_manager_list.count(), 2)
        self.assertEqual([window.page_manager_list.item(index).text()
                          for index in range(window.page_manager_list.count())],
                         ["第 1 页", "第 2 页"])
        self.assertEqual(window.page_manager_title.text(), "页面整理")
        self.assertEqual(window.page_manager_list.currentRow(), window.page_number)
        self.assertEqual(
            [item.data(Qt.ItemDataRole.UserRole)
             for item in window.page_manager_list.selectedItems()],
            [window.page_number],
        )

        window.close()
        window.document.close()
        window.document = None
        window.deleteLater()
        self.app.processEvents()

    def test_split_page_main_window_applies_one_undoable_edit(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        window.page_number = 0
        specification = {"direction": "vertical", "position": 0.4}
        with patch.object(SplitPageDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(SplitPageDialog, "specification",
                          return_value=specification):
            window.split_current_page()
        self.assertEqual(window.document.page_count, 4)
        self.assertEqual(window.page_number, 1)
        self.assertTrue(window.document.can_undo)
        window.undo()
        self.assertEqual(window.document.page_count, 3)
        window.redo()
        self.assertEqual(window.document.page_count, 4)
        output = self.root / "window-split.pdf"
        window.document.save(output)
        with pdf.open(output) as reopened:
            self.assertEqual(reopened.page_count, 4)
            self.assertAlmostEqual(reopened[0].rect.width, 200, delta=1)
            self.assertAlmostEqual(reopened[1].rect.width, 300, delta=1)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_split_page_main_window_applies_grid_specification(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        window.page_number = 0
        specification = {"vertical": [0.3, 0.7], "horizontal": [0.5]}
        with patch.object(SplitPageDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(SplitPageDialog, "specification",
                          return_value=specification):
            window.split_current_page()
        self.assertEqual(window.document.page_count, 8)
        self.assertEqual(window.page_number, 5)
        window.undo()
        self.assertEqual(window.document.page_count, 3)
        window.redo()
        self.assertEqual(window.document.page_count, 8)
        output = self.root / "window-grid-split.pdf"
        window.document.save(output)
        with pdf.open(output) as reopened:
            self.assertEqual(reopened.page_count, 8)
            self.assertAlmostEqual(reopened[0].rect.width, 150, delta=1)
            self.assertAlmostEqual(reopened[1].rect.width, 200, delta=1)
            self.assertAlmostEqual(reopened[2].rect.width, 150, delta=1)
            self.assertAlmostEqual(reopened[0].rect.height, 350, delta=1)
            self.assertAlmostEqual(reopened[3].rect.height, 350, delta=1)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_split_document_command_writes_range_files_and_keeps_source_clean(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        folder = self.root / "split-output"
        folder.mkdir()
        specification = {"groups": [(1, 2, [0, 1]), (3, 3, [2])]}
        with patch.object(SplitDocumentDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(SplitDocumentDialog, "specification",
                          return_value=specification), \
             patch("pdf_studio.ui.main_window.QFileDialog.getExistingDirectory",
                   return_value=str(folder)):
            window.split_pdf()
        first = folder / "source-拆分-001-第1-2页.pdf"
        second = folder / "source-拆分-002-第3页.pdf"
        self.assertTrue(first.exists())
        self.assertTrue(second.exists())
        self.assertEqual(window.document.page_count, 3)
        self.assertFalse(window.document.dirty)
        with pdf.open(first) as output:
            self.assertEqual(output.page_count, 2)
        with pdf.open(second) as output:
            self.assertEqual(output.page_count, 1)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_add_pages_dialog_reorders_sources_validates_ranges_and_selects_position(self):
        dialog = AddPagesDialog(current_page=1, document_page_count=3)
        first = self.root / "first.pdf"
        second = self.root / "second.pdf"
        dialog._append_file(first, 3)
        dialog._append_file(second, 2)
        dialog.files.item(0, 2).setText("2-3")
        dialog.files.selectRow(1)
        dialog.move_selected(-1)
        specification = dialog.specification()
        self.assertEqual([Path(item["path"]).name for item in specification["files"]],
                         ["second.pdf", "first.pdf"])
        self.assertEqual(specification["files"][1]["pages"], [1, 2])
        self.assertEqual(specification["before"], 2)
        dialog.before_current.setChecked(True)
        self.assertEqual(dialog.specification()["before"], 1)
        dialog.at_beginning.setChecked(True)
        self.assertEqual(dialog.specification()["before"], 0)
        dialog.at_end.setChecked(True)
        self.assertEqual(dialog.specification()["before"], 3)
        dialog.files.item(0, 2).setText("0,8")
        self.assertFalse(dialog.continue_button.isEnabled())
        with self.assertRaises(ValueError):
            dialog.specification()
        dialog.clear_files()
        self.assertEqual(dialog.files.rowCount(), 0)
        self.assertIn("请添加", dialog.summary.text())
        dialog.deleteLater()
        self.app.processEvents()

    def test_merge_command_uses_ordered_source_spec_and_creates_one_undo_record(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        source = self.root / "incoming.pdf"
        with pdf.open() as raw:
            for label in ("source A", "source B"):
                page = raw.new_page()
                page.insert_text((72, 90), label)
            raw.save(source)
        specification = {
            "files": [{"path": str(source), "password": "", "pages": [1, 0]}],
            "before": 1,
        }
        with patch.object(AddPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(AddPagesDialog, "specification",
                          return_value=specification):
            window.merge_pdf()
        self.assertEqual(window.document.page_count, 5)
        self.assertEqual(len(window.document._undo), 1)
        self.assertEqual(window.page_number, 1)
        window.undo()
        self.assertEqual(window.document.page_count, 3)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_cancelled_pdf_import_does_not_change_document(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        with patch.object(AddPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Rejected):
            window.insert_pdf()
        self.assertEqual(window.document.page_count, 3)
        self.assertFalse(window.document.dirty)
        self.assertFalse(window.document.can_undo)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_insert_blank_dialog_commits_batch_and_navigates_to_first_new_page(self):
        window = MainWindow()
        window.document = PdfDocument(self.path)
        window.page_number = 1
        specification = {
            "anchors": [0, 2], "before": True, "count": 2,
            "width": 420, "height": 595,
        }
        with patch.object(InsertBlankPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(InsertBlankPagesDialog, "insertion_spec",
                          return_value=specification):
            window.insert_blank()
        self.assertEqual(window.document.page_count, 7)
        self.assertEqual(window.page_number, 0)
        self.assertEqual(len(window.document._undo), 1)
        self.assertEqual(window.document.page_size(0), (420, 595))
        window.undo()
        self.assertEqual(window.document.page_count, 3)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_main_window_applies_rotated_page_size_as_one_undoable_edit(self):
        rotated = self.root / "rotated-window.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=595, height=842)
            page.insert_text((70, 100), "Rotated page")
            page.set_rotation(90)
            raw.save(rotated)
        window = MainWindow()
        window.document = PdfDocument(rotated)
        window.page_number = 0
        specification = {
            "pages": [0], "width": 400, "height": 600, "alignment": "center",
        }
        with patch.object(PageSizeDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(PageSizeDialog, "specification", return_value=specification):
            window.change_page_size()
        self.assertEqual(window.document.page_size(0), (400, 600))
        self.assertEqual(len(window.document._undo), 1)
        window.undo()
        self.assertEqual(window.document.page_size(0), (842, 595))
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_main_window_replaces_page_and_supports_undo(self):
        incoming = self.root / "incoming-window.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=520, height=720)
            page.insert_text((65, 95), "replacement from window", fontsize=18)
            raw.save(incoming)
        window = MainWindow()
        window.document = PdfDocument(self.path)
        window.page_number = 1
        specification = {
            "targets": [1], "sources": [0], "path": str(incoming), "password": "",
        }
        with patch.object(ReplacePagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(ReplacePagesDialog, "accepted_specification",
                          return_value=specification):
            window.replace_page()
        self.assertEqual(window.document.page_count, 3)
        self.assertIn("replacement from window", window.document._document[1].get_text())
        self.assertEqual(len(window.document._undo), 1)
        window.undo()
        self.assertNotIn("replacement from window", window.document._document[1].get_text())
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
