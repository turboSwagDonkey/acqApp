"""
Stage travel pictures: `StageMap` for X/Y (the hard travel, the soft limits
inside it, the origin, the current position and this session's saved FOVs)
and `ZGauge` for Z beside it (path 2's focal plane too, with the ETL). Z gets
a gauge, not a third map axis, so it reads as depth. Nothing here commands
motion: dragging the position dot only emits the target, and the panel
decides whether and how fast to move.
"""
from __future__ import annotations

import math

from PyQt6.QtCore import QPoint, QPointF, QRectF, Qt, pyqtSignal
from PyQt6.QtGui import QBrush, QColor, QFont, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import QApplication, QSizePolicy, QWidget

from acqApp import style

from .cam_axes import view_dir
from .settings import _BAD, _C_CUR, _C_FOV, _C_ORIGIN, _C_SOFT, WINDOW_DIAMETER_UM

_TRAVEL_EDGE = QColor("#8a8a8a")
_TEXT       = _TRAVEL_EDGE.darker(160)
_SOFT_EDGE   = QColor(_C_SOFT)
_CURRENT     = QColor(_C_CUR)
_ORIGIN      = QColor(_C_ORIGIN)
_STALE       = QColor(_BAD)
_FOV         = QColor(_C_FOV)

_LEFT_VCENTER = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)


class _TravelWidget(QWidget):
    """Shared drawing helpers."""

    def clear_position(self) -> None:
        self._pos = None
        self.update()

    def _small(self) -> QFont:
        f = QFont(self.font())
        f.setPointSizeF(max(6.5, f.pointSizeF() - 2.0))
        return f

    def _center_text(self, p: QPainter, text: str) -> None:
        p.setPen(QPen(_TRAVEL_EDGE))
        p.drawText(self.rect(), int(Qt.AlignmentFlag.AlignCenter), text)


class _MapXf:
    """Stage µm <-> widget px: a linear orientation (see
    `StageMap._orientation`), scaled so the travel fits `box` less `PAD_PX`."""

    PAD_PX = 6.0        # room for a marker on the travel edge (the dot is r=5)

    def __init__(self, m: tuple[float, float, float, float], xt, yt, box: QRectF):
        self._m, self._xt, self._yt = m, xt, yt
        a, b, c, d = m
        det = a * d - b * c
        self._inv = (d / det, -b / det, -c / det, a / det)
        pts = [self._screen(x, y) for x in xt for y in yt]
        sx = [q[0] for q in pts]
        sy = [q[1] for q in pts]
        w, h = max(sx) - min(sx), max(sy) - min(sy)
        pad = 2 * self.PAD_PX
        self._k = min(max(1.0, box.width() - pad) / w,
                      max(1.0, box.height() - pad) / h)
        self._s0 = ((max(sx) + min(sx)) / 2.0, (max(sy) + min(sy)) / 2.0)
        self._c = box.center()

    def _screen(self, x: float, y: float) -> tuple[float, float]:
        a, b, c, d = self._m
        return a * x + b * y, c * x + d * y

    def to_px(self, x_um: float, y_um: float) -> QPointF:
        """Clamped into the travel, so a marker past it sits on its edge."""
        x = min(max(x_um, self._xt[0]), self._xt[1])
        y = min(max(y_um, self._yt[0]), self._yt[1])
        sx, sy = self._screen(x, y)
        return QPointF(self._c.x() + (sx - self._s0[0]) * self._k,
                       self._c.y() + (sy - self._s0[1]) * self._k)

    def to_um(self, pt: QPointF) -> tuple[float, float]:
        """Inverse of `to_px` (unclamped)."""
        sx = (pt.x() - self._c.x()) / self._k + self._s0[0]
        sy = (pt.y() - self._c.y()) / self._k + self._s0[1]
        a, b, c, d = self._inv
        return a * sx + b * sy, c * sx + d * sy

    def poly(self, xlim, ylim) -> QPolygonF:
        (x0, x1), (y0, y1) = xlim, ylim
        return QPolygonF([self.to_px(x0, y0), self.to_px(x1, y0),
                          self.to_px(x1, y1), self.to_px(x0, y1)])


class StageMap(_TravelWidget):
    """Travel map. Feed it `set_axes()` once and `set_position()` per poll;
    `set_fovs()` when the saved FOVs change. While `set_draggable(True)`,
    dragging the position dot emits `drag_moved(x_um, y_um)` (inside the soft
    limits); the owner shows its chase via `set_target()` and ends a drag
    early with `cancel_drag()`. Right-clicking a saved FOV's square emits
    `fov_menu_requested(index into set_fovs' list, global pos)`."""

    drag_moved = pyqtSignal(float, float)
    fov_menu_requested = pyqtSignal(int, QPoint)

    _MARGIN_LEFT   = 1
    _MARGIN_RIGHT  = 1
    _MARGIN_TOP    = 1
    _MARGIN_BOTTOM = 1
    _GRAB_PX       = 12     # how close to the dot a press must land

    _LEGEND = (f'<span style="color:{_C_CUR}">●</span> position &nbsp; '
               f'<span style="color:{_C_ORIGIN}">✚</span> 0,0 &nbsp; '
               f'<span style="color:{_C_ORIGIN}">◌</span> window &nbsp; '
               f'<span style="color:{_C_SOFT}">▭</span> limits &nbsp; '
               f'<span style="color:{_C_FOV}">□</span> saved FOV '
               "(right-click: its snapshot + ROIs)<br>")
    _TIP = _LEGEND + (
        "Drag the blue dot to move the stage (speed-capped; Esc stops). With "
        "measured camera axes the map is turned to match the camera.")
    _TIP_NO_DRAG = _LEGEND + (
        "Dragging needs a connected stage with a valid frame.")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._x = None
        self._y = None
        self._pos: tuple[float, float] | None = None
        self._invert_y = True
        self._cam_axes = None
        self._fovs: list[tuple[str, float, float]] = []
        self._active_fov = ""
        self._target: tuple[float, float] | None = None
        self._draggable = False
        self._dragging = False
        self._held_view = None          # `_view()` frozen while dragging
        self._grab_offset = QPointF()   # press point minus the grabbed dot's
        self._press_pt: QPointF | None = None   # until the drag distance is passed

        self.setMinimumSize(200, 200)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setMouseTracking(True)     # the open-hand cursor over the dot
        self.setToolTip(self._TIP_NO_DRAG)

    # ── inputs ──────────────────────────────────────────────────────────────
    def set_axes(self, x_axis, y_axis, invert_y: bool = True) -> None:
        self._x, self._y, self._invert_y = x_axis, y_axis, invert_y
        self.update()

    def set_position(self, x_um: float, y_um: float) -> None:
        self._pos = (x_um, y_um)
        self.update()

    def set_cam_axes(self, axes) -> None:
        """Measured `cam_axes.CamAxes` (or None): the map turns to match the
        camera, so a drag to the right moves the view right."""
        self._cam_axes = axes
        self.update()

    def set_fovs(self, fovs: list[tuple[str, float, float]],
                 active: str = "") -> None:
        """(name, x_um, y_um) per FOV; `active` is drawn filled."""
        self._fovs, self._active_fov = list(fovs), active
        self.update()

    def set_target(self, xy: tuple[float, float] | None) -> None:
        self._target = xy
        self.update()

    def set_draggable(self, on: bool) -> None:
        self._draggable = on
        if not on:
            self.cancel_drag()
        self.setToolTip(self._TIP if on else self._TIP_NO_DRAG)

    def cancel_drag(self) -> None:
        """Ignore the rest of the current drag (until the next press)."""
        self._dragging = False
        self._held_view = None
        self.unsetCursor()

    @property
    def dragging(self) -> bool:
        return self._dragging

    # ── mouse (drag the position) ───────────────────────────────────────────
    def _grabbed_px(self, pt: QPointF) -> QPointF | None:
        """The dot (position, else chase target) within grab range of `pt`."""
        xf = self._frame()
        if xf is None or self._pos is None:
            return None
        grabbable = [self._pos] + ([self._target] if self._target else [])
        for xy in grabbable:
            c = xf.to_px(*xy)
            if (c.x() - pt.x()) ** 2 + (c.y() - pt.y()) ** 2 <= self._GRAB_PX ** 2:
                return c
        return None

    def _near_dot(self, pt: QPointF) -> bool:
        return self._grabbed_px(pt) is not None

    def fov_at(self, pt: QPointF) -> int | None:
        """Index of the nearest FOV square within grab range of `pt`."""
        xf = self._frame()
        if xf is None:
            return None
        best, best_d2 = None, self._GRAB_PX ** 2
        for i, (_name, x_um, y_um) in enumerate(self._fovs):
            c = xf.to_px(x_um, y_um)
            d2 = (c.x() - pt.x()) ** 2 + (c.y() - pt.y()) ** 2
            if d2 <= best_d2:
                best, best_d2 = i, d2
        return best

    def contextMenuEvent(self, event) -> None:
        i = self.fov_at(QPointF(event.pos()))
        if i is None:
            super().contextMenuEvent(event)
            return
        self.fov_menu_requested.emit(i, event.globalPos())
        event.accept()

    def _emit_drag(self, pt: QPointF) -> None:
        xf = self._frame()
        if xf is None:
            return
        x_um, y_um = xf.to_um(pt)
        (x0, x1), (y0, y1) = self._x.soft_limits_um(), self._y.soft_limits_um()
        self.drag_moved.emit(min(max(x_um, x0), x1), min(max(y_um, y0), y1))

    def mousePressEvent(self, event) -> None:
        grab = (self._grabbed_px(event.position()) if self._draggable
                and event.button() == Qt.MouseButton.LeftButton else None)
        if grab is not None:
            self._held_view = self._view()
            self._dragging = True
            # Relative to the dot: a press beside it must not move the stage.
            self._grab_offset = event.position() - grab
            self._press_pt = event.position()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and not event.buttons() & Qt.MouseButton.LeftButton:
            # The release went elsewhere (a menu/dialog took the mouse): with
            # tracking on, hovering would otherwise keep driving the stage.
            self.cancel_drag()
            self.update()
        elif self._dragging:
            pt = event.position()
            if self._press_pt is not None:      # a click's jitter is no drag
                if ((pt - self._press_pt).manhattanLength()
                        < QApplication.startDragDistance()):
                    return
                self._press_pt = None
            self._emit_drag(pt - self._grab_offset)
        elif self._draggable:
            if self._near_dot(event.position()):
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.unsetCursor()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._dragging and event.button() == Qt.MouseButton.LeftButton:
            self._dragging = False
            self._held_view = None
            self.update()
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    # ── geometry ────────────────────────────────────────────────────────────
    def _orientation(self) -> tuple[float, float, float, float]:
        """Stage (dx, dy) -> screen (right, down), as (a, b, c, d):
        right = a·dx + b·dy, down = c·dx + d·dy. Measured camera axes, at
        unit scale, so the dot moves like the view; else +Y up (or down)."""
        if self._cam_axes is not None:
            ax, ay, bx, by = view_dir(self._cam_axes)
            s = (math.hypot(ax, ay) + math.hypot(bx, by)) / 2.0 or 1.0
            return ax / s, bx / s, ay / s, by / s
        return (1.0, 0.0, 0.0, -1.0) if self._invert_y else (1.0, 0.0, 0.0, 1.0)

    def _view(self) -> tuple[tuple[float, float], tuple[float, float]]:
        """(x, y) µm ranges shown: the window's range around home, or the
        travel with no home or the stage beyond it. Held through a drag, or
        the map would rescale under the pointer."""
        if self._held_view is not None:
            return self._held_view
        wx, wy = self._x.window_limits_um(), self._y.window_limits_um()
        pos = self._pos
        if wx is None or wy is None or (pos is not None and not (
                wx[0] <= pos[0] <= wx[1] and wy[0] <= pos[1] <= wy[1])):
            return self._x.travel_limits_um(), self._y.travel_limits_um()
        return wx, wy

    def _frame(self) -> _MapXf | None:
        """The µm <-> px map for this size, or None with nothing to draw."""
        if self._x is None or self._y is None:
            return None
        xt, yt = self._view()
        if xt[1] <= xt[0] or yt[1] <= yt[0]:
            return None
        return _MapXf(self._orientation(), xt, yt, self._box())

    def _box(self) -> QRectF:
        """The largest square that fits inside the margins, centred."""
        avail_w = max(1.0, self.width() - self._MARGIN_LEFT - self._MARGIN_RIGHT)
        avail_h = max(1.0, self.height() - self._MARGIN_TOP - self._MARGIN_BOTTOM)
        side = min(avail_w, avail_h)
        return QRectF(self._MARGIN_LEFT + (avail_w - side) / 2.0,
                      self._MARGIN_TOP + (avail_h - side) / 2.0, side, side)

    # ── painting ────────────────────────────────────────────────────────────
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._x is None or self._y is None:
            self._center_text(p, "No stage configured")
            return
        xf = self._frame()
        if xf is None:
            self._center_text(p, "No travel limits — calibrate")
            return
        xt, yt = self._view()

        # Clamped to the view: zoomed to the window, the travel fills it.
        travel_poly = xf.poly(self._x.travel_limits_um(), self._y.travel_limits_um())
        travel = travel_poly.boundingRect()
        p.setPen(QPen(_TRAVEL_EDGE, 1.5))
        p.setBrush(QBrush(QColor(style.plot_bg())))
        p.drawPolygon(travel_poly)

        p.setPen(QPen(_SOFT_EDGE, 1.0, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(xf.poly(self._x.soft_limits_um(), self._y.soft_limits_um()))

        if self._x.window_limits_um() is not None:
            self._draw_window(p, xf)

        small = self._small()
        self._draw_fovs(p, xf, travel)

        if self._pos is not None:
            px, py = self._pos
            c = xf.to_px(px, py)
            p.setPen(QPen(_CURRENT.lighter(130), 0.8, Qt.PenStyle.DotLine))
            p.drawLine(xf.to_px(xt[0], py), xf.to_px(xt[1], py))
            p.drawLine(xf.to_px(px, yt[0]), xf.to_px(px, yt[1]))
            if self._target is not None:
                t = xf.to_px(*self._target)
                p.setPen(QPen(_CURRENT, 1.2, Qt.PenStyle.DashLine))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawLine(c, t)
                p.drawEllipse(t, 6, 6)
            p.setPen(QPen(_CURRENT.darker(130), 1.2))
            p.setBrush(QBrush(_CURRENT))
            p.drawEllipse(c, 5, 5)

        if self._x.origin_set and self._y.origin_set:
            self._cross(p, xf.to_px(0.0, 0.0), _ORIGIN, 9)
        else:
            p.setPen(QPen(_STALE))
            p.setFont(small)
            p.drawText(travel.adjusted(4, 4, -4, -4),
                       int(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter),
                       "0,0 not set")

    # ── drawing helpers ─────────────────────────────────────────────────────
    def _draw_window(self, p: QPainter, xf: _MapXf) -> None:
        """The imaging window around 0,0, dashed. Traced through the map, so
        a camera-turned map stays exact."""
        r = WINDOW_DIAMETER_UM / 2.0
        pts = [xf.to_px(r * math.cos(t), r * math.sin(t))
               for t in (2.0 * math.pi * i / 96 for i in range(96))]
        p.setPen(QPen(_ORIGIN, 1.5, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(QPolygonF(pts))

    def _draw_fovs(self, p: QPainter, xf: _MapXf, travel: QRectF) -> None:
        """A square per saved FOV, its name beside it (flipped left near the
        right edge); the active one filled. Labels a point above the widget's
        own font: they are read from across the rig."""
        font = QFont(self.font())
        font.setPointSizeF(font.pointSizeF() + 1.0)
        p.setFont(font)
        fm = p.fontMetrics()
        h = fm.height()
        for name, x_um, y_um in self._fovs:
            c = xf.to_px(x_um, y_um)
            active = name == self._active_fov
            self._square(p, c, _FOV, 6, filled=active)
            w = fm.horizontalAdvance(name)
            left = c.x() + 10 if c.x() + 10 + w <= travel.right() else c.x() - 10 - w
            f = QFont(font)
            f.setBold(active)
            p.setFont(f)
            p.setPen(QPen(_FOV.lighter(140)))
            p.drawText(QRectF(left, c.y() - h / 2, w + 6, h), _LEFT_VCENTER, name)
            p.setFont(font)

    def _square(self, p: QPainter, c: QPointF, color: QColor, r: int,
                filled: bool = False) -> None:
        p.setPen(QPen(color, 1.5))
        p.setBrush(QBrush(color) if filled else Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r))

    def _cross(self, p: QPainter, c: QPointF, color: QColor, r: int) -> None:
        p.setPen(QPen(color, 1.8))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(c.x() - r, c.y()), QPointF(c.x() + r, c.y()))
        p.drawLine(QPointF(c.x(), c.y() - r), QPointF(c.x(), c.y() + r))


class ZGauge(_TravelWidget):
    """Z (focus) within its travel, as a vertical bar: soft limits with their
    µm, the origin tick, the position. `set_axis()` once, `set_position()`
    per poll. With the ETL loaded, `set_offset()` adds path 2's focal plane
    (Z + offset) in the ETL's colour; its label is the offset, stacked off
    the position's when the two would overlap (µm offsets on mm of travel).
    """

    _MARGIN_TOP    = 20        # room for the top soft-limit number
    _MARGIN_BOTTOM = 20        # room for the bottom soft-limit number
    _BAR_WIDTH     = 22
    _SIDE_TICK     = 14        # origin tick length, past the bar edge
    _LABEL_W       = 66        # room for "-12650 µm" / "P2 +150.0" beside the bar
    _LABEL_H       = 14
    _RADIUS        = 4.0
    BAR_CENTER_X   = _SIDE_TICK + _BAR_WIDTH / 2   # for a caption under the bar

    _TIP = ("Z (focus) within its travel: dashed = soft limits, green tick = "
            "0, blue = position. Display only: clicking doesn't move the stage.")
    _TIP_P2 = _TIP + ("\nOrange = path 2's focal plane (Z + the ETL offset), "
                      "labelled with the offset.")

    def __init__(self, parent=None):
        super().__init__(parent)
        self._ax = None
        self._pos: float | None = None
        self._offset = None             # acq.devices.FocusOffset, or None
        self.setMinimumSize(self._SIDE_TICK + self._BAR_WIDTH + self._LABEL_W + 8,
                            160)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.setToolTip(self._TIP)

    # ── inputs ──────────────────────────────────────────────────────────────
    def set_axis(self, z_axis) -> None:
        self._ax = z_axis
        self.update()

    def set_position(self, z_um: float) -> None:
        self._pos = z_um
        self.update()

    def set_offset(self, offset) -> None:
        """A `FocusOffset`, or None (no ETL: no overlay)."""
        if offset == self._offset:
            return
        self._offset = offset
        self.setToolTip(self._TIP if offset is None else self._TIP_P2)
        self.update()

    @property
    def path2_um(self) -> float | None:
        """Where path 2 focuses on Z, or None (no ETL, no calibration, no
        position)."""
        off = self._offset
        if off is None or off.um is None or self._pos is None:
            return None
        return self._pos + off.um

    # ── geometry ────────────────────────────────────────────────────────────
    def _bar(self) -> QRectF:
        h = max(1.0, self.height() - self._MARGIN_TOP - self._MARGIN_BOTTOM)
        return QRectF(self._SIDE_TICK, self._MARGIN_TOP, self._BAR_WIDTH, h)

    @staticmethod
    def _y_for(z_um: float, lim: tuple[float, float], bar: QRectF) -> float:
        """Screen y for a value in `lim`, clamped to the bar; bigger is up."""
        lo, hi = lim
        f = (z_um - lo) / (hi - lo) if hi > lo else 0.5
        return bar.bottom() - min(max(f, 0.0), 1.0) * bar.height()

    def _label(self, p: QPainter, bar: QRectF, y: float, text: str) -> None:
        p.drawText(QRectF(bar.right() + 6, y - self._LABEL_H / 2, self._LABEL_W,
                          self._LABEL_H), _LEFT_VCENTER, text)

    # ── painting ────────────────────────────────────────────────────────────
    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self._ax is None:
            self._center_text(p, "No Z axis")
            return
        zt = self._ax.travel_limits_um()
        if zt[1] <= zt[0]:
            self._center_text(p, "No Z travel\nlimits")
            return

        bar = self._bar()
        p.setPen(QPen(_TRAVEL_EDGE, 1.5))
        p.setBrush(QBrush(QColor(style.plot_bg())))
        p.drawRoundedRect(bar, self._RADIUS, self._RADIUS)

        lo, hi = self._ax.soft_limits_um()
        top, bot = self._y_for(hi, zt, bar), self._y_for(lo, zt, bar)
        p.setPen(QPen(_SOFT_EDGE, 1.0, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(bar.left(), top, bar.width(), bot - top),
                          self._RADIUS, self._RADIUS)

        p.setFont(self._small())
        p.setPen(QPen(_TEXT.lighter(220)))
        # As wide as the tick margins allow, so "-12650" isn't clipped.
        lw = bar.width() + 2 * self._SIDE_TICK
        p.drawText(QRectF(bar.left() - self._SIDE_TICK, top - 17, lw, 16),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignBottom),
                   f"{hi:.0f}")
        p.drawText(QRectF(bar.left() - self._SIDE_TICK, bot + 1, lw, 16),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop),
                   f"{lo:.0f}")

        if self._ax.origin_set:
            y0 = self._y_for(0.0, zt, bar)
            p.setPen(QPen(_ORIGIN, 1.8))
            p.drawLine(QPointF(bar.left(), y0),
                       QPointF(bar.left() - self._SIDE_TICK + 4, y0))
        else:
            p.setPen(QPen(_STALE))
            p.drawText(bar.adjusted(-8, 4, 8, 0),
                       int(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter),
                       "0 not\nset")

        y = None
        if self._pos is not None:
            y = self._y_for(self._pos, zt, bar)
            p.setPen(QPen(_CURRENT.lighter(130), 0.8, Qt.PenStyle.DotLine))
            p.drawLine(QPointF(bar.left(), y), QPointF(bar.right(), y))
            p.setPen(QPen(_CURRENT.darker(130), 1.2))
            p.setBrush(QBrush(_CURRENT))
            p.drawEllipse(QPointF(bar.center().x(), y), 5, 5)
            p.setPen(QPen(_TEXT.lighter(220)))
            self._label(p, bar, y, f"{self._pos:.0f} µm")
        self._draw_path2(p, bar, zt, y)

    def _draw_path2(self, p: QPainter, bar: QRectF, zt, y_pos: float | None) -> None:
        off = self._offset
        if off is None:
            return
        color = QColor(style.HEX["etl"])
        p.setPen(QPen(color))
        if off.um is None:
            self._label(p, bar, bar.bottom() - self._LABEL_H,
                        "P2: calibrate")
            return
        text = f"P2 {off.um:+.1f}"
        z2 = self.path2_um
        if z2 is None:                  # no position: the offset alone
            self._label(p, bar, bar.bottom() - self._LABEL_H, text)
            return
        y2 = self._y_for(z2, zt, bar)
        p.setPen(QPen(color, 1.6))
        p.drawLine(QPointF(bar.left() + 3, y2), QPointF(bar.right() - 3, y2))
        d = 5.0                         # a diamond on the bar's right edge
        p.setBrush(QBrush(color))
        p.drawPolygon(QPolygonF([QPointF(bar.right(), y2 - d),
                                 QPointF(bar.right() + d, y2),
                                 QPointF(bar.right(), y2 + d),
                                 QPointF(bar.right() - d, y2)]))
        ly = y2
        if y_pos is not None and abs(y2 - y_pos) < self._LABEL_H:
            # Up for a + offset (bigger Z is up), down for −, so it reads right.
            ly = y_pos - self._LABEL_H if off.um >= 0 else y_pos + self._LABEL_H
        self._label(p, bar, ly, text)
