"""Responsive, atomic UI saves staged in a separate PDF process."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QProgressDialog, QPushButton

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow


class BackgroundSaveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "source.pdf"
        with pdf.open() as raw:
            page = raw.new_page(width=420, height=600)
            page.insert_text((60, 90), "Source title")
            page.insert_link({"kind": pdf.LINK_URI, "from": pdf.Rect(50, 70, 170, 100),
                              "uri": "https://example.invalid/save"})
            raw.new_page(width=420, height=600).insert_text((60, 90), "Second page")
            raw.save(self.source)
        self.window = MainWindow()
        self.window._recovery_timer.stop()
        self.window.document = PdfDocument(self.source)
        self.addCleanup(self.close_window)

    def close_window(self):
        if self.window.document:
            self.window.document.close()
            self.window.document = None
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_save_as_stages_result_then_marks_saved_and_keeps_undo(self):
        document = self.window.document
        document.set_metadata(title="Saved in worker process")
        self.assertTrue(document.dirty)
        destination = self.root / "copy.pdf"
        result = self.window._save_document_to(destination)
        self.assertEqual(result, destination.resolve())
        self.assertEqual(document.path, destination.resolve())
        self.assertFalse(document.dirty)
        self.assertTrue(document.can_undo)
        with pdf.open(destination) as saved:
            self.assertEqual(saved.page_count, 2)
            self.assertEqual(saved.metadata["title"], "Saved in worker process")
            self.assertEqual(saved[0].get_links()[0]["uri"], "https://example.invalid/save")
        document.undo()
        self.assertTrue(document.dirty)
        self.assertNotEqual(document.metadata["title"], "Saved in worker process")

    def test_encrypted_save_preserves_password_and_page_content(self):
        document = self.window.document
        protected = self.root / "protected.pdf"
        document.save_protected(protected, "background-save-password")
        document.set_metadata(title="Encrypted update")
        self.assertEqual(self.window._save_document_to(protected), protected.resolve())
        self.assertFalse(document.dirty)
        with pdf.open(protected) as saved:
            self.assertTrue(saved.is_encrypted)
            self.assertTrue(saved.authenticate("background-save-password"))
            self.assertEqual(saved.page_count, 2)
            self.assertEqual(saved.metadata["title"], "Encrypted update")

    def test_cancel_stops_worker_and_leaves_existing_target_and_document_untouched(self):
        document = self.window.document
        document.set_metadata(title="Never saved")
        before = self.source.read_bytes()
        started, killed = Event(), Event()

        class WaitingProcess:
            def __init__(self):
                started.set()
            def poll(self):
                return -9 if killed.is_set() else None
            def communicate(self, input=None):
                killed.wait(5)
                return b"", b""
            def kill(self):
                killed.set()

        def cancel_after_worker_starts():
            if started.is_set():
                progress = self.window.findChild(QProgressDialog)
                self.assertIsNotNone(progress)
                button = progress.findChild(QPushButton)
                self.assertIsNotNone(button)
                button.click()
            else:
                QTimer.singleShot(10, cancel_after_worker_starts)

        with patch("pdf_studio.ui.background_save.subprocess.Popen",
                   side_effect=lambda *args, **kwargs: WaitingProcess()):
            QTimer.singleShot(0, cancel_after_worker_starts)
            result = self.window._save_document_to(self.source)
        self.assertIsNone(result)
        self.assertTrue(killed.is_set())
        self.assertEqual(self.source.read_bytes(), before)
        self.assertTrue(document.dirty)
        self.assertEqual(document.metadata["title"], "Never saved")
        self.assertEqual(list(self.root.glob(".pdf-studio-save-stage-*")), [])


if __name__ == "__main__":
    unittest.main()
