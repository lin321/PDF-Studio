from pathlib import Path
from math import ceil, isfinite
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone

import pymupdf as pdf
from PySide6.QtCore import Qt, QSize, QRect, QRectF, QPoint, QPointF, Signal, QTimer, QSettings, QStandardPaths, QElapsedTimer, QBuffer, QIODevice, QItemSelectionModel, QEvent
from PySide6.QtGui import QAction, QColor, QCursor, QFont, QIcon, QImage, QImageWriter, QKeySequence, QPainter, QPen, QPixmap, QShortcut, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QAbstractItemView, QColorDialog, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QDoubleSpinBox, QButtonGroup,
    QFileDialog, QFormLayout, QHBoxLayout, QInputDialog, QLabel, QLineEdit, QMenu,
    QListWidget, QListWidgetItem, QMainWindow, QListView, QMessageBox,
    QPushButton, QScrollArea, QSlider, QSpinBox, QStackedWidget,
    QStyledItemDelegate, QStyle, QTabBar, QToolButton,
    QVBoxLayout, QWidget, QApplication, QProgressDialog, QSizePolicy,
)

from pdf_studio.core.document import PdfDocument, parse_pages
from pdf_studio.core.text_export import export_text as export_document_text
from pdf_studio.core.signatures import sign_pdf, verify_signatures
from pdf_studio.ui.canvas import PageCanvas, READING_THEMES
from pdf_studio.ui.icons import application_icon, line_icon
from pdf_studio.ui.reading_scroll import ReadingScrollArea
from pdf_studio.ui.text_annotation import InlineTextAnnotation
from pdf_studio.ui.page_text import InlinePageText, PageTextToolbar
from pdf_studio.ui.page_operations import (
    AddPagesDialog, CreatePdfDialog, ExtractPagesDialog, InsertBlankPagesDialog,
    PageSizeDialog, SplitDocumentDialog, SplitPageDialog,
)
from pdf_studio.ui.page_replacement import ReplacePagesDialog
from pdf_studio.ui.watermark_dialog import WatermarkDialog
from pdf_studio.ui.page_furniture import PageFurnitureDialog
from pdf_studio.ui.page_crop import CropPagesDialog
from pdf_studio.ui.localization import describe_error, install_chinese_ui, localize_standard_buttons
from pdf_studio.ui.image_export import ExtractImagesDialog
from pdf_studio.ui.annotations_dialog import AnnotationsDialog
from pdf_studio.ui.form_editor import InlineFormEditor
from pdf_studio.ui.annotation_properties import AnnotationPropertiesDialog
from pdf_studio.ui.local_speech import SpeechDialog, LocalSpeechPlayer
from pdf_studio.ui.compression_dialog import CompressionDialog
from pdf_studio.ui.recovery_dialog import RecoveryPreviewDialog
from pdf_studio.ui.signature_dialog import SignatureDialog
from pdf_studio.ui.digital_signature_dialog import DigitalSignatureDialog
from pdf_studio.ui.background_save import PdfSaveWorker
from pdf_studio.ui.password_dialog import PasswordDialog


def _localize_dialog_buttons(buttons):
    return localize_standard_buttons(buttons)


class PageThumbnailList(QListWidget):
    order_changed = Signal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.manual_reordering_enabled = False
        self._press_position = None
        self._dragged_items = None
        self._drop_target_item = None
        self._drop_after_target = False
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)

    def mouseMoveEvent(self, event):
        position = event.position().toPoint()
        if (self._press_position is not None and self._dragged_items
                and (position - self._press_position).manhattanLength()
                >= QApplication.startDragDistance()):
            row = self.indexAt(position).row()
            self._drop_target_item = self.item(row) if row >= 0 else None
            self._drop_after_target = bool(
                self._drop_target_item is not None
                and position.x() >= self.visualItemRect(
                    self._drop_target_item).center().x())
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.viewport().update()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event):
        self._press_position = None
        self._dragged_items = None
        super().mousePressEvent(event)
        if (event.button() == Qt.MouseButton.LeftButton
                and self.manual_reordering_enabled):
            position = event.position().toPoint()
            if self.indexAt(position).isValid():
                self._press_position = position
                self._dragged_items = list(self.selectedItems())

    def mouseReleaseEvent(self, event):
        dragged_items = self._dragged_items
        position = event.position().toPoint()
        is_drag = bool(self._press_position is not None and dragged_items
                       and (position - self._press_position).manhattanLength()
                       >= QApplication.startDragDistance())
        super().mouseReleaseEvent(event)
        if is_drag:
            self._clear_manual_drag()
            QTimer.singleShot(
                0, lambda: self._move_dragged_items(position, dragged_items))
            event.accept()
            return
        self._clear_manual_drag()

    def _clear_manual_drag(self):
        self._press_position = None
        self._dragged_items = None
        self._drop_target_item = None
        self._drop_after_target = False
        self.unsetCursor()
        self.viewport().update()

    def _move_dragged_items(self, position, dragged_items):
        dragged_items = sorted(
            (item for item in dragged_items if self.row(item) >= 0),
            key=self.row)
        if not dragged_items:
            return

        target_row = self.indexAt(position).row()
        target = self.item(target_row) if target_row >= 0 else None
        if target in dragged_items:
            return
        after_target = bool(
            target is not None
            and position.x() >= self.visualItemRect(target).center().x())

        selected_items = list(dragged_items)
        current_item = self.currentItem()
        old_order = [self.item(row) for row in range(self.count())]
        previous_signals_blocked = self.blockSignals(True)
        try:
            for item in reversed(dragged_items):
                self.takeItem(self.row(item))

            insert_row = self.count()
            if target is not None:
                insert_row = self.row(target) + int(after_target)
            for offset, item in enumerate(dragged_items):
                self.insertItem(insert_row + offset, item)

            for item in selected_items:
                if self.row(item) >= 0:
                    item.setSelected(True)
            if current_item is not None and self.row(current_item) >= 0:
                self.setCurrentItem(
                    current_item, QItemSelectionModel.SelectionFlag.NoUpdate)
        finally:
            self.blockSignals(previous_signals_blocked)

        new_order = [self.item(row) for row in range(self.count())]
        if new_order != old_order:
            self.order_changed.emit([
                self.item(row).data(Qt.ItemDataRole.UserRole)
                for row in range(self.count())])

    def dropEvent(self, event):
        super().dropEvent(event)
        if event.isAccepted():
            self.order_changed.emit([self.item(i).data(Qt.ItemDataRole.UserRole)
                                     for i in range(self.count())])


class WpsThumbnailDelegate(QStyledItemDelegate):
    """Paint thumbnails in the familiar page-card style without blue icon tint."""

    def paint(self, painter, option, index):
        painter.save()
        rect = option.rect.adjusted(4, 4, -4, -4)
        selected = bool(option.state & QStyle.StateFlag.State_Selected)
        icon = index.data(Qt.ItemDataRole.DecorationRole)
        icon_size = option.widget.iconSize() if option.widget else QSize(120, 160)
        icon_rect = rect.adjusted(14, 27, -14, -52)
        fitted = QSize(icon_size)
        if isinstance(icon, QIcon) and not icon.isNull():
            actual = icon.actualSize(icon_size)
            if not actual.isEmpty():
                fitted = actual
        fitted.scale(icon_rect.size(), Qt.AspectRatioMode.KeepAspectRatio)
        page_rect = QRectF(icon_rect.center().x() - fitted.width() / 2,
                           icon_rect.top(), fitted.width(), fitted.height())
        painter.fillRect(page_rect.adjusted(1, 1, 3, 3), QColor(0, 0, 0, 22))
        painter.fillRect(page_rect, Qt.GlobalColor.white)
        if isinstance(icon, QIcon):
            icon.paint(painter, page_rect.toRect(), Qt.AlignmentFlag.AlignCenter,
                       QIcon.Mode.Normal, QIcon.State.Off)
        drop_item = getattr(option.widget, "_drop_target_item", None)
        drop_target = bool(drop_item is not None
                           and option.widget.row(drop_item) == index.row())
        border = (QColor("#e52467") if selected else
                  QColor("#4387d4") if drop_target else QColor("#dfe3e8"))
        painter.setPen(QPen(border, 1.7 if selected or drop_target else .7))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(page_rect.adjusted(-1, -1, 1, 1))
        if drop_target:
            marker_x = (rect.right() - 3 if option.widget._drop_after_target
                        else rect.left() + 3)
            painter.setPen(QPen(QColor("#4387d4"), 3))
            painter.drawLine(marker_x, rect.top() + 8,
                             marker_x, rect.bottom() - 8)
        painter.setPen(QColor("#353a44"))
        painter.setFont(QFont(option.font))
        painter.drawText(rect.adjusted(4, 2, -4, -rect.height() + 23),
                         Qt.AlignmentFlag.AlignCenter,
                         index.data(Qt.ItemDataRole.DisplayRole) or "")
        painter.restore()

    def sizeHint(self, option, index):
        return QSize(180, 250)


class PagePlaceholder(QWidget):
    """Cheap continuous-mode page slot; a PageCanvas is created on demand."""

    def __init__(self, size, reading_theme="standard"):
        super().__init__()
        self._page_size = QSize(size)
        self.image = QPixmap()
        self.reading_theme = reading_theme if reading_theme in READING_THEMES else "standard"
        self.night_mode = self.reading_theme == "night"
        self.setFixedSize(self._page_size.width() + PageCanvas.MARGIN * 2,
                          self._page_size.height() + PageCanvas.MARGIN * 2)

    def page_origin(self):
        return QPoint(PageCanvas.MARGIN, PageCanvas.MARGIN)

    def set_night_mode(self, enabled):
        self.set_reading_theme("night" if enabled else "standard")

    def set_reading_theme(self, theme):
        if theme not in READING_THEMES:
            return False
        self.reading_theme = theme
        self.night_mode = theme == "night"
        self.update()
        return True

    def paintEvent(self, event):
        painter = QPainter(self)
        reading_style = READING_THEMES[self.reading_theme]
        painter.fillRect(self.rect(), QColor(reading_style["background"]))
        origin = self.page_origin()
        painter.fillRect(QRectF(origin.x(), origin.y(), self._page_size.width(), self._page_size.height()),
                         QColor(reading_style["page"]))


class RedactionPreviewDialog(QDialog):
    """Show the selected area and destructive result before removing content."""

    def __init__(self, parent, page_number, page_image, selected_rect, scale,
                 result_image=None):
        super().__init__(parent)
        self.setWindowTitle("核对涂黑区域")
        self.setStyleSheet("QDialog { background:#fff; } QLabel#dialogTitle { font-size:18px; font-weight:700; color:#202733; } QLabel#dialogHint { color:#687386; } QLabel#pagePreview { background:#edf0f4; border:1px solid #d8dee8; border-radius:7px; }")
        self.resize(790, 540)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(12)

        title = QLabel("确认要移除这块内容吗？")
        title.setObjectName("dialogTitle")
        root.addWidget(title)
        warning = QLabel(
            f"第 {page_number} 页。黑色区域内的文字和图像会从 PDF 中移除，"
            "相交的矢量图形也可能受影响。操作后可在当前会话撤销；保存后无法恢复。")
        warning.setWordWrap(True)
        warning.setObjectName("dialogHint")
        root.addWidget(warning)

        previews = QHBoxLayout()
        self.before_preview = QLabel()
        self.after_preview = QLabel()
        for caption, label in (("选区位置", self.before_preview),
                               ("涂黑效果", self.after_preview)):
            column = QVBoxLayout()
            column.addWidget(QLabel(caption))
            label.setObjectName("pagePreview")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setFixedSize(350, 270)
            column.addWidget(label)
            previews.addLayout(column)
        root.addLayout(previews)

        source = QPixmap(page_image)
        if source.isNull():
            source = QPixmap(350, 270)
            source.fill(QColor("white"))
        rect = pdf.Rect(selected_rect)
        overlay = QRectF(rect.x0 * scale, rect.y0 * scale,
                         rect.width * scale, rect.height * scale)
        before = QPixmap(source)
        painter = QPainter(before)
        painter.setPen(QPen(QColor("#cf2d69"), max(1.0, scale)))
        painter.setBrush(QColor(207, 45, 105, 62))
        painter.drawRect(overlay)
        painter.end()
        after = QPixmap(result_image) if result_image is not None else QPixmap(source)
        if result_image is None:
            painter = QPainter(after)
            painter.fillRect(overlay, QColor("#000000"))
            painter.setPen(QPen(QColor("#cf2d69"), max(1.0, scale)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(overlay)
            painter.end()
        for label, pixmap in ((self.before_preview, before),
                              (self.after_preview, after)):
            label.setPixmap(pixmap.scaled(
                label.size(), Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))

        self.buttons = _localize_dialog_buttons(QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("永久移除")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("返回调整")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setDefault(True)
        root.addWidget(self.buttons)


class TextObjectDialog(QDialog):
    def __init__(self, parent, span, document=None, page_number=0, span_index=0):
        super().__init__(parent)
        self.setWindowTitle("编辑 PDF 文字")
        self.resize(620, 470)
        self.document = document
        self.page_number, self.span_index = page_number, span_index
        self.color = QColor.fromRgb(span.get("color", 0))
        layout = QFormLayout(self)
        self.text = QLineEdit(span.get("text", ""))
        layout.addRow("文字", self.text)
        self.font_size = QDoubleSpinBox()
        self.font_size.setRange(4, 144)
        self.font_size.setDecimals(2)
        self.font_size.setValue(max(4, min(144, span.get("size", 12))))
        layout.addRow("字号（磅）", self.font_size)
        self.color_button = QPushButton(self._color_label())
        self.color_button.setStyleSheet(f"background:{self.color.name()}")
        self.color_button.clicked.connect(self.choose_color)
        layout.addRow("文字颜色", self.color_button)
        font = PdfDocument._font_resource(span.get("font", "helv"), int(span.get("flags", 0)))
        font_label = QLabel(f"原字体：{span.get('font', '')}    替代字体：{pdf.Font(font).name}")
        font_label.setWordWrap(True)
        layout.addRow(font_label)
        layout.addRow(QLabel("保留原基线和背景，单行文字必须放入原边界。清空内容可删除文字。"))
        layout.addRow(QLabel("局部预览显示页面正文；已有批注、链接和表单保留。"))
        previews = QHBoxLayout()
        self.before_preview, self.after_preview = QLabel(), QLabel()
        for title, label in (("修改前", self.before_preview), ("修改后", self.after_preview)):
            column = QVBoxLayout()
            column.addWidget(QLabel(title))
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setMinimumSize(270, 160)
            label.setStyleSheet("background:#edf0f4; border:1px solid #d8dee8")
            column.addWidget(label)
            previews.addLayout(column)
        layout.addRow(previews)
        self.validation = QLabel()
        self.validation.setWordWrap(True)
        layout.addRow(self.validation)
        self.buttons = _localize_dialog_buttons(QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel))
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addRow(self.buttons)
        self.preview_timer = QTimer(self)
        self.preview_timer.setSingleShot(True)
        self.preview_timer.setInterval(120)
        self.preview_timer.timeout.connect(self._preview)
        self.text.textChanged.connect(self._queue_preview)
        self.font_size.valueChanged.connect(self._queue_preview)
        self.finished.connect(self.preview_timer.stop)
        self._preview()

    def _queue_preview(self):
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(False)
        self.validation.setText("正在检查修改…")
        self.preview_timer.start()

    def _preview(self):
        if self.document is None:
            return True
        try:
            color = tuple(channel / 255 for channel in
                          (self.color.red(), self.color.green(), self.color.blue()))
            pixmaps = self.document.preview_text_span_replacement(
                self.page_number, self.span_index, self.text.text(), self.font_size.value(), color)
            for label, pixmap in zip((self.before_preview, self.after_preview), pixmaps):
                image = QImage(pixmap.samples_mv, pixmap.width, pixmap.height, pixmap.stride,
                               QImage.Format.Format_RGB888).copy()
                label.setPixmap(QPixmap.fromImage(image).scaled(
                    280, 160, Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation))
            self.validation.setText("预览通过；保存后可撤销。")
            valid = True
        except Exception as error:
            self.after_preview.clear()
            self.validation.setText(describe_error(error))
            valid = False
        self.buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(valid)
        return valid

    def accept(self):
        self.preview_timer.stop()
        if self._preview():
            super().accept()

    def _color_label(self):
        return f"{self.color.name().upper()}"

    def choose_color(self):
        color = QColorDialog.getColor(self.color, self, "选择文字颜色")
        if color.isValid():
            self.color = color
            self.color_button.setText(self._color_label())
            self.color_button.setStyleSheet(f"background:{color.name()}")
            self._queue_preview()


class ImageObjectDialog(QDialog):
    def __init__(self, parent, rect, rotation=0, opacity=1.0):
        super().__init__(parent)
        self.setWindowTitle("图片属性")
        self.resize(460, 420)
        self.rect = pdf.Rect(rect)
        layout = QFormLayout(self)
        self.fields = {}
        for key, label, value in (("x", "X 坐标", self.rect.x0), ("y", "Y 坐标", self.rect.y0),
                                  ("width", "宽度", self.rect.width), ("height", "高度", self.rect.height)):
            field = QDoubleSpinBox()
            field.setRange(.1 if key in {"width", "height"} else -100000, 100000)
            field.setDecimals(1)
            field.setValue(value)
            self.fields[key] = field
            layout.addRow(label, field)
        self.keep_aspect = QCheckBox("调整宽度或高度时保持图片比例")
        self.keep_aspect.setChecked(True)
        self._aspect_ratio = self.rect.width / self.rect.height if self.rect.height else 1
        self._updating_dimensions = False
        self.fields["width"].valueChanged.connect(self._width_changed)
        self.fields["height"].valueChanged.connect(self._height_changed)
        layout.addRow("尺寸比例", self.keep_aspect)
        self.rotation_field = QComboBox()
        self.rotation_field.addItems(["0°", "90°", "180°", "270°"])
        self._last_rotation = int(rotation) % 360
        self.rotation_field.setCurrentText(f"{self._last_rotation}°")
        self.rotation_field.currentTextChanged.connect(self._rotation_changed)
        layout.addRow("旋转：", self.rotation_field)
        self.opacity_field = QSpinBox()
        self.opacity_field.setRange(0, 100)
        self.opacity_field.setSuffix("%")
        self.opacity_field.setValue(round(float(opacity) * 100))
        layout.addRow("不透明度", self.opacity_field)
        crop_panel = QWidget()
        crop_layout = QFormLayout(crop_panel)
        self.crop_fields = {}
        for key, label in (("left", "左边"), ("top", "上边"),
                           ("right", "右边"), ("bottom", "下边")):
            field = QDoubleSpinBox()
            field.setRange(0, 49)
            field.setDecimals(1)
            field.setSingleStep(1)
            field.setSuffix("%")
            self.crop_fields[key] = field
            crop_layout.addRow(label, field)
        layout.addRow("裁剪图片边缘", crop_panel)
        layout.addRow(QLabel("裁剪从原图边缘按比例处理；修改尺寸会重新放置图片。"))
        buttons = _localize_dialog_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

    def _width_changed(self, width):
        if not self.keep_aspect.isChecked() or self._updating_dimensions:
            return
        self._updating_dimensions = True
        self.fields["height"].setValue(max(.1, width / self._aspect_ratio))
        self._updating_dimensions = False

    def _height_changed(self, height):
        if not self.keep_aspect.isChecked() or self._updating_dimensions:
            return
        self._updating_dimensions = True
        self.fields["width"].setValue(max(.1, height * self._aspect_ratio))
        self._updating_dimensions = False

    def _rotation_changed(self, text):
        rotation = int(text.rstrip("°"))
        if (rotation - self._last_rotation) % 180:
            x, y = self.fields["x"].value(), self.fields["y"].value()
            width, height = self.fields["width"].value(), self.fields["height"].value()
            self._updating_dimensions = True
            self.fields["width"].setValue(height)
            self.fields["height"].setValue(width)
            self.fields["x"].setValue(x + (width - height) / 2)
            self.fields["y"].setValue(y + (height - width) / 2)
            self._aspect_ratio = height / width if width else 1
            self._updating_dimensions = False
        self._last_rotation = rotation

    def values(self):
        x, y = self.fields["x"].value(), self.fields["y"].value()
        return pdf.Rect(x, y, x + self.fields["width"].value(), y + self.fields["height"].value())

    def rotation_value(self):
        return int(self.rotation_field.currentText().rstrip("°"))

    def opacity_value(self):
        return self.opacity_field.value() / 100

    def crop_margins(self):
        return tuple(self.crop_fields[key].value()
                     for key in ("left", "top", "right", "bottom"))


class SearchResultRow(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(9, 6, 9, 6)
        layout.setSpacing(2)
        self.heading = QLabel()
        self.heading.setStyleSheet("font-size:12px; font-weight:600; color:#384253;")
        self.excerpts = QLabel()
        self.excerpts.setWordWrap(True)
        self.excerpts.setStyleSheet("font-size:10px; color:#697487;")
        layout.addWidget(self.heading)
        layout.addWidget(self.excerpts)

    def set_result(self, page_number, count, excerpts):
        self.heading.setText(f"第 {page_number + 1} 页   ·   {count} 处")
        self.excerpts.setText("\n".join(excerpts))
        self.excerpts.setVisible(bool(excerpts))


class MainWindow(QMainWindow):
    TABS = ("开始", "插入", "编辑", "页面", "批注", "特色功能")


    def __init__(self):
        super().__init__()
        install_chinese_ui(QApplication.instance())
        self.setWindowIcon(application_icon())
        self.setWindowTitle("本地 PDF 编辑器")
        self.resize(1440, 930)
        self.setAcceptDrops(True)
        self.document = None
        self._recovery_original_path = None
        self.page_number = 0
        self.zoom = .95
        self.search_hits = {}
        self.annotations_visible = True
        self.reading_theme = "standard"
        self.night_mode = False
        self._reading_theme_actions = {}
        self._search_matches = []
        self._search_index = -1
        self._search_document = None
        self._search_query = ""
        self._search_result_query = ""
        self._search_match_case = False
        self._search_whole_words = False
        self._search_regex = False
        self._search_match_snippets = []
        self._search_result_rows = {}
        self._search_page = 0
        self._search_batch_size = 12
        self._selection_action = None
        self._selection_persistent = True
        self._tool_mode = "select"
        self._slideshow = False
        self._slideshow_chrome = None
        self._slideshow_previous_state = None
        self._mode_buttons = {"hand": [], "select": []}
        self._checkable_tools = []
        self._persistent_tool_states = []
        self._fullscreen_tool_buttons = []
        self._ribbon_tools = []
        self._sidebar_buttons = {}
        self._sidebar_panel = None
        self._last_actions_document = None
        self._last_signed_state = None
        self._signed_notice_for = None
        self._active_tool_label = None
        self._selected_text = ""
        self._selected_text_page = None
        self._speech_player = None
        self._speech_pages = []
        self._speech_index = 0
        self._active_text_annotation = None
        self._active_form_editor = None
        self._active_page_text = None
        self._active_page_text_page = None
        self._page_text_toolbar = None
        self._canvas_by_page = {}
        self._thumbnail_timer = QTimer(self)
        self._thumbnail_timer.setSingleShot(True)
        # Leave a short gap between raster jobs so input, painting and scroll
        # events get scheduled while a large document's thumbnails are loading.
        self._thumbnail_timer.setInterval(12)
        self._thumbnail_timer.timeout.connect(self._render_thumbnail_batch)
        self._thumbnail_pending = []
        self._thumbnail_batch_size = 2
        self._thumbnail_cache = OrderedDict()
        self._thumbnail_cache_costs = {}
        self._thumbnail_cache_bytes = 0
        self._thumbnail_cache_limit = 48 * 1024 * 1024
        self._page_group = []
        self._render_generation = 0
        self._navigation_generation = 0
        self._continuous_page_tops = []
        self._continuous_page_heights = []
        self._continuous_page_centers = []
        self._render_cache = OrderedDict()
        self._render_cache_bytes = 0
        self._render_cache_limit = 64 * 1024 * 1024
        self._render_cache_identity = None
        self._selected_tab = 0
        self._page_manager_active = False
        self._view_mode = "single"
        self._fit_mode = "page"
        self._fit_reference = None
        self._make_view()
        self._reading_state_timer = QTimer(self)
        self._reading_state_timer.setSingleShot(True)
        self._reading_state_timer.setInterval(350)
        self._reading_state_timer.timeout.connect(self._save_reading_state)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._search_batch)
        self.thumbnails.verticalScrollBar().valueChanged.connect(self._schedule_thumbnail_render)
        self.thumbnails.currentRowChanged.connect(lambda _row: self._schedule_thumbnail_render())
        self._make_menus()
        self._slideshow_shortcuts = []
        for sequence, direction in ((Qt.Key.Key_Right, 1), (Qt.Key.Key_Space, 1),
                                     (Qt.Key.Key_PageDown, 1), (Qt.Key.Key_Down, 1),
                                     (Qt.Key.Key_Left, -1), (Qt.Key.Key_PageUp, -1),
                                     (Qt.Key.Key_Up, -1)):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.setEnabled(False)
            shortcut.activated.connect(lambda step=direction: self._slideshow_step(step))
            self._slideshow_shortcuts.append(shortcut)
        for sequence, target in ((Qt.Key.Key_Home, 0), (Qt.Key.Key_End, -1)):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.setEnabled(False)
            shortcut.activated.connect(lambda page=target: self._slideshow_jump(page))
            self._slideshow_shortcuts.append(shortcut)
        self._escape_shortcut = QShortcut(QKeySequence(Qt.Key.Key_Escape), self)
        self._escape_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._escape_shortcut.activated.connect(self._handle_escape)
        self._zoom_shortcuts = []
        for standard_key, callback in (
                (QKeySequence.StandardKey.ZoomIn, self.zoom_in),
                (QKeySequence.StandardKey.ZoomOut, self.zoom_out)):
            shortcut = QShortcut(QKeySequence(standard_key), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(callback)
            self._zoom_shortcuts.append(shortcut)
        for sequence, callback in (("Ctrl+0", self.fit_page),
                                   ("Meta+0", self.fit_page),
                                   ("Ctrl+1", self.actual_size),
                                   ("Meta+1", self.actual_size)):
            shortcut = QShortcut(QKeySequence(sequence), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(callback)
            self._zoom_shortcuts.append(shortcut)
        self._recovery_timer = QTimer(self)
        self._recovery_timer.setInterval(60_000)
        self._recovery_timer.timeout.connect(self._write_recovery_snapshot)
        self._recovery_timer.start()
        self._refresh_actions()
        self.statusBar().hide()
        self._set_status("本地离线处理 · 文件不会上传")

    def _make_view(self):
        root = QWidget()
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        header = QWidget()
        self.app_header = header
        header.setObjectName("appHeader")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(18, 0, 18, 0)
        header_layout.setSpacing(8)
        self.file_menu_button = QPushButton("文件")
        self.file_menu_button.setObjectName("fileMenuButton")
        self.file_menu_button.clicked.connect(self._show_file_menu)
        header_layout.addWidget(self.file_menu_button)
        self.header_undo_button = None
        self.header_redo_button = None
        for label, callback in (("打开", self.open_pdf), ("保存", self.save_pdf),
                                ("打印", self.print_pdf), ("撤销", self.undo),
                                ("重做", self.redo)):
            button = QToolButton()
            button.setIcon(self._icon(label))
            button.setIconSize(QSize(21, 21))
            button.setToolTip(label)
            button.setObjectName("headerIcon")
            button.clicked.connect(callback)
            if label == "撤销":
                self.header_undo_button = button
            elif label == "重做":
                self.header_redo_button = button
            header_layout.addWidget(button)
        self.document_title = QLabel("未打开文档")
        self.document_title.setObjectName("documentTitle")
        self.document_title.setMaximumWidth(220)
        header_layout.addWidget(self.document_title)
        header_layout.addStretch(1)
        self.tab_bar = QTabBar()
        self.tab_bar.setObjectName("ribbonTabs")
        self.tab_bar.setExpanding(False)
        self.tab_bar.setDrawBase(False)
        for tab in self.TABS:
            self.tab_bar.addTab(tab)
        self.tab_bar.currentChanged.connect(self._switch_tab)
        header_layout.addWidget(self.tab_bar)
        header_layout.addStretch(1)
        root_layout.addWidget(header)

        self.ribbon_stack = QStackedWidget()
        self.ribbon_stack.setObjectName("ribbon")
        self._ribbons = []
        for index in range(len(self.TABS)):
            ribbon = QWidget()
            ribbon.setObjectName("ribbonPage")
            ribbon_layout = QHBoxLayout(ribbon)
            ribbon_layout.setContentsMargins(16, 7, 16, 7)
            ribbon_layout.setSpacing(6)
            self._build_ribbon(index, ribbon_layout)
            ribbon_layout.addStretch(1)
            self._ribbons.append(ribbon)
            ribbon_scroll = QScrollArea()
            ribbon_scroll.setObjectName("ribbonScroll")
            ribbon_scroll.setWidgetResizable(True)
            ribbon_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            ribbon_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            ribbon_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            ribbon_scroll.setWidget(ribbon)
            self.ribbon_stack.addWidget(ribbon_scroll)
        self.ribbon_stack.setFixedHeight(128)
        root_layout.addWidget(self.ribbon_stack)

        self.page_text_context = QWidget()
        self.page_text_context.setObjectName("pageTextContext")
        self.page_text_context.setStyleSheet(
            "QWidget#pageTextContext { background:#fff; border-bottom:1px solid #dfe3e9; }"
        )
        self.page_text_context_layout = QHBoxLayout(self.page_text_context)
        self.page_text_context_layout.setContentsMargins(0, 0, 0, 0)
        self.page_text_context_layout.setSpacing(0)
        self.page_text_scroll = QScrollArea()
        self.page_text_scroll.setWidgetResizable(True)
        self.page_text_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self.page_text_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.page_text_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.page_text_scroll.setFixedHeight(60)
        self.page_text_context_layout.addWidget(self.page_text_scroll)
        self.page_text_context.hide()
        root_layout.addWidget(self.page_text_context)

        body = QWidget()
        self.workspace_body = body
        body_layout = QHBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        self.side_rail = QWidget()
        self.side_rail.setObjectName("sideRail")
        rail = QVBoxLayout(self.side_rail)
        rail.setContentsMargins(4, 12, 4, 12)
        rail.setSpacing(8)
        self._sidebar_group = QButtonGroup(self)
        self._sidebar_group.setExclusive(True)
        for label in ("搜索", "书签", "缩略图", "批注", "附件"):
            b = QToolButton()
            b.setIcon(self._icon(label))
            b.setIconSize(QSize(25, 25))
            b.setText(label)
            b.setObjectName("sideNavButton")
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setAutoRaise(True)
            b.setFixedSize(60, 62)
            b.setToolTip(label)
            if label in ("搜索", "书签", "缩略图"):
                b.setCheckable(True)
                self._sidebar_group.addButton(b)
                self._sidebar_buttons[label] = b
            b.clicked.connect(lambda checked=False, text=label: self._set_sidebar(text))
            rail.addWidget(b)
        rail.addStretch(1)
        body_layout.addWidget(self.side_rail)

        self.thumbnails = PageThumbnailList()
        self.thumbnails.setObjectName("thumbnailList")
        self.thumbnails.setIconSize(QSize(120, 160))
        self.thumbnails.setViewMode(QListView.ViewMode.IconMode)
        self.thumbnails.setFlow(QListView.Flow.TopToBottom)
        self.thumbnails.setWrapping(False)
        self.thumbnails.setGridSize(QSize(180, 220))
        self.thumbnails.setWordWrap(True)
        self.thumbnails.setItemDelegate(WpsThumbnailDelegate(self.thumbnails))
        self.thumbnails.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.thumbnails.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.thumbnails.order_changed.connect(self._reorder_pages)
        self.thumbnails.currentRowChanged.connect(self.show_page)
        self.thumb_panel = QWidget()
        self.thumb_panel.setObjectName("thumbPanel")
        self.thumb_panel.setFixedWidth(252)
        thumb_layout = QVBoxLayout(self.thumb_panel)
        thumb_layout.setContentsMargins(10, 10, 10, 10)
        thumb_header = QHBoxLayout()
        self.sidebar_title = QLabel("缩略图")
        self.sidebar_title.setObjectName("sidebarTitle")
        thumb_header.addWidget(self.sidebar_title)
        thumb_header.addStretch(1)
        close_thumbs = QPushButton("×")
        close_thumbs.setFixedWidth(28)
        close_thumbs.clicked.connect(self._close_sidebar_panel)
        thumb_header.addWidget(close_thumbs)
        thumb_layout.addLayout(thumb_header)
        self.thumb_zoom = QSlider(Qt.Orientation.Horizontal)
        self.thumb_zoom.setRange(1, 10)
        self.thumb_zoom.setValue(3)
        self.thumb_zoom.valueChanged.connect(self._set_thumbnail_scale)
        thumb_layout.addWidget(self.thumb_zoom)
        self.thumb_zoom.hide()
        self.sidebar_stack = QStackedWidget()
        self.bookmarks = QListWidget()
        self.bookmarks.currentRowChanged.connect(self._navigate_bookmark)
        self.search_results_list = QListWidget()
        self.search_results_list.setObjectName("searchResultsList")
        self.search_results_list.itemClicked.connect(self._open_search_result_item)
        self.search_box = QLineEdit()
        self.search_box.setObjectName("searchBox")
        self.search_box.setPlaceholderText("输入关键词")
        self.search_box.setMinimumWidth(0)
        self.search_box.setFixedHeight(30)
        self.search_box.setToolTip("输入关键词，按回车或点击查找")
        self.search_box.setClearButtonEnabled(True)
        self.search_box.returnPressed.connect(self.search_text)
        self.search_box.textChanged.connect(self._search_box_text_changed)
        self.search_field = QWidget()
        self.search_field.setObjectName("searchField")
        self.search_field.setFixedHeight(36)
        search_field_layout = QHBoxLayout(self.search_field)
        search_field_layout.setContentsMargins(7, 2, 4, 2)
        search_field_layout.setSpacing(1)
        search_field_layout.addWidget(self.search_box, 1)
        self.search_case_toggle = QToolButton()
        self.search_case_toggle.setObjectName("searchCaseToggle")
        self.search_case_toggle.setText("Aa")
        self.search_case_toggle.setToolTip("区分大小写")
        self.search_case_toggle.setAccessibleName("区分大小写")
        self.search_case_toggle.setCheckable(True)
        self.search_case_toggle.setFixedSize(27, 25)
        self.search_word_toggle = QToolButton()
        self.search_word_toggle.setObjectName("searchWordToggle")
        self.search_word_toggle.setText("ab")
        self.search_word_toggle.setToolTip("全字匹配")
        self.search_word_toggle.setAccessibleName("全字匹配")
        self.search_word_toggle.setCheckable(True)
        self.search_word_toggle.setFixedSize(27, 25)
        self.search_regex_toggle = QToolButton()
        self.search_regex_toggle.setObjectName("searchRegexToggle")
        self.search_regex_toggle.setText(".*")
        self.search_regex_toggle.setToolTip("使用正则表达式")
        self.search_regex_toggle.setAccessibleName("使用正则表达式")
        self.search_regex_toggle.setCheckable(True)
        self.search_regex_toggle.setFixedSize(27, 25)
        for button in (self.search_case_toggle, self.search_word_toggle,
                       self.search_regex_toggle):
            search_field_layout.addWidget(button)
            button.toggled.connect(self._search_options_changed)
        self.search_previous = QToolButton()
        self.search_previous.setObjectName("searchNavButton")
        self.search_previous.setIcon(line_icon("search_previous"))
        self.search_previous.setIconSize(QSize(22, 22))
        self.search_previous.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.search_previous.setToolTip("上一处")
        self.search_previous.setAccessibleName("上一处")
        self.search_previous.setFixedSize(28, 28)
        self.search_previous.setEnabled(False)
        self.search_previous.clicked.connect(lambda: self.step_search(-1))
        self.search_next = QToolButton()
        self.search_next.setObjectName("searchNavButton")
        self.search_next.setIcon(line_icon("search_next"))
        self.search_next.setIconSize(QSize(22, 22))
        self.search_next.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.search_next.setToolTip("下一处")
        self.search_next.setAccessibleName("下一处")
        self.search_next.setFixedSize(28, 28)
        self.search_next.setEnabled(False)
        self.search_next.clicked.connect(lambda: self.step_search(1))
        self.search_cancel_button = QToolButton()
        self.search_cancel_button.setText("×")
        self.search_cancel_button.setToolTip("取消当前搜索")
        self.search_cancel_button.setAccessibleName("取消当前搜索")
        self.search_cancel_button.setFixedSize(28, 28)
        self.search_cancel_button.clicked.connect(self.cancel_search)
        self.search_cancel_button.hide()
        self.search_count = QLabel("")
        self.search_count.setObjectName("searchCount")
        self.search_count.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.search_count.setWordWrap(False)
        self.search_count.setFixedHeight(22)
        self.search_count.hide()
        self.search_controls = QWidget()
        self.search_controls.setObjectName("searchControls")
        controls_policy = self.search_controls.sizePolicy()
        controls_policy.setVerticalPolicy(QSizePolicy.Policy.Fixed)
        self.search_controls.setSizePolicy(controls_policy)
        search_controls_layout = QVBoxLayout(self.search_controls)
        search_controls_layout.setContentsMargins(0, 0, 0, 0)
        search_controls_layout.setSpacing(5)
        search_input_row = QHBoxLayout()
        search_input_row.setContentsMargins(0, 0, 0, 0)
        search_input_row.setSpacing(6)
        search_input_row.addWidget(self.search_field, 1)
        self.search_action_button = QPushButton("查找")
        self.search_action_button.setObjectName("searchAction")
        self.search_action_button.setFixedSize(52, 36)
        self.search_action_button.clicked.connect(self.search_text)
        search_input_row.addWidget(self.search_action_button)
        search_actions_row = QHBoxLayout()
        search_actions_row.setContentsMargins(0, 0, 0, 0)
        search_actions_row.setSpacing(6)
        search_actions_row.addStretch(1)
        search_actions_row.addWidget(self.search_previous)
        search_actions_row.addWidget(self.search_next)
        search_actions_row.addStretch(1)
        search_status_row = QHBoxLayout()
        search_status_row.setContentsMargins(0, 0, 0, 0)
        search_status_row.setSpacing(6)
        search_status_row.addWidget(self.search_count, 1)
        search_status_row.addWidget(self.search_cancel_button)
        search_controls_layout.addLayout(search_input_row)
        search_controls_layout.addLayout(search_actions_row)
        search_controls_layout.addLayout(search_status_row)
        self.search_panel = QWidget()
        self.search_panel.setObjectName("searchPanel")
        search_panel_layout = QVBoxLayout(self.search_panel)
        search_panel_layout.setContentsMargins(0, 0, 0, 0)
        search_panel_layout.setSpacing(8)
        search_panel_layout.addWidget(self.search_controls)
        search_panel_layout.addWidget(self.search_results_list, 1)
        self.sidebar_stack.addWidget(self.thumbnails)
        self.sidebar_stack.addWidget(self.bookmarks)
        self.sidebar_stack.addWidget(self.search_panel)
        thumb_layout.addWidget(self.sidebar_stack, 1)
        self.bookmark_actions = QWidget()
        bookmark_actions = QHBoxLayout(self.bookmark_actions)
        bookmark_actions.setContentsMargins(0, 0, 0, 0)
        bookmark_actions.addWidget(QPushButton("添加书签", clicked=self.add_bookmark))
        bookmark_actions.addWidget(QPushButton("删除书签", clicked=self.delete_bookmark))
        thumb_layout.addWidget(self.bookmark_actions)
        self.bookmark_actions.hide()
        self.thumb_panel.setVisible(False)
        body_layout.addWidget(self.thumb_panel)

        self.scroll = ReadingScrollArea()
        self.scroll.setObjectName("documentViewport")
        self.scroll.setWidgetResizable(True)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.scroll.turn_requested.connect(self._turn_by)
        self.scroll.zoom_requested.connect(self._zoom_from_gesture)
        self.scroll.viewport_resized.connect(self._on_viewport_resize)
        self.scroll.user_scrolling.connect(self._cancel_pending_navigation)
        self.scroll.verticalScrollBar().valueChanged.connect(self._continuous_scrolled)
        self.scroll.verticalScrollBar().sliderPressed.connect(self._cancel_pending_navigation)
        self._continuous_render_timer = QTimer(self)
        self._continuous_render_timer.setSingleShot(True)
        self._continuous_render_timer.setInterval(32)
        self._continuous_render_timer.timeout.connect(self._render_visible_pages)
        self._page_prefetch_timer = QTimer(self)
        self._page_prefetch_timer.setSingleShot(True)
        self._page_prefetch_timer.setInterval(180)
        self._page_prefetch_timer.timeout.connect(self._prefetch_single_page_neighbors)
        self._resize_timer = QTimer(self)
        self._resize_timer.setSingleShot(True)
        self._resize_timer.setInterval(60)
        self._resize_timer.timeout.connect(self._reading_resized)
        self.canvas = PageCanvas()
        self.scroll.watch_zoom_target(self.canvas)
        self.canvas.setCursor(Qt.CursorShape.PointingHandCursor)
        self.canvas.open_requested.connect(self.open_pdf)
        self.page_host = QWidget()
        self.page_layout = QVBoxLayout(self.page_host)
        self.page_layout.setContentsMargins(0, 0, 0, 0)
        self.page_layout.setSpacing(20)
        self.page_layout.addWidget(self.canvas, 0, Qt.AlignmentFlag.AlignHCenter)
        self.page_layout.addStretch(1)
        self.scroll.setWidget(self.page_host)
        self.center_stack = QStackedWidget()
        self.center_stack.addWidget(self.scroll)
        self._make_page_manager()
        self.center_stack.addWidget(self.page_manager_panel)
        body_layout.addWidget(self.center_stack, 1)
        root_layout.addWidget(body, 1)
        self._slideshow_bar = QWidget()
        self._slideshow_bar.setObjectName("slideshowBar")
        playback_layout = QHBoxLayout(self._slideshow_bar)
        playback_layout.setContentsMargins(18, 8, 18, 8)
        playback_layout.setSpacing(12)
        self._slideshow_previous_button = QPushButton("上一页")
        self._slideshow_previous_button.setObjectName("slideshowControl")
        self._slideshow_previous_button.clicked.connect(
            lambda: self._slideshow_step(-1))
        playback_layout.addWidget(self._slideshow_previous_button)
        self._slideshow_page_label = QLabel("1 / 1")
        self._slideshow_page_label.setObjectName("slideshowPageCount")
        self._slideshow_page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._slideshow_page_label.setMinimumWidth(110)
        playback_layout.addWidget(self._slideshow_page_label)
        self._slideshow_next_button = QPushButton("下一页")
        self._slideshow_next_button.setObjectName("slideshowControl")
        self._slideshow_next_button.clicked.connect(
            lambda: self._slideshow_step(1))
        playback_layout.addWidget(self._slideshow_next_button)
        playback_layout.addStretch(1)
        self._slideshow_exit_button = QPushButton("退出播放  Esc")
        self._slideshow_exit_button.setObjectName("slideshowExit")
        self._slideshow_exit_button.clicked.connect(self._stop_slideshow)
        playback_layout.addWidget(self._slideshow_exit_button)
        self._slideshow_bar.hide()
        root_layout.addWidget(self._slideshow_bar)

        footer = QWidget()
        self.standard_footer = footer
        footer.setObjectName("statusStrip")
        footer_layout = QHBoxLayout(footer)
        footer_layout.setContentsMargins(12, 4, 12, 4)
        self.footer_page = QLineEdit()
        self.footer_page.setFixedWidth(74)
        self.footer_page.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.footer_page.setPlaceholderText("页码")
        self.footer_page.returnPressed.connect(self.goto_page)
        self.footer_count = QLabel("/ 0")
        self.first_page_button = self._icon_button(
            "first", "第一页", lambda: self.show_page(0))
        footer_layout.addWidget(self.first_page_button)
        self.previous_page_button = self._icon_button(
            "previous", "上一页", lambda: self._turn_by(-1))
        footer_layout.addWidget(self.previous_page_button)
        footer_layout.addWidget(self.footer_page)
        footer_layout.addWidget(self.footer_count)
        self.next_page_button = self._icon_button(
            "next", "下一页", lambda: self._turn_by(1))
        footer_layout.addWidget(self.next_page_button)
        self.last_page_button = self._icon_button(
            "last", "最后一页", self.last_page)
        footer_layout.addWidget(self.last_page_button)
        footer_layout.addSpacing(20)
        self.local_badge = QLabel("● 本地离线")
        self.local_badge.setObjectName("localBadge")
        footer_layout.addWidget(self.local_badge)
        self.status_message = QLabel("文件不会上传")
        self.status_message.setObjectName("statusMessage")
        footer_layout.addWidget(self.status_message)
        footer_layout.addStretch(1)
        footer_layout.addWidget(QLabel("视图"))
        self.view_combo = QComboBox()
        self.view_combo.addItems(["单页", "连续阅读", "双页"])
        self.view_combo.currentIndexChanged.connect(self._change_view_mode)
        footer_layout.addWidget(self.view_combo)
        self.zoom_label = QLabel("95%")
        self.zoom_label.setFixedWidth(48)
        footer_layout.addWidget(self.zoom_label)
        zoom_out_button = self._icon_button("minus", "缩小", self.zoom_out)
        zoom_out_key = QKeySequence(QKeySequence.StandardKey.ZoomOut).toString(
            QKeySequence.SequenceFormat.NativeText)
        zoom_out_button.setToolTip(f"缩小（{zoom_out_key}）")
        footer_layout.addWidget(zoom_out_button)
        self.zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.zoom_slider.setRange(25, 400)
        self.zoom_slider.setValue(95)
        self.zoom_slider.setFixedWidth(150)
        self.zoom_slider.valueChanged.connect(lambda value: self.set_zoom(value / 100, update_slider=False))
        footer_layout.addWidget(self.zoom_slider)
        zoom_in_button = self._icon_button("plus", "放大", self.zoom_in)
        zoom_in_key = QKeySequence(QKeySequence.StandardKey.ZoomIn).toString(
            QKeySequence.SequenceFormat.NativeText)
        zoom_in_button.setToolTip(f"放大（{zoom_in_key}）")
        footer_layout.addWidget(zoom_in_button)
        self.zoom_slider.setToolTip(
            "拖动调整缩放；也可用系统放大/缩小快捷键、Ctrl/Command+滚轮或触控板捏合")
        self.fullscreen_button = self._icon_button(
            "fullscreen", "全屏", self.toggle_fullscreen)
        self.fullscreen_button.setCheckable(True)
        self._fullscreen_tool_buttons.append(self.fullscreen_button)
        footer_layout.addWidget(self.fullscreen_button)
        root_layout.addWidget(footer)
        self.setCentralWidget(root)
        self._sync_fullscreen_controls()

        self.page_input = self.footer_page
        self.page_status = self.footer_count

        self.setStyleSheet("""
            QMainWindow { background:#eef0f3; }
            QWidget#appHeader { background:#ffffff; border-bottom:1px solid #e1e4e9; min-height:50px; }
            QLabel#documentTitle { color:#4d5665; padding-left:10px; font-size:12px; }
            QWidget#ribbon { background:#ffffff; border-bottom:1px solid #dfe3e9; }
            QWidget#ribbonPage { background:#ffffff; }
            QTabBar#ribbonTabs::tab { color:#697487; padding:14px 16px 12px; margin:0 1px; border-bottom:3px solid transparent; font-size:13px; }
            QTabBar#ribbonTabs::tab:selected { color:#d8175b; border-bottom:3px solid #e52467; font-weight:600; }
            QPushButton#fileMenuButton { border:0; border-radius:6px; color:#303846; font-size:14px; font-weight:600; padding:7px 10px; }
            QPushButton#fileMenuButton:hover { background:#f6eaf0; color:#d8175b; }
            QToolButton#headerIcon { border:0; border-radius:6px; color:#4b5667; min-width:30px; min-height:30px; padding:5px; }
            QToolButton#headerIcon:hover, QToolButton:hover { background:#f5f6f8; }
            QToolButton { border:0; border-radius:6px; padding:4px; color:#303846; font-size:12px; }
            QToolButton#ribbonTool { min-width:64px; min-height:70px; padding:5px 7px; border-radius:7px; }
            QToolButton#ribbonTool::menu-indicator { image:none; width:0px; height:0px; }
            QToolButton:hover { background:#f2f4f7; }
            QToolButton:checked { background:#fbe8ef; color:#d8175b; }
            QToolButton#sideNavButton { min-width:60px; max-width:60px; min-height:62px; max-height:62px; padding:4px 2px; border-radius:8px; font-size:11px; }
            QToolButton#sideNavButton:checked { background:#fbe8ef; color:#d8175b; border-left:3px solid #e52467; }
            QWidget#slideshowBar { background:#242830; border-top:1px solid #3c414b; }
            QLabel#slideshowPageCount { color:#f4f5f7; font-size:13px; font-weight:600; }
            QPushButton#slideshowControl { color:#f4f5f7; background:#363b45; border:1px solid #4c535f; border-radius:6px; padding:7px 14px; min-width:72px; }
            QPushButton#slideshowControl:hover { background:#4b515d; }
            QPushButton#slideshowControl:disabled { color:#777d87; background:#2b2f36; }
            QPushButton#slideshowExit { color:#ffffff; background:#d8175b; border:1px solid #e52467; border-radius:6px; padding:7px 14px; }
            QPushButton#slideshowExit:hover { background:#bd124d; }
            QToolButton#footerIcon { min-width:32px; max-width:32px; min-height:28px; max-height:28px; padding:2px; border-radius:5px; }
            QWidget#sideRail { background:#f8f9fb; border-right:1px solid #dfe3e8; min-width:68px; max-width:68px; }
            QPushButton#railButton { border:0; border-radius:7px; min-height:52px; color:#697487; font-size:11px; }
            QPushButton#railButton:hover { background:#f1f3f6; color:#d8175b; }
            QWidget#thumbPanel { background:#f8f9fb; border-right:1px solid #dfe3e8; }
            QLabel#sidebarTitle { color:#303846; font-size:14px; font-weight:600; padding:3px 0; }
            QWidget#searchPanel { background:#f8f9fb; }
            QWidget#searchField { border:1px solid #d7dce4; border-radius:6px; background:#ffffff; }
            QLineEdit#searchBox { padding:3px 2px; border:0; border-radius:0; background:transparent; }
            QToolButton#searchCaseToggle, QToolButton#searchWordToggle, QToolButton#searchRegexToggle { padding:0; border:0; border-radius:4px; color:#697487; font-size:11px; font-weight:600; }
            QToolButton#searchNavButton { padding:0; }
            QToolButton#searchCaseToggle:hover, QToolButton#searchWordToggle:hover, QToolButton#searchRegexToggle:hover { background:#f1f3f6; }
            QToolButton#searchCaseToggle:checked, QToolButton#searchWordToggle:checked, QToolButton#searchRegexToggle:checked { background:#fbe8ef; color:#d8175b; }
            QLabel#searchCount { color:#697487; font-size:11px; min-height:22px; max-height:22px; }
            QPushButton#searchAction { border:0; border-radius:6px; background:#e52467; color:#ffffff; font-weight:600; }
            QPushButton#searchAction:hover { background:#cc1d59; }
            QPushButton#searchAction:disabled { background:#d7dce4; color:#697487; }
            QListWidget#searchResultsList { background:#ffffff; border:0; }
            QListWidget#searchResultsList::item { margin:3px 1px; padding:0; border-radius:6px; color:#384253; }
            QListWidget#searchResultsList::item:selected { background:#fbe8ef; color:#c91654; }
            QListWidget#thumbnailList { background:#f8f9fb; border:0; border-right:1px solid #dfe3e8; }
            QListWidget#thumbnailList::item { margin:7px 9px; padding:8px; border-radius:7px; }
            QListWidget#thumbnailList::item:selected { background:transparent; color:#303846; }
            QScrollArea#ribbonScroll { background:#ffffff; border:0; }
            QScrollArea#documentViewport { background:#eef0f3; border:0; }
            QWidget#statusStrip { background:#ffffff; border-top:1px solid #dfe3e8; }
            QLabel#localBadge { color:#43894e; padding:0 12px; }
            QLabel#statusMessage { color:#697487; padding:0 8px; }
            QLineEdit { border:1px solid #d8dde5; border-radius:6px; background:#fbfcfe; padding:6px 9px; color:#303846; }
            QLineEdit:focus { border:1px solid #e52467; background:#ffffff; }
            QWidget#pageManagerPanel { background:#eef0f3; }
            QLabel#pageManagerTitle { color:#3d4757; font-size:15px; font-weight:600; }
            QLabel#pageManagerHint { color:#9aa2af; font-size:11px; }
            QListWidget#pageManagerList { background:#eef0f3; border:0; padding:18px 8px 30px; }
            QListWidget#pageManagerList::item { margin:10px 12px; padding:10px; border-radius:7px; }
            QListWidget#pageManagerList::item:selected { background:transparent; color:#303846; }
        """)

    def _make_page_manager(self):
        self.page_manager_panel = QWidget()
        self.page_manager_panel.setObjectName("pageManagerPanel")
        layout = QVBoxLayout(self.page_manager_panel)
        layout.setContentsMargins(28, 18, 28, 18)
        layout.setSpacing(10)
        heading = QHBoxLayout()
        self.page_manager_title = QLabel("页面整理")
        self.page_manager_title.setObjectName("pageManagerTitle")
        heading.addWidget(self.page_manager_title)
        heading.addStretch(1)
        self.page_manager_hint = QLabel("可拖动调整页面顺序，按住 ⌘ 或 ⇧ 键多选")
        self.page_manager_hint.setObjectName("pageManagerHint")
        self.page_manager_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addLayout(heading)
        layout.addWidget(self.page_manager_hint)
        self.page_manager_list = PageThumbnailList()
        self.page_manager_list.setObjectName("pageManagerList")
        self.page_manager_list.setViewMode(QListView.ViewMode.IconMode)
        self.page_manager_list.setFlow(QListView.Flow.LeftToRight)
        self.page_manager_list.setWrapping(True)
        self.page_manager_list.setResizeMode(QListView.ResizeMode.Adjust)
        self.page_manager_list.setMovement(QListView.Movement.Static)
        self.page_manager_list.setIconSize(QSize(150, 195))
        self.page_manager_list.setGridSize(QSize(190, 260))
        self.page_manager_list.setWordWrap(True)
        self.page_manager_list.setItemDelegate(WpsThumbnailDelegate(self.page_manager_list))
        self.page_manager_list.manual_reordering_enabled = True
        self.page_manager_list.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.page_manager_list.setDragDropMode(QAbstractItemView.DragDropMode.NoDragDrop)
        self.page_manager_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.page_manager_list.customContextMenuRequested.connect(
            self._show_page_manager_context_menu)
        self.page_manager_list.itemDoubleClicked.connect(lambda item: self._open_page_from_manager(item))
        self.page_manager_list.currentRowChanged.connect(self._page_manager_selection_changed)
        self.page_manager_list.order_changed.connect(self._reorder_pages)
        self.page_manager_list.verticalScrollBar().valueChanged.connect(self._schedule_page_manager_render)
        layout.addWidget(self.page_manager_list, 1)

    def _open_page_from_manager(self, item):
        number = item.data(Qt.ItemDataRole.UserRole)
        if number is None:
            return
        self.page_number = int(number)
        self._switch_tab(0)

    def _page_manager_context_menu_for_row(self, row):
        if not self.document or not 0 <= row < self.page_manager_list.count():
            return None
        item = self.page_manager_list.item(row)
        if not item.isSelected():
            self.page_manager_list.clearSelection()
            self.page_manager_list.setCurrentRow(row)
            item.setSelected(True)
        else:
            self.page_manager_list.setCurrentItem(
                item, QItemSelectionModel.SelectionFlag.NoUpdate)
        menu = QMenu(self)
        menu.addAction("返回阅读", lambda: self._open_page_from_manager(item))
        if self.document.is_signed:
            return menu
        menu.addSeparator()
        menu.addAction("向左旋转", lambda: self.rotate(-90))
        menu.addAction("向右旋转", lambda: self.rotate(90))
        menu.addSeparator()
        menu.addAction("插入空白页", self.insert_blank)
        menu.addAction("导入页面", self.insert_pdf)
        menu.addAction("提取页面", self.extract_pages)
        menu.addAction("替换页面", self.replace_page)
        menu.addAction("删除页面", self.delete_pages)
        return menu

    def _show_page_manager_context_menu(self, position):
        row = self.page_manager_list.indexAt(position).row()
        menu = self._page_manager_context_menu_for_row(row)
        if menu is not None:
            menu.exec(self.page_manager_list.viewport().mapToGlobal(position))

    def _page_manager_selection_changed(self, row):
        if row >= 0 and self.document and row < self.document.page_count:
            self.page_number = row
            self.page_manager_title.setText(f"页面整理  ·  已选第 {row + 1} 页")

    def _refresh_page_manager(self):
        if not hasattr(self, "page_manager_list"):
            return
        self.page_manager_list.setUpdatesEnabled(False)
        self.page_manager_list.blockSignals(True)
        try:
            self.page_manager_list.clear()
            if self.document:
                for index in range(self.document.page_count):
                    item = QListWidgetItem(f"第 {index + 1} 页")
                    item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
                    item.setData(Qt.ItemDataRole.UserRole, index)
                    icon = self._cached_thumbnail(index)
                    if icon:
                        item.setIcon(icon)
                    self.page_manager_list.addItem(item)
            self.page_manager_list.setCurrentRow(self.page_number)
        finally:
            self.page_manager_list.blockSignals(False)
            self.page_manager_list.setUpdatesEnabled(True)
        self._schedule_page_manager_render()

    def _schedule_page_manager_render(self):
        if not self._page_manager_active or not self.document or not self.page_manager_list.count():
            return
        viewport = self.page_manager_list.viewport()
        top = self.page_manager_list.indexAt(QPoint(8, 8)).row()
        bottom = self.page_manager_list.indexAt(QPoint(max(8, viewport.width() - 8), max(8, viewport.height() - 8))).row()
        if top < 0:
            top = max(0, self.page_manager_list.currentRow())
        if bottom < 0:
            bottom = min(self.page_manager_list.count() - 1, top + 12)
        current = self.page_manager_list.currentRow()
        pending = [i for i in range(max(0, top - 6), min(self.page_manager_list.count(), bottom + 7))
                   if i not in self._thumbnail_cache]
        pending.sort(key=lambda i: (0 if i == current else 1, abs(i - current)))
        self._thumbnail_pending = pending
        if pending and not self._thumbnail_timer.isActive():
            self._thumbnail_timer.start()

    def _make_menus(self):
        for title, shortcut, handler in (("新建 PDF", QKeySequence.StandardKey.New, self.new_pdf),
                                         ("打开", QKeySequence.StandardKey.Open, self.open_pdf),
                                         ("保存", QKeySequence.StandardKey.Save, self.save_pdf),
                                         ("另存为", QKeySequence.StandardKey.SaveAs, self.save_as),
                                         ("复制", QKeySequence.StandardKey.Copy, self.copy_selection),
                                         ("撤销", QKeySequence.StandardKey.Undo, self.undo),
                                         ("重做", QKeySequence.StandardKey.Redo, self.redo)):
            action = QAction(title, self)
            if title == "新建 PDF":
                action.setIcon(line_icon("新建 PDF"))
            action.setShortcut(shortcut)
            action.triggered.connect(handler)
            self.addAction(action)
            if title == "新建 PDF":
                self.action_new_pdf = action
            if title in ("撤销", "重做"):
                setattr(self, "action_undo" if title == "撤销" else "action_redo", action)

    def _tool(self, layout, glyph, label, callback, checkable=False,
              state_getter=None, tool_key=None):
        tool_key = tool_key or label
        button = QToolButton()
        button.setObjectName("ribbonTool")
        button.setIcon(self._icon(label))
        button.setIconSize(QSize(36, 36))
        button.setText(label)
        button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
        button.setCheckable(checkable or state_getter is not None)
        if state_getter is not None:
            button.setChecked(bool(state_getter()))
        button.setProperty("toolStateKey", tool_key)
        button.clicked.connect(lambda checked=False, b=button, cb=callback,
                               state=state_getter, key=tool_key:
                               self._activate_tool(b, cb, checkable, state, key))
        self._ribbon_tools.append((button, label))
        layout.addWidget(button)
        if label in ("手型", "选择"):
            mode = "hand" if label == "手型" else "select"
            self._mode_buttons[mode].append(button)
            if mode == "hand" and not hasattr(self, "hand_button"):
                self.hand_button = button
            if mode == "select" and not hasattr(self, "select_button"):
                self.select_button = button
        elif state_getter is not None:
            self._persistent_tool_states.append((button, state_getter))
        elif checkable:
            self._checkable_tools.append(button)
        return button

    def _sync_persistent_tool_states(self):
        for button, state_getter in self._persistent_tool_states:
            button.setChecked(bool(state_getter()))
        self._sync_fullscreen_controls()

    def _sync_fullscreen_controls(self):
        fullscreen = self.isFullScreen()
        tooltip = "退出全屏" if fullscreen else "进入全屏"
        for button in getattr(self, "_fullscreen_tool_buttons", ()):
            button.setChecked(fullscreen)
            button.setToolTip(tooltip)

    def _sync_canvas_tool_states(self):
        for button in self._mode_buttons["hand"]:
            button.setChecked(self._tool_mode == "hand")
        for button in self._mode_buttons["select"]:
            button.setChecked(self._tool_mode in ("select", "region"))
        for button in self._checkable_tools:
            button.setChecked(button.property("toolStateKey") == self._active_tool_label)

    def _activate_tool(self, button, callback, checkable, state_getter=None, tool_key=None):
        label = button.text()
        if state_getter is not None:
            callback()
            self._sync_persistent_tool_states()
            return
        if label in ("手型", "选择"):
            callback()
            self._sync_canvas_tool_states()
            return
        tool_key = tool_key or label
        if checkable and not button.isChecked() and self._active_tool_label == tool_key:
            if not self._resolve_pending_inline_edits():
                self._sync_canvas_tool_states()
                return
            self.cancel_tool()
            self._sync_canvas_tool_states()
            return
        previous_tool = self._active_tool_label
        previous_mode = self._tool_mode
        previous_selection_action = self._selection_action
        if checkable:
            if self.document is None:
                self._need_document()
                self._sync_canvas_tool_states()
                return
            if self._active_tool_label != tool_key and not self._resolve_pending_inline_edits():
                self._sync_canvas_tool_states()
                return
            self._active_tool_label = tool_key
        result = callback()
        if result is False:
            self._active_tool_label = previous_tool
        elif not checkable and (
                self._tool_mode != previous_mode
                or self._selection_action is not previous_selection_action):
            self._active_tool_label = None
        self._sync_canvas_tool_states()

    def _icon_button(self, key, label, callback):
        button = QToolButton()
        button.setObjectName("footerIcon")
        button.setIcon(self._icon(key))
        button.setIconSize(QSize(19, 19))
        button.setToolTip(label)
        button.clicked.connect(callback)
        return button

    @staticmethod
    def _icon(name):
        return line_icon(name)

    def _group(self, layout, title):
        wrapper = QWidget()
        group_layout = QVBoxLayout(wrapper)
        group_layout.setContentsMargins(4, 0, 4, 0)
        group_layout.setSpacing(2)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        group_layout.addLayout(row)
        caption = QLabel(title)
        caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
        caption.setStyleSheet("color:#808691;font-size:10px")
        group_layout.addWidget(caption)
        layout.addWidget(wrapper, 0, Qt.AlignmentFlag.AlignTop)
        sep = QWidget()
        sep.setFixedWidth(1)
        sep.setStyleSheet("background:#e4e4e4")
        layout.addWidget(sep)
        return row

    def _add_reading_theme_tool(self, layout):
        button = self._tool(
            layout, "☾", "阅读模式", lambda: button.showMenu(),
            state_getter=lambda: self.reading_theme != "standard")
        button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu = QMenu(button)
        menu.setObjectName("readingThemeMenu")
        menu.setMinimumWidth(216)
        self._reading_theme_actions = {}
        for theme, style in READING_THEMES.items():
            if theme == "night":
                menu.addSeparator()
            action = QAction(style["label"], menu)
            action.setIcon(self._reading_theme_swatch(
                style["page"], theme == self.reading_theme))
            action.setIconVisibleInMenu(True)
            action.setCheckable(True)
            action.setChecked(theme == self.reading_theme)
            action.triggered.connect(
                lambda checked=False, value=theme: self.set_reading_theme(value))
            menu.addAction(action)
            self._reading_theme_actions[theme] = action
        button.setMenu(menu)
        button.setToolTip(f"阅读模式：{READING_THEMES[self.reading_theme]['label']}")
        self.reading_theme_button = button
        return button

    @staticmethod
    def _reading_theme_swatch(color, selected=False):
        pixmap = QPixmap(18, 18)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor("#e52467" if selected else "#cbd2dc"),
                            1.5 if selected else 1))
        painter.setBrush(QColor(color))
        painter.drawEllipse(QRectF(1, 1, 16, 16))
        if selected:
            check_color = QColor("#ffffff" if QColor(color).lightness() < 115
                                else "#d8175b")
            painter.setPen(QPen(check_color, 1.7, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            painter.drawLine(5, 9, 8, 12)
            painter.drawLine(8, 12, 13, 6)
        painter.end()
        return QIcon(pixmap)

    def _build_ribbon(self, index, layout):
        row = self._group(layout, "模式")
        self._tool(row, "✋", "手型", lambda: self.set_canvas_mode("hand"), True)
        select = self._tool(row, "↖", "选择", lambda: self.set_canvas_mode("select"), True)
        select.setChecked(True)
        if index == 0:
            row = self._group(layout, "文件")
            self._tool(row, "", "新建 PDF", self.new_pdf)
            self._tool(row, "▧", "打开文件", self.open_pdf)
            self._tool(row, "▣", "保存", self.save_pdf)
            self._tool(row, "⎙", "打印", self.print_pdf)
            self._tool(row, "▶", "播放", self.toggle_slideshow,
                       state_getter=lambda: self._slideshow)
            self._add_reading_theme_tool(row)
            row = self._group(layout, "阅读")
            self._tool(row, "⤢", "适合页面", self.fit_page,
                       state_getter=lambda: self._fit_mode == "page")
            self._tool(row, "↔", "适合宽度", self.fit_width,
                       state_getter=lambda: self._fit_mode == "width")
            self._tool(row, "1:1", "实际大小", self.actual_size,
                       state_getter=lambda: self._fit_mode is None
                       and abs(self.zoom - 1.0) < 1e-6)
            self._tool(row, "↻", "旋转文档", lambda: self.rotate(90))
            row = self._group(layout, "页面")
            self._tool(row, "▯", "单页", lambda: self.set_view_mode("single"),
                       state_getter=lambda: self._view_mode == "single")
            self._tool(row, "▯▯", "双页", lambda: self.set_view_mode("double"),
                       state_getter=lambda: self._view_mode == "double")
            self._tool(row, "☷", "连续阅读",
                       lambda: self.set_view_mode("continuous"),
                       state_getter=lambda: self._view_mode == "continuous")
            row = self._group(layout, "工具")
            self._tool(row, "▤", "压缩", self.compress_pdf)
            self._tool(row, "▣", "文档加密", self.protect_document)
            self._tool(row, "▢", "移除密码", self.remove_password_document)
        elif index == 1:
            row = self._group(layout, "页面与版式")
            self._tool(row, "＋▯", "页面", self.insert_blank)
            self._tool(row, "⇧", "导入页面", self.insert_pdf)
            self._tool(row, "№", "添加页码", self.add_page_numbers)
            self._tool(row, "▤", "页眉页脚", self.add_header_footer)
            self._tool(row, "◈", "水印", self.add_watermark)
            row = self._group(layout, "插入内容")
            self._tool(row, "T", "文字", self.add_text, True,
                       tool_key="insert_text")
            self._tool(row, "▧", "图片", self.add_image, True,
                       tool_key="insert_image")
            signature_tool = self._tool(
                row, "✍", "签名", self.add_visual_signature, True,
                tool_key="visual_signature")
            signature_tool.setToolTip("创建可移动、可撤销的签名图样；不含证书数字签名")
            row = self._group(layout, "批注")
            self._tool(row, "〰", "随意画", self.start_ink, True)
            self._tool(row, "▱", "文字批注", self.add_freetext_annotation, True)
            self._tool(row, "◇", "更多批注", lambda: self.tab_bar.setCurrentIndex(4))
        elif index == 2:
            row = self._group(layout, "编辑内容")
            self._tool(row, "▣", "编辑内容", self.edit_content, True)
            self._tool(row, "T", "插入文字", self.add_text, True,
                       tool_key="insert_text")
            self._tool(row, "▧", "插入图片", self.add_image, True,
                       tool_key="insert_image")
            self._tool(row, "⌫", "涂黑", self.redact_region, True,
                       tool_key="redact")
            self._tool(row, "◇", "形状",
                       lambda: self.add_shape_annotation("rectangle"),
                       True, tool_key="shape_rectangle")
            row = self._group(layout, "页面编辑")
            self._tool(row, "✂", "裁剪页面", self.start_crop_selection, True,
                       tool_key="crop_pages")
            self._tool(row, "┆", "分割页面", self.split_current_page)
            self._tool(row, "◈", "水印", self.add_watermark)
            self._tool(row, "☷", "页眉页脚", self.add_header_footer)
            row = self._group(layout, "文档")
            self._tool(row, "▤", "合并文档", self.merge_pdf)
            self._tool(row, "▥", "拆分文档", self.split_pdf)
        elif index == 3:
            row = self._group(layout, "页面管理")
            self._tool(row, "＋▯", "插入空白页", self.insert_blank)
            self._tool(row, "⇧", "导入页面", self.insert_pdf)
            self._tool(row, "⊖", "删除页面", self.delete_pages)
            self._tool(row, "⇥", "提取页面", self.extract_pages)
            self._tool(row, "▣", "替换页面", self.replace_page)
            self._tool(row, "↔", "页面大小", self.change_page_size)
            self._tool(row, "⌗", "裁剪页面", self.start_crop_selection, True,
                       tool_key="crop_pages")
            self._tool(row, "┆", "分割页面", self.split_current_page)
            row = self._group(layout, "页面尺寸与整理")
            self._tool(row, "↶", "左旋转", lambda: self.rotate(-90))
            self._tool(row, "↷", "右旋转", lambda: self.rotate(90))
            self._tool(row, "☷", "合并文档", self.merge_pdf)
            self._tool(row, "▥", "拆分文档", self.split_pdf)
        elif index == 4:
            row = self._group(layout, "文字标记")
            self._tool(row, "▰", "高亮文本", lambda: self.start_text_markup("highlight"), True)
            self._tool(row, "U", "下划线", lambda: self.start_text_markup("underline"), True)
            self._tool(row, "S", "删除线", lambda: self.start_text_markup("strikeout"), True)
            self._tool(row, "⌃", "插入符", self.start_caret, True)
            self._tool(row, "↔", "替换符", self.start_replacement, True)
            row = self._group(layout, "绘图与批注")
            self._tool(row, "▱", "区域高亮", lambda: self.add_shape_annotation("area_highlight"), True)
            self._tool(row, "〰", "随意画", self.start_ink, True)
            self._tool(row, "▢", "文字批注", self.add_freetext_annotation, True)
            self._tool(row, "▭", "矩形框",
                       lambda: self.add_shape_annotation("rectangle"), True,
                       tool_key="shape_rectangle")
            self._tool(row, "◯", "椭圆", lambda: self.add_shape_annotation("ellipse"), True)
            self._tool(row, "／", "直线", lambda: self.add_shape_annotation("line"), True)
            self._tool(row, "➤", "箭头", lambda: self.add_shape_annotation("arrow"), True)
            self._tool(row, "⌑", "注解", self.add_note, True)
            row = self._group(layout, "批注管理")
            self._tool(row, "☷", "批注管理", self.show_annotations)
            self._tool(row, "✎", "批注样式", self.annotation_defaults)
            self._tool(row, "◉", "批注显示", self.toggle_annotations,
                       state_getter=lambda: self.annotations_visible)
        else:
            row = self._group(layout, "安全与签名")
            self._tool(row, "✍", "数字签名", self.sign_document)
            self._tool(row, "✓", "验证签名", self.verify_document)
            self._tool(row, "▣", "密码保护", self.protect_document)
            self._tool(row, "▢", "移除密码", self.remove_password_document)
            self._tool(row, "☑", "填写表单", self.fill_form)
            self._tool(row, "☞", "点击表单", self.form_click_mode, True)
            row = self._group(layout, "工具")
            self._tool(row, "⌕", "查找文本", self.focus_search)
            self._tool(row, "⇥", "提取文本", self.extract_text)
            self._tool(row, "▧", "提取图片", self.extract_images)
            fullscreen = self._tool(row, "⛶", "全屏", self.toggle_fullscreen,
                                    state_getter=lambda: self.isFullScreen())
            self._fullscreen_tool_buttons.append(fullscreen)
            self._tool(row, "ⓘ", "文档属性", self.document_properties)

    def document_properties(self):
        if not self._need_document():
            return
        metadata = self.document.metadata
        dialog = QDialog(self)
        dialog.setWindowTitle("文档属性")
        dialog.resize(500, 350)
        layout = QFormLayout(dialog)
        fields = {}
        for key, label in (("title", "标题"), ("author", "作者"), ("subject", "主题"),
                           ("keywords", "关键词"), ("creator", "创建程序")):
            field = QLineEdit(metadata.get(key) or "")
            fields[key] = field
            layout.addRow(label, field)
        layout.addRow("页数", QLabel(str(self.document.page_count)))
        layout.addRow("文件", QLabel(str(self.document.path)))
        buttons = _localize_dialog_buttons(QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addRow(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._guard(lambda: self.document.set_metadata(**{key: field.text() for key, field in fields.items()}))
            self._refresh_actions()

    def _switch_tab(self, index):
        leaving_page_manager = self._page_manager_active and index != 3
        if index == 3 and not self._resolve_pending_inline_edits():
            self.tab_bar.blockSignals(True)
            self.tab_bar.setCurrentIndex(self._selected_tab)
            self.tab_bar.blockSignals(False)
            return
        self._selected_tab = index
        if self.tab_bar.currentIndex() != index:
            self.tab_bar.blockSignals(True)
            self.tab_bar.setCurrentIndex(index)
            self.tab_bar.blockSignals(False)
        self.ribbon_stack.setCurrentIndex(index)
        self._sync_canvas_tool_states()
        self._page_manager_active = index == 3
        if self._page_manager_active:
            self.side_rail.setVisible(False)
            self.thumb_panel.setVisible(False)
            self.center_stack.setCurrentWidget(self.page_manager_panel)
            self._refresh_page_manager()
            self.page_manager_title.setText("页面整理")
            self._set_status("页面整理：拖动页面调整顺序，双击页面返回阅读")
        else:
            self.side_rail.setVisible(True)
            self.center_stack.setCurrentWidget(self.scroll)
            if (self.document and self._sidebar_panel is not None
                    and not self.thumb_panel.isVisible()):
                self.thumb_panel.setVisible(True)
                self.thumb_zoom.setVisible(self._sidebar_panel == "缩略图")
                self._sync_sidebar_buttons()
            if leaving_page_manager and self.document:
                self.show_page(self.page_number)

    def _set_status(self, message, timeout=0):
        if not hasattr(self, "status_message"):
            return
        self.status_message.setText(message)
        if hasattr(self, "_status_timer"):
            self._status_timer.stop()
        if timeout:
            self._status_timer = QTimer(self)
            self._status_timer.setSingleShot(True)
            self._status_timer.timeout.connect(lambda: self.status_message.setText(""))
            self._status_timer.start(timeout)

    def _show_file_menu(self):
        menu = self.file_menu_button.menu()
        if menu is None:
            from PySide6.QtWidgets import QMenu
            menu = QMenu(self)
            menu.addAction(self.action_new_pdf)
            menu.addSeparator()
            menu.addAction("打开…", self.open_pdf, QKeySequence.StandardKey.Open)
            menu.addAction("保存", self.save_pdf, QKeySequence.StandardKey.Save)
            menu.addAction("另存为…", self.save_as, QKeySequence.StandardKey.SaveAs)
            menu.addSeparator()
            menu.addAction("打印…", self.print_pdf)
            menu.addAction("恢复未保存的本地副本…", self.recover_local_copy)
            recent = menu.addMenu("最近打开")
            self._recent_menu = recent
            self._refresh_recent_menu()
            self.file_menu_button.setMenu(menu)
        self.file_menu_button.showMenu()

    def _recent_files(self):
        settings = QSettings("PDF Studio", "PDF Studio")
        return [path for path in settings.value("recentFiles", [], type=list) if Path(path).is_file()]

    @staticmethod
    def _reading_state_key(path):
        normalized = str(Path(path).expanduser().resolve())
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        return f"readingStates/{digest}"

    def _save_reading_state(self, sync=False):
        if not self.document or not self.document.path:
            return
        try:
            page_count = self.document.page_count
        except (RuntimeError, ValueError):
            # A debounced timer can fire after a test or window has closed the
            # underlying MuPDF document. Reading state is best effort.
            return
        if page_count < 1:
            return
        state = {
            "page": max(0, min(self.page_number, page_count - 1)),
            "view_mode": self._view_mode,
            "zoom": round(float(self.zoom), 6),
            "fit_mode": self._fit_mode,
        }
        settings = QSettings("PDF Studio", "PDF Studio")
        settings.setValue(self._reading_state_key(self.document.path),
                          json.dumps(state, ensure_ascii=False))
        if sync:
            settings.sync()

    def _schedule_reading_state_save(self):
        if self.document and self.document.path and hasattr(self, "_reading_state_timer"):
            self._reading_state_timer.start()

    @staticmethod
    def _load_reading_state(path, page_count):
        defaults = {"page": 0, "view_mode": "single", "zoom": .95, "fit_mode": "page"}
        settings = QSettings("PDF Studio", "PDF Studio")
        raw = settings.value(MainWindow._reading_state_key(path), "", type=str)
        try:
            state = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            state = {}
        if not isinstance(state, dict):
            state = {}
        page = state.get("page", defaults["page"])
        if not isinstance(page, int) or isinstance(page, bool):
            page = defaults["page"]
        view_mode = state.get("view_mode", defaults["view_mode"])
        if view_mode not in ("single", "double", "continuous"):
            view_mode = defaults["view_mode"]
        zoom = state.get("zoom", defaults["zoom"])
        try:
            valid_zoom = (isinstance(zoom, (int, float)) and not isinstance(zoom, bool)
                          and isfinite(float(zoom)))
        except (OverflowError, TypeError, ValueError):
            valid_zoom = False
        if not valid_zoom:
            zoom = defaults["zoom"]
        fit_mode = state.get("fit_mode", defaults["fit_mode"])
        if fit_mode not in ("page", "width", None):
            fit_mode = defaults["fit_mode"]
        return {
            "page": max(0, min(page, page_count - 1)),
            "view_mode": view_mode,
            "zoom": max(.25, min(float(zoom), 4.0)),
            "fit_mode": fit_mode,
        }

    def _recovery_directory(self):
        directory = Path(QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)) / "recovery"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def _recovery_files(self, path):
        key = hashlib.sha256(str(Path(path).resolve()).encode("utf-8")).hexdigest()[:24]
        directory = self._recovery_directory()
        return directory / (key + ".pdf"), directory / (key + ".json")

    def _write_recovery_snapshot(self):
        if (not self.document or not self.document.dirty or not self.document.path
                or self.document.is_signed):
            return
        try:
            snapshot, metadata = self._recovery_files(self.document.path)
            self.document.save_snapshot(snapshot)
            record = {"version": 1, "original": str(self.document.path),
                      "page": self.page_number, "revision": self.document._revision,
                      "saved_at": datetime.now(timezone.utc).isoformat()}
            descriptor, temporary_name = tempfile.mkstemp(
                prefix=f".{metadata.stem}-", suffix=".json.tmp", dir=metadata.parent)
            temporary = Path(temporary_name)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    json.dump(record, handle, ensure_ascii=False)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temporary, metadata)
            finally:
                temporary.unlink(missing_ok=True)
        except Exception as error:
            self._set_status(f"本地恢复副本未能写入：{describe_error(error)}", 5000)

    def _clear_recovery(self, path):
        for file in self._recovery_files(path):
            file.unlink(missing_ok=True)

    def _clear_active_recovery(self):
        if self._recovery_original_path:
            self._clear_recovery(self._recovery_original_path)
        if self.document and self.document.path:
            self._clear_recovery(self.document.path)
        self._recovery_original_path = None

    def recover_local_copy(self):
        records = []
        for metadata in self._recovery_directory().glob("*.json"):
            try:
                data = json.loads(metadata.read_text(encoding="utf-8"))
                snapshot = metadata.with_suffix(".pdf")
                if (isinstance(data, dict) and
                        isinstance(data.get("original"), str) and
                        data["original"] and snapshot.is_file()):
                    records.append((data, snapshot))
            except (ValueError, OSError, TypeError):
                continue
        if not records:
            QMessageBox.information(self, "本地恢复", "没有可恢复的未保存副本。")
            return
        records.sort(key=lambda entry: entry[1].stat().st_mtime, reverse=True)
        labels = [f"{Path(data['original']).name}  ·  {data['original']}" for data, _ in records]
        label, ok = QInputDialog.getItem(self, "恢复未保存的副本", "选择要恢复的文档：", labels, 0, False)
        if not ok: return
        data, snapshot = records[labels.index(label)]
        try:
            dialog = RecoveryPreviewDialog(snapshot, data, self)
        except Exception as error:
            QMessageBox.warning(self, "无法预览恢复副本", describe_error(error))
            return
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        output, _ = QFileDialog.getSaveFileName(self, "将恢复副本保存到本地", str(Path(data['original']).with_name(Path(data['original']).stem + "-恢复.pdf")), "PDF 文件 (*.pdf)")
        if not output: return
        try:
            destination = Path(output).expanduser().resolve()
            protected_paths = (snapshot.resolve(), Path(data["original"]).expanduser().resolve())
            if (destination in protected_paths or
                    (destination.exists() and any(
                        destination.samefile(path) for path in protected_paths if path.exists()))):
                raise ValueError("恢复副本不能覆盖恢复记录或原始文件")
            # Copy encrypted bytes verbatim; a password is requested by normal
            # open flow, and is never stored alongside the recovery record.
            from shutil import copyfile
            descriptor, temporary = tempfile.mkstemp(
                prefix=".pdf-studio-recovery-", suffix=".pdf", dir=destination.parent)
            os.close(descriptor)
            try:
                copyfile(snapshot, temporary)
                with open(temporary, "rb") as handle:
                    os.fsync(handle.fileno())
                os.replace(temporary, destination)
            finally:
                Path(temporary).unlink(missing_ok=True)
            if self._open_path(output):
                self._recovery_original_path = data["original"]
                self.document.mark_recovered()
                self._refresh_actions()
        except Exception as error:
            QMessageBox.warning(self, "恢复失败", describe_error(error))

    def _remember_recent(self, path):
        settings = QSettings("PDF Studio", "PDF Studio")
        files = [str(Path(path).resolve())] + [item for item in self._recent_files() if Path(item) != Path(path).resolve()]
        settings.setValue("recentFiles", files[:10])
        self._refresh_recent_menu()

    def _refresh_recent_menu(self):
        if not hasattr(self, "_recent_menu"):
            return
        self._recent_menu.clear()
        files = self._recent_files()
        if not files:
            action = self._recent_menu.addAction("没有最近打开的文件")
            action.setEnabled(False)
            return
        for path in files:
            action = self._recent_menu.addAction(Path(path).name)
            action.setToolTip(path)
            action.triggered.connect(lambda checked=False, value=path: self._open_path(value))

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls() and any(url.isLocalFile() and url.toLocalFile().lower().endswith(".pdf") for url in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event: QDropEvent):
        paths = [url.toLocalFile() for url in event.mimeData().urls()
                 if url.isLocalFile() and url.toLocalFile().lower().endswith(".pdf")]
        if paths:
            self._open_path(paths[0])
            event.acceptProposedAction()

    def _set_sidebar(self, label):
        if label == "批注":
            self.show_annotations()
            return
        if label == "附件":
            self.manage_attachments()
            return
        if label not in ("搜索", "缩略图", "书签"):
            return
        if label == "搜索" and self._page_manager_active:
            self._switch_tab(0)
        self._sidebar_panel = label
        self.thumb_panel.setFixedWidth(340 if label == "搜索" else 252)
        self.thumb_panel.setVisible(self.document is not None)
        self.thumb_zoom.setVisible(label == "缩略图" and self.document is not None)
        self.bookmark_actions.setVisible(label == "书签" and self.document is not None)
        self.sidebar_title.setText({"搜索": "搜索", "书签": "书签", "缩略图": "缩略图"}[label])
        if label == "书签":
            self._refresh_bookmarks()
            self.sidebar_stack.setCurrentWidget(self.bookmarks)
        elif label == "缩略图":
            self.sidebar_stack.setCurrentWidget(self.thumbnails)
            self._schedule_thumbnail_render()
        else:
            self.sidebar_stack.setCurrentWidget(self.search_panel)
            if self.document:
                self.search_box.setFocus()
        self._sync_sidebar_buttons()
        self._set_status(f"{self.sidebar_title.text()}面板")

    def _close_sidebar_panel(self):
        self.thumb_panel.setVisible(False)
        self.thumb_panel.setFixedWidth(252)
        self.thumb_zoom.hide()
        self._sidebar_panel = None
        self.bookmark_actions.setVisible(False)
        self._sync_sidebar_buttons()

    def _sync_sidebar_buttons(self):
        visible = bool(self.document and self.thumb_panel.isVisible())
        current = self._sidebar_panel if visible else None
        self._sidebar_group.setExclusive(False)
        for label, button in self._sidebar_buttons.items():
            button.setChecked(label == current)
        self._sidebar_group.setExclusive(True)

    def _refresh_bookmarks(self):
        self.bookmarks.clear()
        if not self.document:
            return
        for level, title, page, *_ in self.document._document.get_toc(simple=True):
            item = QListWidgetItem(f"{'　' * max(0, level - 1)}{title}  ·  第 {page} 页")
            item.setData(Qt.ItemDataRole.UserRole, page - 1)
            self.bookmarks.addItem(item)

    def _navigate_bookmark(self, row):
        if row >= 0 and self.bookmarks.item(row):
            page = self.bookmarks.item(row).data(Qt.ItemDataRole.UserRole)
            if page is not None:
                self.show_page(page)

    def add_bookmark(self):
        if not self._need_document(): return
        title, ok = QInputDialog.getText(self, "添加书签", "书签名称：", text=f"第 {self.page_number + 1} 页")
        if not ok or not title.strip(): return
        toc = self.document._document.get_toc(simple=True)
        toc.append([1, title.strip(), self.page_number + 1])
        try:
            with self.document._edit():
                self.document._document.set_toc(toc)
            self._refresh_bookmarks()
            self._refresh_actions()
        except Exception as error: QMessageBox.warning(self, "添加书签失败", describe_error(error))

    def delete_bookmark(self):
        if not self.document or self.bookmarks.currentRow() < 0: return
        row = self.bookmarks.currentRow()
        toc = self.document._document.get_toc(simple=True)
        if not 0 <= row < len(toc): return
        del toc[row]
        try:
            with self.document._edit():
                self.document._document.set_toc(toc)
            self._refresh_bookmarks()
            self._refresh_actions()
        except Exception as error: QMessageBox.warning(self, "删除书签失败", describe_error(error))

    def _set_thumbnail_scale(self, value):
        width = 70 + value * 15
        height = round(width * 1.32)
        self.thumbnails.setIconSize(QSize(width, height))
        self.thumbnails.setGridSize(QSize(180, height + 60))

    def _change_view_mode(self, index):
        self.set_view_mode(("single", "continuous", "double")[index])

    def set_view_mode(self, mode):
        if mode not in ("single", "double", "continuous"):
            raise ValueError("未知阅读模式")
        if mode != self._view_mode and not self._resolve_pending_inline_edits():
            self.view_combo.blockSignals(True)
            self.view_combo.setCurrentIndex({"single": 0, "continuous": 1, "double": 2}[self._view_mode])
            self.view_combo.blockSignals(False)
            self._sync_persistent_tool_states()
            return
        changed = mode != self._view_mode
        reading_anchor = (self._capture_reading_anchor()
                          if changed and self.document else None)
        anchor = (reading_anchor[0] if reading_anchor else self.page_number)
        self._view_mode = mode
        self.view_combo.blockSignals(True)
        self.view_combo.setCurrentIndex({"single": 0, "continuous": 1, "double": 2}[mode])
        self.view_combo.blockSignals(False)
        if not self.document or not changed:
            self._sync_persistent_tool_states()
            return
        self.scroll.paginated = mode != "continuous"
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn
                                               if mode == "continuous"
                                               else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.reset_gesture()
        self._fit_mode = "page"
        self._fit_reference = (self.document, anchor)
        self.show_page(anchor, preserve_anchor=reading_anchor)
        self._schedule_reading_state_save()
        self._sync_persistent_tool_states()

    def set_canvas_mode(self, mode):
        if mode is None:
            mode = "select"
        if ((self._active_text_annotation or self._active_page_text)
                and mode != "insert_text"
                and not self._resolve_pending_inline_edits()):
            self._sync_canvas_tool_states()
            return False
        if self._active_form_editor and mode != "form":
            if not self._commit_active_form_editor():
                self._sync_canvas_tool_states()
                return False
        if mode != "insert_text":
            self._hide_page_text_toolbar()
        self._tool_mode = mode
        self._selected_text = ""
        if mode not in ("region", "edit", "ink", "form", "insert_text",
                        "caret", "line", "arrow", "rectangle", "ellipse",
                        "area_highlight", "note", "markup"):
            self._active_tool_label = None
        if mode not in ("region", "edit"):
            self._selection_action = None
        for canvas in self._canvas_by_page.values():
            if not isinstance(canvas, PageCanvas):
                continue
            canvas.text_selection = None
            canvas.selection_persistent = True
            if mode != "edit":
                canvas.clear_image_selection()
            canvas.set_mode(mode)
        self._sync_canvas_tool_states()
        if mode == "select":
            self._set_status("选择工具已启用")
        if mode == "hand":
            self._set_status("拖动页面进行平移；点击“选择”恢复选择工具")
        return True

    def cancel_tool(self):
        self._cancel_text_annotation()
        self._cancel_page_text()
        self._cancel_form_editor()
        self._hide_page_text_toolbar()
        self._selection_action = None
        self._selection_persistent = True
        self.set_canvas_mode("select")

    def _handle_escape(self):
        if self._slideshow:
            self._stop_slideshow()
        elif self._active_form_editor:
            self._cancel_form_editor()
        else:
            self.cancel_tool()

    def _pan_canvas(self, delta):
        self._cancel_pending_navigation()
        self.scroll.horizontalScrollBar().setValue(self.scroll.horizontalScrollBar().value() + round(delta.x()))
        self.scroll.verticalScrollBar().setValue(self.scroll.verticalScrollBar().value() + round(delta.y()))

    def _copy_selected_text(self, rect, page_number):
        if not self.document:
            return
        try:
            pdf_rect = self.document.page_rect(page_number, rect)
            self._selected_text = self.document.text_in_rect(page_number, pdf_rect)
            self._selected_text_page = page_number
            self._selected_text_rect = pdf_rect
            canvas = self._canvas_by_page.get(page_number)
            if isinstance(canvas, PageCanvas):
                canvas.set_text_selection(rect)
            text = self._selected_text
            if text:
                self._set_status(f"已选择 {len(text)} 个字符，按 ⌘C 复制", 3500)
            else:
                self._set_status("所选区域没有可复制文字；扫描页不支持文字选择", 4000)
        except Exception as error:
            self._set_status(f"选择文字失败：{describe_error(error)}", 4000)

    def read_aloud(self):
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return
        selected = bool(self._selected_text.strip()
                        and self._selected_text_page == self.page_number)
        dialog = SpeechDialog(self.document.page_count, self.page_number, selected, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        spec = dialog.selection()
        self.stop_speech()
        self._speech_player = LocalSpeechPlayer(spec["voice"], spec["rate"], self)
        self._sync_speech_controls()
        self._speech_player.finished.connect(self._speech_chunk_finished)
        self._speech_player.failed.connect(self._speech_failed)
        self._speech_pages = ([self._selected_text] if spec["scope"] == "selection"
                              else spec["pages"])
        self._speech_index = 0
        self._speak_next_chunk()

    def _speak_next_chunk(self):
        player = self._speech_player
        if player is None:
            return
        while self._speech_index < len(self._speech_pages):
            item = self._speech_pages[self._speech_index]
            self._speech_index += 1
            if isinstance(item, str):
                text, label = item, "已选择文字"
            else:
                number = int(item)
                try:
                    if not self.document._document.permissions & pdf.PDF_PERM_COPY:
                        raise PermissionError("此 PDF 不允许复制或朗读文字")
                    text = self.document._page(number).get_text("text").strip()
                except Exception as error:
                    self._speech_failed(describe_error(error))
                    return
                label = f"第 {number + 1} 页"
            if not text:
                continue
            if not player.speak(text):
                return
            self._set_status(
                f"正在本地朗读 {label}（{self._speech_index}/{len(self._speech_pages)}）；可随时停止")
            return
        self._set_status("本地朗读已完成", 4000)
        self.stop_speech()

    def _speech_chunk_finished(self):
        if self._speech_player:
            QTimer.singleShot(0, self._speak_next_chunk)

    def _speech_failed(self, message):
        self._set_status(f"本地朗读失败：{message}", 6000)
        self.stop_speech()

    def stop_speech(self):
        player, self._speech_player = self._speech_player, None
        self._speech_pages = []
        self._speech_index = 0
        if player:
            player.stop()
            player.deleteLater()
        self._sync_speech_controls()

    def _sync_speech_controls(self):
        playing = self._speech_player is not None
        for button, label in getattr(self, "_ribbon_tools", ()):
            if label == "停止朗读":
                button.setEnabled(playing)
        self._sync_persistent_tool_states()

    def copy_selection(self):
        text = getattr(self, "_selected_text", "")
        if text:
            QApplication.clipboard().setText(text)
            self._set_status(f"已复制 {len(text)} 个字符", 2500)
        elif self.document:
            self._set_status("先拖动鼠标选择页面文字", 2500)

    def _view_group(self, anchor=None):
        if not self.document:
            return []
        anchor = self.page_number if anchor is None else anchor
        if self._view_mode == "double":
            first = (anchor // 2) * 2
            return list(range(first, min(first + 2, self.document.page_count)))
        return [anchor]

    def _sync_zoom_controls(self):
        self.zoom_label.setText(f"{round(self.zoom * 100)}%")
        self.zoom_slider.blockSignals(True)
        self.zoom_slider.setValue(round(self.zoom * 100))
        self.zoom_slider.blockSignals(False)

    def fit_page(self):
        if not self.document:
            return False
        self._fit_mode = "page"
        self._fit_reference = (self.document, self.page_number)
        self.show_page(self.page_number)
        self._schedule_reading_state_save()
        self._sync_persistent_tool_states()
        return True

    def _fit_zoom_to_view(self):
        if self._view_mode == "continuous":
            if self._fit_reference is None or self._fit_reference[0] is not self.document:
                self._fit_reference = (self.document, self.page_number)
            reference = min(self._fit_reference[1], self.document.page_count - 1)
            sizes = [self.document.page_size(reference)]
        else:
            sizes = [self.document.page_size(n) for n in self._view_group()]
        margin = 2 * PageCanvas.MARGIN
        available_width = self.scroll.viewport().width() - margin * len(sizes) - 18 * (len(sizes) - 1) - 8
        width_zoom = available_width / sum(w for w, h in sizes)
        if self._fit_mode == "width":
            self.zoom = max(.25, min(4., width_zoom))
        else:
            available_height = self.scroll.viewport().height() - margin - 8
            self.zoom = max(.25, min(4., width_zoom,
                                     available_height / max(h for w, h in sizes)))
        self._sync_zoom_controls()

    def fit_width(self):
        if not self.document:
            return False
        self._fit_mode = "width"
        self._fit_reference = (self.document, self.page_number)
        self.show_page(self.page_number, preserve_anchor=self._capture_reading_anchor())
        self._schedule_reading_state_save()
        self._sync_persistent_tool_states()
        return True

    def actual_size(self):
        if self.document:
            self.set_zoom(1.0)
            return True
        return False

    def _on_viewport_resize(self):
        # Defer layout work to avoid recursive scrollbar resize/rebuild cycles.
        if self.document and hasattr(self, "_resize_timer"):
            self._resize_timer.start()

    def _reading_resized(self):
        if self._active_text_annotation or self._active_page_text:
            return
        if self.document and self._view_mode == "continuous" and self._fit_mode:
            # A continuous workspace gets its scrollbar range one event after
            # the first layout. Re-entering show_page here would capture the
            # still-zero scrollbar and snap a requested page back to page 1.
            # Refit only when the actual zoom changes, then restore the
            # viewport anchor.
            old_zoom = self.zoom
            anchor = self._capture_reading_anchor()
            self._fit_zoom_to_view()
            if abs(self.zoom - old_zoom) > 1e-6:
                self.show_page(self.page_number, preserve_anchor=anchor)
            else:
                self._schedule_continuous_render()
        elif self.document and self._fit_mode:
            anchor = self._capture_reading_anchor()
            self.show_page(self.page_number, preserve_anchor=anchor)
        elif self.document and self._view_mode == "continuous":
            self._schedule_continuous_render()

    def _turn_by(self, direction):
        if not self.document:
            return
        anchor = (self.page_number // 2) * 2 if self._view_mode == "double" else self.page_number
        step = 2 if self._view_mode == "double" else 1
        target = anchor + direction * step
        if 0 <= target < self.document.page_count:
            self.show_page(target, from_bottom=direction < 0)

    def toggle_fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()
        self._sync_fullscreen_controls()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            if not self.isFullScreen() and getattr(self, "_slideshow", False):
                self._stop_slideshow()
            self._sync_fullscreen_controls()

    def focus_search(self):
        self.tab_bar.setCurrentIndex(0)
        self._set_sidebar("搜索")
        self.search_box.setFocus()

    def _need_document(self):
        if self.document is None:
            QMessageBox.information(self, "尚未打开文档", "请先打开一个 PDF 文件。")
            return False
        return True

    def _guard(self, operation):
        if not self._need_document(): return
        try:
            operation()
        except Exception as error:
            QMessageBox.warning(self, "操作失败", describe_error(error))
        self._refresh_actions()

    def open_pdf(self):
        path, _ = QFileDialog.getOpenFileName(self, "打开 PDF", str(Path.home()), "PDF 文件 (*.pdf)")
        if not path: return
        self._open_path(path)

    def new_pdf(self):
        """Create an editable one-page PDF and make it the active document."""
        setup = CreatePdfDialog(self)
        if setup.exec() != QDialog.DialogCode.Accepted:
            return False
        width, height = setup.page_size_points()

        if not self._resolve_pending_inline_edits():
            return False

        previous = self.document
        answer = None
        if previous and previous.dirty:
            answer = QMessageBox.question(
                self, "未保存的修改", "当前 PDF 有未保存的修改，要先保存吗？",
                QMessageBox.StandardButton.Save
                | QMessageBox.StandardButton.Discard
                | QMessageBox.StandardButton.Cancel)
            if answer == QMessageBox.StandardButton.Cancel:
                return False
            if answer == QMessageBox.StandardButton.Save:
                try:
                    if previous.path is None:
                        self.save_as()
                        if previous.dirty:
                            return False
                    elif self._save_document_to(previous.path) is None:
                        return False
                    self._clear_recovery(self._recovery_original_path or previous.path)
                    self._clear_recovery(previous.path)
                except Exception as error:
                    QMessageBox.critical(self, "保存失败", describe_error(error))
                    return False

        try:
            created = PdfDocument()
            created.insert_blank(0, width, height)
        except Exception as error:
            if "created" in locals():
                created.close()
            QMessageBox.warning(self, "创建 PDF 失败", describe_error(error))
            return False

        discard_previous = bool(
            previous and previous.dirty
            and answer == QMessageBox.StandardButton.Discard)
        self.stop_speech()
        self._reading_state_timer.stop()
        if previous:
            self._save_reading_state(sync=True)
        self.cancel_tool()
        self._cancel_search()
        self._clear_search_results()
        if discard_previous:
            if self._recovery_original_path:
                self._clear_recovery(self._recovery_original_path)
            if previous.path:
                self._clear_recovery(previous.path)
        self._recovery_original_path = None

        self.document = created
        self.page_number = 0
        self._view_mode = "single"
        self._fit_mode = "page"
        self.zoom = .95
        self._fit_reference = (created, 0)
        self._sync_zoom_controls()
        self.scroll.paginated = True
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.view_combo.blockSignals(True)
        self.view_combo.setCurrentIndex(0)
        self.view_combo.blockSignals(False)
        self.search_hits.clear()
        self._selected_text = ""
        self._selected_text_page = None
        if previous:
            previous.close()
        self.annotations_visible = True
        self._sync_persistent_tool_states()
        self.thumb_panel.setFixedWidth(252)
        self.thumb_panel.setVisible(True)
        self.thumb_zoom.show()
        self.sidebar_stack.setCurrentWidget(self.thumbnails)
        self._sidebar_panel = "缩略图"
        self.sidebar_title.setText("缩略图")
        self.bookmark_actions.setVisible(False)
        self._sync_sidebar_buttons()
        self._rebuild_thumbnails()
        self.show_page(0)
        if self._page_manager_active:
            self._refresh_page_manager()
            self.page_manager_title.setText("页面整理")
        self._refresh_actions()
        self._set_status("已创建空白 PDF；可添加文字、图片、批注和页面", 5000)
        return True

    def _open_path(self, path):
        if not self._resolve_pending_inline_edits():
            return False
        if self.document and self.document.dirty:
            answer = QMessageBox.question(self, "未保存的修改", "当前 PDF 有未保存的修改，要先保存吗？", QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
            if answer == QMessageBox.StandardButton.Cancel: return False
            if answer == QMessageBox.StandardButton.Save:
                try:
                    if self.document.path is None:
                        self.save_as()
                        if self.document.dirty:
                            return False
                    elif self._save_document_to(self.document.path) is None:
                        return False
                    self._clear_recovery(self._recovery_original_path or self.document.path)
                    self._clear_recovery(self.document.path)
                except Exception as error: QMessageBox.critical(self, "保存失败", describe_error(error)); return False
        previous = self.document
        self.stop_speech()
        discard_previous = bool(previous and previous.dirty and answer == QMessageBox.StandardButton.Discard)
        try:
            opened = PdfDocument(path)
            if opened.is_encrypted:
                password_dialog = PasswordDialog(
                    "输入密码", "请输入 PDF 的打开密码：", self)
                if (password_dialog.exec() != QDialog.DialogCode.Accepted
                        or not opened.authenticate(password_dialog.values()[0])):
                    opened.close()
                    raise ValueError("密码不正确或已取消")
            if self.document:
                self._reading_state_timer.stop()
                self._save_reading_state(sync=True)
            reading_state = self._load_reading_state(path, opened.page_count)
            if discard_previous:
                if self._recovery_original_path:
                    self._clear_recovery(self._recovery_original_path)
                if previous.path:
                    self._clear_recovery(previous.path)
            self.document, self.page_number = opened, reading_state["page"]
            self._view_mode = reading_state["view_mode"]
            self._fit_mode = reading_state["fit_mode"]
            self.zoom = reading_state["zoom"]
            self._sync_zoom_controls()
            self._fit_reference = ((opened, self.page_number)
                                   if self._fit_mode else None)
            self.scroll.paginated = self._view_mode != "continuous"
            self.scroll.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOn
                if self._view_mode == "continuous"
                else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
            self.view_combo.blockSignals(True)
            self.view_combo.setCurrentIndex(
                {"single": 0, "continuous": 1, "double": 2}[self._view_mode])
            self.view_combo.blockSignals(False)
            self.cancel_tool()
            self._cancel_search()
            self._clear_search_results()
            self._recovery_original_path = None
            if previous: previous.close()
            self.annotations_visible = True
            self._sync_persistent_tool_states()
            self._remember_recent(path)
            self.search_hits.clear()
            self.thumb_panel.setFixedWidth(252)
            self.thumb_panel.setVisible(True)
            self.thumb_zoom.show()
            self.sidebar_stack.setCurrentWidget(self.thumbnails)
            self._sidebar_panel = "缩略图"
            self.sidebar_title.setText("缩略图")
            self.bookmark_actions.setVisible(False)
            self._sync_sidebar_buttons()
            self._rebuild_thumbnails()
            self.show_page(self.page_number)
            if self._page_manager_active:
                self._refresh_page_manager()
                self.page_manager_title.setText("页面整理")
            return True
        except Exception as error:
            QMessageBox.critical(self, "无法打开 PDF", describe_error(error))
            return False

    def _rebuild_thumbnails(self):
        self.thumbnails.setUpdatesEnabled(False)
        self.thumbnails.blockSignals(True)
        try:
            self.thumbnails.clear()
            self._thumbnail_cache.clear()
            self._thumbnail_cache_costs.clear()
            self._thumbnail_cache_bytes = 0
            if self.document:
                for index in range(self.document.page_count):
                    # Do not rasterise every page while opening a large document.
                    # The delegate already paints the paper card when the icon is empty;
                    # visible pages are rendered incrementally by _render_thumbnail_batch.
                    item = QListWidgetItem(f"第 {index + 1} 页")
                    item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
                    item.setData(Qt.ItemDataRole.UserRole, index)
                    self.thumbnails.addItem(item)
            self.thumbnails.setCurrentRow(self.page_number)
        finally:
            self.thumbnails.blockSignals(False)
            self.thumbnails.setUpdatesEnabled(True)
        self._schedule_thumbnail_render()

    def _schedule_thumbnail_render(self):
        if not self.document or not self.thumbnails.count():
            return
        viewport = self.thumbnails.viewport()
        top_index = self.thumbnails.indexAt(QPoint(8, 8)).row()
        bottom_index = self.thumbnails.indexAt(QPoint(8, max(8, viewport.height() - 8))).row()
        if top_index < 0:
            top_index = max(0, self.thumbnails.currentRow())
        if bottom_index < 0:
            bottom_index = min(self.thumbnails.count() - 1, top_index + 5)
        start = max(0, top_index - 6)
        end = min(self.thumbnails.count(), bottom_index + 7)
        visible = [index for index in range(start, end)
                   if index not in self._thumbnail_cache]
        # Keep the current page near the front when jumping by page number.
        current = self.thumbnails.currentRow()
        visible.sort(key=lambda index: (0 if index == current else 1, abs(index - current)))
        self._thumbnail_pending = visible
        if not self._thumbnail_timer.isActive():
            self._thumbnail_timer.start()

    def _render_thumbnail_batch(self):
        if not self.document or not self._thumbnail_pending:
            return
        for index in self._thumbnail_pending[:self._thumbnail_batch_size]:
            try:
                image = self._render(self.document.thumbnail(index, 120))
                self._cache_thumbnail(index, QIcon(QPixmap.fromImage(image)),
                                      image.width() * image.height() * 4)
                icon = self._thumbnail_cache[index]
                item = self.thumbnails.item(index)
                if item is not None:
                    item.setIcon(icon)
                manager_item = self.page_manager_list.item(index) if hasattr(self, "page_manager_list") else None
                if manager_item is not None:
                    manager_item.setIcon(icon)
            except Exception:
                # A thumbnail must never prevent the document itself from opening.
                self._thumbnail_cache[index] = QIcon()
        self._thumbnail_pending = self._thumbnail_pending[self._thumbnail_batch_size:]
        if self._thumbnail_pending:
            self._thumbnail_timer.start()

    def _cached_thumbnail(self, index):
        icon = self._thumbnail_cache.get(index)
        if icon is not None:
            self._thumbnail_cache.move_to_end(index)
        return icon

    def _cache_thumbnail(self, index, icon, cost):
        previous_cost = self._thumbnail_cache_costs.pop(index, 0)
        self._thumbnail_cache_bytes -= previous_cost
        self._thumbnail_cache[index] = icon
        self._thumbnail_cache.move_to_end(index)
        self._thumbnail_cache_costs[index] = cost
        self._thumbnail_cache_bytes += cost
        while (len(self._thumbnail_cache) > 1
               and self._thumbnail_cache_bytes > self._thumbnail_cache_limit):
            evicted, _ = self._thumbnail_cache.popitem(last=False)
            self._thumbnail_cache_bytes -= self._thumbnail_cache_costs.pop(evicted, 0)
            for page_list in (self.thumbnails,
                              getattr(self, "page_manager_list", None)):
                if page_list is not None and evicted < page_list.count():
                    page_list.item(evicted).setIcon(QIcon())

    @staticmethod
    def _render(pixmap):
        return QImage(pixmap.samples, pixmap.width, pixmap.height, pixmap.stride,
                      QImage.Format.Format_RGB888).copy()

    def _capture_reading_anchor(self, viewport_point=None):
        """Remember the page-relative viewport center or gesture focus during reflow."""
        if not self.document or not self._canvas_by_page:
            return None
        bar = self.scroll.verticalScrollBar()
        point = (QPointF(self.scroll.viewport().rect().center())
                 if viewport_point is None else QPointF(viewport_point))
        center = bar.value() + point.y()
        if self._view_mode == "continuous" and self._continuous_page_tops:
            centers = self._continuous_page_centers
            index = min(len(centers) - 1, bisect_left(centers, center))
            if index and abs(centers[index - 1] - center) < abs(centers[index] - center):
                index -= 1
            height = max(1, self._continuous_page_heights[index] - 2 * PageCanvas.MARGIN)
            fraction = max(0., min(1., (center - self._continuous_page_tops[index]
                                       - PageCanvas.MARGIN) / height))
            number = index
        else:
            number = self.page_number
            if viewport_point is not None:
                for candidate in self._view_group():
                    canvas = self._canvas_by_page.get(candidate)
                    if (canvas is not None
                            and canvas.rect().contains(
                                canvas.mapFrom(self.scroll.viewport(), point.toPoint()))):
                        number = candidate
                        break
            canvas = self._canvas_by_page.get(number)
            if canvas is None:
                return None
            top = canvas.mapTo(self.page_host, canvas.rect().topLeft()).y()
            page_height = max(1, canvas.height() - 2 * PageCanvas.MARGIN)
            fraction = max(0., min(1., (center - top - PageCanvas.MARGIN) / page_height))
        canvas = self._canvas_by_page.get(number)
        if canvas is None:
            return None
        left = canvas.mapTo(self.page_host, canvas.rect().topLeft()).x()
        center_x = self.scroll.horizontalScrollBar().value() + point.x()
        fraction_x = max(0., min(1., (center_x - left - PageCanvas.MARGIN)
                                / max(1, canvas.width() - 2 * PageCanvas.MARGIN)))
        return number, fraction, fraction_x, point.x(), point.y()

    def _restore_reading_anchor(self, anchor):
        if not anchor or not self.document:
            return
        number, fraction, fraction_x = anchor[:3]
        viewport_x = (anchor[3] if len(anchor) > 3
                      else self.scroll.viewport().width() / 2)
        viewport_y = (anchor[4] if len(anchor) > 4
                      else self.scroll.viewport().height() / 2)
        number = max(0, min(number, self.document.page_count - 1))
        if self._view_mode == "continuous" and number < len(self._continuous_page_tops):
            page_top = self._continuous_page_tops[number]
            page_height = self._continuous_page_heights[number]
        else:
            canvas = self._canvas_by_page.get(number)
            if canvas is None:
                return
            page_top = canvas.mapTo(self.page_host, canvas.rect().topLeft()).y()
            page_height = max(1, self.document.page_size(number)[1] * self.zoom + 2 * PageCanvas.MARGIN)
        center_offset = page_top + PageCanvas.MARGIN + fraction * (page_height - 2 * PageCanvas.MARGIN)
        self.scroll.verticalScrollBar().setValue(round(
            center_offset - viewport_y))
        canvas = self._canvas_by_page.get(number)
        if canvas is not None:
            left = canvas.mapTo(self.page_host, canvas.rect().topLeft()).x()
            self.scroll.horizontalScrollBar().setValue(round(
                left + PageCanvas.MARGIN + fraction_x * (canvas.width() - 2 * PageCanvas.MARGIN)
                - viewport_x))

    def _cancel_pending_navigation(self):
        self._navigation_generation += 1
        if (self.document and self._view_mode == "single"
                and self._page_prefetch_timer):
            # Wait until the wheel/trackpad settles before rendering adjacent
            # pages, so background preparation never interrupts active input.
            self._page_prefetch_timer.start()

    def _single_page_zoom(self, number):
        if not self._fit_mode:
            return self.zoom
        width, height = self.document.page_size(number)
        margin = 2 * PageCanvas.MARGIN
        available_width = self.scroll.viewport().width() - margin - 8
        width_zoom = available_width / width
        if self._fit_mode == "width":
            return max(.25, min(4., width_zoom))
        available_height = self.scroll.viewport().height() - margin - 8
        return max(.25, min(4., width_zoom, available_height / height))

    def _prefetch_single_page_neighbors(self):
        if (not self.document or self._page_manager_active
                or self._view_mode != "single"):
            return
        document = self.document
        try:
            page_count = document.page_count
            revision = document._revision
        except (RuntimeError, ValueError):
            return
        identity = (document, revision, self.annotations_visible)
        if identity != self._render_cache_identity:
            self._render_cache.clear()
            self._render_cache_bytes = 0
            self._render_cache_identity = identity

        targets = [self.page_number + 1, self.page_number - 1]
        maximum_prefetch_cost = min(20 * 1024 * 1024,
                                    self._render_cache_limit // 3)

        def candidate(number):
            if not 0 <= number < page_count:
                return None
            try:
                page_zoom = self._single_page_zoom(number)
                width, height = document.page_size(number)
            except (RuntimeError, ValueError):
                return None
            key = (number, round(page_zoom, 6))
            if key in self._render_cache:
                return None
            estimated_bytes = (ceil(width * page_zoom) * ceil(height * page_zoom)
                               * 4)
            # Keep room for the current page and both adjacent pages in the LRU.
            if estimated_bytes > maximum_prefetch_cost:
                return None
            return number, page_zoom, key

        # Rendering a large PDF page is synchronous on the GUI thread. Prepare
        # one neighbor per timer tick so a pause in a scroll gesture cannot be
        # followed by two back-to-back renders that make the next interaction
        # feel frozen. The next tick fills the other side when it is still
        # useful and the user has not resumed scrolling.
        rendered = False
        for number in targets:
            item = candidate(number)
            if item is None:
                continue
            number, page_zoom, key = item
            try:
                pixmap = document.render_page(number, page_zoom,
                                              annots=self.annotations_visible)
                image = QPixmap.fromImage(self._render(pixmap))
            except Exception:
                # Prefetch is opportunistic; the normal page render remains the fallback.
                continue
            cost = image.width() * image.height() * 4
            while (self._render_cache
                   and self._render_cache_bytes + cost > self._render_cache_limit):
                _, previous = self._render_cache.popitem(last=False)
                self._render_cache_bytes -= previous.width() * previous.height() * 4
            if cost <= self._render_cache_limit:
                self._render_cache[key] = image
                self._render_cache_bytes += cost
                rendered = True
                break

        if rendered and any(candidate(number) is not None for number in targets):
            self._page_prefetch_timer.start()

    def _schedule_continuous_render(self):
        if not self._continuous_render_timer.isActive():
            self._continuous_render_timer.start()

    def show_page(self, number, from_bottom=False, preserve_anchor=None):
        if not self.document or not 0 <= number < self.document.page_count:
            return
        if (self._active_form_editor
                and number != self._active_form_editor.field["page"]
                and not self._commit_active_form_editor()):
            self._update_page_controls()
            return
        draft = getattr(self, "_active_text_annotation", None)
        if draft and number != getattr(self, "_active_text_annotation_page", self.page_number):
            if not self._resolve_pending_inline_edits():
                self._update_page_controls()
                return
        if self._active_page_text and number != self._active_page_text_page:
            if not self._resolve_pending_inline_edits():
                self._update_page_controls()
                return
        if number != self.page_number:
            self._selected_text = ""
        self._navigation_generation += 1
        navigation_generation = self._navigation_generation
        if self._view_mode == "continuous" and self._fit_mode and not preserve_anchor:
            self._fit_reference = (self.document, number)
        self.page_number = number
        self.scroll.reading_enabled = True
        self.scroll.paginated = self._view_mode != "continuous"
        if self._fit_mode:
            self._fit_zoom_to_view()
        self._building_reading = True
        try:
            self._rebuild_workspace()
            self.page_layout.activate()
            self.page_host.adjustSize()
            if self._view_mode == "continuous":
                canvas = self._canvas_by_page[number]
                self.canvas = canvas
                if preserve_anchor:
                    self._restore_reading_anchor(preserve_anchor)
                else:
                    self.scroll.verticalScrollBar().setValue(
                        canvas.mapTo(self.page_host, canvas.rect().topLeft()).y())
                self._schedule_continuous_render()
            else:
                bar = self.scroll.verticalScrollBar()
                if preserve_anchor:
                    self._restore_reading_anchor(preserve_anchor)
                else:
                    bar.setValue(bar.maximum() if from_bottom else bar.minimum())
                if not preserve_anchor:
                    self.scroll.horizontalScrollBar().setValue(
                        self.scroll.horizontalScrollBar().maximum() // 2)
                self._pending_reading_anchor = preserve_anchor
                QTimer.singleShot(0, lambda: self._settle_paginated_scroll(
                    navigation_generation, from_bottom, bool(preserve_anchor)))
            self._update_page_controls()
        finally:
            self._building_reading = False
        if self._view_mode == "single":
            self._page_prefetch_timer.start()
        self._refresh_actions()
        self._schedule_reading_state_save()

    def _settle_paginated_scroll(self, generation, from_bottom, preserve_anchor=False):
        if generation != self._navigation_generation or self._view_mode == "continuous":
            return
        if preserve_anchor:
            self._restore_reading_anchor(self._pending_reading_anchor)
        else:
            bar = self.scroll.verticalScrollBar()
            bar.setValue(bar.maximum() if from_bottom else bar.minimum())
        if not preserve_anchor:
            self.scroll.horizontalScrollBar().setValue(self.scroll.horizontalScrollBar().maximum() // 2)

    def _update_page_controls(self):
        group = self._view_group()
        self.page_input.setText(str(self.page_number + 1))
        if hasattr(self, "_slideshow_page_label"):
            self._slideshow_page_label.setText(
                f"{self.page_number + 1} / {self.document.page_count}")
            self._slideshow_previous_button.setEnabled(self.page_number > 0)
            self._slideshow_next_button.setEnabled(
                self.page_number < self.document.page_count - 1)
        if self._view_mode == "double" and len(group) == 2:
            self.page_status.setText(f"（{group[0] + 1}–{group[-1] + 1}）/ {self.document.page_count}")
        else:
            self.page_status.setText(f"/ {self.document.page_count}")
        self._sync_page_navigation()
        if self.thumbnails.currentRow() != self.page_number:
            self.thumbnails.blockSignals(True)
            self.thumbnails.setCurrentRow(self.page_number)
            self.thumbnails.blockSignals(False)

    def _sync_page_navigation(self):
        if not self.document:
            available = (False, False, False, False)
        elif self._view_mode == "double":
            first_in_spread = (self.page_number // 2) * 2
            last_in_spread = ((self.document.page_count - 1) // 2) * 2
            has_previous = first_in_spread > 0
            has_next = first_in_spread < last_in_spread
            available = (has_previous, has_previous, has_next, has_next)
        else:
            has_previous = self.page_number > 0
            has_next = self.page_number < self.document.page_count - 1
            available = (has_previous, has_previous, has_next, has_next)
        for button, enabled in zip(
                (self.first_page_button, self.previous_page_button,
                 self.next_page_button, self.last_page_button), available):
            button.setEnabled(enabled)

    def _rebuild_workspace(self):
        key = self._workspace_signature()
        if key == getattr(self, "_workspace_key", None):
            self.canvas = self._canvas_by_page[self.page_number]
            return
        draft_state = None
        form_state = None
        if self._active_form_editor:
            editor = self._active_form_editor
            form_state = (editor.field, editor.value())
            self._active_form_editor = None
            editor.dispose()
        if self._active_text_annotation:
            draft_state = ("annotation", self._active_text_annotation_page,
                           self._active_text_annotation.values(),
                           self._active_text_annotation_xref)
            self._active_text_annotation.dispose()
            self._active_text_annotation = None
        elif self._active_page_text:
            draft_state = ("page_text", self._active_page_text_page,
                           self._active_page_text.values())
            self._active_page_text.dispose()
            self._active_page_text = None
        self._workspace_key = key
        self._render_generation += 1
        self._rendered_pages = set()
        # Delete rows and canvases together; connect each canvas exactly once.
        while self.page_layout.count():
            item = self.page_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
                widget.deleteLater()
        self._canvas_by_page = {}
        self._continuous_rows = {}
        self._continuous_page_tops = []
        self._continuous_page_heights = []
        self._continuous_page_centers = []
        continuous_y = 0
        if self._view_mode == "continuous":
            groups = [[n] for n in range(self.document.page_count)]
        else:
            groups = [self._view_group()]
            self.page_layout.addStretch(1)
        self._page_group = [n for group in groups for n in group]
        for group in groups:
            row = QWidget()
            row_width = 0
            row_height = 0
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.setSpacing(18)
            for number in group:
                width, height = self.document.page_size(number)
                size = QSize(ceil(width * self.zoom), ceil(height * self.zoom))
                row_width += size.width() + 2 * PageCanvas.MARGIN
                row_height = max(row_height, size.height() + 2 * PageCanvas.MARGIN)
                if self._view_mode == "continuous":
                    canvas = PagePlaceholder(size, self.reading_theme)
                    self._continuous_rows[number] = (row, row_layout, canvas, size)
                    row_height = size.height() + 2 * PageCanvas.MARGIN
                    self._continuous_page_tops.append(continuous_y)
                    self._continuous_page_heights.append(row_height)
                    self._continuous_page_centers.append(continuous_y + row_height / 2)
                    continuous_y += row_height + self.page_layout.spacing()
                else:
                    canvas = self._new_page_canvas(number, size)
                self._canvas_by_page[number] = canvas
                row_layout.addWidget(canvas, 0, Qt.AlignmentFlag.AlignTop)
                canvas.show()
            row.setFixedSize(row_width + row_layout.spacing() * (len(group) - 1), row_height)
            self.page_layout.addWidget(row, 0, Qt.AlignmentFlag.AlignHCenter)
            row.show()
        self.page_layout.addStretch(1)
        self._continuous_max_height = max(self._continuous_page_heights, default=0)
        self.canvas = self._canvas_by_page[self.page_number]
        if self._view_mode == "continuous":
            self._schedule_continuous_render()
        else:
            for number in self._page_group:
                self._render_canvas(number)
        if draft_state:
            kind, number, values, *extra = draft_state
            if self._view_mode == "continuous":
                self._render_canvas(number)
            if kind == "annotation":
                self._begin_text_annotation(pdf.Rect(values["rect"]), number=number,
                                            values=values, xref=extra[0])
            else:
                self._begin_page_text(values["rect"][:2], number=number, values=values)
        if form_state:
            field, value = form_state
            if self._view_mode == "continuous":
                self._render_canvas(field["page"])
            self._begin_form_edit(field, field["page"], value=value)

    def _workspace_signature(self):
        return (id(self.document), self.document._revision, self.document.page_count,
                self._view_mode, round(self.zoom, 6), repr(self.search_hits),
                None if self._view_mode == "continuous"
                else tuple(self._view_group()))

    def _new_page_canvas(self, number, size):
        canvas = PageCanvas()
        self.scroll.watch_zoom_target(canvas)
        canvas.pan_requested.connect(self._pan_canvas)
        canvas.cancel_requested.connect(self.cancel_tool)
        canvas.region_selected.connect(lambda rect, n=number: self._region_selected(rect, n))
        canvas.markup_selected.connect(lambda points, n=number: self._markup_selected(points, n))
        canvas.markup_preview_requested.connect(lambda points, n=number: self._preview_markup_selection(points, n))
        canvas.ink_drawn.connect(lambda points, n=number: self._ink_drawn(points, n))
        canvas.line_drawn.connect(lambda points, n=number: self._line_drawn(points, n))
        canvas.shape_drawn.connect(lambda kind, rect, n=number: self._shape_drawn(kind, rect, n))
        canvas.object_clicked.connect(lambda point, right, n=number: self._edit_object_at(point, n, right))
        canvas.object_dragged.connect(lambda image, rect, n=number: self._drag_image(n, image, rect))
        canvas.text_object_dragged.connect(
            lambda item, rect, n=number: self._drag_page_text(n, item, rect))
        canvas.annotation_dragged.connect(
            lambda item, rect, n=number: self._drag_annotation(n, item, rect))
        canvas.image_rotation_requested.connect(lambda image, n=number: self._rotate_image(n, image))
        canvas.text_selected.connect(lambda rect, n=number: self._copy_selected_text(rect, n))
        canvas.annotation_clicked.connect(lambda point, n=number: self._select_text_annotation(point, n))
        canvas.text_insertion_requested.connect(lambda point, n=number: self._begin_page_text(point, n))
        canvas.selection_persistent = True
        canvas.annotation_style = getattr(self, "_annotation_style", None)
        canvas.set_mode(getattr(self, "_tool_mode", None))
        canvas.set_reading_theme(self.reading_theme)
        canvas.set_placeholder(size, self.zoom)
        return canvas

    def _materialize_continuous_page(self, number):
        current = self._canvas_by_page.get(number)
        if not isinstance(current, PagePlaceholder):
            return current
        row, row_layout, placeholder, size = self._continuous_rows[number]
        canvas = self._new_page_canvas(number, size)
        placeholder.image = QPixmap()
        row_layout.replaceWidget(placeholder, canvas)
        placeholder.hide()
        canvas.show()
        self._canvas_by_page[number] = canvas
        return canvas

    def _dematerialize_continuous_page(self, number):
        if self._active_form_editor and self._active_form_editor.field["page"] == number:
            return
        current = self._canvas_by_page.get(number)
        if not isinstance(current, PageCanvas) or number not in self._continuous_rows:
            return
        row, row_layout, placeholder, size = self._continuous_rows[number]
        placeholder.set_reading_theme(self.reading_theme)
        row_layout.replaceWidget(current, placeholder)
        current.hide()
        current.deleteLater()
        placeholder.image = QPixmap()
        placeholder.show()
        self._canvas_by_page[number] = placeholder

    def _render_canvas(self, number):
        if number in self._rendered_pages:
            return
        if self._view_mode == "continuous":
            self._materialize_continuous_page(number)
        identity = (self.document, self.document._revision, self.annotations_visible)
        if identity != self._render_cache_identity:
            self._render_cache.clear()
            self._render_cache_bytes = 0
            self._render_cache_identity = identity
        key = (number, round(self.zoom, 6))
        image = self._render_cache.pop(key, None)
        if image is None:
            pixmap = self.document.render_page(number, self.zoom, annots=self.annotations_visible)
            image = QPixmap.fromImage(self._render(pixmap))
            cost = image.width() * image.height() * 4
            if cost <= self._render_cache_limit:
                while self._render_cache and self._render_cache_bytes + cost > self._render_cache_limit:
                    _, previous = self._render_cache.popitem(last=False)
                    self._render_cache_bytes -= previous.width() * previous.height() * 4
                self._render_cache[key] = image
                self._render_cache_bytes += cost
        else:
            self._render_cache[key] = image
        highlights = [self.document.display_rect(number, rect)
                      for rect in self.search_hits.get(number, [])]
        self._canvas_by_page[number].set_page(
            image, self.zoom, highlights)
        self._rendered_pages.add(number)
        if number == self.page_number:
            self.canvas = self._canvas_by_page[number]

    def _render_visible_pages(self):
        if not self.document or self._view_mode != "continuous":
            return
        if not self._continuous_page_tops:
            return
        view_top = self.scroll.verticalScrollBar().value()
        view_bottom = view_top + self.scroll.viewport().height()
        preload = self.scroll.viewport().height()
        first = max(0, bisect_right(self._continuous_page_tops, view_top - preload) - 1)
        last = min(len(self._continuous_page_tops),
                   bisect_right(self._continuous_page_tops, view_bottom + preload))
        active = set(range(first, last))
        if self._active_text_annotation:
            active.add(self._active_text_annotation_page)
        if self._active_page_text:
            active.add(self._active_page_text_page)
        pending = active - self._rendered_pages
        center = (view_top + view_bottom) / 2
        clock = QElapsedTimer()
        clock.start()
        for number in sorted(pending, key=lambda n: abs(self._continuous_page_centers[n] - center)):
            self._render_canvas(number)
            pending.discard(number)
            if clock.elapsed() >= 12:
                break
        if pending:
            self._schedule_continuous_render()
        for number in tuple(self._rendered_pages):
            if number in active:
                continue
            canvas = self._canvas_by_page.get(number)
            if isinstance(canvas, PageCanvas):
                canvas.release_image()
            self._rendered_pages.discard(number)
            if isinstance(canvas, PageCanvas):
                self._dematerialize_continuous_page(number)

    def _continuous_scrolled(self, value):
        if not self.document or self._view_mode != "continuous" or getattr(self, "_building_reading", False):
            return
        center = value + self.scroll.viewport().height() / 2
        if not self._continuous_page_tops:
            return
        centers = self._continuous_page_centers
        index = min(len(centers) - 1, bisect_left(centers, center))
        if index and abs(centers[index - 1] - center) < abs(centers[index] - center):
            index -= 1
        changed = index != self.page_number
        self.page_number = index
        self.canvas = self._canvas_by_page[self.page_number]
        self._update_page_controls()
        self._schedule_continuous_render()
        if changed:
            self._schedule_reading_state_save()

    def goto_page(self):
        if self.document:
            try:
                number = int(self.page_input.text()) - 1
                if not 0 <= number < self.document.page_count:
                    raise ValueError
                self.show_page(number)
            except ValueError:
                self._set_status(f"页码需在 1 到 {self.document.page_count} 之间", 4000)

    def last_page(self):
        if self.document: self.show_page(self.document.page_count - 1)

    def set_zoom(self, factor, update_slider=True, anchor_point=None):
        if self._active_text_annotation and not self._resolve_text_annotation():
            self._sync_zoom_controls()
            return
        anchor = self._capture_reading_anchor(anchor_point)
        self._fit_mode = None
        self.zoom = max(.25, min(factor, 4.0))
        self._sync_zoom_controls()
        self._sync_persistent_tool_states()
        if self.document:
            self.show_page(self.page_number, preserve_anchor=anchor)
            self._schedule_reading_state_save()

    def zoom_in(self):
        self.set_zoom(self.zoom * 1.15)

    def zoom_out(self):
        self.set_zoom(self.zoom / 1.15)

    def _zoom_from_gesture(self, factor, position):
        self.set_zoom(self.zoom * factor, anchor_point=position)

    def search_text(self):
        if not self._need_document(): return
        query = self.search_box.text().strip()
        self._cancel_search()
        if not query:
            self._clear_search_results()
            self._workspace_key = None
            self.show_page(self.page_number)
            return
        match_case = self.search_case_toggle.isChecked()
        whole_words = self.search_word_toggle.isChecked()
        regex = self.search_regex_toggle.isChecked()
        try:
            PdfDocument.compile_search_pattern(query, match_case, whole_words, regex)
        except ValueError as error:
            self._clear_search_results()
            self._set_search_count(str(error))
            self._set_search_placeholder(str(error))
            self._set_status(str(error), 5000)
            return
        self._clear_search_results()
        if self._page_manager_active:
            self._switch_tab(0)
        self._set_sidebar("搜索")
        self._search_document = self.document
        self._search_query = query
        self._search_result_query = query
        self._search_match_case = match_case
        self._search_whole_words = whole_words
        self._search_regex = regex
        self._search_page = 0
        self.search_hits.clear()
        self._search_matches.clear()
        self._search_index = -1
        self._set_search_count(f"正在搜索 0/{self.document.page_count} 页")
        self.search_previous.setEnabled(False)
        self.search_next.setEnabled(False)
        self._set_search_placeholder("正在搜索…")
        self._workspace_key = None
        self.show_page(self.page_number)
        self._set_status("正在搜索文档…")
        self.search_cancel_button.show()
        self._update_search_controls_size()
        self._search_timer.start(0)

    def _cancel_search(self):
        if hasattr(self, "_search_timer"):
            self._search_timer.stop()
        self._search_document = None
        self._search_query = ""
        if hasattr(self, "search_cancel_button"):
            self.search_cancel_button.hide()
            self._update_search_controls_size()

    def cancel_search(self):
        if not self._search_timer.isActive() and self._search_document is None:
            return
        self._cancel_search()
        self._clear_search_results()
        self._set_search_placeholder("搜索已取消")
        self._workspace_key = None
        if self.document:
            self.show_page(self.page_number)
        self._set_status("已取消搜索", 3000)

    def _search_box_text_changed(self, text):
        query = text.strip()
        scanning = self._search_document is not None or self._search_timer.isActive()
        expected = self._search_query if scanning else self._search_result_query
        if not expected or query == expected:
            return
        self._cancel_search()
        self._clear_search_results()
        self._workspace_key = None
        if self.document:
            self.show_page(self.page_number)
        if query:
            self._set_search_placeholder("按回车搜索新关键词")

    def _clear_search_results(self):
        self.search_hits.clear()
        self._search_matches.clear()
        self._search_match_snippets.clear()
        self._search_result_rows.clear()
        self._search_index = -1
        self._search_result_query = ""
        if hasattr(self, "search_count"):
            self.search_count.clear()
            self.search_count.setToolTip("")
            self.search_count.hide()
            self._update_search_controls_size()
        if hasattr(self, "search_previous"):
            self.search_previous.setEnabled(False)
            self.search_next.setEnabled(False)
        if hasattr(self, "search_results_list"):
            self._set_search_placeholder("输入关键词后搜索")

    def _set_search_count(self, text):
        self.search_count.setText(text)
        self.search_count.setToolTip(text)
        self.search_count.setVisible(bool(text))
        self._update_search_controls_size()

    def _update_search_controls_size(self):
        if not hasattr(self, "search_panel"):
            return
        controls_layout = self.search_controls.layout()
        controls_layout.invalidate()
        controls_layout.activate()
        self.search_controls.adjustSize()
        self.search_controls.updateGeometry()
        panel_layout = self.search_panel.layout()
        panel_layout.invalidate()
        panel_layout.activate()

    def _set_search_placeholder(self, text):
        if not hasattr(self, "search_results_list"):
            return
        self.search_results_list.blockSignals(True)
        self.search_results_list.clear()
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.search_results_list.addItem(item)
        self.search_results_list.blockSignals(False)

    def _refresh_search_result_pages(self):
        current_page = None
        if 0 <= self._search_index < len(self._search_matches):
            current_page = self._search_matches[self._search_index][0]
        counts = {}
        for page_number, _rect in self._search_matches:
            counts[page_number] = counts.get(page_number, 0) + 1
        excerpts_by_page = {}
        for (page_number, _rect), excerpt in zip(
                self._search_matches, self._search_match_snippets):
            excerpts_by_page.setdefault(page_number, []).append(excerpt)
        widget = self.search_results_list
        widget.blockSignals(True)
        existing = {}
        selected_page = None
        current_row = widget.currentRow()
        if current_row >= 0:
            selected_item = widget.item(current_row)
            selected_page = selected_item.data(Qt.ItemDataRole.UserRole)
        for row in range(widget.count()):
            item = widget.item(row)
            page_number = item.data(Qt.ItemDataRole.UserRole)
            if page_number is not None:
                existing[page_number] = item
        if counts and not existing:
            widget.clear()
            existing.clear()
        rows = {}
        for page_number in sorted(counts):
            count = counts[page_number]
            item = existing.get(page_number)
            if item is None:
                item = QListWidgetItem()
                widget.addItem(item)
                row_widget = SearchResultRow(widget)
                widget.setItemWidget(item, row_widget)
                self._search_result_rows[page_number] = row_widget
            else:
                row_widget = self._search_result_rows.get(page_number)
                if row_widget is None:
                    row_widget = SearchResultRow(widget)
                    widget.setItemWidget(item, row_widget)
                    self._search_result_rows[page_number] = row_widget
            item.setData(Qt.ItemDataRole.UserRole, page_number)
            # The embedded row paints the heading and excerpt. Leaving item
            # text set makes QListWidget's delegate draw a second copy over it.
            item.setText("")
            excerpts = excerpts_by_page.get(page_number, [])
            visible_excerpts = excerpts[:1]
            row_widget.set_result(page_number, count, visible_excerpts)
            row_widget.setMinimumWidth(max(120, widget.viewport().width() - 4))
            item.setSizeHint(row_widget.sizeHint())
            item.setToolTip("\n".join(excerpts))
            rows[page_number] = widget.row(item)
        target_page = current_page if current_page in rows else selected_page
        if target_page in rows:
            widget.setCurrentRow(rows[target_page])
        elif rows:
            widget.setCurrentRow(rows[min(rows)])
        widget.blockSignals(False)

    def _select_search_result_page(self, page_number):
        for row in range(self.search_results_list.count()):
            item = self.search_results_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole) == page_number:
                self.search_results_list.setCurrentRow(row)
                return

    def _open_search_result_item(self, item):
        page_number = item.data(Qt.ItemDataRole.UserRole)
        if page_number is None:
            return
        index = next((index for index, match in enumerate(self._search_matches)
                      if match[0] == page_number), None)
        if index is None:
            return
        self._search_index = index
        self._go_to_search_match()

    def _search_batch(self):
        document = self._search_document
        if not document or document is not self.document:
            self._cancel_search()
            return
        start = self._search_page
        limit = min(document.page_count, start + self._search_batch_size)
        clock = QElapsedTimer()
        clock.start()
        end = start
        while end < limit:
            number = end
            details = document.search_page_match_details(
                number, self._search_query, self._search_match_case,
                self._search_whole_words, self._search_regex)
            rects = [rect for detail in details for rect in detail["rects"]]
            if details:
                self.search_hits[number] = rects
                self._search_matches.extend(
                    (number, detail["rects"][0]) for detail in details)
                self._search_match_snippets.extend(
                    detail["excerpt"] for detail in details)
            end += 1
            # Dense text pages can make one fixed-size batch monopolize the
            # event loop. Yield after a short budget while keeping the usual
            # page-count cap for lightweight pages.
            if clock.elapsed() >= 8:
                break
        self._search_page = end
        self._refresh_search_result_pages()
        if end < document.page_count:
            self._set_search_count(
                f"已扫 {end}/{document.page_count} 页 · {len(self._search_matches)} 处 / {len(self.search_hits)} 页")
            self._set_status(f"正在搜索… 已检查 {end}/{document.page_count} 页")
            self._search_timer.start(0)
            return
        query = self._search_query
        self._search_document = None
        self._search_query = ""
        if not self._search_matches:
            self._search_index = -1
            self._set_search_count("未找到匹配项")
            self._set_search_placeholder("未找到匹配内容")
            self.search_previous.setEnabled(False)
            self.search_next.setEnabled(False)
            self.show_page(self.page_number)
            self.search_cancel_button.hide()
            self._set_status(f"没有找到“{query}”", 5000)
            return
        self._search_index = 0
        self.search_previous.setEnabled(True)
        self.search_next.setEnabled(True)
        self.search_cancel_button.hide()
        self._go_to_search_match()
        self._set_status(f"找到 {len(self._search_matches)} 处；使用上下箭头切换结果。", 7000)

    def _search_options_changed(self, _checked):
        if self.document and self.search_box.text().strip():
            self.search_text()

    def step_search(self, direction):
        if self._search_timer.isActive():
            self._set_status("搜索仍在进行，请稍候", 2500)
            return
        if not self._search_matches:
            self.search_text()
            return
        self._search_index = (self._search_index + direction) % len(self._search_matches)
        self._go_to_search_match()

    def _go_to_search_match(self):
        if not self._search_matches:
            return
        self._search_index %= len(self._search_matches)
        page_number, rect = self._search_matches[self._search_index]
        page_count = len({page for page, _rect in self._search_matches})
        self._set_search_count(
            f"第 {page_number + 1} 页 · {self._search_index + 1}/{len(self._search_matches)} 处 · 共 {page_count} 页")
        self._select_search_result_page(page_number)
        self.show_page(page_number)
        document = self.document
        navigation_generation = self._navigation_generation
        QTimer.singleShot(0, lambda: self._scroll_to_search_rect(
            page_number, rect, document, navigation_generation))

    def _scroll_to_search_rect(self, page_number, rect, document=None, navigation_generation=None):
        if document is None:
            document = self.document
        if (document is None or document is not self.document
                or (navigation_generation is not None
                    and navigation_generation != self._navigation_generation)):
            return
        canvas = self._canvas_by_page.get(page_number)
        if canvas is None:
            return
        display = document.display_rect(page_number, rect)
        origin = canvas.page_origin()
        point = canvas.mapTo(self.page_host, QPoint(
            round(origin.x() + display.x0 * self.zoom),
            round(origin.y() + display.y0 * self.zoom)))
        self.scroll.ensureVisible(point.x(), point.y(), 80, 100)

    def rotate(self, degrees):
        pages = self._selected_pages() if self._page_manager_active else [self.page_number]
        try:
            with self._page_progress("旋转页面", "旋转页面", len(pages)) as report:
                self.document.rotate_pages(pages, degrees, progress_callback=report)
            self._after_edit()
        except InterruptedError:
            self._set_status("已取消页面旋转，文档保持不变", 4000)
        except Exception as error:
            QMessageBox.warning(self, "页面旋转失败", describe_error(error))

    def _selected_pages(self):
        source = self.page_manager_list if self._page_manager_active else self.thumbnails
        return sorted({source.row(item) for item in source.selectedItems()}) or [self.page_number]

    def _reorder_pages(self, order):
        if not self.document or order == list(range(len(order))): return
        old_current = self.page_number
        try:
            with self._page_progress("调整页面顺序", "调整页面顺序", len(order)) as report:
                self.document.reorder_pages(order, progress_callback=report)
            self.page_number = order.index(old_current)
            self._after_edit()
        except InterruptedError:
            self._set_status("已取消页面排序，文档保持原顺序", 4000)
            if self._page_manager_active:
                self._refresh_page_manager()
            else:
                self._rebuild_thumbnails()
        except Exception as error:
            QMessageBox.warning(self, "页面排序失败", describe_error(error))
            # Reorder is transactional, so the document remains in its
            # original order. Restore the reading identity as well as the
            # list contents when the UI emitted an order that could not be
            # applied.
            if self.document and self.document.page_count:
                self.page_number = min(old_current, self.document.page_count - 1)
            # The list has already been rearranged before the document call.
            # Rebuild the active list as well, otherwise a failed reorder
            # leaves the page manager showing an order that was never saved.
            if self._page_manager_active:
                self._refresh_page_manager()
            else:
                self._rebuild_thumbnails()

    def delete_pages(self):
        if not self._need_document(): return
        if not self._resolve_pending_inline_edits():
            return
        pages = self._selected_pages()
        if QMessageBox.question(self, "删除页面", f"确定删除所选的 {len(pages)} 页吗？") != QMessageBox.StandardButton.Yes: return
        try:
            with self._page_progress("删除页面", "删除页面", len(pages)) as report:
                self.document.delete_pages(pages, progress_callback=report)
            self.page_number = min(pages[0], self.document.page_count - 1)
            self._after_edit()
        except InterruptedError:
            self._set_status("已取消删除页面，文档保持不变", 4000)
        except Exception as error: QMessageBox.warning(self, "操作失败", describe_error(error))

    def insert_blank(self):
        if not self._need_document(): return
        if not self._resolve_pending_inline_edits():
            return
        if self._page_manager_active:
            selected = self._selected_pages()
            current_page = selected[0] if selected else self.page_number
        else:
            current_page = self.page_number
        if self.document.page_count:
            adjacent = min(current_page, self.document.page_count - 1)
            current_size = self.document.page_size(adjacent)
        else:
            current_size = (595.0, 842.0)
        dialog = InsertBlankPagesDialog(
            self.document.page_count, current_page, current_size, self
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            spec = dialog.insertion_spec()
            positions = [
                anchor if spec["before"] else anchor + 1
                for anchor in spec["anchors"]
            ]
            first_inserted = min(positions)
            total = len(positions) * spec["count"]
            inserted = 0
            with self._page_progress("插入空白页", "插入空白页", total) as report:
                with self.document.batch_edit():
                    for position in sorted(positions, reverse=True):
                        for _ in range(spec["count"]):
                            self.document.insert_blank(
                                position, spec["width"], spec["height"])
                            inserted += 1
                            if not report(inserted, total):
                                raise InterruptedError("已取消插入空白页")
            self.page_number = first_inserted
            self._after_edit()
            self._set_status(f"已插入 {total} 页，可撤销", 4000)
        except InterruptedError:
            self._set_status("已取消插入页面，文档保持不变", 4000)
        except Exception as error:
            QMessageBox.warning(self, "插入页面失败", describe_error(error))

    def insert_pdf(self):
        self._add_pdf_sources(merge_mode=False)

    def merge_pdf(self):
        self._add_pdf_sources(merge_mode=True)

    def _add_pdf_sources(self, merge_mode):
        if not self._need_document():
            return
        if not self._resolve_pending_inline_edits():
            return
        if self._page_manager_active:
            selected = self._selected_pages()
            current_page = selected[0] if selected else self.page_number
        else:
            current_page = self.page_number
        dialog = AddPagesDialog(
            current_page, self.document.page_count, merge_mode, self
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            specification = dialog.specification()
            page_total = sum(len(item["pages"]) for item in specification["files"])
            action = "合并文档" if merge_mode else "导入页面"
            with self._page_progress(action, action, page_total) as report:
                self.document.insert_pdf_sources(
                    specification["files"], specification["before"],
                    progress_callback=report,
                )
            self.page_number = min(specification["before"], self.document.page_count - 1)
            self._after_edit()
            action = "合并" if merge_mode else "导入"
            self._set_status(
                f"已{action} {len(specification['files'])} 个 PDF 的 {page_total} 页，可撤销",
                6000,
            )
        except InterruptedError:
            self._set_status("已取消页面导入，文档保持不变", 4000)
        except Exception as error:
            title = "合并文档失败" if merge_mode else "插入页面失败"
            QMessageBox.warning(self, title, describe_error(error))

    def split_pdf(self):
        if not self._need_document(): return
        dialog = SplitDocumentDialog(self.document.page_count, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        specification = dialog.specification()
        folder = QFileDialog.getExistingDirectory(self, "选择拆分文件保存位置", str(self.document.path.parent))
        if not folder: return
        try:
            source_path = self.document.path or Path("未命名文档.pdf")
            outputs = []
            for index, (start, end, pages) in enumerate(specification["groups"], start=1):
                page_label = str(start) if start == end else f"{start}-{end}"
                output = Path(folder) / (
                    f"{source_path.stem}-拆分-{index:03d}-第{page_label}页.pdf"
                )
                outputs.append((output, pages))
            existing = [path for path, _pages in outputs if path.exists()]
            overwrite = False
            if existing:
                examples = "、".join(path.name for path in existing[:3])
                suffix = "等" if len(existing) > 3 else ""
                answer = QMessageBox.question(
                    self, "覆盖文件",
                    f"目标文件已存在：{examples}{suffix}。是否覆盖全部同名文件？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
                overwrite = True
            self.document.extract_page_outputs(outputs, overwrite=overwrite)
            self._set_status(f"已拆分为 {len(outputs)} 个 PDF 文件，原文档未修改", 6000)
        except Exception as error:
            QMessageBox.warning(self, "拆分文档失败", describe_error(error))

    def split_current_page(self):
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return
        try:
            dialog = SplitPageDialog(self.document, self.page_number, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            specification = dialog.specification()
            if "direction" in specification:
                pages = self.document.split_page(
                    self.page_number, specification["direction"], specification["position"])
            else:
                pages = self.document.split_page_grid(self.page_number, **specification)
            self.page_number = pages[-1]
            self._after_edit()
            self._set_status(f"页面已分割为 {len(pages)} 页，可撤销", 4000)
        except Exception as error:
            QMessageBox.warning(self, "分割页面失败", describe_error(error))

    def replace_page(self):
        if not self._need_document(): return
        if not self._resolve_pending_inline_edits(): return
        selected = self._selected_pages() if self._page_manager_active else [self.page_number]
        dialog = ReplacePagesDialog(self.document, selected, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            spec = dialog.accepted_specification()
            with self._page_progress(
                    "替换页面", "替换页面",
                    self.document.page_count + len(spec["sources"])) as report:
                self.document.replace_pages(
                    spec["targets"], spec["path"], spec["password"],
                    spec["sources"], progress_callback=report)
            self.page_number = spec["targets"][0]
            self._after_edit()
            self._refresh_bookmarks()
            self._set_status(f"已替换 {len(spec['targets'])} 页，可撤销", 4000)
        except InterruptedError:
            self._set_status("已取消替换页面，文档保持不变", 4000)
        except Exception as error: QMessageBox.warning(self, "替换页面失败", describe_error(error))

    def change_page_size(self):
        if not self._need_document():
            return
        if not self._resolve_pending_inline_edits():
            return
        current = self._selected_pages()[0] if self._page_manager_active else self.page_number
        dialog = PageSizeDialog(self.document, current, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        progress = None
        try:
            spec = dialog.specification()
            progress = QProgressDialog(
                "正在准备页面尺寸调整…", "取消", 0, len(spec["pages"]), self)
            progress.setWindowTitle("调整页面尺寸")
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setMinimumDuration(200)
            progress.setAutoClose(False)
            progress.setAutoReset(False)

            def report_progress(value, total):
                progress.setLabelText(f"正在调整页面（{value}/{total}）…")
                progress.setValue(value)
                QApplication.processEvents()
                return not progress.wasCanceled()

            self.document.set_page_size(
                spec["pages"], spec["width"], spec["height"], spec["alignment"],
                content_mode=spec.get("content_mode", "crop"),
                progress_callback=report_progress,
            )
            self.page_number = min(current, self.document.page_count - 1)
            self._after_edit()
            self._set_status(f"已调整 {len(spec['pages'])} 页尺寸，可撤销", 4000)
        except InterruptedError:
            self._set_status("已取消页面尺寸调整，文档保持不变", 4000)
        except Exception as error:
            QMessageBox.warning(self, "调整页面尺寸失败", describe_error(error))
        finally:
            if progress is not None:
                progress.close()
                progress.deleteLater()

    def extract_pages(self):
        if not self._need_document(): return
        progress = None
        image_only = False
        initial_pages = self._selected_pages() if self._page_manager_active else [self.page_number]
        bookmark_count = sum(
            1 for entry in self.document._document.get_toc(simple=True)
            if entry[0] == 1
        )
        can_remove = bool(self.document._document.permissions & pdf.PDF_PERM_MODIFY)
        can_extract = bool(self.document._document.permissions & pdf.PDF_PERM_COPY)
        dialog = ExtractPagesDialog(
            self.document.page_count, initial_pages, bookmark_count,
            can_remove, can_extract, self,
        )
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            spec = dialog.specification()
            if spec.get("add_watermark", bool(spec["watermark"])):
                selected_pages = spec["pages"]
                watermark_dialog = WatermarkDialog(
                    self.document, selected_pages[0], self,
                    export_pages=selected_pages,
                    initial_spec={
                        "label": spec["watermark"][:24],
                        "text": spec["watermark"],
                        "font": "黑体", "fontsize": 36,
                        "color": [.55, .58, .63], "opacity": .22,
                        "angle": -45, "placement": "居中",
                        "overlay": True, "pages": selected_pages,
                    },
                )
                if watermark_dialog.exec() != QDialog.DialogCode.Accepted:
                    return
                spec["watermark"] = watermark_dialog.accepted_specification()
            source_path = self.document.path or Path("未命名文档.pdf")
            base = source_path.stem
            mode = spec["mode"]
            overwrite = False
            if mode == 0:
                suggested = source_path.with_name(f"{base}-提取页面.pdf")
                path, _ = QFileDialog.getSaveFileName(
                    self, "保存提取页面", str(suggested), "PDF 文件 (*.pdf)",
                    options=QFileDialog.Option.DontConfirmOverwrite,
                )
                if not path:
                    return
                target = Path(path).expanduser().resolve()
                if target.suffix.lower() != ".pdf":
                    target = target.with_suffix(".pdf")
                if target.exists():
                    answer = QMessageBox.question(
                        self, "覆盖文件", f"文件“{target.name}”已存在，是否覆盖？",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No,
                    )
                    if answer != QMessageBox.StandardButton.Yes:
                        return
                    overwrite = True
                outputs = [(target, spec["pages"])]
            else:
                folder = QFileDialog.getExistingDirectory(
                    self, "选择提取文件的保存位置", str(source_path.parent)
                )
                if not folder:
                    return
                directory = Path(folder).expanduser().resolve()
                if mode == 1:
                    outputs = [
                        (directory / f"{base}-第{number + 1:03d}页.pdf", [number])
                        for number in spec["pages"]
                    ]
                else:
                    selected = set(spec["pages"])
                    groups = self.document.top_level_bookmark_groups()
                    outputs = []
                    for index, (title, group_pages) in enumerate(groups, start=1):
                        included = [number for number in group_pages if number in selected]
                        if not included:
                            continue
                        safe_title = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "-", title).strip(" .")
                        safe_title = (safe_title or "未命名书签")[:60]
                        name = f"{base}-{index:02d}-{safe_title}.pdf"
                        outputs.append((directory / name, included))

                existing = [path for path, _pages in outputs if path.exists()]
                if existing:
                    examples = "、".join(path.name for path in existing[:3])
                    suffix = "等" if len(existing) > 3 else ""
                    answer = QMessageBox.question(
                        self, "覆盖文件",
                        f"目标文件已存在：{examples}{suffix}。是否覆盖全部同名文件？",
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                        QMessageBox.StandardButton.No,
                    )
                    if answer != QMessageBox.StandardButton.Yes:
                        return
                    overwrite = True

            old_page = self.page_number
            progress_callback = None
            image_only = spec.get("image_only", False)
            count = sum(len(numbers) for _target, numbers in outputs)
            if image_only:
                count *= 2
            progress = QProgressDialog(
                "正在处理图片型 PDF…" if image_only else "正在提取页面…",
                "取消", 0, count, self)
            progress.setWindowTitle("提取图片型 PDF" if image_only else "提取页面")
            progress.setWindowModality(Qt.WindowModality.WindowModal)
            progress.setMinimumDuration(200)
            progress.setAutoClose(False)
            progress.setAutoReset(False)

            def progress_callback(value, total):
                action = "处理图片型" if image_only else "复制"
                progress.setLabelText(f"正在{action}页面（{value}/{total}）…")
                progress.setValue(value)
                QApplication.processEvents()
                return not progress.wasCanceled()

            self.document.extract_page_outputs(
                outputs, delete_source=spec["delete_source"],
                watermark=spec["watermark"], overwrite=overwrite,
                image_only=spec.get("image_only", False),
                image_dpi=spec.get("image_dpi", 150),
                progress_callback=progress_callback,
            )
            if progress is not None:
                progress.close()
                progress.deleteLater()
                progress = None
            if spec["delete_source"]:
                removed = set(spec["pages"])
                self.page_number = min(
                    old_page - sum(number < old_page for number in removed)
                    if old_page not in removed else min(removed),
                    self.document.page_count - 1,
                )
                self._after_edit()
            self._set_status(
                f"已提取 {len(spec['pages'])} 页，生成 {len(outputs)} 个 PDF 文件"
                + ("；源页面已删除，可撤销" if spec["delete_source"] else ""),
                6000,
            )
        except InterruptedError:
            if progress is not None:
                progress.close()
                progress.deleteLater()
            self._set_status(
                "已取消图片型 PDF 提取；没有写入输出文件或修改源文档" if image_only
                else "已取消页面提取；没有写入输出文件或修改源文档", 5000)
        except Exception as error:
            if progress is not None:
                progress.close()
                progress.deleteLater()
            QMessageBox.warning(self, "提取页面失败", describe_error(error))

    def select_region(self, callback, persistent=True, show_annotations=False):
        if not self._need_document(): return False
        if not self._resolve_pending_inline_edits():
            return False
        if self._page_manager_active:
            self._switch_tab(0)
        if not self.set_canvas_mode('region'):
            self._selection_action = None
            return False
        self._selection_action = callback
        self._selection_persistent = persistent
        if show_annotations:
            self._ensure_annotations_visible()
        self.hand_button.setChecked(False)
        self.select_button.setChecked(True)
        self._set_status("按住鼠标左键拖动框选页面区域；按 Esc 取消")
        return True

    def _region_selected(self, rect, page_number=None):
        if page_number is not None:
            self._selection_page_number = page_number
            self.page_number = page_number
            self.canvas = self._canvas_by_page.get(page_number, self.canvas)
            self.page_input.setText(str(page_number + 1))
        callback = self._selection_action
        if callback: callback(pdf.Rect(rect))
        if not self._selection_persistent and not self._active_text_annotation:
            self.cancel_tool()

    def _annotate(self, kind, rect, text=""):
        self._guard(lambda: self.document.annotate(
            self.page_number, kind, rect=self.document.page_rect(self.page_number, rect),
            text=text, style=getattr(self, "_annotation_style", None)))
        self._after_edit()

    def annotation_defaults(self):
        dialog = AnnotationPropertiesDialog(getattr(self, "_annotation_style", None), self, defaults=True)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._annotation_style = dialog.values()
            for canvas in self._canvas_by_page.values():
                if isinstance(canvas, PageCanvas):
                    canvas.annotation_style = self._annotation_style
                    canvas.update()
            self._set_status("新的批注将使用此颜色、线宽、不透明度和作者", 4000)

    def start_text_markup(self, kind, text=""):
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return False
        if self._page_manager_active:
            self._switch_tab(4)
        if not self.set_canvas_mode("markup"):
            return False
        self._markup_kind, self._markup_text = kind, text
        self._ensure_annotations_visible()
        self._set_status("沿文字拖动选择，可跨行或反向选择；可连续标注，Esc 退出")
        return True

    def _preview_markup_selection(self, points, page_number):
        if not self.document or self._tool_mode != "markup":
            return
        canvas = self._canvas_by_page.get(page_number)
        if not isinstance(canvas, PageCanvas):
            return
        pdf_points = [self.document.page_point(page_number, point) for point in points]
        quads = self.document.text_selection_quads(page_number, *pdf_points)
        matrix = self.document._page(page_number).rotation_matrix
        canvas.markup_quads = [quad * matrix for quad in quads]
        canvas.update()

    def _markup_selected(self, points, page_number):
        if not self.document or self._tool_mode != "markup":
            return
        self.page_number = page_number
        self.canvas = self._canvas_by_page.get(page_number, self.canvas)
        pdf_points = [self.document.page_point(page_number, point) for point in points]
        try:
            self.document.annotate(
                page_number, self._markup_kind, points=pdf_points, text=self._markup_text,
                style=getattr(self, "_annotation_style", None))
        except ValueError as error:
            self._set_status(str(error), 4000)
            return
        except Exception as error:
            QMessageBox.warning(self, "添加批注失败", describe_error(error))
            return
        self._after_annotation_edit(page_number)

    def start_caret(self):
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return False
        text, ok = QInputDialog.getMultiLineText(self, "插入符", "建议插入的文字：")
        if not ok or not text.strip():
            return False
        if self._page_manager_active:
            self._switch_tab(4)
        self._caret_text = text
        if not self.set_canvas_mode("caret"):
            return False
        self._ensure_annotations_visible()
        self._set_status("点击页面中的插入位置；可连续添加插入符，Esc 退出")
        return True

    def start_replacement(self):
        if not self._need_document():
            return False
        text, ok = QInputDialog.getMultiLineText(self, "替换符", "建议替换为：")
        if not ok or not text.strip():
            return False
        if not self.start_text_markup("replace", text):
            return False
        self._set_status("沿要替换的文字拖动选择；建议文字写入批注，原文保留，Esc 退出")
        return True

    def add_shape_annotation(self, kind):
        if kind not in ("line", "arrow", "rectangle", "ellipse",
                        "area_highlight"):
            return False
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return False
        if self._page_manager_active:
            self._switch_tab(4)
        if not self.set_canvas_mode(kind):
            return False
        self._ensure_annotations_visible()
        instructions = {
            "line": "拖动绘制直线；可连续绘制，Esc 退出",
            "arrow": "从起点拖向箭头位置；可连续绘制，Esc 退出",
            "rectangle": "在页面内拖动绘制矩形；可连续绘制，Esc 退出",
            "ellipse": "在页面内拖动绘制椭圆；可连续绘制，Esc 退出",
            "area_highlight": "在页面内拖动绘制区域高亮；可连续绘制，Esc 退出",
        }
        self._set_status(instructions[kind])
        return True

    def _line_drawn(self, points, page_number):
        if not self.document or self._tool_mode not in ("line", "arrow"):
            return
        self.page_number = page_number
        self.canvas = self._canvas_by_page.get(page_number, self.canvas)
        pdf_points = [self.document.page_point(page_number, point) for point in points]
        try:
            self.document.annotate(
                page_number, self._tool_mode, points=pdf_points,
                style=getattr(self, "_annotation_style", None))
        except Exception as error:
            QMessageBox.warning(self, "添加批注失败", describe_error(error))
            return
        self._after_annotation_edit(page_number)

    def _shape_drawn(self, kind, rect, page_number):
        if not self.document or self._tool_mode != kind:
            return
        self.page_number = page_number
        self.canvas = self._canvas_by_page.get(page_number, self.canvas)
        page_rect = self.document.page_rect(page_number, rect)
        try:
            self.document.annotate(
                page_number, kind, rect=page_rect,
                style=getattr(self, "_annotation_style", None))
        except Exception as error:
            QMessageBox.warning(self, "添加批注失败", describe_error(error))
            return
        self._after_annotation_edit(page_number)

    def add_freetext_annotation(self):
        if not self._need_document(): return False
        if self._page_manager_active:
            self._switch_tab(0)
        if not self._resolve_pending_inline_edits():
            return False
        return self.select_region(self._begin_text_annotation, persistent=False,
                                  show_annotations=True)

    def _select_text_annotation(self, point, number):
        if self.document and self._select_page_text(point, number):
            return
        if not self.document or not self.annotations_visible:
            return
        pdf_point = self.document.page_point(number, point)
        entries = self.document.editable_freetext_annotations(number)
        selected = next((item for item in reversed(entries) if item["rect"].contains(pdf_point)), None)
        if selected is None:
            page_entries = [item for item in self.document.annotation_list()
                            if item["page"] == number and item["rect"].contains(pdf_point)]
            if page_entries:
                self._edit_annotation_properties(page_entries[-1])
            return
        if self._active_text_annotation and not self._resolve_text_annotation():
            return
        selected = dict(selected)
        rect = self.document.display_rect(number, selected["rect"])
        self._begin_text_annotation(rect, number=number, values=selected, xref=selected["xref"])

    def _begin_text_annotation(self, rect, number=None, values=None, xref=None):
        number = getattr(self, "_selection_page_number", self.page_number) if number is None else number
        canvas = self._canvas_by_page.get(number)
        if self._view_mode == "continuous" and isinstance(canvas, PagePlaceholder):
            self._render_canvas(number)
            canvas = self._canvas_by_page.get(number)
        if not isinstance(canvas, PageCanvas):
            self._set_status("该页面尚未加载，请稍后再试", 3000)
            self.cancel_tool()
            return
        width, height = self.document.page_size(number)
        draft_rect = pdf.Rect(rect) & pdf.Rect(0, 0, width, height)
        if draft_rect.width < 24 or draft_rect.height < 18:
            self.cancel_tool()
            self._set_status("请在页面内框选更大的文字批注区域", 3500)
            return
        self.cancel_tool()
        draft = InlineTextAnnotation(canvas, draft_rect)
        draft.confirmed.connect(self._commit_text_annotation)
        draft.cancelled.connect(self._cancel_text_annotation)
        draft.preview_requested.connect(self._preview_text_annotation)
        self._active_text_annotation = draft
        self._active_text_annotation_page = number
        self._active_text_annotation_xref = xref
        draft.editor.document().undoAvailable.connect(self._refresh_actions)
        draft.editor.document().redoAvailable.connect(self._refresh_actions)
        draft.editor.textChanged.connect(self._refresh_actions)
        if values:
            draft.restore(values)
        self._set_status("正在编辑文字批注；确定写入 PDF，取消或 Esc 放弃修改")
        self._refresh_actions()

    def _preview_text_annotation(self):
        draft = getattr(self, "_active_text_annotation", None)
        if not draft or not self.document:
            return
        values = draft.values()
        if not values["text"].strip():
            draft.set_preview(QPixmap(), "先输入批注内容再预览")
            return
        try:
            number = self._active_text_annotation_page
            pixmap = self.document.preview_freetext_annotation(
                number, self.document.page_rect(number, values["rect"]), values["text"],
                values["fontsize"], values["color"], values["align"],
                scale=max(.1, draft.scale), replace_xref=self._active_text_annotation_xref,
                font_family=values["font_family"], bold=values["bold"],
                italic=values["italic"], fill_color=values["fill_color"])
            draft.set_preview(QPixmap.fromImage(self._render(pixmap)))
        except Exception as error:
            draft.show_error(f"无法预览：{describe_error(error)}")

    def _commit_text_annotation(self):
        draft = getattr(self, "_active_text_annotation", None)
        if not draft or not self.document:
            return
        values = draft.values()
        if not values["text"].strip():
            draft.show_error("先输入文字批注内容")
            return
        number = self._active_text_annotation_page
        try:
            self.document.add_freetext_annotation(
                number, self.document.page_rect(number, values["rect"]), values["text"],
                values["fontsize"], values["color"], values["align"],
                replace_xref=self._active_text_annotation_xref,
                font_family=values["font_family"], bold=values["bold"],
                italic=values["italic"], fill_color=values["fill_color"])
        except Exception as error:
            draft.show_error(f"无法添加批注：{describe_error(error)}")
            return
        self._active_text_annotation = None
        draft.dispose()
        self._after_edit()
        self._refresh_actions()
        self._set_status("文字批注已添加，可撤销或保存到本地", 4000)

    def _cancel_text_annotation(self):
        draft = getattr(self, "_active_text_annotation", None)
        if not draft:
            return
        self._active_text_annotation = None
        draft.dispose()
        self._set_status("已取消文字批注，文档未修改", 3000)

    def _resolve_text_annotation(self):
        if not getattr(self, "_active_text_annotation", None):
            return True
        buttons = (QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                   | QMessageBox.StandardButton.Cancel)
        choice = QMessageBox.question(
            self, "未确认的文字批注", "是否将当前文字批注添加到 PDF？",
            buttons, QMessageBox.StandardButton.Save)
        if choice == QMessageBox.StandardButton.Cancel:
            return False
        if choice == QMessageBox.StandardButton.Discard:
            self._cancel_text_annotation()
            return True
        self._commit_text_annotation()
        return self._active_text_annotation is None

    def _resolve_page_text(self):
        if not self._active_page_text:
            return True
        if not self._active_page_text.editor.toPlainText().strip():
            self._cancel_page_text()
            return True
        buttons = (QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard
                   | QMessageBox.StandardButton.Cancel)
        choice = QMessageBox.question(
            self, "未完成的文字对象", "是否将当前文字和格式插入页面？",
            buttons, QMessageBox.StandardButton.Save)
        if choice == QMessageBox.StandardButton.Cancel:
            return False
        if choice == QMessageBox.StandardButton.Discard:
            self._cancel_page_text()
            return True
        self._commit_page_text()
        return self._active_page_text is None

    def _resolve_pending_inline_edits(self):
        if not self._resolve_text_annotation() or not self._resolve_page_text():
            return False
        if self._active_form_editor:
            self._commit_active_form_editor()
        return self._active_form_editor is None

    def _begin_page_text(self, point, number=None, values=None):
        number = self.page_number if number is None else number
        if self._active_page_text:
            if self._active_page_text.editor.toPlainText().strip():
                self._commit_page_text()
            else:
                self._cancel_page_text()
            if self._active_page_text:
                return
        if self._active_text_annotation and not self._resolve_text_annotation():
            return
        if values is None:
            hit = self._page_text_at(point, number)
            if hit:
                values = dict(hit)
                values["rect"] = tuple(self.document.display_rect(number, hit["rect"]))
        canvas = self._canvas_by_page.get(number)
        if self._view_mode == "continuous" and isinstance(canvas, PagePlaceholder):
            self._render_canvas(number)
            canvas = self._canvas_by_page.get(number)
        if not isinstance(canvas, PageCanvas):
            self._set_status("该页正在加载，请稍后再点击", 3000)
            return
        self.page_number = number
        if values:
            point = values["rect"][:2]
        width, height = self.document.page_size(number)
        x = max(0, min(float(point[0]), max(0, width - 60)))
        y = max(0, min(float(point[1]), max(0, height - 34)))
        self._show_page_text_toolbar()
        toolbar = self._page_text_toolbar
        draft = InlinePageText(canvas, (x, y), toolbar)
        draft.committed.connect(self._commit_page_text)
        draft.cancelled.connect(self._exit_page_text_tool)
        draft.preview_requested.connect(self._preview_page_text)
        self._active_page_text = draft
        self._active_page_text_page = number
        draft.editor.document().undoAvailable.connect(self._refresh_actions)
        draft.editor.document().redoAvailable.connect(self._refresh_actions)
        draft.editor.textChanged.connect(self._refresh_actions)
        if values:
            draft.object_id = values.get("id")
            toolbar.font_size.setValue(values["fontsize"])
            toolbar.font_family.setCurrentText(values["family"])
            toolbar.bold.setChecked(values["bold"])
            toolbar.italic.setChecked(values["italic"])
            toolbar.underline.setChecked(values["underline"])
            toolbar.align_buttons[values["align"]].setChecked(True)
            toolbar.color = QColor.fromRgbF(*values["color"])
            toolbar.border_width.setValue(values["border_width"])
            toolbar.border_color = QColor.fromRgbF(*values["border_color"])
            toolbar.background.setChecked(values["fill_color"] is not None)
            if values["fill_color"]:
                toolbar.background_color = QColor.fromRgbF(*values["fill_color"])
            toolbar._refresh_color_swatches()
            draft.editor.setPlainText(values["text"])
            draft.resize(round((values["rect"][2] - values["rect"][0]) * draft.scale),
                         round((values["rect"][3] - values["rect"][1]) * draft.scale))
            draft._refresh_editor_style()
            if draft.object_id:
                pixmap = self.document.render_without_page_text(number, draft.object_id, self.zoom)
                canvas.set_page(QPixmap.fromImage(self._render(pixmap)), self.zoom)
        toolbar.set_editing(True, bool(draft.editor.toPlainText().strip()))
        toolbar.delete_button.setEnabled(draft.object_id is not None)
        self._set_status("文字框已放置；输入内容并设置样式，然后点击“完成”或按 ⌘Enter")
        self._refresh_actions()

    def _page_text_options(self, draft):
        values = draft.values()
        return (values["text"], values["fontsize"], values["family"], values["color"],
                values["bold"], values["italic"], values["underline"], values["align"],
                values["border_width"], values["border_color"], values["fill_color"])

    def _preview_page_text(self):
        draft = self._active_page_text
        if not draft or not draft.editor.toPlainText().strip():
            if draft:
                draft.set_preview(QPixmap(), "先输入文字再预览")
            return
        try:
            values = draft.values()
            number = self._active_page_text_page
            pixmap = self.document.preview_styled_text(
                number, self.document.page_rect(number, values["rect"]),
                *self._page_text_options(draft), scale=draft.scale,
                replace_id=draft.object_id)
            draft.set_preview(QPixmap.fromImage(self._render(pixmap)))
        except Exception as error:
            message = describe_error(error)
            draft.show_error(message)
            self._set_status(message)

    def _commit_page_text(self):
        draft = self._active_page_text
        if not draft or not self.document:
            return
        try:
            number = self._active_page_text_page
            values = draft.values()
            self.document.add_styled_text(
                number, self.document.page_rect(number, values["rect"]),
                *self._page_text_options(draft), replace_id=draft.object_id)
        except Exception as error:
            message = describe_error(error)
            draft.show_error(message)
            self._set_status(message)
            return
        self._active_page_text = None
        self._active_page_text_page = None
        draft.dispose()
        if self._page_text_toolbar:
            self._page_text_toolbar.set_editing(False)
        self._after_edit()
        self._refresh_actions()
        self._set_status("文字已插入页面，可继续点击添加文字或撤销", 4000)

    def _cancel_page_text(self):
        draft = getattr(self, "_active_page_text", None)
        if not draft:
            return
        number = self._active_page_text_page
        replacing = draft.object_id is not None
        self._active_page_text = None
        self._active_page_text_page = None
        draft.dispose()
        if self._page_text_toolbar:
            self._page_text_toolbar.set_editing(False)
        if replacing and self.document and number in self._canvas_by_page:
            self._rendered_pages.discard(number)
            self._render_canvas(number)
        self._refresh_actions()
        self._set_status("已取消插入文字，文档未修改", 3000)

    def _page_text_at(self, point, number):
        pdf_point = self.document.page_point(number, point)
        return next((item for item in reversed(self.document.editable_page_texts(number))
                     if not item.get("group_id")
                     and item["rect"].contains(pdf_point)), None)

    def _select_page_text(self, point, number):
        selected = self._page_text_at(point, number)
        if selected is None:
            return False
        if not self._resolve_pending_inline_edits():
            return True
        self._active_tool_label = "insert_text"
        if not self.set_canvas_mode("insert_text"):
            self._active_tool_label = None
            return True
        self._begin_page_text(point, number)
        return True

    def add_note(self):
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return False
        text, ok = QInputDialog.getMultiLineText(self, "添加便签", "便签内容：")
        if not ok or not text.strip():
            return False
        if self._page_manager_active:
            self._switch_tab(4)
        self._note_text = text
        if not self.set_canvas_mode("note"):
            return False
        self._ensure_annotations_visible()
        self._set_status("点击页面放置注解；可连续添加，Esc 退出")
        return True

    def start_ink(self):
        if not self._need_document() or not self.set_canvas_mode('ink'):
            return False
        self._ensure_annotations_visible()
        self._set_status("按住鼠标左键手绘；按 Esc 取消")
        return True

    def _ink_drawn(self, points, page_number=None):
        if page_number is not None:
            self.page_number = page_number
            self.canvas = self._canvas_by_page.get(page_number, self.canvas)
        pdf_points = [self.document.page_point(self.page_number, point) for point in points]
        try:
            self.document.annotate(
                self.page_number, "ink", points=pdf_points,
                style=getattr(self, "_annotation_style", None))
        except Exception as error:
            QMessageBox.warning(self, "添加批注失败", describe_error(error))
            return
        self._after_annotation_edit(self.page_number)

    def _show_page_text_toolbar(self):
        if self._page_text_toolbar is None:
            toolbar = PageTextToolbar(self.page_text_context)
            toolbar.commit_requested.connect(self._commit_page_text)
            toolbar.cancel_requested.connect(self._exit_page_text_tool)
            toolbar.delete_requested.connect(self._delete_selected_page_text)
            self.page_text_scroll.setWidget(toolbar)
            self._page_text_toolbar = toolbar
        self.page_text_context.show()
        self._page_text_toolbar.show()

    def _hide_page_text_toolbar(self):
        toolbar = getattr(self, "_page_text_toolbar", None)
        if toolbar is None:
            return
        self.page_text_scroll.takeWidget()
        toolbar.hide()
        toolbar.deleteLater()
        self._page_text_toolbar = None
        self.page_text_context.hide()

    def _exit_page_text_tool(self):
        self._cancel_page_text()
        self._hide_page_text_toolbar()
        self._active_tool_label = None
        self.set_canvas_mode("select")

    def _delete_selected_page_text(self):
        draft = self._active_page_text
        if draft is None or draft.object_id is None:
            return
        number = self._active_page_text_page
        try:
            self.document.remove_page_text(number, draft.object_id)
        except Exception as error:
            self._set_status(describe_error(error))
            return
        self._active_page_text = None
        self._active_page_text_page = None
        draft.dispose()
        self._page_text_toolbar.set_editing(False)
        self._after_edit()
        self._set_status("已删除所选文字，可撤销", 3500)

    def add_text(self):
        if not self._need_document(): return False
        if not self._resolve_pending_inline_edits():
            return False
        if self._page_manager_active:
            self._switch_tab(0)
        self._show_page_text_toolbar()
        if not self.set_canvas_mode("insert_text"):
            self._hide_page_text_toolbar()
            return False
        self._set_status("先设置文字样式，再点击页面位置输入文字；完成后可继续添加")
        return True

    def edit_content(self):
        if not self._need_document() or not self.set_canvas_mode("edit"):
            return False
        self._set_status("点击页面中的已有文字或图片进行编辑；按 Esc 退出选择")
        return True

    def _edit_object_at(self, point, page_number, context_menu=False):
        if not self.document or self._tool_mode not in ("edit", "form", "caret", "note"):
            return
        self.page_number = page_number
        self.canvas = self._canvas_by_page.get(page_number, self.canvas)
        pdf_point = self.document.page_point(page_number, point)
        if self._tool_mode in ("caret", "note"):
            page = self.document._page(page_number)
            if not (page.rect * page.derotation_matrix).contains(pdf_point):
                return
            self._guard(lambda: self.document.annotate(
                page_number, self._tool_mode, rect=pdf.Rect(pdf_point.x, pdf_point.y,
                                                    pdf_point.x + 1, pdf_point.y + 1),
                text=self._caret_text if self._tool_mode == "caret" else self._note_text,
                style=getattr(self, "_annotation_style", None)))
            self._after_edit()
            return
        if self._tool_mode == "form":
            field = next((item for item in self.document.form_fields_for_page(page_number)
                          if item["rect"].contains(pdf_point)), None)
            if field is None:
                self._set_status("点击表单输入框、复选框或下拉框；Esc 退出", 3500)
                return
            self._begin_form_edit(field, page_number)
            return
        furniture = next((item for item in self.document.editable_page_texts(page_number)
                          if item.get("group_id") and item["rect"].contains(pdf_point)), None)
        if furniture is not None:
            self._edit_page_furniture(group_id=furniture["group_id"])
            return
        page_text = next((item for item in reversed(self.document.editable_page_texts(page_number))
                          if not item.get("group_id") and item["rect"].contains(pdf_point)), None)
        if page_text is not None and self._tool_mode == "edit":
            canvas = self._canvas_by_page.get(page_number)
            if isinstance(canvas, PageCanvas):
                display_rect = self.document.display_rect(page_number, page_text["rect"])
                selected = {**page_text, "source_rect": page_text["rect"],
                            "rect": display_rect}
                canvas.set_text_object_selection(selected)
            self.page_number = page_number
            if not context_menu:
                self._set_status("已选中新增文字：拖动移动；右键可编辑或删除", 4500)
                return
            menu = QMenu(self)
            edit = menu.addAction("编辑文字…")
            delete = menu.addAction("删除文字")
            action = menu.exec(QCursor.pos())
            if action is edit:
                if self._resolve_pending_inline_edits():
                    display_rect = self.document.display_rect(page_number, page_text["rect"])
                    values = {**page_text, "rect": tuple(display_rect)}
                    self._active_tool_label = "insert_text"
                    if self.set_canvas_mode("insert_text"):
                        self._begin_page_text(display_rect[:2], page_number, values=values)
                    else:
                        self._active_tool_label = None
            elif action is delete and QMessageBox.question(
                    self, "删除文字", "确定删除所选文字吗？") == QMessageBox.StandardButton.Yes:
                self._guard(lambda: self.document.remove_page_text(page_number, page_text["id"]))
                self._after_edit()
            return
        if self._select_page_text(point, page_number):
            return
        images = self.document.image_objects(page_number)
        image = next((item for item in reversed(images)
                      if item["rect"].contains(pdf_point)), None)
        spans = self.document.editable_text_spans(page_number)
        if image is not None and any(span["rect"].contains(pdf_point) for span in spans):
            # A page-sized background image must not intercept foreground text.
            # Keep images selectable when they were painted above the text.
            _, paint_bounds = self.document.content_paint_records(page_number)
            for kind, bounds in reversed(paint_bounds):
                if pdf.Rect(bounds).contains(pdf_point):
                    if kind in ("fill-text", "stroke-text"):
                        image = None
                        break
                    if kind == "fill-image":
                        break
        if image is not None:
            canvas = self._canvas_by_page.get(page_number)
            if isinstance(canvas, PageCanvas):
                canvas.set_image_selection({
                    **image, "source_rect": image["rect"],
                    "rect": self.document.display_rect(page_number, image["rect"]),
                })
            if not context_menu:
                self._set_status("图片已选中：拖动边框移动或缩放；右键打开图片菜单", 5000)
                return
            menu = QMenu(self)
            replace = menu.addAction("替换图片…")
            properties = menu.addAction("图片属性（位置、裁剪、透明度）…")
            delete = menu.addAction("删除图片")
            action = menu.exec(QCursor.pos())
            if action is replace:
                path, _ = QFileDialog.getOpenFileName(self, "选择替换图片", str(Path.home()), "图片 (*.png *.jpg *.jpeg *.bmp *.tif)")
                if path:
                    self._guard(lambda: self.document.replace_image(
                        page_number, image["xref"], image["rect"], path,
                        image.get("rotation", 0), image.get("opacity", 1.0)))
                    self._after_edit()
            elif action is properties:
                dialog = ImageObjectDialog(self, image["rect"], image.get("rotation", 0),
                                           image.get("opacity", 1.0))
                if dialog.exec() == QDialog.DialogCode.Accepted:
                    new_rect = dialog.values()
                    self._guard(lambda: self.document.move_image(
                        page_number, image["xref"], image["rect"], new_rect,
                        dialog.rotation_value(), dialog.keep_aspect.isChecked(),
                        dialog.opacity_value(), dialog.crop_margins()))
                    self._after_edit()
            elif action is delete:
                if QMessageBox.question(self, "删除图片", "确定删除所选图片吗？") == QMessageBox.StandardButton.Yes:
                    self._guard(lambda: self.document.delete_image(page_number, image["xref"], image["rect"]))
                    self._after_edit()
            return

        canvas = self._canvas_by_page.get(page_number)
        if isinstance(canvas, PageCanvas):
            canvas.clear_image_selection()
        candidates = [(index, span) for index, span in enumerate(spans)
                      if span["rect"].contains(pdf_point)]
        if not candidates:
            candidates = [(index, span) for index, span in enumerate(spans)
                          if abs((span["rect"].x0 + span["rect"].x1) / 2 - pdf_point.x) < 18
                          and abs((span["rect"].y0 + span["rect"].y1) / 2 - pdf_point.y) < 12]
        if not candidates:
            annotations = [item for item in self.document.annotation_list()
                           if item["page"] == page_number
                           and item["kind"] in {"Text", "FreeText", "Caret", "Square", "Circle", "Stamp", "Popup"}
                           and item["rect"].contains(pdf_point)]
            if annotations:
                selected_annotation = annotations[-1]
                canvas = self._canvas_by_page.get(page_number)
                if isinstance(canvas, PageCanvas):
                    canvas.set_annotation_selection({
                        **selected_annotation,
                        "source_rect": selected_annotation["rect"],
                        "rect": self.document.display_rect(page_number, selected_annotation["rect"]),
                    })
                self.page_number = page_number
                if not context_menu:
                    self._set_status("批注已选中：拖动移动；右键打开批注属性或删除", 4500)
                    return
                menu = QMenu(self)
                properties = menu.addAction("批注属性…")
                delete = menu.addAction("删除批注")
                action = menu.exec(QCursor.pos())
                if action is properties:
                    self._edit_annotation_properties(selected_annotation)
                elif action is delete and QMessageBox.question(
                        self, "删除批注", "确定删除所选批注吗？") == QMessageBox.StandardButton.Yes:
                    self._guard(lambda: self.document.remove_annotations([selected_annotation]))
                    self._after_edit()
                return
            canvas = self._canvas_by_page.get(page_number)
            if isinstance(canvas, PageCanvas):
                canvas.set_annotation_selection(None)
            self._set_status("没有选中可编辑的文字或图片；新增内容请用“插入文字/图片”", 5000)
            return
        index, span = min(candidates, key=lambda pair: abs(
            (pair[1]["rect"].x0 + pair[1]["rect"].x1) / 2 - pdf_point.x) + abs(
            (pair[1]["rect"].y0 + pair[1]["rect"].y1) / 2 - pdf_point.y))
        if not context_menu:
            dialog = TextObjectDialog(self, span, self.document, page_number, index)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                rgb = tuple(channel / 255 for channel in (dialog.color.red(), dialog.color.green(), dialog.color.blue()))
                self._guard(lambda: self.document.replace_text_span(page_number, index,
                            dialog.text.text(), dialog.font_size.value(), rgb))
                self._after_edit()
            return
        menu = QMenu(self)
        edit = menu.addAction("编辑文字…")
        delete = menu.addAction("删除文字")
        action = menu.exec(QCursor.pos())
        if action is edit:
            dialog = TextObjectDialog(self, span, self.document, page_number, index)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                rgb = tuple(channel / 255 for channel in (dialog.color.red(), dialog.color.green(), dialog.color.blue()))
                self._guard(lambda: self.document.replace_text_span(page_number, index,
                            dialog.text.text(), dialog.font_size.value(), rgb))
                self._after_edit()
        elif action is delete:
            if QMessageBox.question(self, "删除文字", "确定删除所选文字吗？") == QMessageBox.StandardButton.Yes:
                self._guard(lambda: self.document.delete_text_span(page_number, index))
                self._after_edit()

    def _drag_annotation(self, page_number, item, rect):
        if not self.document or self._tool_mode != "edit":
            return
        target_rect = self.document.page_rect(page_number, rect)
        try:
            moved = self.document.move_annotation(page_number, item["xref"], target_rect)
        except Exception as error:
            self._set_status(describe_error(error), 4000)
            return
        if moved:
            self._after_edit()
            canvas = self._canvas_by_page.get(page_number)
            if isinstance(canvas, PageCanvas):
                canvas.set_annotation_selection({
                    **item,
                    "source_rect": target_rect,
                    "rect": self.document.display_rect(page_number, target_rect),
                })
            self._set_status("批注已移动，可撤销", 3500)

    def _drag_page_text(self, page_number, item, display_rect):
        if not self.document:
            return
        target_rect = self.document.page_rect(page_number, display_rect)
        try:
            self.document.move_page_text(page_number, item["id"], target_rect)
            self.page_number = page_number
            self._after_edit()
            canvas = self._canvas_by_page.get(page_number)
            if isinstance(canvas, PageCanvas):
                updated = next((entry for entry in self.document.editable_page_texts(page_number)
                                if entry["id"] == item["id"]), None)
                if updated:
                    canvas.set_text_object_selection({
                        **updated, "source_rect": updated["rect"],
                        "rect": self.document.display_rect(page_number, updated["rect"]),
                    })
            self._set_status("文字对象位置已更新，可撤销", 3500)
        except Exception as error:
            self._set_status(f"移动文字失败：{describe_error(error)}", 4000)

    def _drag_image(self, page_number, image, new_rect):
        if not self.document:
            return
        source_rect = image.get("source_rect", image["rect"])
        target_rect = self.document.page_rect(page_number, new_rect)
        if target_rect.width < 1 or target_rect.height < 1:
            self._set_status("图片宽度和高度至少保留 1 磅", 3500)
            return
        try:
            self.document.move_image(
                page_number, image["xref"], source_rect, target_rect,
                image.get("rotation", 0), False, image.get("opacity", 1.0))
            self.page_number = page_number
            self._after_edit()
            canvas = self._canvas_by_page.get(page_number)
            if isinstance(canvas, PageCanvas):
                candidates = [item for item in self.document.image_objects(page_number)
                              if item["xref"] == image["xref"]]
                selected = min(candidates, key=lambda item: sum(
                    abs(a - b) for a, b in zip(item["rect"], target_rect)), default=None)
                if selected:
                    canvas.set_image_selection({
                        **selected, "source_rect": selected["rect"],
                        "rect": self.document.display_rect(page_number, selected["rect"]),
                    })
            self._set_status("图片位置或尺寸已更新，可撤销", 3500)
        except Exception as error:
            QMessageBox.warning(self, "图片编辑失败", describe_error(error))

    def _rotate_image(self, page_number, image):
        rect = pdf.Rect(image["rect"])
        center_x, center_y = (rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2
        rotated_rect = pdf.Rect(center_x - rect.height / 2, center_y - rect.width / 2,
                                center_x + rect.height / 2, center_y + rect.width / 2)
        self._drag_image(page_number, {**image, "rotation": (image.get("rotation", 0) + 90) % 360},
                         rotated_rect)

    def add_image(self):
        if not self._need_document(): return False
        path, _ = QFileDialog.getOpenFileName(self, "选择图片", str(Path.home()), "图片 (*.png *.jpg *.jpeg *.bmp *.tif)")
        if not path:
            return False
        return self.select_region(
            lambda rect: (self._guard(lambda: self.document.add_image(
                self.page_number, self.document.page_rect(self.page_number, rect), path)),
                self._after_edit()), persistent=False)

    def start_crop_selection(self):
        if not self._need_document():
            return False
        if not self._resolve_pending_inline_edits():
            return False
        pages = self._selected_pages() if self._page_manager_active else [self.page_number]
        self.page_number = pages[0]
        self._crop_initial_pages = pages
        return self.select_region(self._crop_region, persistent=False)

    def _crop_region(self, rect):
        pages = getattr(self, "_crop_initial_pages", [self.page_number])
        self._crop_initial_pages = None
        dialog = CropPagesDialog(
            self.document, self.page_number, pdf.Rect(rect), pages, self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            spec = dialog.accepted_specification()
            self.document.crop_pages_by_margins(spec["pages"], spec["margins"])
            self.page_number = spec["pages"][0]
            self._after_edit()
            self._set_status(f"已裁剪 {len(spec['pages'])} 页，可撤销", 4000)
        except Exception as error:
            QMessageBox.warning(self, "裁剪页面失败", describe_error(error))

    def redact_region(self):
        if not self._need_document():
            return False
        return self.select_region(self._review_redaction, persistent=False)

    def _review_redaction(self, rect):
        number = getattr(self, "_selection_page_number", self.page_number)
        width, height = self.document.page_size(number)
        rect = pdf.Rect(rect) & pdf.Rect(0, 0, width, height)
        if rect.width < 4 or rect.height < 4:
            self._set_status("选区必须位于页面范围内", 3500)
            return
        canvas = self._canvas_by_page.get(number)
        if isinstance(canvas, PageCanvas) and not canvas.image.isNull():
            page_image = canvas.image
            scale = canvas.scale
        else:
            page_image = QPixmap.fromImage(
                self._render(self.document.render_page(number, self.zoom,
                                                       annots=self.annotations_visible)))
            scale = self.zoom
        # Redaction annotations use the unrotated page coordinate space.
        pdf_rect = self.document.page_rect(number, rect)
        try:
            result_pixmap = self.document.preview_redaction(number, [pdf_rect], scale)
            result_image = self._render(result_pixmap)
        except Exception as error:
            QMessageBox.warning(self, "涂黑预览失败", describe_error(error))
            return
        dialog = RedactionPreviewDialog(
            self, number + 1, page_image, rect, scale, result_image=result_image)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self._set_status("已取消涂黑；文档未修改", 4000)
            return
        try:
            self.document.redact(number, [pdf_rect])
            self._after_edit()
            self._set_status("选区内容已移除，可撤销；保存后无法恢复", 5000)
        except Exception as error:
            QMessageBox.warning(self, "涂黑失败", describe_error(error))

    def add_page_numbers(self):
        self._edit_page_furniture(page_numbers=True)

    def add_watermark(self):
        if not self._need_document():
            return
        try:
            dialog = WatermarkDialog(self.document, self.page_number, self)
            result = dialog.exec()
            if result == QDialog.DialogCode.Accepted:
                specification = dialog.accepted_specification()
                watermark_id = dialog.selected_watermark_id()
                pages = (list(range(self.document.page_count))
                         if specification.get("all_pages") else
                         list(specification.get("pages", ())))
                page_filter = specification.get("page_filter", "全部页面")
                if page_filter == "仅奇数页":
                    pages = [number for number in pages if (number + 1) % 2]
                elif page_filter == "仅偶数页":
                    pages = [number for number in pages if not (number + 1) % 2]
                total = len(pages) + (self.document.page_count if watermark_id else 0)
                with self._page_progress("应用水印", "应用水印", total) as report:
                    self.document.apply_watermark(
                        specification, watermark_id=watermark_id,
                        progress_callback=report,
                    )
                self._after_edit()
                self._set_status("水印已更新，可撤销", 4000)
            elif result == 2 and dialog.deleted_watermark_id():
                with self._page_progress(
                        "删除水印", "删除水印", self.document.page_count) as report:
                    self.document.remove_watermark(
                        dialog.deleted_watermark_id(), progress_callback=report)
                self._after_edit()
                self._set_status("水印已删除，可撤销", 4000)
        except InterruptedError:
            self._set_status("已取消水印操作，文档保持不变", 4000)
        except Exception as error:
            QMessageBox.warning(self, "水印操作失败", describe_error(error))

    def add_header_footer(self):
        self._edit_page_furniture(page_numbers=False)

    def _edit_page_furniture(self, page_numbers=False, group_id=None):
        if not self._need_document():
            return
        if not self._resolve_pending_inline_edits():
            return
        try:
            dialog = PageFurnitureDialog(
                self.document, self.page_number, self, page_numbers=page_numbers)
            if group_id:
                index = dialog.saved.findData(group_id)
                if index >= 0:
                    dialog.saved.setCurrentIndex(index)
            result = dialog.exec()
            if result == QDialog.DialogCode.Accepted:
                specification = dialog.accepted_specification()
                group_id = dialog.selected_group_id()
                pages = (list(range(self.document.page_count))
                         if specification.get("all_pages") else
                         list(specification.get("pages", ())))
                scope = specification.get("scope_mode", "全部页面")
                if scope == "从当前页开始":
                    pages = list(range(
                        int(specification.get("scope_start_page", 0)),
                        self.document.page_count))
                elif scope == "仅当前页添加":
                    pages = [int(specification.get("scope_start_page", 0))]
                page_filter = specification.get("page_filter", "全部页面")
                if page_filter == "仅奇数页":
                    pages = [number for number in pages if (number + 1) % 2]
                elif page_filter == "仅偶数页":
                    pages = [number for number in pages if not (number + 1) % 2]
                total = len(pages) * 2 + (self.document.page_count if group_id else 0)
                with self._page_progress(
                        "应用页眉、页脚或页码", "应用页面文字", total) as report:
                    self.document.apply_page_furniture(
                        specification, group_id=group_id, progress_callback=report)
                self._after_edit()
                self._set_status("页眉、页脚或页码已更新，可撤销", 4000)
            elif result == 2 and dialog.deleted_group_id():
                with self._page_progress(
                        "删除页眉、页脚或页码", "删除页面文字",
                        self.document.page_count) as report:
                    self.document.remove_page_furniture(
                        dialog.deleted_group_id(), progress_callback=report)
                self._after_edit()
                self._set_status("页眉、页脚或页码已删除，可撤销", 4000)
        except InterruptedError:
            self._set_status("已取消页面文字操作，文档保持不变", 4000)
        except Exception as error:
            QMessageBox.warning(self, "页眉、页脚或页码操作失败", describe_error(error))

    def add_visual_signature(self):
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return False
        dialog = SignatureDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return False
        try:
            image_data = dialog.image_bytes()
        except Exception as error:
            QMessageBox.warning(self, "签名图样无效", describe_error(error))
            return False

        def place_signature(rect):
            try:
                page_number = self.page_number
                self.document.add_image_bytes(
                    page_number, self.document.page_rect(page_number, rect), image_data,
                    rotate=self.document._page(page_number).rotation)
                self._after_edit()
                self._set_status("外观签名已嵌入，可撤销；它不含证书数字签名", 5000)
            except Exception as error:
                QMessageBox.warning(self, "添加签名失败", describe_error(error))

        return self.select_region(place_signature, persistent=False)

    def show_annotations(self):
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return
        entries = self.document.annotation_list()
        if not entries:
            QMessageBox.information(self, "批注管理", "当前文档没有批注。")
            return
        dialog = AnnotationsDialog(entries, self)

        def navigate():
            entry = dialog.current_entry()
            if entry is not None:
                dialog.accept()
                self.show_page(entry["page"])
                self._scroll_to_search_rect(entry["page"], entry["rect"])

        def delete_selected():
            records = dialog.selected_entries()
            if not records:
                return
            if QMessageBox.question(
                    dialog, "删除批注", f"确定删除 {len(records)} 条批注吗？") \
                    != QMessageBox.StandardButton.Yes:
                return
            try:
                self.document.remove_annotations(records)
                self._after_edit()
                dialog.set_entries(self.document.annotation_list())
            except Exception as error:
                QMessageBox.warning(dialog, "删除批注失败", describe_error(error))

        dialog.go_to.clicked.connect(navigate)
        dialog.remove.clicked.connect(delete_selected)
        def properties():
            selected = dialog.selected_entries()
            if len(selected) == 1:
                self._edit_annotation_properties(selected[0])
                dialog.set_entries(self.document.annotation_list())
        dialog.properties.clicked.connect(properties)
        dialog.exec()

    def _edit_annotation_properties(self, entry):
        if not self._resolve_pending_inline_edits():
            return
        try:
            values = self.document.annotation_properties(entry["page"], entry["xref"])
            dialog = AnnotationPropertiesDialog(values, self)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                self.document.update_annotation(entry["page"], entry["xref"], dialog.values())
                self._after_edit()
                self._set_status("批注属性已更新，可撤销", 3500)
        except Exception as error:
            QMessageBox.warning(self, "批注属性更新失败", describe_error(error))

    def manage_attachments(self):
        if not self._need_document(): return
        dialog = QDialog(self)
        dialog.setWindowTitle("PDF 附件")
        dialog.resize(580, 400)
        layout = QVBoxLayout(dialog)
        listing = QListWidget()
        layout.addWidget(listing)
        controls = QHBoxLayout()
        add = QPushButton("添加本地文件…")
        extract = QPushButton("提取到…")
        remove = QPushButton("删除附件")
        close = QPushButton("关闭")
        for button in (add, extract, remove): controls.addWidget(button)
        controls.addStretch(1)
        controls.addWidget(close)
        layout.addLayout(controls)

        def refresh():
            listing.clear()
            if self.document is None:
                return
            for item in self.document.embedded_files():
                row = QListWidgetItem(f"{item['name']}  ·  {item['size']:,} 字节")
                row.setData(Qt.ItemDataRole.UserRole, item["name"])
                listing.addItem(row)

        def add_files():
            if self.document is None:
                dialog.reject()
                return
            paths, _ = QFileDialog.getOpenFileNames(dialog, "添加附件", str(Path.home()))
            if paths:
                try:
                    with self.document.batch_edit():
                        for path in paths:
                            self.document.add_embedded_file(path)
                except Exception as error:
                    QMessageBox.warning(dialog, "添加附件失败", describe_error(error))
            refresh()
            self._refresh_actions()

        def extract_file():
            if self.document is None:
                dialog.reject()
                return
            current = listing.currentItem()
            if not current: return
            name = current.data(Qt.ItemDataRole.UserRole)
            destination, _ = QFileDialog.getSaveFileName(dialog, "提取附件", str(Path.home() / name))
            if destination:
                temporary = None
                try:
                    destination = Path(destination)
                    descriptor, temporary = tempfile.mkstemp(
                        prefix=f".{destination.name}.", suffix=".tmp",
                        dir=destination.parent)
                    with os.fdopen(descriptor, "wb") as output:
                        output.write(self.document.extract_embedded_file(name))
                        output.flush()
                        os.fsync(output.fileno())
                    os.replace(temporary, destination)
                except Exception as error:
                    if temporary:
                        try: os.unlink(temporary)
                        except FileNotFoundError: pass
                    QMessageBox.warning(dialog, "提取附件失败", describe_error(error))

        def remove_file():
            if self.document is None:
                dialog.reject()
                return
            current = listing.currentItem()
            if not current: return
            name = current.data(Qt.ItemDataRole.UserRole)
            try:
                self.document.delete_embedded_file(name)
                refresh()
                self._refresh_actions()
            except Exception as error:
                QMessageBox.warning(dialog, "删除附件失败", describe_error(error))

        add.clicked.connect(add_files)
        extract.clicked.connect(extract_file)
        remove.clicked.connect(remove_file)
        close.clicked.connect(dialog.accept)
        refresh()
        dialog.exec()

    def _ensure_annotations_visible(self):
        if not self.annotations_visible:
            self.toggle_annotations()

    def toggle_annotations(self):
        self.annotations_visible = not self.annotations_visible
        self._sync_persistent_tool_states()
        self._workspace_key = None
        if self.document:
            if self._view_mode == "continuous":
                self._rendered_pages.clear()
                self._render_visible_pages()
            else:
                for number in self._page_group:
                    self._rendered_pages.discard(number)
                    self._render_canvas(number)
        button_text = "显示批注" if not self.annotations_visible else "隐藏批注"
        self._set_status(button_text + "（批注仍保留在 PDF 文件中）", 3500)

    def toggle_night_mode(self):
        self.set_reading_theme("standard" if self.night_mode else "night")

    def set_reading_theme(self, theme):
        if theme not in READING_THEMES:
            return False
        self.reading_theme = theme
        self.night_mode = theme == "night"
        for canvas in self._canvas_by_page.values():
            canvas.set_reading_theme(theme)
        for value, action in self._reading_theme_actions.items():
            action.setChecked(value == theme)
            action.setIcon(self._reading_theme_swatch(
                READING_THEMES[value]["page"], value == theme))
        if hasattr(self, "reading_theme_button"):
            self.reading_theme_button.setToolTip(
                f"阅读模式：{READING_THEMES[theme]['label']}")
        self._sync_persistent_tool_states()
        self._set_status(f"已切换到{READING_THEMES[theme]['label']}阅读模式", 2500)
        return True

    def start_slideshow(self):
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return False
        self._slideshow_previous_state = {
            "tab": self._selected_tab,
            "view_mode": self._view_mode,
            "fit_mode": self._fit_mode,
            "zoom": self.zoom,
            "fullscreen": self.isFullScreen(),
        }
        self.cancel_tool()
        if self._page_manager_active:
            self._switch_tab(0)
        self._slideshow_chrome = (
            (self.app_header, self.app_header.isVisible()),
            (self.ribbon_stack, self.ribbon_stack.isVisible()),
            (self.page_text_context, self.page_text_context.isVisible()),
            (self.side_rail, self.side_rail.isVisible()),
            (self.thumb_panel, self.thumb_panel.isVisible()),
            (self.standard_footer, self.standard_footer.isVisible()),
        )
        for widget, _visible in self._slideshow_chrome:
            widget.hide()
        self._slideshow = True
        for shortcut in self._slideshow_shortcuts:
            shortcut.setEnabled(True)
        self._slideshow_bar.show()
        self.showFullScreen()
        self.set_view_mode("single")
        self.fit_page()
        self.canvas.setFocus()
        self._set_status("播放模式：方向键、空格翻页，Home/End 跳到首尾页")
        self._update_page_controls()
        self._sync_persistent_tool_states()
        return True

    def toggle_slideshow(self):
        if self._slideshow:
            self._stop_slideshow()
            return True
        return self.start_slideshow()

    def _slideshow_step(self, direction):
        if self._slideshow and self.document:
            self.show_page(max(0, min(self.document.page_count - 1,
                                      self.page_number + direction)))

    def _slideshow_jump(self, page_number):
        if self._slideshow and self.document:
            target = self.document.page_count - 1 if page_number < 0 else page_number
            self.show_page(target)

    def _stop_slideshow(self):
        if not self._slideshow:
            return
        self._slideshow = False
        for shortcut in self._slideshow_shortcuts:
            shortcut.setEnabled(False)
        self._slideshow_bar.hide()
        previous = self._slideshow_previous_state or {}
        for widget, visible in self._slideshow_chrome or ():
            widget.setVisible(visible)
        self._slideshow_chrome = None
        if previous.get("tab") is not None and previous["tab"] != self._selected_tab:
            self._switch_tab(previous["tab"])
        previous_mode = previous.get("view_mode", "single")
        if self._view_mode != previous_mode:
            self.set_view_mode(previous_mode)
        previous_fit = previous.get("fit_mode")
        if previous_fit == "page":
            self.fit_page()
        elif previous_fit == "width":
            self.fit_width()
        else:
            self.set_zoom(previous.get("zoom", self.zoom))
            self._fit_mode = None
            self._fit_reference = None
        if previous.get("fullscreen"):
            self.showFullScreen()
        else:
            self.showNormal()
        self._slideshow_previous_state = None
        self._set_status("已退出幻灯片播放", 2500)
        self._schedule_reading_state_save()
        self._sync_persistent_tool_states()

    def extract_text(self):
        if not self._need_document(): return
        try:
            if not self.document._document.permissions & pdf.PDF_PERM_COPY:
                raise PermissionError("此 PDF 不允许提取文字")
            if not self._resolve_pending_inline_edits():
                return
            suggested = (self.document.path.with_suffix(".txt") if self.document.path
                         else Path.home() / "提取文字.txt")
            path, _ = QFileDialog.getSaveFileName(
                self, "保存提取文字", str(suggested), "文本文件 (*.txt)")
            if not path:
                return
            destination = export_document_text(self.document, path)
            self._set_status(f"文字已提取到 {destination}", 5000)
        except Exception as error:
            QMessageBox.warning(self, "提取文字失败", describe_error(error))

    @staticmethod
    def _encode_image_export(data, image_format):
        image = QImage.fromData(data)
        if image.isNull():
            raise ValueError("无法解码图片像素数据")
        if image_format == "jpg":
            flattened = QImage(image.size(), QImage.Format.Format_RGB32)
            flattened.fill(Qt.GlobalColor.white)
            painter = QPainter(flattened)
            painter.drawImage(0, 0, image)
            painter.end()
            image = flattened
        output = QBuffer()
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError("无法创建图片导出缓冲区")
        writer = QImageWriter(output, image_format.encode("ascii"))
        if image_format == "jpg":
            writer.setQuality(95)
        if not writer.write(image):
            raise ValueError(f"无法写入 {image_format.upper()} 图片：{writer.errorString()}")
        return bytes(output.data())

    def _run_progress_steps(self, title, label, count, callback):
        """Run bounded UI-thread steps in a cancellable modal progress dialog."""
        if count <= 0:
            return True
        progress = QProgressDialog(label, "取消", 0, count, self)
        progress.setWindowTitle(title)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        timer = QTimer(progress)
        timer.setInterval(1)
        state = {"index": 0, "error": None}

        def run_step():
            if progress.wasCanceled():
                timer.stop()
                progress.reject()
                return
            if state["index"] >= count:
                timer.stop()
                progress.accept()
                return
            index = state["index"]
            progress.setLabelText(f"{label}（{index + 1}/{count}）")
            try:
                callback(index)
            except Exception as error:
                state["error"] = error
                timer.stop()
                progress.reject()
                return
            state["index"] += 1
            progress.setValue(state["index"])

        timer.timeout.connect(run_step)
        timer.start()
        progress.exec()
        timer.stop()
        error = state["error"]
        canceled = progress.wasCanceled()
        progress.deleteLater()
        if error is not None:
            raise error
        return not canceled and state["index"] == count

    @contextmanager
    def _page_progress(self, title, action, total):
        """Show consistent page progress and let Qt process cancel/input events."""
        total = max(1, int(total))
        progress = QProgressDialog(
            f"正在{action}…", "取消", 0, total, self)
        progress.setWindowTitle(title)
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(250)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.setMinimumWidth(360)
        progress.setStyleSheet("""
            QProgressDialog { background:#ffffff; color:#252b35; }
            QLabel { color:#384253; min-width:320px; }
            QProgressBar { min-height:12px; border:1px solid #d8dee8;
                           border-radius:6px; background:#f4f5f7; text-align:center; }
            QProgressBar::chunk { background:#cf2d69; border-radius:5px; }
            QPushButton { min-height:30px; padding:2px 14px; }
        """)

        def report(value, current_total):
            current_total = max(1, int(current_total))
            value = max(0, min(int(value), current_total))
            progress.setRange(0, current_total)
            progress.setLabelText(f"正在{action}（{value}/{current_total}）…")
            progress.setValue(value)
            QApplication.processEvents()
            return not progress.wasCanceled()

        try:
            if total >= 50:
                progress.setRange(0, 0)
                progress.setLabelText(f"正在准备{action}…")
                progress.show()
                QApplication.processEvents()
                ready = not progress.wasCanceled()
            else:
                ready = report(0, total)
            if not ready:
                raise InterruptedError(f"已取消{action}")
            yield report
        finally:
            progress.close()
            progress.deleteLater()

    def extract_images(self):
        if not self._need_document():
            return
        try:
            scanned = []
            page_count = self.document.page_count
            completed = self._run_progress_steps(
                "提取图片", "正在扫描页面中的图片…", page_count,
                lambda number: scanned.extend(
                    self.document.image_export_items_for_page(number)))
            if not completed:
                self._set_status("已取消图片扫描", 4000)
                return
            items = scanned
            if not items:
                QMessageBox.information(self, "提取图片", "当前 PDF 中没有可提取的图片对象。")
                return
            initial_directory = (self.document.path.parent
                                 if self.document.path else Path.home())
            dialog = ExtractImagesDialog(items, initial_directory, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            spec = dialog.specification()
            source_stem = self.document.path.stem if self.document.path else "未命名文档"
            targets = []
            for item in spec["items"]:
                extension = (item["extension"] if spec["format"] == "original"
                             else spec["format"])
                name = (f"{source_stem}-第{item['page'] + 1}页-"
                        f"图片{item['index']:02d}.{extension}")
                targets.append(spec["directory"] / name)
            existing = [path for path in targets if path.exists()]
            overwrite = False
            if existing:
                examples = "、".join(path.name for path in existing[:3])
                suffix = "等" if len(existing) > 3 else ""
                answer = QMessageBox.question(
                    self, "覆盖图片文件",
                    f"目标图片已存在：{examples}{suffix}。是否覆盖全部同名图片？",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return
                overwrite = True
            batch = self.document.begin_image_export_batch(targets, overwrite=overwrite)
            try:
                def export_one(index):
                    item = spec["items"][index]
                    original_format, original_data = self.document.image_export_bytes(item)
                    image_format = spec["format"]
                    if image_format == "original":
                        data = original_data
                    else:
                        data = self._encode_image_export(original_data, image_format)
                    batch.stage(index, data)

                completed = self._run_progress_steps(
                    "提取图片", "正在读取并暂存图片…", len(targets), export_one)
                if not completed:
                    batch.cancel()
                    self._set_status("已取消图片提取，未写入目标文件", 5000)
                    return
                batch.commit()
            except Exception:
                batch.cancel()
                raise
            self._set_status(f"已提取 {len(targets)} 张图片到本地文件夹", 5000)
            QMessageBox.information(
                self, "提取图片完成",
                f"已导出 {len(targets)} 张图片。\n保存位置：{spec['directory']}",
            )
        except Exception as error:
            QMessageBox.warning(self, "提取图片失败", describe_error(error))

    def print_pdf(self):
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return
        try:
            from PySide6.QtPrintSupport import QPrinter
            from pdf_studio.ui.printing import PrintSettingsDialog, print_document, print_pages
            selection = sorted(self.page_manager_list.row(item)
                               for item in self.page_manager_list.selectedItems()) if self._page_manager_active else []
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            printer.setDocName(self.document.path.stem if self.document.path else "PDF")
            dialog = PrintSettingsDialog(
                printer, self.document.page_count, self.page_number, selection, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            dialog.configure_printer()
            if dialog.save_as_pdf:
                default_path = (self.document.path.with_name(
                    f"{self.document.path.stem}-打印.pdf") if self.document.path else
                    Path.home() / "打印结果.pdf")
                output_path, _ = QFileDialog.getSaveFileName(
                    self, "保存打印结果", str(default_path), "PDF 文件 (*.pdf)",
                    options=QFileDialog.Option.DontUseNativeDialog)
                if not output_path:
                    return
                if not Path(output_path).suffix:
                    output_path += ".pdf"
                printer.setOutputFileName(output_path)
            pages = print_pages(printer, self.document.page_count, self.page_number, selection)
            if print_document(printer, self.document, pages, self._run_progress_steps):
                self._set_status(f"已提交 {len(pages)} 页打印任务", 5000)
            else:
                self._set_status("已取消打印", 4000)
        except Exception as error:
            QMessageBox.warning(self, "打印失败", describe_error(error))

    def compress_pdf(self):
        if not self._need_document() or not self._resolve_pending_inline_edits():
            return
        if self.document.is_signed:
            QMessageBox.information(self, "压缩 PDF", "数字签名 PDF 为只读，压缩会使现有签名失效。")
            return
        if not self.document._document.permissions & pdf.PDF_PERM_MODIFY:
            QMessageBox.warning(self, "压缩 PDF", "此 PDF 不允许压缩。")
            return
        try:
            snapshot = self.document._snapshot()
            dialog = CompressionDialog(snapshot, self.page_number, self.document._password, self)
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            compressed = dialog.compressed_pdf
            if compressed is None:
                return
            self.document.apply_compressed_pdf(compressed)
            self._after_edit()
            self._set_status("图片压缩已应用，可撤销", 5000)
        except Exception as error:
            QMessageBox.warning(self, "压缩 PDF 失败", describe_error(error))

    def fill_form(self):
        if not self._need_document(): return
        fields = self.document.form_fields()
        if not fields:
            QMessageBox.information(self, "PDF 表单", "当前 PDF 没有可填写的 AcroForm 字段。"); return
        labels = [f"第 {item['page'] + 1} 页 · {item['label']} · {self._form_field_type_label(item['type_name'])} · {item['value']}" for item in fields]
        selected, ok = QInputDialog.getItem(self, "填写 PDF 表单", "选择字段：", labels, 0, False)
        if not ok: return
        item = fields[labels.index(selected)]
        if item["type"] in (pdf.PDF_WIDGET_TYPE_CHECKBOX, pdf.PDF_WIDGET_TYPE_RADIOBUTTON):
            value, ok = QInputDialog.getItem(self, "设置表单值", item["label"], ["选中", "取消选中"], 0, False)
            value = value == "选中"
        elif item["options"]:
            value, ok = QInputDialog.getItem(self, "设置表单值", item["label"], item["options"], 0, False)
        else:
            value, ok = QInputDialog.getText(self, "设置表单值", item["label"], text=str(item["value"] or ""))
        if ok:
            self._guard(lambda: self.document.set_form_value(item["name"], value))
            self.page_number = item["page"]
            self._after_edit()

    @staticmethod
    def _form_field_type_label(type_name):
        name = str(type_name or "").strip().lower()
        if "text" in name:
            return "文本框"
        if "check" in name:
            return "复选框"
        if "radio" in name:
            return "单选按钮"
        if "combo" in name:
            return "下拉列表"
        if "list" in name:
            return "列表"
        if "signature" in name or "sign" in name:
            return "签名框"
        if "button" in name:
            return "按钮"
        return "其他字段"

    def form_click_mode(self):
        if not self._need_document(): return False
        if not self.document.form_fields():
            QMessageBox.information(self, "PDF 表单", "当前 PDF 没有可填写的 AcroForm 字段。")
            return False
        if not self.set_canvas_mode("form"):
            return False
        self._set_status("点击页面上的文本框、复选框或下拉框直接填写；按 Enter 保存，Esc 取消")
        return True

    def _begin_form_edit(self, field, page_number, value=None):
        field_type = field["type"]
        supported = {pdf.PDF_WIDGET_TYPE_TEXT, pdf.PDF_WIDGET_TYPE_CHECKBOX,
                     pdf.PDF_WIDGET_TYPE_COMBOBOX, pdf.PDF_WIDGET_TYPE_LISTBOX,
                     pdf.PDF_WIDGET_TYPE_RADIOBUTTON}
        if field.get("read_only"):
            self._set_status("此表单字段为只读", 4000)
            return
        if field_type not in supported:
            self._set_status("此表单字段类型暂不支持页面内填写", 4000)
            return
        if self._active_form_editor:
            if not self._commit_active_form_editor():
                return
        canvas = self._canvas_by_page.get(page_number)
        if not isinstance(canvas, PageCanvas):
            self._set_status("该页正在加载，请稍后再点击表单字段", 3000)
            return
        display = self.document.display_rect(page_number, field["rect"])
        origin = canvas.page_origin()
        left = round(origin.x() + display.x0 * self.zoom)
        top = round(origin.y() + display.y0 * self.zoom)
        width = max(24, round(display.width * self.zoom))
        height = max(22, round(display.height * self.zoom))
        width = min(width, max(24, canvas.width() - left - PageCanvas.MARGIN))
        height = min(height, max(22, canvas.height() - top - PageCanvas.MARGIN))
        editor = InlineFormEditor(field, canvas)
        if value is not None:
            editor.editor.blockSignals(True)
            if isinstance(editor.editor, QLineEdit):
                editor.editor.setText(str(value))
            elif isinstance(editor.editor, QComboBox):
                editor.editor.setCurrentText(str(value))
            else:
                editor.editor.setChecked(bool(value))
            editor.editor.blockSignals(False)
        editor.setGeometry(QRect(left, top, width, height))
        editor.confirmed.connect(
            lambda value, target=editor, item=dict(field), number=page_number:
            self._commit_form_editor(target, item, number, value))
        editor.cancelled.connect(
            lambda target=editor: self._dismiss_form_editor(target))
        self._active_form_editor = editor
        editor.show()
        editor.raise_()
        editor.editor.setFocus()

    def _dismiss_form_editor(self, editor):
        if self._active_form_editor is editor:
            self._active_form_editor = None
        editor.dispose()
        if self.canvas:
            self.canvas.setFocus()

    def _cancel_form_editor(self):
        editor = self._active_form_editor
        if editor is not None:
            self._dismiss_form_editor(editor)

    def _commit_active_form_editor(self):
        editor = self._active_form_editor
        if editor is None:
            return True
        editor._finish(editor.value())
        return self._active_form_editor is None

    def _commit_form_editor(self, editor, field, page_number, value):
        if self._active_form_editor is not editor or not self.document:
            return
        try:
            self.document.set_form_value(field["name"], value, field_xref=field.get("xref"))
            self._active_form_editor = None
            editor.dispose()
            self.page_number = page_number
            self._after_edit()
            self._set_status("表单字段已更新，可撤销", 3500)
        except Exception as error:
            QMessageBox.warning(self, "表单填写失败", describe_error(error))
            editor.retry()

    def _prompt_form_value(self, item):
        if item["type"] in (pdf.PDF_WIDGET_TYPE_CHECKBOX, pdf.PDF_WIDGET_TYPE_RADIOBUTTON):
            value, ok = QInputDialog.getItem(self, "设置表单值", item["label"], ["选中", "取消选中"], 0, False)
            value = value == "选中"
        elif item["options"]:
            choices = list(item["options"])
            value, ok = QInputDialog.getItem(self, "设置表单值", item["label"], choices, 0, False)
        else:
            value, ok = QInputDialog.getText(self, "设置表单值", item["label"], text=str(item["value"] or ""))
        if ok:
            self._guard(lambda: self.document.set_form_value(item["name"], value))
            self.page_number = item["page"]
            self._after_edit()

    def protect_document(self):
        if not self._need_document(): return
        if not self._resolve_pending_inline_edits(): return
        dialog = PasswordDialog(
            "PDF 密码保护", "设置打开密码（不少于 8 个字符）：", self,
            confirm=True, minimum_length=8)
        if dialog.exec() != QDialog.DialogCode.Accepted: return
        password, _confirm = dialog.values()
        path, _ = QFileDialog.getSaveFileName(self, "保存加密 PDF", str(self.document.path.with_name(self.document.path.stem + "-加密.pdf")), "PDF 文件 (*.pdf)")
        if not path: return
        try:
            result = self.document.save_protected(path, password)
            self._clear_active_recovery()
            self._rebuild_thumbnails(); self.show_page(self.page_number)
            QMessageBox.information(self, "密码保护已设置", f"已保存加密文件：\n{result}\n请妥善保存密码。")
        except Exception as error: QMessageBox.critical(self, "设置密码失败", describe_error(error))

    def remove_password_document(self):
        if not self._need_document(): return
        if not self.document.is_encrypted:
            QMessageBox.information(self, "移除密码", "当前文档没有打开密码。")
            return
        if self.document.is_signed:
            QMessageBox.warning(self, "无法移除密码", "数字签名文档不能重写，否则会破坏签名。")
            return
        if not self._resolve_pending_inline_edits(): return
        password_dialog = PasswordDialog(
            "移除 PDF 密码", "请输入当前 PDF 的原打开密码：", self)
        if password_dialog.exec() != QDialog.DialogCode.Accepted: return
        password = password_dialog.values()[0]
        if not self.document._document.authenticate(password):
            QMessageBox.warning(self, "密码错误", "原密码不正确，未生成文件。")
            return
        suggested = self.document.path.with_name(
            self.document.path.stem + "-已解密.pdf")
        path, _ = QFileDialog.getSaveFileName(
            self, "保存未加密 PDF", str(suggested), "PDF 文件 (*.pdf)")
        if not path: return
        try:
            result = self.document.save_without_password(path, password)
            QMessageBox.information(
                self, "密码已移除", f"已保存无需密码打开的副本：\n{result}")
        except Exception as error:
            QMessageBox.critical(self, "移除密码失败", describe_error(error))

    def sign_document(self):
        if not self._need_document(): return
        if self.document.is_signed:
            return
        if not self._resolve_pending_inline_edits():
            return
        certificate, _ = QFileDialog.getOpenFileName(self, "选择本地 PKCS#12/PFX 证书", str(Path.home()), "证书 (*.p12 *.pfx)")
        if not certificate: return
        password, ok = QInputDialog.getText(self, "证书密码", "本地证书密码（不会保存）：", QLineEdit.EchoMode.Password)
        if not ok: return
        dialog = DigitalSignatureDialog(self.page_number, self, document=self.document)
        if dialog.exec() != QDialog.DialogCode.Accepted: return
        signature_spec = dialog.specification()
        path, _ = QFileDialog.getSaveFileName(self, "保存签名后的 PDF", str(self.document.path.with_name(self.document.path.stem + "-签名.pdf")), "PDF 文件 (*.pdf)")
        if not path: return
        try:
            if Path(path).resolve() == self.document.path.resolve():
                raise ValueError("数字签名必须另存为新文件，原文件不会被覆盖")
            if self.document.dirty:
                answer = QMessageBox.question(self, "保存待签名修改", "先保存当前修改，再对已保存文件签名吗？", QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Cancel)
                if answer != QMessageBox.StandardButton.Save: return
                if self._save_document_to(self.document.path) is None:
                    return
            result = sign_pdf(self.document.path, path, certificate, password, page=self.page_number,
                              display_box=signature_spec["display_box"],
                              reason=signature_spec["reason"],
                              signer_name=signature_spec["signer_name"],
                              field_name=signature_spec["field_name"],
                              appearance=signature_spec["appearance"], overwrite=True)
            self.document.close(); self.document = PdfDocument(result)
            self.page_number = min(self.page_number, self.document.page_count - 1)
            self._rebuild_thumbnails(); self.show_page(self.page_number)
            QMessageBox.information(self, "签名完成", f"已使用本地证书签名并另存为：\n{result}\n\n后续修改会改变签名状态。")
        except Exception as error: QMessageBox.critical(self, "签名失败", describe_error(error))

    def verify_document(self):
        if not self._need_document(): return
        if self.document.dirty:
            QMessageBox.information(self, "请先保存修改",
                                    "签名验证需要读取已保存的 PDF。请先保存当前修改后再验证。")
            return
        try:
            results = verify_signatures(self.document.path)
            if not results:
                QMessageBox.information(self, "签名验证", "当前 PDF 不包含可验证的数字签名。"); return
            lines = []
            for result in results:
                intact = "完整" if result["intact"] else "已被修改"
                valid = "密码学验证通过" if result["valid"] else "验证失败"
                trusted = "本机信任" if result["trusted"] else "本机未信任/无法确认吊销状态"
                lines.append(f"签名域：{result['field']}\n签名者：{result['signer']}\n文件：{intact}\n签名：{valid}\n证书：{trusted}")
            QMessageBox.information(self, "签名验证结果", "\n\n".join(lines))
        except Exception as error: QMessageBox.critical(self, "验证失败", describe_error(error))

    def save_pdf(self):
        if not self._need_document(): return
        if self._active_page_text and not self._resolve_page_text():
            return
        if self._active_text_annotation:
            self._commit_text_annotation()
            if self._active_text_annotation:
                return
        if not self._commit_active_form_editor():
            return
        if self.document.path is None:
            self.save_as()
            return
        try:
            saved = self._save_document_to(self.document.path)
            if saved is None:
                self._set_status("已取消保存，文档仍有未保存修改", 5000)
                return
            if self._recovery_original_path:
                self._clear_recovery(self._recovery_original_path)
                self._recovery_original_path = None
            self._clear_recovery(saved)
            self._set_status("已保存到本地", 3000)
        except Exception as error:
            QMessageBox.critical(self, "保存失败", describe_error(error))
        self._refresh_actions()

    def _save_document_to(self, destination):
        destination = Path(destination).expanduser().resolve()
        if self.document.is_signed:
            return self.document.save(destination)
        revision = self.document._revision
        progress = QProgressDialog("正在准备本地 PDF 快照…", "取消", 0, 0, self)
        progress.setWindowTitle("保存 PDF")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setMinimumDuration(0)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        worker = None
        result = {"value": None}
        try:
            progress.show()
            QApplication.processEvents()
            snapshot = self.document._snapshot()
            if progress.wasCanceled():
                return None
            worker = PdfSaveWorker(snapshot, destination, self.document._password, self)
            worker.stage_changed.connect(progress.setLabelText)
            worker.result_ready.connect(lambda value: result.__setitem__("value", value))
            worker.finished.connect(progress.accept)
            progress.canceled.connect(worker.cancel)
            worker.start()
            progress.exec()
            canceled = progress.wasCanceled()
            if canceled:
                worker.cancel()
            worker.wait()
            if canceled:
                worker.cleanup()
                return None
            report = result["value"]
            if not report or report.get("error"):
                raise OSError((report or {}).get("error", "PDF 保存进程未返回结果"))
            staged = worker.staged_path
            with pdf.open(staged) as check:
                if check.is_encrypted and not check.authenticate(self.document._password):
                    raise ValueError("保存的 PDF 无法使用当前密码重新打开")
                if check.page_count != self.document.page_count:
                    raise ValueError("保存结果的页数与当前文档不一致")
            saved = worker.commit()
            self.document.mark_saved(saved, revision)
            return saved
        finally:
            if worker is not None:
                if worker.isRunning():
                    worker.cancel()
                    worker.wait()
                worker.cleanup()
                worker.deleteLater()
            progress.hide()
            progress.deleteLater()

    def save_as(self):
        if not self._need_document(): return
        if self._active_page_text and not self._resolve_page_text():
            return
        if self._active_text_annotation:
            self._commit_text_annotation()
            if self._active_text_annotation:
                return
        if not self._commit_active_form_editor():
            return
        suggested = (self.document.path.with_name(self.document.path.stem + "-副本.pdf")
                     if self.document.path else Path.home() / "未命名.pdf")
        path, _ = QFileDialog.getSaveFileName(self, "另存为", str(suggested), "PDF 文件 (*.pdf)")
        if path:
            try:
                previous_path = self.document.path
                saved = self._save_document_to(path)
                if saved is None:
                    self._set_status("已取消另存，当前文档路径未更改", 5000)
                    return
                if self._recovery_original_path:
                    self._clear_recovery(self._recovery_original_path)
                    self._recovery_original_path = None
                if previous_path:
                    self._clear_recovery(previous_path)
                self._clear_recovery(saved)
                self._set_status("副本已保存到本地", 3000)
            except Exception as error:
                QMessageBox.critical(self, "另存失败", describe_error(error))
            self._refresh_actions()

    @staticmethod
    def _editor_has_history(editor, redo=False):
        if editor is None:
            return False
        target = getattr(editor, "document", None)
        if callable(target):
            target = target()
        if target is not None:
            method = getattr(target, "isRedoAvailable" if redo else "isUndoAvailable", None)
            if callable(method):
                return bool(method())
        method = getattr(editor, "isRedoAvailable" if redo else "isUndoAvailable", None)
        return bool(method()) if callable(method) else False

    def _active_history_editor(self):
        if self._active_page_text:
            return self._active_page_text.editor
        if self._active_text_annotation:
            return self._active_text_annotation.editor
        if self._active_form_editor:
            return self._active_form_editor.editor
        return None

    def undo(self):
        editor = self._active_history_editor()
        if self._editor_has_history(editor):
            editor.undo()
            self._refresh_actions()
            return

        # Text drafts become document edits only on completion. Commit a nonempty
        # draft first so one global Undo removes that visible page change.
        if self._active_page_text:
            if self._active_page_text.editor.toPlainText().strip():
                self._commit_page_text()
            else:
                self._cancel_page_text()
            if self._active_page_text:
                return
        if self._active_text_annotation:
            if self._active_text_annotation.editor.toPlainText().strip():
                self._commit_text_annotation()
            else:
                self._cancel_text_annotation()
            if self._active_text_annotation:
                return
        if self._active_form_editor:
            editor = self._active_form_editor.editor
            if (isinstance(editor, QLineEdit)
                    and editor.text() != str(self._active_form_editor.field.get("value") or "")):
                if not self._commit_active_form_editor():
                    return
            else:
                self._cancel_form_editor()

        if self.document and self.document.can_undo:
            self.document.undo()
            self._after_edit()
        else:
            self._refresh_actions()

    def redo(self):
        editor = self._active_history_editor()
        if self._editor_has_history(editor, redo=True):
            editor.redo()
            self._refresh_actions()
            return
        if self.document and self.document.can_redo:
            self.document.redo()
            self._after_edit()
        else:
            self._refresh_actions()

    def _after_edit(self):
        if not self.document: return
        self._selected_text = ""
        self._cancel_search()
        self._clear_search_results()
        page_manager = self._page_manager_active
        self.page_number = min(self.page_number, self.document.page_count - 1)
        anchor = self._capture_reading_anchor()
        self._workspace_key = None
        self._rendered_pages = set()
        self._rebuild_thumbnails()
        if page_manager:
            self._switch_tab(3)
        else:
            self.show_page(self.page_number, preserve_anchor=anchor)
        self._refresh_actions()

    def _after_annotation_edit(self, page_number):
        """Refresh one annotation edit without rebuilding a large document UI."""
        if not self.document:
            return
        self._selected_text = ""
        self._cancel_search()
        self._clear_search_results()
        self.page_number = min(max(0, page_number), self.document.page_count - 1)
        stale_keys = [key for key in self._render_cache
                      if key[0] == self.page_number]
        for key in stale_keys:
            image = self._render_cache.pop(key)
            self._render_cache_bytes -= image.width() * image.height() * 4
        self._render_cache_identity = (
            self.document, self.document._revision, self.annotations_visible)
        self._rendered_pages.discard(self.page_number)
        self._workspace_key = self._workspace_signature()
        self._update_page_controls()

        if self._view_mode == "continuous":
            self._schedule_continuous_render()
        else:
            self._render_canvas(self.page_number)

        old_cost = self._thumbnail_cache_costs.pop(self.page_number, 0)
        self._thumbnail_cache_bytes -= old_cost
        self._thumbnail_cache.pop(self.page_number, None)
        for page_list in (self.thumbnails,
                          getattr(self, "page_manager_list", None)):
            if (page_list is not None
                    and self.page_number < page_list.count()):
                page_list.item(self.page_number).setIcon(QIcon())
        self._thumbnail_pending = [
            index for index in self._thumbnail_pending
            if index != self.page_number]
        self._schedule_thumbnail_render()
        self._refresh_actions()

    def _refresh_actions(self):
        if hasattr(self, "first_page_button"):
            self._sync_page_navigation()
        history_editor = self._active_history_editor()
        editable = bool(self.document and not self.document.is_signed)
        page_text_pending = bool(self._active_page_text
                                 and self._active_page_text.editor.toPlainText().strip())
        annotation_pending = bool(self._active_text_annotation
                                  and self._active_text_annotation.editor.toPlainText().strip())
        form_pending = False
        if (self._active_form_editor
                and isinstance(self._active_form_editor.editor, QLineEdit)):
            form_pending = (self._active_form_editor.editor.text()
                            != str(self._active_form_editor.field.get("value") or ""))
        undo_enabled = bool(editable and (self.document.can_undo
                           or self._editor_has_history(history_editor)
                           or page_text_pending or annotation_pending or form_pending))
        redo_enabled = bool(editable and (self.document.can_redo
                           or self._editor_has_history(history_editor, redo=True)))
        for button, enabled in ((self.action_undo, undo_enabled),
                                (self.action_redo, redo_enabled),
                                (self.header_undo_button, undo_enabled),
                                (self.header_redo_button, redo_enabled)):
            if button is not None and button.isEnabled() != enabled:
                button.setEnabled(enabled)
        title = (self.document.path.name if self.document and self.document.path
                 else "未命名.pdf" if self.document else "本地 PDF 编辑器")
        if hasattr(self, "document_title"):
            title_label = (self.document.path.name if self.document and self.document.path
                           else "未命名.pdf" if self.document else "未打开文档")
            title_tooltip = (str(self.document.path)
                             if self.document and self.document.path else "")
            if self.document_title.text() != title_label:
                self.document_title.setText(title_label)
            if self.document_title.toolTip() != title_tooltip:
                self.document_title.setToolTip(title_tooltip)
        signed = bool(self.document and self.document.is_signed)
        safe_signed_actions = {
            "手型", "选择", "新建 PDF", "打开文件", "保存", "另存为", "打印", "播放",
            "阅读模式", "批注显示", "适合页面", "适合宽度", "实际大小",
            "单页", "双页", "连续阅读", "查找文本",
            "提取文本", "提取图片", "本地朗读", "停止朗读", "验证签名",
            "全屏", "文档属性",
        }
        for button, label in getattr(self, "_ribbon_tools", ()):
            enabled = not signed or label in safe_signed_actions
            if label == "停止朗读":
                enabled = enabled and self._speech_player is not None
            if button.isEnabled() != enabled:
                button.setEnabled(enabled)
        if (hasattr(self, "page_manager_list")
                and (self._last_actions_document is not self.document
                     or self._last_signed_state != signed)):
            self.page_manager_list.manual_reordering_enabled = not signed
        self._last_actions_document = self.document
        self._last_signed_state = signed
        if signed and self._signed_notice_for is not self.document:
            self._signed_notice_for = self.document
            self._set_status("检测到数字签名：文档已进入只读模式，签名保持有效", 7000)
        elif not signed:
            self._signed_notice_for = None
        window_title = f"{'● ' if self.document and self.document.dirty else ''}{title}"
        if self.windowTitle() != window_title:
            self.setWindowTitle(window_title)

    def closeEvent(self, event):
        if self._active_text_annotation and not self._resolve_text_annotation():
            event.ignore()
            return
        if self._active_page_text and not self._resolve_page_text():
            event.ignore()
            return
        if not self._commit_active_form_editor():
            event.ignore()
            return
        self._reading_state_timer.stop()
        self._save_reading_state(sync=True)
        if self.document and self.document.dirty:
            answer = QMessageBox.question(self, "未保存的修改", "文档有未保存修改。现在保存吗？", QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard | QMessageBox.StandardButton.Cancel)
            if answer == QMessageBox.StandardButton.Cancel:
                self._write_recovery_snapshot()
                event.ignore()
                return
            if answer == QMessageBox.StandardButton.Save:
                try:
                    if self.document.path is None:
                        self.save_as()
                        if self.document.dirty:
                            event.ignore()
                            return
                    elif self._save_document_to(self.document.path) is None:
                        event.ignore()
                        return
                    self._clear_recovery(self._recovery_original_path or self.document.path)
                    self._clear_recovery(self.document.path)
                except Exception as error: QMessageBox.critical(self, "保存失败", describe_error(error)); event.ignore(); return
            else:
                self._clear_active_recovery()
        self._recovery_timer.stop()
        for name in ("_resize_timer", "_continuous_render_timer",
                     "_page_prefetch_timer", "_thumbnail_timer",
                     "_search_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                timer.stop()
        self._navigation_generation += 1
        self._render_generation += 1
        self.stop_speech()
        self._hide_page_text_toolbar()
        self._cancel_search()
        if self.document: self.document.close()
        event.accept()
