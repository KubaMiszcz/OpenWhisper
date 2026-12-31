"""The queued dictations listed under the overlay."""
import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

from services.runtime.dictation_queue import JobRow
from ui_qt.overlays import job_rows
from ui_qt.overlays.waveform_overlay import WaveformOverlay

ROWS = tuple(JobRow(n, f"Window {n}", "waiting", 0.0) for n in (1, 2))


@pytest.fixture
def overlay():
    app = QApplication.instance() or QApplication([])
    widget = WaveformOverlay()
    yield widget
    widget.set_job_rows(())
    widget.hide()
    widget.deleteLater()
    app.processEvents()


def click(overlay, x, y):
    QTest.mouseClick(overlay, Qt.MouseButton.LeftButton, pos=QPoint(x, y))


def test_rows_alone_fill_the_overlay_and_each_cross_names_its_row(overlay):
    canceled = []
    overlay.job_cancel_requested.connect(canceled.append)
    overlay.set_job_rows(ROWS)
    overlay.grab()

    assert overlay.isVisible()
    assert overlay.height() == 2 * job_rows.ROW_HEIGHT
    click(overlay, overlay.width() - 16, job_rows.ROW_HEIGHT + 20)
    assert canceled == [2]


def test_rows_grow_under_the_recording_which_keeps_its_own_cross(overlay):
    canceled, recording = [], []
    overlay.job_cancel_requested.connect(canceled.append)
    overlay.cancel_requested.connect(lambda: recording.append(True))
    overlay.show_at_cursor(overlay.STATE_RECORDING)
    alone = overlay.height()

    overlay.set_job_rows(ROWS)
    overlay.grab()
    assert overlay.height() == alone + 2 * job_rows.ROW_HEIGHT
    click(overlay, overlay.width() - 16, alone // 2)
    click(overlay, overlay.width() - 16, alone + 20)
    assert (recording, canceled) == ([True], [1])

    overlay.set_job_rows(())
    assert overlay.height() == alone and overlay.isVisible()


def test_hiding_the_band_keeps_the_rows_up(overlay):
    overlay.show_at_cursor(overlay.STATE_PROCESSING)
    overlay.set_job_rows(ROWS)

    overlay.hide()
    assert overlay.isVisible()
    assert overlay.height() == 2 * job_rows.ROW_HEIGHT

    overlay.set_job_rows(())
    assert not overlay.isVisible()


def test_a_notice_shows_above_the_rows(overlay):
    overlay.set_job_rows(ROWS)
    overlay.show_notice("Not pasted. Saved in History")
    assert overlay.band_height() > 0


def test_a_long_queue_names_how_many_more_there_are(overlay):
    overlay.set_job_rows(tuple(JobRow(n, "W", "waiting", 0.0) for n in range(8)))
    overlay.grab()
    assert overlay.height() == job_rows.height(range(8))
    assert len(overlay._row_cancel_rects) == job_rows.MAX_ROWS
