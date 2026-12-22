"""Compression input, preview, commit and undo/reopen workflow."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import random
from threading import Event
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.compression_dialog import CompressionDialog
from pdf_studio.ui.main_window import MainWindow


class CompressionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "photo-document.pdf"
        photo = self.root / "noise.png"
        pixmap = pdf.Pixmap(pdf.csRGB, (0, 0, 800, 800), False)
        rng = random.Random(20261215)
        for y in range(pixmap.height):
            for x in range(pixmap.width):
                pixmap.set_pixel(x, y, (rng.randrange(256), rng.randrange(256), rng.randrange(256)))
        pixmap.save(photo)
        with pdf.open() as raw:
            page = raw.new_page(width=200, height=200)
            page.insert_image(page.rect, filename=str(photo))
            page.insert_text((20, 35), "Selectable vector text", fontsize=15)
            page.insert_link({"kind": pdf.LINK_URI, "from": pdf.Rect(20, 20, 140, 42),
                              "uri": "https://example.invalid/compression"})
            page.add_text_annot(pdf.Point(30, 70), "Preserved annotation")
            raw.new_page(width=300, height=400).insert_text((40, 50), "Second page stays")
            raw.save(self.source, deflate=True)

    def open_document(self):
        document = PdfDocument(self.source)
        self.addCleanup(document.close)
        return document

    def wait_for(self, predicate, timeout_ms=10000):
        elapsed = 0
        while elapsed < timeout_ms and not predicate():
            QTest.qWait(20)
            elapsed += 20
        self.assertTrue(predicate(), "asynchronous compression did not finish")

    def test_worker_preview_isolated_then_apply_undo_redo_and_saved_reopen(self):
        document = self.open_document()
        original_pixels = document._document[0].get_pixmap().samples
        original_text = [page.get_text() for page in document._document]
        original_links = document._document[0].get_links()
        original_annots = [(annot.type, annot.info["content"])
                           for annot in document._document[0].annots()]
        snapshot = document._snapshot()
        revision = document._revision

        preview = PdfDocument.build_compressed_preview(snapshot, 120, 60, page_number=0)
        self.assertLess(preview["after_size"], preview["before_size"])
        self.assertNotEqual(preview["before_preview"], preview["after_preview"])
        self.assertEqual(document._revision, revision)
        self.assertFalse(document.dirty)
        self.assertEqual(document._document[0].get_pixmap().samples, original_pixels)

        document.apply_compressed_pdf(preview["pdf"])
        self.assertTrue(document.dirty)
        self.assertTrue(document.can_undo)
        self.assertEqual(document.page_count, 2)
        self.assertEqual([page.get_text() for page in document._document], original_text)
        self.assertEqual(document._document[0].get_links()[0]["uri"], original_links[0]["uri"])
        self.assertEqual([(annot.type, annot.info["content"])
                          for annot in document._document[0].annots()], original_annots)
        self.assertNotEqual(document._document[0].get_pixmap().samples, original_pixels)

        document.undo()
        self.assertFalse(document.dirty)
        self.assertEqual(document._document[0].get_pixmap().samples, original_pixels)
        document.redo()
        document.save()
        self.assertFalse(document.dirty)
        self.assertEqual(self.source.stat().st_size, preview["after_size"])
        reopened = PdfDocument(self.source)
        self.addCleanup(reopened.close)
        self.assertEqual(reopened.page_count, 2)
        self.assertEqual([page.get_text() for page in reopened._document], original_text)
        self.assertEqual(reopened._document[0].get_links()[0]["uri"], original_links[0]["uri"])
        self.assertEqual([(annot.type, annot.info["content"])
                          for annot in reopened._document[0].annots()], original_annots)

    def test_encrypted_pdf_keeps_password_through_preview_apply_and_reopen(self):
        document = self.open_document()
        protected_path = self.root / "protected.pdf"
        document.save_protected(protected_path, "compression password")
        with pdf.open(protected_path) as protected:
            self.assertTrue(protected.is_encrypted)
        preview = PdfDocument.build_compressed_preview(
            document._snapshot(), 120, 60, document._password, 0)
        self.assertLess(preview["after_size"], preview["before_size"])
        document.apply_compressed_pdf(preview["pdf"])
        output = self.root / "protected-compressed.pdf"
        document.save(output)
        with pdf.open(output) as reopened:
            self.assertTrue(reopened.is_encrypted)
            self.assertTrue(reopened.authenticate("compression password"))
            self.assertEqual(reopened.page_count, 2)

    def test_legacy_compression_entry_uses_a_valid_target_threshold(self):
        document = self.open_document()
        document.compress_images(dpi=120, quality=60)
        self.assertEqual(document.page_count, 2)
        self.assertTrue(document.can_undo)
        document.undo()
        self.assertFalse(document.dirty)

    def test_dialog_generates_preview_invalidates_changed_parameters_and_applies(self):
        document = self.open_document()
        dialog = CompressionDialog(document._snapshot(), 0, parent=None)
        self.addCleanup(dialog.deleteLater)
        dialog.dpi.setValue(120)
        dialog.quality.setValue(60)
        dialog.start_preview()
        self.wait_for(lambda: dialog.worker is None)
        self.assertTrue(dialog.apply_button.isEnabled())
        self.assertIn("减少", dialog.size_summary.text())
        self.assertFalse(dialog.before_preview.pixmap().isNull())
        self.assertFalse(dialog.after_preview.pixmap().isNull())
        prepared = dialog.compressed_pdf
        dialog.quality.setValue(55)
        self.assertFalse(dialog.apply_button.isEnabled())
        self.assertIsNone(dialog.compressed_pdf)
        dialog.start_preview()
        self.wait_for(lambda: dialog.worker is None)
        self.assertTrue(dialog.apply_button.isEnabled())
        dialog.apply_button.click()
        self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
        document.apply_compressed_pdf(dialog.compressed_pdf)
        self.assertEqual(document.page_count, 2)
        self.assertNotEqual(prepared, dialog.compressed_pdf)
        self.assertTrue(document.can_undo)

    def test_cancel_during_worker_waits_then_discards_preview_without_editing(self):
        document = self.open_document()
        before_pixels = document._document[0].get_pixmap().samples
        before_text = document._document[0].get_text()
        before = document._snapshot()
        dialog = CompressionDialog(before, 0, parent=None)
        self.addCleanup(dialog.deleteLater)
        dialog.dpi.setValue(120)
        dialog.quality.setValue(60)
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
        with patch("pdf_studio.ui.compression_dialog.subprocess.Popen",
                   side_effect=lambda *args, **kwargs: WaitingProcess()):
            dialog.start_preview()
            self.wait_for(started.is_set)
            dialog.reject()
            self.wait_for(lambda: dialog.worker is None)
        self.assertTrue(killed.is_set())
        self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
        self.assertIsNone(dialog.compressed_pdf)
        self.assertEqual(document._document[0].get_pixmap().samples, before_pixels)
        self.assertEqual(document._document[0].get_text(), before_text)
        self.assertFalse(document.dirty)
        self.assertFalse(document.can_undo)

    def test_main_window_applies_compression_from_reviewed_preview(self):
        window = MainWindow()
        self.addCleanup(window.deleteLater)
        def close_window():
            if window.document:
                window.document.close()
                window.document = None
            window.close()
        self.addCleanup(close_window)
        self.assertTrue(window._open_path(self.source))
        def drive_dialog():
            dialog = QApplication.activeModalWidget()
            if not isinstance(dialog, CompressionDialog):
                QTimer.singleShot(10, drive_dialog)
                return
            dialog.dpi.setValue(120)
            dialog.quality.setValue(60)
            dialog.start_preview()
            def apply_when_ready():
                if dialog.worker is None:
                    if dialog.apply_button.isEnabled():
                        dialog.accept()
                    else:
                        dialog.reject()
                    return
                QTimer.singleShot(20, apply_when_ready)
            QTimer.singleShot(20, apply_when_ready)
        QTimer.singleShot(0, drive_dialog)
        window.compress_pdf()
        self.assertEqual(window.document.page_count, 2)
        self.assertTrue(window.document.can_undo)
        self.assertTrue(window.document.dirty)
        window.undo()
        self.assertFalse(window.document.dirty)


if __name__ == "__main__":
    unittest.main()
