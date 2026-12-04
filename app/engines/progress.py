"""How far the running conversion has got, for the progress card.

The worker process sets the file to write to (``begin``); engines call ``report(0..1)`` or ``step(i, n)``
as they go. The app reads the file a few times a second. Only real work moves it: a step is a page drawn, a
file packed, a share of the sound converted. The last few percent stay for checking and saving the result,
so the card never says 100 % before the file is really there.
"""

from __future__ import annotations

import os
import time

CAP = 0.97  # the rest is checking and saving

_path: str | None = None
_written = 0.0
_at = 0.0


def begin(path: str | None) -> None:
    global _path, _written, _at
    _path, _written, _at = path, 0.0, 0.0


def end() -> None:
    begin(None)


def report(frac: float) -> None:
    """Never goes backwards; written at most every 0.15 s unless it jumped by 5 % or more."""
    global _written, _at
    if _path is None:
        return
    frac = min(CAP, max(0.0, float(frac)))
    if frac <= _written:
        return
    now = time.monotonic()
    if now - _at < 0.15 and frac - _written < 0.05:
        return
    tmp = _path + ".tmp"
    try:
        with open(tmp, "w", encoding="ascii") as f:
            f.write(f"{frac:.4f}")
        os.replace(tmp, _path)  # the app never reads half a number
    except OSError:
        return  # the app was reading it just then; the next step writes again
    _written, _at = frac, now


def step(done: int, total: int, lo: float = 0.0, hi: float = 0.9) -> None:
    """``done`` of ``total`` items finished, mapped onto lo..hi (the part after hi is checking the result)."""
    if total > 0:
        report(lo + (hi - lo) * min(done, total) / total)
