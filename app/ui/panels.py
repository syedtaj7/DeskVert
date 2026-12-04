"""Two small windows, in the website's tactile look (paper, ink edges, hard shadows):

- Notice: a message card near the cursor ("Can't convert this file", "Nothing
  selected"...). Closes with OK, Esc, a click elsewhere, or after a few seconds.
- ProgressPanel: a card at the bottom-right of the screen showing what's being
  converted and how far it really is (a chunky meter fed by the converters
  themselves, one square per file, the time left), Cancel, and then the
  result: what was saved, the size before and after, and Open / Copy / Show in
  folder / Undo (or what went wrong).

Neither takes keyboard focus away from what you're doing unless needed.
"""

from __future__ import annotations

import math
import os
import random
import time
from pathlib import Path

from PySide6.QtCore import (QEasingCurve, QMimeData, QParallelAnimationGroup, QPoint, QPointF, QPropertyAnimation,
                            QRectF, QSize, Qt, QTimer, QUrl, QVariantAnimation, Signal)
from PySide6.QtGui import QColor, QCursor, QFont, QFontMetrics, QGuiApplication, QImage, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QFrame, QHBoxLayout, QLabel, QPushButton, QToolTip, QVBoxLayout, QWidget

from . import theme
from .fx import heading, mono, motion_ok, paint_hard, paint_stripes, with_alpha

_FLAGS = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint


def _font(px: float, weight=QFont.Weight.Normal) -> QFont:
    f = QFont(theme.FONT)
    f.setPixelSize(int(px))
    f.setWeight(weight)
    return f


def _kind_fill(kind: str) -> QColor:
    """The block color behind a status: the accent for done, the sun for "look at this", paper otherwise."""
    return {"success": theme.FILL, "warning": theme.SUN}.get(kind, theme.SURFACE2)


def _paint_mark(p: QPainter, kind: str, c: QPointF, s: float, draw: float = 1.0, color: QColor | None = None):
    """The status marks, square-capped ink strokes: ✓ ✕ ! i, drawn in up to ``draw`` (0..1)."""
    pen = QPen(color or theme.ON_FILL, max(2.0, s * 0.16))
    pen.setCapStyle(Qt.PenCapStyle.SquareCap)
    pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    x, y = c.x(), c.y()
    if kind == "success":
        pts = [QPointF(x - s * 0.30, y + s * 0.02), QPointF(x - s * 0.08, y + s * 0.24), QPointF(x + s * 0.32, y - s * 0.22)]
        a = math.dist((pts[0].x(), pts[0].y()), (pts[1].x(), pts[1].y()))
        b = math.dist((pts[1].x(), pts[1].y()), (pts[2].x(), pts[2].y()))
        k = draw * (a + b)
        if k > 0:
            p.drawLine(pts[0], pts[0] + (pts[1] - pts[0]) * min(1.0, k / a))
        if k > a:
            p.drawLine(pts[1], pts[1] + (pts[2] - pts[1]) * ((k - a) / b))
    elif kind == "error":
        d = s * 0.24 * draw
        p.drawLine(QPointF(x - d, y - d), QPointF(x + d, y + d))
        p.drawLine(QPointF(x + d, y - d), QPointF(x - d, y + d))
    elif kind == "warning":
        p.drawLine(QPointF(x, y - s * 0.28), QPointF(x, y - s * 0.28 + s * 0.32 * draw))
        if draw > 0.9:
            p.drawPoint(QPointF(x, y + s * 0.26))
    else:  # info
        p.drawPoint(QPointF(x, y - s * 0.26))
        p.drawLine(QPointF(x, y - s * 0.06), QPointF(x, y - s * 0.06 + s * 0.32 * draw))


class StatusIcon(QWidget):
    """A small ink-edged tile with a mark: info / warning / error / success / busy."""

    def __init__(self, kind: str = "info", parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setFixedSize(QSize(30, 30))

    def set_kind(self, kind: str):
        self.kind = kind
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_hard(p, QRectF(0, 0, 27, 27), theme.RADIUS_CONTROL, _kind_fill(self.kind), 2)
        if self.kind == "busy":
            pen = QPen(theme.TEXT, 2.4)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            p.drawArc(QRectF(7.5, 7.5, 12, 12), 90 * 16, 270 * 16)
        else:
            ink = theme.ERROR if self.kind == "error" else (theme.ON_FILL if self.kind in ("success", "warning")
                                                            else theme.TEXT)
            _paint_mark(p, self.kind, QPointF(13.5, 13.5), 15, 1.0, ink)
        p.end()


class Bar(QWidget):
    """A plain progress bar (kept for older callers): ink edge, the accent block inside."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.value = 0.0
        self.color_override: QColor | None = None
        self.setFixedHeight(10)

    def set_value(self, v: float):
        self.value = max(0.0, min(1.0, v))
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(1, 1, self.width() - 2, self.height() - 2)
        p.setPen(QPen(theme.EDGE, 2))
        p.setBrush(theme.SURFACE2)
        p.drawRoundedRect(r, theme.RADIUS_TAG, theme.RADIUS_TAG)
        if self.value > 0:
            p.setBrush(self.color_override or theme.FILL)
            p.drawRoundedRect(QRectF(r.left(), r.top(), max(6.0, r.width() * self.value), r.height()),
                              theme.RADIUS_TAG, theme.RADIUS_TAG)
        p.end()


class _Card(QWidget):
    """Frameless translucent window with a tactile card inside: paper, a 2 px ink edge and a hard shadow.
    Pointing at it lifts it (the card moves up-left, its shadow grows), like the website's cards."""

    REST, LIFTED = 6.0, 9.0

    def __init__(self, width: int):
        super().__init__(None, _FLAGS)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._hov = 0.0
        outer = QVBoxLayout(self)
        self._set_lift(0.0)
        self.card = QFrame()
        self.card.setObjectName("card")
        self.card.setStyleSheet(theme.CARD_QSS)
        self.card.setFixedWidth(width)
        outer.addWidget(self.card)
        self._lift_anim = QVariantAnimation(self, duration=110, easingCurve=QEasingCurve.Type.OutCubic)
        self._lift_anim.valueChanged.connect(lambda v: self._set_lift(float(v)))

    def _set_lift(self, h: float):
        """h 0..1: the card moves 2 px up-left and its shadow grows from 6 to 9 px. The window keeps its size."""
        self._hov = h
        m = 2 * h
        self.layout().setContentsMargins(int(round(14 - m)), int(round(14 - m)), int(round(22 + m)),
                                         int(round(22 + m)))
        self.update()

    def _lift_to(self, h: float):
        if not motion_ok():
            self._set_lift(h)
            return
        self._lift_anim.stop()
        self._lift_anim.setStartValue(self._hov)
        self._lift_anim.setEndValue(h)
        self._lift_anim.start()

    def enterEvent(self, e):
        self._lift_to(1.0)
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._lift_to(0.0)
        super().leaveEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        lift = self.REST + (self.LIFTED - self.REST) * self._hov
        r = QRectF(self.card.geometry()).adjusted(1, 1, -1, -1).translated(lift, lift)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(theme.HARD)
        p.drawRoundedRect(r, theme.RADIUS_CARD, theme.RADIUS_CARD)
        p.end()

    def _fade_in(self):
        self.setWindowOpacity(0.0)
        self.show()
        a = QPropertyAnimation(self, b"windowOpacity", self)
        a.setDuration(140)
        a.setStartValue(0.0)
        a.setEndValue(1.0)
        a.setEasingCurve(QEasingCurve.Type.OutCubic)
        a.start()


def _clamp(w: QWidget, pos: QPoint) -> None:
    screen = QGuiApplication.screenAt(QCursor.pos()) or QGuiApplication.primaryScreen()
    area = screen.availableGeometry()
    x = min(max(pos.x(), area.left()), area.right() - w.width())
    y = min(max(pos.y(), area.top()), area.bottom() - w.height())
    w.move(x, y)


# ====================================================================== notice


class Notice(_Card):
    def __init__(self, title: str, message: str, kind: str = "warning", ms: int = 9000):
        super().__init__(350)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        row = QHBoxLayout(self.card)
        row.setContentsMargins(16, 14, 14, 14)
        row.setSpacing(12)
        icon = StatusIcon(kind)
        row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        col = QVBoxLayout()
        col.setSpacing(6)
        t = QLabel(title.upper())
        t.setFont(heading(15))
        t.setWordWrap(True)
        m = QLabel(message)
        m.setWordWrap(True)
        m.setStyleSheet(f"color: {theme.rgba(theme.DIM)}; font-size: 12px;")
        ok = QPushButton("OK")
        ok.setObjectName("primary")
        ok.setCursor(Qt.CursorShape.PointingHandCursor)
        ok.clicked.connect(self.close)
        btns = QHBoxLayout()
        btns.addStretch(1)
        btns.addWidget(ok)
        col.addWidget(t)
        col.addWidget(m)
        col.addSpacing(4)
        col.addLayout(btns)
        row.addLayout(col, 1)
        self.adjustSize()
        self._remaining = ms
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.close)
        self._outside = QTimer(self)
        self._outside.setInterval(80)
        self._outside.timeout.connect(self._check_outside)

    def show_near_cursor(self):
        _clamp(self, QCursor.pos() + QPoint(-30, 12))
        self._fade_in()
        self._timer.start(self._remaining)
        QTimer.singleShot(250, self._outside.start)  # ignore the click/keys that opened it

    def _check_outside(self):
        from ..winutil import mouse_button_down

        if mouse_button_down() and not self.frameGeometry().contains(QCursor.pos()):
            self.close()

    def enterEvent(self, e):
        self._timer.stop()  # keep it open while you read it
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._timer.start(3000)
        super().leaveEvent(e)

    def keyPressEvent(self, e):
        if e.key() in (Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.close()
        else:
            super().keyPressEvent(e)


# ====================================================================== progress panel


def _size_text(n: float) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f} MB"
    return f"{max(1, round(n / 1000))} KB"


def _total_size(paths) -> int:
    total = 0
    for p in paths or []:
        try:
            total += os.path.getsize(p)
        except OSError:
            pass
    return total


class _Anim(QWidget):
    """A small painted piece with its own clock, ticking only while it has something to animate."""

    FPS = 40

    def __init__(self, parent=None):
        super().__init__(parent)
        self._t0 = time.perf_counter()
        self._timer = QTimer(self)
        self._timer.setInterval(int(1000 / self.FPS))
        self._timer.timeout.connect(self._tick)

    @property
    def t(self) -> float:
        return time.perf_counter() - self._t0 if motion_ok() else 60.0

    def restart(self):
        self._t0 = time.perf_counter()
        if motion_ok():
            self._timer.start()
        else:
            self.update()

    def _tick(self):
        if not self.isVisible() or not self.animating():
            self._timer.stop()
        self.update()

    def animating(self) -> bool:
        return True

    def hideEvent(self, e):
        self._timer.stop()
        super().hideEvent(e)


def _ease(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return 1 - (1 - t) ** 3


def _back(t: float, s: float = 2.2) -> float:
    """Overshoots a little, then settles: the pop of a stamp."""
    t = max(0.0, min(1.0, t))
    return 1 + (s + 1) * (t - 1) ** 3 + s * (t - 1) ** 2


class StatusTag(_Anim):
    """The label at the top of the card: WORKING (a square turning a quarter at a time), DONE (the accent block,
    the check drawing itself in, with a pop), HEADS UP, FAILED, NOTE."""

    WORDS = {"busy": "WORKING", "success": "DONE", "warning": "HEADS UP", "error": "FAILED", "info": "NOTE"}

    def __init__(self, parent=None):
        super().__init__(parent)
        self.kind = "busy"
        self.setFixedHeight(28)
        self._fit()

    def _fit(self):
        w = QFontMetrics(mono(11)).horizontalAdvance(self.WORDS.get(self.kind, "NOTE"))
        self.setFixedWidth(w + 44)

    def set_kind(self, kind: str):
        self.kind = kind
        self._fit()
        self.restart()

    def animating(self) -> bool:
        return self.kind == "busy" or self.t < 0.8

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        t = self.t
        pop = 1.0 if self.kind == "busy" else _back(t / 0.32)
        r = QRectF(0, 0, self.width() - 3, self.height() - 3)
        p.translate(r.center())
        p.scale(0.86 + 0.14 * pop, 0.86 + 0.14 * pop)
        p.translate(-r.center())
        fill = _kind_fill(self.kind)
        paint_hard(p, r, theme.RADIUS_TAG, fill, 2)
        ink = theme.ON_FILL if self.kind in ("success", "warning") else (theme.ERROR if self.kind == "error"
                                                                         else theme.TEXT)
        c = QPointF(r.left() + 14, r.center().y())
        if self.kind == "busy":
            # a small square that turns a quarter, rests, turns again: busy, calmly
            q = t * 1.6
            turn = (math.floor(q) + _ease((q % 1) / 0.45)) * 90
            p.save()
            p.translate(c)
            p.rotate(turn)
            p.setPen(QPen(ink, 2))
            p.setBrush(theme.FILL)
            p.drawRect(QRectF(-4.5, -4.5, 9, 9))
            p.restore()
        else:
            _paint_mark(p, self.kind, c, 13, _ease((t - 0.1) / 0.35), ink)
        p.setFont(mono(11))
        p.setPen(ink)
        p.drawText(QRectF(r.left() + 26, r.top(), r.width() - 28, r.height()), Qt.AlignmentFlag.AlignVCenter,
                   self.WORDS.get(self.kind, "NOTE"))
        p.end()


# kept for anything that still asks for the older names
LiveIcon = StatusTag


class Meter(_Anim):
    """How far the conversion really is.

    A chunky bar with an ink edge: the accent block is the work that's done (fed by the converters themselves:
    pages drawn, files packed, sound converted), its stripes slide while it works. Files that are being worked
    on but can't say how far they are show as a striped band ahead of the block: honest about what isn't known.
    Under it, one square per file (done, working, waiting) and the time left. Point at it for the exact numbers.
    """

    BAR_H = 26

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFixedHeight(self.BAR_H + 26)
        self.reset()

    # ---------------------------------------------------------------- state
    def reset(self, total: int = 1):
        self.total = max(1, total)
        self.done_files = 0
        self.started = 0
        self.target = 0.0
        self.shown = 0.0
        self.done = False
        self.failed = False
        self._began = time.monotonic()
        self._eta: float | None = None
        self._done_at = 0.0
        self._hover = False
        self.restart()

    def set_value(self, v: float):
        self.target = max(self.target, min(0.995, max(0.0, v)))  # never back, never 100 % before it's saved
        self._estimate()
        if not self._timer.isActive():
            self.restart()

    def set_counts(self, done: int, total: int):
        self.total = max(1, total)
        self.done_files = max(self.done_files, done)
        self.started = max(self.started, done)
        self.set_value(max(self.target, done / self.total))

    def set_started(self, index: int, total: int):
        self.total = max(1, total)
        self.started = max(self.started, index)
        self.update()

    def finish(self, ok: bool = True):
        self.done = True
        self.failed = not ok
        self.done_files = self.total
        self.target = 1.0
        self.restart()
        self._done_at = 0.0  # the clock starts again: the sweep and the squares' pops start now

    def _estimate(self):
        """Time left from the average speed so far (steady, unlike the speed of the last moment)."""
        spent = time.monotonic() - self._began
        f = self.target
        if f < 0.04 or spent < 2.0:
            self._eta = None
            return
        left = spent * (1 - f) / f
        self._eta = left if self._eta is None else self._eta * 0.7 + left * 0.3

    def eta_text(self) -> str:
        if self.done:
            return "DONE" if not self.failed else "STOPPED"
        if self._eta is None:
            return "WORKING…"
        s = self._eta
        if s < 8:
            return "ALMOST THERE"
        if s < 60:
            return f"ABOUT {int(5 * round(s / 5))} S LEFT"
        return f"ABOUT {int(round(s / 60))} MIN LEFT"

    def animating(self) -> bool:
        if not self.done:
            return True
        return abs(self.shown - self.target) > 0.002 or self.t - self._done_at < 1.2

    # ---------------------------------------------------------------- pointing
    def _bar_rect(self) -> QRectF:
        return QRectF(1, 1, self.width() - 5, self.BAR_H)

    def enterEvent(self, e):
        self._hover = True
        self.update()
        super().enterEvent(e)

    def leaveEvent(self, e):
        self._hover = False
        QToolTip.hideText()
        self.update()
        super().leaveEvent(e)

    def mouseMoveEvent(self, e):
        n = self.total
        working = max(0, self.started - self.done_files)
        tip = f"{self.target * 100:.1f} % done" if not self.done else "All done"
        if n > 1:
            tip += f"\n{self.done_files} of {n} files finished" + (f", {working} in progress" if working else "")
        QToolTip.showText(e.globalPosition().toPoint() + QPoint(12, 14), tip, self)
        super().mouseMoveEvent(e)

    # ---------------------------------------------------------------- picture
    def paintEvent(self, _):
        k = 1.0 if not motion_ok() else 0.2
        self.shown += (self.target - self.shown) * k
        if abs(self.target - self.shown) < 0.001:
            self.shown = self.target
        t = self.t
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = self._bar_rect()
        lift = 3.0 if self._hover else 2.0
        face = r.translated(-1, -1) if self._hover else r
        paint_hard(p, face, theme.RADIUS_CONTROL, theme.SURFACE2, lift)
        inner = face.adjusted(2, 2, -2, -2)
        p.save()
        p.setClipRect(inner)
        # files in progress that can't say how far they are: a faint striped band ahead of the block
        ahead = min(1.0, self.started / self.total) if not self.done else 0.0
        if ahead > self.shown + 0.002:
            band = QRectF(inner.left() + inner.width() * self.shown, inner.top(),
                          inner.width() * (ahead - self.shown), inner.height())
            paint_stripes(p, band, with_alpha(theme.TEXT, 0.16), -t * 18, 9)
        w = inner.width() * self.shown
        fill_color = theme.ERROR if self.failed else theme.FILL
        if w > 0.5:
            block = QRectF(inner.left(), inner.top(), w, inner.height())
            p.fillRect(block, fill_color)
            if not self.done:
                paint_stripes(p, block, with_alpha(theme.ON_FILL, 0.09), t * 24, 12)
            p.setPen(QPen(theme.EDGE, 2))
            p.drawLine(QPointF(block.right(), inner.top()), QPointF(block.right(), inner.bottom()))
        if self.done and not self.failed:  # one bright sweep across when it's saved
            sweep = (t - self._done_at) / 0.7
            if 0 < sweep < 1:
                x = inner.left() + (inner.width() + 60) * _ease(sweep) - 40
                p.fillRect(QRectF(x, inner.top(), 26, inner.height()), with_alpha(theme.SUN, 0.85))
        p.restore()
        # the percentage, inside the bar: ink on the paper, ink on the block (clipped in two halves)
        pct = f"{self.shown * 100:.1f} %" if self._hover and not self.done else f"{round(self.shown * 100):d} %"
        p.setFont(mono(12.5))
        text_r = inner.adjusted(8, 0, -8, 0)
        split = inner.left() + w
        p.save()
        p.setClipRect(QRectF(split, face.top(), face.right() - split, face.height()))
        p.setPen(theme.TEXT)
        p.drawText(text_r, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, pct)
        p.restore()
        p.save()
        p.setClipRect(QRectF(face.left(), face.top(), split - face.left(), face.height()))
        p.setPen(QColor(255, 255, 255) if self.failed else theme.ON_FILL)
        p.drawText(text_r, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, pct)
        p.restore()
        # under the bar: a square per file, and the time left
        y = r.bottom() + 9
        x = 1.0
        if 1 < self.total <= 28:
            size, gap = 10.0, 4.0
            for i in range(self.total):
                sq = QRectF(x, y, size, size)
                if i < self.done_files or self.done:
                    fill, edge = (theme.ERROR if self.failed and i >= self.done_files else theme.FILL), theme.EDGE
                    since = t - self._done_at - i * 0.035 if self.done else 9
                    s = 1.0 + 0.35 * max(0.0, 1 - since / 0.25) if 0 <= since < 0.25 else 1.0
                elif i < self.started:
                    fill, edge = theme.SUN, theme.EDGE
                    s = 1.0 + 0.12 * math.sin(t * 6 + i)
                else:
                    fill, edge = theme.SURFACE, with_alpha(theme.TEXT, 0.35)
                    s = 1.0
                p.save()
                p.translate(sq.center())
                p.scale(s, s)
                p.translate(-sq.center())
                p.setPen(QPen(edge, 1.6))
                p.setBrush(fill)
                p.drawRect(sq.adjusted(0.8, 0.8, -0.8, -0.8))
                p.restore()
                x += size + gap
            x += 4
        p.setFont(mono(10.5))
        p.setPen(theme.DIM)
        if self.total > 28:
            p.drawText(QRectF(1, y - 3, 200, 16), Qt.AlignmentFlag.AlignVCenter,
                       f"{self.done_files} / {self.total} FILES")
        p.drawText(QRectF(x, y - 3, self.width() - x - 4, 16),
                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, self.eta_text())
        p.end()


class SizeStrip(_Anim):
    """Before and after, as two tags with an arrow, and what changed as a stamp:
    [HEIC 2.4 MB] → [WEBP 380 KB]  (−84 %)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.before = self.after = ("", 0)
        self.setFixedHeight(36)

    def set_sizes(self, before: tuple[str, int], after: tuple[str, int]):
        self.before, self.after = before, after
        self.restart()

    def animating(self) -> bool:
        return self.t < 1.0

    def _tag(self, p, x, fmt, size, a, accent):
        f1, f2 = mono(11), _font(12, QFont.Weight.DemiBold)
        fm1, fm2 = QFontMetrics(f1), QFontMetrics(f2)
        w = fm1.horizontalAdvance(fmt) + fm2.horizontalAdvance(_size_text(size)) + 26
        r = QRectF(x, 5, w, 24)
        p.save()
        p.setOpacity(a)
        p.translate(0, 6 * (1 - a))
        paint_hard(p, r, theme.RADIUS_TAG, theme.FILL if accent else theme.SURFACE2, 2)
        p.setFont(f1)
        p.setPen(theme.ON_FILL if accent else theme.TEXT)
        p.drawText(QRectF(x + 9, 5, w, 24), Qt.AlignmentFlag.AlignVCenter, fmt)
        p.setFont(f2)
        p.drawText(QRectF(x + 9 + fm1.horizontalAdvance(fmt) + 7, 5, w, 24), Qt.AlignmentFlag.AlignVCenter,
                   _size_text(size))
        p.restore()
        return w

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing)
        t = self.t
        w1 = self._tag(p, 0, self.before[0], self.before[1], _ease(t / 0.25), False)
        k = _ease((t - 0.12) / 0.35)
        ax = w1 + 10
        pen = QPen(with_alpha(theme.TEXT, k), 2)
        pen.setCapStyle(Qt.PenCapStyle.SquareCap)
        p.setPen(pen)
        p.drawLine(QPointF(ax, 17), QPointF(ax + 16 * k, 17))
        if k > 0.9:
            p.drawLine(QPointF(ax + 11, 12), QPointF(ax + 16, 17))
            p.drawLine(QPointF(ax + 11, 22), QPointF(ax + 16, 17))
        w2 = self._tag(p, ax + 26, self.after[0], self.after[1], _ease((t - 0.3) / 0.25), True)
        if self.before[1] and self.after[1]:
            change = (self.after[1] - self.before[1]) / self.before[1] * 100
            if abs(change) >= 1:
                txt = f"−{abs(change):.0f} %" if change < 0 else f"+{change:.0f} %"
                f = heading(13)
                tw = QFontMetrics(f).horizontalAdvance(txt) + 16
                pop = _back((t - 0.55) / 0.3)
                if pop > 0:
                    box = QRectF(ax + 26 + w2 + 14, 4, tw, 25)
                    p.save()
                    p.translate(box.center())
                    p.rotate(-5 * min(1.0, pop))  # a stamp, slightly askew
                    p.scale(0.4 + 0.6 * pop, 0.4 + 0.6 * pop)
                    p.translate(-box.center())
                    paint_hard(p, box, theme.RADIUS_TAG, theme.SUN if change < 0 else theme.SURFACE2, 2)
                    p.setFont(f)
                    p.setPen(theme.ON_FILL if change < 0 else theme.TEXT)
                    p.drawText(box.adjusted(0, 0, -2, -2), Qt.AlignmentFlag.AlignCenter, txt)
                    p.restore()
        p.end()


class Burst(_Anim):
    """A handful of small squares that pop out of the DONE tag when a file is saved (motion on only)."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.bits: list[tuple] = []
        self.origin = QPointF(0, 0)
        self.hide()

    def fire(self, origin: QPointF):
        if not motion_ok():
            return
        self.origin = origin
        rnd = random.Random()
        colors = [theme.FILL, theme.SUN, theme.SURFACE, theme.FILL_2]
        self.bits = []
        for i in range(14):
            a = math.radians(rnd.uniform(-170, 10))
            v = rnd.uniform(90, 210)
            self.bits.append((math.cos(a) * v, math.sin(a) * v, rnd.uniform(4, 7.5), colors[i % len(colors)],
                              rnd.uniform(-540, 540)))
        self.setGeometry(self.parentWidget().rect())
        self.show()
        self.raise_()
        self.restart()

    def animating(self) -> bool:
        if self.t > 0.95:
            self.hide()
            return False
        return True

    def paintEvent(self, _):
        t = self.t
        if t > 0.95:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fade = 1 - max(0.0, (t - 0.55) / 0.4)
        for vx, vy, s, c, spin in self.bits:
            x = self.origin.x() + vx * t
            y = self.origin.y() + vy * t + 260 * t * t  # a little gravity
            p.save()
            p.setOpacity(fade)
            p.translate(x, y)
            p.rotate(spin * t)
            p.setPen(QPen(theme.EDGE, 1.5))
            p.setBrush(c)
            p.drawRect(QRectF(-s / 2, -s / 2, s, s))
            p.restore()
        p.end()


class CloseRing(QAbstractButton):
    """✕ with a ring that empties as the card's time runs out (pauses while you point at the card).
    Pointing at it turns it into a small tactile key; pressing pushes the key in."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedSize(QSize(28, 28))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.left = 0.0  # 1 full .. 0 about to close; < 0: no countdown
        self._hover = False
        self._down = False

    def enterEvent(self, e):
        self._hover = True
        self.update()

    def leaveEvent(self, e):
        self._hover = False
        self.update()

    def mousePressEvent(self, e):
        self._down = True
        self.update()
        super().mousePressEvent(e)

    def mouseReleaseEvent(self, e):
        self._down = False
        self.update()
        super().mouseReleaseEvent(e)

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        c = QPointF(13, 13)
        if self._hover:
            shift = 1.5 if self._down else 0.0
            paint_hard(p, QRectF(1, 1, 24, 24).translated(shift, shift), theme.RADIUS_CONTROL, theme.SUN,
                       0.8 if self._down else 2.5)
            c += QPointF(shift, shift)
        elif self.left > 0:
            pen = QPen(with_alpha(theme.TEXT, 0.55), 2)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            p.drawArc(QRectF(2, 2, 22, 22), 90 * 16, int(360 * 16 * self.left))
        pen = QPen(theme.ON_FILL if self._hover else theme.TEXT, 2)
        pen.setCapStyle(Qt.PenCapStyle.SquareCap)
        p.setPen(pen)
        p.drawLine(c + QPointF(-3.5, -3.5), c + QPointF(3.5, 3.5))
        p.drawLine(c + QPointF(3.5, -3.5), c + QPointF(-3.5, 3.5))
        p.end()


class ProgressPanel(_Card):
    """The card at the bottom-right: what's converting and how far it really is, then what was saved.

    Slides in, shows a meter fed by the converters themselves (with one square per file and the time left),
    then the result: before and after sizes (with a stamp for what was saved), Open, Copy (paste the new file
    straight into a chat, an e-mail or a folder), Show in folder and Undo. A ring around the close button shows
    when it will go away; pointing at the card lifts it and holds it."""

    W = 400
    cancel_requested = Signal()
    show_folder = Signal(str)
    undo_requested = Signal(list)  # the files this conversion made
    details_requested = Signal()  # the list of every file in the batch
    report_requested = Signal(str)  # what failed: opens Report a problem

    def __init__(self):
        super().__init__(self.W)
        self.text_w = self.W - 16 - 14 - 4  # the card's inside width
        lay = QVBoxLayout(self.card)
        lay.setContentsMargins(16, 14, 14, 16)
        lay.setSpacing(8)

        top = QHBoxLayout()
        top.setSpacing(10)
        self.icon = StatusTag()
        top.addWidget(self.icon, 0, Qt.AlignmentFlag.AlignVCenter)
        top.addStretch(1)
        self.count = QLabel("")
        self.count.setObjectName("mono")
        self.count.setFont(mono(11))
        top.addWidget(self.count, 0, Qt.AlignmentFlag.AlignVCenter)
        self.close_btn = CloseRing()
        self.close_btn.setToolTip("Hide (conversions keep running)")
        self.close_btn.clicked.connect(self._dismiss)
        top.addWidget(self.close_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addLayout(top)

        texts = QVBoxLayout()
        texts.setSpacing(2)
        self.title = QLabel()  # (no object name: the card's stylesheet would override the heavy font)
        self.title.setFont(heading(17))
        self.title.setFixedWidth(self.text_w)
        self.name = QLabel()
        self.name.setFont(_font(12.5, QFont.Weight.DemiBold))
        self.name.setStyleSheet(f"color: {theme.rgba(theme.TEXT)};")
        self.name.setFixedWidth(self.text_w)
        self.sub = QLabel()
        self.sub.setObjectName("sub")
        self.sub.setStyleSheet(f"color: {theme.rgba(theme.DIM)}; font-size: 12px;")
        self.sub.setWordWrap(True)
        self.sub.setFixedWidth(self.text_w)
        for w in (self.title, self.name, self.sub):
            texts.addWidget(w)
        lay.addLayout(texts)

        self.sizes = SizeStrip()
        self.sizes_row = QWidget()
        sl = QHBoxLayout(self.sizes_row)
        sl.setContentsMargins(0, 2, 0, 0)
        sl.addWidget(self.sizes, 1)
        lay.addWidget(self.sizes_row)

        self.meter = self.bar = Meter()
        self.bar_row = QWidget()
        bl = QHBoxLayout(self.bar_row)
        bl.setContentsMargins(0, 4, 0, 0)
        bl.addWidget(self.meter, 1)
        lay.addWidget(self.bar_row)

        btns = QHBoxLayout()
        btns.setContentsMargins(0, 4, 0, 0)
        btns.setSpacing(8)

        def button(text, tip, slot, primary=False):
            b = QPushButton(text)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setToolTip(tip)
            if primary:
                b.setObjectName("primary")
            b.clicked.connect(slot)
            return b

        self.undo_btn = button("Undo", "Move the new file to the Recycle Bin", self._undo)
        self.undo_btn.setObjectName("flat")
        self.cancel_btn = button("Cancel", "Stop converting; nothing is saved", self.cancel_requested.emit)
        self.copy_btn = button("Copy", "Copy the new file, to paste into a chat, an e-mail or a folder", self._copy)
        self.open_btn = button("Open", "Open the new file", self._open)
        self.details_btn = button("Details", "Every file, and why any failed", self._details)
        self.report_btn = button("Report", "Tell the Deskvert developers (you see everything before it's sent)",
                                 lambda: self.report_requested.emit(self._report_about))
        self._report_about = ""
        self.action_btn = button("", "", self._action, primary=True)  # a one-off action, e.g. "Update" (offer())
        self.folder_btn = button("Show in folder", "Show the new file in File Explorer", self._open_folder, True)
        btns.addWidget(self.undo_btn)
        btns.addStretch(1)
        for b in (self.cancel_btn, self.report_btn, self.details_btn, self.copy_btn, self.open_btn, self.folder_btn,
                  self.action_btn):
            btns.addWidget(b)
        self.btn_row = QWidget()
        self.btn_row.setLayout(btns)
        lay.addWidget(self.btn_row)

        # one more thing to do with this result, as a quiet link ("Always do this for HEIC files")
        self.extra_btn = QPushButton("")
        self.extra_btn.setObjectName("link")
        self.extra_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.extra_btn.setStyleSheet(
            f"QPushButton#link {{ background: transparent; border: none; margin: 0; padding: 2px 0 0 0;"
            f" text-align: left; color: {theme.rgba(theme.ACCENT)}; font-size: 12px; font-weight: 700; }}"
            f"QPushButton#link:hover {{ text-decoration: underline; }}"
            f"QPushButton#link:disabled {{ color: {theme.rgba(theme.DIM)}; text-decoration: none; }}")
        self.extra_btn.clicked.connect(self._extra)
        self.extra_btn.hide()
        self._extra_cb = None
        lay.addWidget(self.extra_btn)

        self.burst = Burst(self.card)

        self._action_cb = None
        self._output = ""
        self._outputs: list[str] = []
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._dismiss)
        self._hide_after = 0
        self._ring = QTimer(self)  # keeps the close ring's countdown moving
        self._ring.setInterval(80)
        self._ring.timeout.connect(self._ring_tick)
        self._busy = False
        self._leaving = False
        self._slide: QPropertyAnimation | None = None
        self._total = 1

    # ---------------------------------------------------------------- texts
    def _set_texts(self, title: str, name: str = "", body: str = ""):
        title = title.upper()
        fm = QFontMetrics(self.title.font())
        self.title.setText(fm.elidedText(title, Qt.TextElideMode.ElideRight, self.text_w))
        self.title.setToolTip(title if fm.horizontalAdvance(title) > self.text_w else "")
        fn = QFontMetrics(self.name.font())
        self.name.setText(fn.elidedText(name, Qt.TextElideMode.ElideMiddle, self.text_w))
        self.name.setToolTip(name if fn.horizontalAdvance(name) > self.text_w else "")
        self.name.setVisible(bool(name))
        self.sub.setText(body)
        self.sub.setVisible(bool(body))
        # the wrapped height has to be known before the card is measured, or the last line gets cut off
        self.sub.setFixedHeight(self.sub.heightForWidth(self.text_w) if body else 0)

    def extra(self, text: str, callback=None) -> None:
        """A link under the buttons (or, without a callback, a short note in its place). Empty text hides it."""
        self._extra_cb = callback
        self.extra_btn.setText(text)
        self.extra_btn.setEnabled(callback is not None)
        self.extra_btn.setVisible(bool(text))
        if self.isVisible():
            self._place_and_show()

    def _extra(self) -> None:
        cb, self._extra_cb = self._extra_cb, None
        if cb is not None:
            self._hide_after = max(self._hide_after, 9000)
            self._countdown(self._hide_after)  # time to read what changed
            cb()

    def _buttons(self, *shown):
        for b in (self.undo_btn, self.cancel_btn, self.report_btn, self.details_btn, self.copy_btn, self.open_btn,
                  self.folder_btn, self.action_btn):
            b.setVisible(b in shown)
        self.btn_row.setVisible(bool(shown))

    # ---------------------------------------------------------------- states
    def start(self, label: str, total: int):
        self.extra("")
        self._busy = True
        self._total = max(1, total)
        self._hide_timer.stop()
        self._ring.stop()
        self.close_btn.left = 0
        self.icon.set_kind("busy")
        self._set_texts(f"Converting to {label}", "", f"{total} files" if total > 1 else "Starting…")
        self.count.setText(f"0 / {total}" if total > 1 else "")
        self.sizes_row.hide()
        self.meter.reset(total)
        self.bar_row.show()
        self._buttons(self.cancel_btn)
        self._action_cb = None
        self._place_and_show()

    def set_file(self, name: str, index: int, total: int):
        self.name.setVisible(True)
        fn = QFontMetrics(self.name.font())
        self.name.setText(fn.elidedText(name, Qt.TextElideMode.ElideMiddle, self.text_w))
        self.name.setToolTip(name if fn.horizontalAdvance(name) > self.text_w else "")
        self.sub.setText("")
        self.sub.setVisible(False)
        self.sub.setFixedHeight(0)
        self.meter.set_started(index, total)
        if total > 1:
            self.count.setText(f"FILE {index} / {total}")
        self._place_and_show()

    def set_counts(self, done: int, total: int):
        """How many files are finished (the squares under the meter fill in)."""
        if self._busy:
            self.meter.set_counts(done, total)

    def set_progress(self, frac: float):
        if not self._busy:
            return
        self.meter.set_value(frac)

    def finish(self, kind: str, title: str, body: str, output: str = "", outputs: list[str] | None = None,
               sources: list[str] | None = None, name: str = "", details: bool = False):
        was_busy = self._busy
        self._busy = False
        self._action_cb = None
        self.extra("")
        self.icon.set_kind(kind)
        self._output = output
        self._outputs = list(outputs or [])
        self._set_texts(title, name, body)
        self.count.setText("")
        before, after = _total_size(sources), _total_size(self._outputs)
        if kind in ("success", "warning") and self._outputs and before and after:
            fmt_in = Path(sources[0]).suffix.lstrip(".").upper() if len(sources) == 1 else f"{len(sources)} FILES"
            fmt_out = (Path(self._outputs[0]).suffix.lstrip(".").upper() if len(self._outputs) == 1
                       else f"{len(self._outputs)} NEW")
            self.sizes.set_sizes((fmt_in, before), (fmt_out, after))
            self.sizes_row.show()
        else:
            self.sizes_row.hide()
        if was_busy and kind in ("success", "warning"):
            self.meter.finish(ok=True)
            self.bar_row.show()
        else:
            self.bar_row.hide()
        if self._outputs:
            one = len(self._outputs) == 1
            self.undo_btn.setText("Undo" if one else f"Undo all {len(self._outputs)}")
            self.copy_btn.setToolTip("Copy the new file, to paste into a chat, an e-mail or a folder" if one
                                     else f"Copy the {len(self._outputs)} new files, to paste anywhere")
            shown = ([self.undo_btn] + ([self.details_btn] if details else [self.copy_btn])
                     + ([self.open_btn] if one else []) + [self.folder_btn])
            self._buttons(*shown)
        else:
            self._report_about = f"{title}: {body}" if kind == "error" else ""
            self._buttons(*(([self.report_btn] if kind == "error" else []) + ([self.details_btn] if details else [])
                            + ([self.folder_btn] if output else [])))
        self._hide_after = 9000 if kind == "success" else 14000
        self._place_and_show()
        self._countdown(self._hide_after)
        if kind == "success" and was_busy:
            QTimer.singleShot(60, lambda: self.burst.fire(QPointF(self.icon.geometry().center())))

    def message(self, kind: str, title: str, body: str, ms: int = 5000):
        if self._busy:
            return
        self.finish(kind, title, body)
        self._countdown(ms)

    def offer(self, kind: str, title: str, body: str, button: str, callback, ms: int = 20000) -> bool:
        """A message with one button (e.g. an update). Not while converting; returns whether it showed."""
        if self._busy:
            return False
        self.finish(kind, title, body)
        self.action_btn.setText(button)
        self._buttons(self.action_btn)
        self._action_cb = callback
        self._place_and_show()
        self._hide_after = ms
        self._countdown(ms)
        return True

    # ---------------------------------------------------------------- the close ring
    def _countdown(self, ms: int):
        self._hide_after = ms
        self._deadline = time.monotonic() + ms / 1000
        self._hide_timer.start(ms)
        self._ring.start()
        self._ring_tick()

    def _ring_tick(self):
        if not self._hide_timer.isActive():
            self.close_btn.left = 1.0 if self._hide_after and not self._busy else 0.0
            self.close_btn.update()
            return
        self.close_btn.left = max(0.0, (self._deadline - time.monotonic()) / (self._hide_after / 1000))
        self.close_btn.update()

    # ---------------------------------------------------------------- window
    def _place_and_show(self):
        for w in (self.title, self.name, self.sub):
            w.updateGeometry()
        self.card.layout().activate()
        self.card.adjustSize()
        self.layout().activate()
        self.adjustSize()
        # On the screen you're working on (where the mouse is); once showing, it stays on its screen.
        showing = self.isVisible() and not self._leaving
        screen = (self.screen() if showing else None) or QGuiApplication.screenAt(QCursor.pos()) \
            or QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        margin = self.layout().contentsMargins()
        # the card's edge sits 12 px from the screen's edge (the window around it holds the shadow)
        home = QPoint(area.right() - self.width() + margin.right() - 12,
                      area.bottom() - self.height() + margin.bottom() - 12)
        sliding = self._slide is not None and self._slide.state() == QParallelAnimationGroup.State.Running
        if self.isVisible() and not self._leaving:
            # Already showing (or still sliding in): never stop the slide-in half way, or the card stays
            # see-through (this happened when "converting this file" arrived right after "started").
            if sliding:
                self._slide_to.setEndValue(home)
            else:
                self.move(home)
                self.setWindowOpacity(1.0)
            return
        if self._slide is not None:
            self._slide.stop()
        self._leaving = False
        self.move(home + QPoint(0, 70))
        self.setWindowOpacity(0.0)
        self.show()
        self._animate(home, 1.0, 340, rise=True)

    def _animate(self, pos: QPoint, opacity: float, ms: int, then=None, rise: bool = False):
        if not motion_ok():
            ms = 1  # Reduce motion: no slide, the card is simply there (and simply gone)
        group = QParallelAnimationGroup(self)
        a = QPropertyAnimation(self, b"pos", group)
        a.setDuration(ms)
        a.setEndValue(pos)
        if rise:  # it comes up from the bottom edge and settles with a small bounce, like a dropped card
            curve = QEasingCurve(QEasingCurve.Type.OutBack)
            curve.setOvershoot(1.3)
            a.setEasingCurve(curve)
        else:
            a.setEasingCurve(QEasingCurve.Type.OutCubic if opacity > 0 else QEasingCurve.Type.InCubic)
        b = QPropertyAnimation(self, b"windowOpacity", group)
        b.setDuration(min(ms, 180) if opacity > 0 else ms)
        b.setEndValue(opacity)
        group.addAnimation(a)
        group.addAnimation(b)
        if then is not None:
            group.finished.connect(then)
        else:  # arriving: whatever happened meanwhile, end fully shown
            group.finished.connect(lambda: self.setWindowOpacity(1.0) if not self._leaving else None)
        self._slide = group
        self._slide_to = a
        group.start()

    def _dismiss(self):
        self._hide_timer.stop()
        self._ring.stop()
        if not self.isVisible() or self._leaving:
            return
        self._leaving = True

        def gone():
            if self._leaving:
                self.hide()
                self._leaving = False

        self._animate(self.pos() + QPoint(60, 0), 0.0, 220, gone)

    def _undo(self):
        if self._outputs:
            self.undo_requested.emit(self._outputs)
            self._outputs = []
            self.undo_btn.hide()

    def _open_folder(self):
        if self._output:
            self.show_folder.emit(self._output)
        self._dismiss()

    def _open(self):
        if self._outputs and os.path.exists(self._outputs[0]):
            os.startfile(self._outputs[0])  # noqa: S606 - the file Deskvert just made, opened like a double-click
        self._dismiss()

    def _copy(self):
        """Put the new files on the clipboard like Explorer's Copy (and a picture as a picture, too),
        so Ctrl + V works in a chat, an e-mail or a folder."""
        files = [f for f in self._outputs if os.path.exists(f)]
        if not files:
            return
        data = QMimeData()
        data.setUrls([QUrl.fromLocalFile(f) for f in files])
        if len(files) == 1 and Path(files[0]).suffix.lower() in (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp"):
            img = QImage(files[0])
            if not img.isNull() and img.width() * img.height() <= 40_000_000:
                data.setImageData(img)
        QGuiApplication.clipboard().setMimeData(data)
        self.copy_btn.setText("Copied")
        QTimer.singleShot(1600, lambda: self.copy_btn.setText("Copy"))

    def _details(self):
        self.details_requested.emit()
        self._dismiss()

    def _action(self):
        cb = self._action_cb
        self._dismiss()
        if cb is not None:
            cb()

    def enterEvent(self, e):
        self._hide_timer.stop()  # hold it while you read it
        self._ring_tick()
        super().enterEvent(e)

    def leaveEvent(self, e):
        if not self._busy and self.isVisible() and self._hide_after and not self._leaving:
            self._countdown(5000)
        super().leaveEvent(e)
