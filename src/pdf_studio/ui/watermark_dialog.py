"""Manageable local text/image watermarks with a rendered page preview."""
from pathlib import Path
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
    QGroupBox, QLabel, QLineEdit, QPushButton, QScrollArea, QSizePolicy, QSlider,
    QSpinBox, QVBoxLayout, QWidget,
)

from pdf_studio.core.document import parse_pages
from pdf_studio.ui.localization import describe_error
from pdf_studio.ui.page_replacement import PAGE_DIALOG_STYLE, set_page_preview


class WatermarkDialog(QDialog):
    def __init__(self, document, current_page=0, parent=None, *,
                 export_pages=None, initial_spec=None):
        super().__init__(parent)
        self.document = document
        self._export_pages = (list(export_pages) if export_pages is not None else None)
        self.current_page = max(0, min(int(current_page), document.page_count - 1))
        self._watermarks = ({} if self._export_pages is not None else
                            {item["id"]: item for item in document.watermark_list()})
        self._color = QColor("#6b7280")
        self._saved_image_data = ""
        self.setWindowTitle("提取页面的水印" if self._export_pages is not None else "水印")
        self.setStyleSheet(PAGE_DIALOG_STYLE + """
            QSlider::groove:horizontal { height:5px; background:#e6e9ef; border-radius:2px; }
            QSlider::handle:horizontal { width:14px; margin:-5px 0; background:#cf2d69; border-radius:7px; }
            QGroupBox { padding:8px 10px 6px; }
            QPushButton#colorButton { min-width:82px; }
        """)
        self.resize(1000, 800)
        self.setMinimumSize(900, 650)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)
        title = QLabel("设置导出水印" if self._export_pages is not None else "添加或管理水印")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel("水印仅添加到本次提取的全部页面；设置和预览不会修改源文档。"
                      if self._export_pages is not None else
                      "选择文字或本地图片，可更新、删除、撤销和重做；预览不会修改原文档。")
        hint.setObjectName("dialogHint")
        root.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(16)
        root.addLayout(body, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.viewport().setStyleSheet("background:transparent;")
        body.addWidget(scroll, 3)
        content = QWidget()
        content.setStyleSheet("background:transparent;")
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 2, 4, 2)
        content_layout.setSpacing(8)
        scroll.setWidget(content)

        content_group = QGroupBox("水印内容")
        form = QFormLayout(content_group)
        self._content_form = form
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setHorizontalSpacing(16)
        form.setVerticalSpacing(7)
        self.saved = QComboBox()
        self.saved.setMinimumWidth(260)
        self.saved.addItem("新增水印", "")
        for item in self._watermarks.values():
            pages = item["pages"]
            page_filter = item["spec"].get("page_filter", "全部页面")
            if page_filter in ("仅奇数页", "仅偶数页"):
                page_label = page_filter
            else:
                page_label = "全部页面" if item["spec"].get("all_pages") else f"{len(pages)} 页"
            self.saved.addItem(f"{item['label']} · {page_label}", item["id"])
        form.addRow("已保存水印：", self.saved)

        self.label = QLineEdit()
        self.label.setPlaceholderText("例如：内部资料")
        form.addRow("名称：", self.label)
        self.source_type = QComboBox()
        self.source_type.addItem("文字水印", "text")
        self.source_type.addItem("图片水印", "image")
        self.source_type.setMinimumWidth(220)
        self.source_type.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContentsOnFirstShow)
        self.source_type.view().setMinimumWidth(240)
        form.addRow("来源：", self.source_type)
        self.text = QLineEdit()
        self.text.setPlaceholderText("输入要显示在页面上的文字")
        form.addRow("水印文字：", self.text)
        image_row = QHBoxLayout()
        self.image_source_row = QWidget()
        self.image_source_row.setLayout(image_row)
        self.image_path = QLineEdit()
        self.image_path.setReadOnly(True)
        self.image_path.setPlaceholderText("选择本地 PNG、JPG、BMP 或 TIF 图片")
        image_row.addWidget(self.image_path, 1)
        self.choose_image = QPushButton("选择图片…")
        self.choose_image.clicked.connect(self._choose_image)
        image_row.addWidget(self.choose_image)
        self.image_scale = QSpinBox()
        self.image_scale.setRange(5, 90)
        self.image_scale.setValue(45)
        self.image_scale.setSuffix("% 页宽")
        form.addRow("水印图片：", self.image_source_row)
        form.addRow("图片大小：", self.image_scale)
        content_layout.addWidget(content_group)

        style_group = QGroupBox("文字样式")
        style_form = QFormLayout(style_group)
        style_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        style_form.setHorizontalSpacing(16)
        style_form.setVerticalSpacing(7)
        style_row = QHBoxLayout()
        self.font = QComboBox()
        self.font.addItems(["黑体", "宋体"])
        self.font.setMinimumWidth(150)
        style_row.addWidget(self.font)
        self.fontsize = QSpinBox()
        self.fontsize.setRange(8, 144)
        self.fontsize.setValue(36)
        self.fontsize.setSuffix(" 磅")
        style_row.addWidget(QLabel("字号"))
        style_row.addWidget(self.fontsize)
        style_row.addStretch(1)
        style_form.addRow("字体：", style_row)
        self.color_button = QPushButton("文字颜色")
        self.color_button.setObjectName("colorButton")
        self.color_button.setStyleSheet("background:#6b7280;color:#fff")
        self.color_button.clicked.connect(self.choose_color)
        style_form.addRow("颜色：", self.color_button)
        opacity_row = QHBoxLayout()
        self.opacity = QSlider(Qt.Orientation.Horizontal)
        self.opacity.setRange(5, 100)
        self.opacity.setValue(25)
        opacity_row.addWidget(self.opacity, 1)
        self.opacity_value = QLabel("25%")
        self.opacity_value.setMinimumWidth(42)
        self.opacity_value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.opacity.valueChanged.connect(lambda value: self.opacity_value.setText(f"{value}%"))
        opacity_row.addWidget(self.opacity_value)
        style_form.addRow("不透明度：", opacity_row)
        content_layout.addWidget(style_group)

        placement_group = QGroupBox("位置与层级")
        placement_form = QFormLayout(placement_group)
        placement_form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        placement_form.setHorizontalSpacing(16)
        placement_form.setVerticalSpacing(7)
        self.angle = QSpinBox()
        self.angle.setRange(-90, 90)
        self.angle.setValue(-30)
        self.angle.setSuffix("°")
        placement_form.addRow("旋转角度：", self.angle)
        self.placement = QComboBox()
        self.placement.addItems(["居中", "上方", "下方"])
        self.placement.setMinimumWidth(160)
        placement_form.addRow("页面位置：", self.placement)
        self.layer = QComboBox()
        self.layer.addItem("页面内容上方", True)
        self.layer.addItem("页面内容下方", False)
        self.layer.setMinimumWidth(200)
        placement_form.addRow("水印层级：", self.layer)
        content_layout.addWidget(placement_group)

        scope_group = QGroupBox("应用范围")
        scope = QVBoxLayout(scope_group)
        scope.setSpacing(8)
        self.all_pages = QCheckBox("应用到全部页面")
        self.all_pages.setChecked(True)
        scope.addWidget(self.all_pages)
        scope_row = QHBoxLayout()
        scope_row.addWidget(QLabel("指定页码"))
        self.page_range = QLineEdit(f"1-{document.page_count}")
        self.page_range.setPlaceholderText("例如：1-3,5")
        self.page_range.setEnabled(False)
        scope_row.addWidget(self.page_range, 1)
        self.page_filter = QComboBox()
        self.page_filter.addItems(["全部页面", "仅奇数页", "仅偶数页"])
        self.page_filter.setMinimumWidth(150)
        scope_row.addWidget(self.page_filter)
        scope.addLayout(scope_row)
        content_layout.addWidget(scope_group)
        if self._export_pages is not None:
            form.setRowVisible(self.saved, False)
            form.setRowVisible(self.label, False)
            scope_group.setVisible(False)

        preview_group = QGroupBox("页面预览")
        preview_group.setMinimumWidth(340)
        preview_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        preview_layout = QVBoxLayout(preview_group)
        preview_row = QVBoxLayout()
        self.before_caption = QLabel("当前页面")
        self.after_caption = QLabel("水印预览")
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
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        navigation.addWidget(self.summary, 1)
        preview_layout.addLayout(navigation)
        placement_note = QLabel("下层水印会被页面中不透明的背景或图片遮住；文字保持可搜索。")
        placement_note.setObjectName("dialogHint")
        placement_note.setWordWrap(True)
        preview_layout.addWidget(placement_note)
        body.addWidget(preview_group, 2)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.delete_button = QPushButton("删除选中水印")
        self.cancel_button = QPushButton("取消")
        self.apply_button = QPushButton("使用此水印" if self._export_pages is not None else "添加水印")
        self.apply_button.setObjectName("primary")
        buttons.addWidget(self.delete_button)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.apply_button)
        root.addLayout(buttons)
        self.delete_button.setVisible(self._export_pages is None)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self._refresh_preview)
        self.saved.currentIndexChanged.connect(self._load_saved)
        self.all_pages.toggled.connect(self.page_range.setDisabled)
        for widget, signal in (
            (self.text, self.text.textChanged),
            (self.label, self.label.textChanged),
            (self.font, self.font.currentTextChanged),
            (self.fontsize, self.fontsize.valueChanged),
            (self.opacity, self.opacity.valueChanged),
            (self.angle, self.angle.valueChanged),
            (self.placement, self.placement.currentTextChanged),
            (self.page_range, self.page_range.textChanged),
            (self.page_filter, self.page_filter.currentTextChanged),
            (self.all_pages, self.all_pages.toggled),
            (self.preview_page, self.preview_page.valueChanged),
            (self.source_type, self.source_type.currentIndexChanged),
            (self.layer, self.layer.currentIndexChanged),
            (self.image_scale, self.image_scale.valueChanged),
            (self.image_path, self.image_path.textChanged),
        ):
            signal.connect(self._schedule_preview)
        self.source_type.currentIndexChanged.connect(self._refresh_source_controls)
        self.cancel_button.clicked.connect(self.reject)
        self.apply_button.clicked.connect(self._accept_valid)
        self.delete_button.clicked.connect(self._delete_selected)
        if initial_spec:
            self._load_specification(initial_spec)
        self._refresh_buttons()
        self._refresh_source_controls()
        self._schedule_preview()

    def _choose_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择水印图片", str(Path.home()),
            "图片 (*.png *.jpg *.jpeg *.bmp *.tif *.tiff)")
        if path:
            self._saved_image_data = ""
            self.image_path.setText(path)

    def _refresh_source_controls(self, *_args):
        is_image = self.source_type.currentData() == "image"
        self.text.setEnabled(not is_image)
        self._content_form.setRowVisible(self.text, not is_image)
        self._content_form.setRowVisible(self.image_source_row, is_image)
        self._content_form.setRowVisible(self.image_scale, is_image)
        for widget in (self.font, self.fontsize, self.color_button):
            widget.setEnabled(not is_image)
        for widget in (self.image_path, self.choose_image, self.image_scale):
            widget.setEnabled(is_image)

    def choose_color(self):
        color = QColorDialog.getColor(self._color, self, "选择水印文字颜色")
        if color.isValid():
            self._color = color
            self.color_button.setStyleSheet(
                f"background:{color.name()}; color:{'#fff' if color.lightness() < 128 else '#202733'}"
            )
            self._schedule_preview()

    def _load_saved(self, _index):
        watermark_id = self.saved.currentData()
        self.delete_button.setEnabled(bool(watermark_id))
        self.apply_button.setText("更新水印" if watermark_id else "添加水印")
        if watermark_id:
            item = self._watermarks[watermark_id]
            self._load_specification(dict(item["spec"], label=item["label"],
                                          text=item["text"], pages=item["pages"]))
        else:
            self.label.clear()
            self.text.clear()
            self.source_type.setCurrentIndex(0)
            self.layer.setCurrentIndex(0)
            self._saved_image_data = ""
            self.image_path.clear()
            self.image_scale.setValue(45)
            self.font.setCurrentText("黑体")
            self.fontsize.setValue(36)
            self._color = QColor("#6b7280")
            self.color_button.setStyleSheet(f"background:{self._color.name()}")
            self.opacity.setValue(25)
            self.angle.setValue(-30)
            self.placement.setCurrentText("居中")
            self.all_pages.setChecked(True)
            self.page_range.setText(f"1-{self.document.page_count}")
            self.page_filter.setCurrentText("全部页面")
        self._refresh_buttons()
        self._refresh_source_controls()
        self._schedule_preview()

    def _load_specification(self, value):
        self.label.setText(value.get("label", ""))
        self.text.setText(value.get("text", ""))
        self.source_type.setCurrentIndex(self.source_type.findData(value.get("source_type", "text")))
        self.layer.setCurrentIndex(self.layer.findData(value.get("overlay", True)))
        self._saved_image_data = value.get("image_data", "")
        self.image_path.setText(value.get("image_name", "") if self._saved_image_data
                                else value.get("image_path", ""))
        self.image_scale.setValue(round(float(value.get("image_scale", 45))))
        self.font.setCurrentText(value.get("font", "黑体"))
        self.fontsize.setValue(round(float(value.get("fontsize", 36))))
        self._color = QColor.fromRgbF(*value.get("color", [.42, .45, .5]))
        self.color_button.setStyleSheet(f"background:{self._color.name()}")
        self.opacity.setValue(round(float(value.get("opacity", .25)) * 100))
        self.angle.setValue(int(value.get("angle", -30)))
        self.placement.setCurrentText(value.get("placement", "居中"))
        self.all_pages.setChecked(bool(value.get("all_pages", False)))
        self.page_range.setText(self._format_pages(value.get("pages", [])))
        self.page_filter.setCurrentText(value.get("page_filter", "全部页面"))

    @staticmethod
    def _format_pages(pages):
        pages = sorted(set(int(page) + 1 for page in pages))
        if not pages:
            return ""
        chunks = []
        start = previous = pages[0]
        for value in pages[1:]:
            if value != previous + 1:
                chunks.append(str(start) if start == previous else f"{start}-{previous}")
                start = value
            previous = value
        chunks.append(str(start) if start == previous else f"{start}-{previous}")
        return ",".join(chunks)

    def specification(self):
        if self._export_pages is not None:
            pages = list(self._export_pages)
            all_pages = False
        elif self.all_pages.isChecked():
            pages = list(range(self.document.page_count))
            all_pages = True
        else:
            pages = parse_pages(self.page_range.text(), self.document.page_count)
            all_pages = False
        page_filter = ("全部页面" if self._export_pages is not None
                       else self.page_filter.currentText())
        if page_filter == "仅奇数页":
            pages = [number for number in pages if (number + 1) % 2 == 1]
        elif page_filter == "仅偶数页":
            pages = [number for number in pages if (number + 1) % 2 == 0]
        if not pages:
            raise ValueError("所选范围中没有符合奇偶页条件的页面")
        return {
            "label": self.label.text().strip() or self.text.text().strip()[:24],
            "text": self.text.text(),
            "source_type": self.source_type.currentData(),
            "image_path": self.image_path.text(),
            "image_name": Path(self.image_path.text()).name,
            "image_data": self._saved_image_data,
            "image_scale": self.image_scale.value(),
            "overlay": self.layer.currentData(),
            "font": self.font.currentText(),
            "fontsize": self.fontsize.value(),
            "color": [self._color.redF(), self._color.greenF(), self._color.blueF()],
            "opacity": self.opacity.value() / 100,
            "angle": self.angle.value(),
            "placement": self.placement.currentText(),
            "all_pages": all_pages,
            "page_filter": page_filter,
            "pages": pages,
        }

    def _refresh_buttons(self):
        try:
            spec = self.specification()
            self.summary.setText(f"将应用到 {len(spec['pages'])} 页")
            self.summary.setStyleSheet("color:#5f6b7a")
            self.apply_button.setEnabled(
                bool(spec["text"].strip()) if spec["source_type"] == "text"
                else bool(self._saved_image_data or Path(spec["image_path"]).is_file()))
        except ValueError as error:
            self.summary.setText(str(error))
            self.summary.setStyleSheet("color:#b42318")
            self.apply_button.setEnabled(False)

    def _schedule_preview(self, *_args):
        self._refresh_buttons()
        if hasattr(self, "_preview_timer"):
            self._preview_timer.start()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._schedule_preview()

    def _refresh_preview(self):
        number = self.preview_page.value() - 1
        try:
            page = self.document._page(number)
            self.before_caption.setText(f"当前页面 · 第 {number + 1} 页")
            set_page_preview(self.before_preview, page)
            spec = self.specification()
            if number not in spec["pages"]:
                self.after_preview.setText("此页不在应用范围")
                self.after_preview.setPixmap(QPixmap())
                self.after_caption.setText(f"范围外 · 第 {number + 1} 页")
                return
            scale = min((self.after_preview.width() - 16) / page.rect.width,
                        (self.after_preview.height() - 16) / page.rect.height)
            pix = self.document.preview_watermark(
                number, spec, scale=scale, watermark_id=self.saved.currentData() or None)
            image = QImage(pix.samples, pix.width, pix.height, pix.stride,
                           QImage.Format.Format_RGB888).copy()
            self.after_preview.setPixmap(QPixmap.fromImage(image))
            self.after_caption.setText(f"水印预览 · 第 {number + 1} 页")
        except Exception as error:
            self.after_preview.setText(describe_error(error))

    def _accept_valid(self):
        try:
            self._accepted_spec = self.specification()
            self.document._normalize_watermark_spec(self._accepted_spec)
        except ValueError as error:
            self.summary.setText(str(error))
            return
        self._accepted_id = self.saved.currentData() or None
        self.accept()

    def _delete_selected(self):
        self._delete_id = self.saved.currentData()
        if self._delete_id:
            self.done(2)

    def accepted_specification(self):
        return self._accepted_spec

    def selected_watermark_id(self):
        return self._accepted_id

    def deleted_watermark_id(self):
        return self._delete_id
