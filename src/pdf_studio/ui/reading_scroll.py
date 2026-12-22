"""Scroll within a page/spread, then turn it at the reading boundary."""

from PySide6.QtCore import QEvent, QPointF, Qt, QTimer, Signal
from PySide6.QtGui import QNativeGestureEvent
from PySide6.QtWidgets import QScrollArea


class ReadingScrollArea(QScrollArea):
    turn_requested = Signal(int)
    zoom_requested = Signal(float, QPointF)
    viewport_resized = Signal()
    user_scrolling = Signal()

    def __init__(self):
        super().__init__()
        self.paginated = True
        self.reading_enabled = False
        self._wheel_total = 0
        self._gesture_turned = False
        self._phased_gesture = False
        self._gesture_idle = QTimer(self)
        self._gesture_idle.setSingleShot(True)
        self._gesture_idle.setInterval(300)
        self._gesture_idle.timeout.connect(self.reset_gesture)
        self._pending_zoom_factor = 1.0
        self._pending_zoom_position = QPointF()
        self._native_zoom_timer = QTimer(self)
        self._native_zoom_timer.setSingleShot(True)
        self._native_zoom_timer.setInterval(16)
        self._native_zoom_timer.timeout.connect(self._flush_native_zoom)
        self.viewport().installEventFilter(self)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

    def watch_zoom_target(self, widget):
        widget.installEventFilter(self)

    def _flush_native_zoom(self):
        factor = self._pending_zoom_factor
        if abs(factor - 1.0) < 1e-6:
            return
        position = self._pending_zoom_position
        self._pending_zoom_factor = 1.0
        self.zoom_requested.emit(factor, position)

    def eventFilter(self, watched, event):
        if (event.type() == QEvent.Type.NativeGesture and self.reading_enabled
                and isinstance(event, QNativeGestureEvent)
                and event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture):
            factor = 1.0 + event.value()
            if factor > 0 and abs(factor - 1.0) >= 1e-4:
                self.user_scrolling.emit()
                self._pending_zoom_factor *= factor
                self._pending_zoom_factor = max(.25, min(4.0, self._pending_zoom_factor))
                point = event.position()
                if watched is not self.viewport():
                    point = QPointF(watched.mapTo(
                        self.viewport(), point.toPoint()))
                self._pending_zoom_position = point
                self._native_zoom_timer.start()
            event.accept()
            return True
        return super().eventFilter(watched, event)

    def reset_gesture(self):
        self._gesture_idle.stop()
        self._wheel_total = 0
        self._gesture_turned = False
        self._phased_gesture = False

    def wheelEvent(self, event):
        if not self.reading_enabled:
            super().wheelEvent(event)
            return
        self.user_scrolling.emit()
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            delta = event.angleDelta().y() or event.pixelDelta().y()
            if delta:
                self.zoom_requested.emit(
                    1.1 if delta > 0 else 1 / 1.1, event.position())
            event.accept()
            return
        if not self.paginated:
            super().wheelEvent(event)
            return

        pixels = event.pixelDelta()
        angles = event.angleDelta()
        delta = pixels.y() if not pixels.isNull() else angles.y()
        phase = event.phase()
        if phase == Qt.ScrollPhase.ScrollBegin:
            self.reset_gesture()
            self._phased_gesture = True
        elif phase == Qt.ScrollPhase.ScrollEnd:
            self._wheel_total = 0
            self._gesture_turned = True
            self._phased_gesture = True
            event.accept()
            return
        # Horizontal gestures remain ordinary horizontal panning.
        if not delta or abs(pixels.x()) > abs(pixels.y()) or event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            super().wheelEvent(event)
            return
        if self._phased_gesture and phase == Qt.ScrollPhase.NoScrollPhase:
            # A plain mouse-wheel event after a completed trackpad gesture is
            # a new input sequence.
            self.reset_gesture()
        # A phased trackpad sequence can pause between finger movement and
        # momentum. Keep its page-turn lock until Qt reports ScrollEnd.
        if self._phased_gesture:
            if self._gesture_turned:
                event.accept()
                return
        else:
            self._gesture_idle.start()
        if self._gesture_turned:
            # Trackpad inertia must never race through multiple PDF pages.
            event.accept()
            return
        bar = self.verticalScrollBar()
        at_edge = (delta < 0 and bar.value() >= bar.maximum()) or (delta > 0 and bar.value() <= bar.minimum())
        if not at_edge:
            self._wheel_total = 0
            super().wheelEvent(event)
            return
        if phase == Qt.ScrollPhase.ScrollMomentum:
            # Momentum may finish panning a zoomed page, but only deliberate
            # finger movement at the boundary can request another page.
            event.accept()
            return
        if self._wheel_total * delta < 0:
            self._wheel_total = 0
        self._wheel_total += delta
        threshold = 60 if not pixels.isNull() else 120
        if abs(self._wheel_total) >= threshold:
            self._wheel_total = 0
            # Discrete mouse notches each turn a page. A trackpad sequence,
            # including its momentum phase, turns at most one page/spread.
            self._gesture_turned = not pixels.isNull() or event.phase() != Qt.ScrollPhase.NoScrollPhase
            self.turn_requested.emit(1 if delta < 0 else -1)
        event.accept()

    def keyPressEvent(self, event):
        if not self.reading_enabled:
            super().keyPressEvent(event)
            return
        key = event.key()
        if self.paginated and key in (Qt.Key.Key_PageDown, Qt.Key.Key_PageUp, Qt.Key.Key_Space,
                                      Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_Left, Qt.Key.Key_Right):
            self.user_scrolling.emit()
            reverse = key in (Qt.Key.Key_PageUp, Qt.Key.Key_Up, Qt.Key.Key_Left)
            if key == Qt.Key.Key_Space and event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                reverse = True
            direction = -1 if reverse else 1
            bar = self.verticalScrollBar()
            at_edge = bar.value() <= bar.minimum() if reverse else bar.value() >= bar.maximum()
            if key in (Qt.Key.Key_Left, Qt.Key.Key_Right) or at_edge:
                self.turn_requested.emit(direction)
            else:
                step = 40 if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) else bar.pageStep()
                bar.setValue(bar.value() + direction * step)
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.viewport_resized.emit()
