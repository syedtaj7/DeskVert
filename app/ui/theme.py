"""Deskvert's visual system, the same tactile look as the website: paper and ink.

Rules (keep them consistent everywhere):
- Color: warm paper surfaces, ink text and edges, ONE accent. The accent comes
  in two strengths: ACCENT (text-safe: links, small marks) and FILL (big blocks:
  primary buttons, progress, the chosen option) with ON_FILL ink on top. SUN is
  the one highlight (a stamp, a badge). Status colors only for real status.
- Shape: windows and cards 10 px, buttons and inputs 6 px, tags 3 px. Edges are
  2 px of ink (EDGE).
- Depth: no blur. Things that float or can be pressed cast a hard, offset
  shadow (HARD, 2 to 8 px down-right). Pointing lifts them, pressing pushes
  them in until the shadow is almost gone.
- Type: Segoe UI; headings heavy (Black), labels and numbers in a mono face.

Palettes: "verdant" (green, the default), "signal" (warm orange), "native"
(your Windows accent color). Light/dark follows Windows unless set in settings.
"""

from __future__ import annotations

import math
import os

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap

FONT = "Segoe UI"


def _windows_prefers_light() -> bool:
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return bool(winreg.QueryValueEx(k, "AppsUseLightTheme")[0])
    except OSError:
        return False


def _windows_accent() -> QColor:
    """The accent color chosen in Windows Settings > Personalization > Colors."""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as k:
            abgr = int(winreg.QueryValueEx(k, "AccentColor")[0]) & 0xFFFFFFFF
        return QColor(abgr & 0xFF, (abgr >> 8) & 0xFF, (abgr >> 16) & 0xFF)
    except OSError:
        return QColor(0, 120, 212)


def _settings_value(name: str, default: str) -> str:
    try:
        from ..settings import Settings

        return getattr(Settings.load(), name, default) or default
    except Exception:
        return default


def _mode(choice: str | None = None) -> str:
    forced = os.environ.get("DESKVERT_THEME")
    if forced in ("dark", "light"):
        return forced
    choice = choice or _settings_value("theme", "auto")
    if choice in ("dark", "light"):
        return choice
    return "light" if _windows_prefers_light() else "dark"


def _luminance(c: QColor) -> float:
    def ch(v: float) -> float:
        v /= 255
        return v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4

    return 0.2126 * ch(c.red()) + 0.7152 * ch(c.green()) + 0.0722 * ch(c.blue())


def contrast(a: QColor, b: QColor) -> float:
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def rgba(c: QColor) -> str:
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {c.alpha()})"


def mix_colors(a: QColor, b: QColor, t: float) -> QColor:
    return QColor(int(a.red() + (b.red() - a.red()) * t), int(a.green() + (b.green() - a.green()) * t),
                  int(a.blue() + (b.blue() - a.blue()) * t))


MONO = "Consolas"  # labels, numbers and tags (Windows' own mono face)


def _glyphs(dark: bool) -> tuple[str, str]:
    """Small pictures the stylesheets need (a check mark, a down arrow), drawn in ink once per look.
    Qt stylesheets take them as files; they're made in a temporary folder, never next to the app."""
    import tempfile

    from PySide6.QtGui import QGuiApplication, QImage

    folder = os.path.join(tempfile.gettempdir(), "Deskvert-look")
    check = os.path.join(folder, f"check-{'d' if dark else 'l'}.png").replace("\\", "/")
    arrow = os.path.join(folder, f"arrow-{'d' if dark else 'l'}.png").replace("\\", "/")
    if QGuiApplication.instance() is None:
        return check, arrow  # nothing can be drawn yet; refresh() runs again once the app exists
    try:
        os.makedirs(folder, exist_ok=True)
        for path, kind, color in ((check, "check", QColor(0x11, 0x11, 0x11)),
                                  (arrow, "arrow", QColor(0xDE, 0xDA, 0xD1) if dark else QColor(0x24, 0x23, 0x1F))):
            img = QImage(40, 40, QImage.Format.Format_ARGB32)
            img.fill(Qt.GlobalColor.transparent)
            p = QPainter(img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            pen = QPen(color, 7)
            pen.setCapStyle(Qt.PenCapStyle.SquareCap)
            pen.setJoinStyle(Qt.PenJoinStyle.MiterJoin)
            p.setPen(pen)
            if kind == "check":
                p.drawPolyline([QPointF(8, 21), QPointF(17, 30), QPointF(33, 11)])
            else:
                p.drawPolyline([QPointF(7, 13), QPointF(20, 27), QPointF(33, 13)])
            p.end()
            img.save(path)
    except OSError:
        pass
    return check, arrow


def _compute(mode: str, palette: str) -> dict:
    """Every color and stylesheet for one look (light or dark, one palette)."""
    DARK = mode == "dark"
    PALETTE = palette
    CHECK_PNG, ARROW_PNG = _glyphs(DARK)

    # ---------------------------------------------------------------- paper & ink
    if DARK:
        BG = QColor(0x1B, 0x1B, 0x1A)       # window background
        SURFACE = QColor(0x24, 0x24, 0x22)  # cards, rows, inputs
        SURFACE2 = QColor(0x2E, 0x2E, 0x2B) # wells, chips, tracks
        TEXT = QColor(0xDE, 0xDA, 0xD1)     # ink (on dark paper, light ink)
        DIM = QColor(0xA7, 0xA2, 0x97)
        HARD = QColor(0x8F, 0x8A, 0x80)     # the hard offset shadow
        SHADOW = QColor(0, 0, 0, 140)       # (soft shadows that remain, e.g. under pictures)
    else:
        BG = QColor(0xEE, 0xEA, 0xE1)
        SURFACE = QColor(0xF8, 0xF6, 0xF0)
        SURFACE2 = QColor(0xE3, 0xDD, 0xD1)
        TEXT = QColor(0x24, 0x23, 0x1F)
        DIM = QColor(0x57, 0x53, 0x4A)
        HARD = QColor(0x33, 0x31, 0x2C)
        SHADOW = QColor(0x24, 0x23, 0x1F, 46)
    INK = EDGE = TEXT
    LINE = QColor(TEXT.red(), TEXT.green(), TEXT.blue(), 52 if DARK else 48)    # quiet dividers
    HOVER = QColor(TEXT.red(), TEXT.green(), TEXT.blue(), 18 if DARK else 14)
    TRACK = SURFACE2
    SUN = QColor(0xE0, 0xC4, 0x5E) if DARK else QColor(0xF6, 0xD8, 0x6B)
    ON_FILL = QColor(0x11, 0x11, 0x11)

    # ---------------------------------------------------------------- accent
    if PALETTE == "native":
        win = _windows_accent()
        ACCENT = QColor(win)
        for _ in range(12):  # text-safe on the paper
            if contrast(ACCENT, BG) >= 4.5:
                break
            ACCENT = ACCENT.lighter(115) if DARK else ACCENT.darker(115)
        FILL = QColor(win)
        for _ in range(12):  # a light block that ink reads well on
            if contrast(FILL, ON_FILL) >= 7:
                break
            FILL = FILL.lighter(112)
        FILL_2 = mix_colors(FILL, SURFACE, 0.55)
    elif PALETTE == "signal":
        ACCENT = QColor(0xF2, 0x9A, 0x6E) if DARK else QColor(0xA8, 0x45, 0x16)
        FILL = QColor(0xE8, 0x8A, 0x5C) if DARK else QColor(0xF6, 0xA8, 0x7C)
        FILL_2 = QColor(0x7F, 0x4A, 0x30) if DARK else QColor(0xF9, 0xD3, 0xBC)
    else:  # "verdant": the website's green
        ACCENT = QColor(0x80, 0xE2, 0xB2) if DARK else QColor(0x11, 0x70, 0x4A)
        FILL = QColor(0x5F, 0xC9, 0x95) if DARK else QColor(0x7F, 0xDC, 0xAB)
        FILL_2 = QColor(0x3F, 0x7F, 0x61) if DARK else QColor(0xB9, 0xEC, 0xCF)

    ON_ACCENT = QColor(18, 18, 20) if contrast(ACCENT, QColor(18, 18, 20)) >= contrast(ACCENT, QColor(255, 255, 255)) \
        else QColor(255, 255, 255)
    ACCENT_HOVER = ACCENT.lighter(112) if DARK else ACCENT.darker(110)
    ACCENT_SOFT = QColor(ACCENT.red(), ACCENT.green(), ACCENT.blue(), 34 if DARK else 26)
    FILL_HOVER = FILL.lighter(106)

    # Status colors: only for real status, never decoration.
    WARN = QColor(222, 164, 54) if DARK else QColor(161, 98, 7)
    ERROR = QColor(236, 92, 84) if DARK else QColor(190, 38, 38)
    SUCCESS = QColor(70, 192, 126) if DARK else QColor(21, 128, 61)
    if PALETTE == "verdant":
        SUCCESS = ACCENT  # one green, not two

    # Compatibility names used across the UI code (all resolve to the one accent).
    ACCENT_A = ACCENT_B = ACCENT
    SLICE = SURFACE2
    SLICE_EDGE = BG
    CENTER = BG
    BORDER = LINE

    RADIUS_CARD = 10
    RADIUS_CONTROL = 6
    RADIUS_TAG = 3
    BW = 2  # edge width

    def q(c: QColor) -> str:
        return rgba(c)

    # A pressable thing: 2 px ink edge, the right and bottom edges thicker in the shadow color (the hard
    # shadow). Pointing lifts it (thicker shadow); pressing pushes it in (thin shadow, face moved down-right).
    # Margin + edges add up to the same on every state, so nothing around it moves.
    press = (f"border-style: solid; border-color: {q(EDGE)} {q(HARD)} {q(HARD)} {q(EDGE)};"
             f" border-width: 2px 4px 4px 2px; margin: 1px 0 0 1px;")
    lift = "border-width: 2px 5px 5px 2px; margin: 0;"
    push = "border-width: 2px; margin: 3px 0 0 3px;"

    CARD_QSS = f"""
    QFrame#card {{
        background: {q(SURFACE)};
        border: 2px solid {q(EDGE)};
        border-radius: {RADIUS_CARD}px;
    }}
    QLabel {{ color: {q(TEXT)}; font-family: '{FONT}'; }}
    QLabel#title {{ font-size: 14px; font-weight: 800; }}
    QLabel#big {{ font-size: 15px; font-weight: 900; }}
    QLabel#sub, QLabel#hint {{ color: {q(DIM)}; font-size: 11px; }}
    QLabel#warn {{ color: {q(WARN)}; font-size: 11px; }}
    QLabel#error {{ color: {q(ERROR)}; font-size: 12px; }}
    QLabel#mono {{ color: {q(DIM)}; font: 700 11px '{MONO}'; }}
    QLineEdit {{
        background: {q(SURFACE)}; color: {q(TEXT)};
        border: 2px solid {q(EDGE)}; border-radius: {RADIUS_CONTROL}px;
        padding: 6px 9px; font: 13px '{FONT}'; selection-background-color: {q(FILL)};
        selection-color: {q(ON_FILL)};
    }}
    QLineEdit:focus {{ border-color: {q(ACCENT)}; background: {q(BG if DARK else SURFACE)}; }}
    QLineEdit:disabled {{ color: {q(DIM)}; border-color: {q(LINE)}; }}
    QListWidget {{ background: transparent; border: none; outline: none; }}
    QPushButton {{
        background: {q(SURFACE)}; color: {q(TEXT)}; {press}
        border-radius: {RADIUS_CONTROL}px; padding: 5px 13px; font: 700 12px '{FONT}';
    }}
    QPushButton:hover {{ background: {q(SURFACE2)}; {lift} }}
    QPushButton:pressed {{ {push} }}
    QPushButton:disabled {{ color: {q(DIM)}; border-color: {q(LINE)}; }}
    QPushButton#primary {{ background: {q(FILL)}; color: {q(ON_FILL)}; }}
    QPushButton#primary:hover {{ background: {q(FILL_HOVER)}; }}
    QPushButton#flat {{ background: transparent; border: none; margin: 0; color: {q(DIM)}; padding: 4px 8px; }}
    QPushButton#flat:hover {{ color: {q(TEXT)}; text-decoration: underline; }}
    QCheckBox, QRadioButton, QComboBox {{ color: {q(TEXT)}; font: 12px '{FONT}'; }}
    QCheckBox::indicator, QRadioButton::indicator {{ width: 14px; height: 14px; border: 2px solid {q(EDGE)};
                                                    background: {q(SURFACE)}; }}
    QCheckBox::indicator {{ border-radius: {RADIUS_TAG}px; }}
    QRadioButton::indicator {{ border-radius: 9px; }}
    QCheckBox::indicator:checked, QRadioButton::indicator:checked {{ background: {q(FILL)}; }}
    QCheckBox::indicator:checked {{ image: url({CHECK_PNG}); }}
    QComboBox {{ background: {q(SURFACE)}; {press} border-radius: {RADIUS_CONTROL}px; padding: 4px 10px;
                 font-weight: 600; }}
    QComboBox:hover {{ background: {q(SURFACE2)}; }}
    QComboBox::drop-down {{ border: none; width: 22px; }}
    QComboBox::down-arrow {{ image: url({ARROW_PNG}); width: 10px; height: 10px; }}
    QComboBox QAbstractItemView {{ background: {q(SURFACE)}; color: {q(TEXT)}; border: 2px solid {q(EDGE)};
                                   outline: none; selection-background-color: {q(FILL)};
                                   selection-color: {q(ON_FILL)}; }}
    QSlider::groove:horizontal {{ height: 6px; background: {q(SURFACE2)}; border: 2px solid {q(EDGE)};
                                  border-radius: 5px; }}
    QSlider::sub-page:horizontal {{ background: {q(FILL)}; border: 2px solid {q(EDGE)}; border-radius: 5px; }}
    QSlider::handle:horizontal {{ background: {q(SURFACE)}; border: 2px solid {q(EDGE)}; width: 12px;
                                  margin: -6px 0; border-radius: {RADIUS_TAG}px; }}
    QSlider::handle:horizontal:hover {{ background: {q(SUN)}; }}
    QScrollArea {{ background: transparent; border: none; }}
    QScrollBar:vertical {{ background: transparent; width: 10px; margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {q(DIM)}; border-radius: {RADIUS_TAG}px; min-height: 30px; }}
    QScrollBar::handle:vertical:hover {{ background: {q(TEXT)}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    """

    MENU_QSS = f"""
    QMenu {{ background: {q(SURFACE)}; color: {q(TEXT)}; border: 2px solid {q(EDGE)};
             border-radius: {RADIUS_CONTROL}px; padding: 4px; font: 600 12px '{FONT}'; }}
    QMenu::item {{ padding: 7px 26px 7px 12px; border-radius: {RADIUS_TAG}px; }}
    QMenu::item:selected {{ background: {q(FILL)}; color: {q(ON_FILL)}; }}
    QMenu::item:disabled {{ color: {q(DIM)}; }}
    QMenu::indicator {{ width: 14px; height: 14px; }}
    QMenu::separator {{ height: 2px; background: {q(LINE)}; margin: 4px 8px; }}
    """

    APP_QSS = f"""
    QToolTip {{ background: {q(SURFACE)}; color: {q(TEXT)}; border: 2px solid {q(EDGE)};
                border-radius: {RADIUS_TAG}px; padding: 4px 7px; font: 12px '{FONT}'; }}
    """
    return {k: v for k, v in locals().items() if k.isupper()}


def refresh(theme_choice: str | None = None, palette: str | None = None) -> None:
    """(Re)compute the look. Called at import and when the look changes in Settings,
    so new choices apply right away; everything reads colors as ``theme.NAME`` when it paints."""
    mode = _mode(theme_choice)
    pal = palette or os.environ.get("DESKVERT_PALETTE") or _settings_value("palette", "verdant")
    globals().update(_compute(mode, pal), MODE=mode)


def tile_qss(name: str, fill: QColor | None = None, shadow: int = 4) -> str:
    """A tactile card for a QFrame with this object name: paper, a 2 px ink edge and a hard shadow (the right
    and bottom edges, thicker and in the shadow color)."""
    g = globals()
    return (f"QFrame#{name} {{ background: {rgba(fill or g['SURFACE'])}; border-style: solid;"
            f" border-width: 2px {shadow}px {shadow}px 2px;"
            f" border-color: {rgba(g['EDGE'])} {rgba(g['HARD'])} {rgba(g['HARD'])} {rgba(g['EDGE'])};"
            f" border-radius: {g['RADIUS_CARD']}px; }}")


refresh()


def paint_logo(p: QPainter, c: QPointF, size: float, progress: float = 1.0, spin: float = 0.0,
               busy: bool = False, color: QColor | None = None) -> None:
    """The Deskvert mark: five ring segments around a dot, in the accent color.
    ``progress`` 0..1 draws the segments in (for animations), ``spin`` rotates (degrees)."""
    col = color or ACCENT
    r = size * 0.40
    pen = QPen(col, max(2.0, size * 0.16))
    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    rect = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r)
    segments, gap = 5, 14
    span = 360 / segments
    for i in range(segments):
        local = max(0.0, min(1.0, progress * segments - i))
        if local <= 0:
            continue
        p.drawArc(rect, int((90 + spin + i * span + gap / 2) * 16), int((span - gap) * local * 16))
    if progress >= 0.999:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(SUCCESS if busy else col)
        d = size * 0.17
        p.drawEllipse(QRectF(c.x() - d / 2, c.y() - d / 2, d, d))


def app_icon(busy: bool = False) -> QIcon:
    icon = QIcon()
    for size in (16, 20, 24, 32, 48, 64, 256):
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        paint_logo(p, QPointF(size / 2, size / 2), size, busy=busy)
        p.end()
        icon.addPixmap(pm)
    return icon


def polar(center: QPointF, radius: float, deg_ccw_from_east: float) -> QPointF:
    a = math.radians(deg_ccw_from_east)
    return QPointF(center.x() + radius * math.cos(a), center.y() - radius * math.sin(a))
