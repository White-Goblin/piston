"""Which state frames answer a resync, so a correction it makes can be counted (pure, no Home Assistant imports).

When a resync is requested, every group Home Assistant knows is marked for RESYNC_WINDOW seconds. The first frame of a
marked group within the window is compared with the value Home Assistant had; later frames, and frames after the window,
are ordinary pushes and are not compared.
"""
from __future__ import annotations

import time
from typing import Callable, Iterable

RESYNC_WINDOW = 10  # seconds a resync's reply may take to arrive


class ResyncWatch:
    def __init__(self, clock: Callable[[], float] = time.monotonic, window: float = RESYNC_WINDOW):
        self._clock, self._window = clock, window
        self._marked: set[str] = set()
        self._until = float("-inf")

    def mark(self, names: Iterable[str]) -> None:
        """A resync was requested: the next frame of each of these groups is its answer."""
        self._marked = set(names)
        self._until = self._clock() + self._window

    def clear(self) -> None:
        self._marked = set()

    def take(self, name: str) -> bool:
        """True once for the first frame of a marked group inside the window (the caller compares it)."""
        if name not in self._marked:
            return False
        self._marked.discard(name)
        return self._clock() <= self._until


class Reconciliation:
    """Counters for the diagnostics download: kept in memory, reset with the entry."""

    def __init__(self):
        self.power_corrections = 0
        self.group_corrections: dict[str, int] = {}
        self.last_correction: dict | None = None
        self.resyncs_requested = 0

    def as_dict(self) -> dict:
        return {"power_corrections": self.power_corrections, "group_corrections": dict(self.group_corrections),
                "last_correction": dict(self.last_correction) if self.last_correction else None,
                "resyncs_requested": self.resyncs_requested}
