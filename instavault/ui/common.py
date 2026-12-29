"""Shared controls and vector artwork, rendered at device resolution."""

from pathlib import Path

from PySide6.QtCore import QByteArray, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QVBoxLayout,
)

ART = Path(__file__).resolve().parents[1] / "resources"
CYAN = "#50e2ee"
PURPLE = "#ad94ff"
PATHS = {
    "Dashboard": "M3 3h7v7H3zM14 3h7v7h-7zM3 14h7v7H3zM14 14h7v7h-7z",
    "New Download": "M12 3v12m-5-5 5 5 5-5M4 15v5h16v-5",
    "Download Queue": "M4 5h16M4 11h11M4 17h7M17 14v7l5-3.5z",
    "Media Library": "M3 4h18v16H3zM3 17l6-6 5 5 3-3 4 4M16 8h.1",
    "Saved Profiles": "M3 21v-2a6 6 0 0 1 6-6h2a6 6 0 0 1 6 6v2M10 3a3.5 3.5 0 1 1 0 7 3.5 3.5 0 0 1 0-7M17 8l2 2 3-4",
    "Download History": "M3 11a9 9 0 1 1 2 7M3 4v7h6m3-5v6l4 2",
    "Settings": "M9 3l1-1h4l1 3 3 1 3 0 1 4-2 2 2 3-2 3-3 0-2 1-1 3h-4l-1-3-3-1H4l-2-4 2-2-2-3 2-3h3zM12 8a4 4 0 1 1 0 8 4 4 0 0 1 0-8",
    "plus": "M12 5v14M5 12h14",
    "video": "M3 5h13v14H3zM16 10l5-3v10l-5-3",
    "disk": "M3 15l3-11h12l3 11v5H3zM3 14h18M16 17h1",
    "folder": "M2 6h7l2 2h11v12H2z",
    "arrow": "M4 12h16m-6-6 6 6-6 6",
    "search": "M10 3a7 7 0 1 0 .01 0M15 15l6 6",
    "check": "M4 12l5 5L20 6",
    "star": "M12 2l3 6 7 1-5 5 1 7-6-3-6 3 1-7-5-5 7-1z",
    "play": "M6 4v16l14-8z",
    "pause": "M8 5v14m8-14v14",
    "stop": "M5 5h14v14H5z",
    "close": "M5 5l14 14m0-14L5 19",
    "down": "M6 9l6 6 6-6",
}


def icon(key, color="#a7afc2", n=20):
    xml = f'<svg viewBox="0 0 24 24" xmlns="http://www.w3.org/2000/svg"><path d="{PATHS[key]}" fill="none" stroke="{color}" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    pix = QPixmap(n * 3, n * 3)
    pix.fill(Qt.transparent)
    p = QPainter(pix)
    QSvgRenderer(QByteArray(xml.encode())).render(p)
    p.end()
    pix.setDevicePixelRatio(3)
    return QIcon(pix)


def label(text="", role="", wrap=False):
    w = QLabel(str(text))
    w.setTextFormat(Qt.PlainText)
    w.setObjectName(role)
    w.setWordWrap(wrap)
    return w


def button(text, fn, role="", symbol=""):
    w = QPushButton(text)
    w.setObjectName(role)
    w.setCursor(Qt.PointingHandCursor)
    if symbol:
        w.setIcon(
            icon(symbol, "#07191c" if role == "primary" else CYAN if role == "link" else "#c5cbda")
        )
        w.setIconSize(QSize(18, 18))
    w.clicked.connect(lambda checked=False: fn())
    return w


def box(horizontal=False, gap=12, pad=0, role=""):
    w = QFrame()
    w.setObjectName(role)
    layout = (QHBoxLayout if horizontal else QVBoxLayout)(w)
    layout.setContentsMargins(pad, pad, pad, pad)
    layout.setSpacing(gap)
    return w


def add(parent, *items):
    layout = parent.layout()
    for item in items:
        if item is None:
            layout.addStretch()
        elif isinstance(item, tuple):
            layout.addWidget(*item)
        else:
            layout.addWidget(item)
    return parent


def row(*items, gap=10):
    return add(box(True, gap), *items)


def card(*items):
    return add(box(False, 13, 20, "card"), *items)


def combo(values):
    w = QComboBox()
    w.addItems(list(values))
    return w


def scroll(child):
    w = QScrollArea()
    w.setWidgetResizable(True)
    w.setWidget(child)
    w.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    return w


def table(columns):
    w = QTableWidget(0, len(columns))
    w.setHorizontalHeaderLabels(columns)
    w.setEditTriggers(QAbstractItemView.NoEditTriggers)
    w.setSelectionBehavior(QAbstractItemView.SelectRows)
    w.setSelectionMode(QAbstractItemView.SingleSelection)
    w.setShowGrid(False)
    w.verticalHeader().hide()
    w.verticalHeader().setDefaultSectionSize(46)
    w.horizontalHeader().setDefaultAlignment(Qt.AlignVCenter | Qt.AlignLeft)
    w.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    w.horizontalHeader().setMinimumSectionSize(80)
    return w


def error(parent, issue):
    w = QMessageBox(QMessageBox.Warning, "Synthyx InstaVault", str(issue), parent=parent)
    w.setTextFormat(Qt.PlainText)
    if getattr(issue, "detail", ""):
        w.setDetailedText(issue.detail)
    w.exec()


class Banner(QFrame):
    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(r, 18, 18)
        p.setClipPath(path)
        w, h = self.width(), self.height()
        g = QLinearGradient(0, 0, w, h)
        for x, c in [(0, "#172630"), (0.54, "#16212e"), (1, "#28213f")]:
            g.setColorAt(x, QColor(c))
        p.fillPath(path, g)
        p.translate(w, 0)
        glow = QRadialGradient(-170, h * 0.62, 200)
        glow.setColorAt(0, QColor(54, 185, 236, 70))
        glow.setColorAt(1, QColor(50, 123, 240, 0))
        p.fillRect(-400, 0, 400, h, glow)
        for i in range(28):
            a = QPainterPath(QPointF(-540, h + 20))
            a.cubicTo(-370, h - 5 * i, -290, h + 48 + i, -190, 86 + i * 1.8)
            a.cubicTo(-95, 20 + 4 * i, -40, 6 * i, 12, 24 + i * 2)
            p.setPen(QPen(QColor(72 + i * 4, 201 - i * 3, 255, 80), 0.8))
            p.drawPath(a)
        p.translate(-156, h / 2)
        p.rotate(-10)
        for i in (2, 1, 0):
            p.save()
            p.translate(i * 24, -i * 3)
            p.rotate(i * 12)
            g = QLinearGradient(-60, -44, 60, 44)
            g.setColorAt(0, QColor(["#268aa1", "#375696", "#795ace"][i]))
            g.setColorAt(1, QColor("#17233b"))
            p.setBrush(g)
            p.setPen(QPen(QColor([CYAN, "#79abfc", PURPLE][i]), 1.5))
            p.drawRoundedRect(QRectF(-62, -45, 124, 90), 11, 11)
            if not i:
                p.setBrush(QColor("#88f6ff"))
                p.setPen(Qt.NoPen)
                p.drawEllipse(QPointF(25, -19), 8, 8)
                for x, y, c in [(22, -4, "#5892d0"), (-20, -14, "#62e1e9")]:
                    a = QPainterPath(QPointF(max(x - 50, -55), 33))
                    a.lineTo(x, y)
                    a.lineTo(min(55, x + 49), 33)
                    a.closeSubpath()
                    p.fillPath(a, QColor(c))
            p.restore()
        p.end()
