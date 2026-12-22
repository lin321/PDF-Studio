"""Shared defaults and properties for standard PDF annotations."""
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QCheckBox, QColorDialog, QDialog, QDialogButtonBox,
                               QDoubleSpinBox, QFormLayout, QLabel, QLineEdit,
                               QPushButton, QSpinBox, QTextEdit)
from pdf_studio.ui.localization import localize_standard_buttons


class AnnotationPropertiesDialog(QDialog):
    def __init__(self, values=None, parent=None, defaults=False):
        super().__init__(parent)
        self.setWindowTitle("批注默认样式" if defaults else "批注属性")
        self.resize(440, 420)
        values = dict(values or {})
        self._stroke = QColor.fromRgbF(*values.get("stroke", (.86, .18, .22)))
        fill = values.get("fill")
        self._fill = QColor.fromRgbF(*(fill or (1, .86, .12)))
        form = QFormLayout(self)
        self.stroke_button = QPushButton()
        self.fill_button = QPushButton()
        self.stroke_button.clicked.connect(lambda: self._choose_color(False))
        self.fill_button.clicked.connect(lambda: self._choose_color(True))
        self.fill_enabled = QCheckBox("使用填充色")
        self.fill_enabled.setChecked(fill is not None)
        self.fill_enabled.toggled.connect(self.fill_button.setEnabled)
        self.fill_button.setEnabled(fill is not None)
        form.addRow("线条 / 标记颜色", self.stroke_button)
        form.addRow(self.fill_enabled, self.fill_button)
        self.opacity = QSpinBox()
        self.opacity.setRange(5, 100)
        self.opacity.setSuffix("%")
        self.opacity.setValue(round(float(values.get("opacity", 1)) * 100))
        form.addRow("不透明度", self.opacity)
        self.width = QDoubleSpinBox()
        self.width.setRange(0, 20)
        self.width.setSingleStep(.5)
        self.width.setSuffix(" 磅")
        self.width.setValue(float(values.get("width", 1.5)))
        kind = values.get("kind", "")
        self.width.setEnabled(defaults or kind in {"Square", "Circle", "Line", "Ink", "Polygon", "PolyLine"})
        self.fill_enabled.setEnabled(defaults or kind in {"Square", "Circle", "Line", "Polygon", "PolyLine"})
        self.fill_button.setEnabled(self.fill_enabled.isEnabled() and fill is not None)
        form.addRow("线宽", self.width)
        self.author = QLineEdit(str(values.get("author", "")))
        form.addRow("作者", self.author)
        self.content = QTextEdit(str(values.get("content", "")))
        self.content.setMaximumHeight(130)
        form.addRow("内容", self.content)
        if defaults:
            self.content.hide()
            form.labelForField(self.content).hide()
        if values.get("kind") == "FreeText":
            self.content.setReadOnly(True)
            hint = QLabel("文字批注的正文与格式请在页面上点击后编辑。")
            hint.setWordWrap(True)
            form.addRow(hint)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok
                                   | QDialogButtonBox.StandardButton.Cancel)
        localize_standard_buttons(buttons)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)
        self._refresh_colors()

    def _choose_color(self, fill):
        current = self._fill if fill else self._stroke
        color = QColorDialog.getColor(current, self, "选择批注颜色")
        if color.isValid():
            if fill:
                self._fill = color
            else:
                self._stroke = color
            self._refresh_colors()

    def _refresh_colors(self):
        for button, color in ((self.stroke_button, self._stroke), (self.fill_button, self._fill)):
            button.setText(color.name())
            button.setStyleSheet(f"background:{color.name()}; color:{'#fff' if color.lightness() < 128 else '#222'}")

    def values(self):
        def channels(color):
            return color.redF(), color.greenF(), color.blueF()
        return dict(stroke=channels(self._stroke),
                    fill=channels(self._fill) if self.fill_enabled.isChecked() else None,
                    opacity=self.opacity.value() / 100, width=self.width.value(),
                    author=self.author.text(), content=self.content.toPlainText())
