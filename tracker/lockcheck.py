"""Remember the day-lock answer between live prices.

The live watcher asks "are new trades locked today?" for every stock on every price. The answer only depends on
the files it is worked out from and on the minute (a cool-down ends by the clock), so it is worked out again when
one of those changes, on the very next price, and never kept for a set time.
"""
from __future__ import annotations

import os
from typing import Any, Callable, Iterable, Optional


def _stamp(path: Any) -> Optional[tuple]:
    """What changes when a file is saved, replaced or edited; None when it isn't there."""
    try:
        s = os.stat(path)
    except FileNotFoundError:
        return None
    return s.st_ino, s.st_mtime_ns, s.st_size


class Remembered:
    """The last answer and what it was for. No lock: the page's reads must never hold up the watcher's, so two
    threads may work it out at once, and each then keeps a matching (key, answer) pair."""

    def __init__(self) -> None:
        self._last: Optional[tuple] = None

    def get(self, when: Any, files: Iterable[Any], work: Callable[[], Any]) -> Any:
        try:
            key = (when, tuple(_stamp(p) for p in files))   # before the work: a file saved meanwhile is seen next time
        except OSError:
            return work()   # can't tell whether a file changed: work it out every time, as before
        last = self._last
        if last is not None and last[0] == key:
            return last[1]
        answer = work()
        self._last = (key, answer)
        return answer
