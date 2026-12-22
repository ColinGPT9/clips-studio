"""Files Clips Kitty itself saved into a person's folder, in this run of the app.

Someone who exports into the folder they record into would otherwise see a
finished clip taken for a new recording and clipped again (server/folders.py
asks here before it takes one). In memory only: a watched folder writes down
every file it sees within seconds, and an export finishes long before the
app can be closed and opened again. Standard library only.
"""

from __future__ import annotations

import os
import threading

_lock = threading.Lock()
_made: set[str] = set()


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def note(*paths) -> None:
    """These files were just saved by the app."""
    with _lock:
        _made.update(_key(p) for p in paths if p)


def is_own(path) -> bool:
    with _lock:
        return _key(path) in _made
