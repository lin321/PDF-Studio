"""Crop selection refinement, page-range preview and transactional apply."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDoubleSpinBox, QFormLayout, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QSpinBox, QVBoxLayout,
)

from pdf_studio.core.document import parse_pages
from pdf_studio.ui.localization import describe_error
from pdf_studio.ui.page_replacement import PAGE_DIALOG_STYLE, set_page_preview


class CropPagesDialog(QDialog):
    def __init__(self, document, current_page, selected_rect, initial_pages=None, parent=None):
        super().__init__(parent)
        self.document = document
        self.current_page = max(0, min(int(current_page), document.page_count - 1))
        self.selected_rect = selected_rect
        width, height = document.page_size(self.current_page)
        rect = selected_rect
        margins = (
            max(0.0, rect.x0), max(0.0, rect.y0),
            max(0.0, width - rect.x1), max(0.0, height - rect.y1),
        )
        self.setWindowTitle("裁剪页面")
        self.setStyleSheet(PAGE_DIALOG_STYLE)
        self.resize(780, 610)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(10)
        title = QLabel("调整裁剪范围")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel("拖框后可精确调整四边裁剪量，并预览应用到页面后的实际结果。")
        hint.setObjectName("dialogHint")
        root.addWidget(hint)

        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(9)
        root.addLayout(form)
        self.scope_mode = QComboBox()
        self.scope_mode.addItems(["仅当前页", "全部页面", "自定义范围"])
        initial_pages = sorted(set(int(number) for number in (initial_pages or [self.current_page])))
        self.page_range = QLineEdit(self._format_pages(initial_pages))
        self.page_range.setPlaceholderText("例如：1-3,5")
        self.page_range.setEnabled(False)
        if len(initial_pages) > 1:
            self.scope_mode.setCurrentText("自定义范围")
        scope = QHBoxLayout()
        scope.setSpacing(8)
        scope.addWidget(self.scope_mode)
        scope.addWidget(QLabel("页码范围"))
        scope.addWidget(self.page_range, 1)
        form.addRow("应用页面：", scope)

        margin_row = QGridLayout()
        margin_row.setContentsMargins(0, 0, 0, 0)
        margin_row.setHorizontalSpacing(6)
        margin_row.setVerticalSpacing(0)
        self.left = self._margin_spin(margins[0])
        self.top = self._margin_spin(margins[1])
        self.right = self._margin_spin(margins[2])
        self.bottom = self._margin_spin(margins[3])
        for column, (label_text, field) in enumerate((
            ("左", self.left), ("上", self.top),
            ("右", self.right), ("下", self.bottom),
        )):
            label = QLabel(label_text)
            label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            label.setFixedWidth(16)
            field.setMinimumWidth(112)
            margin_row.addWidget(label, 0, column * 2)
            margin_row.addWidget(field, 0, column * 2 + 1)
            margin_row.setColumnStretch(column * 2 + 1, 1)
        form.addRow("裁剪边距：", margin_row)

        preview_row = QHBoxLayout()
        self.before_caption = QLabel("裁剪前")
        self.after_caption = QLabel("裁剪后")
        self.before_preview = QLabel()
        self.after_preview = QLabel()
        for caption, label in ((self.before_caption, self.before_preview),
                               (self.after_caption, self.after_preview)):
            column = QVBoxLayout()
            column.addWidget(caption)
            label.setObjectName("pagePreview")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setFixedSize(350, 270)
            column.addWidget(label)
            preview_row.addLayout(column)
        root.addLayout(preview_row)

        navigation = QHBoxLayout()
        navigation.addWidget(QLabel("预览第"))
        self.preview_page = QSpinBox()
        self.preview_page.setRange(1, document.page_count)
        self.preview_page.setValue(self.current_page + 1)
        navigation.addWidget(self.preview_page)
        navigation.addWidget(QLabel(f"/ {document.page_count} 页"))
        navigation.addStretch(1)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        navigation.addWidget(self.summary, 1)
        root.addLayout(navigation)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("取消")
        self.apply_button = QPushButton("应用裁剪")
        self.apply_button.setObjectName("primary")
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.apply_button)
        root.addLayout(buttons)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(100)
        self._preview_timer.timeout.connect(self._refresh_preview)
        self.scope_mode.currentTextChanged.connect(self._scope_changed)
        self.page_range.textChanged.connect(self._schedule_preview)
        for field in (self.left, self.top, self.right, self.bottom):
            field.valueChanged.connect(self._schedule_preview)
        self.preview_page.valueChanged.connect(self._schedule_preview)
        self.cancel_button.clicked.connect(self.reject)
        self.apply_button.clicked.connect(self._accept_valid)
        self._scope_changed(self.scope_mode.currentText())
        self._schedule_preview()

    @staticmethod
    def _margin_spin(points):
        field = QDoubleSpinBox()
        field.setRange(0, 1000)
        field.setDecimals(1)
        field.setSingleStep(1)
        field.setSuffix(" 毫米")
        field.setValue(points * 25.4 / 72)
        return field

    def _scope_changed(self, mode):
        self.page_range.setEnabled(mode == "自定义范围")
        self._schedule_preview()

    @staticmethod
    def _format_pages(pages):
        pages = sorted(set(int(page) + 1 for page in pages))
        if not pages:
            return ""
        pieces = []
        start = previous = pages[0]
        for page in pages[1:]:
            if page != previous + 1:
                pieces.append(str(start) if start == previous else f"{start}-{previous}")
                start = page
            previous = page
        pieces.append(str(start) if start == previous else f"{start}-{previous}")
        return ",".join(pieces)

    def specification(self):
        mode = self.scope_mode.currentText()
        if mode == "仅当前页":
            pages = [self.current_page]
        elif mode == "全部页面":
            pages = list(range(self.document.page_count))
        else:
            pages = parse_pages(self.page_range.text(), self.document.page_count)
        margins = [field.value() * 72 / 25.4
                   for field in (self.left, self.top, self.right, self.bottom)]
        for number in pages:
            self.document._crop_rect_from_margins(
                self.document._page(number), margins)
        return {"pages": pages, "margins": margins}

    def _schedule_preview(self, *_args):
        try:
            spec = self.specification()
            self.summary.setText(f"将裁剪 {len(spec['pages'])} 页，边距按当前页面尺寸换算")
            self.summary.setStyleSheet("color:#5f6b7a")
            self.apply_button.setEnabled(True)
        except ValueError as error:
            self.summary.setText(str(error))
            self.summary.setStyleSheet("color:#b42318")
            self.apply_button.setEnabled(False)
        if hasattr(self, "_preview_timer"):
            self._preview_timer.start()

    def _refresh_preview(self):
        number = self.preview_page.value() - 1
        try:
            page = self.document._page(number)
            self.before_caption.setText(f"裁剪前 · 第 {number + 1} 页")
            set_page_preview(self.before_preview, page)
            spec = self.specification()
            if number not in spec["pages"]:
                self.after_preview.setPixmap(QPixmap())
                self.after_preview.setText("此页不在裁剪范围")
                self.after_caption.setText(f"范围外 · 第 {number + 1} 页")
                return
            scale = min((self.after_preview.width() - 16) / page.rect.width,
                        (self.after_preview.height() - 16) / page.rect.height)
            pix = self.document.preview_crop_by_margins(number, spec["margins"], scale)
            image = QImage(pix.samples, pix.width, pix.height, pix.stride,
                           QImage.Format.Format_RGB888).copy()
            self.after_preview.setPixmap(QPixmap.fromImage(image))
            self.after_caption.setText(f"裁剪后 · 第 {number + 1} 页")
        except Exception as error:
            self.after_preview.setText(describe_error(error))

    def _accept_valid(self):
        try:
            self._accepted_spec = self.specification()
        except ValueError as error:
            self.summary.setText(str(error))
            return
        self.accept()

    def accepted_specification(self):
        return self._accepted_spec
