"""Shared PySide6 player widgets, adaptive deinterlacer, channel model, and theme."""

from __future__ import annotations

import ctypes
import ctypes.wintypes
import sys
from typing import Any, Optional

import numpy as np
from PySide6.QtCore import (
    QAbstractTableModel,
    QModelIndex,
    QObject,
    QPoint,
    QRunnable,
    QSizeF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QBrush, QColor, QCursor, QImage
from PySide6.QtMultimedia import QVideoFrame, QVideoSink
from PySide6.QtMultimediaWidgets import QGraphicsVideoItem
from PySide6.QtWidgets import (
    QFrame,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from xtream_m3u import M3UChannel

MODERN_DARK_QSS = """
QMainWindow, QWidget {
    background-color: #14171c;
    color: #d8dee9;
    font-family: "Segoe UI", sans-serif;
    font-size: 9pt;
}
QFrame#Card {
    background-color: #1b2028;
    border: 1px solid #2b323d;
    border-radius: 5px;
}
QLabel#SectionTitle {
    color: #eceff4;
    font-size: 9pt;
    font-weight: 600;
}
QLabel#MutedLabel {
    color: #8b949e;
    font-size: 8.5pt;
}
QLabel#StatusBadge {
    background-color: #14171c;
    border: 1px solid #2b323d;
    border-radius: 4px;
    padding: 3px 8px;
    color: #7dd3fc;
}
QPlainTextEdit, QLineEdit, QComboBox {
    background-color: #14171c;
    color: #eceff4;
    border: 1px solid #2b323d;
    border-radius: 4px;
    padding: 3px 6px;
    selection-background-color: #2563eb;
}
QPlainTextEdit:focus, QLineEdit:focus, QComboBox:focus {
    border-color: #60a5fa;
}
QComboBox::drop-down {
    border: none;
    width: 18px;
}
QTableWidget, QTableView {
    background-color: #14171c;
    alternate-background-color: #181c23;
    color: #d8dee9;
    gridline-color: #232832;
    border: 1px solid #2b323d;
    border-radius: 4px;
    selection-background-color: #1d4ed8;
    selection-color: #ffffff;
}
QHeaderView::section {
    background-color: #1b2028;
    color: #adbac7;
    border: none;
    border-bottom: 1px solid #2b323d;
    border-right: 1px solid #2b323d;
    padding: 3px 6px;
    font-weight: 600;
}
QPushButton {
    background-color: #262c36;
    color: #e2e8f0;
    border: 1px solid #384150;
    border-radius: 4px;
    padding: 3px 10px;
    min-height: 20px;
}
QPushButton:hover {
    background-color: #323a47;
    border-color: #4c566a;
}
QPushButton:disabled {
    background-color: #1b2028;
    color: #555e6d;
    border-color: #262c36;
}
QPushButton#PrimaryBtn {
    border-color: #3b82f6;
    color: #dbeafe;
}
QPushButton#PrimaryBtn:hover {
    background-color: #1e3a8a;
}
QPushButton#CheckBtn {
    border-color: #6366f1;
    color: #e0e7ff;
}
QPushButton#CheckBtn:hover {
    background-color: #312e81;
}
QPushButton#UploadBtn {
    border-color: #22c55e;
    color: #dcfce7;
}
QPushButton#UploadBtn:hover {
    background-color: #14532d;
}
QProgressBar {
    background-color: #14171c;
    border: 1px solid #2b323d;
    border-radius: 3px;
    text-align: center;
    max-height: 10px;
}
QProgressBar::chunk {
    background-color: #60a5fa;
    border-radius: 2px;
}
QSplitter::handle {
    background-color: #2b323d;
    width: 2px;
    height: 2px;
}
"""


def _blend_odd_lines_inplace(plane: np.ndarray, threshold: int = 12) -> None:
    """
    Adaptive spatial deinterlacer (zero blur on progressive/static areas):
    only interpolates odd-row pixels that protrude beyond [min(top, bot), max(top, bot)]
    by more than `threshold` (classic interlacing comb pattern).
    """
    if plane.shape[0] < 4:
        return
    top = plane[0:-2:2]
    bot = plane[2::2]
    rows = top.shape[0]
    mid = plane[1 : rows * 2 : 2]

    lo = np.minimum(top, bot)
    hi = np.maximum(top, bot)
    lo_t = np.where(lo > threshold, lo - threshold, 0)
    hi_t = np.where(hi < (255 - threshold), hi + threshold, 255)
    combed = (mid < lo_t) | (mid > hi_t)
    if np.any(combed):
        avg = ((top & 0xFE) >> 1) + ((bot & 0xFE) >> 1)
        mid[combed] = avg[combed]


def deinterlace_video_frame(frame: QVideoFrame) -> QVideoFrame:
    """Apply fast adaptive spatial deinterlacing to a QVideoFrame."""
    if not frame.isValid() or frame.height() < 4:
        return frame

    if frame.map(QVideoFrame.ReadWrite):
        try:
            planes = max(1, frame.planeCount())
            base_h = frame.height()
            for p_idx in range(planes):
                bpl = frame.bytesPerLine(p_idx)
                if bpl <= 0:
                    continue
                plane_h = base_h if p_idx == 0 else max(1, base_h // 2)
                buf = frame.bits(p_idx)
                if buf is None:
                    continue
                needed = plane_h * bpl
                if len(buf) < needed:
                    plane_h = len(buf) // bpl
                if plane_h >= 4:
                    arr = np.frombuffer(buf, dtype=np.uint8, count=plane_h * bpl).reshape(
                        (plane_h, bpl)
                    )
                    _blend_odd_lines_inplace(arr)
            return frame
        finally:
            frame.unmap()

    img = frame.toImage()
    if img.isNull():
        return frame
    if img.format() not in (
        QImage.Format_RGB32,
        QImage.Format_ARGB32,
        QImage.Format_ARGB32_Premultiplied,
    ):
        img = img.convertToFormat(QImage.Format_RGB32)
    h = img.height()
    bpl = img.bytesPerLine()
    if h >= 4 and bpl > 0:
        arr = np.frombuffer(img.bits(), dtype=np.uint8, count=h * bpl).reshape((h, bpl))
        _blend_odd_lines_inplace(arr)
    out = QVideoFrame(img)
    out.setStartTime(frame.startTime())
    out.setEndTime(frame.endTime())
    return out


class WorkerSignals(QObject):
    progress = Signal(str)
    finished = Signal(object)
    error = Signal(str)


class TaskRunnable(QRunnable):
    """Run a callable on QThreadPool and emit Qt signals safely back to UI."""

    def __init__(self, fn: Any) -> None:
        super().__init__()
        self.fn = fn
        self.signals = WorkerSignals()

    def run(self) -> None:
        try:
            res = self.fn(self.signals.progress.emit)
            self.signals.finished.emit(res)
        except Exception as exc:
            self.signals.error.emit(str(exc))


class InteractiveVideoWidget(QGraphicsView):
    """
    QGraphicsView + QGraphicsVideoItem surface with no native child HWND,
    supporting double-arrow resize cursors, generous corner resizing, and fullscreen.
    """

    doubleClicked = Signal()
    escapePressed = Signal()
    _EDGE_MARGIN = 12
    _CORNER_MARGIN = 26

    def __init__(self) -> None:
        super().__init__()
        self._scene = QGraphicsScene(self)
        self._scene.setBackgroundBrush(QBrush(QColor("#020617")))
        self._video_item = QGraphicsVideoItem()
        self._video_item.setAspectRatioMode(Qt.KeepAspectRatio)
        self._scene.addItem(self._video_item)
        self.setScene(self._scene)

        self.setFrameShape(QFrame.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet("background-color: #020617; border: none;")
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self._press_pos: Optional[QPoint] = None
        self._is_fullscreen_mode = False

    def videoSink(self) -> QVideoSink:  # noqa: N802
        return self._video_item.videoSink()

    def set_fullscreen_flag(self, active: bool) -> None:
        self._is_fullscreen_mode = active
        if active:
            self.viewport().setCursor(Qt.ArrowCursor)

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        size = self.viewport().size()
        self._scene.setSceneRect(0, 0, size.width(), size.height())
        self._video_item.setPos(0, 0)
        self._video_item.setSize(QSizeF(size))

    def _edges_at(self, pos: QPoint) -> Qt.Edges:
        w, h = self.viewport().width(), self.viewport().height()
        x, y = pos.x(), pos.y()

        near_left = x <= self._CORNER_MARGIN
        near_right = x >= w - self._CORNER_MARGIN
        near_top = y <= self._CORNER_MARGIN
        near_bottom = y >= h - self._CORNER_MARGIN
        if (near_left or near_right) and (near_top or near_bottom):
            edges = Qt.Edges()
            edges |= Qt.LeftEdge if near_left else Qt.RightEdge
            edges |= Qt.TopEdge if near_top else Qt.BottomEdge
            return edges

        edges = Qt.Edges()
        if x <= self._EDGE_MARGIN:
            edges |= Qt.LeftEdge
        elif x >= w - self._EDGE_MARGIN:
            edges |= Qt.RightEdge
        if y <= self._EDGE_MARGIN:
            edges |= Qt.TopEdge
        elif y >= h - self._EDGE_MARGIN:
            edges |= Qt.BottomEdge
        return edges

    def _update_edge_cursor(self, edges: Qt.Edges) -> None:
        if edges in (Qt.LeftEdge | Qt.TopEdge, Qt.RightEdge | Qt.BottomEdge):
            self.viewport().setCursor(Qt.SizeFDiagCursor)
        elif edges in (Qt.RightEdge | Qt.TopEdge, Qt.LeftEdge | Qt.BottomEdge):
            self.viewport().setCursor(Qt.SizeBDiagCursor)
        elif edges & (Qt.LeftEdge | Qt.RightEdge):
            self.viewport().setCursor(Qt.SizeHorCursor)
        elif edges & (Qt.TopEdge | Qt.BottomEdge):
            self.viewport().setCursor(Qt.SizeVerCursor)
        else:
            self.viewport().setCursor(Qt.ArrowCursor)

    def _is_in_detached_frameless(self) -> bool:
        win = self.window()
        return (
            not self._is_fullscreen_mode
            and win is not None
            and isinstance(win, DetachedPlayerWindow)
        )

    def mousePressEvent(self, event: Any) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton and self._is_in_detached_frameless():
            pos = event.position().toPoint()
            edges = self._edges_at(pos)
            handle = self.window().windowHandle()
            if edges and handle is not None and handle.startSystemResize(edges):
                event.accept()
                return
            self._press_pos = pos
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: Any) -> None:  # noqa: N802
        if self._is_in_detached_frameless():
            pos = event.position().toPoint()
            if self._press_pos is not None and (event.buttons() & Qt.LeftButton):
                if (pos - self._press_pos).manhattanLength() > 4:
                    self._press_pos = None
                    handle = self.window().windowHandle()
                    if handle is not None and handle.startSystemMove():
                        event.accept()
                        return
            else:
                self._update_edge_cursor(self._edges_at(pos))
        elif self.viewport().cursor().shape() != Qt.ArrowCursor:
            self.viewport().setCursor(Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: Any) -> None:  # noqa: N802
        self._press_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: Any) -> None:  # noqa: N802
        self._press_pos = None
        self.doubleClicked.emit()
        event.accept()

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape and self._is_fullscreen_mode:
            self.escapePressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class FullscreenVideoWindow(QWidget):
    """Frameless fullscreen container for the video widget."""

    closed = Signal()

    def __init__(self) -> None:
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self.setStyleSheet("background-color: #000000;")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

    def keyPressEvent(self, event: Any) -> None:  # noqa: N802
        if event.key() == Qt.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        self.closed.emit()
        event.accept()


class FloatingWindowControls(QWidget):
    """Frameless hover overlay bar with _, [], x buttons at top-right of detached player."""

    def __init__(
        self,
        target_window: "DetachedPlayerWindow",
        tip_min: str = "Minimizar",
        tip_max: str = "Maximizar / Restaurar",
        tip_close: str = "Acoplar de nuevo",
    ) -> None:
        super().__init__(
            target_window,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.WindowDoesNotAcceptFocus,
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._target = target_window

        container = QFrame(self)
        container.setStyleSheet(
            "QFrame { background-color: rgba(20, 23, 28, 215); "
            "border: 1px solid #384150; border-radius: 4px; }"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(container)

        row = QHBoxLayout(container)
        row.setContentsMargins(3, 2, 3, 2)
        row.setSpacing(2)

        btn_style = (
            "QPushButton { background: transparent; color: #e2e8f0; border: none; "
            "padding: 2px 6px; font-size: 9pt; min-height: 16px; border-radius: 3px; }"
            "QPushButton:hover { background-color: #323a47; }"
        )
        close_style = (
            "QPushButton { background: transparent; color: #e2e8f0; border: none; "
            "padding: 2px 6px; font-size: 9pt; min-height: 16px; border-radius: 3px; }"
            "QPushButton:hover { background-color: #dc2626; color: #ffffff; }"
        )

        self.btn_min = QPushButton("_")
        self.btn_min.setStyleSheet(btn_style)
        self.btn_min.setToolTip(tip_min)
        self.btn_min.clicked.connect(target_window.showMinimized)

        self.btn_max = QPushButton("□")
        self.btn_max.setStyleSheet(btn_style)
        self.btn_max.setToolTip(tip_max)
        self.btn_max.clicked.connect(self._toggle_maximize)

        self.btn_close = QPushButton("✕")
        self.btn_close.setStyleSheet(close_style)
        self.btn_close.setToolTip(tip_close)
        self.btn_close.clicked.connect(target_window.close)

        row.addWidget(self.btn_min)
        row.addWidget(self.btn_max)
        row.addWidget(self.btn_close)
        self.adjustSize()

    def _toggle_maximize(self) -> None:
        if self._target.isMaximized():
            self._target.showNormal()
            self.btn_max.setText("□")
        else:
            self._target.showMaximized()
            self.btn_max.setText("❐")


class DetachedPlayerWindow(QWidget):
    """Frameless, always-on-top, edge/corner-resizable floating window with hover controls."""

    closed = Signal()

    def __init__(
        self,
        title: str = "Reproductor M3U (Siempre visible)",
        tip_min: str = "Minimizar",
        tip_max: str = "Maximizar / Restaurar",
        tip_close: str = "Acoplar de nuevo",
    ) -> None:
        super().__init__(None, Qt.Window | Qt.WindowStaysOnTopHint | Qt.FramelessWindowHint)
        self.setWindowTitle(title)
        self.resize(640, 360)
        self.setMinimumSize(240, 135)
        self.setMouseTracking(True)
        self.setStyleSheet("background-color: #020617;")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._controls = FloatingWindowControls(
            self, tip_min=tip_min, tip_max=tip_max, tip_close=tip_close
        )
        self._hover_timer = QTimer(self)
        self._hover_timer.setInterval(90)
        self._hover_timer.timeout.connect(self._sync_hover_controls)

    def _position_controls(self) -> None:
        self._controls.adjustSize()
        x = self.x() + self.width() - self._controls.width() - 16
        y = self.y() + 14
        self._controls.move(x, y)

    def _sync_hover_controls(self) -> None:
        if not self.isVisible() or self.isMinimized():
            if self._controls.isVisible():
                self._controls.hide()
            return
        cursor_pos = QCursor.pos()
        inside = self.frameGeometry().adjusted(-2, -2, 2, 2).contains(cursor_pos) or (
            self._controls.isVisible() and self._controls.frameGeometry().contains(cursor_pos)
        )
        if inside:
            self._position_controls()
            if not self._controls.isVisible():
                self._controls.show()
            self._controls.raise_()
        elif self._controls.isVisible():
            self._controls.hide()

    def _hit_test_border(self, local: QPoint) -> int:
        w, h = self.width(), self.height()
        x, y = local.x(), local.y()
        edge = InteractiveVideoWidget._EDGE_MARGIN
        corner = InteractiveVideoWidget._CORNER_MARGIN

        near_left = x <= corner
        near_right = x >= w - corner
        near_top = y <= corner
        near_bottom = y >= h - corner
        if near_top and near_left:
            return 13
        if near_top and near_right:
            return 14
        if near_bottom and near_left:
            return 16
        if near_bottom and near_right:
            return 17

        if x <= edge:
            return 10
        if x >= w - edge:
            return 11
        if y <= edge:
            return 12
        if y >= h - edge:
            return 15
        return 0

    def nativeEvent(self, event_type: Any, message: Any) -> tuple[bool, int]:  # noqa: N802
        if sys.platform == "win32" and not self.isMaximized():
            try:
                msg = ctypes.wintypes.MSG.from_address(int(message))
                if msg.message == 0x0084:
                    gx = ctypes.c_short(msg.lParam & 0xFFFF).value
                    gy = ctypes.c_short((msg.lParam >> 16) & 0xFFFF).value
                    local = self.mapFromGlobal(QPoint(gx, gy))
                    if self._controls.isVisible() and self._controls.frameGeometry().contains(QPoint(gx, gy)):
                        return False, 0
                    ht = self._hit_test_border(local)
                    if ht != 0:
                        return True, ht
            except Exception:
                pass
        return super().nativeEvent(event_type, message)

    def showEvent(self, event: Any) -> None:  # noqa: N802
        super().showEvent(event)
        self._hover_timer.start()

    def hideEvent(self, event: Any) -> None:  # noqa: N802
        self._hover_timer.stop()
        self._controls.hide()
        super().hideEvent(event)

    def moveEvent(self, event: Any) -> None:  # noqa: N802
        super().moveEvent(event)
        if self._controls.isVisible():
            self._position_controls()

    def resizeEvent(self, event: Any) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._controls.isVisible():
            self._position_controls()

    def closeEvent(self, event: Any) -> None:  # noqa: N802
        self._hover_timer.stop()
        self._controls.hide()
        self.closed.emit()
        event.accept()


class ChannelTableModel(QAbstractTableModel):
    """Lightweight table model capable of displaying 20,000+ M3U channels smoothly."""

    def __init__(
        self,
        headers: tuple[str, str, str] = ("#", "Grupo", "Canal"),
        all_groups_label: str = "Todos los grupos",
    ) -> None:
        super().__init__()
        self._headers = headers
        self._all_groups_label = all_groups_label
        self._all_channels: list[M3UChannel] = []
        self._filtered: list[M3UChannel] = []

    def set_channels(self, channels: list[M3UChannel]) -> None:
        self.beginResetModel()
        self._all_channels = channels
        self._filtered = list(channels)
        self.endResetModel()

    def apply_filter(self, group_filter: str, text_filter: str) -> int:
        self.beginResetModel()
        query = text_filter.strip().lower()
        want_group = group_filter if group_filter and group_filter != self._all_groups_label else ""
        if not want_group and not query:
            self._filtered = list(self._all_channels)
        else:
            self._filtered = [
                ch
                for ch in self._all_channels
                if (not want_group or ch.group == want_group)
                and (not query or query in ch.name.lower() or query in ch.group.lower())
            ]
        self.endResetModel()
        return len(self._filtered)

    def channel_at(self, row: int) -> Optional[M3UChannel]:
        if 0 <= row < len(self._filtered):
            return self._filtered[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else len(self._filtered)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        return 0 if parent.isValid() else 3

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.DisplayRole) -> Any:  # noqa: N802
        if role == Qt.DisplayRole and orientation == Qt.Horizontal:
            return self._headers[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.DisplayRole) -> Any:
        if not index.isValid() or role != Qt.DisplayRole:
            return None
        ch = self._filtered[index.row()]
        col = index.column()
        if col == 0:
            return str(ch.index)
        if col == 1:
            return ch.group
        return ch.name
