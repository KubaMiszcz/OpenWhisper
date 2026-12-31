"""The queued dictations listed under the overlay's recording band.

Drawing and geometry only: WaveformOverlay owns the window and the clicks.
"""

from __future__ import annotations

import math
from typing import Sequence

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QFont, QFontMetrics, QPainter, QPen

from services.runtime.dictation_queue import JobRow
from ui_qt.utils.font_scale import scaled_font
from ui_qt.utils.palette import token_color
from ui_qt.waveform_styles import round_pen

ROW_HEIGHT = 42
MAX_ROWS = 5
_MORE_HEIGHT = 18
_MARGIN = 12
#: The column at a row's right end whose × cancels that dictation.
_CANCEL_WIDTH = 32
_WAVE_WIDTH = 52
_BARS = 11

_STATUS = {
    "saving": "Saving…",
    "waiting": "Waiting in queue",
    "processing": "Processing…",
    "transcribing": "Transcribing…",
    "cleaning": "Cleaning up…",
    "rewriting": "Rewriting…",
    "ready": "Waiting to paste",
}
#: States in which something is happening to the dictation right now.
_WORKING = frozenset(("saving", "processing", "transcribing", "cleaning", "rewriting"))


def height(rows: Sequence[JobRow]) -> int:
    if not rows:
        return 0
    more = _MORE_HEIGHT if len(rows) > MAX_ROWS else 0
    return min(len(rows), MAX_ROWS) * ROW_HEIGHT + more


def clock(seconds: float) -> str:
    minutes, seconds = divmod(int(max(0.0, seconds)), 60)
    return f"{minutes}:{seconds:02d}"


def draw(painter: QPainter, width: int, top: float, rows: Sequence[JobRow],
         hover: str, now: float, divider_above: bool) -> dict[int, QRectF]:
    """Paint the rows from ``top`` down.

    Returns:
        Each shown row's × area, by the dictation's id.
    """
    cancel_rects = {}
    painter.save()
    for index, row in enumerate(rows[:MAX_ROWS]):
        y = top + index * ROW_HEIGHT
        if index or divider_above:
            painter.setPen(QPen(token_color("overlay-border"), 1))
            painter.drawLine(QPointF(1, y + 0.5), QPointF(width - 1, y + 0.5))
        cancel = QRectF(width - _CANCEL_WIDTH, y + 1, _CANCEL_WIDTH - 1, ROW_HEIGHT - 2)
        cancel_rects[row.id] = cancel
        _draw_row(painter, row, QRectF(0, y, width, ROW_HEIGHT), cancel,
                  hover == f"row:{row.id}", now)
    if len(rows) > MAX_ROWS:
        painter.setFont(scaled_font(8))
        painter.setPen(QPen(token_color("overlay-text", 160)))
        painter.drawText(
            QRectF(0, top + MAX_ROWS * ROW_HEIGHT, width, _MORE_HEIGHT),
            Qt.AlignmentFlag.AlignCenter, f"+{len(rows) - MAX_ROWS} more",
        )
    painter.restore()
    return cancel_rects


def _draw_row(painter: QPainter, row: JobRow, area: QRectF, cancel: QRectF,
              hover: bool, now: float) -> None:
    title_font = scaled_font(8, QFont.Weight.DemiBold)
    small = scaled_font(8)
    right = cancel.left() - 6
    title_area = QRectF(_MARGIN, area.top() + 5, right - _MARGIN, 15)
    painter.setFont(title_font)
    painter.setPen(QPen(token_color("overlay-text")))
    painter.drawText(
        title_area, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
        QFontMetrics(title_font).elidedText(
            row.title, Qt.TextElideMode.ElideRight, int(title_area.width())),
    )

    status = _STATUS.get(row.state, row.state)
    ended = row.until if row.until is not None else now
    status_area = QRectF(_MARGIN, area.top() + 21, right - _MARGIN - _WAVE_WIDTH - 6, 15)
    painter.setFont(small)
    painter.setPen(QPen(token_color("overlay-text", 175)))
    painter.drawText(
        status_area, int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
        QFontMetrics(small).elidedText(
            f"{clock(ended - row.since)} · {status}", Qt.TextElideMode.ElideRight,
            int(status_area.width())),
    )

    _draw_wave(painter, QRectF(right - _WAVE_WIDTH, area.top() + 22, _WAVE_WIDTH, 13),
               row, now)
    if row.state in _WORKING:
        _draw_progress(painter, QRectF(_MARGIN, area.bottom() - 4, right - _MARGIN, 2),
                       row.progress, now)

    if hover:
        painter.fillRect(cancel, token_color("danger", 60))
    center, arm = cancel.center(), 4.5
    painter.setPen(round_pen(token_color("danger" if hover else "overlay-text"), 1.8))
    painter.drawLine(center + QPointF(-arm, -arm), center + QPointF(arm, arm))
    painter.drawLine(center + QPointF(-arm, arm), center + QPointF(arm, -arm))


def _draw_wave(painter: QPainter, area: QRectF, row: JobRow, now: float) -> None:
    """Moving bars while the dictation is worked on, a still line while it waits."""
    working = row.state in _WORKING
    tone = "accent" if working or row.state == "ready" else "overlay-text"
    painter.setPen(round_pen(token_color(tone, 220 if working else 110), 2.0))
    step = area.width() / _BARS
    for bar in range(_BARS):
        level = 0.0
        if working:
            level = 0.5 + 0.5 * math.sin(now * 6.0 - bar * 0.7)
        elif row.state == "ready":
            level = 0.35
        half = 0.8 + level * (area.height() / 2 - 0.8)
        x = area.left() + (bar + 0.5) * step
        painter.drawLine(QPointF(x, area.center().y() - half), QPointF(x, area.center().y() + half))


def _draw_progress(painter: QPainter, track: QRectF, progress: float | None, now: float) -> None:
    painter.fillRect(track, token_color("overlay-rgb", 30))
    if progress is None:
        # Nothing reports how far it is: a short piece sweeping along.
        piece = track.width() * 0.25
        left = track.left() + (track.width() + piece) * ((now * 0.6) % 1.0) - piece
        filled = QRectF(left, track.top(), piece, track.height()).intersected(track)
    else:
        filled = QRectF(track.left(), track.top(),
                        track.width() * min(1.0, max(0.0, progress)), track.height())
    painter.fillRect(filled, token_color("accent"))
