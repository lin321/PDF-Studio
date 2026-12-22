"""Attachment manager workflow and extraction failure regressions."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtWidgets import QApplication, QListWidget, QDialog, QPushButton

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow


class AttachmentManagerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "source.pdf"
        with pdf.open() as document:
            document.new_page()
            document.save(self.source)
        self.payload = self.root / "notes.txt"
        self.payload.write_bytes(b"offline attachment payload")
        self.window = MainWindow()
        self.window._recovery_timer.stop()
        self.window.document = PdfDocument(self.source)

    def tearDown(self):
        if self.window.document:
            self.window.document.close()
            self.window.document = None
        self.window._recovery_timer.stop()
        self.window._reading_state_timer.stop()
        self.window.deleteLater()
        self.app.processEvents()
        self.temp.cleanup()

    def test_manager_add_extract_atomic_failure_delete_undo_redo_and_reopen(self):
        failed_destination = self.root / "failed.txt"
        failed_destination.write_bytes(b"keep this complete original")
        output_destination = self.root / "extracted.txt"
        output_destination.write_bytes(b"replace this old content")
        saved_pdf = self.root / "with-attachment.pdf"
        open_calls = 0
        save_calls = 0
        replace_calls = 0
        real_replace = os.replace
        warnings = []

        def choose_files(*_args):
            nonlocal open_calls
            open_calls += 1
            return ([str(self.payload)], "")

        def choose_destination(*_args):
            nonlocal save_calls
            save_calls += 1
            target = failed_destination if save_calls == 1 else output_destination
            return (str(target), "")

        def replace_once_then_real(*args):
            nonlocal replace_calls
            replace_calls += 1
            if replace_calls == 1:
                raise OSError("simulated replace failure")
            return real_replace(*args)

        def drive_dialog(dialog):
            listing = dialog.findChild(QListWidget)
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            buttons["添加本地文件…"].click()
            self.assertEqual(listing.count(), 1)
            self.assertIn("notes.txt", listing.item(0).text())

            buttons["添加本地文件…"].click()
            self.assertEqual(listing.count(), 1)

            listing.setCurrentRow(0)
            buttons["提取到…"].click()
            self.assertEqual(failed_destination.read_bytes(), b"keep this complete original")
            self.assertEqual(list(self.root.glob(".failed.txt.*.tmp")), [])

            buttons["提取到…"].click()
            self.assertEqual(output_destination.read_bytes(), b"offline attachment payload")

            buttons["删除附件"].click()
            self.assertEqual(listing.count(), 0)
            self.assertEqual(self.window.document.embedded_files(), [])
            self.window.document.undo()
            self.assertEqual(listing.count(), 0)
            self.assertEqual(self.window.document.embedded_files()[0]["name"], "notes.txt")
            self.window.document.redo()
            self.assertEqual(self.window.document.embedded_files(), [])
            self.window.document.undo()
            self.window.document.save(saved_pdf)
            buttons["关闭"].click()

        with patch("pdf_studio.ui.main_window.QFileDialog.getOpenFileNames",
                   side_effect=choose_files), \
             patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                   side_effect=choose_destination), \
             patch("pdf_studio.ui.main_window.os.replace",
                   side_effect=replace_once_then_real), \
             patch("pdf_studio.ui.main_window.QMessageBox.warning",
                   side_effect=lambda *args: warnings.append(args[1])), \
             patch.object(QDialog, "exec", new=drive_dialog):
            self.window.manage_attachments()

        self.assertEqual(open_calls, 2)
        self.assertEqual(save_calls, 2)
        self.assertEqual(warnings, ["添加附件失败", "提取附件失败"])
        reopened = PdfDocument(saved_pdf)
        try:
            self.assertEqual(reopened.embedded_files()[0]["name"], "notes.txt")
            self.assertEqual(reopened.extract_embedded_file("notes.txt"),
                             b"offline attachment payload")
        finally:
            reopened.close()

    def test_multi_file_add_rolls_back_as_one_transaction_on_duplicate_name(self):
        first_dir, second_dir = self.root / "first", self.root / "second"
        first_dir.mkdir()
        second_dir.mkdir()
        first, second = first_dir / "same.txt", second_dir / "same.txt"
        first.write_bytes(b"first")
        second.write_bytes(b"second")
        warnings = []

        def drive_dialog(dialog):
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            buttons["添加本地文件…"].click()
            buttons["关闭"].click()

        with patch("pdf_studio.ui.main_window.QFileDialog.getOpenFileNames",
                   return_value=([str(first), str(second)], "")), \
             patch("pdf_studio.ui.main_window.QMessageBox.warning",
                   side_effect=lambda *args: warnings.append(args[1])), \
             patch.object(QDialog, "exec", new=drive_dialog):
            self.window.manage_attachments()

        self.assertEqual(self.window.document.embedded_files(), [])
        self.assertFalse(self.window.document.can_undo)
        self.assertEqual(warnings, ["添加附件失败"])

    def test_dialog_action_exits_if_document_closes_while_dialog_is_open(self):
        dialogs = []

        def drive_dialog(dialog):
            dialogs.append(dialog)
            self.window.document.close()
            self.window.document = None
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            buttons["添加本地文件…"].click()

        with patch("pdf_studio.ui.main_window.QFileDialog.getOpenFileNames",
                   side_effect=AssertionError("picker must not open without a document")), \
             patch.object(QDialog, "exec", new=drive_dialog):
            self.window.manage_attachments()
        dialogs[0].deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
