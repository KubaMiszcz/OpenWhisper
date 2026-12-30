"""The recording being made and the job in the slot keep their state apart.

The two share one JobContext today; these give the recording its own.
"""
from types import SimpleNamespace
from unittest.mock import Mock

from services.runtime.job_context import JobContext
from services.runtime.transcription import TranscriptionRuntime
from services.speech.dictation_pipeline import DictationJob


def _processing_and_recording():
    """A runtime whose slot holds one job while another recording runs."""
    controller = Mock()
    controller.current_backend = SimpleNamespace(
        is_transcribing=False, is_remote=False, should_cancel=False)
    controller.recorder.is_recording = False
    controller.recorder.capture_canceled = False
    runtime = TranscriptionRuntime(controller)
    processed = DictationJob()
    assert runtime._claim_job(processed)
    recorded = DictationJob()
    runtime._capture = JobContext(job=recorded)
    controller.recorder.is_recording = True
    return controller, runtime, processed, recorded


def test_canceling_the_recording_leaves_the_job_in_the_slot_running():
    controller, runtime, processed, _recorded = _processing_and_recording()

    assert runtime.cancel()

    controller.recorder.cancel_recording.assert_called_once_with()
    assert runtime._capture.job is None
    assert not runtime._work.cancel_requested.is_set()
    assert runtime._work.active_job is processed
    assert runtime.has_active_job
    assert runtime._work.cancel_started_at == 0.0


def test_without_a_recording_cancel_still_stops_the_job_in_the_slot():
    controller, runtime, _processed, _recorded = _processing_and_recording()
    controller.recorder.is_recording = False

    assert runtime.cancel()

    assert runtime._work.cancel_requested.is_set()
    controller.recorder.cancel_recording.assert_not_called()


def test_cancel_during_a_post_roll_stops_the_job_that_took_the_recording():
    controller, runtime, _processed, _recorded = _processing_and_recording()
    # The stopped recorder still says it records; the next recording's context
    # is empty.
    runtime._capture = JobContext()

    assert runtime.cancel()

    assert runtime._work.cancel_requested.is_set()
    controller.recorder.cancel_recording.assert_called_once_with()


def test_the_job_leaving_the_slot_keeps_the_recordings_state():
    _controller, runtime, _processed, recorded = _processing_and_recording()
    runtime._capture.meeting_mode = "shared"
    runtime._work.delivery_html = "<a>done</a>"

    runtime._finish_job()

    assert not runtime.has_active_job
    assert runtime._work.active_job is None
    assert runtime._work.delivery_html == ""
    assert runtime._capture.job is recorded
    assert runtime._capture.meeting_mode == "shared"


def test_shutdown_drops_the_early_decode_of_both():
    _controller, runtime, _processed, _recorded = _processing_and_recording()
    contexts = (runtime._capture, runtime._work)
    for context in contexts:
        context.incremental = Mock()

    runtime.begin_shutdown()

    for context in contexts:
        context.incremental.discard.assert_called_once_with()
    assert runtime._work.cancel_requested.is_set()
