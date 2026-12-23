"""Focused workflows for creating and saving a new PDF in PDF Studio."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QSettings
from PySide6.QtWidgets import QApplication, QMessageBox, QDialog

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.localization import install_chinese_ui
from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.page_operations import CreatePdfDialog


class NewPdfTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        install_chinese_ui(cls.app)

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "existing.pdf"
        with pdf.open() as raw:
            raw.new_page(width=500, height=700).insert_text(
                (60, 90), "Existing document")
            raw.save(self.source)
        self.window = MainWindow()
        self.recovery = self.root / "recovery"
        self.recovery.mkdir()
        self.recovery_patch = patch.object(
            self.window, "_recovery_directory", return_value=self.recovery)
        self.recovery_patch.start()
        self.window.show()
        self.app.processEvents()
        self.create_dialog_patch = patch.object(
            CreatePdfDialog, "exec", return_value=QDialog.DialogCode.Accepted)
        self.create_dialog_patch.start()

    def tearDown(self):
        window = self.window
        window._cancel_page_text()
        if window.document:
            window.document.close()
            window.document = None
        window.close()
        window.deleteLater()
        self.app.processEvents()
        self.recovery_patch.stop()
        self.create_dialog_patch.stop()
        settings = QSettings("PDF Studio", "PDF Studio")
        settings.remove(MainWindow._reading_state_key(self.source))
        settings.remove(MainWindow._reading_state_key(self.root / "created.pdf"))
        settings.sync()
        self.temp.cleanup()

    def test_new_pdf_starts_with_a4_and_supports_text_then_save_and_reopen(self):
        window = self.window

        self.assertTrue(window.new_pdf())
        self.app.processEvents()

        self.assertIsInstance(window.document, PdfDocument)
        self.assertIsNone(window.document.path)
        self.assertEqual(window.document.page_count, 1)
        width, height = window.document.page_size(0)
        self.assertAlmostEqual(width, 595, delta=1)
        self.assertAlmostEqual(height, 842, delta=1)
        self.assertTrue(window.document.dirty)

        self.assertTrue(window.add_text())
        window.canvas.text_insertion_requested.emit((72, 96))
        self.app.processEvents()
        draft = window._active_page_text
        self.assertIsNotNone(draft)
        draft.editor.setPlainText("Created PDF page text")
        window._page_text_toolbar.commit_button.click()
        self.app.processEvents()
        self.assertIn("Created PDF page text",
                      window.document._document[0].get_text())

        output = self.root / "created.pdf"
        saved = window._save_document_to(output)
        self.assertEqual(saved, output.resolve())
        self.assertFalse(window.document.dirty)
        self.assertTrue(window._open_path(saved))
        self.app.processEvents()
        self.assertEqual(window.document.page_count, 1)
        self.assertIn("Created PDF page text",
                      window.document._document[0].get_text())

    def test_cancelling_new_pdf_over_dirty_document_preserves_document(self):
        window = self.window
        self.assertTrue(window._open_path(self.source))
        current = window.document
        current.insert_blank(1)
        window._after_edit()
        before_revision = current._revision
        before_text = current._document[0].get_text()

        with patch("pdf_studio.ui.main_window.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Cancel) as question:
            window.new_pdf()

        question.assert_called_once()
        self.assertIs(window.document, current)
        self.assertEqual(current.path, self.source.resolve())
        self.assertEqual(current.page_count, 2)
        self.assertEqual(current._revision, before_revision)
        self.assertEqual(current._document[0].get_text(), before_text)
        self.assertTrue(current.dirty)

    def test_cancelling_save_as_when_creating_over_dirty_untitled_document_preserves_it(self):
        window = self.window
        self.assertTrue(window.new_pdf())
        current = window.document
        current.insert_blank(1)
        window._after_edit()
        before_revision = current._revision

        with (patch("pdf_studio.ui.main_window.QMessageBox.question",
                    return_value=QMessageBox.StandardButton.Save) as question,
              patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                    return_value=("", "PDF 文件 (*.pdf)")) as save_dialog):
            result = window.new_pdf()

        self.assertFalse(result)
        question.assert_called_once()
        save_dialog.assert_called_once()
        self.assertIs(window.document, current)
        self.assertIsNone(current.path)
        self.assertEqual(current.page_count, 2)
        self.assertEqual(current._revision, before_revision)
        self.assertTrue(current.dirty)

    def test_new_pdf_uses_selected_paper_dimensions(self):
        with patch.object(CreatePdfDialog, "page_size_points",
                          return_value=(842, 595)):
            self.assertTrue(self.window.new_pdf())
        self.assertAlmostEqual(self.window.document.page_size(0)[0], 842, delta=1)
        self.assertAlmostEqual(self.window.document.page_size(0)[1], 595, delta=1)

    def test_create_pdf_dialog_tracks_orientation_and_custom_dimensions(self):
        dialog = CreatePdfDialog()
        dialog.orientation.setCurrentText("横向")
        self.assertGreater(*dialog.page_size_points())
        dialog.paper_size.setCurrentText("自定义")
        dialog.width_mm.setValue(300)
        dialog.height_mm.setValue(200)
        self.assertAlmostEqual(dialog.page_size_points()[0], 300 * 72 / 25.4)
        self.assertAlmostEqual(dialog.page_size_points()[1], 200 * 72 / 25.4)
        dialog.close()


if __name__ == "__main__":
    unittest.main()
