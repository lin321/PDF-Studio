"""Local image-export lists, encoding, file safety and UI flow."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication, QDialog

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.image_export import ExtractImagesDialog
from pdf_studio.ui.main_window import MainWindow


class ImageExportTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        # macOS commonly exposes temporary directories through /var while
        # resolve() returns the canonical /private/var path.
        self.root = Path(self.temp.name).resolve()

    def tearDown(self):
        self.temp.cleanup()

    def _source(self, path, transparent=False):
        image_path = self.root / ("transparent.png" if transparent else "source.png")
        rgb = pdf.Pixmap(pdf.csRGB, (0, 0, 12, 8), False)
        for y in range(8):
            for x in range(12):
                rgb.set_pixel(x, y, (220, 35, 45))
        if transparent:
            pixmap = pdf.Pixmap(rgb, 1)
            pixmap.set_alpha(bytes(0 if x < 4 else 128 for y in range(8) for x in range(12)),
                             premultiply=False)
        else:
            pixmap = rgb
        pixmap.save(image_path)
        with pdf.open() as document:
            first = document.new_page(width=300, height=400)
            first.insert_image((40, 80, 140, 146), filename=str(image_path))
            first.insert_image((160, 180, 260, 246), filename=str(image_path))
            second = document.new_page(width=300, height=400)
            second.insert_image((60, 120, 180, 200), filename=str(image_path))
            document.save(path)
        return image_path

    def test_image_list_uses_visible_instances_and_keeps_page_identity(self):
        source = self.root / "source.pdf"
        self._source(source)
        document = PdfDocument(source)
        items = document.image_export_items()
        self.assertEqual(len(items), 3)
        self.assertEqual([item["page"] for item in items], [0, 0, 1])
        self.assertEqual([item["index"] for item in items], [1, 2, 1])
        self.assertEqual(len({item["xref"] for item in items}), 1)
        self.assertTrue(all(item["width"] == 12 and item["height"] == 8
                            for item in items))
        document.close()

    def test_soft_mask_is_combined_for_original_format_export(self):
        source = self.root / "masked.pdf"
        self._source(source, transparent=True)
        document = PdfDocument(source)
        item = document.image_export_items()[0]
        self.assertTrue(item["has_mask"])
        extension, data = document.image_export_bytes(item)
        self.assertEqual(extension, "png")
        image = pdf.Pixmap(data)
        self.assertTrue(image.alpha)
        self.assertEqual(image.samples[3], 0)
        self.assertEqual(image.samples[(4 * image.n) + 3], 128)
        document.close()

    def test_export_bytes_rechecks_copy_permission(self):
        source = self.root / "source.pdf"
        self._source(source)
        original = PdfDocument(source)
        item = original.image_export_items()[0]
        original._document.save(
            self.root / "restricted.pdf", encryption=pdf.PDF_ENCRYPT_AES_256,
            user_pw="readerpass", owner_pw="ownerpass",
            permissions=pdf.PDF_PERM_PRINT,
        )
        original.close()
        restricted = PdfDocument(self.root / "restricted.pdf")
        self.assertTrue(restricted.authenticate("readerpass"))
        try:
            with self.assertRaises(PermissionError):
                restricted.image_export_bytes(item)
        finally:
            restricted.close()

    def test_qimage_encoder_supports_png_jpg_bmp_and_tif(self):
        source = self.root / "masked.pdf"
        self._source(source, transparent=True)
        document = PdfDocument(source)
        _extension, data = document.image_export_bytes(document.image_export_items()[0])
        for fmt in ("png", "jpg", "bmp", "tif"):
            with self.subTest(fmt=fmt):
                encoded = MainWindow._encode_image_export(data, fmt)
                image = QImage.fromData(encoded)
                self.assertFalse(image.isNull())
                self.assertEqual(image.width(), 12)
                self.assertEqual(image.height(), 8)
                if fmt == "png":
                    self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
                    self.assertEqual(image.pixelColor(5, 0).alpha(), 128)
                if fmt == "jpg":
                    self.assertGreater(image.pixelColor(0, 0).red(), 235)
        document.close()

    def test_output_batch_rejects_collisions_and_rolls_back_write_failure(self):
        source = self.root / "source.pdf"
        self._source(source)
        document = PdfDocument(source)
        first = self.root / "one.png"
        second = self.root / "two.png"
        first.write_bytes(b"old first")
        second.write_bytes(b"old second")
        outputs = [(first, b"new first"), (second, b"new second")]
        with self.assertRaises(FileExistsError):
            document.write_image_exports(outputs)
        self.assertEqual(first.read_bytes(), b"old first")
        real_replace = os.replace

        failed = False

        def fail_second_install(source_path, target_path):
            nonlocal failed
            source_path, target_path = Path(source_path), Path(target_path)
            if (not failed and source_path.name.startswith(".pdf-studio-image-")
                    and not source_path.name.startswith(".pdf-studio-image-backup-")
                    and target_path.resolve() == second.resolve()):
                failed = True
                raise OSError("simulated disk error")
            return real_replace(source_path, target_path)

        with patch("pdf_studio.core.document.os.replace", side_effect=fail_second_install):
            with self.assertRaisesRegex(OSError, "simulated disk error"):
                document.write_image_exports(outputs, overwrite=True)
        self.assertEqual(first.read_bytes(), b"old first")
        self.assertEqual(second.read_bytes(), b"old second")
        self.assertFalse(any(path.name.startswith(".pdf-studio-image-")
                             for path in self.root.iterdir()))
        document.close()

    def test_output_batch_saves_without_dirtying_source_and_opens_as_images(self):
        source = self.root / "source.pdf"
        self._source(source)
        document = PdfDocument(source)
        items = document.image_export_items()
        outputs = []
        for index, item in enumerate(items, start=1):
            extension, data = document.image_export_bytes(item)
            outputs.append((self.root / f"image-{index}.{extension}", data))
        written = document.write_image_exports(outputs)
        self.assertEqual(written, [path.resolve() for path, _data in outputs])
        self.assertFalse(document.dirty)
        self.assertFalse(document.can_undo)
        self.assertEqual(len(list(self.root.glob("image-*.png"))), 3)
        for path in written:
            image = QImage(str(path))
            self.assertFalse(image.isNull())
        document.close()

    def test_incremental_batch_cancel_removes_staging_and_preserves_existing_files(self):
        source = self.root / "source.pdf"
        self._source(source)
        document = PdfDocument(source)
        first = self.root / "one.png"
        second = self.root / "two.png"
        first.write_bytes(b"keep me")
        batch = document.begin_image_export_batch([first, second], overwrite=True)
        batch.stage(0, b"partial image")
        staged_files = list(self.root.glob(".pdf-studio-image-*"))
        self.assertEqual(len(staged_files), 1)
        batch.cancel()
        self.assertEqual(first.read_bytes(), b"keep me")
        self.assertFalse(second.exists())
        self.assertFalse(any(self.root.glob(".pdf-studio-image-*")))
        self.assertFalse(document.dirty)
        self.assertFalse(document.can_undo)
        document.close()

    def test_responsive_progress_stops_between_steps_when_canceled(self):
        window = MainWindow()
        calls = []

        def step(index):
            calls.append(index)
            if index == 0:
                QTimer.singleShot(0, lambda: QApplication.activeModalWidget().cancel())

        completed = window._run_progress_steps("测试", "处理中…", 50, step)
        self.assertFalse(completed)
        self.assertEqual(calls, [0])
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()

    def test_dialog_selection_and_format_return_output_specification(self):
        source = self.root / "source.pdf"
        self._source(source)
        document = PdfDocument(source)
        output_directory = self.root / "images"
        output_directory.mkdir()
        dialog = ExtractImagesDialog(document.image_export_items(), output_directory)
        self.assertEqual(dialog.summary.text(), "已选 3 张图片")
        dialog.table.item(1, 0).setCheckState(Qt.CheckState.Unchecked)
        dialog.format.setCurrentIndex(2)
        spec = dialog.specification()
        self.assertEqual(len(spec["items"]), 2)
        self.assertEqual(spec["format"], "jpg")
        self.assertEqual(spec["directory"], output_directory.resolve())
        self.assertEqual(dialog.summary.text(), "已选 2 张图片")
        dialog.deleteLater()
        document.close()
        self.app.processEvents()

    def test_main_window_exports_selected_images_without_document_edit(self):
        source = self.root / "source.pdf"
        self._source(source)
        output_directory = self.root / "out"
        output_directory.mkdir()
        window = MainWindow()
        window.document = PdfDocument(source)
        items = window.document.image_export_items()
        specification = {
            "items": [items[1]], "directory": output_directory.resolve(),
            "format": "png",
        }
        with patch.object(ExtractImagesDialog, "exec",
                          return_value=QDialog.DialogCode.Accepted), \
             patch.object(ExtractImagesDialog, "specification",
                          return_value=specification), \
             patch("pdf_studio.ui.main_window.QMessageBox.information"):
            window.extract_images()
        output = output_directory / "source-第1页-图片02.png"
        self.assertTrue(output.is_file())
        self.assertFalse(window.document.dirty)
        self.assertFalse(window.document.can_undo)
        self.assertEqual(QImage(str(output)).width(), 12)
        window.document.close()
        window.document = None
        window._recovery_timer.stop()
        window.close()
        window.deleteLater()
        self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
