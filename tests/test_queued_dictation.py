"""Dictations recorded while earlier ones are still being transcribed.

The runtime runs for real against stand-ins for the recorder, the engine, the
windows and the clipboard. Executors are stepped by hand, so each test decides
what has finished when the next thing happens.
"""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import services.runtime.transcription as transcription
from services.audio.recording_journal import JobRecording
from services.focus_context.window_target import WindowTarget
from services.runtime.dictation_queue import QUEUED, READY, DictationQueue
from services.runtime.job_context import JobContext
from services.runtime.overlay_state import OverlayState
from services.settings import SettingsKey
from services.speech.dictation_pipeline import DictationJob

EDITOR = WindowTarget(hwnd=10, pid=1, process_started=1, title="Editor")
CHAT = WindowTarget(hwnd=20, pid=2, process_started=1, title="Chat")


class Steps:
    """An executor whose work runs only when the test says so."""

    def __init__(self):
        self.waiting = []

    def submit(self, fn, *args):
        self.waiting.append((fn, args))

    def run_one(self):
        fn, args = self.waiting.pop(0)
        fn(*args)

    def run(self):
        while self.waiting:
            self.run_one()


class Inline:
    def submit(self, fn, *args):
        fn(*args)


class Recorder:
    """Saves each recording as its own file, holding the words spoken."""

    def __init__(self, folder):
        self.folder = folder
        self.is_recording = False
        self.capture_canceled = False
        self.last_capture_error = None
        self.words = ""
        self.count = 0
        self.kept = []
        self.on_end_post_roll = None

    def start_recording(self):
        assert not self.is_recording, "the microphone was still in use"
        self.is_recording = True
        self.capture_canceled = False
        self.count += 1
        return True

    def stop_recording(self):
        return True

    def end_post_roll(self):
        if self.on_end_post_roll is not None:
            self.on_end_post_roll()

    def cancel_recording(self):
        self.capture_canceled = True
        self.is_recording = False

    def wait_for_stop_completion(self):
        self.is_recording = False
        return True

    def get_recording_duration(self):
        return 1.0

    def has_recording_data(self):
        return True

    def save_recording(self, *, allow_incomplete=False):
        self.path = self.folder / f"dictation{self.count}.wav"
        self.path.write_text(self.words.ljust(200), encoding="utf-8")
        return True

    def take_recording(self):
        path = str(self.path)
        state = {"path": path, "acknowledged": False, "released": False}
        self.kept.append(state)
        return JobRecording(
            path,
            lambda: state.update(acknowledged=True),
            lambda: state.update(released=True),
        )


class Desk:
    """The windows, the keyboard and the clipboard."""

    def __init__(self):
        self.focus = EDITOR
        self.held = False
        self.pasted = []
        self.clipboard = ""

    def activate(self, target):
        self.focus = target
        return True

    def send_paste(self):
        self.pasted.append((self.focus.title, self.clipboard))

    def stage(self, text, **_options):
        self.clipboard = text
        return SimpleNamespace(written=True, lease=None, restore_unavailable=False)


class Harness:
    def __init__(self, tmp_path, monkeypatch, *, queue=True):
        self.desk = desk = Desk()
        self.settings = {
            SettingsKey.AUTO_PASTE: True,
            SettingsKey.PASTE_INTO_ORIGINAL_WINDOW: True,
            SettingsKey.QUEUE_DICTATIONS: queue,
        }
        manager = transcription.settings_manager
        monkeypatch.setattr(manager, "load_all_settings", lambda: dict(self.settings))
        monkeypatch.setattr(manager, "load_settings", lambda _keys=None: dict(self.settings))
        monkeypatch.setattr(transcription.window_target, "AVAILABLE", True)
        monkeypatch.setattr(transcription.window_target, "capture", lambda: desk.focus)
        monkeypatch.setattr(transcription.window_target, "activate", desk.activate)
        monkeypatch.setattr(transcription.window_target, "is_foreground",
                            lambda target: desk.focus.hwnd == target.hwnd)
        monkeypatch.setattr(transcription.window_target, "keys_held",
                            lambda _hotkey="": desk.held)
        monkeypatch.setattr(transcription, "send_paste", desk.send_paste)
        monkeypatch.setattr(transcription, "is_accessibility_trusted", lambda: True)
        monkeypatch.setattr(transcription, "QUEUE_PASTE_SPACING_S", 0.0)
        monkeypatch.setattr(transcription.audio_player, "stop_playback", lambda: None)
        pipeline = transcription.dictation_pipeline
        monkeypatch.setattr(pipeline, "begin_job",
                            lambda mode, _settings, **_context: DictationJob(mode=mode))
        monkeypatch.setattr(pipeline, "record_stats", lambda *_args: None)
        monkeypatch.setattr(pipeline, "after_paste", lambda *_args: None)

        self.history = []
        self.preserved = []
        monkeypatch.setattr(transcription.history_manager, "add_entry", self._add_entry)
        monkeypatch.setattr(transcription.history_manager, "preserve_recording",
                            self._preserve)

        c = self.controller = Mock()
        c.recorder = self.recorder = Recorder(tmp_path)
        c.executor, c.finalizer_executor = Steps(), Steps()
        c.persistence_executor = Inline()
        c._shutting_down = c._backup_in_progress = False
        c.is_meeting_active.return_value = False
        c.host_update_active.return_value = False
        c.transcription_readiness_message.return_value = None
        c._current_model_name = "api"
        c._pending_streaming_text = ""
        c._transcription_elapsed = None
        c._remote_timing = None
        c._pending_source_name = "Quick Record"
        c.current_backend = SimpleNamespace(
            is_remote=False, is_transcribing=False, should_cancel=False,
            supports_cancel_event=False, is_available=lambda: True,
            transcribe=self._transcribe, cancel_transcription=Mock(),
        )
        c.streaming_runtime.stop_streaming_session.return_value = ""
        c.streaming_runtime.finished_stream.return_value = None
        c.ui_controller.stage_transcript_for_paste.side_effect = desk.stage
        self.runtime = runtime = transcription.TranscriptionRuntime(c)
        c.transcription_completed.emit.side_effect = runtime.on_transcription_complete
        c.transcription_failed.emit.side_effect = runtime.on_transcription_error
        c.history_persisted.emit.side_effect = runtime.on_history_persisted
        self.failing = set()

    def _transcribe(self, path):
        words = Path(path).read_text(encoding="utf-8").strip()
        if words in self.failing:
            raise ValueError("the engine gave up")
        return words

    def _add_entry(self, **fields):
        self.history.append(fields)
        return SimpleNamespace(id=None, audio_file="kept.wav", audio_retention_limited=False)

    def _preserve(self, path):
        self.preserved.append(Path(path).read_text(encoding="utf-8").strip())
        return "kept.wav"

    # -- what the user does -------------------------------------------------

    def record(self, words, window=EDITOR):
        self.desk.focus = window
        assert self.runtime.start_recording()
        self.recorder.words = words

    def dictate(self, words, window=EDITOR):
        """Record, stop and let the audio be saved."""
        self.record(words, window)
        self.runtime.stop_recording()
        self.controller.finalizer_executor.run()

    def transcribe_next(self):
        self.controller.executor.run_one()

    def paste(self):
        for _ in range(10):
            self.runtime.pump_queued_pastes()

    def words_in_history(self):
        return [fields["text"] for fields in self.history if fields.get("text")]


@pytest.fixture
def harness(tmp_path, monkeypatch):
    return Harness(tmp_path, monkeypatch)


def test_a_dictation_can_be_recorded_while_the_previous_one_is_transcribed(harness):
    harness.dictate("first")
    harness.dictate("second")

    harness.transcribe_next()
    harness.paste()
    harness.transcribe_next()
    harness.paste()

    assert harness.desk.pasted == [("Editor", "first"), ("Editor", "second")]
    assert harness.words_in_history() == ["first", "second"]
    assert [audio["acknowledged"] for audio in harness.recorder.kept] == [True, True]
    assert not harness.runtime.has_active_job
    assert harness.runtime._queue.entries() == ()


def test_each_dictation_goes_to_the_window_it_started_in(harness):
    harness.dictate("to the editor", EDITOR)
    harness.dictate("to the chat", CHAT)
    harness.desk.focus = CHAT

    harness.controller.executor.run()
    harness.paste()

    assert harness.desk.pasted == [("Editor", "to the editor"), ("Chat", "to the chat")]
    # The focus went back to where the user was.
    assert harness.desk.focus == CHAT


def test_while_recording_only_the_focused_window_is_pasted_into(harness):
    harness.dictate("for the editor", EDITOR)
    harness.dictate("for the chat", CHAT)
    harness.record("still talking", CHAT)

    harness.controller.executor.run()
    harness.paste()

    assert harness.desk.pasted == [("Chat", "for the chat")]

    harness.runtime.stop_recording()
    harness.controller.finalizer_executor.run()
    harness.paste()
    assert harness.desk.pasted[1:] == [("Editor", "for the editor")]
    harness.controller.executor.run()
    harness.paste()
    assert harness.desk.pasted[2:] == [("Chat", "still talking")]


def test_no_paste_while_the_paste_keys_are_held(harness):
    harness.dictate("first")
    harness.controller.executor.run()
    harness.desk.held = True
    harness.paste()
    assert harness.desk.pasted == []

    harness.desk.held = False
    harness.paste()
    assert harness.desk.pasted == [("Editor", "first")]


def test_the_next_recording_cuts_the_post_roll_short(harness):
    harness.record("first")
    harness.runtime.stop_recording()
    # The recorder is still closing; only then may the microphone reopen.
    harness.recorder.on_end_post_roll = harness.controller.finalizer_executor.run
    assert harness.runtime.finalizing_queued

    harness.record("second")

    assert not harness.runtime.finalizing_queued
    harness.runtime.stop_recording()
    harness.controller.finalizer_executor.run()
    harness.controller.executor.run()
    harness.paste()
    assert [words for _window, words in harness.desk.pasted] == ["first", "second"]


def test_cancel_while_recording_leaves_the_earlier_dictation_running(harness):
    harness.dictate("first")
    harness.record("never mind")

    assert harness.runtime.cancel()

    harness.controller.executor.run()
    harness.paste()
    assert harness.desk.pasted == [("Editor", "first")]
    assert harness.words_in_history() == ["first"]


def test_cancel_takes_the_newest_dictation_not_yet_pasted(harness):
    harness.dictate("first")
    harness.dictate("second")

    assert harness.runtime.cancel()

    harness.controller.executor.run()
    harness.paste()
    assert harness.desk.pasted == [("Editor", "first")]
    # The canceled one was never transcribed; its audio went to Recordings.
    assert harness.words_in_history() == ["first"]
    assert harness.preserved == ["second"]
    assert not harness.runtime.has_active_job


def test_a_canceled_finished_transcript_stays_in_history(harness):
    harness.dictate("first")
    harness.controller.executor.run()
    assert harness.runtime.cancelable

    assert harness.runtime.cancel()
    harness.paste()

    assert harness.desk.pasted == []
    assert harness.words_in_history() == ["first"]
    assert not harness.runtime.has_active_job
    assert not harness.runtime.cancelable


def test_canceling_the_one_being_transcribed_lets_the_next_go_on(harness):
    harness.dictate("first")
    harness.dictate("second")
    harness.runtime.cancel()  # "second"
    harness.runtime.cancel()  # "first", which holds the slot

    harness.controller.executor.run()
    harness.paste()

    assert harness.desk.pasted == []
    assert harness.words_in_history() == []
    assert not harness.runtime.has_active_job


def test_a_cancel_during_the_post_roll_throws_the_audio_away(harness):
    harness.dictate("first")
    harness.record("mistake")
    harness.runtime.stop_recording()

    assert harness.runtime.cancel()
    harness.controller.finalizer_executor.run()
    harness.controller.executor.run()
    harness.paste()

    assert harness.desk.pasted == [("Editor", "first")]
    assert harness.preserved == []
    assert not harness.runtime.has_active_job


def test_a_failed_dictation_does_not_block_the_next(harness):
    harness.failing.add("first")
    harness.dictate("first")
    harness.dictate("second")

    harness.controller.executor.run()
    harness.paste()

    assert harness.desk.pasted == [("Editor", "second")]
    assert not harness.runtime.has_active_job


def test_the_job_in_the_slot_leaves_the_overlay_to_the_recording(harness):
    harness.dictate("first")
    harness.record("second")
    overlay = harness.controller.overlay_state_update.emit
    overlay.reset_mock()
    harness.controller.ui_controller.set_transcript.reset_mock()

    harness.controller.executor.run()

    states = [call.args[0] for call in overlay.call_args_list]
    assert OverlayState.TRANSCRIBING not in states and OverlayState.NONE not in states
    harness.controller.ui_controller.set_transcript.assert_not_called()


def test_nothing_else_may_take_the_slot_while_dictations_wait(harness):
    harness.dictate("first")
    harness.controller.executor.run()  # transcribed, not yet pasted

    assert harness.runtime.has_active_job
    assert not harness.runtime._claim_job()
    harness.paste()
    assert harness.runtime._claim_job()


def test_a_job_started_while_recording_keeps_out_of_the_recordings_context(harness):
    harness.record("still talking")
    assert harness.runtime._claim_job()  # an upload, say
    harness.runtime._finish_job()
    harness.runtime.stop_recording()

    harness.controller.finalizer_executor.run()
    harness.controller.executor.run()
    harness.paste()

    assert harness.desk.pasted == [("Editor", "still talking")]


def test_a_recording_that_fails_to_capture_takes_its_turn_to_report_it(harness):
    harness.dictate("first")
    harness.record("cut off")
    harness.recorder.last_capture_error = "The microphone stopped"

    harness.runtime.on_capture_error("The microphone stopped")
    harness.runtime.on_capture_error("The microphone stopped")
    assert len(harness.controller.finalizer_executor.waiting) == 1
    harness.controller.finalizer_executor.run()
    harness.recorder.last_capture_error = None
    harness.controller.executor.run()
    harness.paste()

    assert harness.desk.pasted == [("Editor", "first")]
    assert not harness.runtime.has_active_job


def test_without_the_setting_a_second_recording_is_refused(tmp_path, monkeypatch):
    harness = Harness(tmp_path, monkeypatch, queue=False)
    harness.record("first")
    harness.runtime.stop_recording()

    assert not harness.runtime.start_recording()
    assert harness.controller.finalizer_executor.waiting == []
    harness.controller.executor.run()
    assert harness.desk.pasted == [("Editor", "first")]


def test_the_queue_hands_out_the_slot_in_the_order_recorded():
    queue = DictationQueue()
    first = queue.add(JobContext(), ("editor",))
    second = queue.add(JobContext(), ("chat",))
    second.state = QUEUED

    # The first one's audio is still being saved: nothing overtakes it.
    assert queue.next_for_slot() is None
    first.state = QUEUED
    assert queue.next_for_slot() is first
    assert queue.take_slot(first) and not queue.take_slot(first)
    assert queue.next_for_slot() is second


def test_the_queue_lets_only_the_oldest_of_each_window_paste():
    queue = DictationQueue()
    entries = [queue.add(JobContext(), key) for key in [("a",), ("a",), ("b",)]]
    for entry in entries:
        entry.state = READY

    assert queue.pasteable() == [entries[0], entries[2]]
    entries[0].context.cancel_requested.set()
    assert queue.pasteable() == [entries[0], entries[1], entries[2]]
    queue.close()
    assert queue.pasteable() == [] and queue.next_for_slot() is None


# -- the rows the overlay lists ---------------------------------------------


def listed(harness):
    """(window, state) of each row the overlay was last told to show."""
    harness.runtime.publish_queue_rows()
    calls = harness.controller.queue_rows_changed.emit.call_args_list
    return [(row.title, row.state) for row in calls[-1].args[0]] if calls else []


def test_a_lone_dictation_has_no_rows(harness):
    harness.dictate("first")
    assert listed(harness) == []
    harness.controller.executor.run()
    harness.paste()
    harness.controller.queue_rows_changed.emit.assert_not_called()


def test_a_recording_lists_the_dictations_before_it(harness):
    harness.dictate("first", EDITOR)
    harness.dictate("second", CHAT)
    harness.record("third", EDITOR)

    assert listed(harness) == [("Editor", "transcribing"), ("Chat", "waiting")]
    harness.controller.executor.run_one()
    assert listed(harness)[0] == ("Editor", "ready")


def test_the_last_dictation_left_gets_the_usual_look_back(harness):
    harness.dictate("first", EDITOR)
    harness.dictate("second", CHAT)
    assert len(listed(harness)) == 2
    harness.controller.overlay_state_update.emit.reset_mock()
    harness.controller.recording_target_changed.emit.reset_mock()

    harness.controller.executor.run_one()
    harness.paste()

    assert listed(harness) == []
    harness.controller.recording_target_changed.emit.assert_called_with("Chat")
    states = [c.args[0] for c in harness.controller.overlay_state_update.emit.call_args_list]
    assert states[-1] in (OverlayState.PROCESSING, OverlayState.TRANSCRIBING)


@pytest.mark.parametrize("position", [0, 1, 2])
def test_a_rows_cross_cancels_only_its_own_dictation(harness, position):
    words = ["first", "second", "third"]
    for spoken in words:
        harness.dictate(spoken)
    harness.record("still talking")

    harness.runtime.publish_queue_rows()
    rows = harness.controller.queue_rows_changed.emit.call_args.args[0]
    harness.runtime.cancel_job(rows[position].id)

    assert harness.recorder.is_recording and not harness.recorder.capture_canceled
    assert len(listed(harness)) == 2
    harness.controller.executor.run()
    harness.runtime.stop_recording()
    harness.controller.finalizer_executor.run()
    harness.controller.executor.run()
    harness.paste()
    expected = [w for i, w in enumerate(words) if i != position] + ["still talking"]
    assert [text for _window, text in harness.desk.pasted] == expected


def test_a_waiting_paste_is_listed_and_can_be_dropped(harness, monkeypatch):
    monkeypatch.setattr(transcription, "QUEUE_ROW_AFTER_S", 0.0)
    harness.dictate("first")
    harness.desk.held = True
    harness.controller.executor.run()
    harness.paste()
    assert listed(harness) == [("Editor", "ready")]

    harness.runtime.cancel_job(harness.runtime._queue.entries()[0].id)
    harness.desk.held = False
    harness.paste()

    assert listed(harness) == []
    assert harness.desk.pasted == []
    assert harness.words_in_history() == ["first"]
