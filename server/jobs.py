"""Background workers processing the SQLite job queue.

One worker, sequential jobs: video processing saturates the GPU/CPU anyway,
so parallel jobs on consumer hardware only make everything slower. The queue
lives in SQLite, so it survives restarts; jobs left 'running' by a crash are
re-queued at startup, and the pipeline resumes from its last completed stage.

The one exception is a Layout change in the editor (LAYOUT_JOBS): the
person's own click, waited for with the editor open, seconds to a minute of
work. It has a thread of its own beside the pipeline worker, one change at
a time, so it never waits behind a video being processed nor for a paused
queue. Same jobs table, rows, events and start-up recovery; the pipeline
worker never claims one.

Job types:
  process - {"url": ...}                       full pipeline for one video
  render  - {"clip_id", "start"?, "end"?}      re-render one clip (edited
                                               timestamps and/or captions)
"""

import copy
import json
import threading
import time
import traceback
from pathlib import Path

from core import cancel, own_files, progress, queue, storage_hold
from core.cancel import CancelledError
from core.paths import discard
from core.prefetch import Prefetcher
from core.state import StateDB
from server import feedback, unfinished
from server.events import broadcaster

# Per-job logs kept on disk. Enough to cover a long overnight batch and its
# retries; older ones are pruned so the folder can't grow without limit.
_KEEP_LOGS = 50

# The editor's Layout changes (kitty_editor/relayout.py): run by the Layout
# worker beside the pipeline worker, never by the pipeline worker itself.
LAYOUT_JOBS = ("editor_layout",)

# One re-render of a clip at a time, and never while Clips Kitty Editor's
# export is being taken in as that clip's file (kitty_editor/intake.py,
# editor suite step K2): both take the clip's lock.
_CLIP_LOCKS: dict[int, threading.Lock] = {}
_CLIP_LOCKS_GUARD = threading.Lock()

# A render job that would go over an editor export the person never chose to
# replace (E5): the job fails with this, and the export stays.
PROJECT_EXPORT_KEPT = ("This clip was changed in the editor since this was asked for, so nothing was "
                       "applied: applying it would replace the video you exported from the editor. "
                       "Apply your changes again to choose.")


def clip_lock(clip_id) -> threading.Lock:
    """The lock a re-render of this clip holds while it runs."""
    with _CLIP_LOCKS_GUARD:
        return _CLIP_LOCKS.setdefault(int(clip_id), threading.Lock())

# (base, weight, label) per pipeline stage, folded into one overall progress
# figure. Kept identical to the UI's STAGES in ui/src/renderer/src/lib/
# jobProgress.ts, so the app and an integration's dock never show different
# percentages for the same job.
_STAGES = {
    "download": (0.0, 0.15, "Downloading video"),
    # One more try over IPv4 after a download got no data (sources/ytdlp_common.py).
    "download_retry": (0.0, 0.15, "Download stalled, trying again over IPv4"),
    "downloaded": (0.15, 0.0, "Downloaded"),
    # The one-time H.264 conversion of an AV1/VP9/H.265 file (core/pipeline.py).
    "converting source to H.264": (0.15, 0.0, "Converting video to H.264 (one time)"),
    "transcribe": (0.15, 0.25, "Transcribing speech"),
    "signals": (0.40, 0.05, "Analyzing audio & visuals"),
    "analyze": (0.45, 0.20, "Finding the best moments"),
    "ranking": (0.65, 0.05, "Ranking the best moments"),
    # A Marketplace plugin saying what happens in the moments (plugins/steps.py).
    "understand": (0.65, 0.05, "Understanding the moments"),
    # The local vision model looking at the finalists' frames before ranking
    # (analysis/game_vision.py, sports/*/look.py).
    "looking": (0.65, 0.05, "Looking at the best clips"),
    "reactions": (0.70, 0.08, "Scoring on-screen reactions"),
    # A Marketplace plugin suggesting edits for the clips (plugins/steps.py).
    "edit": (0.70, 0.08, "Suggesting edits"),
    "render": (0.78, 0.22, "Rendering clips"),
}

# The one-time H.264 conversion has no share of the bar (weight 0.0): taking
# one would move every later stage. Its own percentage goes in the label, and
# the time left is the conversion's alone, measured from when it started.
# Extrapolating the whole job from a bar frozen at 15% gave an estimate that
# only grew while it ran (#309). Kept identical to jobProgress.ts.
CONVERT_STAGE = "converting source to H.264"
# Below this share converted, a time left for the conversion is noise.
CONVERT_ETA_FROM = 0.03


def apply_max_clips(cfg: dict, n: int) -> None:
    """A job's Max clips (#258) on its copy of the config: only the n
    highest-scoring clips are kept, and the others are never rendered
    (analysis/fusion.py). The rerank pool is at least as big as the ask, up to
    10: ranking is batched, and one head-to-head call over 30 or 50 clips is
    not reliable."""
    cfg["clips"]["max_clips_per_video"] = n
    pool = cfg.setdefault("scoring", {}).get("rerank_pool", 8)
    cfg["scoring"]["rerank_pool"] = max(pool, min(n, 10))


class Worker(threading.Thread):
    def __init__(self, config: dict):
        super().__init__(daemon=True, name="pipeline-worker")
        self.config = config
        self.db_path = Path(config["paths"]["data_dir"]) / "state.db"
        self.logs_dir = Path(config["paths"]["data_dir"]) / "logs"
        self.prefetch = Prefetcher(
            self.db_path, Path(config["paths"]["data_dir"]) / "downloads"
        )
        self._wake = threading.Event()
        # Not "_stop": that is threading.Thread's own, and join() calls it.
        self._halt = threading.Event()
        # The Layout worker (run_layouts): its own wake-up, and it starts
        # claiming only once run() has put back the jobs a crash left
        # running, so it never takes one that is then queued again.
        self._layout_wake = threading.Event()
        self._recovered = threading.Event()
        self._layout_thread: threading.Thread | None = None
        # The job the pipeline worker is running, for its progress events;
        # the Layout worker's job is known per thread (_on_progress).
        self._main_job: int | None = None
        self._here = threading.local()
        # Latest progress per running job, for a client that was not connected
        # to /ws when the events went out, such as a dock opened mid-run.
        self._progress: dict[int, dict] = {}
        self._progress_lock = threading.Lock()
        # The clips an export on the editor lane is making, or is about to:
        # Make clips again keeps them. The app sets it (server/api.py); the
        # lane's jobs live only in its memory. The clips a request is
        # publishing, copying or otherwise working with (core/in_use.py) are
        # kept too: core/remake.py adds them itself.
        self.clips_in_use = lambda: ()
        # The queued jobs that may not start now: a watched folder's, while
        # something is being recorded there. server/folders.py sets it.
        self.held_jobs = lambda db: ()

    def start(self) -> None:
        """The pipeline worker, and the Layout worker beside it."""
        super().start()
        self._layout_thread = threading.Thread(target=self.run_layouts, daemon=True,
                                               name="editor-layout-worker")
        self._layout_thread.start()

    def notify(self) -> None:
        """Called by the API when a job is enqueued, or when the queue is
        resumed — so resuming starts the next video at once instead of waiting
        out the idle poll."""
        self._wake.set()
        self._layout_wake.set()

    def notify_layout(self) -> None:
        """A Layout change was queued: the Layout worker takes it now."""
        self._layout_wake.set()

    def stop(self) -> None:
        """Both workers finish the job they are on and claim nothing more."""
        self._halt.set()
        self._wake.set()
        self._layout_wake.set()

    def _prune_logs(self) -> None:
        try:
            logs = sorted(
                self.logs_dir.glob("job_*.log"), key=lambda p: p.stat().st_mtime, reverse=True
            )
            for old in logs[_KEEP_LOGS:]:
                old.unlink(missing_ok=True)
        except Exception:
            pass  # housekeeping must never take down the worker

    def _hold_paid_dubs(self, db: StateDB) -> None:
        """A dub in a paid voice that the app was closed in the middle of
        waits for the person's Retry: run again, all of its sentences are
        paid for again, and nobody asked for that."""
        for job in db.conn.execute("SELECT id, payload FROM jobs WHERE status = 'running' AND type IN "
                                   "('translate', 'editor_languages')").fetchall():
            from voice import ENGINE_NAMES, paid_dub

            try:
                services = paid_dub(self.config["paths"]["data_dir"], json.loads(job["payload"] or "{}"))
            except (ValueError, AttributeError):
                continue         # settings that can't be read: the job itself says so
            if services:
                names = " and ".join(ENGINE_NAMES[s] for s in sorted(services))
                db.finish_job(job["id"], "failed", f"Clips Kitty was closed while it made this dub. Retry makes the "
                                                   f"whole dub again with {names} on your own account, so it waits "
                                                   "for you.")

    def run(self) -> None:
        db = StateDB(self.db_path)  # sqlite: one connection per thread
        # A Make clips again the app was closed in the middle of: every clip
        # from before gets its own file back where its row says, before any
        # job runs (core/remake.py). Nothing to do, and nothing done, after
        # any other run.
        from core import remake

        try:
            remake.recover(db, Path(self.config["paths"]["data_dir"]), busy=self.clips_in_use)
            self._hold_paid_dubs(db)
            requeued = db.recover_interrupted_jobs()
            if requeued:
                print(f"Re-queued {requeued} interrupted job(s)")
            # Videos orphaned mid-pipeline by a crash/force-close get marked failed
            # so they're never permanently "stuck" and can be deleted or retried.
            recovered = db.recover_stuck_videos()
            if recovered:
                print(f"Recovered {recovered} interrupted video(s) (marked failed)")
        finally:
            # A Layout change left running is queued again now: the Layout
            # worker may start.
            self._recovered.set()
        # One-time catch-up: organize the existing library into creator
        # profiles (no-op once every video is tagged).
        try:
            from creator import identity

            tagged = identity.backfill(db)
            if tagged:
                print(f"Creator profiles: organized {tagged} existing video(s)")
        except Exception as e:
            print(f"Creator backfill failed (non-fatal): {e}")

        # Pipeline progress events get tagged with the active job and fanned
        # out to UI clients.
        progress.set_handler(self._on_progress)

        while not self._halt.is_set():
            # Paused means "claim nothing new". The video already running is
            # left alone — throwing away an hour of finished GPU work because
            # someone wants the queue to stop after this one would be its own
            # kind of broken.
            # Also while the app gets ready to move the data folder
            # (core/storage_hold.py): nothing new may start then.
            # The exception is a job allowed on its own (queue.allow_solo).
            alone = queue.solo(db) if queue.is_paused(db) else None
            if alone == () or storage_hold.held():
                self._wake.wait(timeout=2.0)
                self._wake.clear()
                continue
            # LAYOUT_JOBS are the Layout worker's (run_layouts)
            job = db.claim_next_job(skip=LAYOUT_JOBS, ids=alone, held=self.held_jobs(db))
            if job is None:
                self._wake.wait(timeout=2.0)
                self._wake.clear()
                continue

            self._main_job = job["id"]
            with self._progress_lock:
                self._progress[job["id"]] = {
                    "started": time.time(), "fraction": 0.0, "stage": "", "label": "Starting",
                }
            payload = json.loads(job["payload"])
            vid = None
            # One log file per job, so a batch that ran overnight is still
            # diagnosable in the morning: the 400-line in-memory ring holds
            # minutes, and a failure six videos ago scrolled away long before
            # anyone came back to look at it.
            log_path = self.logs_dir / f"job_{job['id']}.log"
            if feedback.open_job_log(log_path):
                db.set_job(job["id"], log_path=str(log_path))
            broadcaster.publish({"type": "job", "job_id": job["id"], "status": "running"})
            broadcaster.publish({"type": "queue"})
            if job["type"] == "process":
                from sources.dispatch import identify

                _, vid = identify(payload["url"])
                # Recorded on the job so the queue can name and de-duplicate it
                # without every reader re-parsing payload JSON.
                if vid and not job["video_id"]:
                    db.set_job(job["id"], video_id=vid)
                cancel.set_active(vid)  # mark which video is genuinely running
                # How many Cancels the video had before this job: a Make clips
                # again counts any after it (core/remake.py), which the
                # pipeline's own fresh start can't clear.
                cancels_before = cancel.times_requested(vid)
                # Start every run from a clean slate. A cancel flag is sticky
                # (deleting a video, or an actual cancel, calls request_cancel
                # and nothing clears it), so a stale flag would make THIS fresh
                # job abort at the download's first progress callback — the
                # video "keeps getting cancelled" though nobody pressed cancel.
                # Any real cancel of this run re-sets the flag after this point.
                cancel.clear(vid)
            else:
                # A render or a translation downloads nothing, so the next
                # queued video's download starts beside it at once. A process
                # job starts it only once it has passed its checks (below).
                self.prefetch.maybe_start(db)
            remake = None  # a Make clips again job's run (below)
            try:
                if job["type"] == "process":
                    from core.pipeline import process_video

                    # Make clips again (core/remake.py): only a job that asks
                    # for it, and before any check, so a job that stops at one
                    # says too that nothing was replaced. It puts the old
                    # clips' files out of the run's way. Every other job is
                    # given the worker's own database, as always.
                    remake = self._remake(db, vid, payload, cancels_before)

                    # ALWAYS a private copy. The worker holds one config dict
                    # for the life of the process, so any mutation below would
                    # outlive the job that made it: with a queue of
                    # differently-configured videos, job 2's caption style
                    # silently lands on job 5. The guard that used to skip this
                    # copy was only correct while every mutation below stayed
                    # listed in it — a condition no one can keep true by hand
                    # across future edits. Copying a settings dict costs
                    # microseconds against an hour of video work.
                    cfg = copy.deepcopy(self.config)
                    # Checked before anything is downloaded, the next queued
                    # video included. A job failing here used to start that
                    # download on its way out, and the next job waited for the
                    # whole video only to fail the same check: a batch with no
                    # model downloaded every video in it.
                    self._check_plan(db, cfg, payload)
                    self._check_local_model(db, vid, cfg["llm"], payload)
                    self._check_local_server(db, vid, cfg["llm"], payload)
                    # Never race a half-written prefetch of THIS video; once it's
                    # settled, kick off the download of the NEXT queued video so
                    # it overlaps this job's GPU work.
                    self.prefetch.wait_for(vid)
                    self.prefetch.maybe_start(db)
                    if payload.get("podcast"):
                        # Multi-cam podcast: letterbox every clip, no tracking.
                        cfg["clips"]["podcast"] = True
                    if payload.get("two_people"):
                        # Both people on screen, one above the other
                        # (video/two_people.py).
                        cfg["clips"]["two_people"] = True
                    if payload.get("vertical_live"):
                        # An already-composed 9:16 live (core/modes.py): keep
                        # its layout, skip face tracking and reframing.
                        cfg["clips"]["vertical_live"] = True
                    if payload.get("gaming_scoring"):
                        # Scored as a gaming stream (analysis/gaming.py):
                        # in-game moments count, even with little said.
                        cfg["clips"]["gaming_scoring"] = True
                    if payload.get("gaming"):
                        # Gaming / Reaction (gaming/): the streamer's webcam
                        # over the game, or the game alone; the split set up
                        # before processing, when there was one.
                        cfg["clips"]["gaming"] = True
                        if payload.get("gaming_layout"):
                            cfg["clips"]["gaming_layout"] = payload["gaming_layout"]
                        if payload.get("gaming_remember"):
                            cfg["clips"]["gaming_remember"] = True
                    if "captions" in payload:
                        cfg["clips"]["captions"] = bool(payload["captions"])
                    if payload.get("min_score") is not None:
                        cfg["clips"]["min_score"] = int(payload["min_score"])
                    if payload.get("sport"):
                        # The Sports toggle (sports/): the match's moments,
                        # found and clipped by the sport's profile.
                        cfg["clips"]["sport"] = payload["sport"]
                    if payload.get("focus"):
                        # The person's direction (analysis/intent.py): adds
                        # points to what they asked for, and nothing else.
                        cfg["clips"]["focus"] = str(payload["focus"])
                    if payload.get("pipeline"):
                        # A plugin pipeline (plugins/): it picks the moments,
                        # and everything after that is made as usual.
                        cfg["clips"]["pipeline"] = payload["pipeline"]
                    for step in ("rate", "understand", "edit"):
                        # Rate & understand and Suggest edits (plugins/steps.py):
                        # plugins that look at the moments once they're found,
                        # and at the clips once they're chosen, in order.
                        chosen = payload.get(step)
                        if chosen:
                            cfg["clips"][step] = list(chosen) if isinstance(chosen, list) else [chosen]
                    if isinstance(payload.get("sport"), dict):
                        # The Sports toggle's Teams / players, and Custom's own
                        # words: directions too, so clips whose commentary
                        # names them get the points. Never guessed onto a clip
                        # that doesn't.
                        from sports import direction

                        wanted = direction(payload["sport"])
                        if wanted:
                            asked = cfg["clips"].get("focus") or ""
                            cfg["clips"]["focus"] = f"{asked} {wanted}".strip()
                    if payload.get("whole"):
                        cfg["clips"]["whole"] = True
                        for key in ("longform", "long_clips", "sport", "pipeline", "rate", "edit", "focus"):
                            cfg["clips"].pop(key, None)
                    if payload.get("long_clips"):
                        # TikTok monetization requires >60s: target 61-180s clips.
                        cfg["clips"]["min_duration"] = 61
                        cfg["clips"]["max_duration"] = 180
                    if payload.get("filter"):
                        cfg["clips"]["filter"] = payload["filter"]
                    if payload.get("hashtags"):
                        # Tags the request insisted on: every clip of this job
                        # carries them, on top of whatever the model writes.
                        cfg["clips"]["required_hashtags"] = list(payload["hashtags"])
                    if payload.get("max_clips"):
                        apply_max_clips(cfg, int(payload["max_clips"]))
                    if payload.get("caption_style"):
                        # Style chosen in the Generate bar: applied to every
                        # clip of this job (and persisted per clip).
                        cfg["clips"]["caption_style"] = payload["caption_style"]
                    if payload.get("watermark_profile_id"):
                        # Branding chosen in the Generate bar: resolve the
                        # profile to its config and apply it to every clip.
                        row = db.get_branding(int(payload["watermark_profile_id"]))
                        if row:
                            cfg["clips"]["watermark"] = json.loads(row["config"])
                    if payload.get("clipto"):
                        # A paid campaign's video (server/clipto.py): the "Ad"
                        # text, no logo where it bans them, and its length.
                        from server import clipto

                        clipto.for_job(cfg, payload["clipto"])
                    run_db = db if remake is None else remake.db
                    if remake is not None:
                        # A Cancel pressed while the checks above ran.
                        remake.check_cancelled()
                    if (payload.get("longform") or {}).get("shorts"):
                        # "Also make 9:16 Shorts": both formats in one job.
                        self._both_formats(run_db, job["id"], vid, payload, cfg)
                    elif payload.get("longform"):
                        # Separate longform system (1920x1080 horizontal),
                        # built on the same stages — Shorts path untouched.
                        from longform.process import process_longform

                        process_longform(payload["url"], cfg, run_db, payload["longform"])
                    else:
                        process_video(payload["url"], cfg, run_db, force=payload.get("force", False))
                    if remake is not None:
                        # Reached only when the run finished: a failure or a
                        # cancel raised past it, and a run the app closed
                        # halfway starts again from the queue. A Cancel the
                        # run never acted on still counts: one pressed after
                        # its last clip (while the creator's learning or the
                        # story reels finish), and one its own fresh start
                        # cleared (pressed before its download step was
                        # done). The job ends cancelled and nothing is
                        # replaced.
                        remake.check_cancelled()
                        self._note_remake(db, job["id"], remake.finish())
                elif job["type"] == "render":
                    # A render queued from the clip's own settings never
                    # goes over an editor export unless the person chose so
                    # (K2, E5): one queued before the export landed, or
                    # retried after it, is refused like the routes are.
                    self._rerender_clip(db, payload,
                                        keep_project_export=not payload.get("replace_project_edits"))
                elif job["type"] == "translate":
                    try:
                        self._translate_clips(db, payload)
                    finally:
                        _release_voice()
                elif job["type"] == "editor_languages":
                    try:
                        self._editor_languages(db, payload)
                    finally:
                        _release_voice()
                else:
                    raise ValueError(f"Unknown job type {job['type']!r}")
                db.finish_job(job["id"], "done")
                self._run_follow_up(db, job, payload)
                self._announce(db, job, "done")
            except CancelledError:
                if remake is not None:
                    remake.stopped("was cancelled")
                db.finish_job(job["id"], "cancelled", "Cancelled by user")
                self._announce(db, job, "cancelled")
                print(f"Job {job['id']} cancelled by user")
            except Exception as e:
                # Contained to this job on purpose: the video is marked failed
                # with its error, and the loop moves on to the next one. A
                # batch left running overnight must not stop at the first bad
                # URL and waste the remaining hours.
                traceback.print_exc()
                if remake is not None:
                    remake.stopped("failed")
                # Stored and shown, so anything key-shaped is taken out first.
                # A cloud provider's error is already written without the key;
                # this is the net for anything else that might echo one.
                from core.scrub import redact_secrets
                from llm.providers.base import LLMError

                # An AI failure is already in words a creator can act on, so
                # its message is stored as it is, as /agent/chat shows it.
                message = redact_secrets(e.message if isinstance(e, LLMError) else str(e))
                if not isinstance(e, LLMError):
                    from core.gpu import LOW_MEMORY_HINT, REINSTALL_HINT, damaged_torch, torch_short_of_memory

                    # A raw "DLL load failed" or WinError 193 says nothing a
                    # creator can act on; a damaged PyTorch copy needs a
                    # reinstall, and one Windows had no memory to load needs
                    # memory freed. The hint goes first so the cuts keep it.
                    if damaged_torch(e):
                        message = f"{REINSTALL_HINT}\n\n{message}"
                    elif torch_short_of_memory(e):
                        message = f"{LOW_MEMORY_HINT}\n\n{message}"
                if job["type"] == "process" and vid:
                    # Else the Dashboard's list says "queued" or "transcribed"
                    # for good. One that got further (done) is left alone.
                    db.fail_unfinished_video(vid)
                db.finish_job(job["id"], "failed", message[:2000])
                self._announce(db, job, "failed", message[:500])
            finally:
                self._main_job = None
                with self._progress_lock:
                    self._progress.pop(job["id"], None)
                cancel.set_active(None)
                feedback.close_job_log()
                self._prune_logs()

    def _on_progress(self, event: dict) -> None:
        """A progress event, tagged with its job and fanned out to the app:
        the Layout worker's job for an event from its thread, the pipeline
        worker's otherwise."""
        # Prefetch downloads belong to a FUTURE job, not the one running
        # now — never attribute them to it.
        if event.get("prefetch"):
            job_id = None
        else:
            layout_job = getattr(self._here, "job_id", None)
            job_id = layout_job or self._main_job
            if layout_job is not None:
                # The Layout worker's event: tagged, so the app's processing
                # bar (jobProgress.applyEvent) leaves the video's progress be.
                event = {**event, "job_type": "editor_layout"}
        if job_id is not None:
            span = self._span(job_id)
            if span is not None:
                # A job making both formats: the app draws this pass on
                # its part of the bar, as the worker's own figure does.
                event = {**event, "span": list(span)}
            self._record_progress(job_id, event)
        broadcaster.publish({"type": "progress", "job_id": job_id, **event})

    def run_layouts(self) -> None:
        """The Layout worker: the editor's Layout changes (LAYOUT_JOBS), one
        at a time, as soon as they are queued, while a video is being
        processed and while the queue is paused (each is a person's own
        click in the editor). Its own database connection; a Cancel of the
        video being processed never stops its work (core/cancel.py)."""
        while not self._recovered.wait(timeout=1.0):
            if self._halt.is_set():
                return
        cancel.ignore_active_video_here()
        progress.set_handler(self._on_progress)
        db = StateDB(self.db_path)  # sqlite: one connection per thread
        try:
            while not self._halt.is_set():
                if storage_hold.held():   # moving the data folder: start nothing new
                    self._layout_wake.wait(timeout=1.0)
                    self._layout_wake.clear()
                    continue
                try:
                    job = db.claim_next_job(only=LAYOUT_JOBS)
                except Exception as e:   # the database busy for long: try again shortly
                    print(f"Layout worker: could not read the queue: {e}")
                    job = None
                if job is None:
                    self._layout_wake.wait(timeout=1.0)
                    self._layout_wake.clear()
                    continue
                self._run_layout(db, job)
        finally:
            db.close()

    def _run_layout(self, db: StateDB, job) -> None:
        """One Layout change, ending as every job does: done, cancelled or
        failed with its sentence, announced to the app."""
        self._here.job_id = job["id"]
        with self._progress_lock:
            self._progress[job["id"]] = {
                "started": time.time(), "fraction": 0.0, "stage": "", "label": "Starting",
            }
        # Tagged with its type: it runs beside a video, and the app's
        # processing bar (jobProgress.applyEvent) must not take it for the
        # video's start.
        broadcaster.publish({"type": "job", "job_id": job["id"], "job_type": job["type"],
                             "status": "running"})
        broadcaster.publish({"type": "queue"})
        try:
            self._editor_layout(db, json.loads(job["payload"]))
            db.finish_job(job["id"], "done")
            self._announce(db, job, "done")
        except CancelledError:
            db.finish_job(job["id"], "cancelled", "Cancelled by user")
            self._announce(db, job, "cancelled")
            print(f"Job {job['id']} cancelled by user")
        except Exception as e:
            traceback.print_exc()
            from core.scrub import redact_secrets

            message = redact_secrets(str(e))
            try:
                db.finish_job(job["id"], "failed", message[:2000])
                self._announce(db, job, "failed", message[:500])
            except Exception as again:   # the worker must outlive one job
                print(f"Layout worker: job {job['id']} could not be marked failed: {again}")
        finally:
            self._here.job_id = None
            with self._progress_lock:
                self._progress.pop(job["id"], None)

    def _remake(self, db: StateDB, vid: str | None, payload: dict, cancels: int = 0):
        """A Make clips again job's run (core/remake.py), or None for every
        other job: one without `replace_untouched`, Process again included.
        `cancels` is how many times the video had been cancelled before the
        job started. It first waits, a little, for the video's clips to be
        free (a publish or an export of one under way), and ends with nothing
        changed if they aren't."""
        if not payload.get("replace_untouched") or not vid:
            return None
        from core import remake

        return remake.Run(db, vid, Path(self.config["paths"]["data_dir"]), busy=self.clips_in_use,
                          cancels=cancels, url=str(payload.get("url") or ""), wait=remake.START_WAIT)

    @staticmethod
    def _note_remake(db: StateDB, job_id: int, out: dict) -> None:
        """What a Make clips again did, on its job's row (jobs.result): the
        Queue page shows it under the job, and the job's "done" event carries
        it to the Library (_announce). A run that made no clips says so
        there, where its clips from before would otherwise look as if
        nothing happened. Never raises: the run is done either way."""
        from core.remake import summary

        try:
            db.set_job(job_id, result=json.dumps(summary(out)))
        except Exception as e:
            print(f"      (Make clips again: what it did couldn't be noted on its job: {e})")

    def _record_progress(self, job_id: int, event: dict) -> None:
        stage = _STAGES.get(event.get("stage") or "")
        if stage is None:
            return  # 'done', 'publish' and unknown stages do not move the figure
        base, weight, label = stage
        name = event.get("stage") or ""
        # As the app: a download with no byte figure yet is just starting.
        within = 0.0 if event.get("stage") in ("download", "download_retry") else 0.5
        if isinstance(event.get("fraction"), (int, float)):
            within = float(event["fraction"])
        elif isinstance(event.get("clip"), int) and event.get("total"):
            within = (event["clip"] - 1) / event["total"]
        elif isinstance(event.get("current"), int) and event.get("total"):
            within = max(0, event["current"] - 1) / event["total"]
        fraction = base + weight * min(1.0, max(0.0, within))
        if event.get("stage") == "render" and event.get("clip") and event.get("total"):
            label = f"Rendering clip {event['clip']}/{event['total']}"
        if event.get("plugin") and event.get("stage") in ("ranking", "understand", "edit"):
            # A Marketplace plugin rating or understanding the moments, or
            # suggesting edits for the clips: the bar may not move (it never
            # goes back), so the label says who is working.
            label = {"ranking": f"Rating moments with {event['plugin']}",
                     "understand": f"Understanding moments with {event['plugin']}",
                     "edit": f"Suggesting edits with {event['plugin']}"}[event["stage"]]
        converted = None
        if name == CONVERT_STAGE and isinstance(event.get("fraction"), (int, float)):
            converted = min(1.0, max(0.0, float(event["fraction"])))
            label = f"{label} · {round(converted * 100)}%"
        with self._progress_lock:
            entry = self._progress.get(job_id)
            if entry is None:
                return
            if entry.get("stage") != name:
                entry["stage_started"] = time.time()
            entry["stage_fraction"] = converted
            # The part of the bar this pass owns: all of it, except in a job
            # that makes both formats (_both_formats).
            lo, hi = entry.get("span", (0.0, 1.0))
            fraction = min(0.99, lo + (hi - lo) * fraction)
            entry["fraction"] = max(entry["fraction"], fraction)  # never moves backwards
            entry["stage"] = name
            entry["label"] = label

    def progress_snapshot(self, job_id: int) -> dict | None:
        """Where a running job is, in the same terms the app shows, or None if
        it is not running."""
        with self._progress_lock:
            entry = self._progress.get(job_id)
            if entry is None:
                return None
            entry = dict(entry)
        elapsed = max(0.0, time.time() - entry["started"])
        fraction = entry["fraction"]
        eta = None
        if entry["stage"] == CONVERT_STAGE:
            converted = entry.get("stage_fraction")
            if converted is not None and converted >= CONVERT_ETA_FROM:
                spent = max(0.0, time.time() - entry.get("stage_started", entry["started"]))
                eta = round(spent * (1 - converted) / converted)
        elif fraction >= 0.06:  # below this an estimate is noise; the UI waits too
            eta = round(elapsed * (1 - fraction) / fraction)
        return {
            "stage": entry["stage"],
            "label": entry["label"],
            "percent": round(fraction * 100),
            "eta_seconds": eta,
            "elapsed_seconds": round(elapsed),
        }

    def _announce(self, db: StateDB, job, status: str, error: str = "") -> None:
        """Tell the UI a job ended, and how much queue is left.

        `remaining` rides along so the renderer can put "2 videos remaining" in
        a desktop notification without a round trip — the user is not looking
        at the app when it matters."""
        remaining = len(db.queued_jobs())
        event = {
            "type": "job",
            "job_id": job["id"],
            "job_type": job["type"],
            "status": status,
            "title": job["title"] or "",
            "remaining": remaining,
        }
        # For integrations: which video this was and what it produced. A run
        # that found nothing, or a video already processed, emits no 'done'
        # progress event, so this is the one place a clip count always arrives.
        # Re-read the row: the video id is filled in after the job is claimed.
        row = db.get_job(job["id"])
        video_id = (row["video_id"] if row else "") or ""
        if video_id:
            event["video_id"] = video_id
            event["clips"] = db.conn.execute(
                "SELECT COUNT(*) FROM clips WHERE video_id = ?", (video_id,)
            ).fetchone()[0]
        # What a Make clips again did (_note_remake): the Library says it.
        # Other jobs have none, and their event is as it always was.
        if status == "done" and row is not None and "result" in row.keys() and row["result"]:
            try:
                event["result"] = json.loads(row["result"])
            except (TypeError, ValueError):
                pass
        if error:
            event["error"] = error
        broadcaster.publish(event)
        broadcaster.publish({"type": "queue"})

        # And tell whatever asked to be told. Only jobs submitted with a
        # webhook_url cost anything here, this is the one place every terminal
        # state passes through, and a delivery that fails is logged inside
        # deliver() rather than raised: the job is already finished either way.
        try:
            payload = json.loads(job["payload"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        if payload.get("webhook_url"):
            from server import webhooks

            webhooks.deliver(
                payload["webhook_url"],
                webhooks.body_for(event),
                payload.get("webhook_secret") or "",
            )

    def _translate_clips(self, db: StateDB, payload: dict) -> None:
        """Multilingual publishing: subtitle tracks for finished clips.

        Runs in two stages. `translate` produces the text and stores it for
        the creator to read and correct; `export` writes the files using
        that approved text. Splitting them means a mistranslation is caught
        before it is burned permanently into a video.

        Entirely separate from clip generation — it reads finished clips and
        writes new files. A failure here can never damage a clip."""
        import json as _json

        from core.pipeline import _safe_name
        from multilingual import glossary, publish

        data_dir = Path(self.config["paths"]["data_dir"])
        stage = payload.get("stage", "export")
        folder = Path(payload.get("folder") or data_dir)
        languages = payload["languages"]
        if (stage != "translate" and (payload.get("burn") or payload.get("dub") or payload.get("subtitles"))
                and not payload.get("without_project_edits")):
            # Asked again when the job runs (K2, E5), as a render job is: a
            # clip whose file became an editor export after the job was
            # queued is never translated from its old window without the
            # person's word. Before anything is written. Subtitle files
            # alone go ahead for a clip whose last editor export kept every
            # caption in place (KC, kitty_editor.intake.subtitles_follow).
            changed = db.project_export_clips(payload["clip_ids"])
            if changed and not (payload.get("burn") or payload.get("dub")):
                from kitty_editor.intake import captions_moved

                changed = captions_moved(db, changed)
            if changed:
                raise RuntimeError(
                    "A clip in this export was changed in the editor after the export was started, so "
                    "nothing was made. Start the export again to choose whether to make it without those "
                    "changes.")
        llm = self._translation_llm()
        written: list[str] = []

        n_clips = len(payload["clip_ids"])
        voice_checked = False
        dub_problems: list[str] = []
        stale: list[str] = []       # clips whose caption words changed while they were translating
        ai_failed: list = []        # why the AI could not translate (LLMError), across the clips
        saved = 0

        def reporter(index: int):
            """Per-clip progress folded into one 0..1 bar across the batch, so
            the UI can show a real percentage and a time estimate instead of
            just locking the buttons."""

            def report(label: str, done: int, total: int) -> None:
                within = (done / total) if total else 0.0
                progress.emit(
                    stage="multilingual",
                    message=label if n_clips == 1 else f"{label} · clip {index}/{n_clips}",
                    fraction=min(0.999, (index - 1 + within) / max(1, n_clips)),
                    clip=index,
                    total=n_clips,
                )

            return report

        for n, clip_id in enumerate(payload["clip_ids"], 1):
            clip = db.get_clip(int(clip_id))
            if clip is None:
                continue
            on_progress = reporter(n)
            on_progress("Reading the clip", 0, 1)
            opts = _json.loads(clip["render_opts"]) if clip["render_opts"] else {}
            lines = opts.get("caption_lines")
            if not lines:
                lines = self._caption_lines_for(db, clip, data_dir)
            if not lines:
                print(f"      (clip {clip_id} has no captions to translate)")
                continue
            vrow = db.conn.execute(
                "SELECT creator_id, title FROM videos WHERE video_id = ?",
                (clip["video_id"],),
            ).fetchone()
            terms = glossary.build(
                db,
                vrow["creator_id"] if vrow else None,
                vrow["title"] if vrow else "",
            )
            clip_path = Path(clip["path"]) if clip["path"] else None
            stem = _safe_name(clip["title"] or clip["hook"] or "", f"clip_{clip_id}")
            src_lang = self._source_language(clip["video_id"], data_dir)
            post = {
                "title": clip["title"] or "",
                "description": clip["description"] or "",
                "hashtags": _json.loads(clip["hashtags"]) if clip["hashtags"] else [],
            } if payload.get("translate_post", True) else None

            if stage == "translate":
                # Review pass: produce the text, write no files. Languages the
                # creator has already corrected are left exactly as they are.
                keep = {r["language"] for r in db.translations_for(int(clip_id)) if r["edited"]}
                if keep:
                    print(f"      Keeping your corrected text for: {', '.join(sorted(keep))}")
                results = publish.translate_only(
                    lines, languages, llm,
                    terms=terms, source_language=src_lang, post=post, keep=keep,
                    on_progress=on_progress, failed=ai_failed,
                )
                if ai_failed and not results:
                    continue
                # Read again just before saving: an editor export taken in
                # meanwhile may have given the clip new caption words (KC,
                # kitty_editor.intake.follow_captions). Translations of the
                # old words are then not saved (review r5).
                now = db.get_clip(int(clip_id))
                now_opts = _json.loads(now["render_opts"]) if now is not None and now["render_opts"] else {}
                if now is None or now_opts.get("caption_lines") != opts.get("caption_lines"):
                    stale.append(str(clip["title"] or clip["hook"] or f"clip {clip_id}"))
                    print(f"      Clip {clip_id}'s captions changed while it was translating: not saved")
                    continue
                for code, entry in results.items():
                    db.save_translation(
                        int(clip_id), code,
                        _json.dumps(entry["lines"], ensure_ascii=False),
                        _json.dumps(entry.get("post") or {}, ensure_ascii=False),
                    )
                saved += len(results)
                print(f"      Translated clip {clip_id} into {len(results)} language(s) — ready to review")
                continue

            # Export pass: reuse the reviewed text, so nothing is re-translated
            # and no correction is lost. A language with no saved translation
            # (batch runs, or one that failed) still translates on the fly.
            pre = {
                r["language"]: {
                    "lines": _json.loads(r["lines"]),
                    "post": _json.loads(r["post"] or "{}"),
                }
                for r in db.translations_for(int(clip_id))
            }
            # Marked before its files are written, which go only into the
            # person's folder: Make clips again keeps a clip exported in
            # other languages (core/remake.py). Nothing else reads the mark.
            from core.remake import note_language_export

            if payload.get("dub") and not voice_checked:
                # Once per job, before anything is written: when the person
                # chose their own voice app (Settings → Voice) and it is not
                # running, the job stops here and says why, rather than
                # dubbing in a voice nobody picked. With the built-in voice
                # chosen this contacts nothing.
                from voice import check_dub

                for note in check_dub(data_dir, languages, payload.get("voices") or {}):
                    print(f"      {note}")
                voice_checked = True
            note_language_export(db, clip, languages)
            written += publish.publish(
                lines, languages, folder, stem, llm,
                terms=terms,
                clip_path=clip_path if payload.get("include_video", True) else None,
                source_language=src_lang,
                burn=bool(payload.get("burn")),
                dub=bool(payload.get("dub")),
                want_subtitles=bool(payload.get("subtitles")),
                want_post=bool(payload.get("post_text")),
                voices_dir=data_dir / "voices",
                voice_choice=payload.get("voices") or {},
                post=post,
                clip_row=clip,
                config=self.config,
                data_dir=data_dir,
                pre_translated=pre,
                style=payload.get("style") or None,
                on_progress=on_progress,
                problems=dub_problems,
                failed=ai_failed,
            )
            own_files.note(*written)
        if stage != "translate":
            print(f"      Multilingual publish complete: {len(written)} file(s) in {folder}")
        stale_text = ""
        if stale:
            # The other clips' translations are saved; the job says which
            # were not, so the person translates them again from the new words.
            names = ", ".join(f'"{name}"' for name in stale)
            stale_text = (
                f"The captions of {names} were changed in the editor while translating, so those "
                "translations were not saved. Translate again to use the new words.")
        if ai_failed:
            # The AI could not be reached or refused. The original words are
            # never kept as if they were a translation; what was finished is.
            from llm.providers.base import LLMError

            said = [e.message for e in ai_failed]
            if saved:
                said.append("The translations finished before that are saved.")
            if written:
                said.append("The other files were made.")
            raise LLMError(ai_failed[0].kind, " ".join(dict.fromkeys(
                [*said, *([stale_text] if stale_text else []), *dub_problems])))
        if stale_text:
            raise RuntimeError(stale_text)
        if dub_problems:
            # A voice the person picked could not speak (their voice app was
            # closed during the job, say). The other files are written; the
            # job says what is missing rather than finishing as if all was
            # made.
            raise RuntimeError(" ".join(dict.fromkeys(dub_problems)))

    def _translation_llm(self):
        """The model translations use. Translation may run on its own local
        model (see llm.translation_model). With a cloud model chosen,
        translation uses it too: everything the local model would have done
        runs on the user's own key instead."""
        from core.pipeline import _with_usable_model
        from llm.registry import create_backend
        from llm.spec import is_local

        llm_cfg = dict(self.config["llm"])
        tm = str(llm_cfg.get("translation_model") or "").strip()
        if tm and is_local(llm_cfg.get("backend") or ""):
            llm_cfg["backend"] = tm if "/" in tm else f"ollama/{tm}"
            print(f"      Translating with {tm}")
        return create_backend(_with_usable_model(llm_cfg))  # one that's installed (#118)

    def _editor_languages(self, db: StateDB, payload: dict) -> None:
        """Other languages as editor tabs (step KF): the captions of the
        project's own tab translated (and spoken) per language, kept for the
        app to add as tabs (kitty_editor.languages). The project itself is
        not changed here: the editor may have it open."""
        from kitty_editor import languages, registry
        from multilingual import glossary
        from multilingual.dub import dub
        from multilingual.translate import translate_lines

        data_dir = Path(self.config["paths"]["data_dir"])
        project_id = str(payload["project_id"])
        manifest = registry.load(data_dir, project_id)
        video_id = (manifest.get("clip") or {}).get("video_id") or manifest.get("video_id")
        vrow = db.conn.execute("SELECT creator_id, title FROM videos WHERE video_id = ?",
                               (video_id,)).fetchone() if video_id else None
        terms = glossary.build(db, vrow["creator_id"] if vrow else None, vrow["title"] if vrow else "")
        llm = self._translation_llm()
        voices = payload.get("voices") or {}
        problems: list[str] = []
        work = languages.folder(data_dir, project_id) / "work"

        def report(label: str, done: int, total: int) -> None:
            progress.emit(stage="multilingual", message=label,
                          fraction=min(0.999, done / max(1, total)), project_id=project_id)

        def speak(lines, code, out):
            return dub(lines, code, None, out, data_dir / "voices", work, voice_id=voices.get(code) or None,
                       data_dir=data_dir, problems=problems, voice_only=True)

        if payload.get("dub"):
            from voice import check_dub

            for note in check_dub(data_dir, payload["languages"], voices):
                print(f"      {note}")
        languages.prepare(data_dir, project_id, payload["languages"],
                          translate=lambda lines, code: translate_lines(lines, code, llm, terms=terms),
                          speak=speak if payload.get("dub") else None, progress=report,
                          names=payload.get("names") or None)
        if problems:
            raise RuntimeError(" ".join(dict.fromkeys(problems)))

    def _editor_layout(self, db: StateDB, payload: dict) -> None:
        """The Layout picker (step KG): the new layout's lanes for a clip's
        editor project, and what they need (the heads in the webcams, or
        Auto's framed video), kept for the app to put in
        (kitty_editor.relayout). The project itself is not changed here:
        the editor may have it open."""
        from kitty_editor import registry, relayout

        data_dir = Path(self.config["paths"]["data_dir"])
        project_id = str(payload["project_id"])
        manifest = registry.load(data_dir, project_id)
        row = db.get_clip(int((manifest.get("clip") or {}).get("id") or 0))
        if row is None:
            raise RuntimeError("This clip isn't in Clips Kitty any more.")

        def report(label: str, done: int, total: int) -> None:
            progress.emit(stage="editor_layout", message=label,
                          fraction=min(0.999, done / max(1, total)), project_id=project_id)

        try:
            relayout.prepare(data_dir, project_id, {k: payload.get(k) for k in ("gaming", "crop")},
                             row=row, config=self.config, progress=report)
        except ValueError as e:
            raise RuntimeError(str(e)) from e

    def _source_language(self, video_id: str, data_dir: Path) -> str:
        try:
            from transcription.transcriber import detected_language

            return detected_language(video_id, data_dir / "transcripts")
        except Exception:
            return "en"

    def _caption_lines_for(self, db: StateDB, clip, data_dir: Path) -> list[dict]:
        """Caption lines rebuilt from the cached transcript when the clip
        didn't store edited ones."""
        try:
            import json as _json

            from core.models import ClipCandidate, Segment
            from video.captions import DEFAULT_STYLE, build_caption_lines, line_fit

            tpath = data_dir / "transcripts" / f"{clip['video_id']}.json"
            if not tpath.exists():
                return []
            data = _json.loads(tpath.read_text(encoding="utf-8"))
            segments = [Segment(**s) for s in data["segments"]]
            opts = _json.loads(clip["render_opts"]) if clip["render_opts"] else {}
            wpc = {**DEFAULT_STYLE, **(opts.get("caption_style") or {})}["words_per_caption"]
            cand = ClipCandidate(
                start=clip["start_s"], end=clip["end_s"], score=clip["score"] or 0
            )
            # One line per caption, in the box the burn draws it in.
            style = opts.get("caption_style") or (self.config.get("clips") or {}).get("caption_style")
            canvas = (1920, 1080) if opts.get("profile") else (1080, 1920)
            fit = line_fit(style, canvas, self._source_language(clip["video_id"], data_dir))
            return build_caption_lines(segments, cand, wpc, fit=fit)
        except Exception as e:
            print(f"      (could not rebuild captions: {e})")
            return []

    def _run_follow_up(self, db: StateDB, job, payload: dict) -> None:
        """Do what the request asked for AFTER the clips exist.

        "Process this video and publish them all" cannot be one step: queueing
        returns in a second and the clips appear an hour later. Asked from the
        chat box, the second half used to be dropped in silence — the video
        processed and nothing was ever published. The job carries the
        intention instead, and it is honoured here.

        Contained like the job itself: a publish that fails marks nothing
        failed, because the clips were still produced and that is what the job
        was. The reason goes in the log and the per-platform rows.
        """
        then = payload.get("then") or {}
        if then.get("action") != "publish":
            return
        video_id = job["video_id"] if "video_id" in job.keys() else ""
        if not video_id:
            return
        try:
            from server import woopsocial_service as woop

            if not woop.is_enabled(db) or not woop.has_key(
                Path(self.config["paths"]["data_dir"])
            ):
                print("  Publish skipped: WoopSocial is not set up.")
                return
            clip_ids = [int(c["id"]) for c in db.clips_for_video(video_id)]
            if not clip_ids:
                print("  Publish skipped: the run produced no clips.")
                return
            if payload.get("rate") or payload.get("understand"):
                # This job named plugins to rate or understand its moments:
                # if one didn't run, the clips wait for the person instead.
                # A job without them never reads the outcome for this.
                from core.outcome import failed_steps

                names = failed_steps(db.get_outcome(video_id))
                if names:
                    print(f"  Publish skipped: Clips Kitty made these clips without {', '.join(names)}, "
                          "so they wait for you to publish them.")
                    return
            from publish import targets
            from publish.errors import PublishError

            # A channel named for it is kept, or the publish stops here with
            # the reason: never "every channel" instead.
            platforms = targets.read_platforms(then.get("platforms"))
            choice = targets.read_accounts(targets.choice_from_args(then))
            platforms = targets.settle_platforms(platforms, choice, default="")
            choice = targets.keep_choice(choice, platforms)
            every_hours = float(then.get("every_hours") or 0)
            per_day = int(then.get("per_day") or 0)
            if not every_hours and not per_day:
                # Asked to publish, not told how fast. Everything at once is
                # the one answer that is always wrong: WoopSocial takes five
                # YouTube posts a day and rejects the rest.
                per_day = woop.DEFAULT_PER_DAY
            plan = {"per_day": per_day, "gap_hours": float(then.get("gap_hours") or 1)} if per_day else None
            if then.get("pinned"):
                # The accounts were kept when it was queued: a platform with
                # none had nothing connected then, and gets nothing now.
                left = [p for p in platforms if p not in choice]
                if left:
                    print(f"  Not publishing to {', '.join(left)}: nothing was connected there when "
                          "this video was queued.")
                platforms = [p for p in platforms if p in choice]
                if not platforms:
                    return
            else:
                # Queued while the channels couldn't be read (WoopSocial off,
                # or an older version): where several are connected now and
                # none was named, the posts wait for a person to pick.
                data_dir = Path(self.config["paths"]["data_dir"])
                open_ = woop.unpinned(choice, platforms)
                if open_:
                    try:
                        client = woop.make_client(data_dir)
                        rows = woop.connected_rows(client, woop.resolve_project(db, client))
                    except PublishError as e:
                        reason = (f"{e.message} The connected channels couldn't be read, so these clips "
                                  "weren't posted yet. Clips Kitty tries again by itself.")
                        held = woop.hold_unsent(db, clip_ids, open_, reason, retry=True, plan=plan)
                        print(f"  Publish held: {reason} ({held} post(s) in Schedule)")
                        platforms = [p for p in platforms if p not in open_]
                        rows = None
                    if rows is not None:
                        several = [p for p in open_ if sum(a["platform"] == p for a in rows) > 1]
                        if several:
                            reason = woop.several_message(several, rows)
                            held = woop.hold_unsent(db, clip_ids, several, reason, retry=False, plan=plan)
                            print(f"  Publish refused on {', '.join(several)}: {reason} "
                                  f"({held} post(s) in Schedule)")
                            platforms = [p for p in platforms if p not in several]
                    if not platforms:
                        return
            print(f"  Publishing {len(clip_ids)} clip(s) to {', '.join(platforms)}...")
            with unfinished.during("upload", clip_ids, after="check_account"):
                out = woop.publish_clips(
                    db,
                    Path(self.config["paths"]["data_dir"]),
                    clip_ids=clip_ids,
                    platforms=platforms,
                    every_hours=every_hours,
                    per_day=per_day,
                    gap_hours=float(then.get("gap_hours") or 1),
                    **({"accounts": choice} if choice else {}),
                    # Nobody is watching this one either, so a clip already sent
                    # stays sent, and the publish dialog's platforms stay put.
                    once=True,
                    remember=False,
                )
            print(
                f"  Published {len(out['started'])}, skipped {len(out['skipped'])}."
            )
        except Exception as e:
            print(f"  Publish after processing failed: {e}")

    @staticmethod
    def _check_plan(db: StateDB, cfg: dict, payload: dict) -> None:
        """A job on a signed-in AI plan (llm/signin/) is checked before
        anything is downloaded: signed in, the plan's limit not used up, and,
        for a video a watch or a stream queued by itself, the user's say-so
        for unattended use. Raises LLMError in plain words otherwise."""
        from llm.signin import catalog as signin

        if payload.get("origin") in ("watch", "stream"):
            cfg["llm"]["unattended"] = True
        plan = signin.for_backend(cfg["llm"])
        if plan is None:
            return
        cfg["llm"]["plan_automation"] = db.get_flag(signin.AUTOMATION_FLAG + plan.id) == "1"
        plan.check_job(cfg["llm"])

    @staticmethod
    def _check_local_model(db: StateDB, vid: str | None, llm_cfg: dict, payload: dict) -> None:
        """A job on a local model is checked before anything is downloaded:
        if Ollama answers and has no model at all to run it on, the job ends
        now, saying so, rather than after the download and the transcription
        with Ollama's bare 404 (#149). Raises LLMError in plain words then.

        Nothing else stops a job here. Ollama not answering (or still
        starting) is reported where it always was, a configured model that's
        missing while another is installed is swapped for that one by
        core.pipeline._with_usable_model, as it always was, and so is one
        still downloading by the time the job needs it."""
        from llm import pulls
        from llm.manager import installed_models, missing_model, usable_model_in
        from llm.spec import is_local

        if payload.get("pipeline") and not payload.get("longform"):
            # A plugin pipeline finds the Shorts' moments itself. The AI only
            # writes their titles, and those fall back to plain ones without
            # it: such a job finishes with no model at all.
            return
        spec = llm_cfg.get("backend") or ""
        if not is_local(spec):
            return
        longform = payload.get("longform") or {}
        if longform.get("mode") == "edited_stream":
            # Edited Stream only cuts the silence and the AFK stretches, with a
            # fixed title (longform/process.py): no AI at all. Only its "also
            # make 9:16 Shorts" needs one, and not when they were made before.
            made = vid and not payload.get("force") and db.shorts_made(vid)
            if not longform.get("shorts") or made:
                return
        if (vid and not payload.get("longform") and not payload.get("force")
                and db.shorts_made(vid)):
            # Its Shorts were made before and nobody asked for them again:
            # process_video stops before the AI is needed, and the job ends
            # as done with no model at all, as it always did.
            return
        try:
            installed = [m["name"] for m in installed_models(
                llm_cfg.get("ollama_host", "http://localhost:11434"), timeout=5)]
        except Exception:
            return
        configured = spec.split("/")[-1]
        if usable_model_in(configured, installed) is not None:
            return
        if pulls.running():
            # Ollama lists nothing until a download is complete, and setup
            # tells a new user to carry on while the recommended model
            # downloads. The job goes ahead: by the time it needs the AI,
            # after its own download and the transcription,
            # _with_usable_model finds the model that arrived meanwhile.
            return
        raise missing_model(configured)

    @staticmethod
    def _check_local_server(db: StateDB, vid: str | None, llm_cfg: dict, payload: dict) -> None:
        """A job on the person's own local server (Settings > Advanced
        settings) is checked before anything is downloaded: nothing answering
        at its address ends the job now, saying so. Never a switch to another
        AI. Same skips as _check_local_model: the jobs that need no model."""
        from llm.spec import LOCAL_SERVER, parse_spec

        if parse_spec(llm_cfg.get("backend") or "")[0] != LOCAL_SERVER:
            return
        if payload.get("pipeline") and not payload.get("longform"):
            return
        longform = payload.get("longform") or {}
        if longform.get("mode") == "edited_stream":
            made = vid and not payload.get("force") and db.shorts_made(vid)
            if not longform.get("shorts") or made:
                return
        if (vid and not payload.get("longform") and not payload.get("force")
                and db.shorts_made(vid)):
            return
        from llm.providers import http
        from llm.providers import local_server as ls
        from llm.providers.base import LLMError

        try:
            target = ls.target_in_use(llm_cfg.get("data_dir"))
        except ls.NotAllowed as e:
            raise LLMError(e.kind, str(e)) from None
        if not ls.reachable(target):
            raise LLMError("network", http.NOT_RUNNING)

    def _span(self, job_id: int) -> tuple[float, float] | None:
        with self._progress_lock:
            entry = self._progress.get(job_id)
            return entry.get("span") if entry is not None else None

    def _progress_span(self, job_id: int, lo: float, hi: float) -> None:
        with self._progress_lock:
            entry = self._progress.get(job_id)
            if entry is not None:
                entry["span"] = (lo, hi)

    def _both_formats(self, db: StateDB, job_id: int, vid: str, payload: dict, cfg: dict) -> None:
        """9:16 Shorts, then the 16:9 output, of one video in one job (#98).

        The Shorts come first, made exactly as a Shorts-only job makes them;
        ones already made skip themselves in seconds. Each pass gets half the
        progress bar, which never moves back and would otherwise sit at 99%
        through the whole second pass. If the 16:9 pass fails, the Shorts are
        kept, the video stays processed, and the job says which part failed.
        If every Short failed while being made, the 16:9 pass still runs (it
        renders its own way), and then the job says the Shorts failed (#281)."""
        from core.outcome import RendersFailedError
        from core.pipeline import process_video
        from longform.process import process_longform

        self._progress_span(job_id, 0.0, 0.5)
        shorts_failed: RendersFailedError | None = None
        try:
            process_video(payload["url"], copy.deepcopy(cfg), db, force=payload.get("force", False))
        except RendersFailedError as e:
            shorts_failed = e
        self._progress_span(job_id, 0.5, 1.0)
        try:
            process_longform(payload["url"], cfg, db, payload["longform"])
        except CancelledError:
            raise
        except Exception as e:
            if shorts_failed is not None:
                # Both passes failed: the video is failed, as the Shorts
                # pass left it, and the job names both.
                if vid:
                    db.set_video_status(vid, "failed")
                raise RuntimeError(
                    f"The 9:16 Shorts failed ({shorts_failed}); the 16:9 pass failed too: {e}"
                ) from e
            if vid:
                db.set_video_status(vid, "done")  # the Shorts pass finished
            raise RuntimeError(f"The 9:16 Shorts were made; the 16:9 pass failed: {e}") from e
        if shorts_failed is not None:
            if vid:
                db.set_video_status(vid, "done")  # the 16:9 pass finished
            raise RuntimeError(
                f"The 16:9 output was made; the 9:16 Shorts failed: {shorts_failed}"
            ) from shorts_failed

    def _rerender_clip(self, db: StateDB, payload: dict, keep_project_export: bool = False) -> None:
        """_rerender_clip_now holding the clip's lock (clip_lock): never two
        re-renders of one clip at once, and never one while an editor export
        is being taken in as the clip's file.

        `keep_project_export` (the job queue's render jobs): refuse, under
        the lock, when the clip's file is an editor export
        (StateDB.project_export_of), as the routes that queue the job do."""
        with clip_lock(payload["clip_id"]):
            if keep_project_export and db.project_export_of(payload["clip_id"]) is not None:
                raise ValueError(PROJECT_EXPORT_KEPT)
            # Called on the class: tests pass an owner that is not a Worker.
            Worker._rerender_clip_now(self, db, payload)

    def _rerender_clip_now(self, db: StateDB, payload: dict) -> None:
        """Re-render one clip from the original source video, with optionally
        edited timestamps and/or render options (crop mode, caption style).
        The clip's user-visible metadata survives the re-render."""
        import json as _json
        from types import SimpleNamespace

        from analysis.metadata import ClipMetadata
        from core.models import ClipCandidate, Segment
        from core.pipeline import (
            _drop_post_style,
            _end_dip,
            _name_files,
            _next_sound,
            _quietest,
            _register_clip,
            _render_files,
            _safe_name,
            _shift_sport_moment,
            _sport_moment,
            _stop_by,
            _word_stop,
        )

        clip = db.get_clip(payload["clip_id"])
        if clip is None:
            raise ValueError(f"No clip with id {payload['clip_id']}")

        video_id = clip["video_id"]
        data_dir = Path(self.config["paths"]["data_dir"])
        source = data_dir / "downloads" / f"{video_id}.mp4"
        if not source.exists():
            raise FileNotFoundError(f"Source video missing: {source}")

        transcript = _json.loads((data_dir / "transcripts" / f"{video_id}.json").read_text(encoding="utf-8"))
        segments = [Segment(**s) for s in transcript["segments"]]

        start = float(payload.get("start", clip["start_s"]))
        end = float(payload.get("end", clip["end_s"]))
        candidate = ClipCandidate(
            start=start, end=end, score=clip["score"], hook=clip["hook"] or "",
            subscores=_json.loads(clip["scores"]) if clip["scores"] else None,
        )

        # Persisted render options, overlaid with this edit's changes.
        render_opts = _json.loads(clip["render_opts"]) if clip["render_opts"] else {}
        # As saved, for what this render changed in a suggested edit (below).
        saved_opts = copy.deepcopy(render_opts)
        incoming = payload.get("render_opts") or {}
        if "caption_style" in incoming:
            merged_style = {**render_opts.get("caption_style", {}), **(incoming["caption_style"] or {})}
            render_opts["caption_style"] = merged_style
        render_opts.update({k: v for k, v in incoming.items() if k != "caption_style"})
        # A clip saved with the removed Highlights post style is made, and
        # saved, without it.
        render_opts = _drop_post_style(render_opts)
        old_window = (float(clip["start_s"]), float(clip["end_s"]))
        if isinstance(render_opts.get("edit"), dict) and (start, end) != old_window:
            # The timeline editor's cuts and mutes count from the clip's start
            # too, in the clip as saved: an edit sent with the new start or
            # end was made on that clip as well. Carried, so each stays on the
            # same moment of the video, and what the clip gained plays.
            from video_editor.timeline import shift_edit

            had_cuts = bool(render_opts["edit"].get("keep"))
            render_opts["edit"] = shift_edit(render_opts["edit"], *old_window, start, end)
            if had_cuts and not render_opts["edit"].get("keep"):
                print("      None of this clip's kept parts are inside its new start and end, "
                      "so the whole clip plays")
        if render_opts.get("caption_lines"):
            # Saved caption text is timed for the clip as it was saved: carried
            # to the clip as it is now, and the seconds it gained captioned (#120).
            from transcription.transcriber import detected_language
            from video.captions import DEFAULT_STYLE, line_fit, refit_caption_lines

            style = render_opts.get("caption_style") or (self.config.get("clips") or {}).get("caption_style")
            canvas = (1920, 1080) if render_opts.get("profile") else (1080, 1920)
            render_opts["caption_lines"] = refit_caption_lines(
                render_opts["caption_lines"], segments, float(clip["start_s"]), start, end,
                {**DEFAULT_STYLE, **(style or {})}["words_per_caption"],
                fit=line_fit(style, canvas, detected_language(video_id, data_dir / "transcripts")),
            )
        if render_opts.get("speaker_edits"):
            # Who a person said is talking where (the editor's Fix speakers) is
            # timed from the clip's start too: carried to wherever it is now,
            # with the caption option on or off. Never cut to the clip, so a
            # fix beyond the new end is back when the clip grows again.
            from video.captions import shift_edits

            render_opts["speaker_edits"] = shift_edits(
                render_opts["speaker_edits"], float(clip["start_s"]), round(start, 2)
            )
        if not render_opts.get("speaker_edits"):
            render_opts.pop("speaker_edits", None)     # an empty list is "none"
        # A basketball clip's play, which its framing plans around: worked out
        # again for the clip as it is now from its scores (the play's second
        # of the video), so a trim that left it out and a clip grown back over
        # it find it again; else the saved one, carried to where the start is
        # now. Dropped while the play is outside the clip.
        moment = (_sport_moment(candidate, SimpleNamespace(name="basketball"))
                  if render_opts.get("sport") == "basketball" else None)
        if moment is None and "sport_moment" in render_opts:
            moment = _shift_sport_moment(render_opts["sport_moment"], float(clip["start_s"]), start, end - start)
        if moment is None:
            render_opts.pop("sport_moment", None)
        else:
            render_opts["sport_moment"] = moment
        # Where the next shot starts after a sport clip's end (its scores),
        # or for any other clip the next word (#249), for the render's pad
        # to stop at: from the clip as it is now.
        stop = _stop_by(candidate)
        if stop is None and not render_opts.get("sport") and not render_opts.get("whole"):
            stop = _word_stop(candidate, segments, quiet=lambda t0, t1: _quietest(source, t0, t1),
                              dip=lambda t: _end_dip(source, t),
                              resume=lambda t: _next_sound(source, t))
        if stop is None:
            render_opts.pop("stop_by", None)
        else:
            render_opts["stop_by"] = stop
        if render_opts.get("reel"):
            # A match's story reel is joined from its clips (sports/core/reels.py),
            # not cut from one stretch of the video: rendering it from the
            # source would make a different video.
            raise ValueError("A reel is joined from the match's clips, so it can't be re-rendered: "
                             "change the clips, then process the video again for a new reel.")

        vrow = db.conn.execute(
            "SELECT title, channel_name FROM videos WHERE video_id = ?", (video_id,)
        ).fetchone()
        video_title = vrow["title"] if vrow else video_id
        channel = vrow["channel_name"] if vrow else ""

        clip_dir = (
            data_dir / "clips"
            / _safe_name(channel, "unknown-channel")
            / f"{_safe_name(video_title, video_id)} [{video_id}]"
        )

        # Keep the user-facing metadata across the re-render — a re-render
        # never needs a fresh LLM metadata call.
        keep = {
            "title": clip["title"],
            "description": clip["description"],
            "hashtags": clip["hashtags"],
            "status": clip["status"],
            # That the clip was exported, for Make clips again (StateDB.mark_exported).
            "first_exported_at": clip["first_exported_at"],
        }
        old_path = Path(clip["path"]) if clip["path"] else None

        from transcription.transcriber import detected_language

        # Rendered BEFORE the row is touched. A render that fails, or an app
        # closed halfway through one, used to leave the clip deleted with
        # nothing put back: the next start re-ran the job on a clip that was
        # no longer there. The render itself never reads the database.
        content_lang = detected_language(video_id, data_dir / "transcripts")
        _name_files(db, video_id, [candidate], clip_dir, own=clip["id"])
        final_path, rendered_opts = _render_files(
            source, candidate, segments, clip_dir, self.config, render_opts, content_lang
        )
        if render_opts.get("gaming") and rendered_opts:
            # Gaming / Reaction: keep what the render decided (the webcam it
            # used, split or game-only), so the editor can show it next time.
            kept = _json.loads(rendered_opts).get("gaming")
            if kept:
                render_opts["gaming"] = kept
        # The other speaker's turns (analysis/voice_turns.py) are heard at
        # render: the clip keeps the ones this file was burned with, or none.
        heard = _json.loads(rendered_opts).get("speaker_turns") if rendered_opts else None
        if heard:
            render_opts["speaker_turns"] = heard
        else:
            render_opts.pop("speaker_turns", None)
        # How sure a sport's framing of this file was: this render's, or none.
        framing = _json.loads(rendered_opts).get("framing") if rendered_opts else None
        if framing:
            render_opts["framing"] = framing
        else:
            render_opts.pop("framing", None)
        # The shots of a Two people clip, and where the app put its captions
        # for its layout: this render's, or none.
        from video.caption_presets import placed_by_app

        made = _json.loads(rendered_opts) if rendered_opts else {}
        if placed_by_app(render_opts) and "captions_placed" not in made:
            render_opts["caption_style"] = {k: v for k, v in render_opts["caption_style"].items() if k != "y"}
        for key in ("two_people", "captions_placed"):
            if key in made:
                render_opts[key] = made[key]
            else:
                render_opts.pop(key, None)
        if placed_by_app(made):
            render_opts["caption_style"] = made["caption_style"]
        _mark_suggestions(candidate, payload, saved_opts, render_opts,
                          (float(clip["start_s"]), float(clip["end_s"])), (start, end))

        # Translations, uploads and feedback REFERENCE this clip, and
        # foreign_keys is ON, so they have to be lifted out before the row can
        # go — otherwise this DELETE raises "FOREIGN KEY constraint failed" and
        # the render fails for anyone who had translated or published the clip.
        detached = db.detach_clip_rows(clip["id"])
        db.conn.execute("DELETE FROM clips WHERE id = ?", (clip["id"],))  # avoid UNIQUE clash
        db.conn.commit()
        meta = ClipMetadata(
            title=clip["title"] or "",
            description=clip["description"] or "",
            hashtags=_json.loads(clip["hashtags"]) if clip["hashtags"] else [],
        )
        rendered = _register_clip(db, video_id, candidate, final_path, meta,
                                  _json.dumps(render_opts), self.config)

        new_row = db.conn.execute(
            "SELECT id FROM clips WHERE video_id = ? AND start_s = ? AND end_s = ?",
            (video_id, round(start, 2), round(end, 2)),
        ).fetchone()
        if new_row:
            from core.state import _now

            restore = {k: v for k, v in keep.items() if v}
            restore["render_opts"] = _json.dumps(render_opts)
            # Every render job is one a person asked for (Apply, a caption
            # fix, a new start or end, the AI chat, a render before
            # publishing): Make clips again keeps this clip (core/remake.py).
            restore["edited_at"] = _now()
            # Its row was inserted with the clip's words as they were, which
            # may be a person's: it keeps no fingerprint of what a run made
            # (core/state.py as_made).
            restore["as_made"] = ""
            db.set_clip(new_row["id"], **restore)
            db.reattach_clip_rows(new_row["id"], detached)
            # Its posts on other platforms follow it too, so "Where it went"
            # still shows them after the edits are applied.
            db.follow_clip_id(clip["id"], new_row["id"])
            # And Clips Kitty Editor's projects of this clip (kitty_editor/,
            # K2): each then says the clip was changed here since, instead
            # of taking it for deleted. Reads a folder that is only there
            # once the editor was used.
            from kitty_editor import registry as _editor_projects

            _editor_projects.follow_clip_id(data_dir, clip["id"], new_row["id"])
            # A watched video's first publish kept the windows it chose
            # (server/automation.py publish): a trimmed clip is still one of them.
            db.follow_chosen_clip(video_id, (clip["start_s"], clip["end_s"]), (start, end))
        elif detached:
            # The re-render produced no row to hang them off. Say so rather
            # than dropping a translation or an upload record in silence.
            print(f"Re-render left no clip row; discarded {sum(len(v) for v in detached.values())} "
                  "dependent row(s)")
        if rendered and old_path and old_path.exists() and old_path != rendered.path:
            discard(old_path)
        # The editor's draft of the clip (POST /clips/{id}/preview) is filed
        # under the old id, which nothing will ask for again.
        discard(data_dir / "previews" / f"clip_{int(clip['id'])}.mp4")
        if new_row:
            # The editor has the clip open by its old id; told the new one, it
            # follows the clip instead of losing it (#147).
            broadcaster.publish({"type": "clip_replaced", "old": clip["id"], "new": new_row["id"],
                                 "video_id": video_id})


def _release_voice() -> None:
    """Let the built-in voice's model go when a translate job ends (about
    400 MB), so later clipping runs do not carry it. Only when a dub loaded
    it: a job that never spoke imports nothing here. Never raises."""
    import sys

    kokoro = sys.modules.get("voice.engines.kokoro")
    if kokoro is not None:
        try:
            kokoro.unload()
        except Exception:
            pass


def _mark_suggestions(candidate, payload: dict, saved: dict, rendered: dict, window: tuple,
                      new_window: tuple) -> None:
    """After a render the creator asked for, what each edit a plugin
    suggested for the clip now is (plugins/edit_marks.py): used, with what
    this render really put in the clip, or no longer. Written into the
    clip's subscores, which the new row is registered with, so a render that
    failed records nothing. `saved` are the clip's options as they were at
    `window`, `rendered` the ones it was just rendered with at `new_window`;
    the payload's `suggestions.used` says what each Use in the editor added."""
    scores = candidate.subscores if isinstance(candidate.subscores, dict) else {}
    sent = payload.get("suggestions")
    used = sent.get("used") if isinstance(sent, dict) else None
    used = used if isinstance(used, list) else []
    if not scores.get("plugin_edits"):
        if used:
            print(f"Not marked as used: {len(used)} suggested edit(s) named, but this clip has none")
        return
    from plugins import edit_marks

    entries, lines = edit_marks.after_render(scores["plugin_edits"], used, saved, rendered, window, new_window)
    for line in lines:
        print(line)
    candidate.subscores = {**scores, "plugin_edits": entries}
