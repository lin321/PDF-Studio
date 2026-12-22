"""Page header, footer and numbering configuration with persistent groups."""
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDoubleSpinBox, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QPushButton, QScrollArea,
    QSizePolicy, QSpinBox, QVBoxLayout, QWidget,
)

from pdf_studio.core.document import parse_pages
from pdf_studio.core.page_text import available_font_choices, page_text_font
from pdf_studio.ui.localization import describe_error
from pdf_studio.ui.page_replacement import PAGE_DIALOG_STYLE, set_page_preview


class PageFurnitureDialog(QDialog):
    _PAGE_FORMATS = {
        "1,2,3...": "{page}",
        "第1/X页": "第{page}/{pages}页",
        "1/X": "{page}/{pages}",
        "第1页": "第{page}页",
        "第1页，共X页": "第{page}页，共{pages}页",
    }

    def __init__(self, document, current_page=0, parent=None, page_numbers=False):
        super().__init__(parent)
        self.document = document
        self.page_numbers_mode = bool(page_numbers)
        self.current_page = max(0, min(int(current_page), document.page_count - 1))
        self._groups = {item["id"]: item for item in document.page_furniture_list()}
        self._color = QColor("#303846")
        self.setWindowTitle("页眉、页脚与页码")
        self.setStyleSheet(PAGE_DIALOG_STYLE)
        self.resize(1000, 800)
        self.setMinimumSize(900, 650)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(9)
        title = QLabel("设置页眉、页脚与页码")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        hint = QLabel("内容会作为可搜索的矢量文字加入 PDF；{page} 表示页码，{pages} 表示 PDF 总页数。")
        hint.setObjectName("dialogHint")
        root.addWidget(hint)

        body = QHBoxLayout()
        body.setSpacing(16)
        root.addLayout(body, 1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        body.addWidget(scroll, 3)
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(0, 2, 4, 2)
        content_layout.setSpacing(8)
        scroll.setWidget(content)

        content_group = QGroupBox("内容与保存")
        content_form = QFormLayout(content_group)
        content_form.setHorizontalSpacing(14)
        content_form.setVerticalSpacing(7)
        self.saved = QComboBox()
        self.saved.addItem("新增设置", "")
        for item in self._groups.values():
            self.saved.addItem(f"{item['label']} · {len(item['pages'])} 页", item["id"])
        content_form.addRow("已保存设置：", self.saved)

        self.label = QLineEdit()
        self.label.setPlaceholderText("例如：合同页码、报告页眉")
        content_form.addRow("设置名称：", self.label)

        self.header_text = QLineEdit()
        self.header_text.setPlaceholderText("可留空；例如：项目名称")
        self.header_align = self._alignment()
        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        header_row.addWidget(self.header_text, 1)
        header_row.addWidget(QLabel("对齐"))
        header_row.addWidget(self.header_align)
        content_form.addRow("页眉：", header_row)

        self.footer_text = QLineEdit()
        self.footer_text.setPlaceholderText("可留空；例如：内部资料")
        self.footer_align = self._alignment()
        footer_row = QHBoxLayout()
        footer_row.setSpacing(8)
        footer_row.addWidget(self.footer_text, 1)
        footer_row.addWidget(QLabel("对齐"))
        footer_row.addWidget(self.footer_align)
        content_form.addRow("页脚：", footer_row)
        content_layout.addWidget(content_group)

        page_group = QGroupBox("页码设置")
        page_form = QFormLayout(page_group)
        page_form.setHorizontalSpacing(14)
        page_form.setVerticalSpacing(7)
        self.page_format = QLineEdit("{page}" if page_numbers else "")
        self.page_format.setPlaceholderText("留空不添加页码；示例：{page}、第 {page} 页、{page}/{pages}")
        self.page_style = QComboBox()
        self.page_style.addItems([*self._PAGE_FORMATS, "自定义"])
        self.page_style.setMinimumWidth(138)
        if not page_numbers:
            self.page_style.setCurrentText("自定义")
        page_style_row = QHBoxLayout()
        page_style_row.addWidget(self.page_style)
        page_style_row.addWidget(self.page_format, 1)
        page_form.addRow("页码格式：", page_style_row)

        self.start_number = QSpinBox()
        self.start_number.setRange(1, 999999)
        self.start_number.setValue(1)
        self.page_align = self._alignment()
        self.page_position = QComboBox()
        self.page_position.addItems(["页眉", "页脚"])
        self.page_position.setCurrentText("页脚")
        page_form.addRow("起始页码：", self.start_number)
        page_row = QHBoxLayout()
        page_row.addWidget(QLabel("对齐方式"))
        page_row.addWidget(self.page_align)
        page_row.addSpacing(12)
        page_row.addWidget(QLabel("放置位置"))
        page_row.addWidget(self.page_position)
        page_row.addStretch(1)
        page_form.addRow("页面位置：", page_row)
        content_layout.addWidget(page_group)

        scope_group = QGroupBox("应用范围")
        scope_form = QFormLayout(scope_group)
        scope_form.setHorizontalSpacing(14)
        scope_form.setVerticalSpacing(7)
        self.scope_mode = QComboBox()
        self.scope_mode.addItems(["全部页面", "从当前页开始", "仅当前页添加", "自定义"])
        scope_form.addRow("页面范围：", self.scope_mode)
        self.page_range = QLineEdit(f"1-{document.page_count}")
        self.page_range.setPlaceholderText("例如：1-3,5")
        self.page_range.setEnabled(False)
        self.page_filter = QComboBox()
        self.page_filter.addItems(["全部页面", "仅奇数页", "仅偶数页"])
        scope = QHBoxLayout()
        scope.addWidget(self.page_range, 1)
        scope.addWidget(self.page_filter)
        scope_form.addRow("指定页码：", scope)
        content_layout.addWidget(scope_group)

        style_group = QGroupBox("文字样式与边距")
        style_form = QFormLayout(style_group)
        style_form.setHorizontalSpacing(14)
        style_form.setVerticalSpacing(7)
        style = QHBoxLayout()
        self.family = QComboBox()
        self.family.addItems(available_font_choices() or ["系统字体"])
        self.family.setMinimumWidth(170)
        style.addWidget(self.family)
        self.fontsize = QSpinBox()
        self.fontsize.setRange(6, 72)
        self.fontsize.setValue(12)
        self.fontsize.setSuffix(" 磅")
        style.addWidget(QLabel("字号"))
        style.addWidget(self.fontsize)
        style.addStretch(1)
        self.bold = QCheckBox("粗体")
        self.italic = QCheckBox("斜体")
        self.color_button = QPushButton("文字颜色")
        self.color_button.setStyleSheet("background:#303846;color:#fff")
        self.color_button.clicked.connect(self.choose_color)
        style_form.addRow("字体与字号：", style)

        self.margin_left = self._margin_spin(25.4)
        self.margin_right = self._margin_spin(25.4)
        self.margin_top = self._margin_spin(12.7)
        self.margin_bottom = self._margin_spin(12.7)
        weight_row = QHBoxLayout()
        weight_row.addWidget(self.bold)
        weight_row.addWidget(self.italic)
        weight_row.addStretch(1)
        weight_row.addWidget(self.color_button)
        style_form.addRow("字形与颜色：", weight_row)
        horizontal_margins = QHBoxLayout()
        horizontal_margins.setSpacing(8)
        horizontal_margins.addWidget(QLabel("左"))
        horizontal_margins.addWidget(self.margin_left, 1)
        horizontal_margins.addWidget(QLabel("右"))
        horizontal_margins.addWidget(self.margin_right, 1)
        style_form.addRow("左右边距：", horizontal_margins)
        vertical_margins = QHBoxLayout()
        vertical_margins.setSpacing(8)
        vertical_margins.addWidget(QLabel("上"))
        vertical_margins.addWidget(self.margin_top, 1)
        vertical_margins.addWidget(QLabel("下"))
        vertical_margins.addWidget(self.margin_bottom, 1)
        style_form.addRow("上下边距：", vertical_margins)
        content_layout.addWidget(style_group)

        preview_group = QGroupBox("页面预览")
        preview_group.setMinimumWidth(340)
        preview_group.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        preview_layout = QVBoxLayout(preview_group)
        preview_row = QVBoxLayout()
        self.before_caption = QLabel("当前页面")
        self.after_caption = QLabel("设置预览")
        self.before_preview = QLabel()
        self.after_preview = QLabel()
        for caption, label in ((self.before_caption, self.before_preview),
                               (self.after_caption, self.after_preview)):
            column = QVBoxLayout()
            column.addWidget(caption)
            label.setObjectName("pagePreview")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumSize(300, 170)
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
        body.addWidget(preview_group, 2)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.delete_button = QPushButton("删除选中设置")
        self.cancel_button = QPushButton("取消")
        self.apply_button = QPushButton("应用设置")
        self.apply_button.setObjectName("primary")
        buttons.addWidget(self.delete_button)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.apply_button)
        root.addLayout(buttons)

        self._preview_timer = QTimer(self)
        self._preview_timer.setSingleShot(True)
        self._preview_timer.setInterval(120)
        self._preview_timer.timeout.connect(self._refresh_preview)
        self.saved.currentIndexChanged.connect(self._load_saved)
        self.scope_mode.currentTextChanged.connect(self._scope_changed)
        self.page_style.currentTextChanged.connect(self._page_style_changed)
        self.page_format.textEdited.connect(lambda _text: self.page_style.setCurrentText("自定义"))
        for signal in (
            self.header_text.textChanged, self.header_align.currentIndexChanged,
            self.footer_text.textChanged, self.footer_align.currentIndexChanged,
            self.page_format.textChanged, self.page_style.currentTextChanged,
            self.start_number.valueChanged,
            self.page_align.currentIndexChanged, self.page_position.currentTextChanged,
            self.scope_mode.currentTextChanged,
            self.page_range.textChanged, self.page_filter.currentTextChanged,
            self.family.currentTextChanged, self.fontsize.valueChanged,
            self.bold.toggled, self.italic.toggled, self.margin_left.valueChanged,
            self.margin_right.valueChanged,
            self.margin_top.valueChanged, self.margin_bottom.valueChanged,
            self.preview_page.valueChanged,
        ):
            signal.connect(self._schedule_preview)
        self.cancel_button.clicked.connect(self.reject)
        self.apply_button.clicked.connect(self._accept_valid)
        self.delete_button.clicked.connect(self._delete_selected)
        self._refresh_buttons()
        self._scope_changed(self.scope_mode.currentText())
        self._schedule_preview()

    @staticmethod
    def _alignment():
        combo = QComboBox()
        combo.addItems(["左对齐", "居中", "右对齐"])
        return combo

    @staticmethod
    def _margin_spin(default):
        field = QDoubleSpinBox()
        field.setRange(0, 100)
        field.setDecimals(1)
        field.setValue(default)
        field.setSuffix(" 毫米")
        return field

    def _page_style_changed(self, style):
        if style in self._PAGE_FORMATS:
            self.page_format.setText(self._PAGE_FORMATS[style])

    def _scope_changed(self, mode):
        self.page_range.setEnabled(mode == "自定义")

    def _style_for_format(self, page_format):
        return next((label for label, template in self._PAGE_FORMATS.items()
                     if template == page_format), "自定义")

    def choose_color(self):
        color = QColorDialog.getColor(self._color, self, "选择页眉/页脚文字颜色")
        if color.isValid():
            self._color = color
            self.color_button.setStyleSheet(f"background:{color.name()}")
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
        if mode == "全部页面":
            pages = list(range(self.document.page_count))
            all_pages = True
        elif mode == "从当前页开始":
            pages = list(range(self.current_page, self.document.page_count))
            all_pages = False
        elif mode == "仅当前页添加":
            pages = [self.current_page]
            all_pages = False
        else:
            pages = sorted(set(parse_pages(self.page_range.text(), self.document.page_count)))
            all_pages = False
        page_filter = self.page_filter.currentText()
        if page_filter == "仅奇数页":
            pages = [number for number in pages if (number + 1) % 2]
        elif page_filter == "仅偶数页":
            pages = [number for number in pages if not (number + 1) % 2]
        if not pages:
            raise ValueError("所选范围中没有符合奇偶页条件的页面")
        return {
            "label": self.label.text().strip() or "页眉、页脚与页码",
            "header": self.header_text.text(),
            "header_align": self.header_align.currentIndex(),
            "footer": self.footer_text.text(),
            "footer_align": self.footer_align.currentIndex(),
            "page_format": self.page_format.text(),
            "page_style": self.page_style.currentText(),
            "start_number": self.start_number.value(),
            "page_align": self.page_align.currentIndex(),
            "page_number_position": self.page_position.currentText(),
            "all_pages": all_pages,
            "scope_mode": mode,
            "scope_start_page": self.current_page,
            "pages": pages,
            "page_filter": page_filter,
            "family": self.family.currentText(),
            "fontsize": self.fontsize.value(),
            "color": [self._color.redF(), self._color.greenF(), self._color.blueF()],
            "bold": self.bold.isChecked(),
            "italic": self.italic.isChecked(),
            "margin_left": self.margin_left.value() * 72 / 25.4,
            "margin_right": self.margin_right.value() * 72 / 25.4,
            "margin_top": self.margin_top.value() * 72 / 25.4,
            "margin_bottom": self.margin_bottom.value() * 72 / 25.4,
        }

    def _refresh_buttons(self):
        try:
            spec = self.specification()
            page_text_font(spec["family"], spec["fontsize"],
                           spec["bold"], spec["italic"])
            for number in spec["pages"]:
                self.document._page_furniture_placements(
                    self.document._page(number), spec, number,
                    number - spec["pages"][0] + spec["start_number"],
                    self.document.page_count)
            self.summary.setText(f"将应用到 {len(spec['pages'])} 页")
            self.summary.setStyleSheet("color:#5f6b7a")
            has_text = any(spec[key].strip() for key in ("header", "footer", "page_format"))
            self.apply_button.setEnabled(has_text)
        except ValueError as error:
            self.summary.setText(str(error))
            self.summary.setStyleSheet("color:#b42318")
            self.apply_button.setEnabled(False)

    def _schedule_preview(self, *_args):
        self._refresh_buttons()
        if hasattr(self, "_preview_timer"):
            self._preview_timer.start()

    def _refresh_preview(self):
        number = self.preview_page.value() - 1
        try:
            page = self.document._page(number)
            self.before_caption.setText(f"当前页面 · 第 {number + 1} 页")
            set_page_preview(self.before_preview, page)
            group_id = self.saved.currentData() or None
            spec = self.specification()
            scale = min((self.after_preview.width() - 16) / page.rect.width,
                        (self.after_preview.height() - 16) / page.rect.height)
            pix = self.document.preview_page_furniture(number, spec, group_id, scale)
            image = QImage(pix.samples, pix.width, pix.height, pix.stride,
                           QImage.Format.Format_RGB888).copy()
            self.after_preview.setPixmap(QPixmap.fromImage(image))
            self.after_caption.setText(f"设置预览 · 第 {number + 1} 页")
        except Exception as error:
            self.after_preview.setText(describe_error(error))

    def _load_saved(self, _index):
        identifier = self.saved.currentData()
        self.delete_button.setEnabled(bool(identifier))
        self.apply_button.setText("更新设置" if identifier else "应用设置")
        if identifier:
            item = self._groups[identifier]
            spec = item["spec"]
            self.label.setText(item["label"])
            self.header_text.setText(spec.get("header", ""))
            self.header_align.setCurrentIndex(spec.get("header_align", 0))
            self.footer_text.setText(spec.get("footer", ""))
            self.footer_align.setCurrentIndex(spec.get("footer_align", 0))
            self.page_format.setText(spec.get("page_format", ""))
            self.page_style.setCurrentText(
                spec.get("page_style", self._style_for_format(spec.get("page_format", ""))))
            self.start_number.setValue(int(spec.get("start_number", 1)))
            self.page_align.setCurrentIndex(spec.get("page_align", 1))
            self.page_position.setCurrentText(spec.get("page_number_position", "页脚"))
            self.scope_mode.setCurrentText(spec.get("scope_mode", "自定义"))
            self.current_page = max(0, min(int(spec.get("scope_start_page", self.current_page)),
                                           self.document.page_count - 1))
            self.preview_page.setValue(self.current_page + 1)
            self.page_range.setText(self._format_pages(item["pages"]))
            self.page_filter.setCurrentText(spec.get("page_filter", "全部页面"))
            self.family.setCurrentText(spec.get("family", "系统字体"))
            self.fontsize.setValue(round(float(spec.get("fontsize", 12))))
            self.bold.setChecked(bool(spec.get("bold")))
            self.italic.setChecked(bool(spec.get("italic")))
            self._color = QColor.fromRgbF(*spec.get("color", [.2, .24, .3]))
            self.color_button.setStyleSheet(f"background:{self._color.name()}")
            self.margin_left.setValue(float(spec.get("margin_left", spec.get("margin_x", 36))) * 25.4 / 72)
            self.margin_right.setValue(float(spec.get("margin_right", spec.get("margin_x", 36))) * 25.4 / 72)
            self.margin_top.setValue(float(spec.get("margin_top", 24)) * 25.4 / 72)
            self.margin_bottom.setValue(float(spec.get("margin_bottom", 24)) * 25.4 / 72)
        else:
            self.label.clear()
            self.header_text.clear()
            self.footer_text.clear()
            default_format = "{page}" if self.page_numbers_mode else ""
            self.page_style.setCurrentText(self._style_for_format(default_format))
            self.page_format.setText(default_format)
            self.start_number.setValue(1)
            self.scope_mode.setCurrentText("全部页面")
            self.page_range.setText(f"1-{self.document.page_count}")
            self.page_filter.setCurrentText("全部页面")
            self.family.setCurrentText("系统字体")
            self.fontsize.setValue(12)
            self.bold.setChecked(False)
            self.italic.setChecked(False)
            self._color = QColor("#303846")
            self.color_button.setStyleSheet("background:#303846;color:#fff")
            self.margin_left.setValue(25.4)
            self.margin_right.setValue(25.4)
            self.margin_top.setValue(12.7)
            self.margin_bottom.setValue(12.7)
        self._schedule_preview()

    def _accept_valid(self):
        try:
            self._accepted_spec = self.specification()
        except ValueError as error:
            self.summary.setText(str(error))
            return
        self._accepted_id = self.saved.currentData() or None
        self.accept()

    def _delete_selected(self):
        self._deleted_id = self.saved.currentData()
        if self._deleted_id:
            self.done(2)

    def accepted_specification(self):
        return self._accepted_spec

    def selected_group_id(self):
        return self._accepted_id

    def deleted_group_id(self):
        return self._deleted_id


