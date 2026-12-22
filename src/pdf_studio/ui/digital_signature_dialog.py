"""Configure the metadata and visible appearance of a certificate signature."""

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QColorDialog, QDialog, QDoubleSpinBox, QFormLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)


class SignaturePlacementPreview(QWidget):
    """Bounded page preview with move, corner resize and a fresh selection."""

    box_changed = Signal(object)

    def __init__(self, page_width, page_height, image, parent=None):
        super().__init__(parent)
        self.page_width = page_width
        self.page_height = page_height
        self.image = image
        self.box = QRectF()
        self._drag_mode = None
        self.setMinimumSize(320, 360)
        self.setMouseTracking(True)
        self.setToolTip("拖动框移动；拖动四角调整大小；在空白处重新框选。")

    def page_area(self):
        scale = min((self.width() - 24) / self.page_width,
                    (self.height() - 24) / self.page_height)
        width, height = self.page_width * scale, self.page_height * scale
        return QRectF((self.width() - width) / 2,
                      (self.height() - height) / 2, width, height)

    def widget_point(self, point):
        area = self.page_area()
        return QPointF(area.left() + point[0] * area.width() / self.page_width,
                       area.top() + point[1] * area.height() / self.page_height)

    def _page_point(self, point):
        area = self.page_area()
        return QPointF(
            min(self.page_width, max(0, (point.x() - area.left())
                                    * self.page_width / area.width())),
            min(self.page_height, max(0, (point.y() - area.top())
                                     * self.page_height / area.height())),
        )

    def set_box(self, box):
        left, top, right, bottom = box
        self.box = QRectF(left, top, right - left, bottom - top)
        self.update()

    def _corners(self):
        return (self.box.topLeft(), self.box.topRight(),
                self.box.bottomRight(), self.box.bottomLeft())

    def _handle_at(self, point):
        for index, corner in enumerate(self._corners()):
            hit = self.widget_point((corner.x(), corner.y()))
            if abs(hit.x() - point.x()) <= 8 and abs(hit.y() - point.y()) <= 8:
                return index
        return None

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("#edf0f4"))
        area = self.page_area()
        painter.fillRect(area, QColor("white"))
        if not self.image.isNull():
            painter.drawImage(area, self.image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        first = self.widget_point((self.box.left(), self.box.top()))
        last = self.widget_point((self.box.right(), self.box.bottom()))
        selected = QRectF(first, last)
        painter.setPen(QPen(QColor("#b92760"), 2))
        painter.setBrush(QColor(207, 45, 105, 38))
        painter.drawRect(selected)
        painter.setPen(QColor("#841a41"))
        painter.drawText(selected.adjusted(5, 3, -5, -3),
                         Qt.AlignmentFlag.AlignCenter, "数字签名范围")
        painter.setPen(QPen(QColor("#b92760"), 1))
        painter.setBrush(QColor("white"))
        for point in self._corners():
            center = self.widget_point((point.x(), point.y()))
            painter.drawRect(QRectF(center.x() - 4, center.y() - 4, 8, 8))

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton or not self.page_area().contains(event.position()):
            return
        self._anchor = self._page_point(event.position())
        self._original = QRectF(self.box)
        handle = self._handle_at(event.position())
        self._drag_mode = handle if handle is not None else (
            "move" if self.box.contains(self._anchor) else "new")
        event.accept()

    def _drag_to(self, position):
        point = self._page_point(position)
        original = self._original
        min_width, min_height = min(72, self.page_width), min(40, self.page_height)
        if self._drag_mode == "move":
            delta = point - self._anchor
            left = min(max(0, original.left() + delta.x()), self.page_width - original.width())
            top = min(max(0, original.top() + delta.y()), self.page_height - original.height())
            box = QRectF(left, top, original.width(), original.height())
        elif self._drag_mode == "new":
            box = QRectF(self._anchor, point).normalized()
            if box.width() < min_width or box.height() < min_height:
                return
        else:
            left, top, right, bottom = (original.left(), original.top(),
                                        original.right(), original.bottom())
            if self._drag_mode in (0, 3):
                left = min(max(0, point.x()), right - min_width)
            else:
                right = min(self.page_width, max(left + min_width, point.x()))
            if self._drag_mode in (0, 1):
                top = min(max(0, point.y()), bottom - min_height)
            else:
                bottom = min(self.page_height, max(top + min_height, point.y()))
            box = QRectF(QPointF(left, top), QPointF(right, bottom))
        self.box_changed.emit((box.left(), box.top(), box.right(), box.bottom()))

    def mouseMoveEvent(self, event):
        if self._drag_mode is not None:
            self._drag_to(event.position())
        else:
            handle = self._handle_at(event.position())
            if handle is not None:
                cursor = (Qt.CursorShape.SizeFDiagCursor if handle in (0, 2)
                          else Qt.CursorShape.SizeBDiagCursor)
            elif self.box.contains(self._page_point(event.position())):
                cursor = Qt.CursorShape.SizeAllCursor
            else:
                cursor = Qt.CursorShape.CrossCursor
            self.setCursor(cursor)

    def mouseReleaseEvent(self, event):
        if self._drag_mode is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag_to(event.position())
            self._drag_mode = None
            event.accept()


class DigitalSignatureDialog(QDialog):
    """Collect signature field metadata and a visible stamp style."""

    def __init__(self, current_page=0, parent=None, document=None):
        super().__init__(parent)
        self.setWindowTitle("配置数字签名")
        self.resize(960, 710)
        self._page_width, self._page_height = (
            document.page_size(current_page) if document else (595.0, 842.0))
        self._text_color = QColor("#24354b")
        self._border_color = QColor("#61758c")

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)
        hint = QLabel(
            f"证书签名将应用于第 {int(current_page) + 1} 页。保存后 PDF 会进入只读状态；"
            "签名验证会分别显示文件完整性、密码学结果和本机信任状态。"
        )
        hint.setWordWrap(True)
        root.addWidget(hint)

        body = QHBoxLayout()
        controls = QVBoxLayout()
        form = QFormLayout()
        self.field_name = QLineEdit("Signature1")
        self.field_name.setMaxLength(80)
        form.addRow("签名域名称：", self.field_name)
        self.signer_name = QLineEdit()
        self.signer_name.setPlaceholderText("留空时使用证书主题名称")
        self.signer_name.setMaxLength(100)
        form.addRow("签署者显示名称：", self.signer_name)
        self.reason = QLineEdit()
        self.reason.setMaxLength(160)
        self.reason.setPlaceholderText("可选，例如：批准本版本")
        form.addRow("签名原因：", self.reason)

        self.font_size = QSpinBox()
        self.font_size.setRange(7, 18)
        self.font_size.setValue(10)
        form.addRow("文字字号：", self.font_size)

        self.text_color_button = QPushButton()
        self._refresh_color_button(self.text_color_button, self._text_color)
        self.text_color_button.clicked.connect(
            lambda: self._choose_color("text", self._text_color, self.text_color_button)
        )
        form.addRow("文字颜色：", self.text_color_button)

        self.border_color_button = QPushButton()
        self._refresh_color_button(self.border_color_button, self._border_color)
        self.border_color_button.clicked.connect(
            lambda: self._choose_color("border", self._border_color, self.border_color_button)
        )
        form.addRow("边框颜色：", self.border_color_button)

        self.border_width = QSpinBox()
        self.border_width.setRange(0, 8)
        self.border_width.setValue(2)
        self.border_width.setSuffix(" pt")
        form.addRow("边框宽度：", self.border_width)

        self.background_opacity = QSpinBox()
        self.background_opacity.setRange(0, 100)
        self.background_opacity.setValue(25)
        self.background_opacity.setSuffix("%")
        form.addRow("背景不透明度：", self.background_opacity)
        controls.addLayout(form)

        self.preview = QLabel()
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumHeight(125)
        self.preview.setWordWrap(True)
        controls.addWidget(self.preview)
        preview_hint = QLabel("预览时间为示意值；实际签署时间会在签名时写入。")
        preview_hint.setStyleSheet("color:#69778a;")
        preview_hint.setWordWrap(True)
        controls.addWidget(preview_hint)
        self._refresh_preview()
        body.addLayout(controls, 1)

        placement = QVBoxLayout()
        placement.addWidget(QLabel(f"第 {int(current_page) + 1} 页 · 签名位置"))
        image = QImage()
        if document:
            scale = min(1.5, 720 / max(self._page_width, self._page_height))
            pixmap = document.render_page(current_page, scale)
            image = QImage(pixmap.samples, pixmap.width, pixmap.height, pixmap.stride,
                           QImage.Format.Format_RGB888).copy()
        self.page_preview = SignaturePlacementPreview(
            self._page_width, self._page_height, image, self)
        placement.addWidget(self.page_preview, 1)
        placement_hint = QLabel(
            "拖动框移动，拖动四角缩放，或在页面重新框选。坐标从页面左上角起算。"
            "框内仅示意签名范围，实际文字布局在签署时生成。")
        placement_hint.setWordWrap(True)
        placement.addWidget(placement_hint)
        geometry = QFormLayout()
        self.left = self._position_spin(self._page_width)
        self.top = self._position_spin(self._page_height)
        self.box_width = self._position_spin(self._page_width, min(72, self._page_width))
        self.box_height = self._position_spin(self._page_height, min(40, self._page_height))
        position = QHBoxLayout()
        position.addWidget(QLabel("左"))
        position.addWidget(self.left)
        position.addWidget(QLabel("上"))
        position.addWidget(self.top)
        geometry.addRow("位置：", position)
        dimensions = QHBoxLayout()
        dimensions.addWidget(QLabel("宽"))
        dimensions.addWidget(self.box_width)
        dimensions.addWidget(QLabel("高"))
        dimensions.addWidget(self.box_height)
        geometry.addRow("尺寸：", dimensions)
        placement.addLayout(geometry)
        self.placement_error = QLabel()
        self.placement_error.setWordWrap(True)
        self.placement_error.setStyleSheet("color:#b42318")
        placement.addWidget(self.placement_error)
        body.addLayout(placement, 1)
        root.addLayout(body, 1)
        default_width, default_height = min(230, self._page_width), min(100, self._page_height)
        self.box_width.setValue(default_width)
        self.box_height.setValue(default_height)
        self.left.setValue(min(30, self._page_width - default_width))
        self.top.setValue(max(0, self._page_height - default_height - 30))

        for widget in (self.field_name, self.signer_name, self.reason):
            widget.textChanged.connect(self._refresh_preview)
        for widget in (self.font_size, self.border_width, self.background_opacity):
            widget.valueChanged.connect(self._refresh_preview)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("取消")
        self.accept_button = QPushButton("继续选择保存位置…")
        self.accept_button.setObjectName("primary")
        cancel.clicked.connect(self.reject)
        self.accept_button.clicked.connect(self._accept_if_valid)
        buttons.addWidget(cancel)
        buttons.addWidget(self.accept_button)
        root.addLayout(buttons)
        self.field_name.textChanged.connect(self._validate)
        for field in (self.left, self.top, self.box_width, self.box_height):
            field.valueChanged.connect(self._validate)
        self.page_preview.box_changed.connect(self._set_placement)
        self._validate()

    @staticmethod
    def _position_spin(maximum, minimum=0):
        spin = QDoubleSpinBox()
        spin.setDecimals(2)
        spin.setRange(minimum, maximum)
        spin.setSuffix(" pt")
        return spin

    def _set_placement(self, box):
        left, top, right, bottom = box
        for field, value in ((self.left, left), (self.top, top),
                             (self.box_width, right - left),
                             (self.box_height, bottom - top)):
            field.blockSignals(True)
            field.setValue(value)
            field.blockSignals(False)
        self._validate()

    def _display_box(self):
        box = (self.left.value(), self.top.value(),
               self.left.value() + self.box_width.value(),
               self.top.value() + self.box_height.value())
        if box[2] > self._page_width + 1e-6 or box[3] > self._page_height + 1e-6:
            raise ValueError("签名框超出页面，请调整位置或尺寸。")
        return box

    @staticmethod
    def _refresh_color_button(button, color):
        button.setText(color.name().upper())
        button.setStyleSheet(
            f"text-align:left;padding:6px 10px;background:{color.name()};"
            f"color:{'white' if color.lightness() < 128 else '#17212e'};"
            "border:1px solid #aeb9c8;border-radius:4px;"
        )

    def _choose_color(self, attribute, current, button):
        color = QColorDialog.getColor(current, self, "选择签名外观颜色")
        if not color.isValid():
            return
        if attribute == "text":
            self._text_color = color
        else:
            self._border_color = color
        self._refresh_color_button(button, color)
        self._refresh_preview()

    def _refresh_preview(self):
        reason = self.reason.text().strip()
        signer = self.signer_name.text().strip() or "证书主题名称"
        opacity = self.background_opacity.value() / 100
        alpha = round(opacity * 255)
        lines = [f"DIGITALLY SIGNED BY\n{signer}"]
        if reason:
            lines.append(f"Reason: {reason}")
        lines.append("Timestamp: signing time")
        self.preview.setText("\n".join(lines))
        self.preview.setStyleSheet(
            f"background:rgba(202,214,228,{alpha});"
            f"color:{self._text_color.name()};"
            f"border:{self.border_width.value()}px solid {self._border_color.name()};"
            "border-radius:6px;padding:12px;"
        )
        self.preview.setStyleSheet(
            self.preview.styleSheet() + f"font-size:{self.font_size.value()}pt;"
        )

    def _validate(self):
        try:
            self.page_preview.set_box(self._display_box())
            self.placement_error.clear()
            valid = bool(self.field_name.text().strip())
        except ValueError as error:
            self.placement_error.setText(str(error))
            valid = False
        self.accept_button.setEnabled(valid)

    def _accept_if_valid(self):
        self._validate()
        if not self.accept_button.isEnabled():
            return
        self.accept()

    @staticmethod
    def _rgb(color):
        return [color.redF(), color.greenF(), color.blueF()]

    def specification(self):
        field_name = self.field_name.text().strip()
        if not field_name:
            raise ValueError("请输入签名域名称")
        reason = self.reason.text().strip()
        return {
            "display_box": self._display_box(),
            "field_name": field_name,
            "signer_name": self.signer_name.text().strip(),
            "reason": reason,
            "appearance": {
                "font_size": self.font_size.value(),
                "text_color": self._rgb(self._text_color),
                "border_color": self._rgb(self._border_color),
                "border_width": self.border_width.value(),
                "background_opacity": self.background_opacity.value() / 100,
            },
        }
