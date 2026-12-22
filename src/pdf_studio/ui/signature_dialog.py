"""Create a local, visible signature image without signing the PDF digitally."""

from PySide6.QtCore import Qt, QPointF, QRectF, QBuffer, QIODevice, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QColorDialog, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
    QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSpinBox,
    QTabWidget, QVBoxLayout, QWidget,
)

from pdf_studio.core.page_text import available_font_choices, page_text_font


class SignaturePad(QWidget):
    changed = Signal()
    IMAGE_SIZE = (1400, 440)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(440, 180)
        self.setMouseTracking(True)
        self._strokes = []
        self.color = QColor("#253858")
        self.pen_width = 3.5
        self._active_stroke = None

    @property
    def has_signature(self):
        return any(stroke["points"] for stroke in self._strokes)

    def set_pen(self, color=None, width=None):
        if color is not None:
            self.color = QColor(color)
        if width is not None:
            self.pen_width = float(width)

    def clear(self):
        self._strokes.clear()
        self._active_stroke = None
        self.update()
        self.changed.emit()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._active_stroke = {
                "points": [self._normalized_point(event.position())],
                "color": QColor(self.color),
                "width": self.pen_width / max(1, self.height()),
            }
            self._strokes.append(self._active_stroke)
            self.update()
            self.changed.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._active_stroke is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self._active_stroke["points"].append(self._normalized_point(event.position()))
            self.update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._active_stroke is not None:
            self._active_stroke["points"].append(self._normalized_point(event.position()))
            self._active_stroke = None
            self.update()
            self.changed.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    @staticmethod
    def _draw_strokes(painter, strokes, width, height):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        for stroke in strokes:
            points = [QPointF(point.x() * width, point.y() * height)
                      for point in stroke["points"]]
            if not points:
                continue
            pen = QPen(stroke["color"], stroke["width"] * height,
                       Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                       Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            if len(points) == 1:
                painter.drawPoint(points[0])
                continue
            path = QPainterPath(points[0])
            for point in points[1:]:
                path.lineTo(point)
            painter.drawPath(path)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor("white"))
        painter.setPen(QPen(QColor("#cfd8e7"), 1))
        painter.drawRect(self.rect().adjusted(0, 0, -1, -1))
        self._draw_strokes(painter, self._strokes, self.width(), self.height())

    def _normalized_point(self, point):
        return QPointF(max(0, min(1, point.x() / max(1, self.width()))),
                       max(0, min(1, point.y() / max(1, self.height()))))

    def image(self):
        image = QImage(*self.IMAGE_SIZE, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        self._draw_strokes(painter, self._strokes, image.width(), image.height())
        painter.end()
        return image


class SignatureDialog(QDialog):
    IMAGE_SIZE = (1400, 440)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("创建外观签名")
        self.resize(700, 520)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(10)

        hint = QLabel("外观签名会作为图片嵌入 PDF。它不包含证书数字签名。")
        hint.setWordWrap(True)
        root.addWidget(hint)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self.text_tab = QWidget()
        self.draw_tab = QWidget()
        self.image_tab = QWidget()
        self.tabs.addTab(self.text_tab, "键入姓名")
        self.tabs.addTab(self.draw_tab, "手写签名")
        self.tabs.addTab(self.image_tab, "导入图片")

        self._typed_color = QColor("#253858")
        text_layout = QVBoxLayout(self.text_tab)
        text_form = QFormLayout()
        self.name = QLineEdit()
        self.name.setPlaceholderText("输入要显示在页面上的姓名")
        self.name.setMaxLength(60)
        text_form.addRow("签名文字：", self.name)
        self.font = QComboBox()
        self.font.addItems(available_font_choices())
        self.font_size = QSpinBox()
        self.font_size.setRange(12, 72)
        self.font_size.setValue(32)
        self.bold = QCheckBox("粗体")
        self.italic = QCheckBox("斜体")
        self.italic.setChecked(True)
        style_row = QHBoxLayout()
        style_row.addWidget(self.font, 2)
        style_row.addWidget(self.font_size)
        style_row.addWidget(self.bold)
        style_row.addWidget(self.italic)
        text_form.addRow("字体与字号：", style_row)
        self.text_color_button = QPushButton("选择颜色…")
        self.text_color_button.clicked.connect(self._choose_text_color)
        text_form.addRow("签名颜色：", self.text_color_button)
        text_layout.addLayout(text_form)
        self.text_preview = QLabel()
        self.text_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.text_preview.setMinimumHeight(170)
        self.text_preview.setStyleSheet("background:#f7f9fc;border:1px solid #d7dfec;border-radius:5px;")
        text_layout.addWidget(self.text_preview, 1)

        draw_layout = QVBoxLayout(self.draw_tab)
        draw_help = QLabel("用鼠标或触控板在白色区域签名。")
        draw_layout.addWidget(draw_help)
        self.pad = SignaturePad()
        draw_layout.addWidget(self.pad, 1)
        draw_controls = QHBoxLayout()
        self.pen_color_button = QPushButton("笔迹颜色…")
        self.pen_color_button.clicked.connect(self._choose_pen_color)
        draw_controls.addWidget(self.pen_color_button)
        draw_controls.addWidget(QLabel("笔宽："))
        self.pen_width = QDoubleSpinBox()
        self.pen_width.setRange(1, 14)
        self.pen_width.setDecimals(1)
        self.pen_width.setValue(3.5)
        self.pen_width.setSuffix(" 像素")
        self.pen_width.valueChanged.connect(self._pen_width_changed)
        draw_controls.addWidget(self.pen_width)
        draw_controls.addStretch(1)
        self.clear_button = QPushButton("清空")
        self.clear_button.clicked.connect(self.pad.clear)
        draw_controls.addWidget(self.clear_button)
        draw_layout.addLayout(draw_controls)

        image_layout = QVBoxLayout(self.image_tab)
        image_hint = QLabel("选择本机 PNG、JPEG、BMP 或 TIFF 签名图片。透明 PNG 会保留透明背景。")
        image_hint.setWordWrap(True)
        image_layout.addWidget(image_hint)
        image_row = QHBoxLayout()
        self.image_path = QLineEdit()
        self.image_path.setReadOnly(True)
        self.image_path.setPlaceholderText("尚未选择图片")
        image_row.addWidget(self.image_path, 1)
        browse = QPushButton("选择图片…")
        browse.clicked.connect(self._browse_image)
        image_row.addWidget(browse)
        image_layout.addLayout(image_row)
        self.image_preview = QLabel("图片预览")
        self.image_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_preview.setMinimumHeight(220)
        self.image_preview.setStyleSheet("background:#f7f9fc;border:1px solid #d7dfec;border-radius:5px;")
        image_layout.addWidget(self.image_preview, 1)
        self._imported_image = QImage()

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("取消")
        self.insert_button = QPushButton("放置到页面…")
        self.insert_button.setObjectName("primary")
        self.cancel_button.clicked.connect(self.reject)
        self.insert_button.clicked.connect(self.accept)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.insert_button)
        root.addLayout(buttons)

        self.name.textChanged.connect(self._refresh)
        self.font.currentTextChanged.connect(self._refresh)
        self.font_size.valueChanged.connect(self._refresh)
        self.bold.toggled.connect(self._refresh)
        self.italic.toggled.connect(self._refresh)
        self.tabs.currentChanged.connect(self._refresh)
        self.pad.changed.connect(self._refresh)
        self._refresh()

    def _choose_text_color(self):
        color = QColorDialog.getColor(self._typed_color, self, "签名颜色")
        if color.isValid():
            self._typed_color = color
            self._refresh()

    def _choose_pen_color(self):
        color = QColorDialog.getColor(self.pad.color, self, "笔迹颜色")
        if color.isValid():
            self.pad.set_pen(color=color)
            self._refresh()

    def _pen_width_changed(self, value):
        self.pad.set_pen(width=value)
        self.pad.update()

    def _browse_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择签名图片", "",
            "图片 (*.png *.jpg *.jpeg *.bmp *.tif *.tiff)")
        if not path:
            return
        image = QImage(path)
        if image.isNull():
            self.image_path.clear()
            self.image_preview.setText("无法读取图片")
            self._imported_image = QImage()
        else:
            self.image_path.setText(path)
            self._imported_image = image
            self.image_preview.setPixmap(QPixmap.fromImage(image).scaled(
                self.image_preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
        self._refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._imported_image.isNull():
            self.image_preview.setPixmap(QPixmap.fromImage(self._imported_image).scaled(
                self.image_preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))

    def _typed_image(self):
        width, height = self.IMAGE_SIZE
        image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        text = self.name.text().strip()
        if not text:
            return image
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setPen(self._typed_color)
        font = page_text_font(self.font.currentText(), self.font_size.value(),
                              self.bold.isChecked(), self.italic.isChecked())
        font.setPixelSize(self.font_size.value() * 5)
        metrics = QFontMetricsF(font)
        bounds = QRectF(24, 18, width - 48, height - 36)
        measured = metrics.tightBoundingRect(text)
        text_width = max(measured.width(), metrics.horizontalAdvance(text))
        factor = min(1.0, bounds.width() / max(1, text_width + 8),
                     bounds.height() / max(1, measured.height() + 8))
        if factor < 1:
            font.setPixelSize(max(1, int(font.pixelSize() * factor)))
        painter.setFont(font)
        painter.drawText(bounds, int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextSingleLine), text)
        painter.end()
        return image

    def _current_image(self):
        index = self.tabs.currentIndex()
        if index == 0:
            return self._typed_image()
        if index == 1:
            return self.pad.image()
        return self._imported_image

    def _refresh(self, *_args):
        index = self.tabs.currentIndex()
        if index == 0:
            image = self._typed_image()
            self.text_preview.setPixmap(QPixmap.fromImage(image).scaled(
                self.text_preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
            valid = bool(self.name.text().strip())
        elif index == 1:
            valid = self.pad.has_signature
        else:
            valid = not self._imported_image.isNull()
        self.insert_button.setEnabled(valid)

    def image_bytes(self):
        if ((self.tabs.currentIndex() == 0 and not self.name.text().strip())
                or (self.tabs.currentIndex() == 1 and not self.pad.has_signature)):
            raise ValueError("请先创建或选择签名图样")
        image = self._current_image()
        if image.isNull():
            raise ValueError("请先创建或选择签名图样")
        buffer = QBuffer()
        if not buffer.open(QIODevice.OpenModeFlag.WriteOnly):
            raise RuntimeError("无法准备签名图样")
        try:
            if not image.save(buffer, "PNG"):
                raise RuntimeError("无法生成透明 PNG 签名图样")
            return bytes(buffer.data())
        finally:
            buffer.close()
