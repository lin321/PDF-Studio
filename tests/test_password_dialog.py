"""Password entry and visibility controls."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import unittest

from PySide6.QtWidgets import QApplication, QLineEdit

from pdf_studio.ui.localization import install_chinese_ui
from pdf_studio.ui.password_dialog import PasswordDialog


class PasswordDialogTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        install_chinese_ui(cls.app)

    def test_password_visibility_toggle_reveals_and_masks_input(self):
        dialog = PasswordDialog("输入密码", "请输入 PDF 的打开密码：")
        dialog.password_edit.setText("private-value")
        eye = dialog.visibility_buttons[0]
        self.assertEqual(dialog.password_edit.echoMode(), QLineEdit.EchoMode.Password)
        eye.click()
        self.assertEqual(dialog.password_edit.echoMode(), QLineEdit.EchoMode.Normal)
        self.assertEqual(dialog.password_edit.text(), "private-value")
        self.assertEqual(eye.toolTip(), "隐藏密码")
        eye.click()
        self.assertEqual(dialog.password_edit.echoMode(), QLineEdit.EchoMode.Password)
        self.assertEqual(eye.toolTip(), "显示密码")
        dialog.close()

    def test_protection_dialog_keeps_two_passwords_together_and_validates(self):
        dialog = PasswordDialog("PDF 密码保护", "设置打开密码：", confirm=True,
                                minimum_length=8)
        self.assertEqual(len(dialog.visibility_buttons), 2)
        dialog.password_edit.setText("short")
        dialog.confirm_edit.setText("short")
        dialog.accept()
        self.assertFalse(dialog.error_label.isHidden())
        self.assertIn("8", dialog.error_label.text())
        dialog.password_edit.setText("long-enough-password")
        dialog.confirm_edit.setText("different-password")
        dialog.accept()
        self.assertIn("不一致", dialog.error_label.text())
        dialog.confirm_edit.setText("long-enough-password")
        dialog.accept()
        self.assertEqual(dialog.result(), dialog.DialogCode.Accepted)
        self.assertEqual(dialog.values(),
                         ("long-enough-password", "long-enough-password"))


if __name__ == "__main__":
    unittest.main()
