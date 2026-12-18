""""Start nothing new": set while the desktop app gets ready to move the data
folder (Settings > "Where Clips Kitty keeps its files", core/storage_move.py).

Between the busy check and stopping the engine, a scheduled post, a watch run
or the next queued video could start and then be killed half way. While this
is held, the queue workers, the publisher and the channel watcher take no new
work; what is already running carries on, and the app waits for it. Process
local: the engine that holds it is the one about to be stopped.
"""

from __future__ import annotations

import threading

_held = threading.Event()


def hold() -> None:
    _held.set()


def release() -> None:
    _held.clear()


def held() -> bool:
    return _held.is_set()
