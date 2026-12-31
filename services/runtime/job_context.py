"""The state one recording, and the job that follows it, owns.

TranscriptionRuntime holds two references: the recording being made, and the
job in the workflow slot. Today both are the same context, reused from one
dictation to the next.
"""

from __future__ import annotations

import dataclasses
import threading
from typing import Any, Optional

from services.audio.recording_journal import JobRecording
from services.cleanup.cleanup_profiles import CleanupProfile
from services.speech import dictation_pipeline
from services.speech.incremental_dictation import IncrementalDictation


@dataclasses.dataclass
class StopTiming:
    """Monotonic timestamps owned by one stopped recording's job slot."""

    requested_at: float
    processing_at: float
    result_at: float | None = None


@dataclasses.dataclass
class RemoteRecording:
    """One capture's host reply. Only decoder workers wait for it."""

    backend: Any
    ready: threading.Event = dataclasses.field(default_factory=threading.Event)
    # None until accepted. Older hosts accept without issuing an ID ("").
    recording_id: str | None = None
    error: str = ""

    def wait_for_host(self) -> bool:
        self.ready.wait()
        return self.recording_id is not None


@dataclasses.dataclass
class StoppedRecording:
    """What the recorder knew about a capture once it stopped.

    Read before the job runs: a queued dictation's recorder is by then making
    the next one.
    """

    echo_reference: Any = None
    preview_text: str = ""
    duration: Optional[float] = None
    capture_error: Optional[str] = None
    mic_start: Optional[float] = None
    pause_spans: tuple = ()
    file_size: Optional[int] = None
    #: Why nothing can be transcribed, or "".
    failure: str = ""


@dataclasses.dataclass(eq=False)
class JobContext:
    """One recording and its job. Compared by identity."""

    # -- set while recording, then read by the job --

    #: The recording's DictationJob from its start until its job ends;
    #: uploads never inherit one.
    job: Optional[dictation_pipeline.DictationJob] = None
    #: The job whose live preview is published: from just after
    #: recording.started until just before recording.stopped or
    #: recording.canceled. Read and changed under the runtime's _job_lock.
    previewing: Optional[dictation_pipeline.DictationJob] = None
    recording_profile: Optional[CleanupProfile] = None
    profile_settings: Optional[dict[str, Any]] = None
    auto_profiles: tuple[CleanupProfile, ...] = ()
    #: The recording started with standard cleanup on and nothing else asked for.
    standard_cleanup: bool = False
    meeting_asr: Any = None
    meeting_mode: str = ""
    remote_recording: Optional[RemoteRecording] = None
    #: Parallel system-audio loopback capture for post-stop AEC.
    echo_capture: Any = None
    #: The walkthrough job's WalkthroughSession, from its start until the job
    #: ends; read and changed under the runtime's _job_lock.
    walkthrough: Any = None
    #: Decodes a long dictation's completed windows while it is recorded.
    incremental: IncrementalDictation = dataclasses.field(
        default_factory=IncrementalDictation)
    #: This dictation may wait in the queue: it pastes into its own window,
    #: and the next one may be recorded while it is transcribed.
    queued: bool = False
    #: An earlier dictation has yet to reach the same window, so the text
    #: around the caret is read just before this one is pasted.
    defer_caret: bool = False
    stopped: Optional[StoppedRecording] = None

    # -- the job in the slot --

    #: Outlives the individual transcribe calls, which reset a backend's own
    #: cancel flag. Each job gets its own, so the next job never un-cancels one
    #: whose filters or routing are still being stopped.
    cancel_requested: threading.Event = dataclasses.field(
        default_factory=threading.Event)
    #: The job being worked on. The worker, delivery and history read only
    #: this, copied to a local first.
    active_job: Optional[dictation_pipeline.DictationJob] = None
    #: The result was delivered (or its failure reported): the slot is held
    #: only while history or the audio is saved, and a Cancel has nothing left
    #: to stop. Read and changed under the runtime's _job_lock.
    saving: bool = False
    #: The stopped recording's WAV and journal, this job's alone.
    audio: Optional[JobRecording] = None
    stop_timing: Optional[StopTiming] = None
    cancel_started_at: float = 0.0
    #: Why the most recent cleanup pass fell back to raw text, or None.
    last_cleanup_failure: Optional[str] = None
    #: The cleanup profile that pass formatted with, or None.
    formatting_profile: Optional[CleanupProfile] = None
    #: Why an action got different words than it asked for (its transform
    #: couldn't run); set by the worker, shown with the outcome.
    shaping_notice: str = ""
    #: Rich-text alternative for the transcript being delivered, set by the
    #: worker before it emits transcription_completed.
    delivery_html: str = ""
    #: The same transcript before snippets expanded, set alongside: what Stats
    #: count as words said.
    spoken_text: str = ""
    #: Stats-only counts for the transcript being delivered: snippets,
    #: dictionary corrections, a walkthrough's screenshots.
    stats_counts: dict = dataclasses.field(default_factory=dict)
    #: A rewrite claimed the slot and has not been submitted yet.
    rewrite_pending: bool = False
    #: The failure being reported is a CommandRefused; set by the worker just
    #: before transcription_failed, read by on_transcription_error.
    refused: bool = False
    #: A text filter answered that it handled the words: save them, but deliver
    #: nothing. Set by the worker, read by on_transcription_complete.
    filter_canceled: bool = False
    #: Route by voice's judge couldn't answer, so the words are pasted; with
    #: Route by voice a notice says why. Set by the worker, read by _deliver.
    route_failed: bool = False
    #: Dictation lands in whatever application the hotkey was pressed in, so
    #: its result is copied and pasted. An upload is started from inside the
    #: window and its result stays there. Set after the slot is claimed.
    deliver_to_clipboard: bool = True
    retry_entry_id: Optional[str] = None
    retranscription: bool = False
    remote_retry_exhausted: bool = False

    def forget_recording(self) -> None:
        """Drop what a recording chose, so no later job inherits it."""
        self.meeting_asr = None
        self.meeting_mode = ""
        self.job = None
        self.previewing = None
        self.recording_profile = None
        self.profile_settings = None
        self.auto_profiles = ()
        self.queued = False
        self.defer_caret = False

    def reset_after_job(self) -> None:
        """Clear one job's results once it gives up the slot.

        The cancel event and the early decoder stay; the next claim replaces
        the event and the next recording restarts the decoder.
        """
        self.meeting_asr = None
        self.meeting_mode = ""
        self.job = None
        self.recording_profile = None
        self.profile_settings = None
        self.auto_profiles = ()
        self.active_job = None
        self.audio = None
        self.stopped = None
        self.saving = False
        self.stop_timing = None
        self.formatting_profile = None
        self.shaping_notice = ""
        self.delivery_html = ""
        self.spoken_text = ""
        self.stats_counts = {}
        self.rewrite_pending = False
        self.refused = False
        self.filter_canceled = False
        self.route_failed = False
        self.deliver_to_clipboard = True
        self.retry_entry_id = None
        self.retranscription = False
        self.remote_retry_exhausted = False
