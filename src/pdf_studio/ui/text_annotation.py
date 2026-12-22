"""An inline FreeText draft. The document is unchanged until confirmation."""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeySequence, QPixmap, QShortcut, QTextBlockFormat, QTextCursor
from PySide6.QtWidgets import (
    QColorDialog, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QTextEdit,
    QPushButton, QSpinBox, QToolButton, QVBoxLayout, QWidget,
)

from pdf_studio.ui.dialog_controls import DIALOG_CONTROL_STYLE


class TextBoxResizeHandle(QWidget):
    def __init__(self, parent):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.SizeFDiagCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._anchor = None
        self.setStyleSheet("background:#cf2d69;border:2px solid white;")

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._anchor = event.globalPosition()
            self._original_size = self.parentWidget().size()
            event.accept()

    def mouseMoveEvent(self, event):
        if self._anchor is not None:
            delta = (event.globalPosition() - self._anchor).toPoint()
            self.parentWidget().resize(self._original_size.width() + delta.x(),
                                       self._original_size.height() + delta.y())
            event.accept()

    def mouseReleaseEvent(self, event):
        self._anchor = None
        event.accept()


class InlineTextAnnotation(QWidget):
    confirmed = Signal()
    cancelled = Signal()
    preview_requested = Signal()

    def __init__(self, canvas, rect):
        super().__init__(canvas)
        self.color = QColor("#303846")
        self.fill_color = QColor("#fff2ad")
        self.font_family = "系统字体"
        self.bold = False
        self.italic = False
        self.scale = canvas.scale
        self._preview = QPixmap()
        self.editor = QTextEdit(self)
        self.editor.setAcceptRichText(False)
        self.editor.setPlaceholderText("输入文字批注…")
        self.editor.setStyleSheet("QTextEdit { background:white; border:2px solid #cf2d69; padding:0; }")
        self.preview = QLabel(self)
        self.preview.setStyleSheet("background:white;border:1px dashed #cf2d69;")
        self.preview.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.preview.hide()
        self.grip = TextBoxResizeHandle(self)
        self.grip.setToolTip("拖动调整批注区域大小")

        self.toolbar = QFrame(canvas)
        self.toolbar.setObjectName("textAnnotationToolbar")
        self.toolbar.setStyleSheet("""
            QFrame#textAnnotationToolbar {
                background:#ffffff; color:#303846;
                border:1px solid #dfe3e9; border-radius:10px;
            }
            QFrame#textAnnotationToolbar QLabel { color:#526074; }
            QFrame#textAnnotationToolbar QComboBox,
            QFrame#textAnnotationToolbar QSpinBox {
                min-height:32px; padding:0 8px; border:1px solid #d8dee8;
                border-radius:6px; background:#ffffff; color:#252b35;
            }
            QFrame#textAnnotationToolbar QComboBox:focus,
            QFrame#textAnnotationToolbar QSpinBox:focus { border-color:#cf2d69; }
            QFrame#textAnnotationToolbar QPushButton,
            QFrame#textAnnotationToolbar QToolButton {
                min-height:32px; padding:0 11px; border:1px solid #d8dee8;
                border-radius:6px; background:#ffffff; color:#323a47;
            }
            QFrame#textAnnotationToolbar QPushButton:hover,
            QFrame#textAnnotationToolbar QToolButton:hover {
                background:#f7f8fa; border-color:#c5ccd7;
            }
            QFrame#textAnnotationToolbar QPushButton:pressed,
            QFrame#textAnnotationToolbar QToolButton:pressed { background:#eef0f4; }
            QFrame#textAnnotationToolbar QToolButton:checked {
                color:#c91654; background:#fbe8ef; border-color:#efb8cc;
            }
            QFrame#textAnnotationToolbar QPushButton#primary {
                color:#ffffff; background:#cf2d69; border-color:#cf2d69;
                font-weight:600;
            }
            QFrame#textAnnotationToolbar QPushButton#primary:hover {
                background:#b9235b; border-color:#b9235b;
            }
            QFrame#textAnnotationToolbar QPushButton#primary:disabled {
                color:#9aa1ac; background:#f1f3f5; border-color:#e5e7eb;
            }
        """ + DIALOG_CONTROL_STYLE)
        layout = QVBoxLayout(self.toolbar)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(3)
        controls = QGridLayout()
        controls.setHorizontalSpacing(5)
        controls.setVerticalSpacing(4)
        controls.addWidget(QLabel("文字批注"), 0, 0)
        from pdf_studio.core.page_text import available_font_choices
        self.font_family_combo = QComboBox()
        self.font_family_combo.addItems(available_font_choices())
        self.font_family_combo.setCurrentText(self.font_family)
        self.font_family_combo.setToolTip("批注字体")
        self.font_family_combo.setMinimumWidth(105)
        self.font_family_combo.setMaximumWidth(130)
        controls.addWidget(self.font_family_combo, 0, 1)
        self.font_size = QSpinBox()
        self.font_size.setRange(6, 72)
        self.font_size.setValue(12)
        self.font_size.setSuffix(" 磅")
        self.font_size.setFixedWidth(88)
        self.font_size.setToolTip("批注字号")
        controls.addWidget(self.font_size, 0, 2)
        self.bold_button = QToolButton()
        self.bold_button.setText("B")
        self.bold_button.setToolTip("粗体")
        self.bold_button.setCheckable(True)
        controls.addWidget(self.bold_button, 0, 3)
        self.italic_button = QToolButton()
        self.italic_button.setText("I")
        self.italic_button.setToolTip("斜体")
        self.italic_button.setCheckable(True)
        controls.addWidget(self.italic_button, 0, 4)
        self.align = QComboBox()
        self.align.addItems(["左对齐", "居中", "右对齐"])
        self.align.setMaximumWidth(82)
        controls.addWidget(self.align, 0, 5)
        self.color_button = QPushButton("颜色")
        self.color_button.setToolTip("文字颜色")
        self.color_button.clicked.connect(self.choose_color)
        controls.addWidget(self.color_button, 1, 0)
        self.fill_enabled = QToolButton()
        self.fill_enabled.setText("底色")
        self.fill_enabled.setToolTip("显示文字批注底色")
        self.fill_enabled.setCheckable(True)
        controls.addWidget(self.fill_enabled, 1, 1)
        self.fill_color_button = QPushButton("")
        self.fill_color_button.setToolTip("批注底色")
        self.fill_color_button.clicked.connect(self.choose_fill_color)
        controls.addWidget(self.fill_color_button, 1, 2)
        self.preview_button = QToolButton()
        self.preview_button.setText("预览")
        self.preview_button.setCheckable(True)
        self.preview_button.toggled.connect(self._toggle_preview)
        controls.addWidget(self.preview_button, 1, 3)
        self.confirm_button = QPushButton("确定")
        self.confirm_button.setObjectName("primary")
        self.confirm_button.clicked.connect(self.confirmed)
        controls.addWidget(self.confirm_button, 1, 4)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.cancelled)
        controls.addWidget(cancel, 1, 5)
        layout.addLayout(controls)
        self.hint = QLabel("拖动右下角调整大小 · ⌘Enter 确定 · Esc 取消")
        self.hint.setStyleSheet("font-size:11px;color:#758092;border:0;background:transparent;")
        layout.addWidget(self.hint)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self.preview_requested)
        self.editor.textChanged.connect(self._draft_changed)
        self.font_family_combo.currentTextChanged.connect(self._draft_changed)
        self.font_size.valueChanged.connect(self._draft_changed)
        self.align.currentIndexChanged.connect(self._draft_changed)
        self.bold_button.toggled.connect(self._draft_changed)
        self.italic_button.toggled.connect(self._draft_changed)
        self.fill_enabled.toggled.connect(self._draft_changed)
        self._shortcuts = []
        for parent in (self, self.toolbar):
            for sequence, signal in ((QKeySequence("Ctrl+Return"), self.confirmed),
                                     (QKeySequence("Meta+Return"), self.confirmed)):
                shortcut = QShortcut(sequence, parent)
                shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
                shortcut.activated.connect(signal)
                self._shortcuts.append(shortcut)
        origin = canvas.page_origin()
        x = round(origin.x() + rect.x0 * self.scale)
        y = round(origin.y() + rect.y0 * self.scale)
        self.setGeometry(x, y, max(55, round(rect.width * self.scale)),
                         max(28, round(rect.height * self.scale)))
        self.setMinimumSize(55, 28)
        self.setMaximumSize(max(55, canvas.width() - canvas.MARGIN - x),
                            max(28, canvas.height() - canvas.MARGIN - y))
        self._draft_changed()
        self.show()
        self.grip.raise_()
        self.toolbar.show()
        self.toolbar.raise_()
        self.editor.setFocus()

    def values(self):
        origin = self.parentWidget().page_origin()
        rect = ((self.x() - origin.x()) / self.scale, (self.y() - origin.y()) / self.scale,
                (self.x() + self.width() - origin.x()) / self.scale,
                (self.y() + self.height() - origin.y()) / self.scale)
        return dict(rect=rect, text=self.editor.toPlainText(),
                    fontsize=self.font_size.value(),
                    color=(self.color.redF(), self.color.greenF(), self.color.blueF()),
                    align=self.align.currentIndex(), font_family=self.font_family_combo.currentText(),
                    bold=self.bold_button.isChecked(), italic=self.italic_button.isChecked(),
                    fill_color=((self.fill_color.redF(), self.fill_color.greenF(),
                                 self.fill_color.blueF()) if self.fill_enabled.isChecked() else None))

    def restore(self, values):
        self.color = QColor.fromRgbF(*values["color"])
        self.font_size.setValue(values["fontsize"])
        self.align.setCurrentIndex(values["align"])
        self.font_family_combo.setCurrentText(values.get("font_family", "系统字体"))
        self.bold_button.setChecked(bool(values.get("bold", False)))
        self.italic_button.setChecked(bool(values.get("italic", False)))
        fill = values.get("fill_color")
        self.fill_enabled.setChecked(fill is not None)
        if fill is not None:
            self.fill_color = QColor.fromRgbF(*fill)
        self.editor.setPlainText(values["text"])
        self._draft_changed()

    def choose_color(self):
        color = QColorDialog.getColor(self.color, self, "批注文字颜色")
        if color.isValid():
            self.color = color
            self._draft_changed()

    def choose_fill_color(self):
        color = QColorDialog.getColor(self.fill_color, self, "批注底色")
        if color.isValid():
            self.fill_color = color
            self._draft_changed()

    def _draft_changed(self, *_args):
        from pdf_studio.core.page_text import page_text_font
        font = page_text_font(self.font_family_combo.currentText(),
                              self.font_size.value(), self.bold_button.isChecked(),
                              self.italic_button.isChecked())
        font.setPixelSize(max(1, round(self.font_size.value() * self.scale)))
        self.editor.setFont(font)
        alignments = (Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignHCenter,
                      Qt.AlignmentFlag.AlignRight)
        alignment = Qt.Alignment(alignments[max(0, min(2, self.align.currentIndex()))])
        cursor = self.editor.textCursor()
        cursor.select(QTextCursor.SelectionType.Document)
        block = QTextBlockFormat()
        block.setAlignment(alignment)
        self.editor.blockSignals(True)
        try:
            cursor.mergeBlockFormat(block)
        finally:
            self.editor.blockSignals(False)
        background = self.fill_color.name() if self.fill_enabled.isChecked() else "white"
        self.editor.setStyleSheet(f"QTextEdit {{ background:{background};color:{self.color.name()};border:2px solid #cf2d69;padding:0; }}")
        self.color_button.setStyleSheet(f"border-bottom:3px solid {self.color.name()};")
        self.fill_color_button.setText(self.fill_color.name())
        self.fill_color_button.setStyleSheet(
            f"background:{self.fill_color.name()}; color:{'#fff' if self.fill_color.lightness() < 128 else '#222'}")
        self.fill_color_button.setEnabled(self.fill_enabled.isChecked())
        self.confirm_button.setEnabled(bool(self.editor.toPlainText().strip()))
        if self.preview_button.isChecked():
            self._preview_timer.start()

    def _toggle_preview(self, enabled):
        if enabled:
            self.preview_requested.emit()
        else:
            self.confirm_button.setEnabled(bool(self.editor.toPlainText().strip()))
        self.editor.setVisible(not enabled)
        self.preview.setVisible(enabled)
        self.grip.raise_()

    def set_preview(self, pixmap, error=""):
        self._preview = pixmap
        if not pixmap.isNull():
            self.preview.setPixmap(pixmap.scaled(self.preview.size(),
                                                 Qt.AspectRatioMode.IgnoreAspectRatio,
                                                 Qt.TransformationMode.SmoothTransformation))
        self.confirm_button.setEnabled(not error and bool(self.editor.toPlainText().strip()))
        self.hint.setText(error or "页面预览 · 拖动右下角调整大小 · Esc 取消")
        self.hint.setStyleSheet(
            f"font-size:11px;color:{'#b42318' if error else '#758092'};border:0;background:transparent;"
        )
        self._position_toolbar()

    def show_error(self, text):
        self.set_preview(self._preview, text)
        self.editor.setFocus()

    def _position_toolbar(self):
        self.toolbar.adjustSize()
        parent = self.parentWidget()
        x = max(0, min(self.x(), parent.width() - self.toolbar.width()))
        y = self.y() - self.toolbar.height() - 6
        if y < 0:
            y = min(parent.height() - self.toolbar.height(), self.y() + self.height() + 6)
        self.toolbar.move(x, max(0, y))

    def showEvent(self, event):
        super().showEvent(event)
        self._position_toolbar()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.editor.setGeometry(self.rect())
        self.preview.setGeometry(self.rect())
        self.grip.setGeometry(self.width() - 16, self.height() - 16, 16, 16)
        self.grip.raise_()
        if hasattr(self, "toolbar"):
            self._position_toolbar()
            if self.preview_button.isChecked():
                self._preview_timer.start()

    def dispose(self):
        self._preview_timer.stop()
        self.toolbar.hide()
        self.toolbar.deleteLater()
        self.hide()
        self.deleteLater()
