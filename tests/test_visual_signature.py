"""Visible signatures remain ordinary, undoable, self-contained page images."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pymupdf as pdf
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog

from pdf_studio.core.document import PdfDocument
from pdf_studio.ui.main_window import MainWindow
from pdf_studio.ui.signature_dialog import SignatureDialog


class VisualSignatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / "source.pdf"
        with pdf.open() as doc:
            page = doc.new_page(width=400, height=600)
            page.insert_text((30, 50), "Signature workflow source")
            page.set_rotation(90)
            doc.save(self.source)

    def tearDown(self):
        self.temp.cleanup()

    def _window(self):
        window = MainWindow()
        window.show()
        self.app.processEvents()
        self.assertTrue(window._open_path(self.source))
        self.app.processEvents()
        self.addCleanup(self._close_window, window)
        return window

    def _close_window(self, window):
        window.close()
        window.document = None
        window.deleteLater()
        self.app.processEvents()

    def test_typed_signature_and_blank_guard_keep_transparent_background(self):
        dialog = SignatureDialog()
        self.addCleanup(dialog.deleteLater)
        self.assertFalse(dialog.insert_button.isEnabled())
        with self.assertRaisesRegex(ValueError, "签名图样"):
            dialog.image_bytes()
        dialog.name.setText("A very long full name " * 3)
        dialog.bold.setChecked(True)
        dialog.font_size.setValue(72)
        self.assertTrue(dialog.insert_button.isEnabled())
        image = QImage.fromData(dialog.image_bytes(), "PNG")
        self.assertFalse(image.isNull())
        self.assertTrue(image.hasAlphaChannel())
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
        self.assertEqual(image.pixelColor(image.width() - 1, image.height() - 1).alpha(), 0)
        # An overlong name must shrink inside the transparent image, rather
        # than leaving clipped glyphs on either vertical edge.
        self.assertTrue(any(image.pixelColor(x, y).alpha()
                            for x in range(40, image.width() - 40, 8)
                            for y in range(40, image.height() - 40, 8)))
        for x in (0, image.width() - 1):
            self.assertTrue(all(image.pixelColor(x, y).alpha() == 0
                                for y in range(image.height())))

    def test_handwriting_clear_and_image_import(self):
        dialog = SignatureDialog()
        self.addCleanup(dialog.deleteLater)
        dialog.tabs.setCurrentIndex(1)
        dialog.show()
        self.app.processEvents()
        self.assertFalse(dialog.insert_button.isEnabled())
        pad = dialog.pad
        QTest.mousePress(pad, Qt.MouseButton.LeftButton, pos=QPoint(40, 70))
        QTest.mouseMove(pad, QPoint(130, 120))
        QTest.mouseRelease(pad, Qt.MouseButton.LeftButton, pos=QPoint(220, 80))
        self.assertTrue(pad.has_signature)
        self.assertTrue(dialog.insert_button.isEnabled())
        image = QImage.fromData(dialog.image_bytes(), "PNG")
        self.assertEqual(image.pixelColor(0, 0).alpha(), 0)
        self.assertTrue(any(image.pixelColor(x, y).alpha()
                            for x in range(0, image.width(), 4)
                            for y in range(0, image.height(), 4)))
        QTest.mouseClick(dialog.clear_button, Qt.MouseButton.LeftButton)
        self.assertFalse(pad.has_signature)
        self.assertFalse(dialog.insert_button.isEnabled())
        with self.assertRaisesRegex(ValueError, "签名图样"):
            dialog.image_bytes()
        imported = self.root / "signature.png"
        image.save(str(imported))
        dialog.tabs.setCurrentIndex(2)
        with patch("pdf_studio.ui.signature_dialog.QFileDialog.getOpenFileName",
                   return_value=(str(imported), "")):
            dialog._browse_image()
        self.assertTrue(dialog.insert_button.isEnabled())
        self.assertEqual(QImage.fromData(dialog.image_bytes()), image)
        dialog.close()

    def test_place_on_rotated_page_undo_redo_and_reopen(self):
        window = self._window()
        def accept(dialog):
            dialog.name.setText("Alice Signature")
            return QDialog.DialogCode.Accepted
        with patch("pdf_studio.ui.main_window.SignatureDialog.exec", new=accept):
            window.add_visual_signature()
        self.assertFalse(window.document.dirty)
        self.assertFalse(window.document.can_undo)
        window._region_selected(pdf.Rect(90, 140, 370, 228), page_number=0)
        self.assertTrue(window.document.dirty)
        self.assertEqual(window.canvas.mode, "select")
        images = window.document.image_objects(0)
        self.assertEqual(len(images), 1)
        displayed = window.document.display_rect(0, images[0]["rect"])
        self.assertLess(abs(displayed.width / displayed.height - 1400 / 440), .05)
        self.assertTrue(pdf.Rect(90, 140, 370, 228).contains(displayed))
        self.assertFalse(window.document.is_signed)
        self.assertIn("Signature workflow source", window.document._document[0].get_text())
        window.undo()
        self.assertEqual(window.document.image_objects(0), [])
        window.redo()
        self.assertEqual(len(window.document.image_objects(0)), 1)
        target = self.root / "signed-appearance.pdf"
        window.document.save(target)
        with pdf.open(target) as saved:
            page = saved[0]
            self.assertEqual(page.rotation, 90)
            self.assertIn("Signature workflow source", page.get_text())
            self.assertEqual(len(page.get_image_info()), 1)
            image = saved.extract_image(page.get_images()[0][0])
            self.assertGreater(image["smask"], 0)
        reopened = PdfDocument(target)
        self.addCleanup(reopened.close)
        self.assertFalse(reopened.is_signed)
        self.assertEqual(len(reopened.image_objects(0)), 1)

    def test_cancel_creation_or_placement_preserves_document(self):
        window = self._window()
        with patch("pdf_studio.ui.main_window.SignatureDialog.exec",
                   return_value=QDialog.DialogCode.Rejected):
            window.add_visual_signature()
        self.assertFalse(window.document.dirty)
        self.assertFalse(window.document.can_undo)
        def accept(dialog):
            dialog.name.setText("Cancel signature")
            return QDialog.DialogCode.Accepted
        with patch("pdf_studio.ui.main_window.SignatureDialog.exec", new=accept):
            window.add_visual_signature()
        window.cancel_tool()
        self.assertFalse(window.document.dirty)
        self.assertFalse(window.document.can_undo)
        self.assertEqual(window.document.image_objects(0), [])


if __name__ == "__main__":
    unittest.main()
