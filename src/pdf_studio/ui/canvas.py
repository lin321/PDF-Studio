from PySide6.QtCore import QPointF, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (QColor, QFont, QPainter, QPainterPath, QPen,
                           QPixmap, QPolygonF)
from PySide6.QtWidgets import QWidget, QSizePolicy
import pymupdf as pdf


READING_THEMES = {
    "standard": {
        "label": "标准白", "background": "#eef0f3", "page": "#ffffff",
        "overlay": None,
    },
    "eye_care": {
        "label": "护眼绿", "background": "#e7ede2", "page": "#edf3e8",
        "overlay": (137, 176, 112, 38),
    },
    "warm": {
        "label": "暖色米黄", "background": "#f1eadc", "page": "#faf5e9",
        "overlay": (230, 196, 126, 42),
    },
    "paper": {
        "label": "羊皮纸", "background": "#e9ddc8", "page": "#f3e8d5",
        "overlay": (177, 128, 72, 38),
    },
    "gray": {
        "label": "柔和灰", "background": "#e8eaed", "page": "#f2f3f5",
        "overlay": (144, 153, 165, 30),
    },
    "blue": {
        "label": "清凉蓝", "background": "#e5edf3", "page": "#edf4f8",
        "overlay": (113, 164, 198, 32),
    },
    "night": {
        "label": "夜间", "background": "#292d34", "page": "#303640",
        "overlay": None,
    },
}


class PageCanvas(QWidget):
    MARGIN = 24
    region_selected = Signal(object)
    markup_selected = Signal(object)
    markup_preview_requested = Signal(object)
    ink_drawn = Signal(object)
    line_drawn = Signal(object)
    shape_drawn = Signal(str, object)
    pan_requested = Signal(object)
    object_clicked = Signal(object, bool)
    object_dragged = Signal(object, object)
    annotation_dragged = Signal(object, object)
    text_object_dragged = Signal(object, object)
    image_rotation_requested = Signal(object)
    text_selected = Signal(object)
    annotation_clicked = Signal(object)
    text_insertion_requested = Signal(object)
    cancel_requested = Signal()
    open_requested = Signal()

    def __init__(self):
        super().__init__()
        self.image = QPixmap()
        self.scale = 1.0
        self.mode = None
        self.start = None
        self.current = None
        self.points = []
        self._ink_path = QPainterPath()
        self.highlights = []
        self.text_selection = None
        self.markup_quads = []
        self.page_margin = self.MARGIN
        self.reading_theme = "standard"
        self.night_mode = False
        self.hand_anchor = None
        self.selection_persistent = True
        self.setMinimumSize(560, 600)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self._page_size = QSize()
        self._pressed_button = Qt.MouseButton.LeftButton
        self.image_selection = None
        self._image_drag_mode = None
        self._image_drag_start = None
        self._image_drag_origin_rect = None
        self._image_preview_rect = None
        self.text_object_selection = None
        self.annotation_style = None
        self.annotation_selection = None
        self._annotation_drag_mode = None
        self._annotation_drag_start = None
        self._annotation_drag_origin_rect = None
        self._annotation_preview_rect = None
        self._text_drag_mode = None
        self._text_drag_start = None
        self._text_drag_origin_rect = None
        self._text_preview_rect = None

    def page_origin(self):
        if self.image.isNull():
            return QPointF(self.page_margin, self.page_margin)
        return QPointF(max(self.page_margin, (self.width() - self.image.width()) / 2), self.page_margin)

    def set_page(self, pixmap, scale, highlights=()):
        self.image, self.scale = pixmap, scale
        self.highlights = list(highlights)
        self._page_size = pixmap.size()
        self.setFixedSize(pixmap.width() + self.page_margin * 2,
                          pixmap.height() + self.page_margin * 2)
        self.update()

    def set_placeholder(self, size, scale):
        self.scale = scale
        self._page_size = QSize(size)
        self.image = QPixmap()
        self.setFixedSize(size.width() + self.page_margin * 2,
                          size.height() + self.page_margin * 2)
        self.update()

    def release_image(self):
        self.image = QPixmap()
        self.update()

    def set_mode(self, mode, repaint=True):
        self.mode = mode
        self.markup_quads = []
        self.start = self.current = None
        self.points = []
        self._ink_path = QPainterPath()
        self._image_drag_mode = None
        self._image_drag_start = self._image_drag_origin_rect = None
        self._image_preview_rect = None
        self._text_drag_mode = None
        self._text_drag_start = self._text_drag_origin_rect = None
        self._text_preview_rect = None
        self._annotation_drag_mode = None
        self._annotation_drag_start = self._annotation_drag_origin_rect = None
        self._annotation_preview_rect = None
        if mode != "edit":
            self.image_selection = None
            self.text_object_selection = None
            self.annotation_selection = None
        if mode == 'hand':
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif mode in ('insert_text', 'markup'):
            self.setCursor(Qt.CursorShape.IBeamCursor)
        elif mode in ('region', 'ink', 'text', 'caret', 'line', 'arrow',
                      'rectangle', 'ellipse', 'area_highlight', 'note'):
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        if repaint:
            self.update()

    def _preview_dirty_rect(self, previous, current, include_start=False):
        points = [previous, current]
        if include_start and self.start is not None:
            points.append(self.start)
        if self.mode == "ink" and not include_start:
            # Only the newest freehand segment changed. Qt clips the repaint
            # while the already drawn stroke remains in the points list.
            points = [previous, current]
        if any(point is None for point in points):
            return self.rect()
        margin = 18
        if self.mode in ("line", "arrow", "rectangle", "ellipse",
                         "area_highlight"):
            _stroke, _fill, _opacity, width = self._shape_preview_style()
            margin += max(0, width * self.scale / 2)
        bounds = QRectF(points[0], points[0])
        for point in points[1:]:
            bounds = bounds.united(QRectF(point, point))
        return bounds.adjusted(-margin, -margin, margin, margin).toAlignedRect()

    def set_night_mode(self, enabled):
        self.set_reading_theme("night" if enabled else "standard")

    def set_reading_theme(self, theme):
        if theme not in READING_THEMES:
            return False
        self.reading_theme = theme
        self.night_mode = theme == "night"
        self.update()
        return True

    def set_text_selection(self, rect):
        origin = self.page_origin()
        self.text_selection = QRectF(origin.x() + rect[0] * self.scale,
                                     origin.y() + rect[1] * self.scale,
                                     (rect[2] - rect[0]) * self.scale,
                                     (rect[3] - rect[1]) * self.scale)
        self.update()

    def set_image_selection(self, image):
        self.image_selection = dict(image) if image else None
        if image:
            self.text_object_selection = None
            self.annotation_selection = None
        self._image_preview_rect = None
        if self.mode == "edit":
            self.setCursor(Qt.CursorShape.SizeAllCursor if image else Qt.CursorShape.ArrowCursor)
        self.update()

    def clear_image_selection(self):
        self.set_image_selection(None)

    def set_text_object_selection(self, item):
        self.text_object_selection = dict(item) if item else None
        if item:
            self.image_selection = None
            self.annotation_selection = None
        self._text_preview_rect = None
        if self.mode == "edit":
            self.setCursor(Qt.CursorShape.SizeAllCursor if item else Qt.CursorShape.ArrowCursor)
        self.update()

    def set_annotation_selection(self, item):
        self.annotation_selection = dict(item) if item else None
        if item:
            self.image_selection = None
            self.text_object_selection = None
        self._annotation_preview_rect = None
        if self.mode == "edit":
            self.setCursor(Qt.CursorShape.SizeAllCursor if item else Qt.CursorShape.ArrowCursor)
        self.update()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.cancel_requested.emit()
            event.accept()
        else:
            super().keyPressEvent(event)

    def mousePressEvent(self, event):
        if self.mode == 'hand' and event.button() == Qt.MouseButton.LeftButton:
            self.hand_anchor = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if self.mode == "select" and event.button() == Qt.MouseButton.LeftButton:
            self.text_selection = None
        if self.mode in ("insert_text", "line", "arrow", "rectangle",
                         "ellipse", "area_highlight", "note", "markup",
                         "region", "ink") and event.button() == Qt.MouseButton.LeftButton:
            origin = self.page_origin()
            page_rect = QRectF(origin.x(), origin.y(), self._page_size.width(), self._page_size.height())
            if not page_rect.contains(event.position()):
                return
            self.setFocus()
            self._pressed_button = event.button()
            self.start = self.current = event.position()
            self.points = [self.start]
            self._ink_path = (QPainterPath(self.start)
                              if self.mode == "ink" else QPainterPath())
            self.update()
            return
        if (self.mode == "edit" and event.button() == Qt.MouseButton.LeftButton
                and self.image_selection):
            point = self._page_point(event.position())
            rect = self.image_selection["rect"]
            rotation_handle = self._image_rotation_handle(rect)
            if (event.position() - rotation_handle).manhattanLength() <= 12:
                self.image_rotation_requested.emit(self.image_selection)
                return
            handle = self._image_handle_at(event.position(), rect)
            if handle:
                self._image_drag_mode = handle
            elif rect.contains(point):
                self._image_drag_mode = "move"
            if self._image_drag_mode:
                self._pressed_button = event.button()
                self._image_drag_start = point
                self._image_drag_origin_rect = rect
                self._image_preview_rect = rect
                self.start = self.current = event.position()
                self.setFocus()
                self.update()
                return
        if (self.mode == "edit" and event.button() == Qt.MouseButton.LeftButton
                and self.text_object_selection):
            point = self._page_point(event.position())
            rect = self.text_object_selection["rect"]
            if rect.contains(point):
                self._text_drag_mode = "move"
                self._text_drag_start = point
                self._text_drag_origin_rect = rect
                self._text_preview_rect = rect
                self.start = self.current = event.position()
                self.setFocus()
                self.update()
                return
        if (self.mode == "edit" and event.button() == Qt.MouseButton.LeftButton
                and self.annotation_selection):
            point = self._page_point(event.position())
            rect = self.annotation_selection["rect"]
            if rect.contains(point):
                self._annotation_drag_mode = "move"
                self._annotation_drag_start = point
                self._annotation_drag_origin_rect = rect
                self._annotation_preview_rect = rect
                self.start = self.current = event.position()
                self.setFocus()
                self.update()
                return
        if self.mode in ("edit", "form", "caret") and event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            self._pressed_button = event.button()
            self.setFocus()
            self.start = self.current = event.position()
            self.points = [self.start]
            return
        if self.mode and event.button() == Qt.MouseButton.LeftButton:
            self.setFocus()
            self.start = self.current = event.position()
            self.points = [self.start]
            self.update()

    def mouseMoveEvent(self, event):
        if self.hand_anchor is not None and event.buttons() & Qt.MouseButton.LeftButton:
            delta = self.hand_anchor - event.position()
            self.hand_anchor = event.position()
            self.pan_requested.emit(delta)
            return
        if self._image_drag_mode and self._image_drag_start is not None:
            point = self._page_point(event.position())
            self._image_preview_rect = self._dragged_image_rect(
                self._image_drag_origin_rect, self._image_drag_mode,
                point.x - self._image_drag_start.x, point.y - self._image_drag_start.y,
                keep_proportion=not bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            self.current = event.position()
            self.update()
            return
        if self._text_drag_mode and self._text_drag_start is not None:
            point = self._page_point(event.position())
            delta = point - self._text_drag_start
            self._text_preview_rect = pdf.Rect(self._text_drag_origin_rect) + (
                delta.x, delta.y, delta.x, delta.y)
            self.current = event.position()
            self.update()
            return
        if self._annotation_drag_mode and self._annotation_drag_start is not None:
            point = self._page_point(event.position())
            delta = point - self._annotation_drag_start
            self._annotation_preview_rect = pdf.Rect(self._annotation_drag_origin_rect) + (
                delta.x, delta.y, delta.x, delta.y)
            self.current = event.position()
            self.update()
            return
        if self.mode == "edit" and self.image_selection and not event.buttons():
            self.setCursor(self.image_cursor_at(event.position()))
        elif self.mode == "edit" and self.text_object_selection and not event.buttons():
            self.setCursor(Qt.CursorShape.SizeAllCursor if self.text_object_selection["rect"].contains(
                self._page_point(event.position())) else Qt.CursorShape.ArrowCursor)
        elif self.mode == "edit" and self.annotation_selection and not event.buttons():
            self.setCursor(Qt.CursorShape.SizeAllCursor if self.annotation_selection["rect"].contains(
                self._page_point(event.position())) else Qt.CursorShape.ArrowCursor)
        if self.start is not None:
            previous = self.current
            self.current = QPointF(max(0, min(event.position().x(), self.width())),
                                   max(0, min(event.position().y(), self.height())))
            if self.mode in ("line", "arrow", "rectangle", "ellipse",
                             "area_highlight", "markup", "region", "ink"):
                origin = self.page_origin()
                self.current = QPointF(
                    max(origin.x(), min(self.current.x(), origin.x() + self._page_size.width())),
                    max(origin.y(), min(self.current.y(), origin.y() + self._page_size.height())))
            if self.mode == 'ink':
                if ((self.current - self.points[-1]).manhattanLength() >= 1.5):
                    self.points.append(self.current)
                    self._ink_path.lineTo(self.current)
            if self.mode == "markup":
                origin = self.page_origin()
                self.markup_preview_requested.emit([
                    ((point.x() - origin.x()) / self.scale,
                     (point.y() - origin.y()) / self.scale)
                    for point in (self.start, self.current)])
            self.update(self._preview_dirty_rect(
                previous, self.current, include_start=self.mode != "ink"))

    def mouseReleaseEvent(self, event):
        if (self.image.isNull() and self._page_size.isEmpty()
                and event.button() == Qt.MouseButton.LeftButton):
            self.open_requested.emit()
            return
        if self.hand_anchor is not None and event.button() == Qt.MouseButton.LeftButton:
            self.hand_anchor = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return
        if self._text_drag_mode and event.button() == Qt.MouseButton.LeftButton:
            point = self._page_point(event.position())
            delta = point - self._text_drag_start
            preview = pdf.Rect(self._text_drag_origin_rect) + (
                delta.x, delta.y, delta.x, delta.y)
            moved = (event.position() - self.start).manhattanLength() >= 4
            item = dict(self.text_object_selection) if self.text_object_selection else None
            self._text_drag_mode = None
            self._text_drag_start = self._text_drag_origin_rect = None
            self._text_preview_rect = None
            self.start = self.current = None
            self.update()
            if moved and item:
                self.text_object_dragged.emit(item, preview)
            return
        if self._annotation_drag_mode and event.button() == Qt.MouseButton.LeftButton:
            point = self._page_point(event.position())
            delta = point - self._annotation_drag_start
            preview = pdf.Rect(self._annotation_drag_origin_rect) + (
                delta.x, delta.y, delta.x, delta.y)
            moved = (event.position() - self.start).manhattanLength() >= 4
            item = dict(self.annotation_selection) if self.annotation_selection else None
            self._annotation_drag_mode = None
            self._annotation_drag_start = self._annotation_drag_origin_rect = None
            self._annotation_preview_rect = None
            self.start = self.current = None
            self.update()
            if moved and item:
                self.annotation_dragged.emit(item, preview)
            return
        if self._image_drag_mode and event.button() == Qt.MouseButton.LeftButton:
            preview = self._dragged_image_rect(
                self._image_drag_origin_rect, self._image_drag_mode,
                self._page_point(event.position()).x - self._image_drag_start.x,
                self._page_point(event.position()).y - self._image_drag_start.y,
                keep_proportion=not bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            moved = (event.position() - self.start).manhattanLength() >= 4
            image = dict(self.image_selection) if self.image_selection else None
            if image:
                image["keep_proportion"] = not bool(
                    event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self._image_drag_mode = None
            self._image_drag_start = self._image_drag_origin_rect = None
            self._image_preview_rect = None
            self.start = self.current = None
            self.update()
            if moved and image:
                self.object_dragged.emit(image, preview)
            return
        if self.start is None or event.button() not in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton):
            return
        end = QPointF(max(0, min(event.position().x(), self.width())),
                      max(0, min(event.position().y(), self.height())))
        mode = self.mode
        origin = self.page_origin()
        if mode in ("region", "ink"):
            end = QPointF(max(origin.x(), min(end.x(), origin.x() + self._page_size.width())),
                          max(origin.y(), min(end.y(), origin.y() + self._page_size.height())))
        start = self.start - origin
        end_on_page = end - origin
        rect = QRectF(start, end_on_page).normalized()
        distance = (end - self.start).manhattanLength()
        points = [((p.x() - origin.x()) / self.scale, (p.y() - origin.y()) / self.scale)
                  for p in self.points + [end]]
        if mode in ("rectangle", "ellipse", "area_highlight"):
            end_on_page = QPointF(
                max(0, min(end.x() - origin.x(), self._page_size.width())),
                max(0, min(end.y() - origin.y(), self._page_size.height())))
            shape_rect = QRectF(start, end_on_page).normalized()
            shape = (shape_rect.left() / self.scale, shape_rect.top() / self.scale,
                     shape_rect.right() / self.scale, shape_rect.bottom() / self.scale)
            dirty = self._preview_dirty_rect(self.current, end, include_start=True)
            self.set_mode(mode, repaint=False)
            self.update(dirty)
            if (shape_rect.width() >= 4 and shape_rect.height() >= 4
                    and event.button() == Qt.MouseButton.LeftButton):
                self.shape_drawn.emit(mode, shape)
            return
        if mode in ("line", "arrow", "markup"):
            # Lines have two directed endpoints: a zero-height/width drag is
            # valid, and normalizing a selection rectangle would lose direction.
            end_on_page = QPointF(max(0, min(end_on_page.x(), self._page_size.width())),
                                 max(0, min(end_on_page.y(), self._page_size.height())))
            endpoints = [(start.x() / self.scale, start.y() / self.scale),
                         (end_on_page.x() / self.scale, end_on_page.y() / self.scale)]
            dirty = self._preview_dirty_rect(self.current, end, include_start=True)
            self.set_mode(mode, repaint=False)
            self.update(dirty)
            if ((end_on_page - start).manhattanLength() >= 4
                    and event.button() == Qt.MouseButton.LeftButton):
                if mode == "markup":
                    self.markup_selected.emit(endpoints)
                else:
                    self.line_drawn.emit(endpoints)
            return
        if mode == "insert_text":
            self.start = self.current = None
            self.update()
            self.text_insertion_requested.emit((start.x() / self.scale,
                                                start.y() / self.scale))
            return
        if mode == "select":
            self.start = self.current = None
            self.update()
            if distance >= 5:
                self.text_selected.emit((rect.left() / self.scale, rect.top() / self.scale,
                                         rect.right() / self.scale, rect.bottom() / self.scale))
            else:
                self.annotation_clicked.emit((start.x() / self.scale, start.y() / self.scale))
            return
        if mode == "note" and distance >= 7:
            self.set_mode(mode)
            return
        if mode in ("edit", "form", "caret", "note") and distance < 7:
            self.set_mode(mode)
            self.object_clicked.emit((start.x() / self.scale, start.y() / self.scale),
                                      self._pressed_button == Qt.MouseButton.RightButton)
            return
        if mode not in ('region', 'ink') or not self.selection_persistent:
            self.set_mode(None)
        else:
            self.start = self.current = None
            self.points = []
            self.update()
        if mode == 'ink' and len(points) > 2:
            self.ink_drawn.emit(points)
        elif mode in ('region', 'text') and rect.width() >= 4 and rect.height() >= 4:
            self.region_selected.emit((rect.left() / self.scale, rect.top() / self.scale,
                                       rect.right() / self.scale, rect.bottom() / self.scale))

    def _page_point(self, widget_point):
        origin = self.page_origin()
        return pdf.Point((widget_point.x() - origin.x()) / self.scale,
                         (widget_point.y() - origin.y()) / self.scale)

    def _image_rect_widget(self, rect):
        origin = self.page_origin()
        return QRectF(origin.x() + rect.x0 * self.scale,
                      origin.y() + rect.y0 * self.scale,
                      rect.width * self.scale, rect.height * self.scale)

    def _image_handle_positions(self, rect):
        bounds = self._image_rect_widget(rect)
        return {
            "nw": QPointF(bounds.left(), bounds.top()),
            "n": QPointF(bounds.center().x(), bounds.top()),
            "ne": QPointF(bounds.right(), bounds.top()),
            "e": QPointF(bounds.right(), bounds.center().y()),
            "se": QPointF(bounds.right(), bounds.bottom()),
            "s": QPointF(bounds.center().x(), bounds.bottom()),
            "sw": QPointF(bounds.left(), bounds.bottom()),
            "w": QPointF(bounds.left(), bounds.center().y()),
        }

    def _image_handle_at(self, widget_point, rect):
        for name, handle in self._image_handle_positions(rect).items():
            if abs(widget_point.x() - handle.x()) <= 7 and abs(widget_point.y() - handle.y()) <= 7:
                return name
        return None

    def _image_rotation_handle(self, rect):
        bounds = self._image_rect_widget(rect)
        return QPointF(bounds.center().x(), bounds.top() - 22)

    def image_cursor_at(self, widget_point):
        if not self.image_selection:
            return Qt.CursorShape.ArrowCursor
        rect = self.image_selection["rect"]
        if (widget_point - self._image_rotation_handle(rect)).manhattanLength() <= 12:
            return Qt.CursorShape.PointingHandCursor
        handle = self._image_handle_at(widget_point, rect)
        cursors = {
            "nw": Qt.CursorShape.SizeFDiagCursor, "se": Qt.CursorShape.SizeFDiagCursor,
            "ne": Qt.CursorShape.SizeBDiagCursor, "sw": Qt.CursorShape.SizeBDiagCursor,
            "n": Qt.CursorShape.SizeVerCursor, "s": Qt.CursorShape.SizeVerCursor,
            "e": Qt.CursorShape.SizeHorCursor, "w": Qt.CursorShape.SizeHorCursor,
        }
        if handle:
            return cursors[handle]
        if rect.contains(self._page_point(widget_point)):
            return Qt.CursorShape.SizeAllCursor
        return Qt.CursorShape.ArrowCursor

    @staticmethod
    def _dragged_image_rect(rect, mode, dx, dy, keep_proportion=True):
        rect = pdf.Rect(rect)
        if mode == "move":
            return rect + (dx, dy, dx, dy)

        left = mode in {"nw", "w", "sw"}
        right = mode in {"ne", "e", "se"}
        top = mode in {"nw", "n", "ne"}
        bottom = mode in {"sw", "s", "se"}
        ratio = rect.width / rect.height if rect.height else 1
        if keep_proportion:
            if mode in {"nw", "ne", "sw", "se"}:
                anchor_x = rect.x1 if left else rect.x0
                anchor_y = rect.y1 if top else rect.y0
                pointer_x = (rect.x0 if left else rect.x1) + dx
                pointer_y = (rect.y0 if top else rect.y1) + dy
                width = abs(pointer_x - anchor_x)
                height = abs(pointer_y - anchor_y)
                if width / ratio >= height:
                    height = width / ratio
                else:
                    width = height * ratio
                x0, x1 = ((anchor_x - width, anchor_x) if left
                          else (anchor_x, anchor_x + width))
                y0, y1 = ((anchor_y - height, anchor_y) if top
                          else (anchor_y, anchor_y + height))
                return pdf.Rect(x0, y0, x1, y1)
            if mode in {"e", "w"}:
                anchor_x = rect.x1 if left else rect.x0
                pointer_x = (rect.x0 if left else rect.x1) + dx
                width = abs(pointer_x - anchor_x)
                height = width / ratio
                x0, x1 = ((anchor_x - width, anchor_x) if left
                          else (anchor_x, anchor_x + width))
                cy = (rect.y0 + rect.y1) / 2
                return pdf.Rect(x0, cy - height / 2, x1, cy + height / 2)
            anchor_y = rect.y1 if top else rect.y0
            pointer_y = (rect.y0 if top else rect.y1) + dy
            height = abs(pointer_y - anchor_y)
            width = height * ratio
            y0, y1 = ((anchor_y - height, anchor_y) if top
                      else (anchor_y, anchor_y + height))
            cx = (rect.x0 + rect.x1) / 2
            return pdf.Rect(cx - width / 2, y0, cx + width / 2, y1)

        x0, y0, x1, y1 = rect.x0, rect.y0, rect.x1, rect.y1
        if left:
            x0 += dx
        if right:
            x1 += dx
        if top:
            y0 += dy
        if bottom:
            y1 += dy
        return pdf.Rect(min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    def paintEvent(self, event):
        painter = QPainter(self)
        reading_style = READING_THEMES[self.reading_theme]
        painter.fillRect(self.rect(), QColor(reading_style["background"]))
        if self.image.isNull() and not self._page_size.isEmpty():
            painter.fillRect(QRectF(self.page_origin().x(), self.page_origin().y(), self._page_size.width(), self._page_size.height()), QColor(reading_style["page"]))
            return
        if self.image.isNull():
            painter.fillRect(self.rect(), QColor(reading_style["background"]))
            card = QRectF(max(24, (self.width() - 430) / 2),
                          max(24, (self.height() - 250) / 2), 430, 250)
            painter.setPen(QPen(QColor('#dfe3e9'), 1))
            painter.setBrush(QColor('#ffffff'))
            painter.drawRoundedRect(card, 12, 12)
            center_x = card.center().x()
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor('#fbe8ef'))
            painter.drawEllipse(QPointF(center_x, card.top() + 47), 28, 28)
            painter.setPen(QColor('#e52467'))
            painter.setFont(QFont('Arial', 24, QFont.Weight.DemiBold))
            painter.drawText(QRectF(center_x - 28, card.top() + 19, 56, 56),
                             Qt.AlignmentFlag.AlignCenter, '+')
            painter.setPen(QColor('#303846'))
            painter.setFont(QFont('Arial', 16, QFont.Weight.DemiBold))
            painter.drawText(QRectF(card.left(), card.top() + 92, card.width(), 28),
                             Qt.AlignmentFlag.AlignCenter, '开始编辑 PDF')
            painter.setPen(QColor('#697487'))
            painter.setFont(QFont('Arial', 12))
            painter.drawText(QRectF(card.left(), card.top() + 130, card.width(), 24),
                             Qt.AlignmentFlag.AlignCenter, '打开本地文件，或将 PDF 拖入此处')
            painter.setPen(QColor('#9aa2af'))
            painter.setFont(QFont('Arial', 11))
            painter.drawText(QRectF(card.left(), card.top() + 177, card.width(), 24),
                             Qt.AlignmentFlag.AlignCenter, '快捷键  ⌘O  /  Ctrl+O')
            return
        origin = self.page_origin()
        page_rect = QRectF(origin.x(), origin.y(), self.image.width(), self.image.height())
        painter.fillRect(page_rect.adjusted(2, 2, 4, 4), QColor(0, 0, 0, 22))
        painter.fillRect(page_rect, QColor(reading_style["page"]))
        painter.drawPixmap(round(origin.x()), round(origin.y()), self.image)
        if self.night_mode:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Difference)
            painter.fillRect(page_rect, Qt.GlobalColor.white)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        elif reading_style["overlay"]:
            painter.fillRect(page_rect, QColor(*reading_style["overlay"]))
        painter.setPen(QPen(QColor('#eea820'), 1.5))
        painter.setBrush(QColor(255, 214, 0, 80))
        for rect in self.highlights:
            painter.drawRect(QRectF(origin.x() + rect.x0 * self.scale, origin.y() + rect.y0 * self.scale,
                                    rect.width * self.scale, rect.height * self.scale))
        if self.text_selection is not None:
            painter.setPen(QPen(QColor("#3278dc"), 1))
            painter.setBrush(QColor(62, 132, 232, 65))
            painter.drawRect(self.text_selection)
        if self.image_selection and self.mode == "edit":
            selection_rect = self._image_preview_rect or self.image_selection["rect"]
            bounds = self._image_rect_widget(selection_rect)
            painter.setPen(QPen(QColor("#e52467"), 1.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRect(bounds)
            painter.setBrush(QColor("white"))
            for handle in self._image_handle_positions(selection_rect).values():
                painter.drawRect(QRectF(handle.x() - 4, handle.y() - 4, 8, 8))
            rotation_handle = self._image_rotation_handle(selection_rect)
            painter.drawLine(QPointF(bounds.center().x(), bounds.top()), rotation_handle)
            painter.setBrush(QColor("white"))
            painter.drawEllipse(rotation_handle, 8, 8)
            painter.setPen(QColor("#e52467"))
            painter.drawText(QRectF(rotation_handle.x() - 8, rotation_handle.y() - 9, 16, 18),
                             Qt.AlignmentFlag.AlignCenter, "↻")
        if self.text_object_selection and self.mode == "edit":
            selection_rect = self._text_preview_rect or self.text_object_selection["rect"]
            bounds = self._image_rect_widget(selection_rect)
            painter.setPen(QPen(QColor("#3278dc"), 1.5, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(50, 120, 220, 28))
            painter.drawRect(bounds)
        if self.annotation_selection and self.mode == "edit":
            selection_rect = self._annotation_preview_rect or self.annotation_selection["rect"]
            bounds = self._image_rect_widget(selection_rect)
            painter.setPen(QPen(QColor("#7a4de8"), 1.5, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(122, 77, 232, 28))
            painter.drawRect(bounds)
        if self.start is not None and self.current is not None and not self._image_drag_mode:
            painter.setPen(QPen(QColor('#3478ef'), 1.5, Qt.PenStyle.DashLine))
            painter.setBrush(QColor(52, 120, 239, 35))
            if self.mode == 'ink':
                painter.setPen(QPen(QColor('#dc3545'), 2))
                painter.drawPath(self._ink_path)
            elif self.mode in ("line", "arrow"):
                stroke, _fill, _opacity, width = self._shape_preview_style()
                painter.setPen(QPen(stroke, max(1.0, width * self.scale)))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawLine(self.start, self.current)
                vector = self.current - self.start
                length = (vector.x() ** 2 + vector.y() ** 2) ** .5
                if self.mode == "arrow" and length > 1:
                    direction = vector / length
                    head = min(14, length / 2)
                    normal = QPointF(-direction.y(), direction.x())
                    base = self.current - direction * head
                    wing_a = base + normal * (head * .45)
                    wing_b = base - normal * (head * .45)
                    painter.setBrush(stroke)
                    painter.drawPolygon(QPolygonF([self.current, wing_a, wing_b]))
            elif self.mode in ("rectangle", "ellipse", "area_highlight"):
                stroke, fill, opacity, width = self._shape_preview_style()
                painter.setPen(QPen(stroke, max(1.0, width * self.scale)))
                painter.setBrush(fill if fill is not None else Qt.BrushStyle.NoBrush)
                bounds = QRectF(self.start, self.current).normalized()
                if self.mode == "ellipse":
                    painter.drawEllipse(bounds)
                else:
                    painter.drawRect(bounds)
            elif self.mode == "markup":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor(52, 120, 239, 75))
                origin = self.page_origin()
                for quad in self.markup_quads:
                    painter.drawPolygon(QPolygonF([
                        QPointF(origin.x() + point.x * self.scale,
                                origin.y() + point.y * self.scale)
                        for point in (quad.ul, quad.ur, quad.lr, quad.ll)]))
            else:
                painter.drawRect(QRectF(self.start, self.current).normalized())

    def _shape_preview_style(self):
        if self.mode == "area_highlight":
            stroke_rgb = (1.0, .72, .05)
            fill_rgb = (1.0, .86, .12)
            opacity, width = .35, 1.5
        else:
            stroke_rgb, fill_rgb = (.86, .18, .22), None
            opacity, width = 1.0, 1.5
        style = self.annotation_style or {}
        stroke_rgb = style.get("stroke", stroke_rgb)
        if "fill" in style:
            fill_rgb = style["fill"]
        opacity = float(style.get("opacity", opacity))
        width = float(style.get("width", width))
        stroke = QColor.fromRgbF(*stroke_rgb, opacity)
        fill = (QColor.fromRgbF(*fill_rgb, opacity)
                if fill_rgb is not None else None)
        return stroke, fill, opacity, width
