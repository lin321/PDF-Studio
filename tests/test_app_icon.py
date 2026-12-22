"""Application branding asset and Qt icon wiring regressions."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest

from PySide6.QtCore import QSize
from PySide6.QtWidgets import QApplication

from pdf_studio.app import set_application_icon
from pdf_studio.ui.icons import application_icon
from pdf_studio.ui.main_window import MainWindow


class ApplicationIconTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_packaged_application_icon_renders_at_multiple_sizes(self):
        icon = application_icon()
        self.assertFalse(icon.isNull())
        for size in (QSize(32, 32), QSize(128, 128), QSize(512, 512)):
            with self.subTest(size=size):
                image = icon.pixmap(size).toImage()
                self.assertEqual(image.size(), size)
                self.assertTrue(any(
                    image.pixelColor(x, y).alpha() > 0
                    for x in range(image.width())
                    for y in range(image.height())
                ))

    def test_application_and_main_window_use_the_pdf_studio_icon(self):
        set_application_icon(self.app)
        window = MainWindow()
        try:
            self.assertFalse(self.app.windowIcon().isNull())
            self.assertFalse(window.windowIcon().isNull())
            self.assertEqual(self.app.windowIcon().cacheKey(),
                             application_icon().cacheKey())
            self.assertEqual(window.windowIcon().cacheKey(),
                             application_icon().cacheKey())
        finally:
            window.close()
            window.deleteLater()
            self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
