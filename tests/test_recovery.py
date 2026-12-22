"""Local crash-recovery snapshot regressions."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import json
import hashlib
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtWidgets import QApplication, QDialog

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.recovery_dialog import RecoveryPreviewDialog


class RecoveryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_dirty_document_gets_local_recovery_copy_and_save_cleans_it(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.pdf"
            with pdf.open() as original:
                original.new_page().insert_text((72, 72), "Original")
                original.save(source)
            recovery = root / "recovery"
            recovery.mkdir()
            window = MainWindow()
            window.document = PdfDocument(source)
            window.document.set_metadata(title="Unsaved title")
            with patch.object(window, "_recovery_directory", return_value=recovery):
                window._write_recovery_snapshot()
                snapshot, record = window._recovery_files(source)
                self.assertTrue(snapshot.is_file())
                self.assertTrue(record.is_file())
                with pdf.open(snapshot) as recovered:
                    self.assertEqual(recovered.metadata["title"], "Unsaved title")
                with patch.object(window, "_save_document_to",
                                  side_effect=OSError("simulated disk error")), \
                     patch("pdf_studio.ui.main_window.QMessageBox.critical"):
                    window.save_pdf()
                self.assertTrue(window.document.dirty)
                self.assertTrue(snapshot.exists())
                self.assertTrue(record.exists())
                with pdf.open(source) as untouched:
                    self.assertNotEqual(untouched.metadata["title"], "Unsaved title")
                window.save_pdf()
                self.assertFalse(snapshot.exists())
                self.assertFalse(record.exists())
                with pdf.open(source) as saved:
                    self.assertEqual(saved.metadata["title"], "Unsaved title")
            window.document.close()
            window._recovery_timer.stop()
            window.deleteLater()
            self.app.processEvents()

    def test_recovery_metadata_write_does_not_follow_fixed_temp_symlink(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.pdf"
            with pdf.open() as original:
                original.new_page().insert_text((72, 72), "Original")
                original.save(source)
            recovery = root / "recovery"
            recovery.mkdir()
            victim = root / "unrelated.txt"
            victim.write_text("keep this file", encoding="utf-8")
            window = MainWindow()
            window._recovery_timer.stop()
            window.document = PdfDocument(source)
            window.document.set_metadata(title="Unsaved")
            with patch.object(window, "_recovery_directory", return_value=recovery):
                _snapshot, metadata = window._recovery_files(source)
                legacy_temporary = metadata.with_suffix(".json.tmp")
                legacy_temporary.symlink_to(victim)
                window._write_recovery_snapshot()
            self.assertEqual(victim.read_text(encoding="utf-8"), "keep this file")
            self.assertTrue(legacy_temporary.is_symlink())
            self.assertTrue(metadata.is_file())
            window.document.close()
            window.document = None
            window.deleteLater()
            self.app.processEvents()

    def test_save_snapshot_rejects_hardlink_and_symlink_to_source(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.pdf"
            with pdf.open() as original:
                original.new_page().insert_text((72, 72), "Original")
                original.save(source)
            document = PdfDocument(source)
            document.set_metadata(title="Unsaved")
            original_bytes = source.read_bytes()
            hardlink = root / "hardlink.pdf"
            symlink = root / "symlink.pdf"
            os.link(source, hardlink)
            symlink.symlink_to(source)
            try:
                for destination in (hardlink, symlink):
                    with self.subTest(destination=destination.name):
                        with self.assertRaisesRegex(ValueError, "不能覆盖原始文件|不能写入符号链接"):
                            document.save_snapshot(destination)
                        self.assertEqual(source.read_bytes(), original_bytes)
                self.assertTrue(hardlink.samefile(source))
                self.assertTrue(symlink.is_symlink())
            finally:
                document.close()

    def _source_and_snapshot(self, root):
        source = root / "important.pdf"
        with pdf.open() as original:
            original.new_page().insert_text((72, 72), "Original document")
            original.save(source)
        document = PdfDocument(source)
        document.set_metadata(title="Unsaved recovery title")
        snapshot = root / "recovery.pdf"
        document.save_snapshot(snapshot)
        record = {"original": str(source), "page": 0,
                  "saved_at": "2026-12-15T12:00:00+08:00"}
        document.close()
        return source, snapshot, record

    def test_recovery_preview_shows_first_page_and_cancel_has_no_side_effect(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            _source, snapshot, record = self._source_and_snapshot(root)
            dialog = RecoveryPreviewDialog(snapshot, record)
            self.assertIn("1 页", dialog.document_summary.text())
            self.assertIn("Unsaved recovery title", dialog.document_summary.text())
            self.assertFalse(dialog.preview.pixmap().isNull())
            dialog.reject()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Rejected)
            self.assertTrue(snapshot.exists())
            self.assertFalse((root / "important-恢复.pdf").exists())
            dialog.deleteLater()
            self.app.processEvents()

    def test_encrypted_recovery_preview_explains_password_flow(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, _snapshot, record = self._source_and_snapshot(root)
            document = PdfDocument(source)
            encrypted = root / "encrypted-recovery.pdf"
            document.save_protected(encrypted, "recovery-password")
            document.close()
            dialog = RecoveryPreviewDialog(encrypted, record)
            self.assertIn("已加密", dialog.preview.text())
            self.assertIn("打开时会请求 PDF 密码", dialog.preview.text())
            dialog.reject()
            dialog.deleteLater()
            self.app.processEvents()

    def test_recover_previews_then_saves_copy_and_clears_recovery_after_save(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, snapshot, record = self._source_and_snapshot(root)
            recovery = root / "recovery"
            recovery.mkdir()
            key = hashlib.sha256(str(source.resolve()).encode()).hexdigest()[:24]
            managed_snapshot = recovery / f"{key}.pdf"
            managed_record = recovery / f"{key}.json"
            snapshot.replace(managed_snapshot)
            managed_record.write_text(json.dumps(record), encoding="utf-8")
            output = root / "restored-copy.pdf"
            window = MainWindow()
            window._recovery_timer.stop()
            self.addCleanup(window.deleteLater)
            with (patch.object(window, "_recovery_directory", return_value=recovery),
                  patch("pdf_studio.ui.main_window.QInputDialog.getItem",
                        return_value=(f"{source.name}  ·  {source}", True)),
                  patch.object(RecoveryPreviewDialog, "exec",
                               return_value=QDialog.DialogCode.Accepted),
                  patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                        return_value=(str(output), "PDF 文件 (*.pdf)"))):
                window.recover_local_copy()
                self.assertEqual(window.document.path, output.resolve())
                self.assertTrue(window.document.dirty)
                self.assertEqual(window._recovery_original_path, str(source))
                with pdf.open(output) as restored:
                    self.assertEqual(restored.metadata["title"], "Unsaved recovery title")
                with pdf.open(source) as original:
                    self.assertNotEqual(original.metadata["title"], "Unsaved recovery title")
                self.assertTrue(managed_snapshot.exists())
                window.save_pdf()
                self.assertFalse(managed_snapshot.exists())
                self.assertFalse(managed_record.exists())
            window.document.close()
            window.document = None
            self.app.processEvents()

    def test_recovery_refuses_original_path_and_keeps_recovery_record(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, snapshot, record = self._source_and_snapshot(root)
            recovery = root / "recovery"
            recovery.mkdir()
            key = hashlib.sha256(str(source.resolve()).encode()).hexdigest()[:24]
            managed_snapshot = recovery / f"{key}.pdf"
            managed_record = recovery / f"{key}.json"
            snapshot.replace(managed_snapshot)
            managed_record.write_text(json.dumps(record), encoding="utf-8")
            original_bytes = source.read_bytes()
            window = MainWindow()
            window._recovery_timer.stop()
            self.addCleanup(window.deleteLater)
            with (patch.object(window, "_recovery_directory", return_value=recovery),
                  patch("pdf_studio.ui.main_window.QInputDialog.getItem",
                        return_value=(f"{source.name}  ·  {source}", True)),
                  patch.object(RecoveryPreviewDialog, "exec",
                               return_value=QDialog.DialogCode.Accepted),
                  patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                        return_value=(str(source), "PDF 文件 (*.pdf)")),
                  patch("pdf_studio.ui.main_window.QMessageBox.warning") as warning):
                window.recover_local_copy()
            warning.assert_called_once()
            self.assertEqual(source.read_bytes(), original_bytes)
            self.assertTrue(managed_snapshot.exists())
            self.assertTrue(managed_record.exists())
            self.assertIsNone(window.document)
            self.app.processEvents()

    def test_recovery_refuses_hardlink_to_original(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, snapshot, record = self._source_and_snapshot(root)
            recovery = root / "recovery"
            recovery.mkdir()
            key = hashlib.sha256(str(source.resolve()).encode()).hexdigest()[:24]
            managed_snapshot = recovery / f"{key}.pdf"
            managed_record = recovery / f"{key}.json"
            snapshot.replace(managed_snapshot)
            managed_record.write_text(json.dumps(record), encoding="utf-8")
            output = root / "linked-output.pdf"
            os.link(source, output)
            original_bytes = source.read_bytes()
            window = MainWindow()
            window._recovery_timer.stop()
            self.addCleanup(window.deleteLater)
            with (patch.object(window, "_recovery_directory", return_value=recovery),
                  patch("pdf_studio.ui.main_window.QInputDialog.getItem",
                        return_value=(f"{source.name}  ·  {source}", True)),
                  patch.object(RecoveryPreviewDialog, "exec",
                               return_value=QDialog.DialogCode.Accepted),
                  patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName",
                        return_value=(str(output), "PDF 文件 (*.pdf)")),
                  patch("pdf_studio.ui.main_window.QMessageBox.warning") as warning):
                window.recover_local_copy()
            warning.assert_called_once()
            self.assertEqual(source.read_bytes(), original_bytes)
            self.assertEqual(output.read_bytes(), original_bytes)
            self.assertTrue(managed_snapshot.exists())
            self.assertTrue(managed_record.exists())
            self.assertIsNone(window.document)
            self.app.processEvents()

    def test_malformed_recovery_metadata_is_skipped(self):
        with TemporaryDirectory() as directory:
            recovery = Path(directory) / "recovery"
            recovery.mkdir()
            for index, payload in enumerate(("[]", "null", "42")):
                (recovery / f"bad-{index}.json").write_text(payload, encoding="utf-8")
                (recovery / f"bad-{index}.pdf").write_bytes(b"unused")
            window = MainWindow()
            window._recovery_timer.stop()
            self.addCleanup(window.deleteLater)
            with (patch.object(window, "_recovery_directory", return_value=recovery),
                  patch("pdf_studio.ui.main_window.QMessageBox.information") as information,
                  patch("pdf_studio.ui.main_window.QInputDialog.getItem") as select_record):
                window.recover_local_copy()
            information.assert_called_once()
            select_record.assert_not_called()
            self.app.processEvents()

    def test_cancel_recovery_preview_does_not_open_save_panel(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            source, snapshot, record = self._source_and_snapshot(root)
            recovery = root / "recovery"
            recovery.mkdir()
            key = hashlib.sha256(str(source.resolve()).encode()).hexdigest()[:24]
            managed_snapshot = recovery / f"{key}.pdf"
            managed_record = recovery / f"{key}.json"
            snapshot.replace(managed_snapshot)
            managed_record.write_text(json.dumps(record), encoding="utf-8")
            window = MainWindow()
            window._recovery_timer.stop()
            self.addCleanup(window.deleteLater)
            with (patch.object(window, "_recovery_directory", return_value=recovery),
                  patch("pdf_studio.ui.main_window.QInputDialog.getItem",
                        return_value=(f"{source.name}  ·  {source}", True)),
                  patch.object(RecoveryPreviewDialog, "exec",
                               return_value=QDialog.DialogCode.Rejected),
                  patch("pdf_studio.ui.main_window.QFileDialog.getSaveFileName") as save_panel):
                window.recover_local_copy()
            save_panel.assert_not_called()
            self.assertTrue(managed_snapshot.exists())
            self.assertTrue(managed_record.exists())
            self.assertIsNone(window.document)
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
