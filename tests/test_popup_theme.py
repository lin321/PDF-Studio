"""Shared visual treatment for application menus and standard dialogs."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest

from PySide6.QtWidgets import (
    QApplication, QFileDialog, QInputDialog, QMessageBox, QMenu, QPushButton,
)

from pdf_studio.ui.main_window import MainWindow


class PopupThemeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = MainWindow()
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        for menu in self.window.findChildren(QMenu):
            menu.hide()
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_file_and_context_menus_use_the_application_theme(self):
        self.window._show_file_menu()
        menu = self.window.file_menu_button.menu()
        self.app.processEvents()
        self.assertTrue(menu.property("_pdf_studio_menu_theme"))
        self.assertIn("#ffffff", menu.styleSheet())
        self.assertIn("#fbe8ef", menu.styleSheet())

        context_menu = QMenu(self.window)
        context_menu.addAction("测试菜单")
        context_menu.show()
        self.app.processEvents()
        self.assertTrue(context_menu.property("_pdf_studio_menu_theme"))
        context_menu.hide()

    def test_message_input_and_file_dialogs_share_the_dialog_theme(self):
        dialogs = (
            QMessageBox(self.window),
            QInputDialog(self.window),
            QFileDialog(self.window),
        )
        message_box = dialogs[0]
        message_box.setText("测试消息")
        message_box.setStandardButtons(QMessageBox.StandardButton.Ok)
        message_box.setDefaultButton(QMessageBox.StandardButton.Ok)

        for dialog in dialogs:
            with self.subTest(dialog=type(dialog).__name__):
                dialog.show()
                self.app.processEvents()
                self.assertTrue(dialog.property("_pdf_studio_dialog_theme"))
                self.assertIn("#ffffff", dialog.styleSheet())
                dialog.close()

        self.assertEqual(message_box.button(QMessageBox.StandardButton.Ok).objectName(),
                         "primary")
        input_buttons = dialogs[1].findChildren(QPushButton)
        self.assertTrue(any(button.objectName() == "primary"
                            for button in input_buttons))


if __name__ == "__main__":
    unittest.main()
