"""Each stopped recording keeps its own WAV and journal until its job is done."""
import wave
from pathlib import Path

import numpy as np
import pytest

from config import config
from services.audio.recorder import AudioRecorder
from services.audio.recording_journal import (
    RecordingJournal,
    recover_recordings,
    recovery_directory,
)


@pytest.fixture
def output(tmp_path):
    return str(tmp_path / "recorded_audio.wav")


@pytest.fixture
def recorder(output):
    capture = AudioRecorder(output_file=output, per_recording_files=True)
    yield capture
    capture.cleanup()


def _record(recorder, value):
    """A second of ``value``, saved as a stop would save it."""
    recorder.clear_recording_data()
    recorder._audio_spool = RecordingJournal(
        recorder.output_file, recorder.rate, recorder.channels, 2, recorder._fail_capture)
    block = np.full(recorder.rate, value, np.int16).tobytes()
    assert recorder._audio_spool.append(block)
    recorder._recorded_bytes = len(block)
    recorder._recorded_sample_frames = recorder.rate
    recorder._audio_spool._queue.join()
    assert recorder.save_recording()


def _first_sample(path):
    with wave.open(path, "rb") as wav:
        return np.frombuffer(wav.readframes(1), np.int16)[0]


def _sessions(output):
    root = recovery_directory(output)
    return sorted(root.iterdir()) if root.is_dir() else []


def test_the_next_recording_leaves_an_earlier_jobs_audio_alone(recorder, output):
    _record(recorder, 100)
    first = recorder.take_recording()
    _record(recorder, 200)
    second = recorder.take_recording()

    assert first.path != second.path
    assert (_first_sample(first.path), _first_sample(second.path)) == (100, 200)
    assert not Path(output).exists()

    first.acknowledge()

    assert not Path(first.path).exists()
    assert _first_sample(second.path) == 200
    assert [s.name for s in _sessions(output)] == [Path(second.path).parent.name]


def test_an_acknowledged_recording_leaves_nothing_behind(recorder, output):
    _record(recorder, 100)
    audio = recorder.take_recording()

    audio.acknowledge()
    audio.release()

    assert _sessions(output) == []


def test_a_released_recording_is_recovered_at_the_next_start(recorder, output, tmp_path):
    _record(recorder, 100)
    audio = recorder.take_recording()
    # A save cut short by a crash leaves its temporary copy.
    (Path(audio.path).parent / "tmp1234.wav").write_bytes(b"half")

    # While its job holds it, recovery leaves it alone.
    assert recover_recordings(output, str(tmp_path / "recordings")) == []
    audio.release()
    recovered = recover_recordings(output, str(tmp_path / "recordings"))

    assert [_first_sample(path) for path in recovered] == [100]
    assert _sessions(output) == []


def test_captured_audio_stays_readable_after_the_job_takes_it(recorder):
    _record(recorder, 100)
    before = recorder.read_recorded_bytes(0)

    recorder.take_recording()

    assert recorder.read_recorded_bytes(0) == before
    assert recorder.get_recording_duration() == 1.0


def test_an_unsaved_recording_is_not_handed_over(recorder):
    recorder._audio_spool = RecordingJournal(
        recorder.output_file, recorder.rate, recorder.channels, 2, recorder._fail_capture)

    assert recorder.take_recording() is None


def test_other_recorders_keep_saving_to_their_own_file(output):
    recorder = AudioRecorder(output_file=output)
    try:
        _record(recorder, 100)
        assert Path(output).exists()
        assert recorder.take_recording() is None
    finally:
        recorder.cleanup()


def test_the_dictation_recorder_keeps_a_file_per_recording():
    recorder = AudioRecorder.from_settings()
    try:
        assert recorder.per_recording_files
        assert recorder.output_file == config.RECORDED_AUDIO_FILE
    finally:
        recorder.cleanup()
