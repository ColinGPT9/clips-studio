"""What closing Clips Kitty now would interrupt (GET /unfinished).

The desktop app asks this once, for at most two seconds, before it closes
(ui/src/main/index.ts), and names each thing in one question. So the list
holds only work that is RUNNING and that a person would miss: a queue with
videos only waiting is not in it, because those wait just as well with the
app closed.

Each item is {"what", "title", "next"}. `next` is what really happens to it,
which differs per kind:

    carries_on    back in the queue, and it runs again by itself at the next
                  start (StateDB.recover_interrupted_jobs)
    press_start   back in the queue, but the queue is stopped, so it waits
                  for Start queue
    press_retry   a dub in a paid voice: Worker._hold_paid_dubs never pays for
                  it a second time by itself
    sends_rest    a watched channel's posts: the ones not sent yet go out at
                  the next start (server/automation.py)
    check_account a post on its way: never sent again by itself, since it may
                  have arrived (StateDB.recover_running_publish_jobs)
    models_page, settings   a download that carries on once started again
    make_again    lived only in this process: it has to be made again
    joins_next    a campaign being joined: its page is read again, and Join is
                  pressed only if it still shows not joined (server/clipto.py)
    looks_next    a link in a campaign site's form: the person's list there says
                  whether it went in, and the row says so when it can't tell
                  (server/clipto_links.py, server/clipto_vyro.py)

Work that is not a row anywhere (a thumbnail, an animation, a voice-over, an
upload inside a request) is noted here with during() while it runs, in memory
only: it is gone with the engine.
"""

from __future__ import annotations

import itertools
import json
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

_lock = threading.Lock()
_ids = itertools.count(1)
_now: dict[int, tuple[str, str, list[int], str]] = {}

# jobs.type -> what the question calls it.
_JOBS = {"process": "video", "render": "clip", "translate": "translation",
         "editor_languages": "translation", "editor_layout": "layout"}


@contextmanager
def during(what: str, clip_ids: Iterable = (), *, after: str = "make_again", title: str = "") -> Iterator[None]:
    """Note `what` ("upload", "thumbnail", "animation", "voiceover") as running
    until the block ends, however it ends. `after` is the item's `next`,
    `title` its name when that isn't its clip's."""
    ids = [int(c) for c in clip_ids if str(c).isdigit()]
    with _lock:
        key = next(_ids)
        _now[key] = (what, after, ids, title)
    try:
        yield
    finally:
        with _lock:
            _now.pop(key, None)


def count(*whats: str) -> int:
    """How many of these are noted as running now."""
    with _lock:
        return sum(what in whats for what, *_ in _now.values())


def _clip_title(con, clip_id) -> str:
    row = con.execute("SELECT title, hook FROM clips WHERE id = ?", (clip_id,)).fetchone()
    return ((row["title"] or row["hook"] or "") if row else "").strip()


def _one_title(con, clip_ids: list) -> str:
    """The clip's title when there is just one; several have no one name."""
    return _clip_title(con, clip_ids[0]) if len(clip_ids) == 1 else ""


def _job(con, job, *, paused: bool, data_dir) -> dict:
    try:
        payload = json.loads(job["payload"] or "{}")
    except ValueError:
        payload = {}
    title = (job["title"] or "").strip()
    after = "press_start" if paused else "carries_on"
    if job["type"] == "process" and not title:
        row = con.execute("SELECT title FROM videos WHERE video_id = ?", (job["video_id"],)).fetchone()
        title = ((row["title"] or "") if row else "").strip()
    elif job["type"] == "render":
        title = title or _clip_title(con, payload.get("clip_id"))
    elif job["type"] == "editor_layout":
        after = "carries_on"   # its own worker runs while the queue is stopped too
    if job["type"] in ("translate", "editor_languages"):
        title = title or _one_title(con, payload.get("clip_ids") or [])
        from voice import paid_dub

        try:
            if paid_dub(data_dir, payload):
                after = "press_retry"
        except (ValueError, AttributeError):
            pass   # settings that can't be read: the job goes back in the queue
    return {"what": _JOBS.get(job["type"], "video"), "title": title, "next": after}


def items(db, *, data_dir, editor_lane=None) -> list[dict]:
    """Everything running now, videos first."""
    from core import queue

    out = []
    d = db()
    try:
        con = d.conn
        paused = queue.is_paused(d)
        for job in con.execute("SELECT * FROM jobs WHERE status = 'running' ORDER BY id").fetchall():
            out.append(_job(con, job, paused=paused, data_dir=data_dir))
        for post in con.execute("SELECT request, clip_id FROM publish_jobs WHERE status = 'running'").fetchall():
            try:
                title = str(json.loads(post["request"] or "{}").get("title") or "")
            except (ValueError, AttributeError):
                title = ""
            out.append({"what": "upload", "title": title.strip() or _clip_title(con, post["clip_id"]),
                        "next": "check_account"})
        with _lock:
            noted = list(_now.values())
        out += [{"what": what, "title": title or _one_title(con, ids), "next": after}
                for what, after, ids, title in noted]
        if editor_lane is not None:
            # One waiting for the lane is lost with it too: its jobs live in memory.
            out += [{"what": "export", "title": _clip_title(con, j.get("clip_id")) or str(j.get("name") or ""),
                     "next": "make_again"}
                    for j in editor_lane.jobs() if j.get("status") in ("queued", "running")]
    finally:
        d.close()
    from llm import pulls

    out += [{"what": "model", "title": tag, "next": "models_page"} for tag in sorted(pulls.running())]
    try:
        from transcription import dml_whisper_download

        if dml_whisper_download.JOB.running():
            out.append({"what": "speech_model", "title": "", "next": "settings"})
    except Exception:
        pass   # a copy without the DirectML parts has no such download
    return out
