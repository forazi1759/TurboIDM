"""Iconic Classic IDM custom widgets: Multi-Segment Progress Bar & Overall Progress Bar."""

from __future__ import annotations

from typing import List

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import (
    QColor,
    QFont,
    QLinearGradient,
    QPainter,
    QPen,
    QPolygonF,
)
from PyQt6.QtWidgets import QWidget

from core.models import SegmentState


class OverallProgressBar(QWidget):
    """Classic IDM glossy blue/green overall progress bar with crisp centered text."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._percent: float = 0.0
        self._completed: bool = False
        self._rebuilding: bool = False
        self.setMinimumHeight(22)
        self.setMaximumHeight(24)

    def set_progress(self, percent: float, completed: bool = False, rebuilding: bool = False) -> None:
        self._percent = max(0.0, min(100.0, float(percent)))
        self._completed = completed
        self._rebuilding = rebuilding
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        rect = self.rect().adjusted(0, 0, -1, -1)

        # Classic inset white-silver track
        track_grad = QLinearGradient(0, rect.top(), 0, rect.bottom())
        track_grad.setColorAt(0.0, QColor("#E4EBF3"))
        track_grad.setColorAt(0.5, QColor("#F8FAFD"))
        track_grad.setColorAt(1.0, QColor("#EEF3F9"))
        p.fillRect(rect, track_grad)

        inner = rect.adjusted(1, 1, -1, -1)
        fill_w = int(inner.width() * (self._percent / 100.0))
        if fill_w > 0:
            fill_rect = QRectF(inner.left(), inner.top(), fill_w, inner.height())
            grad = QLinearGradient(0, fill_rect.top(), 0, fill_rect.bottom())
            if self._completed:
                grad.setColorAt(0.0, QColor("#8AF278"))
                grad.setColorAt(0.45, QColor("#2EC42A"))
                grad.setColorAt(0.55, QColor("#1EA81B"))
                grad.setColorAt(1.0, QColor("#36C932"))
            elif self._rebuilding:
                grad.setColorAt(0.0, QColor("#FFD670"))
                grad.setColorAt(0.5, QColor("#F2A318"))
                grad.setColorAt(1.0, QColor("#D9880B"))
            else:
                grad.setColorAt(0.0, QColor("#87CEFF"))
                grad.setColorAt(0.45, QColor("#2B8CE8"))
                grad.setColorAt(0.55, QColor("#1673D1"))
                grad.setColorAt(1.0, QColor("#3496F0"))
            p.fillRect(fill_rect, grad)

        # Classic bevel border
        p.setPen(QPen(QColor("#8C9FB5"), 1))
        p.drawRect(rect)

        # Crisp centered text
        text = "Rebuilding file..." if self._rebuilding else f"{self._percent:.2f}%"
        p.setFont(QFont("Segoe UI", 8, QFont.Weight.Bold))
        p.setPen(QColor("#0E223A") if self._percent < 55 else QColor("#FFFFFF"))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        p.end()


class SegmentProgressBar(QWidget):
    """The iconic Classic IDM 8/16/32-part segmented download visualizer!

    Draws:
    - Tiny blue downward pointer triangles along the top at each segment start position
    - Segmented horizontal bar showing every byte range filling independently in
      classic IDM glossy royal blue (or green when completed)
    - Crisp hairline dividers separating connection ranges
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._segments: List[SegmentState] = []
        self._total_size: int = 0
        self._completed: bool = False
        self.setMinimumHeight(34)
        self.setMaximumHeight(38)

    def set_segments(
        self, segments: List[SegmentState], total_size: int, completed: bool = False
    ) -> None:
        # Shallow snapshot for safe painting
        self._segments = list(segments)
        self._total_size = int(total_size)
        self._completed = completed
        self.update()

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w = self.width()
        h = self.height()
        marker_h = 9
        bar_rect = QRectF(1, marker_h + 1, max(10, w - 2), max(14, h - marker_h - 3))

        # Inset white/light-blue bar background
        bg = QLinearGradient(0, bar_rect.top(), 0, bar_rect.bottom())
        bg.setColorAt(0.0, QColor("#E2E9F2"))
        bg.setColorAt(0.35, QColor("#FFFFFF"))
        bg.setColorAt(1.0, QColor("#F3F7FC"))
        p.fillRect(bar_rect, bg)

        inner_x = bar_rect.left() + 1
        inner_y = bar_rect.top() + 1
        inner_w = max(1.0, bar_rect.width() - 2)
        inner_h = max(1.0, bar_rect.height() - 2)

        if self._total_size > 0 and self._segments:
            ordered = sorted(self._segments, key=lambda s: s.visual_offset + s.start_byte)
            for seg in ordered:
                v_start = seg.visual_offset + seg.start_byte
                v_seg_end = (
                    seg.visual_offset + seg.end_byte + 1
                    if seg.end_byte >= 0
                    else self._total_size
                )
                x0 = inner_x + (v_start / self._total_size) * inner_w
                dl_end = inner_x + (min(v_seg_end, v_start + seg.downloaded) / self._total_size) * inner_w

                # Top tiny downward blue arrow marker at segment start (signature IDM touch!)
                tri = QPolygonF([
                    QPointF(x0 - 3.5, 1),
                    QPointF(x0 + 3.5, 1),
                    QPointF(x0, marker_h - 1),
                ])
                p.setBrush(QColor("#1A73D9") if not seg.finished else QColor("#24A822"))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawPolygon(tri)

                # Fill downloaded portion of this segment
                fill_w = max(0.0, dl_end - x0)
                if fill_w > 0.5:
                    srect = QRectF(x0, inner_y, fill_w, inner_h)
                    grad = QLinearGradient(0, inner_y, 0, inner_y + inner_h)
                    if self._completed:
                        grad.setColorAt(0.0, QColor("#86EE74"))
                        grad.setColorAt(0.48, QColor("#29BC25"))
                        grad.setColorAt(0.52, QColor("#1EA21B"))
                        grad.setColorAt(1.0, QColor("#35C731"))
                    else:
                        # Classic IDM electric sky-to-royal blue glossy segment bar
                        grad.setColorAt(0.0, QColor("#7BC9FF"))
                        grad.setColorAt(0.45, QColor("#2185E6"))
                        grad.setColorAt(0.55, QColor("#0F65C7"))
                        grad.setColorAt(1.0, QColor("#2A91F2"))
                    p.fillRect(srect, grad)

                # Hairline segment boundary divider
                if v_start > 0:
                    p.setPen(QPen(QColor("#A3B6CC"), 1))
                    p.drawLine(QPointF(x0, inner_y), QPointF(x0, inner_y + inner_h))

        elif self._completed:
            grad = QLinearGradient(0, inner_y, 0, inner_y + inner_h)
            grad.setColorAt(0.0, QColor("#86EE74"))
            grad.setColorAt(0.5, QColor("#26B623"))
            grad.setColorAt(1.0, QColor("#35C731"))
            p.fillRect(QRectF(inner_x, inner_y, inner_w, inner_h), grad)

        # Crisp sunken classic border around segment bar
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        p.setPen(QPen(QColor("#8296AE"), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(bar_rect)
        p.end()
