"""Crisp Lucide-style 24x24 stroke icons rendered natively via QPainter."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QIcon, QIconEngine, QPainter, QPainterPath, QPen, QPixmap

from ..paths import ASSETS_DIR


@lru_cache(maxsize=256)
def lucide_icon(name: str, color: str = "#F5F5F7", size: int = 16) -> QIcon:
    return QIcon(_LucideEngine(name, color, size))


def provider_icon(provider_id: str, resolved_theme: str = "light") -> QIcon:
    """Return a local 20x20 SVG brand icon for an AI provider, readable in Light and Dark themes."""
    suffix = "light" if resolved_theme == "light" else "dark"
    filename = {
        "gemini": "provider-gemini.svg",
        "openai": f"provider-openai-{suffix}.svg",
        "custom": f"provider-custom-{suffix}.svg",
    }.get(provider_id, f"provider-custom-{suffix}.svg")
    svg_path = ASSETS_DIR / "icons" / filename
    if svg_path.is_file():
        return QIcon(str(svg_path))
    return lucide_icon("globe", "#44546F" if resolved_theme == "light" else "#B6C2CF", 20)


class _LucideEngine(QIconEngine):
    def __init__(self, name: str, color: str, size: int) -> None:
        super().__init__()
        self.name, self.color, self.size = name, color, size

    def clone(self):
        return _LucideEngine(self.name, self.color, self.size)

    def availableSizes(self, mode=QIcon.Mode.Normal, state=QIcon.State.Off):
        return [QSize(self.size, self.size)]

    def paint(self, painter, rect, mode, state):
        painter.save()
        edge = min(rect.width(), rect.height())
        painter.translate(rect.x() + (rect.width() - edge) / 2, rect.y() + (rect.height() - edge) / 2)
        painter.scale(edge / 24, edge / 24)
        color = QColor(self.color)
        if mode == QIcon.Mode.Disabled:
            color.setAlphaF(color.alphaF() * .5)
        _draw_lucide(painter, self.name, color)
        painter.restore()

    def pixmap(self, size, mode, state):
        return self.scaledPixmap(size, mode, state, 1.0)

    def scaledPixmap(self, size, mode, state, scale):
        return _icon_pixmap(self.name, self.color, size.width(), size.height(), mode, scale)


@lru_cache(maxsize=512)
def _icon_pixmap(name, color, width, height, mode, scale):
    pixmap = QPixmap(QSize(width, height) * scale)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    _LucideEngine(name, color, min(width, height)).paint(painter, pixmap.rect(), mode, QIcon.State.Off)
    painter.end()
    pixmap.setDevicePixelRatio(scale)
    return pixmap


def _draw_lucide(painter: QPainter, name: str, color: QColor) -> None:
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    pen = QPen(color, 2.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if name == "play":
        path = QPainterPath()
        path.moveTo(6, 4)
        path.lineTo(19, 12)
        path.lineTo(6, 20)
        path.closeSubpath()
        painter.setBrush(QColor(color))
        painter.drawPath(path)
    elif name == "pause":
        painter.setBrush(QColor(color))
        painter.drawRoundedRect(QRectF(6, 4, 4, 16), 1, 1)
        painter.drawRoundedRect(QRectF(14, 4, 4, 16), 1, 1)
    elif name == "skip-back":
        painter.drawLine(QPointF(5, 5), QPointF(5, 19))
        path = QPainterPath()
        path.moveTo(19, 20)
        path.lineTo(9, 12)
        path.lineTo(19, 4)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "skip-forward":
        painter.drawLine(QPointF(19, 5), QPointF(19, 19))
        path = QPainterPath()
        path.moveTo(5, 4)
        path.lineTo(15, 12)
        path.lineTo(5, 20)
        path.closeSubpath()
        painter.drawPath(path)
    elif name in {"volume-2", "volume-x"}:
        path = QPainterPath()
        path.moveTo(11, 5)
        path.lineTo(6, 9)
        path.lineTo(2, 9)
        path.lineTo(2, 15)
        path.lineTo(6, 15)
        path.lineTo(11, 19)
        path.closeSubpath()
        painter.drawPath(path)
        if name == "volume-2":
            painter.drawArc(QRectF(12, 8.5, 5, 7), -55 * 16, 110 * 16)
            painter.drawArc(QRectF(14, 5.5, 7, 13), -55 * 16, 110 * 16)
        else:
            painter.drawLine(QPointF(16, 9), QPointF(22, 15))
            painter.drawLine(QPointF(22, 9), QPointF(16, 15))
    elif name == "maximize":
        for pts in (
            ((3, 8), (3, 3), (8, 3)),
            ((16, 3), (21, 3), (21, 8)),
            ((21, 16), (21, 21), (16, 21)),
            ((8, 21), (3, 21), (3, 16)),
        ):
            p = QPainterPath()
            p.moveTo(*pts[0]); p.lineTo(*pts[1]); p.lineTo(*pts[2])
            painter.drawPath(p)
    elif name == "minimize":
        for pts in (
            ((8, 3), (8, 8), (3, 8)),
            ((21, 8), (16, 8), (16, 3)),
            ((16, 21), (16, 16), (21, 16)),
            ((3, 16), (8, 16), (8, 21)),
        ):
            p = QPainterPath()
            p.moveTo(*pts[0]); p.lineTo(*pts[1]); p.lineTo(*pts[2])
            painter.drawPath(p)
    elif name == "plus":
        painter.drawLine(QPointF(12, 5), QPointF(12, 19))
        painter.drawLine(QPointF(5, 12), QPointF(19, 12))
    elif name == "send":
        path = QPainterPath()
        path.moveTo(22, 2)
        path.lineTo(15, 22)
        path.lineTo(11, 13)
        path.lineTo(2, 9)
        path.closeSubpath()
        painter.drawPath(path)
        painter.drawLine(QPointF(22, 2), QPointF(11, 13))
    elif name == "facebook":
        path = QPainterPath()
        path.moveTo(18, 2)
        path.lineTo(15, 2)
        path.cubicTo(11.5, 2, 9, 4.5, 9, 8)
        path.lineTo(9, 11)
        path.lineTo(6, 11)
        path.lineTo(6, 15)
        path.lineTo(9, 15)
        path.lineTo(9, 22)
        path.lineTo(13, 22)
        path.lineTo(13, 15)
        path.lineTo(17, 15)
        path.lineTo(18, 11)
        path.lineTo(13, 11)
        path.lineTo(13, 8)
        path.cubicTo(13, 6.8, 13.8, 6, 15, 6)
        path.lineTo(18, 6)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "user-round":
        painter.drawEllipse(QPointF(12, 8), 4, 4)
        path = QPainterPath()
        path.moveTo(4, 21)
        path.cubicTo(4, 13, 20, 13, 20, 21)
        painter.drawPath(path)
    elif name == "instagram":
        painter.drawRoundedRect(QRectF(3, 3, 18, 18), 5, 5)
        painter.drawEllipse(QPointF(12, 12), 4, 4)
        painter.drawPoint(QPointF(17.5, 6.5))
    elif name == "youtube":
        painter.drawRoundedRect(QRectF(2, 5, 20, 14), 4, 4)
        path = QPainterPath()
        path.moveTo(10, 9)
        path.lineTo(15, 12)
        path.lineTo(10, 15)
        path.closeSubpath()
        painter.drawPath(path)
    elif name == "music":
        painter.drawEllipse(QPointF(9, 17.5), 3.5, 3.5)
        path = QPainterPath()
        path.moveTo(12.5, 17.5)
        path.lineTo(12.5, 3)
        path.lineTo(19, 6)
        painter.drawPath(path)
    elif name == "calendar":
        painter.drawRoundedRect(QRectF(3, 5, 18, 16), 2, 2)
        painter.drawLine(QPointF(3, 10), QPointF(21, 10))
        painter.drawLine(QPointF(8, 3), QPointF(8, 7))
        painter.drawLine(QPointF(16, 3), QPointF(16, 7))
    elif name == "arrow-right":
        painter.drawLine(QPointF(4, 12), QPointF(20, 12))
        painter.drawLine(QPointF(14, 6), QPointF(20, 12))
        painter.drawLine(QPointF(20, 12), QPointF(14, 18))
    elif name == "list":
        for y in (6, 12, 18):
            painter.drawLine(QPointF(8, y), QPointF(21, y))
            painter.drawPoint(QPointF(3.5, y))
    elif name == "grid":
        for x in (3, 14):
            for y in (3, 14):
                painter.drawRoundedRect(QRectF(x, y, 7, 7), 1.5, 1.5)
    elif name == "search":
        painter.drawEllipse(QPointF(11, 11), 7, 7)
        painter.drawLine(QPointF(16.2, 16.2), QPointF(21, 21))
    elif name == "download":
        painter.drawLine(QPointF(12, 3), QPointF(12, 15))
        p = QPainterPath()
        p.moveTo(7, 10); p.lineTo(12, 15); p.lineTo(17, 10)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(21, 15); p2.lineTo(21, 19); p2.lineTo(3, 19); p2.lineTo(3, 15)
        painter.drawPath(p2)
    elif name == "more-horizontal":
        painter.setBrush(QColor(color))
        for x in (5, 12, 19):
            painter.drawEllipse(QPointF(x, 12), 1.3, 1.3)
    elif name == "external-link":
        p = QPainterPath()
        p.moveTo(18, 13); p.lineTo(18, 19); p.lineTo(5, 19); p.lineTo(5, 6); p.lineTo(11, 6)
        painter.drawPath(p)
        painter.drawLine(QPointF(15, 3), QPointF(21, 3))
        painter.drawLine(QPointF(21, 3), QPointF(21, 9))
        painter.drawLine(QPointF(10, 14), QPointF(21, 3))
    elif name == "folder-open":
        p = QPainterPath()
        p.moveTo(3, 7); p.lineTo(3, 19); p.lineTo(20, 19); p.lineTo(22, 11)
        p.lineTo(7, 11); p.lineTo(5, 19)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(3, 7); p2.lineTo(3, 5); p2.lineTo(9, 5); p2.lineTo(11, 7); p2.lineTo(19, 7); p2.lineTo(19, 11)
        painter.drawPath(p2)
    elif name == "refresh-cw":
        painter.drawArc(QRectF(4, 4, 16, 16), 35 * 16, 290 * 16)
        p = QPainterPath()
        p.moveTo(17, 3); p.lineTo(21, 7); p.lineTo(16, 9)
        painter.drawPath(p)
    elif name == "image":
        painter.drawRoundedRect(QRectF(3, 3, 18, 18), 2, 2)
        painter.drawEllipse(QPointF(8.5, 8.5), 1.5, 1.5)
        p = QPainterPath()
        p.moveTo(21, 15); p.lineTo(16, 10); p.lineTo(5, 21)
        painter.drawPath(p)
    elif name == "edit-3":
        painter.drawLine(QPointF(12, 20), QPointF(21, 20))
        p = QPainterPath()
        p.moveTo(16.5, 3.5); p.lineTo(20.5, 7.5); p.lineTo(7, 21); p.lineTo(3, 21); p.lineTo(3, 17)
        p.closeSubpath()
        painter.drawPath(p)
    elif name == "trash-2":
        painter.drawLine(QPointF(3, 6), QPointF(21, 6))
        painter.drawLine(QPointF(8, 6), QPointF(8, 4))
        painter.drawLine(QPointF(16, 6), QPointF(16, 4))
        painter.drawLine(QPointF(8, 4), QPointF(16, 4))
        p = QPainterPath()
        p.moveTo(5, 6); p.lineTo(6, 20); p.lineTo(18, 20); p.lineTo(19, 6)
        painter.drawPath(p)
        painter.drawLine(QPointF(10, 11), QPointF(10, 16))
        painter.drawLine(QPointF(14, 11), QPointF(14, 16))
    elif name == "chevron-down":
        p = QPainterPath()
        p.moveTo(6, 9); p.lineTo(12, 15); p.lineTo(18, 9)
        painter.drawPath(p)
    elif name == "chevron-left":
        p = QPainterPath()
        p.moveTo(15, 6); p.lineTo(9, 12); p.lineTo(15, 18)
        painter.drawPath(p)
    elif name == "chevron-right":
        p = QPainterPath()
        p.moveTo(9, 6); p.lineTo(15, 12); p.lineTo(9, 18)
        painter.drawPath(p)
    elif name == "arrow-up":
        painter.drawLine(QPointF(12, 19), QPointF(12, 5))
        p = QPainterPath()
        p.moveTo(6, 11); p.lineTo(12, 5); p.lineTo(18, 11)
        painter.drawPath(p)
    elif name == "arrow-down":
        painter.drawLine(QPointF(12, 5), QPointF(12, 19))
        p = QPainterPath()
        p.moveTo(6, 13); p.lineTo(12, 19); p.lineTo(18, 13)
        painter.drawPath(p)
    elif name == "film":
        painter.drawRoundedRect(QRectF(3, 4, 18, 16), 2, 2)
        painter.drawLine(QPointF(7, 4), QPointF(7, 20))
        painter.drawLine(QPointF(17, 4), QPointF(17, 20))
        painter.drawLine(QPointF(3, 9), QPointF(7, 9))
        painter.drawLine(QPointF(3, 15), QPointF(7, 15))
        painter.drawLine(QPointF(17, 9), QPointF(21, 9))
        painter.drawLine(QPointF(17, 15), QPointF(21, 15))
    elif name == "globe":
        painter.drawEllipse(QPointF(12, 12), 9, 9)
        painter.drawEllipse(QPointF(12, 12), 4, 9)
        painter.drawLine(QPointF(3, 12), QPointF(21, 12))
    elif name == "x":
        painter.drawLine(QPointF(6, 6), QPointF(18, 18))
        painter.drawLine(QPointF(18, 6), QPointF(6, 18))
    elif name == "alert-circle":
        painter.drawEllipse(QPointF(12, 12), 9, 9)
        painter.drawLine(QPointF(12, 8), QPointF(12, 13))
        painter.drawPoint(QPointF(12, 16.5))
    elif name == "check":
        p = QPainterPath()
        p.moveTo(5, 13); p.lineTo(9.5, 17.5); p.lineTo(19, 7)
        painter.drawPath(p)
    elif name == "clock":
        painter.drawEllipse(QPointF(12, 12), 9, 9)
        p = QPainterPath()
        p.moveTo(12, 7); p.lineTo(12, 12); p.lineTo(15.5, 14)
        painter.drawPath(p)
    elif name == "sun":
        painter.drawEllipse(QPointF(12, 12), 4, 4)
        for p1, p2 in (
            ((12, 2), (12, 4)), ((12, 20), (12, 22)),
            ((2, 12), (4, 12)), ((20, 12), (22, 12)),
            ((4.9, 4.9), (6.3, 6.3)), ((17.7, 17.7), (19.1, 19.1)),
            ((4.9, 19.1), (6.3, 17.7)), ((17.7, 6.3), (19.1, 4.9)),
        ):
            painter.drawLine(QPointF(*p1), QPointF(*p2))
    elif name == "moon":
        p = QPainterPath()
        p.moveTo(20, 14.5)
        p.cubicTo(18.6, 15.1, 17.1, 15.4, 15.5, 15.4)
        p.cubicTo(11.1, 15.4, 7.6, 11.9, 7.6, 7.5)
        p.cubicTo(7.6, 6.0, 8.0, 4.6, 8.7, 3.4)
        p.cubicTo(5.3, 4.8, 3.0, 8.1, 3.0, 12.0)
        p.cubicTo(3.0, 17.0, 7.0, 21.0, 12.0, 21.0)
        p.cubicTo(15.7, 21.0, 18.8, 18.7, 20.0, 14.5)
        p.closeSubpath()
        painter.drawPath(p)
    elif name == "monitor":
        painter.drawRoundedRect(QRectF(2.5, 3.5, 19, 13), 2, 2)
        painter.drawLine(QPointF(8, 20.5), QPointF(16, 20.5))
        painter.drawLine(QPointF(12, 16.5), QPointF(12, 20.5))
    elif name == "chevron-up":
        p = QPainterPath()
        p.moveTo(6, 15); p.lineTo(12, 9); p.lineTo(18, 15)
        painter.drawPath(p)
    elif name == "layout-dashboard":
        painter.drawRoundedRect(QRectF(3, 3, 7, 9), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(14, 3, 7, 5), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(14, 12, 7, 9), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(3, 16, 7, 5), 1.5, 1.5)
    elif name == "square-plus":
        painter.drawRoundedRect(QRectF(3, 3, 18, 18), 3, 3)
        painter.drawLine(QPointF(8, 12), QPointF(16, 12))
        painter.drawLine(QPointF(12, 8), QPointF(12, 16))
    elif name == "list-video":
        painter.drawLine(QPointF(3, 6), QPointF(14, 6))
        painter.drawLine(QPointF(3, 12), QPointF(11, 12))
        painter.drawLine(QPointF(3, 18), QPointF(11, 18))
        p = QPainterPath()
        p.moveTo(15, 12)
        p.lineTo(21, 15.5)
        p.lineTo(15, 19)
        p.closeSubpath()
        painter.drawPath(p)
    elif name == "clapperboard":
        painter.drawRoundedRect(QRectF(3, 4, 18, 16), 2, 2)
        painter.drawLine(QPointF(3, 10), QPointF(21, 10))
        painter.drawLine(QPointF(7.5, 4), QPointF(10.5, 10))
        painter.drawLine(QPointF(13.5, 4), QPointF(16.5, 10))
    elif name == "captions":
        painter.drawRoundedRect(QRectF(3, 5, 18, 14), 2.5, 2.5)
        painter.drawLine(QPointF(7, 11), QPointF(11, 11))
        painter.drawLine(QPointF(14, 11), QPointF(17, 11))
        painter.drawLine(QPointF(7, 15), QPointF(9.5, 15))
        painter.drawLine(QPointF(12.5, 15), QPointF(17, 15))
    elif name == "settings":
        painter.drawEllipse(QPointF(12, 12), 3.2, 3.2)
        import math
        for angle_deg in range(0, 360, 45):
            rad = math.radians(angle_deg)
            x1 = 12.0 + math.cos(rad) * 6.5
            y1 = 12.0 + math.sin(rad) * 6.5
            x2 = 12.0 + math.cos(rad) * 9.0
            y2 = 12.0 + math.sin(rad) * 9.0
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        painter.drawEllipse(QPointF(12, 12), 6.5, 6.5)
    elif name == "zap":
        p = QPainterPath()
        p.moveTo(13, 2); p.lineTo(3, 14); p.lineTo(12, 14); p.lineTo(11, 22); p.lineTo(21, 10); p.lineTo(12, 10)
        p.closeSubpath()
        painter.drawPath(p)
    elif name == "brain":
        p = QPainterPath()
        p.moveTo(12, 5)
        p.cubicTo(11, 1, 5, 2, 5, 6)
        p.cubicTo(2, 7, 2, 11, 3.5, 12)
        p.cubicTo(1, 15, 4, 19, 6, 18.5)
        p.cubicTo(7, 23, 12, 22, 12, 18)
        p.cubicTo(12, 22, 17, 23, 18, 18.5)
        p.cubicTo(20, 19, 23, 15, 20.5, 12)
        p.cubicTo(22, 11, 22, 7, 19, 6)
        p.cubicTo(19, 2, 13, 1, 12, 5)
        p.lineTo(12, 18)
        p.moveTo(3.5, 12)
        p.quadTo(6, 11, 8, 13)
        p.moveTo(20.5, 12)
        p.quadTo(18, 11, 16, 13)
        painter.drawPath(p)
    elif name == "chart-no-axes-column":
        for x, y in ((5, 16), (12, 10), (19, 4)):
            painter.drawLine(QPointF(x, 20), QPointF(x, y))
    elif name == "layers":
        p = QPainterPath(QPointF(12, 3))
        p.lineTo(22, 8)
        p.lineTo(12, 13)
        p.lineTo(2, 8)
        p.closeSubpath()
        for y in (12, 16):
            p.moveTo(2, y)
            p.lineTo(12, y + 5)
            p.lineTo(22, y)
        painter.drawPath(p)
    elif name == "scale":
        painter.drawLine(QPointF(12, 3), QPointF(12, 21))
        painter.drawLine(QPointF(8, 21), QPointF(16, 21))
        painter.drawLine(QPointF(5, 7), QPointF(19, 7))
        for cx in (5, 19):
            p = QPainterPath()
            p.moveTo(cx, 7); p.lineTo(cx - 2.5, 14); p.lineTo(cx + 2.5, 14); p.closeSubpath()
            painter.drawPath(p)
    elif name == "audio-lines":
        for x, y1, y2 in ((4, 10, 14), (8, 6, 18), (12, 3, 21), (16, 7, 17), (20, 10, 14)):
            painter.drawLine(QPointF(x, y1), QPointF(x, y2))
    elif name == "cpu":
        painter.drawRoundedRect(QRectF(6, 6, 12, 12), 2, 2)
        painter.drawRoundedRect(QRectF(9.5, 9.5, 5, 5), 1, 1)
        for pos in (9, 15):
            painter.drawLine(QPointF(pos, 2), QPointF(pos, 6))
            painter.drawLine(QPointF(pos, 18), QPointF(pos, 22))
            painter.drawLine(QPointF(2, pos), QPointF(6, pos))
            painter.drawLine(QPointF(18, pos), QPointF(22, pos))
    elif name == "gpu":
        painter.drawRoundedRect(QRectF(3, 6, 18, 12), 2, 2)
        painter.drawLine(QPointF(2, 9), QPointF(3, 9))
        painter.drawLine(QPointF(2, 15), QPointF(3, 15))
        painter.drawLine(QPointF(7, 18), QPointF(7, 20))
        painter.drawLine(QPointF(12, 18), QPointF(12, 20))
        painter.drawEllipse(QPointF(9, 12), 2.5, 2.5)
        painter.drawEllipse(QPointF(16, 12), 2.5, 2.5)
    elif name == "sliders-horizontal":
        for y, knob_x in ((6, 14), (12, 8), (18, 16)):
            painter.drawLine(QPointF(3, y), QPointF(knob_x - 2, y))
            painter.drawLine(QPointF(knob_x + 2, y), QPointF(21, y))
            painter.drawLine(QPointF(knob_x, y - 2.2), QPointF(knob_x, y + 2.2))
    elif name == "hard-drive":
        painter.drawRoundedRect(QRectF(3, 5, 18, 14), 2.5, 2.5)
        painter.drawLine(QPointF(3, 13), QPointF(21, 13))
        painter.drawPoint(QPointF(7, 16))
        painter.drawPoint(QPointF(10.5, 16))
    elif name == "smartphone":
        painter.drawRoundedRect(QRectF(6.5, 2.5, 11, 19), 2, 2)
        painter.drawPoint(QPointF(12, 18))
    elif name == "square":
        painter.drawRoundedRect(QRectF(4, 4, 16, 16), 2, 2)
    elif name == "database":
        painter.drawEllipse(QRectF(4, 3.5, 16, 5))
        p = QPainterPath()
        p.moveTo(4, 6); p.lineTo(4, 18)
        p.moveTo(20, 6); p.lineTo(20, 18)
        painter.drawPath(p)
        painter.drawArc(QRectF(4, 9.5, 16, 5), 180 * 16, 180 * 16)
        painter.drawArc(QRectF(4, 15.5, 16, 5), 180 * 16, 180 * 16)
    elif name == "info":
        painter.drawEllipse(QPointF(12, 12), 9, 9)
        painter.drawLine(QPointF(12, 11), QPointF(12, 16))
        painter.drawPoint(QPointF(12, 8))
    elif name == "check-circle":
        painter.drawEllipse(QPointF(12, 12), 9, 9)
        p = QPainterPath()
        p.moveTo(8.5, 12.5); p.lineTo(11, 15); p.lineTo(16, 9.5)
        painter.drawPath(p)
    elif name == "sparkles":
        p = QPainterPath()
        p.moveTo(12, 3); p.lineTo(13.8, 9.2); p.lineTo(20, 11); p.lineTo(13.8, 12.8); p.lineTo(12, 19)
        p.lineTo(10.2, 12.8); p.lineTo(4, 11); p.lineTo(10.2, 9.2); p.closeSubpath()
        painter.drawPath(p)
    elif name == "crop":
        p = QPainterPath()
        p.moveTo(6, 2); p.lineTo(6, 16); p.lineTo(20, 16)
        p.moveTo(2, 6); p.lineTo(16, 6); p.lineTo(16, 20)
        painter.drawPath(p)
    elif name == "leaf":
        p = QPainterPath()
        p.moveTo(11, 20)
        p.cubicTo(4, 20, 4, 13, 4, 13)
        p.cubicTo(4, 6, 13, 4, 20, 4)
        p.cubicTo(20, 11, 18, 20, 11, 20)
        painter.drawPath(p)
        p2 = QPainterPath()
        p2.moveTo(4, 20)
        p2.cubicTo(7, 17, 11, 13, 15, 9)
        painter.drawPath(p2)
    elif name == "shield-check":
        p = QPainterPath()
        p.moveTo(12, 3)
        p.lineTo(19, 6)
        p.lineTo(19, 12)
        p.cubicTo(19, 16.5, 16, 19.5, 12, 21)
        p.cubicTo(8, 19.5, 5, 16.5, 5, 12)
        p.lineTo(5, 6)
        p.closeSubpath()
        painter.drawPath(p)
        chk = QPainterPath()
        chk.moveTo(9, 12.2); chk.lineTo(11.2, 14.4); chk.lineTo(15.5, 10)
        painter.drawPath(chk)
    elif name == "activity":
        p = QPainterPath()
        p.moveTo(3, 12); p.lineTo(7, 12); p.lineTo(9.8, 5.5); p.lineTo(14.2, 18.5); p.lineTo(17, 12); p.lineTo(21, 12)
        painter.drawPath(p)
