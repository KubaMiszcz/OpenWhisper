"""Dictations waiting for the transcription slot, or for their paste.

Bookkeeping only: no Qt, no engine, no clipboard. TranscriptionRuntime changes
an entry from its own threads, so every method takes the queue's lock.
"""

from __future__ import annotations

import dataclasses
import itertools
import threading
import time
from typing import Any, Optional

#: Stopped; its audio is being saved.
FINALIZING = "finalizing"
#: Saved; waiting for the slot.
QUEUED = "queued"
#: In the slot.
ACTIVE = "active"
#: Transcribed; waiting to be pasted.
READY = "ready"


@dataclasses.dataclass(frozen=True)
class Paste:
    """One finished transcript, kept until it is pasted."""

    transcript: str
    job: Any
    #: Why the words aren't what was asked for, or "".
    notice: str
    before_cleanup: Optional[str]
    html: str
    route_failed: bool
    timing: Any


@dataclasses.dataclass(frozen=True)
class JobRow:
    """What the overlay shows of one queued dictation."""

    id: int
    title: str
    #: "saving", "waiting", "processing", "transcribing", "cleaning",
    #: "rewriting" or "ready".
    state: str
    #: When its recording stopped, and when it was done; monotonic.
    since: float
    until: Optional[float] = None
    #: How far the transcription is, where the engine says.
    progress: Optional[float] = None


_ids = itertools.count(1)


@dataclasses.dataclass(eq=False)
class QueuedDictation:
    """One stopped dictation from its stop until it is pasted or dropped."""

    #: The recording's JobContext; its cancel event cancels this dictation.
    context: Any
    #: The window it pastes into; dictations for one window keep their order.
    window_key: tuple
    #: That window's title; kept here, as a finished job's context is reset.
    title: str = ""
    state: str = FINALIZING
    paste: Optional[Paste] = None
    id: int = dataclasses.field(default_factory=lambda: next(_ids))
    since: float = dataclasses.field(default_factory=time.monotonic)
    ready_at: Optional[float] = None
    #: What the slot is doing with it, and how far that is.
    stage: str = "transcribing"
    progress: Optional[float] = None

    @property
    def canceled(self) -> bool:
        return self.context.cancel_requested.is_set()


class DictationQueue:
    """The dictations not yet finished, oldest first."""

    def __init__(self):
        self._lock = threading.Lock()
        self._entries: list[QueuedDictation] = []
        self._closed = False

    def add(self, context, window_key: tuple, title: str = "") -> QueuedDictation:
        entry = QueuedDictation(context, window_key, title)
        with self._lock:
            self._entries.append(entry)
        return entry

    def finish(self, entry: QueuedDictation) -> None:
        """Drop a dictation that was pasted, canceled or failed."""
        with self._lock:
            if entry in self._entries:
                self._entries.remove(entry)

    def entries(self) -> tuple[QueuedDictation, ...]:
        with self._lock:
            return tuple(self._entries)

    def entry_for(self, context) -> Optional[QueuedDictation]:
        with self._lock:
            return next((e for e in self._entries if e.context is context), None)

    def by_id(self, entry_id: int) -> Optional[QueuedDictation]:
        with self._lock:
            return next((e for e in self._entries if e.id == entry_id), None)

    def pending(self) -> bool:
        with self._lock:
            return bool(self._entries)

    def pending_for(self, window_key: tuple) -> bool:
        """Whether an earlier dictation has yet to be pasted into this window."""
        with self._lock:
            return any(e.window_key == window_key and not e.canceled for e in self._entries)

    def next_for_slot(self) -> Optional[QueuedDictation]:
        """The oldest dictation waiting for the slot, once its audio is saved."""
        with self._lock:
            if self._closed:
                return None
            for entry in self._entries:
                if entry.state in (FINALIZING, QUEUED):
                    return entry if entry.state == QUEUED else None
            return None

    def take_slot(self, entry: QueuedDictation) -> bool:
        """Move a waiting dictation into the slot; False when it left the line."""
        with self._lock:
            if self._closed or entry not in self._entries or entry.state != QUEUED:
                return False
            entry.state = ACTIVE
            return True

    def pasteable(self) -> list[QueuedDictation]:
        """Transcripts that are next in line for their own window."""
        with self._lock:
            if self._closed:
                return []
            blocked: set[tuple] = set()
            ready = []
            for entry in self._entries:
                if entry.state == READY and entry.window_key not in blocked:
                    ready.append(entry)
                if not entry.canceled:
                    blocked.add(entry.window_key)
            return ready

    def waiting_to_paste(self) -> bool:
        with self._lock:
            return not self._closed and any(e.state == READY for e in self._entries)

    def newest_cancelable(self) -> Optional[QueuedDictation]:
        """The newest dictation no Cancel has reached yet."""
        with self._lock:
            return next((e for e in reversed(self._entries) if not e.canceled), None)

    def close(self) -> None:
        """At shutdown: start and paste nothing more; audio stays for recovery."""
        with self._lock:
            self._closed = True
