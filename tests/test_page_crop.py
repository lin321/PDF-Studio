"""Page crop range, preview, rotation, persistence and transactional apply."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.localization import install_chinese_ui
from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.page_crop import CropPagesDialog


class PageCropTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        install_chinese_ui(cls.app)

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.path = self.root / "source.pdf"
        with pdf.open() as raw:
            for number in range(3):
                page = raw.new_page(width=500, height=700)
                page.insert_text((60, 80), f"CROP PAGE {number + 1}", fontsize=18)
            raw[1].set_rotation(90)
            raw.save(self.path)
        self.document = PdfDocument(self.path)

    def tearDown(self):
        self.document.close()
        self.temp.cleanup()

    def test_batch_crop_supports_rotated_page_and_undo_redo_save(self):
        old_sizes = [self.document.page_size(number) for number in (0, 1)]
        old_rotation = self.document.page_rotation(1)
        self.document.crop_pages_by_margins([0, 1], [36, 40, 54, 60])
        self.assertEqual(self.document.page_count, 3)
        self.assertEqual(len(self.document._undo), 1)
        new_first = self.document.page_size(0)
        new_rotated = self.document.page_size(1)
        self.assertAlmostEqual(new_first[0], old_sizes[0][0] - 90, delta=1)
        self.assertAlmostEqual(new_first[1], old_sizes[0][1] - 100, delta=1)
        self.assertAlmostEqual(new_rotated[0], old_sizes[1][0] - 90, delta=1)
        self.assertAlmostEqual(new_rotated[1], old_sizes[1][1] - 100, delta=1)
        self.assertEqual(self.document.page_rotation(1), old_rotation)
        self.assertIn("CROP PAGE 1", self.document._document[0].get_text())
        output = self.root / "cropped.pdf"
        self.document.save(output)
        with pdf.open(output) as reopened:
            self.assertEqual(reopened.page_count, 3)
            self.assertEqual(reopened[1].rotation, old_rotation)
            self.assertAlmostEqual(reopened[1].rect.width, new_rotated[0], delta=1)
            self.assertAlmostEqual(reopened[1].rect.height, new_rotated[1], delta=1)
            self.assertIn("CROP PAGE 2", reopened[1].get_text())
        self.document.undo()
        self.assertEqual([self.document.page_size(n) for n in (0, 1)], old_sizes)
        self.document.redo()
        self.assertEqual([self.document.page_size(n) for n in (0, 1)],
                         [new_first, new_rotated])

    def test_crop_preview_is_non_destructive_and_invalid_batch_is_atomic(self):
        revision = self.document._revision
        pix = self.document.preview_crop_by_margins(1, [30, 40, 50, 60], scale=.5)
        self.assertGreater(pix.width, 0)
        self.assertGreater(pix.height, 0)
        self.assertEqual(self.document._revision, revision)
        self.assertFalse(self.document.dirty)
        with self.assertRaisesRegex(ValueError, "超出页面"):
            self.document.crop_pages_by_margins([0, 1], [200, 300, 200, 300])
        self.assertEqual(self.document.page_size(0), (500, 700))
        self.assertFalse(self.document.can_undo)
        self.assertFalse(self.document.dirty)

    def test_crop_dialog_initializes_drag_margins_and_updates_live_preview(self):
        dialog = CropPagesDialog(
            self.document, 0, pdf.Rect(50, 70, 300, 500))
        self.assertEqual(dialog.scope_mode.currentText(), "仅当前页")
        self.assertEqual(dialog.page_range.text(), "1")
        self.assertAlmostEqual(dialog.left.value(), 50 * 25.4 / 72, delta=.1)
        self.assertAlmostEqual(dialog.top.value(), 70 * 25.4 / 72, delta=.1)
        self.assertAlmostEqual(dialog.right.value(), 200 * 25.4 / 72, delta=.1)
        self.assertAlmostEqual(dialog.bottom.value(), 200 * 25.4 / 72, delta=.1)
        dialog._refresh_preview()
        self.assertFalse(dialog.before_preview.pixmap().isNull())
        self.assertFalse(dialog.after_preview.pixmap().isNull())
        self.assertIn("裁剪 1 页", dialog.summary.text())
        dialog.scope_mode.setCurrentText("自定义范围")
        dialog.page_range.setText("1,3")
        self.assertEqual(dialog.specification()["pages"], [0, 2])
        dialog.scope_mode.setCurrentText("全部页面")
        self.assertEqual(dialog.specification()["pages"], [0, 1, 2])
        dialog.left.setValue(400)
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertIn("裁剪范围太小", dialog.summary.text())
        dialog.deleteLater()
        self.app.processEvents()

    def test_cancelled_crop_and_main_window_apply_leave_one_document_transaction(self):
        window = MainWindow()
        window.document = self.document
        window.page_number = 0
        old_size = self.document.page_size(0)
        with patch.object(CropPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Rejected):
            window._crop_region(pdf.Rect(50, 70, 300, 500))
        self.assertEqual(self.document.page_size(0), old_size)
        self.assertFalse(self.document.dirty)
        specification = {"pages": [0, 2], "margins": [36, 40, 54, 60]}
        with patch.object(CropPagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(CropPagesDialog, "accepted_specification",
                          return_value=specification):
            window._crop_region(pdf.Rect(50, 70, 300, 500))
        self.assertEqual(len(self.document._undo), 1)
        self.assertEqual(window.page_number, 0)
        self.assertLess(self.document.page_size(0)[0], old_size[0])
        window.undo()
        self.assertEqual(self.document.page_size(0), old_size)
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
