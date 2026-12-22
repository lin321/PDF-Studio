"""Page text insertion controls and the editable on-page text draft."""

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor, QIcon, QKeySequence, QPainter, QPen, QShortcut, QTextBlockFormat,
    QTextCharFormat, QTextCursor, QPixmap,
)
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDoubleSpinBox, QFrame,
    QHBoxLayout, QLabel, QPushButton, QSlider, QSpinBox, QTextEdit, QToolButton,
    QWidget,
)

from pdf_studio.ui.text_annotation import TextBoxResizeHandle
from pdf_studio.core.page_text import available_font_choices, page_text_font


class PageTextToolbar(QFrame):
    """Persistent contextual controls shown below the main ribbon."""

    commit_requested = Signal()
    cancel_requested = Signal()
    delete_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("pageTextToolbar")
        self.setStyleSheet("""
            QFrame#pageTextToolbar { background:#fff; border:0; }
            QFrame#pageTextToolbar QToolButton,
            QFrame#pageTextToolbar QPushButton,
            QFrame#pageTextToolbar QComboBox,
            QFrame#pageTextToolbar QSpinBox,
            QFrame#pageTextToolbar QDoubleSpinBox,
            QFrame#pageTextToolbar QCheckBox { min-height:30px; }
            QFrame#pageTextToolbar QToolButton { min-width:32px; font-size:14px; }
            QFrame#pageTextToolbar QToolButton:checked { background:#e8f0ff; color:#225dc1; }
            QFrame#pageTextToolbar QPushButton { padding:3px 9px; }
        """)
        row = QHBoxLayout(self)
        row.setContentsMargins(12, 5, 12, 5)
        row.setSpacing(7)

        self.font_size = QSpinBox()
        self.font_size.setRange(6, 144)
        self.font_size.setValue(12)
        self.font_size.setSuffix(" 磅")
        self.font_size.setFixedWidth(84)
        self.font_size.setToolTip("字号")
        row.addWidget(self.font_size)

        self.font_family = QComboBox()
        self.font_family.setMinimumWidth(128)
        for label in available_font_choices():
            self.font_family.addItem(label, label)
        self.font_family.setToolTip("字体")
        row.addWidget(self.font_family)

        row.addWidget(self._separator())
        self.bold = self._format_button("B", "粗体")
        self.bold.setStyleSheet("font-weight:bold")
        self.italic = self._format_button("I", "斜体")
        self.italic.setStyleSheet("font-style:italic")
        self.underline = self._format_button("U", "下划线")
        self.underline.setStyleSheet("text-decoration:underline")
        for button in (self.bold, self.underline, self.italic):
            row.addWidget(button)

        row.addWidget(self._separator())
        self.align_group = QButtonGroup(self)
        self.align_group.setExclusive(True)
        self.align_buttons = []
        for index, tip in enumerate(("左对齐", "居中对齐", "右对齐")):
            button = QToolButton()
            button.setIcon(self._alignment_icon(index))
            button.setToolTip(tip)
            button.setCheckable(True)
            button.setFixedWidth(34)
            self.align_group.addButton(button, index)
            self.align_buttons.append(button)
            row.addWidget(button)
        self.align_buttons[0].setChecked(True)

        row.addWidget(self._separator())
        self.color = QColor("#222831")
        self.border_color = QColor("#3478ef")
        self.background_color = QColor("#ffffff")
        self.text_color_button = self._color_button("文字颜色", "文字颜色", "text")
        row.addWidget(self.text_color_button)

        row.addWidget(QLabel("边框宽度"))
        self.border_width = QDoubleSpinBox()
        self.border_width.setRange(0, 12)
        self.border_width.setDecimals(2)
        self.border_width.setSingleStep(.25)
        self.border_width.setValue(0)
        self.border_width.setSuffix(" 磅")
        self.border_width.setToolTip("边框宽度")
        self.border_width.setFixedWidth(82)
        self.border_width_slider = QSlider(Qt.Orientation.Horizontal)
        self.border_width_slider.setRange(0, 1200)
        self.border_width_slider.setValue(0)
        self.border_width_slider.setFixedWidth(100)
        self.border_width_slider.setToolTip("拖动调整边框宽度")
        self.border_width_slider.valueChanged.connect(lambda value: self.border_width.setValue(value / 100))
        self.border_width.valueChanged.connect(lambda value: self.border_width_slider.setValue(round(value * 100)))
        row.addWidget(self.border_width)
        row.addWidget(self.border_width_slider)
        self.border_color_button = self._color_button("边框颜色", "边框颜色", "border")
        row.addWidget(self.border_color_button)

        row.addWidget(self._separator())
        self.background = QCheckBox("填充底色")
        row.addWidget(self.background)
        self.background_button = self._color_button("填充颜色", "填充颜色", "background")
        row.addWidget(self.background_button)

        row.addStretch(1)
        self.preview_button = QToolButton()
        self.preview_button.setText("预览")
        self.preview_button.setCheckable(True)
        self.preview_button.setToolTip("查看文字写入文档后的排版")
        row.addWidget(self.preview_button)
        self.commit_button = QPushButton("完成")
        self.commit_button.setObjectName("pageTextCommit")
        self.commit_button.clicked.connect(self.commit_requested)
        row.addWidget(self.commit_button)
        self.delete_button = QPushButton("删除")
        self.delete_button.setEnabled(False)
        self.delete_button.setToolTip("删除当前选中的文字对象")
        self.delete_button.clicked.connect(self.delete_requested)
        row.addWidget(self.delete_button)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.clicked.connect(self.cancel_requested)
        row.addWidget(self.cancel_button)

        self.set_editing(False)
        self._refresh_color_swatches()
        self.bold.toggled.connect(self._format_changed)
        self.italic.toggled.connect(self._format_changed)
        self.underline.toggled.connect(self._format_changed)
        self.font_family.currentIndexChanged.connect(self._format_changed)
        self.font_size.valueChanged.connect(self._format_changed)
        self.align_group.idClicked.connect(self._format_changed)
        self.background.toggled.connect(self._format_changed)
        self.border_width.valueChanged.connect(self._format_changed)

    format_changed = Signal()

    @staticmethod
    def _alignment_icon(alignment):
        pixmap = QPixmap(24, 24)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#303846"), 1.6))
        for index, length in enumerate((18, 12, 18, 12)):
            left = 3 if alignment == 0 else (24 - length) / 2 if alignment == 1 else 21 - length
            painter.drawLine(round(left), 5 + index * 5, round(left + length), 5 + index * 5)
        painter.end()
        return QIcon(pixmap)

    @staticmethod
    def _separator():
        line = QFrame()
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFrameShadow(QFrame.Shadow.Plain)
        line.setStyleSheet("color:#e1e5eb")
        line.setFixedHeight(24)
        return line

    @staticmethod
    def _format_button(label, tooltip):
        button = QToolButton()
        button.setText(label)
        button.setToolTip(tooltip)
        button.setCheckable(True)
        return button

    def _color_button(self, label, tooltip, target):
        button = QPushButton(label)
        button.setToolTip(tooltip)
        button.clicked.connect(lambda: self._choose_color(target))
        return button

    def _choose_color(self, target):
        attribute = {"text": "color", "border": "border_color", "background": "background_color"}[target]
        current = getattr(self, attribute)
        title = {"text": "选择文字颜色", "border": "选择边框颜色", "background": "选择填充颜色"}[target]
        color = QColorDialog.getColor(current, self, title)
        if color.isValid():
            setattr(self, attribute, color)
            self._refresh_color_swatches()
            self._format_changed()

    def _refresh_color_swatches(self):
        for button, color in ((self.text_color_button, self.color),
                              (self.border_color_button, self.border_color),
                              (self.background_button, self.background_color)):
            button.setStyleSheet(f"border-bottom:3px solid {color.name()};")

    def _format_changed(self):
        self.format_changed.emit()

    def values(self):
        return dict(
            fontsize=self.font_size.value(), family=self.font_family.currentData(),
            color=(self.color.redF(), self.color.greenF(), self.color.blueF()),
            bold=self.bold.isChecked(), italic=self.italic.isChecked(),
            underline=self.underline.isChecked(), align=self.align_group.checkedId(),
            border_width=self.border_width.value(),
            border_color=(self.border_color.redF(), self.border_color.greenF(), self.border_color.blueF()),
            fill_color=((self.background_color.redF(), self.background_color.greenF(), self.background_color.blueF())
                        if self.background.isChecked() else None),
        )

    def set_editing(self, enabled, has_text=False):
        self.preview_button.setEnabled(enabled and has_text)
        self.commit_button.setEnabled(enabled and has_text)
        if not enabled:
            self.preview_button.setChecked(False)
            self.delete_button.setEnabled(False)


class InlinePageText(QWidget):
    """Text editor positioned at a page click; content is committed to the PDF."""

    committed = Signal()
    cancelled = Signal()
    preview_requested = Signal()

    def __init__(self, canvas, point, toolbar: PageTextToolbar):
        super().__init__(canvas)
        self.scale = canvas.scale
        self.toolbar = toolbar
        self.object_id = None
        self._preview = QPixmap()

        self.editor = QTextEdit(self)
        self.editor.setAcceptRichText(False)
        self.editor.setPlaceholderText("在此输入文字…")
        self.editor.setStyleSheet("QTextEdit { background:white; border:2px solid #3478ef; padding:2px; }")
        self.preview = QLabel(self)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        self.preview.setStyleSheet("background:white;border:1px dashed #3478ef;")
        self.preview.hide()
        self.grip = TextBoxResizeHandle(self)
        self.grip.setToolTip("拖动调整文本框大小")

        origin = canvas.page_origin()
        x = round(origin.x() + point[0] * self.scale)
        y = round(origin.y() + point[1] * self.scale)
        available_width = max(1, canvas.width() - canvas.page_margin - x)
        available_height = max(1, canvas.height() - canvas.page_margin - y)
        width = min(round(260 * self.scale), available_width)
        height = min(round(82 * self.scale), available_height)
        self.setGeometry(x, y, max(1, width), max(1, height))
        self.setMinimumSize(min(60, max(1, available_width)), min(34, max(1, available_height)))
        self.setMaximumSize(available_width, available_height)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(180)
        self._preview_timer.timeout.connect(self.preview_requested)
        self.editor.textChanged.connect(self._draft_changed)
        self.toolbar.preview_button.toggled.connect(self._toggle_preview)
        self.toolbar.format_changed.connect(self._refresh_editor_style)
        for sequence, signal in (("Ctrl+Return", self.committed),
                                 ("Meta+Return", self.committed)):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(signal)

        self._refresh_editor_style()
        self.show()
        self.grip.raise_()
        self.editor.setFocus()
        self.editor.moveCursor(QTextCursor.MoveOperation.Start)

    def values(self):
        origin = self.parentWidget().page_origin()
        rect = ((self.x() - origin.x()) / self.scale, (self.y() - origin.y()) / self.scale,
                (self.x() + self.width() - origin.x()) / self.scale,
                (self.y() + self.height() - origin.y()) / self.scale)
        return {**self.toolbar.values(), "rect": rect, "text": self.editor.toPlainText(),
                "id": self.object_id}

    def _refresh_editor_style(self, *_args):
        settings = self.toolbar.values()
        cursor = self.editor.textCursor()
        position = cursor.position()
        anchor = cursor.anchor()
        selection = cursor.hasSelection()
        fmt = QTextCharFormat()
        font = page_text_font(settings["family"], settings["fontsize"],
                              settings["bold"], settings["italic"], settings["underline"])
        font.setPixelSize(max(1, round(settings["fontsize"] * self.scale)))
        fmt.setFont(font)
        fmt.setForeground(self.toolbar.color)
        self.editor.blockSignals(True)
        try:
            whole = self.editor.textCursor()
            whole.select(QTextCursor.SelectionType.Document)
            whole.mergeCharFormat(fmt)
            current = self.editor.textCursor()
            if selection:
                current.setPosition(min(anchor, len(self.editor.toPlainText())))
                current.setPosition(min(position, len(self.editor.toPlainText())),
                                    QTextCursor.MoveMode.KeepAnchor)
            else:
                current.setPosition(min(position, len(self.editor.toPlainText())))
            self.editor.setTextCursor(current)
            self.editor.setCurrentCharFormat(fmt)
            alignments = (Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignHCenter,
                          Qt.AlignmentFlag.AlignRight)
            block = QTextBlockFormat()
            block.setAlignment(alignments[settings["align"]])
            blocks = self.editor.textCursor()
            blocks.select(QTextCursor.SelectionType.Document)
            blocks.mergeBlockFormat(block)
        finally:
            self.editor.blockSignals(False)
        self._draft_changed()

    def _draft_changed(self, *_args):
        has_text = bool(self.editor.toPlainText().strip())
        self.toolbar.set_editing(True, has_text)
        if self.toolbar.preview_button.isChecked():
            self._preview_timer.start()

    def _toggle_preview(self, enabled):
        self.editor.setVisible(not enabled)
        self.preview.setVisible(enabled)
        if enabled:
            self.preview_requested.emit()
        else:
            self.editor.setFocus()

    def set_preview(self, pixmap, error=""):
        self._preview = pixmap
        if not pixmap.isNull():
            self.preview.setPixmap(pixmap.scaled(self.preview.size(),
                                                 Qt.AspectRatioMode.IgnoreAspectRatio,
                                                 Qt.TransformationMode.SmoothTransformation))
        self.toolbar.commit_button.setEnabled(not error and bool(self.editor.toPlainText().strip()))

    def show_error(self, message):
        self._preview_timer.stop()
        self.toolbar.preview_button.setChecked(False)
        self.set_preview(self._preview, message)
        self.editor.setFocus()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.editor.setGeometry(self.rect())
        self.preview.setGeometry(self.rect())
        self.grip.setGeometry(self.width() - 16, self.height() - 16, 16, 16)
        self.grip.raise_()
        if self.toolbar.preview_button.isChecked():
            self._preview_timer.start()

    def dispose(self):
        self._preview_timer.stop()
        self.hide()
        self.deleteLater()
