"""Small in-page editors for AcroForm widgets."""

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QCheckBox, QComboBox, QLineEdit, QRadioButton, QWidget
import pymupdf as pdf


class InlineFormEditor(QWidget):
    confirmed = Signal(object)
    cancelled = Signal()

    def __init__(self, field, parent=None):
        super().__init__(parent)
        self.field = dict(field)
        self._finished = False
        self.setStyleSheet("""
            QWidget { background:#fff; border:1px solid #cf2d69; border-radius:3px; }
            QLineEdit, QComboBox, QCheckBox, QRadioButton { background:#fff; border:1px solid #cf2d69;
                border-radius:3px; padding:2px 5px; }
        """)
        field_type = self.field["type"]
        if field_type in (pdf.PDF_WIDGET_TYPE_CHECKBOX, pdf.PDF_WIDGET_TYPE_RADIOBUTTON):
            # Radio widgets must keep the selected state once chosen.  A
            # QCheckBox lets the user toggle a radio field back to ``Off``,
            # which is not a valid interaction for a radio group and can
            # leave the PDF with no option selected.
            self.editor = (QRadioButton("选择", self)
                           if field_type == pdf.PDF_WIDGET_TYPE_RADIOBUTTON
                           else QCheckBox("选中", self))
            value = self.field.get("value")
            self.editor.setChecked(value not in (None, False, "", "Off", 0))
            self.editor.toggled.connect(lambda checked: self._finish(bool(checked)))
        elif field_type in (pdf.PDF_WIDGET_TYPE_COMBOBOX, pdf.PDF_WIDGET_TYPE_LISTBOX):
            self.editor = QComboBox(self)
            choices = list(self.field.get("options") or [])
            current = str(self.field.get("value") or "")
            if current and current not in choices:
                choices.insert(0, current)
            self.editor.addItems([str(option) for option in choices])
            self.editor.setCurrentText(current)
            self.editor.activated.connect(
                lambda _index: self._finish(self.editor.currentText()))
        elif field_type == pdf.PDF_WIDGET_TYPE_TEXT:
            self.editor = QLineEdit(str(self.field.get("value") or ""), self)
            self.editor.setPlaceholderText(self.field.get("label", "输入内容"))
            self.editor.editingFinished.connect(
                lambda: self._finish(self.editor.text()))
        else:
            raise ValueError("此表单字段类型不支持页面内编辑")
        self.editor.installEventFilter(self)
        self.editor.setGeometry(self.rect())
        self.editor.show()

    def resizeEvent(self, event):
        self.editor.setGeometry(self.rect())
        super().resizeEvent(event)

    def eventFilter(self, watched, event):
        if watched is self.editor and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.cancel()
                return True
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and isinstance(self.editor, QLineEdit):
                self._finish(self.editor.text())
                return True
        return super().eventFilter(watched, event)

    def _finish(self, value):
        if self._finished:
            return
        self._finished = True
        self.confirmed.emit(value)

    def value(self):
        if isinstance(self.editor, QLineEdit):
            return self.editor.text()
        if isinstance(self.editor, QComboBox):
            return self.editor.currentText()
        return self.editor.isChecked()

    def retry(self):
        """Keep input available after a rejected document transaction."""
        self._finished = False
        self.editor.setFocus()

    def dispose(self):
        self._finished = True
        self.hide()
        self.deleteLater()

    def cancel(self):
        if self._finished:
            return
        self._finished = True
        self.cancelled.emit()
