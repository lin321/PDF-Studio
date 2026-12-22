"""Interactive display-oriented split lines and output previews."""

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal, QSignalBlocker
from PySide6.QtGui import QColor, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QPushButton, QSlider, QSpinBox, QVBoxLayout,
)

from pdf_studio.core.page_split import split_regions
from pdf_studio.ui.page_replacement import PAGE_DIALOG_STYLE


class SplitOverview(QLabel):
    line_selected = Signal(int)
    line_moved = Signal(int)

    def __init__(self, source):
        super().__init__()
        self.setObjectName("pagePreview")
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setFixedSize(420, 430)
        self.setMouseTracking(True)
        self.base = source.scaled(self.size() - QSize(24, 24), Qt.AspectRatioMode.KeepAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
        self.lines = []
        self.dragging = None

    def draw(self, lines, selected, regions, width, height):
        self.lines = lines
        overview = QPixmap(self.base)
        painter = QPainter(overview)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for index, region in enumerate(regions, 1):
            cell = QRectF(region.x0 / width * overview.width(), region.y0 / height * overview.height(),
                          region.width / width * overview.width(), region.height / height * overview.height())
            if min(cell.width(), cell.height()) < 27:
                continue
            badge = QRectF(cell.left() + 4, cell.top() + 4, 22, 19)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#253551"))
            painter.drawRoundedRect(badge, 5, 5)
            painter.setPen(Qt.GlobalColor.white)
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(index))
        for index, (direction, percent) in enumerate(lines):
            active = index == selected
            color = QColor("#cc205e" if active else "#df574c")
            painter.setPen(QPen(color, 2, Qt.PenStyle.SolidLine if active else Qt.PenStyle.DashLine))
            vertical = direction == "vertical"
            position = round((overview.width() if vertical else overview.height()) * percent / 100)
            if vertical:
                painter.drawLine(position, 0, position, overview.height())
            else:
                painter.drawLine(0, position, overview.width(), position)
            if active:
                painter.setBrush(Qt.GlobalColor.white)
                for offset in (.25, .75):
                    point = (QPointF(position, overview.height() * offset) if vertical
                             else QPointF(overview.width() * offset, position))
                    painter.drawEllipse(point, 4, 4)
        painter.end()
        self.setPixmap(overview)

    def _relative(self, point):
        return point - QPointF((self.width() - self.base.width()) / 2,
                               (self.height() - self.base.height()) / 2)

    def _nearest(self, point):
        local = self._relative(point)
        if not QRectF(self.base.rect()).contains(local):
            return None
        distances = [abs((local.x() - self.base.width() * percent / 100) if direction == "vertical"
                         else (local.y() - self.base.height() * percent / 100))
                     for direction, percent in self.lines]
        if distances and min(distances) <= 7:
            return distances.index(min(distances))
        return None

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.dragging = self._nearest(event.position())
            if self.dragging is not None:
                self.line_selected.emit(self.dragging)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        index = self.dragging if self.dragging is not None else self._nearest(event.position())
        if index is None:
            self.unsetCursor()
            return
        vertical = self.lines[index][0] == "vertical"
        self.setCursor(Qt.CursorShape.SizeHorCursor if vertical else Qt.CursorShape.SizeVerCursor)
        if self.dragging is not None:
            local = self._relative(event.position())
            value = local.x() / self.base.width() if vertical else local.y() / self.base.height()
            self.line_moved.emit(round(100 * value))

    def mouseReleaseEvent(self, event):
        if self.dragging is not None:
            self.mouseMoveEvent(event)
            self.dragging = None
            self.unsetCursor()
        super().mouseReleaseEvent(event)


class SplitPageDialog(QDialog):
    def __init__(self, document, page_number, parent=None):
        super().__init__(parent)
        self.setWindowTitle("分割页面")
        self.setStyleSheet(PAGE_DIALOG_STYLE)
        self.page_number = page_number
        self.lines = [("vertical", 50)]
        self._display_width, self._display_height = document.page_size(page_number)
        scale = min(2, 1500 / max(1, self._display_width, self._display_height))
        pixmap = document.render_page(page_number, scale)
        self.source = QPixmap.fromImage(QImage(pixmap.samples_mv, pixmap.width, pixmap.height,
                                               pixmap.stride, QImage.Format.Format_RGB888).copy())
        root = QVBoxLayout(self)
        root.setContentsMargins(22, 18, 22, 18)
        root.setSpacing(12)
        top = QHBoxLayout()
        title = QLabel(f"分割第 {page_number + 1} 页")
        title.setObjectName("dialogTitle")
        top.addWidget(title)
        top.addStretch(1)
        self.add_vertical = QPushButton("添加竖线")
        self.add_horizontal = QPushButton("添加横线")
        self.remove_line = QPushButton("删除选中线")
        for button in (self.add_vertical, self.add_horizontal, self.remove_line):
            top.addWidget(button)
        root.addLayout(top)
        controls = QHBoxLayout()
        self.selector = QComboBox()
        self.selector.setMinimumWidth(142)
        self.direction = QComboBox()
        self.direction.addItems(["左右拆分", "上下拆分"])
        self.position = QSlider(Qt.Orientation.Horizontal)
        self.position.setRange(1, 99)
        self.percent = QSpinBox()
        self.percent.setRange(1, 99)
        self.percent.setSuffix("%")
        for control in (self.selector, self.direction, QLabel("位置"), self.position, self.percent):
            controls.addWidget(control)
        root.addLayout(controls)
        body = QHBoxLayout()
        body.setSpacing(14)
        self.overview = SplitOverview(self.source)
        body.addWidget(self.overview)
        previews = QVBoxLayout()
        self.first_caption, self.second_caption = QLabel(), QLabel()
        self.first_preview, self.second_preview = QLabel(), QLabel()
        for caption, preview in ((self.first_caption, self.first_preview),
                                 (self.second_caption, self.second_preview)):
            caption.setObjectName("dialogHint")
            caption.setAlignment(Qt.AlignmentFlag.AlignCenter)
            preview.setObjectName("pagePreview")
            preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
            preview.setFixedSize(280, 185)
            previews.addWidget(caption)
            previews.addWidget(preview)
        body.addLayout(previews)
        root.addLayout(body)
        output = QHBoxLayout()
        self.summary = QLabel()
        self.summary.setObjectName("dialogHint")
        output.addWidget(self.summary, 1)
        output.addWidget(QLabel("预览分区"))
        self.preview_index = QSpinBox()
        self.preview_index.setMinimum(1)
        output.addWidget(self.preview_index)
        root.addLayout(output)
        bottom = QHBoxLayout()
        hint = QLabel("拖动总览中的分割线调整位置，按编号顺序生成新页。")
        hint.setObjectName("dialogHint")
        bottom.addWidget(hint)
        bottom.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        bottom.addWidget(cancel)
        self.apply_button = QPushButton("分割页面")
        self.apply_button.setObjectName("primary")
        self.apply_button.clicked.connect(self.accept)
        bottom.addWidget(self.apply_button)
        root.addLayout(bottom)
        self.add_vertical.clicked.connect(lambda: self._add_line("vertical"))
        self.add_horizontal.clicked.connect(lambda: self._add_line("horizontal"))
        self.remove_line.clicked.connect(self._remove_line)
        self.overview.line_selected.connect(self.selector.setCurrentIndex)
        self.overview.line_moved.connect(self.percent.setValue)
        self.selector.currentIndexChanged.connect(self._select_line)
        self.direction.currentIndexChanged.connect(self._edit_line)
        self.position.valueChanged.connect(self.percent.setValue)
        self.percent.valueChanged.connect(self._edit_line)
        self.preview_index.valueChanged.connect(self._show_pair)
        self._rebuild_selector(0)

    def _cuts(self, direction):
        return sorted(value for axis, value in self.lines if axis == direction)

    def specification(self):
        if len(self.lines) == 1:
            direction, percent = self.lines[0]
            return {"direction": direction, "position": percent / 100}
        return {direction: [value / 100 for value in self._cuts(direction)]
                for direction in ("vertical", "horizontal")}

    def _add_line(self, direction):
        edges = [0, *self._cuts(direction), 100]
        start, end = max(zip(edges, edges[1:]), key=lambda pair: pair[1] - pair[0])
        self.lines.append((direction, (start + end) // 2))
        self._rebuild_selector(len(self.lines) - 1)

    def _remove_line(self):
        index = self.selector.currentIndex()
        if len(self.lines) > 1:
            self.lines.pop(index)
            self._rebuild_selector(min(index, len(self.lines) - 1))

    def _line_name(self, index):
        axis, percent = self.lines[index]
        return f"{index + 1} · {'竖线' if axis == 'vertical' else '横线'} {percent}%"

    def _rebuild_selector(self, index):
        with QSignalBlocker(self.selector):
            self.selector.clear()
            self.selector.addItems([self._line_name(item) for item in range(len(self.lines))])
            self.selector.setCurrentIndex(index)
        self._select_line(index)

    def _select_line(self, index):
        axis, percent = self.lines[index]
        with QSignalBlocker(self.direction), QSignalBlocker(self.percent), QSignalBlocker(self.position):
            self.direction.setCurrentIndex(0 if axis == "vertical" else 1)
            self.percent.setValue(percent)
            self.position.setValue(percent)
        self._refresh_previews()

    def _edit_line(self):
        index = self.selector.currentIndex()
        axis = "vertical" if self.direction.currentIndex() == 0 else "horizontal"
        self.lines[index] = (axis, self.percent.value())
        self.selector.setItemText(index, self._line_name(index))
        self.position.setValue(self.percent.value())
        self._refresh_previews()

    def _refresh_previews(self):
        width, height = self._display_width, self._display_height
        vertical = self._cuts("vertical")
        horizontal = self._cuts("horizontal")
        self.add_vertical.setEnabled(len(vertical) < 99 and width >= 40)
        self.add_horizontal.setEnabled(len(horizontal) < 99 and height >= 40)
        self.remove_line.setEnabled(len(self.lines) > 1)
        self.regions = []
        try:
            self.regions = split_regions(width, height, [value / 100 for value in vertical],
                                         [value / 100 for value in horizontal])
            self.summary.setText(f"共 {len(self.regions)} 页    按从左到右、从上到下的顺序排列")
        except ValueError as error:
            self.summary.setText(str(error))
        self.apply_button.setEnabled(bool(self.regions))
        self.overview.draw(self.lines, self.selector.currentIndex(), self.regions, width, height)
        self.preview_index.setEnabled(len(self.regions) > 2)
        self.preview_index.setMaximum(max(1, len(self.regions) - 1))
        self._show_pair()

    def _show_pair(self):
        captions = (self.first_caption, self.second_caption)
        previews = (self.first_preview, self.second_preview)
        if not self.regions:
            for label in (*captions, *previews):
                label.clear()
            return
        names = ("左页预览", "右页预览") if self.lines[0][0] == "vertical" else ("上页预览", "下页预览")
        for offset, (label, preview) in enumerate(zip(captions, previews)):
            index = self.preview_index.value() - 1 + offset
            rect = self.regions[index]
            label.setText(names[offset] if len(self.regions) == 2 else
                          f"分区 {index + 1}    {rect.width:.1f} × {rect.height:.1f} 磅")
            scale_x, scale_y = self.source.width() / self._display_width, self.source.height() / self._display_height
            left, top = round(rect.x0 * scale_x), round(rect.y0 * scale_y)
            region = self.source.copy(left, top, max(1, round(rect.x1 * scale_x) - left),
                                      max(1, round(rect.y1 * scale_y) - top))
            preview.setPixmap(region.scaled(preview.size() - QSize(12, 12),
                                             Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation))
