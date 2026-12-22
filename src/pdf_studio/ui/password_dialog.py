"""Password entry dialog with an explicit visibility toggle."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QToolButton, QVBoxLayout, QWidget,
)

from pdf_studio.ui.icons import line_icon
from pdf_studio.ui.localization import localize_standard_buttons


class PasswordDialog(QDialog):
    def __init__(self, title, prompt, parent=None, *, confirm=False,
                 minimum_length=0):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(390)
        self._confirm = bool(confirm)
        self._minimum_length = int(minimum_length)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        self.prompt_label = QLabel(prompt)
        self.prompt_label.setWordWrap(True)
        layout.addWidget(self.prompt_label)

        form = QFormLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)
        self.password_edit = QLineEdit()
        self.password_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.password_edit.setClearButtonEnabled(True)
        form.addRow("打开密码：" if confirm else "密码：",
                    self._password_row(self.password_edit))
        self.confirm_edit = None
        if confirm:
            self.confirm_edit = QLineEdit()
            self.confirm_edit.setEchoMode(QLineEdit.EchoMode.Password)
            self.confirm_edit.setClearButtonEnabled(True)
            form.addRow("确认密码：", self._password_row(self.confirm_edit))
        layout.addLayout(form)

        self.error_label = QLabel()
        self.error_label.setWordWrap(True)
        self.error_label.setStyleSheet("color: #b42332;")
        self.error_label.hide()
        layout.addWidget(self.error_label)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        localize_standard_buttons(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.password_edit.returnPressed.connect(
            self.confirm_edit.setFocus if self.confirm_edit else self.accept)
        if self.confirm_edit is not None:
            self.confirm_edit.returnPressed.connect(self.accept)
        self.password_edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def _password_row(self, edit):
        row = QWidget(self)
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(4)
        row_layout.addWidget(edit, 1)
        toggle = QToolButton(row)
        toggle.setCheckable(True)
        toggle.setAutoRaise(True)
        toggle.setIcon(line_icon("visibility"))
        toggle.setIconSize(QSize(16, 16))
        toggle.setFixedSize(30, 30)
        toggle.setAccessibleName("显示密码")
        toggle.setToolTip("显示密码")
        toggle.toggled.connect(lambda visible, field=edit, button=toggle:
                               self._set_visibility(field, button, visible))
        row_layout.addWidget(toggle)
        if not hasattr(self, "visibility_buttons"):
            self.visibility_buttons = []
        self.visibility_buttons.append(toggle)
        return row

    @staticmethod
    def _set_visibility(edit, button, visible):
        edit.setEchoMode(QLineEdit.EchoMode.Normal if visible
                         else QLineEdit.EchoMode.Password)
        label = "隐藏密码" if visible else "显示密码"
        button.setAccessibleName(label)
        button.setToolTip(label)
        button.setIcon(line_icon("hide" if visible else "visibility"))

    def values(self):
        return (self.password_edit.text(),
                self.confirm_edit.text() if self.confirm_edit is not None else None)

    def accept(self):
        password, confirmation = self.values()
        if self._minimum_length and len(password) < self._minimum_length:
            self.error_label.setText(f"密码至少需要 {self._minimum_length} 个字符。")
        elif self._confirm and password != confirmation:
            self.error_label.setText("两次输入的密码不一致，请重新确认。")
        else:
            self.error_label.hide()
            super().accept()
            return
        self.error_label.show()
