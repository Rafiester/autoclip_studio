"""Reversible Windows-only vector typography rendering using QTextLayout, QGlyphRun, and QRawFont."""
from __future__ import annotations

import sys
from functools import lru_cache

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QPainter,
    QPainterPath,
    QPalette,
    QRawFont,
    QTextLayout,
    QTextOption,
)
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QProxyStyle,
    QStyle,
    QStyledItemDelegate,
    QStyleFactory,
    QStyleOption,
    QStyleOptionViewItem,
    QWidget,
)

VECTOR_TEXT_ACTIVE: bool = sys.platform == "win32"

_VECTOR_STYLE_ATTR = "_autoclip_vector_style_installed"
_VECTOR_PROXY_REF_ATTR = "_autoclip_vector_proxy_ref"
_VECTOR_BASE_STYLE_ATTR = "_autoclip_vector_base_style_name"

_MONOSPACE_FAMILIES = frozenset({"consolas", "menlo", "courier new", "monospace"})
_MNEMONIC_FLAGS = int(Qt.TextFlag.TextShowMnemonic) | int(Qt.TextFlag.TextHideMnemonic)
_ALIGN_MASK = int(
    Qt.AlignmentFlag.AlignLeft
    | Qt.AlignmentFlag.AlignRight
    | Qt.AlignmentFlag.AlignHCenter
    | Qt.AlignmentFlag.AlignJustify
    | Qt.AlignmentFlag.AlignTop
    | Qt.AlignmentFlag.AlignBottom
    | Qt.AlignmentFlag.AlignVCenter
)

_GLYPH_PATH_CACHE: dict[tuple[str, str, float, int], QPainterPath] = {}


def is_monospace_font(font: QFont) -> bool:
    """Return True when the font is monospace/fixed-pitch and should stay on native rendering."""
    if font.fixedPitch():
        return True
    family = font.family().strip().strip('"').strip("'").lower()
    return family in _MONOSPACE_FAMILIES


def strip_mnemonics(text: str) -> str:
    """Convert Qt mnemonic strings ('&&' -> '&', '&X' -> 'X', '& ' -> '& ') for display."""
    if "&" not in text:
        return text
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "&" and i + 1 < n:
            nxt = text[i + 1]
            if nxt == "&":
                out.append("&")
                i += 2
                continue
            if nxt.isspace():
                out.append("&")
                i += 1
                continue
            out.append(nxt)
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def unhinted_font_metrics(font: QFont) -> QFontMetricsF:
    """Return floating-point metrics matching the unquantized vector shaping font."""
    shaped = QFont(font)
    if VECTOR_TEXT_ACTIVE:
        shaped.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    return QFontMetricsF(shaped)


def elided_vector_text(
    font: QFont,
    text: str,
    mode: Qt.TextElideMode,
    width: float,
) -> str:
    """Elide text using the same unquantized advance metrics used by draw_vector_text."""
    if width <= 0 or not text:
        return ""
    if not VECTOR_TEXT_ACTIVE:
        return QFontMetrics(font).elidedText(text, mode, int(width))
    return unhinted_font_metrics(font).elidedText(text, mode, float(width))


def _glyph_outline(raw_font: QRawFont, glyph_index: int) -> QPainterPath:
    """Return the cached logical-coordinate outline path for a single glyph."""
    key = (
        raw_font.familyName(),
        raw_font.styleName(),
        round(raw_font.pixelSize(), 2),
        int(glyph_index),
    )
    cached = _GLYPH_PATH_CACHE.get(key)
    if cached is not None:
        return cached
    if len(_GLYPH_PATH_CACHE) >= 4096:
        _GLYPH_PATH_CACHE.clear()
    path = raw_font.pathForGlyph(glyph_index)
    _GLYPH_PATH_CACHE[key] = path
    return path


@lru_cache(maxsize=1024)
def _build_laid_out_path(
    text: str,
    font_key: str,
    width_tenths: int,
    alignment_int: int,
    word_wrap: bool,
    dpr_hundredths: int,
) -> tuple[QPainterPath, float, float]:
    """Shape text with QTextLayout/QGlyphRun and build a path anchored at line 0's baseline (y=0)."""
    font = QFont()
    font.fromString(font_key)
    # Unquantized design metrics eliminate horizontal GDI hinting jitter while preserving Poppins weights.
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)

    normalized = text.replace("\r\n", "\u2028").replace("\n", "\u2028")
    alignment = Qt.AlignmentFlag(alignment_int)
    option = QTextOption(alignment)
    option.setWrapMode(
        QTextOption.WrapMode.WordWrap if word_wrap else QTextOption.WrapMode.NoWrap
    )

    avail_w = max(0.0, width_tenths / 10.0)
    dpr = max(1.0, dpr_hundredths / 100.0)

    layout = QTextLayout(normalized, font)
    layout.setTextOption(option)
    layout.beginLayout()

    first_ascent = 0.0
    prev_baseline = 0.0
    prev_descent = 0.0
    prev_leading = 0.0
    line_idx = 0

    while True:
        line = layout.createLine()
        if not line.isValid():
            break
        line.setLineWidth(avail_w)
        asc = line.ascent()
        desc = line.descent()
        lead = max(0.0, line.leading())
        if line_idx == 0:
            first_ascent = asc
            cur_baseline = 0.0
        else:
            raw_step = prev_descent + prev_leading + asc
            # Quantize multi-line baseline intervals to physical pixels so every wrapped line stays crisp.
            cur_baseline = prev_baseline + (round(raw_step * dpr) / dpr)
        line.setPosition(QPointF(0.0, cur_baseline - asc))
        prev_baseline = cur_baseline
        prev_descent = desc
        prev_leading = lead
        line_idx += 1

    layout.endLayout()

    combined = QPainterPath()
    if line_idx == 0:
        return combined, 0.0, 0.0

    combined.setFillRule(Qt.FillRule.WindingFill)
    for run in layout.glyphRuns():
        raw_font = run.rawFont()
        if not raw_font.isValid():
            continue
        for glyph_idx, pos in zip(run.glyphIndexes(), run.positions()):
            glyph_path = _glyph_outline(raw_font, glyph_idx)
            if not glyph_path.isEmpty():
                combined.addPath(glyph_path.translated(pos.x(), pos.y()))

    # Optical bounds exclude trailing inter-line leading below the final line for accurate centering.
    bottom_extent = prev_baseline + prev_descent
    return combined, first_ascent, bottom_extent


def _painter_dpr_hundredths(painter: QPainter) -> int:
    device = painter.device()
    dpr = device.devicePixelRatioF() if device is not None else 1.0
    if dpr <= 0.0:
        dpr = 1.0
    return int(round(dpr * 100.0))


def _snap_baseline_to_device_pixel(painter: QPainter, x: float, baseline_y: float) -> float:
    """Snap logical baseline_y to the nearest integer physical pixel row on non-rotated surfaces."""
    ct = painter.combinedTransform()
    if ct.m12() != 0.0 or ct.m21() != 0.0 or not ct.isInvertible():
        return baseline_y
    dev_pt = ct.map(QPointF(x, baseline_y))
    dev_pt.setY(float(round(dev_pt.y())))
    inv_ct, ok = ct.inverted()
    if not ok:
        return baseline_y
    return inv_ct.map(dev_pt).y()


def draw_vector_text(
    painter: QPainter,
    rect: QRectF | QRect,
    alignment: Qt.AlignmentFlag | int,
    text: str,
    *,
    color: QColor | None = None,
    word_wrap: bool = False,
) -> None:
    """Render text as antialiased vector outlines on Windows, or native drawText elsewhere."""
    rect_f = QRectF(rect)
    if not text or rect_f.width() <= 0.0 or rect_f.height() <= 0.0:
        return

    align_flag = Qt.AlignmentFlag(int(alignment) & _ALIGN_MASK)
    if not (align_flag & Qt.AlignmentFlag.AlignHorizontal_Mask):
        align_flag |= Qt.AlignmentFlag.AlignLeft
    if not (align_flag & Qt.AlignmentFlag.AlignVertical_Mask):
        align_flag |= Qt.AlignmentFlag.AlignTop

    if not VECTOR_TEXT_ACTIVE:
        flags = int(align_flag) | (int(Qt.TextFlag.TextWordWrap) if word_wrap else 0)
        if color is not None:
            painter.save()
            painter.setPen(color)
            painter.drawText(rect_f, flags, text)
            painter.restore()
        else:
            painter.drawText(rect_f, flags, text)
        return

    fill_color = color if color is not None else painter.pen().color()
    if fill_color.alpha() == 0:
        return

    width_tenths = int(round(rect_f.width() * 10.0))
    dpr_hundredths = _painter_dpr_hundredths(painter)
    path, top_extent, bottom_extent = _build_laid_out_path(
        text,
        painter.font().toString(),
        width_tenths,
        int(align_flag),
        word_wrap,
        dpr_hundredths,
    )
    if path.isEmpty():
        return

    optical_h = top_extent + bottom_extent
    if align_flag & Qt.AlignmentFlag.AlignVCenter:
        baseline_y = rect_f.top() + (rect_f.height() - optical_h) * 0.5 + top_extent
    elif align_flag & Qt.AlignmentFlag.AlignBottom:
        baseline_y = rect_f.bottom() - bottom_extent
    else:
        baseline_y = rect_f.top() + top_extent

    baseline_y = _snap_baseline_to_device_pixel(painter, rect_f.left(), baseline_y)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.translate(rect_f.left(), baseline_y)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(fill_color)
    painter.drawPath(path)
    painter.restore()


class VectorTextProxyStyle(QProxyStyle):
    """Application proxy style routing non-editable QStyle item text through draw_vector_text."""

    def drawItemText(
        self,
        painter: QPainter,
        rect: QRect,
        flags: int,
        pal: QPalette,
        enabled: bool,
        text: str,
        textRole: QPalette.ColorRole = QPalette.ColorRole.NoRole,
    ) -> None:
        if (
            not VECTOR_TEXT_ACTIVE
            or not text
            or rect.width() <= 0
            or rect.height() <= 0
            or is_monospace_font(painter.font())
        ):
            super().drawItemText(painter, rect, flags, pal, enabled, text, textRole)
            return

        display_text = strip_mnemonics(text) if (flags & _MNEMONIC_FLAGS) else text
        if flags & int(Qt.TextFlag.TextSingleLine):
            display_text = display_text.replace("\r\n", " ").replace("\n", " ").replace("\t", " ")
        if not display_text:
            return

        if textRole != QPalette.ColorRole.NoRole:
            group = QPalette.ColorGroup.Active if enabled else QPalette.ColorGroup.Disabled
            color = pal.color(group, textRole)
        else:
            color = painter.pen().color()

        word_wrap = bool(flags & int(Qt.TextFlag.TextWordWrap))
        draw_vector_text(
            painter,
            QRectF(rect),
            flags,
            display_text,
            color=color,
            word_wrap=word_wrap,
        )


class VectorItemDelegate(QStyledItemDelegate):
    """Item-view delegate painting QSS item chrome natively and item text via draw_vector_text."""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        if not VECTOR_TEXT_ACTIVE:
            super().paint(painter, option, index)
            return

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)
        if not opt.text or is_monospace_font(opt.font):
            super().paint(painter, option, index)
            return

        widget = opt.widget
        style = widget.style() if widget is not None else QApplication.style()
        text_rect = style.subElementRect(QStyle.SubElement.SE_ItemViewItemText, opt, widget)

        chrome_opt = QStyleOptionViewItem(opt)
        chrome_opt.text = ""
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, chrome_opt, painter, widget)

        is_enabled = bool(opt.state & QStyle.StateFlag.State_Enabled)
        group = QPalette.ColorGroup.Active if is_enabled else QPalette.ColorGroup.Disabled
        role = (
            QPalette.ColorRole.HighlightedText
            if (opt.state & QStyle.StateFlag.State_Selected)
            else QPalette.ColorRole.Text
        )
        # Prefer explicit QSS/palette text color resolved on opt.palette
        color = opt.palette.color(group, role)
        if not color.isValid() or (opt.state & QStyle.StateFlag.State_Selected):
            # In AutoClip Studio QListWidget QSS, selected items keep text_primary on brand_tint
            primary = opt.palette.color(group, QPalette.ColorRole.WindowText)
            if primary.isValid():
                color = primary

        word_wrap = bool(opt.features & QStyleOptionViewItem.ViewItemFeature.WrapText)
        padded_rect = QRectF(text_rect).adjusted(4.0, 0.0, -4.0, 0.0)

        painter.save()
        painter.setFont(opt.font)
        draw_vector_text(
            painter,
            padded_rect,
            opt.displayAlignment,
            opt.text,
            color=color,
            word_wrap=word_wrap,
        )
        painter.restore()


def install_vector_text_style(app: QApplication) -> None:
    """Idempotently install VectorTextProxyStyle beneath QApplication's stylesheet style on Windows."""
    if not VECTOR_TEXT_ACTIVE or app is None:
        return
    if getattr(app, _VECTOR_STYLE_ATTR, False):
        return

    existing_qss = app.styleSheet()
    if existing_qss:
        app.setStyleSheet("")

    current_style = app.style()
    base_name = current_style.objectName() if current_style is not None else ""
    base_style = QStyleFactory.create(base_name) if base_name else None
    proxy = VectorTextProxyStyle(base_style) if base_style is not None else VectorTextProxyStyle()

    setattr(app, _VECTOR_BASE_STYLE_ATTR, base_name)
    setattr(app, _VECTOR_PROXY_REF_ATTR, proxy)
    setattr(app, _VECTOR_STYLE_ATTR, True)
    app.setStyle(proxy)

    if existing_qss:
        app.setStyleSheet(existing_qss)


def uninstall_vector_text_style(app: QApplication) -> None:
    """Cleanly restore the native QApplication base style if vector typography is disabled."""
    if app is None or not getattr(app, _VECTOR_STYLE_ATTR, False):
        return
    existing_qss = app.styleSheet()
    if existing_qss:
        app.setStyleSheet("")
    base_name = getattr(app, _VECTOR_BASE_STYLE_ATTR, "") or "windowsvista"
    restored = QStyleFactory.create(base_name)
    if restored is not None:
        app.setStyle(restored)
    setattr(app, _VECTOR_STYLE_ATTR, False)
    setattr(app, _VECTOR_PROXY_REF_ATTR, None)
    if existing_qss:
        app.setStyleSheet(existing_qss)


class VectorLabel(QLabel):
    """QLabel subclass preserving compatibility with direct or global vector text rendering."""

    def __init__(
        self,
        text: str = "",
        parent: QWidget | None = None,
        *,
        objectName: str = "",
        wordWrap: bool = False,
    ) -> None:
        super().__init__(text, parent)
        if objectName:
            self.setObjectName(objectName)
        if wordWrap:
            self.setWordWrap(True)

    def paintEvent(self, event) -> None:
        app = QApplication.instance()
        if (
            not VECTOR_TEXT_ACTIVE
            or (app is not None and getattr(app, _VECTOR_STYLE_ATTR, False))
            or (self.pixmap() is not None and not self.pixmap().isNull())
            or self.textFormat() == Qt.TextFormat.RichText
        ):
            super().paintEvent(event)
            return

        painter = QPainter(self)
        if self.testAttribute(Qt.WidgetAttribute.WA_StyledBackground):
            opt = QStyleOption()
            opt.initFrom(self)
            self.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, opt, painter, self)

        txt = self.text()
        if not txt:
            painter.end()
            return

        cr = QRectF(self.contentsRect())
        margin = self.margin()
        if margin:
            cr = cr.adjusted(margin, margin, -margin, -margin)

        indent = self.indent()
        if indent > 0:
            align = self.alignment()
            if align & Qt.AlignmentFlag.AlignLeft:
                cr.setLeft(cr.left() + indent)
            elif align & Qt.AlignmentFlag.AlignRight:
                cr.setRight(cr.right() - indent)

        group = (
            QPalette.ColorGroup.Normal
            if self.isEnabled()
            else QPalette.ColorGroup.Disabled
        )
        fg = self.palette().color(group, self.foregroundRole())
        painter.setFont(self.font())
        draw_vector_text(
            painter,
            cr,
            self.alignment(),
            txt,
            color=fg,
            word_wrap=self.wordWrap(),
        )
        painter.end()
