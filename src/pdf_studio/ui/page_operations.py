"""Focused page-operation dialogs modeled on WPS and PDFgear workflows."""

from pathlib import Path

import pymupdf as pdf

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QHeaderView, QInputDialog, QMessageBox,
    QTableWidget, QTableWidgetItem,
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QRadioButton,
    QListView, QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from pdf_studio.core.document import parse_pages
from pdf_studio.ui.localization import describe_error
from pdf_studio.ui.page_replacement import PAGE_DIALOG_STYLE, set_page_preview
from pdf_studio.ui.page_split import SplitPageDialog


class InsertBlankPagesDialog(QDialog):
    """Configure blank-page dimensions, count and insertion anchors together."""

    _SIZES_MM = {
        "默认页面大小": (209.0, 297.0),
        "A3": (297.0, 420.0),
        "A4": (210.0, 297.0),
        "A5": (148.0, 210.0),
        "B4": (250.0, 353.0),
        "B5": (176.0, 250.0),
        "美式信纸": (215.9, 279.4),
        "美式法律纸": (215.9, 355.6),
    }

    def __init__(self, page_count, current_page, current_size, parent=None):
        super().__init__(parent)
        self.setWindowTitle("插入空白页")
        self.resize(470, 440)
        self.page_count = max(0, int(page_count))
        self.current_page = max(0, min(int(current_page), max(0, self.page_count - 1)))
        self.current_size = tuple(float(value) for value in current_size)

        root = QVBoxLayout(self)
        form = QFormLayout()
        root.addLayout(form)

        self.paper_size = QComboBox()
        self.paper_size.addItems([
            "默认页面大小", "跟随当前页", "A3", "A4", "A5", "B4", "B5",
            "美式信纸", "美式法律纸", "自定义",
        ])
        self.paper_size.setCurrentText("默认页面大小")
        form.addRow("页面大小：", self.paper_size)

        self.width_mm = self._dimension_spin()
        self.height_mm = self._dimension_spin()
        self.paper_orientation = QComboBox()
        self.paper_orientation.addItems(["纵向", "横向"])
        dimensions = QWidget()
        dimensions_layout = QHBoxLayout(dimensions)
        dimensions_layout.setContentsMargins(0, 0, 0, 0)
        dimensions_layout.addWidget(QLabel("宽"))
        dimensions_layout.addWidget(self.width_mm)
        dimensions_layout.addWidget(QLabel("高"))
        dimensions_layout.addWidget(self.height_mm)
        dimensions_layout.addWidget(self.paper_orientation)
        form.addRow("纸张尺寸：", dimensions)

        self.count = QSpinBox()
        self.count.setRange(1, 100)
        self.count.setValue(1)
        self.count.setSuffix(" 页")
        form.addRow("插入数量：", self.count)

        self.at_beginning = QRadioButton("文档开头")
        self.at_end = QRadioButton("文档末尾")
        self.at_pages = QRadioButton("指定页面")
        self.at_beginning.setChecked(self.page_count == 0)
        self.at_pages.setChecked(self.page_count > 0)
        location_group = QWidget()
        location_layout = QVBoxLayout(location_group)
        location_layout.setContentsMargins(0, 0, 0, 0)
        location_layout.addWidget(self.at_beginning)
        location_layout.addWidget(self.at_end)
        page_row = QHBoxLayout()
        page_row.addWidget(self.at_pages)
        self.page_numbers = QLineEdit(str(self.current_page + 1))
        self.page_numbers.setPlaceholderText("例如：1,3-5")
        page_row.addWidget(self.page_numbers, 1)
        self.position = QComboBox()
        self.position.addItems(["之前", "之后"])
        self.position.setCurrentText("之后")
        page_row.addWidget(self.position)
        location_layout.addLayout(page_row)
        form.addRow("插入位置：", location_group)

        self.preview = QLabel()
        self.preview.setWordWrap(True)
        self.preview.setStyleSheet("color:#697487;padding:8px;background:#f6f8fb;border-radius:6px;")
        root.addWidget(self.preview)
        self.paper_size.currentTextChanged.connect(self._paper_changed)
        self.paper_orientation.currentIndexChanged.connect(self._orientation_changed)
        self.count.valueChanged.connect(self._refresh_preview)
        self.width_mm.valueChanged.connect(self._refresh_preview)
        self.height_mm.valueChanged.connect(self._refresh_preview)
        self.page_numbers.textChanged.connect(self._refresh_preview)
        for radio in (self.at_beginning, self.at_end, self.at_pages):
            radio.toggled.connect(self._refresh_preview)
        self.position.currentIndexChanged.connect(self._refresh_preview)
        self._paper_changed(self.paper_size.currentText())

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton("插入页面", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    @staticmethod
    def _dimension_spin():
        field = QDoubleSpinBox()
        field.setRange(10, 2000)
        field.setDecimals(1)
        field.setSingleStep(1)
        field.setSuffix(" 毫米")
        return field

    def _paper_changed(self, name):
        if name == "跟随当前页":
            width, height = (value * 25.4 / 72 for value in self.current_size)
        elif name == "自定义":
            width, height = self.width_mm.value(), self.height_mm.value()
        else:
            width, height = self._SIZES_MM[name]
        if self.paper_orientation.currentText() == "横向" and height > width:
            width, height = height, width
        elif self.paper_orientation.currentText() == "纵向" and width > height:
            width, height = height, width
        self.width_mm.blockSignals(True)
        self.height_mm.blockSignals(True)
        self.width_mm.setValue(width)
        self.height_mm.setValue(height)
        self.width_mm.blockSignals(False)
        self.height_mm.blockSignals(False)
        custom = name == "自定义"
        self.width_mm.setEnabled(custom)
        self.height_mm.setEnabled(custom)
        self._refresh_preview()

    def _orientation_changed(self, _index):
        width, height = self.width_mm.value(), self.height_mm.value()
        if self.paper_orientation.currentText() == "横向" and height > width:
            self.width_mm.setValue(height)
            self.height_mm.setValue(width)
        elif self.paper_orientation.currentText() == "纵向" and width > height:
            self.width_mm.setValue(height)
            self.height_mm.setValue(width)
        self._refresh_preview()

    def _refresh_preview(self, *_args):
        if self.at_beginning.isChecked():
            location = "文档开头"
        elif self.at_end.isChecked():
            location = "文档末尾"
        else:
            value = self.page_numbers.text().strip() or "?"
            relation = "之前" if self.position.currentText() == "之前" else "之后"
            location = f"第 {value} 页{relation}"
        self.preview.setText(
            f"将在{location}插入 {self.count.value()} 页，"
            f"每页 {self.width_mm.value():g} × {self.height_mm.value():g} 毫米。"
        )

    def _accept_if_valid(self):
        try:
            self.insertion_spec()
        except ValueError as error:
            self.preview.setText(str(error))
            return
        self.accept()

    def selected_pages(self):
        if not self.at_pages.isChecked():
            return []
        text = self.page_numbers.text().replace("，", ",").strip()
        pages = []
        for part in text.split(","):
            bounds = part.strip().split("-")
            if len(bounds) not in (1, 2) or any(not value.strip().isdigit() for value in bounds):
                raise ValueError("页码格式示例：1,3-5")
            start = int(bounds[0])
            end = int(bounds[-1])
            if start < 1 or end < start or end > self.page_count:
                raise ValueError(f"页码必须在 1 到 {self.page_count} 之间，且范围须递增")
            pages.extend(range(start - 1, end))
        return sorted(set(pages))

    def insertion_spec(self):
        if self.at_beginning.isChecked():
            anchors = [0]
            before = True
        elif self.at_end.isChecked():
            anchors = [self.page_count]
            before = True
        else:
            anchors = self.selected_pages()
            before = self.position.currentText() == "之前"
        if not anchors:
            raise ValueError("请选择插入位置")
        return {
            "anchors": anchors,
            "before": before,
            "count": self.count.value(),
            "width": self.width_mm.value() * 72 / 25.4,
            "height": self.height_mm.value() * 72 / 25.4,
        }


class CreatePdfDialog(QDialog):
    """Choose the page size for a new, editable PDF document."""

    _SIZES_MM = {
        "A3": (297.0, 420.0),
        "A4": (210.0, 297.0),
        "A5": (148.0, 210.0),
        "B4": (250.0, 353.0),
        "B5": (176.0, 250.0),
        "美式信纸": (215.9, 279.4),
        "美式法律纸": (215.9, 355.6),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("新建 PDF")
        self.setFixedWidth(430)
        self.setStyleSheet("""
            QDialog { background:#ffffff; }
            QLabel { color:#333b48; font-size:13px; }
            QComboBox, QDoubleSpinBox {
                min-height:32px; border:1px solid #d8dee8; border-radius:7px;
                padding:0 9px; background:#fff; color:#252b35; font-size:13px;
            }
            QComboBox:focus, QDoubleSpinBox:focus { border:1px solid #cf2d69; }
            QComboBox::drop-down {
                subcontrol-origin:padding; subcontrol-position:top right;
                width:28px; border:0; border-top-right-radius:7px;
                border-bottom-right-radius:7px; background:transparent;
            }
            QComboBox::drop-down:hover { background:#f3f5f8; }
            QComboBox QAbstractItemView {
                min-width:194px; max-height:270px; padding:5px;
                border:1px solid #d8dee8; border-radius:8px;
                background:#ffffff; color:#333b48; font-size:13px;
                outline:0; selection-background-color:#fbe8ef;
                selection-color:#c91654;
            }
            QComboBox QAbstractItemView::item {
                min-height:27px; padding:4px 10px; border-radius:5px;
            }
            QComboBox QAbstractItemView::item:hover { background:#f6f7f9; }
            QComboBox QAbstractItemView::item:selected {
                background:#fbe8ef; color:#c91654;
            }
            QPushButton {
                min-height:32px; padding:0 14px; border:1px solid #d8dee8;
                border-radius:7px; background:#fff; color:#333b48;
            }
            QPushButton#primary { background:#cf2d69; color:#fff; border-color:#cf2d69; }
        """)
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(14)
        title = QLabel("设置页面")
        title.setStyleSheet("font-size:17px;font-weight:700;color:#202733")
        root.addWidget(title)

        form = QFormLayout()
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(12)
        root.addLayout(form)
        self.paper_size = QComboBox()
        self.paper_size.setMinimumWidth(194)
        self.paper_size.setMaxVisibleItems(8)
        paper_view = QListView(self.paper_size)
        paper_view.setUniformItemSizes(True)
        paper_view.setSpacing(1)
        paper_view.setMinimumWidth(194)
        self.paper_size.setView(paper_view)
        self.paper_size.addItems([*self._SIZES_MM, "自定义"])
        self.paper_size.setCurrentText("A4")
        form.addRow("纸张大小", self.paper_size)
        self.orientation = QComboBox()
        self.orientation.addItems(["纵向", "横向"])
        form.addRow("方向", self.orientation)

        dimensions = QWidget()
        dimensions_layout = QHBoxLayout(dimensions)
        dimensions_layout.setContentsMargins(0, 0, 0, 0)
        dimensions_layout.setSpacing(8)
        self.width_mm = InsertBlankPagesDialog._dimension_spin()
        self.height_mm = InsertBlankPagesDialog._dimension_spin()
        dimensions_layout.addWidget(QLabel("宽"))
        dimensions_layout.addWidget(self.width_mm)
        dimensions_layout.addWidget(QLabel("高"))
        dimensions_layout.addWidget(self.height_mm)
        form.addRow("自定义尺寸", dimensions)

        self.preview = QLabel()
        self.preview.setObjectName("createPdfPreview")
        self.preview.setStyleSheet(
            "color:#697487;padding:10px;background:#f6f7f9;border-radius:7px")
        root.addWidget(self.preview)
        self.paper_size.currentTextChanged.connect(self._paper_changed)
        self.orientation.currentIndexChanged.connect(self._orientation_changed)
        self.width_mm.valueChanged.connect(self._refresh_preview)
        self.height_mm.valueChanged.connect(self._refresh_preview)
        self._paper_changed(self.paper_size.currentText())

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        create = buttons.addButton("创建 PDF", QDialogButtonBox.ButtonRole.AcceptRole)
        create.setObjectName("primary")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _paper_changed(self, name):
        if name != "自定义":
            width, height = self._SIZES_MM[name]
            if self.orientation.currentText() == "横向":
                width, height = max(width, height), min(width, height)
            else:
                width, height = min(width, height), max(width, height)
            self.width_mm.setValue(width)
            self.height_mm.setValue(height)
        custom = name == "自定义"
        self.width_mm.setEnabled(custom)
        self.height_mm.setEnabled(custom)
        self._refresh_preview()

    def _orientation_changed(self, _index):
        width, height = self.width_mm.value(), self.height_mm.value()
        if self.orientation.currentText() == "横向" and height > width:
            self.width_mm.setValue(height)
            self.height_mm.setValue(width)
        elif self.orientation.currentText() == "纵向" and width > height:
            self.width_mm.setValue(height)
            self.height_mm.setValue(width)
        self._refresh_preview()

    def _refresh_preview(self, *_args):
        self.preview.setText(
            f"每页 {self.width_mm.value():g} × {self.height_mm.value():g} 毫米"
            f"（{self.orientation.currentText()}）")

    def page_size_points(self):
        return (self.width_mm.value() * 72 / 25.4,
                self.height_mm.value() * 72 / 25.4)


class ExtractPagesDialog(QDialog):
    """Choose the source range and output behavior before selecting a target."""

    MODES = ("合并为一个 PDF", "每页单独保存", "按一级书签拆分")

    def __init__(self, page_count, initial_pages, bookmark_count=0,
                 can_remove_source=True, can_extract=True, parent=None):
        super().__init__(parent)
        self.setWindowTitle("提取页面")
        self.resize(520, 470)
        self.setStyleSheet("""
            QDialog { background:#ffffff; }
            QLabel#extractTitle { color:#202733; font-size:18px; font-weight:700; }
            QLabel#extractSubtitle { color:#758092; font-size:12px; }
            QLineEdit, QComboBox {
                min-height:32px; border:1px solid #d8dee8; border-radius:7px;
                padding:0 9px; background:#fff; color:#252b35; font-size:13px;
            }
            QLineEdit:focus, QComboBox:focus { border:1px solid #cf2d69; }
            QCheckBox { color:#333b48; spacing:8px; font-size:13px; }
            QPushButton {
                min-height:34px; padding:0 14px; border:1px solid #d8dee8;
                border-radius:7px; background:#fff; color:#323a47; font-size:13px;
            }
            QPushButton:hover { background:#f7f8fa; }
            QPushButton#extractPrimary {
                border:1px solid #cf2d69; background:#cf2d69; color:#fff;
                font-weight:600;
            }
            QPushButton#extractPrimary:hover { background:#b8235a; }
        """)
        self.page_count = int(page_count)
        self.bookmark_count = int(bookmark_count)
        self.can_remove_source = bool(can_remove_source)
        self.can_extract = bool(can_extract)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(12)
        title = QLabel("选择页面和导出方式")
        title.setObjectName("extractTitle")
        root.addWidget(title)
        subtitle = QLabel("导出的页面会另存为本地 PDF；源文档仅在勾选删除选项时修改。")
        subtitle.setObjectName("extractSubtitle")
        root.addWidget(subtitle)
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        root.addLayout(form)

        self.page_range = QLineEdit(self._format_pages(initial_pages))
        self.page_range.setPlaceholderText("例如：1,3-5")
        form.addRow("提取范围：", self.page_range)

        self.output_mode = QComboBox()
        self.output_mode.addItems(self.MODES)
        self.output_mode.model().item(2).setEnabled(bool(self.bookmark_count))
        form.addRow("输出方式：", self.output_mode)

        self.add_watermark = QCheckBox("为提取的页面添加水印")
        self.watermark_text = QLineEdit()
        self.watermark_text.setPlaceholderText("可先输入水印文字，也可在下一步选择本地图片")
        self.watermark_text.setEnabled(False)
        form.addRow(self.add_watermark)
        form.addRow("水印内容：", self.watermark_text)

        self.remove_source = QCheckBox("提取后从当前文档删除这些页面")
        self.remove_source.setEnabled(self.can_remove_source)
        form.addRow(self.remove_source)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setMinimumHeight(56)
        self.summary.setMaximumHeight(128)
        self.summary.setStyleSheet(
            "color:#5f6b7a;padding:10px 12px;background:#f4f6f9;border-radius:8px;"
        )
        root.addWidget(self.summary)

        self.page_range.textChanged.connect(self._refresh_summary)
        self.output_mode.currentIndexChanged.connect(self._refresh_summary)
        self.add_watermark.toggled.connect(self.watermark_text.setEnabled)
        self.add_watermark.toggled.connect(self._refresh_summary)
        self.watermark_text.textChanged.connect(self._refresh_summary)

        self.image_only = QCheckBox("输出为图片型 PDF（扁平化页面）")
        form.addRow(self.image_only)
        dpi_row = QHBoxLayout()
        self.image_dpi = QSpinBox()
        self.image_dpi.setRange(72, 300)
        self.image_dpi.setValue(150)
        self.image_dpi.setSuffix(" DPI")
        self.image_dpi.setEnabled(False)
        dpi_row.addWidget(self.image_dpi)
        dpi_row.addWidget(QLabel("分辨率越高，输出文件通常越大。"))
        dpi_row.addStretch(1)
        form.addRow("图像分辨率：", dpi_row)
        self.image_only.toggled.connect(self.image_dpi.setEnabled)
        self.image_only.toggled.connect(self._refresh_summary)
        self.image_dpi.valueChanged.connect(self._refresh_summary)
        self.remove_source.toggled.connect(self._refresh_summary)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        cancel = QPushButton("取消")
        self.continue_button = QPushButton("选择保存位置")
        self.continue_button.setObjectName("extractPrimary")
        cancel.clicked.connect(self.reject)
        self.continue_button.clicked.connect(self._accept_if_valid)
        button_row.addWidget(cancel)
        button_row.addWidget(self.continue_button)
        root.addLayout(button_row)
        self._refresh_summary()

    @staticmethod
    def _format_pages(numbers):
        pages = sorted(set(int(number) + 1 for number in numbers))
        if not pages:
            return ""
        ranges = []
        start = previous = pages[0]
        for page in pages[1:]:
            if page == previous + 1:
                previous = page
                continue
            ranges.append(str(start) if start == previous else f"{start}-{previous}")
            start = previous = page
        ranges.append(str(start) if start == previous else f"{start}-{previous}")
        return ",".join(ranges)

    def _parsed_pages(self):
        return parse_pages(self.page_range.text(), self.page_count)

    def _refresh_summary(self, *_args):
        if not self.can_extract:
            self.summary.setStyleSheet(
                "color:#b42318;padding:10px 12px;background:#fff1f0;border-radius:8px;"
            )
            self.summary.setText("此 PDF 的权限不允许提取页面。")
            self.continue_button.setEnabled(False)
            return
        try:
            pages = self._parsed_pages()
        except ValueError as error:
            self.summary.setStyleSheet(
                "color:#b42318;padding:10px 12px;background:#fff1f0;border-radius:8px;"
            )
            self.summary.setText(str(error))
            self.continue_button.setEnabled(False)
            return

        mode = self.output_mode.currentIndex()
        if mode == 0:
            destination = "生成 1 个 PDF 文件"
        elif mode == 1:
            destination = f"生成 {len(pages)} 个 PDF 文件，每页单独保存"
        else:
            output_count = min(len(pages), self.bookmark_count + 1)
            destination = f"按一级书签分组，最多生成 {output_count} 个 PDF 文件"

        notes = [f"共提取 {len(pages)} 页；{destination}。"]
        if self.add_watermark.isChecked():
            notes.append("下一步可选择文字或本地图片水印；水印只写入新生成的文件。")
        if self.image_only.isChecked():
            notes.append(
                f"页面将按 {self.image_dpi.value()} DPI 扁平化为图像；文字不可搜索或复制，"
                "链接、批注和表单不再能单独交互。"
                + ("水印会一起扁平化到页面图像。"
                   if self.add_watermark.isChecked() else "")
            )
        if self.remove_source.isChecked():
            if len(pages) >= self.page_count:
                self.summary.setStyleSheet(
                    "color:#b42318;padding:10px 12px;background:#fff1f0;border-radius:8px;"
                )
                self.summary.setText("至少要在当前文档中保留一页，无法提取后删除全部页面。")
                self.continue_button.setEnabled(False)
                return
            notes.append("生成成功后会从当前文档删除这些页面，可撤销。")
        elif not self.can_remove_source:
            notes.append("当前 PDF 权限不允许修改源文档。")

        self.summary.setStyleSheet(
            "color:#5f6b7a;padding:10px 12px;background:#f4f6f9;border-radius:8px;"
        )
        self.summary.setText("\n".join(notes))
        self.continue_button.setEnabled(True)

    def _accept_if_valid(self):
        try:
            self._parsed_pages()
        except ValueError as error:
            self.summary.setText(str(error))
            return
        if self.output_mode.currentIndex() == 2 and not self.bookmark_count:
            self.summary.setText("当前文档没有一级书签，请选择其他输出方式。")
            return
        if self.remove_source.isChecked() and len(self._parsed_pages()) >= self.page_count:
            self.summary.setText("至少要在当前文档中保留一页。")
            return
        self.accept()

    def specification(self):
        return {
            "pages": self._parsed_pages(),
            "mode": self.output_mode.currentIndex(),
            "watermark": self.watermark_text.text().strip()
            if self.add_watermark.isChecked() else "",
            "add_watermark": self.add_watermark.isChecked(),
            "image_only": self.image_only.isChecked(),
            "image_dpi": self.image_dpi.value(),
            "delete_source": self.remove_source.isChecked(),
        }


class SplitDocumentDialog(QDialog):
    """Configure equal-size or explicit-range splitting before choosing a folder."""

    def __init__(self, page_count, parent=None):
        super().__init__(parent)
        self.setWindowTitle("拆分文档")
        self.resize(500, 300)
        self.page_count = int(page_count)
        root = QVBoxLayout(self)
        title = QLabel("选择拆分方式")
        title.setStyleSheet("font-size:18px;font-weight:700;color:#202733")
        root.addWidget(title)
        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(12)
        root.addLayout(form)

        self.mode = QComboBox()
        self.mode.addItems(["每隔指定页数", "按范围拆分"])
        form.addRow("拆分方式：", self.mode)

        self.interval = QSpinBox()
        self.interval.setRange(1, max(1, self.page_count))
        self.interval.setValue(min(10, max(1, self.page_count)))
        self.interval.setSuffix(" 页")
        form.addRow("每份页数：", self.interval)

        self.ranges = QLineEdit()
        self.ranges.setPlaceholderText("例如：1-3,5,7-12")
        self.ranges.setEnabled(False)
        form.addRow("页码范围：", self.ranges)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setMinimumHeight(76)
        self.summary.setStyleSheet(
            "color:#5f6b7a;padding:10px 12px;background:#f4f6f9;border-radius:8px;"
        )
        root.addWidget(self.summary)

        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.interval.valueChanged.connect(self._refresh_summary)
        self.ranges.textChanged.connect(self._refresh_summary)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.continue_button = buttons.addButton(
            "选择保存位置", QDialogButtonBox.ButtonRole.AcceptRole
        )
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        buttons.accepted.connect(self._accept_if_valid)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self._refresh_summary()

    def _mode_changed(self, index):
        range_mode = index == 1
        self.interval.setEnabled(not range_mode)
        self.ranges.setEnabled(range_mode)
        self._refresh_summary()

    @staticmethod
    def _parse_ranges(text, page_count):
        if not text.strip():
            raise ValueError("请输入要拆分的页码范围，例如 1-3,5,7-12")
        groups = []
        used = set()
        for part in text.replace("，", ",").split(","):
            bounds = part.strip().split("-")
            if len(bounds) > 2 or any(not value.strip().isdigit() for value in bounds):
                raise ValueError("页码范围格式示例：1-3,5,7-12")
            start, end = int(bounds[0]), int(bounds[-1])
            if not 1 <= start <= end <= page_count:
                raise ValueError(f"页码必须在 1 到 {page_count} 之间，且范围须递增")
            numbers = list(range(start - 1, end))
            if used.intersection(numbers):
                raise ValueError("多个范围不能重复包含同一页")
            used.update(numbers)
            groups.append((start, end, numbers))
        return groups

    def _groups(self):
        if self.mode.currentIndex() == 0:
            size = self.interval.value()
            return [
                (start + 1, min(start + size, self.page_count),
                 list(range(start, min(start + size, self.page_count))))
                for start in range(0, self.page_count, size)
            ]
        return self._parse_ranges(self.ranges.text(), self.page_count)

    def _refresh_summary(self, *_args):
        try:
            groups = self._groups()
        except ValueError as error:
            self.summary.setStyleSheet(
                "color:#b42318;padding:10px 12px;background:#fff1f0;border-radius:8px;"
            )
            self.summary.setText(str(error))
            self.continue_button.setEnabled(False)
            return
        detail = "、".join(
            str(start) if start == end else f"{start}-{end}"
            for start, end, _numbers in groups[:4]
        )
        if len(groups) > 4:
            detail += f" 等 {len(groups)} 份"
        self.summary.setStyleSheet(
            "color:#5f6b7a;padding:10px 12px;background:#f4f6f9;border-radius:8px;"
        )
        self.summary.setText(f"将生成 {len(groups)} 个 PDF：{detail}。当前文档不会修改。")
        self.continue_button.setEnabled(bool(groups))

    def _accept_if_valid(self):
        try:
            self._groups()
        except ValueError as error:
            self.summary.setText(str(error))
            return
        self.accept()

    def specification(self):
        return {"groups": self._groups()}



class AddPagesDialog(QDialog):
    """Queue local PDFs, choose each page range and insertion point."""

    def __init__(self, current_page, document_page_count, merge_mode=False,
                 parent=None):
        super().__init__(parent)
        self.current_page = max(0, int(current_page))
        self.document_page_count = max(0, int(document_page_count))
        self.merge_mode = bool(merge_mode)
        self.setWindowTitle("合并文档" if self.merge_mode else "插入页面")
        self.resize(800, 560)
        self.setStyleSheet("""
            QDialog { background:#ffffff; }
            QLabel#addTitle { color:#202733; font-size:18px; font-weight:700; }
            QLabel#addSubtitle { color:#758092; font-size:12px; }
            QTableWidget { border:1px solid #dfe4eb; border-radius:8px; gridline-color:#edf0f4; }
            QHeaderView::section { background:#f6f7f9; color:#515b69; padding:9px; border:0; }
            QPushButton { min-height:32px; padding:0 11px; border:1px solid #d8dee8; border-radius:7px; background:#fff; color:#323a47; }
            QPushButton:hover { background:#f7f8fa; }
            QPushButton#addPrimary { border-color:#cf2d69; background:#cf2d69; color:#fff; font-weight:600; }
        """)

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(12)
        title = QLabel("选择要合并的本地 PDF")
        title.setObjectName("addTitle")
        root.addWidget(title)
        subtitle = QLabel("可调整文件顺序和每个来源文件的页码范围；确认后一次性插入。")
        subtitle.setObjectName("addSubtitle")
        root.addWidget(subtitle)

        toolbar = QHBoxLayout()
        self.add_button = QPushButton("添加文件…")
        self.remove_button = QPushButton("移除所选")
        self.clear_button = QPushButton("清空列表")
        self.up_button = QPushButton("上移")
        self.down_button = QPushButton("下移")
        for button in (self.add_button, self.remove_button, self.clear_button,
                       self.up_button, self.down_button):
            toolbar.addWidget(button)
        toolbar.addStretch(1)
        root.addLayout(toolbar)

        self.files = QTableWidget(0, 3)
        self.files.setHorizontalHeaderLabels(["文件名", "总页数", "页数范围"])
        self.files.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.files.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.files.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.SelectedClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
        )
        self.files.verticalHeader().setVisible(False)
        self.files.setAlternatingRowColors(True)
        header = self.files.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        root.addWidget(self.files, 1)

        position_label = QLabel("插入到")
        position_label.setStyleSheet("font-size:14px;font-weight:600;color:#303846")
        root.addWidget(position_label)
        position_row = QHBoxLayout()
        self.at_beginning = QRadioButton("文档开头")
        self.at_end = QRadioButton("文档末尾")
        self.before_current = QRadioButton(f"第 {self.current_page + 1} 页之前")
        self.after_current = QRadioButton(f"第 {self.current_page + 1} 页之后")
        for radio in (self.at_beginning, self.at_end, self.before_current, self.after_current):
            position_row.addWidget(radio)
        position_row.addStretch(1)
        root.addLayout(position_row)
        (self.at_end if self.merge_mode else self.after_current).setChecked(True)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setFixedHeight(54)
        self.summary.setStyleSheet(
            "color:#5f6b7a;padding:8px 11px;background:#f4f6f9;border-radius:8px;"
        )
        root.addWidget(self.summary)

        button_row = QHBoxLayout()
        button_row.addStretch(1)
        self.cancel_button = QPushButton("取消")
        self.continue_button = QPushButton("合并并插入" if self.merge_mode else "插入页面")
        self.continue_button.setObjectName("addPrimary")
        button_row.addWidget(self.cancel_button)
        button_row.addWidget(self.continue_button)
        root.addLayout(button_row)

        self.add_button.clicked.connect(self.add_files)
        self.remove_button.clicked.connect(self.remove_selected)
        self.clear_button.clicked.connect(self.clear_files)
        self.up_button.clicked.connect(lambda: self.move_selected(-1))
        self.down_button.clicked.connect(lambda: self.move_selected(1))
        self.files.itemSelectionChanged.connect(self._update_summary)
        self.files.itemChanged.connect(self._update_summary)
        for radio in (self.at_beginning, self.at_end, self.before_current, self.after_current):
            radio.toggled.connect(self._update_summary)
        self.cancel_button.clicked.connect(self.reject)
        self.continue_button.clicked.connect(self._accept_if_valid)
        self._update_summary()

    def add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self, "选择要添加的 PDF", str(Path.home()), "PDF 文件 (*.pdf)"
        )
        if not paths:
            return
        for path_text in paths:
            path = Path(path_text).expanduser().resolve()
            if any(Path(self.files.item(row, 0).data(Qt.ItemDataRole.UserRole)) == path
                   for row in range(self.files.rowCount())):
                continue
            try:
                with pdf.open(path) as source:
                    password = ""
                    if source.is_encrypted:
                        password, ok = QInputDialog.getText(
                            self, "PDF 密码", f"请输入“{path.name}”的打开密码：",
                            QLineEdit.EchoMode.Password,
                        )
                        if not ok:
                            continue
                        if not source.authenticate(password):
                            QMessageBox.warning(self, "密码错误", "无法使用该密码打开此 PDF。")
                            continue
                    if not source.is_pdf or not source.page_count:
                        raise ValueError("请选择包含页面的 PDF")
                    self._append_file(path, source.page_count, password)
            except Exception as error:
                QMessageBox.warning(self, "无法添加文件", describe_error(error))
        self._update_summary()

    def clear_files(self):
        self.files.blockSignals(True)
        self.files.selectionModel().blockSignals(True)
        try:
            self.files.clearContents()
            self.files.setRowCount(0)
        finally:
            self.files.blockSignals(False)
            self.files.selectionModel().blockSignals(False)
        self._update_summary()

    def _append_file(self, path, page_count, password=""):
        row = self.files.rowCount()
        self.files.blockSignals(True)
        self.files.selectionModel().blockSignals(True)
        try:
            self.files.insertRow(row)
            name = QTableWidgetItem(path.name)
            name.setData(Qt.ItemDataRole.UserRole, str(path))
            name.setData(Qt.ItemDataRole.UserRole + 1, password)
            name.setToolTip(str(path))
            name.setFlags(name.flags() & ~Qt.ItemFlag.ItemIsEditable)
            total = QTableWidgetItem(str(page_count))
            total.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            total.setFlags(total.flags() & ~Qt.ItemFlag.ItemIsEditable)
            page_range = QTableWidgetItem(f"1-{page_count}")
            page_range.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.files.setItem(row, 0, name)
            self.files.setItem(row, 1, total)
            self.files.setItem(row, 2, page_range)
            self.files.selectRow(row)
        finally:
            self.files.blockSignals(False)
            self.files.selectionModel().blockSignals(False)
        self._update_summary()

    def remove_selected(self):
        rows = sorted({index.row() for index in self.files.selectionModel().selectedRows()}, reverse=True)
        for row in rows:
            self.files.removeRow(row)
        self._update_summary()

    def move_selected(self, direction):
        rows = sorted({index.row() for index in self.files.selectionModel().selectedRows()})
        if len(rows) != 1:
            return
        source = rows[0]
        target = source + direction
        if not 0 <= target < self.files.rowCount():
            return
        self.files.blockSignals(True)
        try:
            values = []
            for column in range(self.files.columnCount()):
                source_item = self.files.takeItem(source, column)
                target_item = self.files.takeItem(target, column)
                values.append((source_item, target_item))
            for column, (source_item, target_item) in enumerate(values):
                self.files.setItem(source, column, target_item)
                self.files.setItem(target, column, source_item)
        finally:
            self.files.blockSignals(False)
        self.files.selectRow(target)
        self._update_summary()

    def _range_for_row(self, row):
        page_count_item = self.files.item(row, 1)
        range_item = self.files.item(row, 2)
        if page_count_item is None or range_item is None:
            raise ValueError("来源文件信息尚未载入完成")
        count = int(page_count_item.text())
        return parse_pages(range_item.text(), count)

    def _position(self):
        if self.at_beginning.isChecked():
            return 0
        if self.at_end.isChecked():
            return self.document_page_count
        if self.before_current.isChecked():
            return min(self.current_page, self.document_page_count)
        return min(self.current_page + 1, self.document_page_count)

    def _update_summary(self, *_args):
        if self.files.rowCount() == 0:
            self.summary.setText("请添加一个或多个 PDF 文件。")
            self.continue_button.setEnabled(False)
            return
        total = 0
        try:
            for row in range(self.files.rowCount()):
                total += len(self._range_for_row(row))
        except ValueError as error:
            self.summary.setStyleSheet(
                "color:#b42318;padding:8px 11px;background:#fff1f0;border-radius:8px;"
            )
            self.summary.setText(str(error))
            self.continue_button.setEnabled(False)
            return
        if self.at_beginning.isChecked():
            position = "文档开头"
        elif self.at_end.isChecked():
            position = "文档末尾"
        elif self.before_current.isChecked():
            position = f"第 {self.current_page + 1} 页之前"
        else:
            position = f"第 {self.current_page + 1} 页之后"
        self.summary.setStyleSheet(
            "color:#5f6b7a;padding:8px 11px;background:#f4f6f9;border-radius:8px;"
        )
        self.summary.setText(f"已添加 {self.files.rowCount()} 个文件，共 {total} 页；将插入到{position}。")
        self.continue_button.setEnabled(self.files.rowCount() > 0 and total > 0)

    def _accept_if_valid(self):
        try:
            self.specification()
        except ValueError as error:
            self.summary.setText(str(error))
            return
        self.accept()

    def specification(self):
        files = []
        for row in range(self.files.rowCount()):
            name = self.files.item(row, 0)
            files.append({
                "path": name.data(Qt.ItemDataRole.UserRole),
                "password": name.data(Qt.ItemDataRole.UserRole + 1) or "",
                "pages": self._range_for_row(row),
            })
        if not files:
            raise ValueError("请先添加至少一个 PDF 文件")
        return {"files": files, "before": self._position()}


class PageSizeDialog(QDialog):
    """Set page-box size and range with a rendered preview."""

    _SIZES_MM = {
        "A3": (297.0, 420.0),
        "A4": (210.0, 297.0),
        "A5": (148.0, 210.0),
        "B4": (250.0, 353.0),
        "B5": (176.0, 250.0),
        "美式信纸": (215.9, 279.4),
        "美式法律纸": (215.9, 355.6),
    }

    def __init__(self, document, current_page, parent=None):
        super().__init__(parent)
        self.document = document
        self.current_page = max(0, min(int(current_page), document.page_count - 1))
        self.setWindowTitle("页面大小")
        self.resize(900, 760)
        self.setMinimumSize(820, 680)
        self.setStyleSheet(PAGE_DIALOG_STYLE)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(11)
        title = QLabel("调整页面尺寸")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel("选择保持原尺寸裁切或留白，也可等比缩放完整适配纸张；页面内容保留矢量质量。")
        hint.setWordWrap(True)
        hint.setObjectName("dialogHint")
        root.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(16)
        root.addLayout(body, 1)
        settings_scroll = QScrollArea()
        settings_scroll.setWidgetResizable(True)
        settings_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        settings_scroll.viewport().setStyleSheet("background:transparent;")
        body.addWidget(settings_scroll, 3)
        settings_content = QWidget()
        settings_content.setStyleSheet("background:transparent;")
        settings_layout = QVBoxLayout(settings_content)
        settings_layout.setContentsMargins(0, 2, 4, 2)
        settings_layout.setSpacing(10)
        settings_scroll.setWidget(settings_content)

        settings_group = QGroupBox("纸张与内容")
        form = QFormLayout(settings_group)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(9)
        settings_layout.addWidget(settings_group)
        self.all_pages = QCheckBox("应用到全部页面")
        self.all_pages.setChecked(True)
        self.page_range = QLineEdit(f"1-{document.page_count}")
        self.page_range.setPlaceholderText("例如：1-3,5")
        self.page_range.setEnabled(False)
        scope_group = QGroupBox("应用范围")
        scope_group.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        scope_layout = QHBoxLayout(scope_group)
        scope_layout.addWidget(self.all_pages)
        scope_layout.addSpacing(12)
        scope_layout.addWidget(QLabel("指定页码："))
        scope_layout.addWidget(self.page_range, 1)

        self.paper = QComboBox()
        self.paper.addItems(["跟随当前页", *self._SIZES_MM.keys(), "自定义"])
        form.addRow("纸张尺寸：", self.paper)
        dimensions = QHBoxLayout()
        self.width_mm = self._dimension_spin()
        self.height_mm = self._dimension_spin()
        self.orientation = QComboBox()
        self.orientation.addItems(["纵向", "横向"])
        current = document._page(self.current_page)
        media_width, media_height = current.rect.width, current.rect.height
        self.orientation.setCurrentText("横向" if media_width > media_height else "纵向")
        dimensions.addWidget(QLabel("宽"))
        dimensions.addWidget(self.width_mm)
        dimensions.addWidget(QLabel("高"))
        dimensions.addWidget(self.height_mm)
        dimensions.addWidget(self.orientation)
        form.addRow("纸张方向：", dimensions)
        self.alignment = QComboBox()
        self.alignment.addItems(["居中对齐", "左下角对齐"])
        self.alignment.setToolTip("左下角使用 PDF 原始坐标方向；旋转页面的显示方向可能不同。")
        form.addRow("内容位置：", self.alignment)
        self.content_mode = QComboBox()
        self.content_mode.addItems([
            "保持原尺寸（裁切或留白）",
            "按比例缩放以完整适配",
        ])
        form.addRow("页面内容：", self.content_mode)
        self.content_hint = QLabel()
        self.content_hint.setWordWrap(True)
        self.content_hint.setObjectName("dialogHint")
        form.addRow("处理说明：", self.content_hint)
        settings_layout.addWidget(scope_group)
        settings_layout.addStretch(1)

        preview_group = QGroupBox("页面预览")
        preview_group.setMinimumWidth(330)
        preview_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        preview_layout = QVBoxLayout(preview_group)
        preview_row = QVBoxLayout()
        self.before_caption = QLabel("当前页面")
        self.after_caption = QLabel("调整预览")
        self.before_preview = QLabel()
        self.after_preview = QLabel()
        for caption, label in ((self.before_caption, self.before_preview),
                               (self.after_caption, self.after_preview)):
            column = QVBoxLayout()
            column.addWidget(caption)
            label.setObjectName("pagePreview")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumSize(300, 180)
            label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
            column.addWidget(label)
            preview_row.addLayout(column, 1)
        preview_layout.addLayout(preview_row, 1)

        navigation = QHBoxLayout()
        navigation.addWidget(QLabel("预览第"))
        self.preview_page = QSpinBox()
        self.preview_page.setRange(1, document.page_count)
        self.preview_page.setValue(self.current_page + 1)
        navigation.addWidget(self.preview_page)
        navigation.addWidget(QLabel(f"/ {document.page_count} 页"))
        navigation.addStretch(1)
        preview_layout.addLayout(navigation)
        body.addWidget(preview_group, 2)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setMinimumHeight(38)
        root.addWidget(self.summary)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        self.apply_button = QPushButton("应用到页面")
        self.apply_button.setObjectName("primary")
        self.apply_button.clicked.connect(self._accept_valid)
        buttons.addWidget(cancel)
        buttons.addWidget(self.apply_button)
        root.addLayout(buttons)

        self.all_pages.toggled.connect(self.page_range.setDisabled)
        self.all_pages.toggled.connect(self._refresh_summary)
        self.page_range.textChanged.connect(self._refresh_summary)
        self.paper.currentTextChanged.connect(self._paper_changed)
        self.orientation.currentIndexChanged.connect(self._orientation_changed)
        self.width_mm.valueChanged.connect(self._refresh_summary)
        self.height_mm.valueChanged.connect(self._refresh_summary)
        self.alignment.currentIndexChanged.connect(self._refresh_summary)
        self.content_mode.currentIndexChanged.connect(self._refresh_summary)
        self.preview_page.valueChanged.connect(self._schedule_preview)
        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(100)
        self._preview_timer.timeout.connect(self._refresh_preview)
        self._paper_changed(self.paper.currentText())

    @staticmethod
    def _dimension_spin():
        field = QDoubleSpinBox()
        field.setRange(10, 2000)
        field.setDecimals(1)
        field.setSingleStep(1)
        field.setSuffix(" 毫米")
        return field

    def _paper_changed(self, name):
        if name == "跟随当前页":
            page = self.document._page(self.current_page)
            width, height = page.rect.width, page.rect.height
            width, height = width * 25.4 / 72, height * 25.4 / 72
        elif name == "自定义":
            width, height = self.width_mm.value(), self.height_mm.value()
        else:
            width, height = self._SIZES_MM[name]
        if self.orientation.currentText() == "横向" and height > width:
            width, height = height, width
        elif self.orientation.currentText() == "纵向" and width > height:
            width, height = height, width
        self.width_mm.blockSignals(True)
        self.height_mm.blockSignals(True)
        self.width_mm.setValue(width)
        self.height_mm.setValue(height)
        self.width_mm.blockSignals(False)
        self.height_mm.blockSignals(False)
        self.width_mm.setEnabled(name == "自定义")
        self.height_mm.setEnabled(name == "自定义")
        self._refresh_summary()

    def _orientation_changed(self, _index):
        width, height = self.width_mm.value(), self.height_mm.value()
        if self.orientation.currentText() == "横向" and height > width:
            self.width_mm.setValue(height)
            self.height_mm.setValue(width)
        elif self.orientation.currentText() == "纵向" and width > height:
            self.width_mm.setValue(height)
            self.height_mm.setValue(width)
        self._refresh_summary()

    def selected_pages(self):
        if self.all_pages.isChecked():
            return list(range(self.document.page_count))
        return parse_pages(self.page_range.text(), self.document.page_count)

    def specification(self):
        return {
            "pages": self.selected_pages(),
            "width": self.width_mm.value() * 72 / 25.4,
            "height": self.height_mm.value() * 72 / 25.4,
            "alignment": "center" if self.alignment.currentIndex() == 0 else "lower_left",
            "content_mode": "fit" if self.content_mode.currentIndex() == 1 else "crop",
        }

    def _refresh_summary(self, *_args):
        try:
            spec = self.specification()
        except ValueError as error:
            self.summary.setText(str(error))
            self.summary.setStyleSheet("color:#b42318")
            self.apply_button.setEnabled(False)
            self._schedule_preview()
            return
        if spec.get("content_mode", "crop") == "fit":
            self.summary.setText(
                f"将调整 {len(spec['pages'])} 页为 {self.width_mm.value():g} × "
                f"{self.height_mm.value():g} 毫米；矢量内容与交互对象按同一比例适配，"
                "空白区域按所选位置对齐。")
            self.content_hint.setText(
                "完整保留当前可见内容并等比缩放；链接、批注、表单和书签位置同步调整。"
                "特殊页面单位、跨原裁剪边界的交互对象、动态 XFA 表单和动态媒体暂不支持适配。")
        else:
            self.summary.setText(
                f"将调整 {len(spec['pages'])} 页为 {self.width_mm.value():g} × "
                f"{self.height_mm.value():g} 毫米；内容保持原尺寸，边界外内容会被裁切。")
            self.content_hint.setText(
                "较小的纸张会裁切超出部分，较大的纸张会增加留白；交互对象保留原页面坐标。")
        self.summary.setStyleSheet("color:#5f6b7a")
        self.apply_button.setEnabled(bool(spec["pages"]))
        self._schedule_preview()

    def _schedule_preview(self, *_args):
        if hasattr(self, "_preview_timer"):
            self._preview_timer.start()

    def _refresh_preview(self):
        number = self.preview_page.value() - 1
        try:
            page = self.document._page(number)
            self.before_caption.setText(f"当前页面 · 第 {number + 1} 页")
            set_page_preview(self.before_preview, page)
            spec = self.specification()
            if number not in spec["pages"]:
                self.after_caption.setText(f"第 {number + 1} 页不在应用范围，保持原样")
                set_page_preview(self.after_preview, page)
                return
            if (spec.get("content_mode") == "fit" and
                    self.document._document.xref_get_key(
                        self.document._document.pdf_catalog(), "AcroForm/XFA")[0] != "null"):
                raise ValueError("动态 XFA 表单暂不支持按比例适配，请使用原尺寸裁切或留白")
            with pdf.open() as scratch:
                scratch.insert_pdf(self.document._document, from_page=number,
                                   to_page=number, links=False, annots=True,
                                   widgets=True)
                from pdf_studio.core.page_resize import resize_pages
                resized = resize_pages(
                    scratch.tobytes(), "", [0], spec["width"], spec["height"],
                    spec["alignment"], spec.get("content_mode", "crop"))
                with pdf.open(stream=resized, filetype="pdf") as preview_document:
                    self.after_caption.setText(f"调整预览 · 第 {number + 1} 页")
                    set_page_preview(self.after_preview, preview_document[0])
        except Exception as error:
            self.after_preview.setText(describe_error(error))

    def _accept_valid(self):
        try:
            self.specification()
        except ValueError as error:
            self.summary.setText(str(error))
            return
        self.accept()
