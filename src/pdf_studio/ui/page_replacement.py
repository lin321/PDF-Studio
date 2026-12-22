"""Whole-page replacement with explicit mapping and side-by-side previews."""
from pathlib import Path

import pymupdf as pdf
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog, QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QPushButton, QSpinBox, QVBoxLayout,
)

from pdf_studio.core.document import parse_pages
from pdf_studio.ui.localization import describe_error


from pdf_studio.ui.dialog_controls import DIALOG_CONTROL_STYLE

PAGE_DIALOG_STYLE = """
    QDialog { background:#ffffff; }
    QLabel#dialogTitle { color:#202733; font-size:18px; font-weight:700; }
    QLabel#dialogHint { color:#758092; font-size:12px; }
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox {
        min-height:30px; border:1px solid #d8dee8; border-radius:6px;
        padding:0 8px; background:#fff; color:#252b35;
    }
    QLineEdit:focus { border-color:#cf2d69; }
    QPushButton { min-height:32px; padding:0 14px; border:1px solid #d8dee8;
        border-radius:6px; background:#fff; color:#323a47; }
    QPushButton#primary { border-color:#cf2d69; background:#cf2d69; color:#fff; }
    QPushButton#primary:disabled { border-color:#e5e7eb; background:#f1f3f5; color:#9aa1ac; }
    QLabel#pagePreview { background:#edf0f4; border:1px solid #e2e6ed; border-radius:7px; }
""" + DIALOG_CONTROL_STYLE


def set_page_preview(label, page):
    """Render just the requested page, bounded to the thumbnail's size."""
    scale = min(2.0, (label.width() - 16) / page.rect.width,
                (label.height() - 16) / page.rect.height)
    pix = page.get_pixmap(matrix=pdf.Matrix(scale, scale), alpha=False)
    image = QImage(pix.samples, pix.width, pix.height, pix.stride,
                   QImage.Format.Format_RGB888).copy()
    label.setPixmap(QPixmap.fromImage(image))


class ReplacePagesDialog(QDialog):
    def __init__(self, document, initial_pages, parent=None):
        super().__init__(parent)
        self.document = document
        self.source_document = None
        self.source_path = None
        self.source_password = ""
        self.setWindowTitle("替换页面")
        self.setStyleSheet(PAGE_DIALOG_STYLE)
        self.resize(700, 610)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)
        title = QLabel("核对页面后再替换")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel("按输入顺序一一对应；目标页的正文、图片、批注和表单将整体替换。")
        hint.setObjectName("dialogHint")
        root.addWidget(hint)
        form = QFormLayout()
        self.target_range = QLineEdit(",".join(str(number + 1) for number in initial_pages))
        self.target_range.setPlaceholderText("例如：2-3,5")
        form.addRow("当前文档页码：", self.target_range)
        source_row = QHBoxLayout()
        self.source_name = QLineEdit()
        self.source_name.setReadOnly(True)
        self.source_name.setPlaceholderText("选择一个本地 PDF 文件")
        choose = QPushButton("选择文件…")
        choose.clicked.connect(self.choose_source)
        source_row.addWidget(self.source_name, 1)
        source_row.addWidget(choose)
        form.addRow("来源文件：", source_row)
        self.source_range = QLineEdit()
        self.source_range.setPlaceholderText("先选择来源文件")
        self.source_range.setEnabled(False)
        form.addRow("来源页码：", self.source_range)
        root.addLayout(form)
        previews = QHBoxLayout()
        self.before_caption = QLabel("当前页面")
        self.after_caption = QLabel("替换后页面")
        self.before_preview = QLabel("等待选择页面")
        self.after_preview = QLabel("请选择来源文件")
        for caption, label in ((self.before_caption, self.before_preview),
                               (self.after_caption, self.after_preview)):
            column = QVBoxLayout()
            column.addWidget(caption)
            label.setObjectName("pagePreview")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setFixedSize(310, 280)
            column.addWidget(label)
            previews.addLayout(column)
        root.addLayout(previews)
        navigation = QHBoxLayout()
        navigation.addWidget(QLabel("核对第"))
        self.pair = QSpinBox()
        self.pair.setRange(1, 1)
        self.pair.setSuffix(" 组")
        self.pair_count = QLabel("/ 0 组")
        navigation.addWidget(self.pair)
        navigation.addWidget(self.pair_count)
        navigation.addStretch(1)
        root.addLayout(navigation)
        self.summary = QLabel("请选择来源文件，替换前不会修改当前文档。")
        self.summary.setWordWrap(True)
        self.summary.setMinimumHeight(44)
        root.addWidget(self.summary)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        self.apply_button = QPushButton("替换页面")
        self.apply_button.setObjectName("primary")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self._accept_valid)
        buttons.addWidget(cancel)
        buttons.addWidget(self.apply_button)
        root.addLayout(buttons)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self._refresh_preview)
        self.target_range.textChanged.connect(self._validate)
        self.source_range.textChanged.connect(self._validate)
        self.pair.valueChanged.connect(self._schedule_preview)
        self._validate()
        self.finished.connect(self._release_source)

    def choose_source(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择替换页面的来源 PDF", str(Path.home()), "PDF 文件 (*.pdf)"
        )
        if not path:
            return
        password = ""
        try:
            with pdf.open(path) as incoming:
                if incoming.is_encrypted:
                    password, accepted = QInputDialog.getText(
                        self, "来源 PDF 密码", "请输入来源文件的打开密码：",
                        QLineEdit.EchoMode.Password,
                    )
                    if not accepted:
                        return
            self.load_source(path, password)
        except Exception as error:
            QMessageBox.warning(self, "无法读取来源文件", describe_error(error))

    def load_source(self, path, password=""):
        incoming = pdf.open(str(path))
        try:
            if incoming.is_encrypted and not incoming.authenticate(password):
                raise ValueError("来源 PDF 的打开密码不正确")
            if not incoming.is_pdf or not incoming.page_count:
                raise ValueError("请选择包含页面的 PDF")
            if not incoming.permissions & pdf.PDF_PERM_COPY:
                raise PermissionError("来源 PDF 的权限不允许复制页面")
        except Exception:
            incoming.close()
            raise
        self._release_source()
        self.source_document = incoming
        self.source_path = str(Path(path).resolve())
        self.source_password = password
        self.source_name.setText(Path(path).name)
        self.source_name.setToolTip(self.source_path)
        self.source_range.setEnabled(True)
        try:
            count = len(parse_pages(self.target_range.text(), self.document.page_count))
        except ValueError:
            count = 1
        count = min(count, incoming.page_count)
        self.source_range.setText("1" if count == 1 else f"1-{count}")
        self._validate()

    def specification(self):
        if self.source_document is None:
            raise ValueError("请先选择来源 PDF")
        targets = parse_pages(self.target_range.text(), self.document.page_count)
        sources = parse_pages(self.source_range.text(), self.source_document.page_count)
        if len(targets) != len(sources):
            raise ValueError(f"当前选择 {len(targets)} 个目标页、{len(sources)} 个来源页，页数必须一致")
        return {"targets": targets, "sources": sources,
                "path": self.source_path, "password": self.source_password}

    def _validate(self, *_args):
        try:
            spec = self.specification()
        except ValueError as error:
            self.summary.setText(str(error))
            self.summary.setStyleSheet("color:#b42318")
            self.apply_button.setEnabled(False)
            self._schedule_preview()
            return
        self.pair.setMaximum(len(spec["targets"]))
        self.pair_count.setText(f"/ {len(spec['targets'])} 组")
        self.summary.setText(f"共替换 {len(spec['targets'])} 页；文档总页数不变，可一次撤销。")
        self.summary.setStyleSheet("color:#5f6b7a")
        self.apply_button.setEnabled(True)
        self._schedule_preview()

    def _schedule_preview(self, *_args):
        self._preview_timer.start()

    def _refresh_preview(self):
        self.before_preview.clear()
        self.after_preview.clear()
        index = self.pair.value() - 1
        try:
            targets = parse_pages(self.target_range.text(), self.document.page_count)
            number = targets[min(index, len(targets) - 1)]
            self.before_caption.setText(f"当前文档 · 第 {number + 1} 页")
            set_page_preview(self.before_preview, self.document._page(number))
            if self.source_document is None:
                self.after_preview.setText("请选择来源文件")
                return
            sources = parse_pages(self.source_range.text(), self.source_document.page_count)
            if index >= len(sources):
                self.after_preview.setText("来源页码数量不足")
                return
            number = sources[index]
            self.after_caption.setText(f"来源文件 · 第 {number + 1} 页")
            set_page_preview(self.after_preview, self.source_document[number])
        except Exception as error:
            self.after_preview.setText(describe_error(error))

    def _accept_valid(self):
        try:
            spec = self.specification()
        except ValueError as error:
            self.summary.setText(str(error))
            return
        self._accepted_spec = spec
        self.accept()

    def accepted_specification(self):
        return self._accepted_spec

    def _release_source(self, *_args):
        self._preview_timer.stop()
        if self.source_document is not None:
            self.source_document.close()
            self.source_document = None
