"""The camera views' LUT bar, quiet and steady: a smoothed grey histogram,
the chosen range lit, its two edges as numbers; no axis, no gradient strip.
And Auto's deadband, so percentile jitter shakes neither contrast nor bar."""
from __future__ import annotations

from collections import deque

import numpy as np
import pyqtgraph as pg
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont

LUT_H = 40              # a horizontal bar's height, px
LUT_W = 64              # an upright one's width (no axis or gradient)
_SMOOTH = 40            # the histogram is averaged over 1/N of its bins
LUT_MEMORY = 8          # refreshes (~6 s) whose spans the bar keeps in view
_DEADBAND = 0.04        # Auto ignores edge moves under this share of the range

_TIP = ("Pixel brightness. Drag the yellow edges to set black and white "
        "(Auto sets them for you). Scroll to zoom, drag to pan; double-click "
        "to fit again. Right-click: colour map.")


def settled_levels(old, new) -> tuple[float, float]:
    """Auto's new (lo, hi), or the old pair while both edges moved less than
    the deadband."""
    lo, hi = float(new[0]), float(new[1])
    if old is not None:
        band = _DEADBAND * max(old[1] - old[0], 1e-9)
        if abs(lo - old[0]) < band and abs(hi - old[1]) < band:
            return old
    return lo, hi


def _level_text(v: float) -> str:
    return f"{v:.0f}" if abs(v) >= 100 else f"{v:.3g}"


class QuietLut:
    """Restyles `hist` in place and keeps its view steady; `hist.quiet` is
    this. Either orientation: upright, pyqtgraph turns the curve 90°, so
    levels run up y and counts along -x. The view moves only when the curve
    or an edge outgrows it, or it is far too big; a hand zoom is the
    operator's until a double-click."""

    def __init__(self, hist: pg.HistogramLUTWidget) -> None:
        self.item = item = hist.item
        self.upright = item.orientation == "vertical"
        self.zoomed = False
        self._curve: tuple | None = None        # last (x, y), eased into
        self._top = 0.0                         # the count axis' top it set
        self._recent: deque = deque(maxlen=LUT_MEMORY)   # spans the view holds
        self._restyle()
        self.labels = self._make_labels()

        self._base_changed = item.imageChanged
        item.imageChanged = self.refresh        # what `_paint`'s refresh calls
        item.vb.disableAutoRange()              # only this moves the view
        item.vb.setMenuEnabled(False)
        self._vb_click = item.vb.mouseClickEvent
        item.vb.mouseClickEvent = self._click
        item.vb.mouseDoubleClickEvent = self._double_click
        item.vb.sigRangeChangedManually.connect(self._hand_zoom)
        item.vb.sigRangeChanged.connect(self._place)
        item.region.sigRegionChanged.connect(self._place)
        item.region.sigRegionChangeFinished.connect(self.fit_levels)
        hist.setToolTip(_TIP)
        hist.quiet = self

    # ── look ──
    def _restyle(self) -> None:
        item = self.item
        for part in (item.axis, item.gradient):
            item.layout.removeItem(part)
            part.hide()
        item.paint = lambda *_a: None   # it only drew the edges' leads to the gradient
        item.plot.setPen((205, 208, 218, 150))
        item.plot.setBrush((190, 194, 206, 60))
        item.region.setBrush((255, 255, 255, 26))
        item.region.setHoverBrush((255, 255, 255, 44))
        for ln in item.region.lines:
            ln.setPen(pg.mkPen("#e8c547", width=2))
            ln.setHoverPen(pg.mkPen("#ffe07a", width=3))

    def _make_labels(self) -> tuple:
        """Inside the range, off the curve: its top corners, or upright its
        left side (lo over its line, hi under its own)."""
        anchors = ((0, 1), (0, 0)) if self.upright else ((0, 0), (1, 0))
        font = QFont()
        font.setPointSize(8)
        labels = tuple(pg.TextItem(anchor=a) for a in anchors)
        for t in labels:
            t.setColor("#e2e5ec")
            t.setFont(font)
            self.item.vb.addItem(t, ignoreBounds=True)
        return labels

    def _place(self, *_a) -> None:
        (x0, _), (_, y1) = self.item.vb.viewRange()
        far = x0 if self.upright else y1
        for t, v in zip(self.labels, self.item.region.getRegion()):
            t.setText(_level_text(v))
            t.setPos(*((far, v) if self.upright else (v, far)))

    # ── the curve and the view ──
    def refresh(self, autoLevel: bool = False, autoRange: bool = False) -> None:
        self._base_changed(autoLevel=autoLevel, autoRange=autoRange)
        x, y = self.item.plot.getData()
        if y is not None and len(y) > 3:
            k = max(3, len(y) // _SMOOTH)
            y = np.convolve(y, np.ones(k) / k, mode="same")
            if self._curve is not None:     # half the last curve: eases, not flickers
                px, py = self._curve
                y = 0.5 * y + 0.5 * np.interp(x, px, py, left=0, right=0)
            self._curve = (x, y)
            self.item.plot.setData(x, y)
            peak = float(y.max())
            self._fit_counts(peak)
            # The curve's bulk, not its extremes: outlier pixels move those.
            body = x[y > 0.01 * peak] if peak > 0 else x
            self._recent.append((float(body[0]), float(body[-1])))
            self.fit_levels()
        self._place()

    def _fit_counts(self, peak: float) -> None:
        if peak > 0 and not 0.3 * self._top < peak < 0.85 * self._top:
            self._top = peak * 1.7          # headroom over the curve for the numbers
            vb = self.item.vb
            if self.upright:
                vb.setXRange(-self._top, 0, padding=0)
            else:
                vb.setYRange(0, self._top, padding=0)

    def fit_levels(self, *_a) -> None:
        """Hold what the last few refreshes spanned, and both edges: content
        that comes and goes doesn't make the bar breathe."""
        if not self._recent or self.zoomed:
            return
        lo, hi = self.item.region.getRegion()
        need = (min(lo, *(n[0] for n in self._recent)),
                max(hi, *(n[1] for n in self._recent)))
        vb = self.item.vb
        v0, v1 = vb.viewRange()[1 if self.upright else 0]
        if need[0] < v0 or need[1] > v1 or need[1] - need[0] < 0.7 * (v1 - v0):
            (vb.setYRange if self.upright else vb.setXRange)(*need, padding=0.08)

    # ── mouse ──
    def _click(self, ev) -> None:
        if ev.button() == Qt.MouseButton.RightButton:
            ev.accept()
            self.item.gradient.showMenu(ev)     # the colour maps, gradient or not
            return
        self._vb_click(ev)

    def _hand_zoom(self, *_a) -> None:
        self.zoomed = True

    def _double_click(self, ev) -> None:
        ev.accept()
        self.zoomed = False
        self.fit_levels()
