"""Programmatic crisp Classic IDM-style high-DPI icons using QPainter."""

from __future__ import annotations

from pathlib import Path
from typing import Dict

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIcon,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)

_ICON_CACHE: Dict[str, QIcon] = {}


def _make_canvas(size: int = 64) -> tuple[QPixmap, QPainter]:
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    return pm, p


def get_app_icon() -> QIcon:
    key = "__app_icon__"
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    from core.extension_installer import get_bundled_resource

    asset = get_bundled_resource("assets/app_icon.png")
    if asset.exists():
        ic = QIcon(str(asset))
        _ICON_CACHE[key] = ic
        return ic
    return get_toolbar_icon("add_url")


def _glossy_grad(y0: float, y1: float, c_top: str, c_mid: str, c_bot: str) -> QLinearGradient:
    g = QLinearGradient(0, y0, 0, y1)
    g.setColorAt(0.0, QColor(c_top))
    g.setColorAt(0.5, QColor(c_mid))
    g.setColorAt(1.0, QColor(c_bot))
    return g


def get_toolbar_icon(name: str) -> QIcon:
    """Return crisp Classic IDM 3D/glossy toolbar icons."""
    key = f"tb_{name}"
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]

    pm, p = _make_canvas(64)

    if name == "add_url":
        # Classic IDM: Blue globe + big glossy green Plus (+)
        grad = QRadialGradient(22, 20, 26)
        grad.setColorAt(0.0, QColor("#7CC8FF"))
        grad.setColorAt(1.0, QColor("#145BB5"))
        p.setBrush(grad)
        p.setPen(QPen(QColor("#0D3E82"), 2))
        p.drawEllipse(6, 10, 42, 42)
        p.setPen(QPen(QColor(255, 255, 255, 130), 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(17, 10, 20, 42)
        p.drawLine(6, 31, 48, 31)
        p.drawArc(8, 16, 38, 14, 200 * 16, 140 * 16)
        # Green glossy plus badge
        pg = _glossy_grad(24, 58, "#8EF06E", "#2DB82A", "#197E18")
        p.setBrush(pg)
        p.setPen(QPen(QColor("#115910"), 2))
        plus = QPainterPath()
        plus.addRoundedRect(QRectF(39, 26, 10, 32), 2, 2)
        plus.addRoundedRect(QRectF(28, 37, 32, 10), 2, 2)
        p.drawPath(plus.simplified())

    elif name == "resume":
        # Vibrant glossy green Play triangle
        poly = QPolygonF([QPointF(14, 10), QPointF(54, 32), QPointF(14, 54)])
        p.setBrush(_glossy_grad(10, 54, "#92F274", "#2CC02A", "#157C14"))
        p.setPen(QPen(QColor("#115C10"), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolygon(poly)
        # Inner shine
        shine = QPolygonF([QPointF(18, 16), QPointF(44, 30), QPointF(18, 32)])
        p.setBrush(QColor(255, 255, 255, 80))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(shine)

    elif name == "stop":
        # Glossy red Stop square
        p.setBrush(_glossy_grad(12, 52, "#FF8A80", "#E52B25", "#A5120D"))
        p.setPen(QPen(QColor("#7D0B08"), 2.5))
        p.drawRoundedRect(13, 13, 38, 38, 5, 5)
        p.setBrush(QColor(255, 255, 255, 70))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(16, 16, 32, 14, 3, 3)

    elif name == "stop_all":
        # Double overlapping glossy red Stop squares
        for dx, dy in ((0, 0), (14, 14)):
            p.setBrush(_glossy_grad(8 + dy, 38 + dy, "#FF8A80", "#E52B25", "#A5120D"))
            p.setPen(QPen(QColor("#7D0B08"), 2.2))
            p.drawRoundedRect(10 + dx, 10 + dy, 30, 30, 4, 4)
            p.setBrush(QColor(255, 255, 255, 65))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawRoundedRect(13 + dx, 13 + dy, 24, 10, 2, 2)

    elif name == "delete":
        # Classic bold red X cross
        p.setPen(QPen(QColor("#8C120E"), 12, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(15, 15, 49, 49)
        p.drawLine(49, 15, 15, 49)
        p.setPen(QPen(QColor("#EE3124"), 8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(15, 15, 49, 49)
        p.drawLine(49, 15, 15, 49)
        p.setPen(QPen(QColor(255, 185, 180, 140), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(16, 14, 48, 46)

    elif name == "delete_completed":
        # Document list with green checks + red X badge
        p.setBrush(_glossy_grad(8, 54, "#FFFFFF", "#EEF4FC", "#D5E2F2"))
        p.setPen(QPen(QColor("#5C7EA8"), 2))
        p.drawRoundedRect(8, 8, 36, 46, 4, 4)
        p.setPen(QPen(QColor("#2A9D28"), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for yy in (18, 29, 40):
            p.drawLine(14, yy, 18, yy + 3)
            p.drawLine(18, yy + 3, 24, yy - 4)
            p.setPen(QPen(QColor("#6B829E"), 2.2))
            p.drawLine(28, yy, 39, yy)
            p.setPen(QPen(QColor("#2A9D28"), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        # Red X badge
        p.setBrush(QColor("#E52B25"))
        p.setPen(QPen(QColor("#FFFFFF"), 2))
        p.drawEllipse(34, 34, 24, 24)
        p.setPen(QPen(QColor("#FFFFFF"), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(41, 41, 51, 51)
        p.drawLine(51, 41, 41, 51)

    elif name == "options":
        # Classic metallic blue/silver gear cogwheel
        import math

        cx, cy = 32, 32
        path = QPainterPath()
        teeth = 8
        r_out, r_in = 25, 18
        pts = []
        for i in range(teeth * 2):
            ang = (i * math.pi) / teeth
            r = r_out if i % 2 == 0 else r_in
            a1 = ang - 0.14
            a2 = ang + 0.14
            pts.append(QPointF(cx + r * math.cos(a1), cy + r * math.sin(a1)))
            pts.append(QPointF(cx + r * math.cos(a2), cy + r * math.sin(a2)))
        poly = QPolygonF(pts)
        p.setBrush(_glossy_grad(7, 57, "#A6CEFA", "#397AC4", "#1B4E8A"))
        p.setPen(QPen(QColor("#143B69"), 2))
        p.drawPolygon(poly)
        p.setBrush(QColor("#EFF5FC"))
        p.setPen(QPen(QColor("#1B4E8A"), 2.5))
        p.drawEllipse(22, 22, 20, 20)

    elif name == "scheduler":
        # Classic IDM Clock
        p.setBrush(_glossy_grad(6, 58, "#80C0FF", "#2876CE", "#13478A"))
        p.setPen(QPen(QColor("#0F386B"), 2))
        p.drawEllipse(7, 7, 50, 50)
        p.setBrush(QColor("#FFFFFF"))
        p.setPen(QPen(QColor("#8AAAD0"), 1.5))
        p.drawEllipse(13, 13, 38, 38)
        # Hour ticks
        p.setPen(QPen(QColor("#446080"), 2))
        p.drawLine(32, 16, 32, 19)
        p.drawLine(32, 45, 32, 48)
        p.drawLine(16, 32, 19, 32)
        p.drawLine(45, 32, 48, 32)
        # Hands
        p.setPen(QPen(QColor("#1B365D"), 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(32, 32, 32, 20)
        p.setPen(QPen(QColor("#D92B25"), 2.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(32, 32, 42, 35)
        p.setBrush(QColor("#1B365D"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(29, 29, 6, 6)

    elif name == "start_queue":
        # Queue list card + green Play arrow
        p.setBrush(_glossy_grad(8, 52, "#FFFFFF", "#ECF3FC", "#D4E3F5"))
        p.setPen(QPen(QColor("#5B7DA6"), 2))
        p.drawRoundedRect(7, 10, 38, 42, 4, 4)
        p.setPen(QPen(QColor("#4373A8"), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for yy in (20, 30, 40):
            p.drawLine(14, yy, 37, yy)
        poly = QPolygonF([QPointF(34, 28), QPointF(58, 42), QPointF(34, 56)])
        p.setBrush(_glossy_grad(28, 56, "#8CF06E", "#28B826", "#167C15"))
        p.setPen(QPen(QColor("#0F580E"), 2))
        p.drawPolygon(poly)

    elif name == "stop_queue":
        # Queue list card + red Stop square
        p.setBrush(_glossy_grad(8, 52, "#FFFFFF", "#ECF3FC", "#D4E3F5"))
        p.setPen(QPen(QColor("#5B7DA6"), 2))
        p.drawRoundedRect(7, 10, 38, 42, 4, 4)
        p.setPen(QPen(QColor("#4373A8"), 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        for yy in (20, 30, 40):
            p.drawLine(14, yy, 37, yy)
        p.setBrush(_glossy_grad(32, 56, "#FF8A80", "#E52B25", "#A5120D"))
        p.setPen(QPen(QColor("#780B08"), 2))
        p.drawRoundedRect(33, 32, 24, 24, 3, 3)

    elif name == "grabber":
        # Filmstrip / Video Grabber with green download arrow
        p.setBrush(_glossy_grad(8, 54, "#5E82AE", "#2C5282", "#1B365C"))
        p.setPen(QPen(QColor("#142847"), 2))
        p.drawRoundedRect(7, 10, 44, 36, 4, 4)
        # Sprocket holes
        p.setBrush(QColor("#E8F2FF"))
        p.setPen(Qt.PenStyle.NoPen)
        for xx in (12, 22, 32, 42):
            p.drawRect(xx, 13, 5, 4)
            p.drawRect(xx, 39, 5, 4)
        # Inner blue screen
        p.setBrush(_glossy_grad(20, 36, "#9BD0FF", "#3C8CE7", "#1F62B5"))
        p.drawRect(12, 19, 34, 18)
        # Play triangle inside film
        p.setBrush(QColor("#FFFFFF"))
        p.drawPolygon(QPolygonF([QPointF(24, 22), QPointF(34, 28), QPointF(24, 34)]))
        # Green download arrow badge bottom-right
        arrow = QPolygonF([
            QPointF(42, 32), QPointF(50, 32), QPointF(50, 44),
            QPointF(57, 44), QPointF(46, 58), QPointF(35, 44), QPointF(42, 44),
        ])
        p.setBrush(_glossy_grad(32, 58, "#8EF06E", "#2DB82A", "#177B16"))
        p.setPen(QPen(QColor("#FFFFFF"), 1.8))
        p.drawPolygon(arrow)

    elif name == "batch":
        # Stacked URLs / Batch Download icon
        for dx, dy in ((0, 0), (8, 8)):
            p.setBrush(_glossy_grad(8 + dy, 42 + dy, "#FFFFFF", "#E6F0FC", "#C9DDF4"))
            p.setPen(QPen(QColor("#4F74A1"), 2))
            p.drawRoundedRect(8 + dx, 8 + dy, 34, 36, 3, 3)
            p.setPen(QPen(QColor("#3A6EA5"), 2.5))
            p.drawLine(14 + dx, 18 + dy, 35 + dx, 18 + dy)
            p.drawLine(14 + dx, 26 + dy, 35 + dx, 26 + dy)
            p.drawLine(14 + dx, 34 + dy, 28 + dx, 34 + dy)
        arrow = QPolygonF([
            QPointF(43, 28), QPointF(51, 28), QPointF(51, 42),
            QPointF(58, 42), QPointF(47, 56), QPointF(36, 42), QPointF(43, 42),
        ])
        p.setBrush(_glossy_grad(28, 56, "#88EE68", "#27B424", "#157914"))
        p.setPen(QPen(QColor("#0F580E"), 1.8))
        p.drawPolygon(arrow)

    elif name == "speed_limiter":
        # Classic Speedometer Gauge
        p.setBrush(_glossy_grad(10, 54, "#FFFFFF", "#E7F0FA", "#CBD9EC"))
        p.setPen(QPen(QColor("#385A85"), 2.5))
        p.drawEllipse(8, 10, 48, 48)
        # Green-Yellow-Red arc zones
        p.setPen(QPen(QColor("#29B328"), 5))
        p.drawArc(15, 17, 34, 34, 120 * 16, 75 * 16)
        p.setPen(QPen(QColor("#F5A623"), 5))
        p.drawArc(15, 17, 34, 34, 55 * 16, 65 * 16)
        p.setPen(QPen(QColor("#E52B25"), 5))
        p.drawArc(15, 17, 34, 34, -15 * 16, 70 * 16)
        # Red speedometer needle
        p.setPen(QPen(QColor("#CC1D18"), 3.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(32, 36, 45, 22)
        p.setBrush(QColor("#253D5B"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(28, 32, 8, 8)

    else:
        p.setBrush(QColor("#2D88DF"))
        p.drawEllipse(12, 12, 40, 40)

    p.end()
    ic = QIcon(pm)
    _ICON_CACHE[key] = ic
    return ic


def get_category_icon(category_key: str) -> QIcon:
    """Return classic IDM left-panel category folder icons."""
    key = f"cat_{category_key}"
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]

    pm, p = _make_canvas(32)

    # Classic yellow Windows folder base
    is_special = category_key in ("All", "Unfinished", "Finished", "Queues", "QueueItem")
    if category_key == "All":
        # Blue folder with green download arrow
        p.setBrush(_glossy_grad(6, 28, "#87C9FF", "#3484DC", "#1E5DAA"))
        p.setPen(QPen(QColor("#154580"), 1.5))
        p.drawRoundedRect(3, 8, 25, 19, 2, 2)
        p.drawRoundedRect(3, 5, 11, 5, 1.5, 1.5)
        arrow = QPolygonF([QPointF(16, 11), QPointF(21, 11), QPointF(21, 17), QPointF(25, 17), QPointF(18.5, 24), QPointF(12, 17), QPointF(16, 17)])
        p.setBrush(QColor("#43E040"))
        p.setPen(QPen(QColor("#FFFFFF"), 1))
        p.drawPolygon(arrow)
    elif category_key == "Unfinished":
        p.setBrush(_glossy_grad(6, 28, "#FFE28A", "#F2B632", "#C98512"))
        p.setPen(QPen(QColor("#8C5A08"), 1.4))
        p.drawRoundedRect(3, 8, 25, 19, 2, 2)
        p.drawRoundedRect(3, 5, 11, 5, 1.5, 1.5)
        p.setBrush(QColor("#FFFFFF"))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRect(13, 13, 3, 9)
        p.drawRect(18, 13, 3, 9)
    elif category_key == "Finished":
        p.setBrush(_glossy_grad(6, 28, "#9BF08B", "#37B82C", "#1F8218"))
        p.setPen(QPen(QColor("#145C10"), 1.4))
        p.drawRoundedRect(3, 8, 25, 19, 2, 2)
        p.drawRoundedRect(3, 5, 11, 5, 1.5, 1.5)
        p.setPen(QPen(QColor("#FFFFFF"), 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        p.drawLine(11, 18, 15, 22)
        p.drawLine(15, 22, 23, 13)
    elif category_key in ("Queues", "QueueItem"):
        p.setBrush(_glossy_grad(5, 28, "#A2D4FF", "#3A88DE", "#1C5BAA"))
        p.setPen(QPen(QColor("#15427A"), 1.4))
        p.drawEllipse(4, 4, 24, 24)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(7, 7, 18, 18)
        p.setPen(QPen(QColor("#1A3A63"), 2))
        p.drawLine(16, 16, 16, 10)
        p.setPen(QPen(QColor("#D92B25"), 1.8))
        p.drawLine(16, 16, 21, 18)
    else:
        # Classic yellow folder + tiny colored badge per category
        p.setBrush(_glossy_grad(6, 28, "#FFF0A6", "#F7CB54", "#D99F22"))
        p.setPen(QPen(QColor("#9E7112"), 1.3))
        p.drawRoundedRect(3, 8, 25, 19, 2, 2)
        p.drawRoundedRect(3, 5, 11, 5, 1.5, 1.5)
        badge_colors = {
            "Compressed": ("#8E44AD", "Z"),
            "Documents": ("#2980B9", "D"),
            "Music": ("#E67E22", "♪"),
            "Programs": ("#16A085", "E"),
            "Video": ("#C0392B", "▶"),
            "General": ("#5D6D7E", "•"),
        }
        col, sym = badge_colors.get(category_key, ("#5D6D7E", "•"))
        p.setBrush(QColor(col))
        p.setPen(QPen(QColor("#FFFFFF"), 1))
        p.drawRoundedRect(14, 14, 15, 14, 3, 3)
        p.setPen(QColor("#FFFFFF"))
        p.setFont(QFont("Arial", 7, QFont.Weight.Bold))
        p.drawText(QRectF(14, 14, 15, 14), Qt.AlignmentFlag.AlignCenter, sym)

    p.end()
    ic = QIcon(pm)
    _ICON_CACHE[key] = ic
    return ic


def get_file_type_icon(category: str, size: int = 32) -> QIcon:
    """Return crisp file-type document icon for rows & Download File Info dialog."""
    key = f"file_{category}_{size}"
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]

    pm, p = _make_canvas(size)
    s = size
    # White folded page
    page = QPolygonF([
        QPointF(s * 0.16, s * 0.08),
        QPointF(s * 0.64, s * 0.08),
        QPointF(s * 0.84, s * 0.28),
        QPointF(s * 0.84, s * 0.92),
        QPointF(s * 0.16, s * 0.92),
    ])
    p.setBrush(_glossy_grad(0, s, "#FFFFFF", "#F4F8FD", "#DCE7F5"))
    p.setPen(QPen(QColor("#6E88A8"), max(1.2, s * 0.04)))
    p.drawPolygon(page)

    # Folded corner
    fold = QPolygonF([
        QPointF(s * 0.64, s * 0.08),
        QPointF(s * 0.64, s * 0.28),
        QPointF(s * 0.84, s * 0.28),
    ])
    p.setBrush(QColor("#C8D8EC"))
    p.drawPolygon(fold)

    palette = {
        "Compressed": ("#8E44AD", "ZIP"),
        "Documents": ("#2471A3", "DOC"),
        "Music": ("#D35400", "MP3"),
        "Programs": ("#138D75", "EXE"),
        "Video": ("#C0392B", "VID"),
        "General": ("#4B6584", "BIN"),
    }
    col, label = palette.get(category, ("#4B6584", "FILE"))
    p.setBrush(QColor(col))
    p.setPen(Qt.PenStyle.NoPen)
    band = QRectF(s * 0.10, s * 0.46, s * 0.80, s * 0.32)
    p.drawRoundedRect(band, 3, 3)
    p.setPen(QColor("#FFFFFF"))
    p.setFont(QFont("Arial", max(6, int(s * 0.21)), QFont.Weight.Bold))
    p.drawText(band, Qt.AlignmentFlag.AlignCenter, label)

    p.end()
    ic = QIcon(pm)
    _ICON_CACHE[key] = ic
    return ic


def get_info_dialog_icon(category: str, size: int = 64) -> QIcon:
    """Return classic IDM Download File Info right-side icon (including iconic '321' clapperboard!)."""
    key = f"info_dlg_{category}_{size}"
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]

    if category == "Video":
        pm, p = _make_canvas(size)
        s = float(size)
        # Subtle drop shadow
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 35))
        p.drawRoundedRect(QRectF(s * 0.14, s * 0.34, s * 0.74, s * 0.56), 4, 4)

        # Clapperboard angled top bar (hinged slightly open like IDM's 321 icon!)
        p.save()
        p.translate(s * 0.12, s * 0.30)
        p.rotate(-14.0)
        top_rect = QRectF(0, -s * 0.14, s * 0.74, s * 0.15)
        p.setBrush(QColor("#1F242B"))
        p.setPen(QPen(QColor("#111418"), max(1.2, s * 0.025)))
        p.drawRoundedRect(top_rect, 2, 2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#F4F7FA"))
        for i in range(4):
            sx = s * (0.08 + i * 0.17)
            stripe = QPolygonF([
                QPointF(sx, -s * 0.13),
                QPointF(sx + s * 0.08, -s * 0.13),
                QPointF(sx + s * 0.03, 0.0),
                QPointF(sx - s * 0.05, 0.0),
            ])
            p.drawPolygon(stripe)
        p.restore()

        # Fixed horizontal black/white striped hinge strip
        hinge = QRectF(s * 0.12, s * 0.31, s * 0.74, s * 0.12)
        p.setBrush(QColor("#1F242B"))
        p.setPen(QPen(QColor("#111418"), max(1.2, s * 0.022)))
        p.drawRect(hinge)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#F4F7FA"))
        for i in range(4):
            sx = s * (0.19 + i * 0.17)
            stripe = QPolygonF([
                QPointF(sx, s * 0.315),
                QPointF(sx + s * 0.08, s * 0.315),
                QPointF(sx + s * 0.12, s * 0.425),
                QPointF(sx + s * 0.04, s * 0.425),
            ])
            p.drawPolygon(stripe)

        # White slate body with crisp border
        slate = QRectF(s * 0.12, s * 0.43, s * 0.74, s * 0.45)
        p.setBrush(_glossy_grad(s * 0.43, s * 0.88, "#FFFFFF", "#F6F9FC", "#DFE8F2"))
        p.setPen(QPen(QColor("#1E242B"), max(1.4, s * 0.028)))
        p.drawRoundedRect(slate, 2, 2)

        # Iconic colorful "3 2 1" countdown numbers (Red 3, Blue 2, Green 1 — exact IDM!)
        num_font = QFont("Arial", max(10, int(s * 0.28)), QFont.Weight.Black)
        p.setFont(num_font)
        p.setPen(QColor("#D9231E"))
        p.drawText(QRectF(s * 0.14, s * 0.45, s * 0.24, s * 0.42), Qt.AlignmentFlag.AlignCenter, "3")
        p.setPen(QColor("#1B6CE5"))
        p.drawText(QRectF(s * 0.37, s * 0.45, s * 0.24, s * 0.42), Qt.AlignmentFlag.AlignCenter, "2")
        p.setPen(QColor("#1E9E2A"))
        p.drawText(QRectF(s * 0.60, s * 0.45, s * 0.24, s * 0.42), Qt.AlignmentFlag.AlignCenter, "1")

        p.end()
        ic = QIcon(pm)
        _ICON_CACHE[key] = ic
        return ic

    return get_file_type_icon(category, size)
