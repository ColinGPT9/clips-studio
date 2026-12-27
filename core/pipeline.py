"""Pipeline orchestration for a single video.

download -> transcribe -> analyze -> render (cut + track + vertical crop)

Every stage transition is committed to the state DB before the next stage
runs: a crash resumes at the failed stage, a 'done' video is never
reprocessed, and the clips table's UNIQUE constraint blocks duplicates.
"""

import json
import math
import re
import threading
from pathlib import Path

from analysis.fusion import find_clips
from analysis.metadata import ClipMetadata, generate_metadata_batch
from core import cancel, progress
from core.binaries import ffprobe
from core.models import ClipCandidate, RenderedClip, Segment
from core.outcome import (
    RendersFailedError,
    explain_no_clips,
    note_render_failures,
    renders_failed_message,
    summarise_run,
)
from core.paths import cached_source, discard
from core.state import StateDB
from llm.registry import create_backend
from transcription.transcriber import transcribe
from video.captions import build_captions
from video.cutter import cut_clip

# A latch, not a flag: _share_the_cpu() is called from worker threads, and an
# Event's set/is_set pair does the once-only check without a `global` rebind
# that static analysis reads as a write nobody consumes.
_CPU_SHARED = threading.Event()


def _render_failure_reason(err: Exception) -> str:
    """One sentence for a failed render, instead of FFmpeg's whole output.

    A memory failure arrives as pages of x264 and libav noise whose actual
    content is "malloc failed" somewhere in the middle. Printed once per clip
    across forty clips, the cause is completely buried.
    """
    text = str(err)
    lowered = text.lower()
    if "malloc of size" in lowered or "cannot allocate memory" in lowered:
        return (
            "ran out of memory while encoding. Close other applications, or "
            "lower video.parallel_renders in settings.yaml"
        )

    # An FFmpeg that does not know an option Clips Kitty passes refuses the
    # whole command, so every clip fails identically. FFmpeg 9 removing
    # -vsync did exactly that (#281), and its last line, "Error splitting the
    # argument list: Option not found", names neither the option nor a fix.
    # Only the command-line parse failure means that: "Option not found" on
    # its own is also how every FFmpeg, the shipped one included, refuses a
    # bad filter option, and telling that person their FFmpeg is unsupported
    # would send them the wrong way.
    unknown = re.search(r"Unrecognized option '([^'\n]*)'", text)
    if unknown or "error splitting the argument list: option not found" in lowered:
        named = f"the option -{unknown.group(1).lstrip('-')}" if unknown else "an option Clips Kitty uses"
        return (
            f"this FFmpeg version is not supported: it does not know {named}. "
            "Use the FFmpeg that ships with Clips Kitty (running from source: "
            "python scripts/fetch_ffmpeg.py)"
        )[:300]
    # A filter refusing one of its options. FFmpeg's last line ("Error
    # opening output files: Option not found") hides which; this line names
    # the option and the filter.
    refused = re.search(r"Error applying option '[^'\n]*' to filter '[^'\n]*'[^\n]*", text)
    if refused:
        return refused.group(0).strip()[:300]

    # Not a known signature: keep one line rather than a wall — but the LAST
    # meaningful one, not the first.
    #
    # This used to take line one, which for the error that matters most is
    # "ffmpeg cut failed:" — our own prefix from video/cutter.py. The 2000
    # characters of FFmpeg stderr underneath it were captured and then thrown
    # away one line later, so a user watching every clip fail saw a message
    # that named the stage and nothing about the cause. That is what made #84
    # impossible to diagnose from a bug report.
    #
    # FFmpeg puts the fatal error last, after the banner and stream dumps, so
    # reading from the end is what finds it.
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    lines = [ln for ln in lines if not ln.endswith(":")] or lines
    return (lines[-1] if lines else "unknown error")[:300]


def _share_the_cpu(workers: int) -> None:
    """Stop the render pool taking every core, so the machine stays usable.

    OpenCV defaults to one thread per core and torch to half, and neither
    knows how many clips are being rendered at once. On a 12-core machine with
    parallel_renders: 3 that is up to 36 OpenCV threads contending for 12
    cores. The result is not just "busy" — oversubscribed, the scheduler
    cannot hand the desktop a slice, and the machine becomes unusable while a
    job runs. Measured, a single frame's greyscale conversion pulled 9.4 cores
    for a quarter-second of work.

    Two cores are held back on purpose. Saturating the last one buys a few
    percent of throughput and costs the ability to use your computer, which is
    a bad trade for something that runs for an hour.

    Fewer threads is often FASTER here as well: 36 threads thrashing 12 cores
    lose time to context switching that 12 threads do not pay.

    Process-wide and set once, so it covers the podcast path and the renderer
    too. Not applied per call — the setting is global to the process, so doing
    it repeatedly from worker threads would just race.
    """
    if _CPU_SHARED.is_set():
        return
    _CPU_SHARED.set()

    import os

    import cv2

    cores = os.cpu_count() or 4
    per_worker = max(1, (cores - 2) // max(1, workers))
    cv2.setNumThreads(per_worker)
    try:
        import torch

        torch.set_num_threads(per_worker)
    except Exception:  # torch is optional at this point in the pipeline
        pass
    print(f"      CPU: {per_worker} thread(s) per render worker "
          f"({workers} workers, {cores} cores, 2 held back for the desktop)")


def online_transcription(config: dict) -> dict | None:
    """The `transcription` settings when they name a provider, else None.

    None keeps transcription on this PC with Whisper, the default, exactly as
    it has always run. A provider sends the audio to it on the user's own key.
    """
    settings = config.get("transcription") or {}
    if str(settings.get("backend") or "local") == "local":
        return None
    return {**settings, "data_dir": config["paths"]["data_dir"]}


def clip_direction(config: dict, llm, duration: float):
    """The person's direction for this job (analysis/intent.py), or None.

    None whenever no direction was given: nothing here runs and the video is
    scored exactly as it always has been."""
    focus = str((config.get("clips") or {}).get("focus") or "").strip()
    if not focus:
        return None
    from analysis import intent as clip_intent

    intent = clip_intent.parse(focus, llm, duration)
    if intent is not None:
        print(f"      Clip direction: {focus}")
        for line in intent.understood():
            print(f"        {line}")
        for text in intent.not_applied:
            print(f"        Not applied (a direction only adds weight): {text}")
    return intent


def _with_usable_model(llm_config: dict) -> dict:
    """Point the backend at a model that is actually installed.

    The setup check reports whichever model can really run rather than the one
    named in settings.yaml, because the two drift apart — setup downloads what
    it recommends for the hardware, which on a machine with no graphics card is
    not the shipped default. Loading the configured tag regardless would make
    that check a lie: green in setup, "model not found" on the first video.

    Returns the config untouched when nothing needs changing, including when
    Ollama cannot be reached — the preflight check is what reports that.

    A cloud model on the user's own key is used exactly as chosen: it is not
    "installed" anywhere, and swapping it for a local model would be the
    silent fallback the user never asked for.
    """
    from llm.manager import resolve_usable_model
    from llm.spec import is_local

    if not is_local(llm_config.get("backend") or ""):
        return llm_config

    spec = llm_config.get("backend") or ""
    configured = spec.split("/")[-1]
    usable = resolve_usable_model(
        llm_config.get("ollama_host", "http://localhost:11434"), configured
    )
    # A bare family name is what Ollama itself loads as ":latest": the same model.
    if not usable or usable == configured or usable == f"{configured}:latest":
        return llm_config

    if ":" not in configured and usable.split(":")[0] == configured:
        # Settings name the family; this is the member that is installed.
        print(f"      AI model: '{configured}' is loaded as '{usable}', the one installed")
    else:
        print(f"      AI model: '{configured}' is not installed — using '{usable}'")
    return {**llm_config, "backend": f"ollama/{usable}"}


def convert_slow_source(video, config: dict) -> None:
    """One up-front H.264 conversion for a source that decodes slowly.

    AV1, VP9 and H.265 (files added from the PC, old uploads, format
    fallbacks) are converted once, in place, so every later decode pass runs
    at hardware speed. It happens here, in the job, rather than while the file
    is being added: it takes minutes for a long recording, and this is where
    the window can show a stage for it (#122). Both paths call it, 9:16 and
    16:9. Failure-safe: ensure_h264_source keeps the original if it fails.
    """
    from video.encoding import SLOW_SOURCE_CODECS, ensure_h264_source, source_codec

    if source_codec(video.path) in SLOW_SOURCE_CODECS:
        progress.emit(stage="converting source to H.264", video_id=video.video_id)
        # How much is converted, about once a second: the window shows it and
        # a time left for the conversion itself (#309).
        ensure_h264_source(video.path, config, on_progress=lambda fraction: progress.emit(
            stage="converting source to H.264", video_id=video.video_id, fraction=round(fraction, 4)))


def _whole_duration(path: Path) -> float:
    import subprocess

    result = subprocess.run(
        [ffprobe(), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True, timeout=30,
    )
    duration = float(result.stdout.strip())
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError("The whole clip's duration could not be measured.")
    return duration


def _short_render(made: float, actual: float) -> bool:
    """A file that plays for under 90% of the clip it was made as. Its end
    card is counted in `actual`, so a little missing at the end passes."""
    return made > 0 and actual < made * 0.9


def _check_length(db: StateDB, final_path: Path, made: float) -> None:
    """Refuse a clip whose file is much shorter than the clip it claims to be.

    Its card says the window's length, so a render that lost its frames
    showed "64s" and played for 2 (#213), and nothing else compares the two.
    Raising reports the render as failed, so the clip isn't saved; the short
    file goes too, unless a clip already points at it. A file the probe
    can't measure says nothing either way, and must not cost a clip."""
    try:
        actual = _whole_duration(final_path)
    except Exception:
        return
    if not _short_render(made, actual):
        return
    if db.conn.execute("SELECT 1 FROM clips WHERE path = ?", (str(final_path),)).fetchone() is None:
        Path(final_path).unlink(missing_ok=True)
    raise RuntimeError(f"the clip came out {actual:.1f}s long instead of {made:.0f}s")


def process_video(url: str, config: dict, db: StateDB, force: bool = False) -> list[RenderedClip]:
    import time

    data_dir = Path(config["paths"]["data_dir"])
    started = time.monotonic()

    # Per-job, not per-process: the server is long-lived, so without this the
    # end-card tally would report every job it had ever run.
    from video import outro as _outro

    _outro.reset_tally()

    print(f"[1/4] Downloading: {url}")
    progress.emit(stage="download", message=url)
    video = _cached_or_download(url, data_dir, db, vertical=_vertical_live_requested(config))
    print(f"      {video.title} ({video.duration:.0f}s) -> {video.path}")
    progress.emit(stage="downloaded", video_id=video.video_id, title=video.title, duration=video.duration)

    convert_slow_source(video, config)
    whole = bool(config["clips"].get("whole"))
    if whole:
        config = {**config, "clips": {**config["clips"], "outro": False}}
        for key in ("rate", "edit", "focus", "pipeline", "sport"):
            config["clips"].pop(key, None)
        video.duration = _whole_duration(video.path)
        item = db.conn.execute("SELECT title FROM watch_items WHERE video_id = ?", (video.video_id,)).fetchone()
        if item is not None and item["title"]:
            video.title = item["title"]

    # Vertical Live (core/modes.py): the source has to actually be a 9:16
    # video. Checked before any work, so a wrong toggle costs seconds and says
    # so, rather than an hour of processing the wrong way.
    from core import modes

    if modes.is_vertical_live(config):
        width, height = modes.probe_size(video.path)
        if modes.orientation(width, height) != "vertical":
            raise modes.NotVerticalError(width, height)
        print(f"      Vertical Live: {width}×{height}, keeping the stream's own layout "
              "(no face tracking or reframing)")
    elif modes.sport(config):
        # A match already filmed for 9:16 keeps its composition, exactly as a
        # Vertical Live does: the moments are still found the sport's way.
        width, height = modes.probe_size(video.path)
        if modes.orientation(width, height) == "vertical":
            print(f"      Sports: {width}×{height} is already vertical, keeping its composition")
            config = {**config, "clips": {**config["clips"], "vertical_live": True}}

    # Fresh start: any stale flag from a prior run gone. The queue's worker
    # already did this when it claimed the job (server/jobs.py), so a flag
    # set since then is a real Cancel of this run, pressed before the
    # pipeline got here: it is kept, and the run stops at the next check.
    if cancel.active_video() != video.video_id:
        cancel.clear(video.video_id)
    # Source length is stored too: the queue's time estimate scales its history
    # by it, so a long VOD isn't predicted to cost the same as a short upload.
    db.upsert_video(
        video.video_id,
        title=video.title,
        channel_name=video.channel,
        duration=video.duration,
    )
    # Where it came from, so the clips can point back to it. An uploaded file
    # records its original link (if the user gave one) at upload instead.
    from sources.dispatch import identify

    source_name, _ = identify(url)
    if source_name != "local":
        db.set_video_source(video.video_id, url, source_name)
    # The game(s) the platform says it shows, kept so a re-run from the cached
    # file still knows them (the gaming profile, analysis/gaming.py).
    if getattr(video, "games", None):
        db.set_video_games(video.video_id, video.games)
    # Creator intelligence: attach the video to its creator profile (created
    # on first sight of this channel). Failure-safe — never blocks processing.
    creator_id = None
    creator_ctx = None
    creator_prefs = None
    try:
        from creator import identity, learning, retrieval

        creator_id = identity.tag_video(db, video.video_id, video.channel)
        if creator_id is not None:
            # What we already know about this creator from PAST videos —
            # informs scoring (small capped callback bonus) and metadata.
            creator_ctx = retrieval.context_for(db, creator_id)
            if creator_ctx is not None:
                print(f"      Creator context loaded for {creator_ctx.creator_name}")
            # What the user KEEPS for this creator (exports/edits) — bounded
            # scoring-weight bias; None until there's enough feedback data.
            creator_prefs = learning.preferences(db, creator_id)
            # Branding: if the job didn't pick a watermark but THIS creator
            # has a default branding profile, apply it. Lets a clipper set
            # each creator's logo once and have every video auto-brand.
            if "watermark" not in config["clips"]:
                crow = db.conn.execute(
                    "SELECT default_branding_id FROM creators WHERE creator_id = ?", (creator_id,)
                ).fetchone()
                bid = crow["default_branding_id"] if crow else None
                if bid:
                    import json as _json

                    brow = db.get_branding(bid)
                    if brow:
                        # Rebind (don't mutate the possibly-shared config).
                        config = {**config, "clips": {**config["clips"],
                                  "watermark": _json.loads(brow["config"])}}
                        print(f"      Applying {creator_ctx.creator_name if creator_ctx else 'creator'}'s default branding")
            # Gaming / Reaction: the webcam and game area set for this creator
            # in the editor, so their next videos need no setup (gaming/run.py).
            if (modes.is_gaming(config) and config["clips"].get("gaming_remember")
                    and config["clips"].get("gaming_layout")):
                # Set up before processing with "remember for this creator".
                db.set_creator_gaming_layout(
                    creator_id, {k: v for k, v in config["clips"]["gaming_layout"].items() if k != "by"})
            if modes.is_gaming(config) and "gaming_layout" not in config["clips"]:
                saved = db.creator_gaming_layout(creator_id)
                if saved:
                    config = {**config, "clips": {**config["clips"], "gaming_layout": saved}}
    except Exception as e:
        print(f"      (creator tagging failed: {e})")
    # Shorts made before, not just "done": a Longform run marks a video done
    # too, and its Shorts are still to be made (#98).
    if db.shorts_made(video.video_id) and not force:
        print("      Already processed (Shorts made before). Use --force to redo.")
        return []
    db.set_video_status(video.video_id, "downloaded")
    cancel.check(video.video_id)

    # Audio/visual signal extraction needs no transcript, and it's FFmpeg +
    # numpy work while Whisper occupies the GPU compute — so it runs in the
    # background DURING transcription and the analysis stage gets it for free.
    # Best-effort: on any error, analysis recomputes and reports it properly.
    import threading

    signals_out: dict = {}

    def _extract_signals() -> None:
        if whole:
            return
        try:
            from analysis.audio_features import extract_audio_features
            from analysis.visual_features import extract_visual_features

            audio_raw = extract_audio_features(video.path)
            visual_raw = extract_visual_features(video.path)
            signals_out["signals"] = (audio_raw, visual_raw)
        except cancel.CancelledError:
            return  # the video was cancelled: its decode stopped with it
        except Exception as e:
            print(f"      (background signal extraction failed, will retry in analysis: {e})")

    signals_thread = threading.Thread(
        target=_extract_signals, daemon=True, name="signals-prepass"
    )
    signals_thread.start()

    # Audience hype (chat replay speed / YouTube most-replayed) fetched in
    # the background too — pure network wait, free during transcription.
    # Optional signal: any failure just means no bonus.
    hype_out: dict = {}
    # A game-specific detector keeps Gaming's context and presentation,
    # while finding moments through its specialized SDK pipeline.
    gaming_detector = False
    if modes.is_gaming(config) and config["clips"].get("pipeline"):
        from plugins import gaming as gaming_plugins

        gaming_detector = gaming_plugins.is_detector(config["clips"]["pipeline"], data_dir)
    gaming_scoring = not whole and modes.gaming_scoring(config) and (
        not config["clips"].get("pipeline") or gaming_detector
    )
    # A match (the Sports toggle, sports/): scored for its moments with the
    # same evidence a gaming stream gets, plus the sport's own.
    sport_name = modes.sport(config)
    known_games = list(getattr(video, "games", None) or []) or db.video_games(video.video_id)

    def _fetch_hype() -> None:
        if whole:
            return
        try:
            from analysis.hype import audience_signals

            curve, messages = audience_signals(url, video.video_id, video.duration)
            if curve is not None:
                hype_out["curve"] = curve
            # What chat said, for a gaming stream's reading of its reactions.
            if (gaming_scoring or sport_name) and messages:
                hype_out["messages"] = messages
        except Exception as e:
            print(f"      (audience hype fetch failed: {e})")
        if gaming_scoring and not known_games:
            # A file cached before the game was recorded: ask the platform once.
            from sources.dispatch import game_info

            hype_out["games"] = game_info(url)

    hype_thread = threading.Thread(target=_fetch_hype, daemon=True, name="hype-prepass")
    hype_thread.start()

    # A gaming stream's own sound (gunfire, a goal, a crash), listened for
    # while Whisper runs: a small model, minutes of work on a CPU for a long
    # VOD. Optional: without the model the stream is scored without it.
    sounds_out: dict = {}
    sounds_thread = None
    if gaming_scoring and not sport_name:
        def _listen() -> None:
            try:
                from analysis import game_audio, gaming, panns

                if not panns.available():
                    print("      (game sounds: the sound model isn't installed, scoring without it)")
                    return
                groups = gaming.knowledge().get("sound_groups") or {}
                sounds_out["heard"] = game_audio.listen(video.path, groups)
            except Exception as e:
                print(f"      (game sounds unavailable: {e})")

        sounds_thread = threading.Thread(target=_listen, daemon=True, name="game-sounds-prepass")
        sounds_thread.start()

    # A match's own reading (its sound, and soccer's score box), done while
    # Whisper runs.
    match = MatchReading(config, video) if sport_name else None

    print("[2/4] Transcribing...")
    progress.emit(stage="transcribe", video_id=video.video_id, title=video.title)
    # Content language: "auto" lets Whisper detect; a forced code fixes
    # bilingual streams (e.g. Hindi speech over English game audio) where
    # detection picks the wrong language and every caption burns wrong.
    forced_lang = (config.get("content_language") or "auto").lower()
    hint = None
    if sport_name:
        # The names a sport's video spells (basketball: its players, from its
        # title and description), for Whisper to listen for.
        hint = _listening_for(config, video, url)
        if hint:
            print(f"      Listening for: {hint[:120]}{'…' if len(hint) > 120 else ''}")
    segments = transcribe(
        video.path,
        video.video_id,
        data_dir / "transcripts",
        model_size=config["whisper"]["model"],
        device=config["whisper"]["device"],
        language=None if forced_lang == "auto" else forced_lang,
        online=online_transcription(config),
        **({"hotwords": hint} if hint else {}),
        config=config,
    )
    from transcription.transcriber import detected_language

    content_lang = forced_lang if forced_lang != "auto" else detected_language(
        video.video_id, data_dir / "transcripts"
    )
    if content_lang != "en":
        print(f"      Content language: {content_lang}")
    print(f"      {len(segments)} segments")
    db.set_video_status(video.video_id, "transcribed")

    cancel.check(video.video_id)
    print("[3/4] Multimodal analysis (transcript + audio + visual)...")
    progress.emit(stage="analyze", video_id=video.video_id)
    # Waited for the way Cancel can interrupt (#113): on a long video these
    # passes can still be running, and a plain join() didn't listen.
    cancel.wait(signals_thread, video_id=video.video_id)  # usually already done — transcription takes longer
    cancel.wait(hype_thread, 60, video.video_id)  # network fetch; hard cap so it never stalls
    if sounds_thread is not None:
        cancel.wait(sounds_thread, 900, video.video_id)  # done long before Whisper, bar a stuck decode
    llm = create_backend(_with_usable_model(config["llm"]))
    gaming_profile, sport_profile, chat, sounds = None, None, None, None
    if match is not None:
        sport_profile, chat, sounds = match.finish(hype_out)
    elif gaming_scoring:
        gaming_profile, chat, sounds = _gaming_scoring_inputs(
            config, video, db, known_games, hype_out, sounds_out.get("heard"))
    # Understand and Rate (plugins/steps.py): plugins that look at the moments once they're
    # found. None chosen: the same config object below, and nothing is imported.
    steps_chosen = bool(config["clips"].get("rate") or config["clips"].get("understand"))
    find_config = config
    if steps_chosen:
        from plugins import steps as plugin_steps

        find_config = plugin_steps.shortlist_config(config)
    said: list = []         # what a plugin that finds the moments says about its run
    if whole:
        intent, rejections = None, []
        candidates = [ClipCandidate(0.0, video.duration, 100, hook=video.title,
                                    reason="Viewer-selected whole clip", source="viewer")]
    elif config["clips"].get("pipeline"):
        # A plugin pipeline (plugins/) picks the moments in its own process;
        # titles, rendering and the library below are made as for any job.
        from plugins import runner as plugin_runner

        intent, rejections = None, []
        candidates = plugin_runner.find_clips(
            config["clips"]["pipeline"], video=video, segments=segments, language=content_lang,
            config=find_config, data_dir=data_dir, said=said,
        )
        if gaming_detector:
            candidates, rejections = gaming_plugins.review(
                candidates, video=video, segments=segments, llm=llm, config=find_config,
                profile=gaming_profile, signals=signals_out.get("signals"), chat=chat, sounds=sounds,
            )
    else:
        intent = clip_direction(config, llm, video.duration)
        candidates, rejections = find_clips(
            video.path, segments, llm, find_config,
            signals=signals_out.get("signals"),
            creator_context=creator_ctx,
            weight_bias=(creator_prefs or {}).get("weight_bias"),
            audience=hype_out.get("curve"),
            **({"measure_reaction": False} if not modes.measures_reaction(config) else {}),
            **({"gaming": gaming_profile, "chat": chat, "sounds": sounds}
               if gaming_profile is not None else {}),
            **({"sport": sport_profile, "chat": chat, "sounds": sounds}
               if sport_profile is not None else {}),
            **({"intent": intent} if intent is not None else {}),
        )
        candidates = _refine_windows(sport_profile, candidates, video, segments, config)
    step_report = []
    if steps_chosen and candidates:
        candidates, rejections, step_report = plugin_steps.after_finding(
            candidates, rejections, video=video, segments=segments, language=content_lang,
            config=config, data_dir=data_dir)
    if config["clips"].get("edit") and candidates:
        # Suggest edits (plugins/steps.py): plugins that suggest an edit for
        # each clip about to be made. Their suggestions wait on the clips for
        # the creator; the clips themselves, and how they render, are unchanged.
        # None chosen: nothing is imported.
        from plugins import steps as plugin_steps

        step_report += plugin_steps.suggest_edits(
            candidates, video=video, segments=segments, language=content_lang,
            config=config, data_dir=data_dir)
    for r in rejections:
        db.log_rejection(
            video.video_id,
            r.candidate.start, r.candidate.end, r.candidate.score, r.reason,
            kept_start=r.kept.start if r.kept else None,
            kept_end=r.kept.end if r.kept else None,
            subscores=r.candidate.subscores,
        )
    dup_count = sum(1 for r in rejections if r.reason not in ("below_min_score", "over_limit"))
    if dup_count:
        print(f"      Rejected {dup_count} duplicate/overlapping candidate(s) (logged)")
    db.set_video_status(video.video_id, "analyzed")

    outcome = summarise_run(candidates, rejections, config)
    if intent is not None:
        # What the direction was understood as, and what it couldn't find,
        # where the clip page shows it.
        outcome["intent"] = intent.report()
    if sport_profile is not None and getattr(sport_profile, "report_data", None):
        # What the match gave (goals found, the score read, replays grouped).
        outcome["sport"] = sport_profile.report_data
    if step_report:
        # Each Understand, Rate and Suggest edits plugin's run: what it did, or why it was skipped.
        outcome["steps"] = step_report
    if said and not outcome["candidates"]:
        # Why the plugin found nothing ("the score is too small to read"), for the video's page.
        outcome["said"] = said
    db.set_outcome(video.video_id, outcome)

    if not candidates:
        # This is the single most common "bug" report: a finished run, no
        # error, and no clips. The reason is knowable -- it is right here in
        # the scores -- so record it where the UI can read it instead of only
        # printing it to a log nobody opens.
        print(f"      {explain_no_clips(outcome)}")
        db.set_video_status(video.video_id, "done")
        return []
    for c in candidates:
        s = c.subscores or {}
        breakdown = (
            f"text {s.get('text', '?')} | audio {s.get('audio', '?')} | "
            f"visual {s.get('visual', '?')} | reaction {s.get('reaction', '?')} | "
            f"engage {s.get('engagement', '?')} | {c.source}"
            + (f" | direction +{s['intent']}: {s.get('intent_why', '')}" if s.get("intent") else "")
            + (f" | kept as asked: {s['required']}" if s.get("required") else "")
            + (f" | rated {s.get('found_score', '?')}->{c.score} by "
               f"{s['plugin_ratings'][-1].get('name') or s['plugin_ratings'][-1].get('plugin')}"
               if s.get("plugin_ratings") else "")
        )
        print(f"      [{c.score:3d}] {c.start:7.1f}s - {c.end:7.1f}s  {c.hook}")
        print(f"            ({breakdown})")

    print("[4/4] Rendering clips...")
    rendered = []
    # This run's clips, the re-rendered ones too (a re-run registers nothing
    # new): a match's story reels are joined from them.
    made = []
    made_seconds: dict = {}   # each clip's file's length before its card, for its story reels
    # Human-browsable layout: clips/<channel>/<video title> [id]/clip_*.mp4
    clip_dir = (
        data_dir / "clips"
        / _safe_name(video.channel, "unknown-channel")
        / f"{_safe_name(video.title, video.video_id)} [{video.video_id}]"
    )
    _clear_render_leftovers(clip_dir, data_dir)
    # Titles/descriptions/hashtags for ALL clips in a few batched LLM calls
    # (one call per clip made long streams crawl through analysis).
    print(f"      Writing titles & hashtags for {len(candidates)} clip(s) (batched)...")
    # A sport's own rules for its clips' titles (basketball: which player to name).
    title_rules = getattr(sport_profile, "title_rules", None) if sport_profile is not None else None
    # In the language the video is spoken in, not always English (#379).
    spoken = {"language": content_lang} if content_lang != "en" else {}
    metas = generate_metadata_batch(
        candidates, segments, video.title, llm,
        creator_context=(creator_ctx.summary if creator_ctx else ""),
        **({"rules": title_rules()} if title_rules is not None else {}),
        **spoken,
    )
    if whole:
        for meta in metas:
            meta.title = video.title
    # ...and its check of them against the game (basketball: who scored, who
    # leads): the ones that get it wrong are written again with these rules.
    check_titles = getattr(sport_profile, "check_titles", None) if sport_profile is not None else None
    if check_titles is not None:
        metas = check_titles(candidates, metas, lambda clips, rules: generate_metadata_batch(
            clips, segments, video.title, llm,
            creator_context=(creator_ctx.summary if creator_ctx else ""), rules=rules, **spoken))

    # Hashtags the request insisted on (chat: "put #creatorname on all of
    # them"). Appended after generation rather than asked of the model: a
    # required tag that the LLM sometimes forgets is not required. Order keeps
    # the model's own tags first, and a tag it happened to pick anyway is not
    # repeated.
    required = config["clips"].get("required_hashtags") or []
    if required:
        from analysis.metadata import _clean_hashtags

        extra = _clean_hashtags(required)
        for meta in metas:
            have = {t.casefold() for t in meta.hashtags}
            meta.hashtags = meta.hashtags + [t for t in extra if t.casefold() not in have]
            # "titles AND descriptions must have it in them", so the tag goes
            # on the title too, not just the tag list. YouTube rejects a title
            # over 100 characters, so a tag that will not fit is left to the
            # description rather than costing the clip its upload.
            for tag in extra:
                if tag.casefold() in meta.title.casefold():
                    continue
                if len(meta.title) + len(tag) + 1 <= 100:
                    meta.title = f"{meta.title} {tag}"

    # Creator learning runs in the background WHILE clips render — renders
    # don't use Ollama, so this pass is wall-clock free. It extracts durable
    # facts/events for FUTURE videos and never touches this run's clips.
    knowledge_thread = None
    if creator_id is not None:

        def _learn() -> None:
            try:
                from core.state import StateDB as _DB
                from creator import extractor

                kdb = _DB(data_dir / "state.db")  # sqlite: own connection per thread
                try:
                    n = extractor.extract_and_store(
                        kdb, creator_id, video.video_id, segments, llm
                    )
                finally:
                    kdb.conn.close()
                if n:
                    print(f"      Learned {n} new fact(s)/event(s) about {video.channel}")
            except Exception as e:
                print(f"      (creator learning failed: {e})")

        knowledge_thread = threading.Thread(target=_learn, daemon=True, name="creator-learning")
        knowledge_thread.start()

    # Renders run in parallel: one clip's (GPU) tracking overlaps another's
    # (NVENC) encode. File work happens in worker threads; SQLite writes stay
    # on this thread — sqlite connections are not shareable across threads.
    from concurrent.futures import ThreadPoolExecutor, as_completed

    workers = max(1, int(config.get("video", {}).get("parallel_renders", 2)))
    if modes.needs_framing(config):
        # Only the tracked render pipes frames through OpenCV/torch; a
        # Vertical Live render is FFmpeg alone and needs neither loaded.
        _share_the_cpu(workers)
    done_count = 0
    # One cause usually breaks every clip in the same way. Printing FFmpeg's
    # full output forty times buries the one fact that matters, so identical
    # reasons are counted and reported once at the end.
    last_failure: str | None = None
    repeated_failures = 0
    # Every failed render's reason, for the outcome after the loop: a run in
    # which every clip failed must not read as "nothing went wrong" (#281).
    render_failures: list[str] = []
    # Gaming / Split-Screen: find the streamer's webcam once, from several of
    # the video's clips together, before any of them renders. Off -> None,
    # exactly the argument every render has always been given.
    gaming_opts = _gaming_prepare(video.path, candidates, clip_dir, config) if modes.is_gaming(config) else None

    # A clip the creator edited, found again by this run, is made with what
    # they saved (D33), as "Make it again with my edits" makes it; a match
    # keeps the job's look. Read here: the renders run in worker threads,
    # and sqlite stays on this one.
    choices = _creator_choices(db, video.video_id, config, gaming_opts)
    _name_files(db, video.video_id, candidates, clip_dir)
    again = sum(bool(choices.get(_window(c))) for c in candidates)
    if again:
        print(f"      {again} clip(s) you edited are made again with your edits"
              + (" (caption style, colours and branding as this job sets them)"
                 if modes.sport(config) else ""))

    def _opts_for(candidate, meta) -> dict | None:
        """One clip's render options: the job's, with the creator's saved
        choices over them when the clip has some, and a basketball clip's
        play (its moment and kind) for its framing."""
        opts = _with_choices(gaming_opts, choices.get(_window(candidate)))
        moment = _sport_moment(candidate, sport_profile)
        if moment is not None:
            opts = {**(opts or {}), "sport_moment": moment}
        stop = _stop_by(candidate)
        if stop is None and sport_profile is None and not whole:
            # Any other clip's pad stops short of the next word, which is
            # often the next speaker's (#249).
            stop = _word_stop(candidate, segments,
                              quiet=lambda t0, t1: _quietest(video.path, t0, t1),
                              dip=lambda t: _end_dip(video.path, t),
                              resume=lambda t: _next_sound(video.path, t))
        if stop is not None:
            opts = {**(opts or {}), "stop_by": stop}
        return opts

    def _finish(candidate, meta, get_result) -> None:
        nonlocal done_count, last_failure, repeated_failures
        done_count += 1
        progress.emit(
            stage="render", video_id=video.video_id, clip=done_count, total=len(candidates)
        )
        try:
            final_path, render_opts_json = get_result()
            seconds = _made_seconds(candidate, render_opts_json)
            _check_length(db, final_path, seconds)
        except Exception as e:
            where = f"{candidate.start:.0f}s-{candidate.end:.0f}s"
            reason = _render_failure_reason(e)
            if not isinstance(e, cancel.CancelledError):
                # A render stopped by a cancel (a render PC's job cancelled
                # on its side) is not a clip that failed: its text is only
                # the video id, and it must not fail the run as one.
                render_failures.append(reason)
            if reason == last_failure:
                repeated_failures += 1      # reported once, after the loop
            else:
                last_failure = reason
                repeated_failures = 0
                print(f"      Render failed for {where}: {reason}")
            return
        made_seconds[str(final_path)] = seconds
        clip = _register_clip(db, video.video_id, candidate, final_path, meta,
                              render_opts_json, config)
        if clip:
            rendered.append(clip)
        made.append(clip or RenderedClip(source_video_id=video.video_id, candidate=candidate, path=final_path))

    # Remote rendering (Settings -> Advanced settings): None unless it is on
    # and not set to this computer, so this is the local loop as always.
    remote = _remote_renderer(config)
    if remote is None:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(
                    _render_files, video.path, candidate, segments, clip_dir, config,
                    _opts_for(candidate, meta), content_lang,
                ): (candidate, meta)
                for candidate, meta in zip(candidates, metas)
            }
            for future in as_completed(futures):
                # Every render is submitted up front, so cancelling has to reach
                # the workers too — _render_files checks on entry, which lets the
                # not-yet-started ones fall straight through. This stops us
                # registering clips for a video the user has given up on.
                cancel.check_active()
                candidate, meta = futures[future]
                _finish(candidate, meta, future.result)
    else:
        for candidate, meta, get_result in remote.render_all(
            video.video_id, video.path, list(zip(candidates, metas)), segments, clip_dir, config,
            gaming_opts, content_lang, workers, opts_for=_opts_for,
        ):
            _finish(candidate, meta, get_result)

    if repeated_failures:
        print(f"      ({repeated_failures} more clip(s) failed the same way)")

    if knowledge_thread is not None:
        knowledge_thread.join(timeout=600)  # normally finished during renders

    if render_failures:
        # The outcome was written before rendering and counts the moments
        # chosen; record what failed, and when not one clip came out, fail
        # the run with the reason instead of finishing it as "done" (#281).
        outcome = note_render_failures(outcome, render_failures, len(made))
        db.set_outcome(video.video_id, outcome)
        if outcome.get("cause") == "render_failed":
            print(f"      {explain_no_clips(outcome)}")
            db.set_process_seconds(video.video_id, time.monotonic() - started)
            db.set_video_status(video.video_id, "failed")
            # Its own type, so a job that also makes the 16:9 output still
            # makes it (server/jobs.py _both_formats).
            raise RendersFailedError(renders_failed_message(outcome))

    # A match's story reels, when asked for (sports/core/reels.py): joined
    # from the clips just rendered.
    if sport_profile is not None and made and (sport_profile.option or {}).get("reels"):
        rendered += _sport_reels(db, video.video_id, sport_profile, made, clip_dir, config, segments,
                                 made_seconds=made_seconds)

    elapsed = time.monotonic() - started
    db.set_process_seconds(video.video_id, elapsed)
    db.set_video_status(video.video_id, "done")
    progress.emit(
        stage="done", video_id=video.video_id, clips=len(rendered), seconds=round(elapsed, 1)
    )
    from video import outro as _outro

    if (_line := _outro.summary()):
        print(f"      {_line}")
    print(f"      Done in {elapsed / 60:.1f} min ({len(rendered)} clips)")
    return rendered


def _sport_reels(db: StateDB, video_id: str, profile, clips: list, clip_dir: Path, config: dict,
                 segments: list | None = None, start: float = 0.0, opts: dict | None = None,
                 made_seconds: dict | None = None) -> list:
    """The story reels a Sports job asked for, joined from this run's
    `clips` and registered as clips of their own: the recap, a reel per
    team, per player (the transcript's `segments` say which clips' commentary
    names a player typed in Teams or players). Longform's 16:9 reels pass
    its `start` nudge and its profile in `opts`. Failure-safe: a reel that
    can't be joined is skipped, and the clips stay as they are.

    A reel is known by what it is (its kind, its team or player, its
    format), not by its length: a re-run makes it again into its own row and
    file, and a reel never takes another clip's row because it is as long.

    `made_seconds` is each clip file's length before its card, by path,
    where an edit changed it (D33)."""
    reel_clips = []
    try:
        from analysis.metadata import ClipMetadata
        from sports.core import reels
        from video import outro

        report = getattr(profile, "report_data", None) or {}

        def said(clip) -> str:
            lo, hi = clip.candidate.start, clip.candidate.end
            return " ".join(s.text for s in segments or [] if s.end > lo and s.start < hi)

        planned = reels.plan(clips, profile.option.get("reels"), report.get("score", ""),
                             profile.option.get("teams", ""), said if segments else None)
        labels = {"recap": "Match recap", "team": "Team reel", "player": "Player reel"}
        card = outro.enabled(config)
        before = _reel_rows(db, video_id)
        for reel in planned:
            label = labels[reel.kind]
            # Each clip's end card off (a clip whose card was skipped keeps
            # all of it), and one at the end of the reel, made the way a
            # clip's is: outro.finish writes the reel from the join.
            paths = [c.path for c in reel.parts]
            trims = [outro.DURATION if outro.has_outro(c.path, (made_seconds or {}).get(
                str(c.path), c.candidate.end - c.candidate.start)) else 0.0 for c in reel.parts]
            out = clip_dir / reels.file_name(reel)
            joined = out.with_name(f"{out.stem}.pre-card.mp4") if card else out
            try:
                lengths = reels.join(paths, joined, trims)
            except Exception as e:
                if card:
                    discard(joined)
                print(f"      ({label.lower()} not made: {e})")
                continue
            if card:
                outro.finish(joined, out, config)
            scores = {"sport_reel": reel.kind, "sport_label": label, "sport_parts": len(reel.parts)}
            chapters = reels.chapters(reel.parts, lengths)
            row = before.get((reel.kind, reel.subject, (opts or {}).get("profile")))
            # Its own length, not the source's span: the card shows it.
            end = _free_end(db, video_id, start, start + sum(lengths), row["id"] if row else None)
            if row is not None and _keeps_project_export(db, row["id"]):
                # The reel's file is an editor export (K2, E5): kept, as a
                # clip's is (_register_clip). The join just made is unused.
                print(f"      {label}: kept the editor's export of it")
                continue
            if row is not None:
                # Made again: its title is kept (it may have been edited),
                # its chapters are this join's.
                db.set_clip(row["id"], path=str(out), end_s=end, scores=json.dumps(scores), description=chapters)
                print(f"      {label} made again: {row['title']} ({len(reel.parts)} moments, {sum(lengths):.0f}s)")
                continue
            candidate = ClipCandidate(start=start, end=end, score=max(c.candidate.score for c in reel.parts),
                                      hook=reel.title, subscores=scores)
            meta = ClipMetadata(title=reel.title, description=chapters, hashtags=[])
            known = {**(opts or {}), "reel": reel.kind, **({"of": reel.subject} if reel.subject else {})}
            clip = _register_clip(db, video_id, candidate, out, meta, json.dumps(known), config)
            if clip:
                reel_clips.append(clip)
                print(f"      {label}: {reel.title} ({len(reel.parts)} moments, {sum(lengths):.0f}s)")
    except Exception as e:
        print(f"      (story reels not made: {e})")
    return reel_clips


def _keeps_project_export(db, clip_id) -> bool:
    """Whether a run that made this clip's window (or story reel) again
    leaves the clip on its file, because that file is an export of Clips
    Kitty Editor (StateDB.project_export_of; editor suite step K2, E5). A
    run re-points an existing clip at its fresh render; over an export that
    would lose the editor's changes without a word, so the export is kept,
    as Make clips again keeps every edited clip. False for every other clip,
    so a run changes them exactly as before, and for a database that can't
    tell."""
    import sqlite3

    export_of = getattr(db, "project_export_of", None)
    if export_of is None:
        return False
    try:
        return export_of(int(clip_id)) is not None
    except (sqlite3.Error, TypeError, ValueError):
        return False


def _reel_rows(db: StateDB, video_id: str) -> dict:
    """The video's story reels already made, by (kind, team or player,
    Longform profile or None)."""
    rows = {}
    for row in db.clips_for_video(video_id):
        try:
            opts = json.loads(row["render_opts"] or "{}")
        except ValueError:
            continue
        if isinstance(opts, dict) and opts.get("reel"):
            rows[(opts["reel"], opts.get("of", ""), opts.get("profile"))] = row
    return rows


def _free_end(db: StateDB, video_id: str, start: float, end: float, own: int | None = None) -> float:
    """`end`, or the next hundredth after it that no other clip of the video
    has with this start: a clip's window is what its row is known by."""
    end = round(end, 2)
    while True:
        row = db.conn.execute(
            "SELECT id FROM clips WHERE video_id = ? AND start_s = ? AND end_s = ?",
            (video_id, round(start, 2), end),
        ).fetchone()
        if row is None or row["id"] == own:
            return end
        end = round(end + 0.01, 2)


# What only a person sets on one clip. The timeline editor's Apply always
# sends `edit` (null when nothing is cut), with any split drawn or changed
# there; the Captions panel sends `captions` and the colour controls
# `adjust`; the Layout buttons, caption fixes, Fix speakers and the AI chat
# edit set the others. A first run writes none.
_BY_HAND = ("edit", "crop", "caption_lines", "speaker_edits", "adjust", "captions", "normalize_audio")
# What the job decides for every clip, whatever a clip saved: Longform's
# profile, Podcast, Two people, Vertical Live, the sport, and who is heard talking,
# which every render hears again.
_JOB_DECIDES = ("profile", "podcast", "two_people", "vertical_live", "sport", "speaker_turns", "job_captions", "stop_by")
# What a render saves about how it framed the clip, and where the app put its
# captions for that.
_FRAMED_BY = ("gaming", "podcast", "two_people", "captions_placed", "vertical_live", "sport", "sport_screen")
# A webcam a person chose for the whole job (gaming/run.py TRUSTED): set up
# for this video before processing, or remembered for the creator.
_JOB_PERSON = ("user", "creator")
_WEBCAMS = ("cam", "cam2")


def captions_on(config: dict, opts: dict) -> bool:
    """Whether a clip burns captions. The clip's own switch (the editor's
    Captions tab) wins; without one, the choice of the job that made it,
    saved with the clip as `job_captions` (#128: a clip made with captions
    off got them back at its first edit). Not `captions` itself, which only
    a person sets and which marks the clip as edited by hand."""
    return bool(config["clips"].get("captions", True)
                and opts.get("captions", opts.get("job_captions", True)))


def _clear_render_leftovers(clip_dir: Path, data_dir: Path) -> None:
    """The captions file and in-between videos a render left in this video's
    clip folder when the app was closed in the middle of it, removed as the
    video renders again (core/housekeeping.py), and the caption fonts copied
    beside them once no captions file is left. Never fails the run."""
    try:
        from core.housekeeping import clear_render_leftovers

        if clear_render_leftovers(clip_dir, data_dir):
            from video.fonts import release

            release(clip_dir)
    except Exception as e:
        print(f"      (could not clear an earlier render's leftovers: {e})")


def _window(candidate) -> tuple[float, float]:
    """A clip's window as its row is known by (core/state.py add_clip)."""
    return round(candidate.start, 2), round(candidate.end, 2)


def _name_files(db: StateDB, video_id: str, candidates: list, clip_dir: Path, own: int | None = None) -> None:
    """Give each clip about to be made a file of its own. The usual name is
    from whole seconds, so two clips that start and end in the same seconds
    (179.96-199.98 and 179.96-199.04) would share one, and the older one play
    the newer one's video: the second gets "-2". A clip made again keeps its
    file. `own`: the row being made again, whatever its new window."""
    taken: dict[str, set] = {}
    for row in db.clips_for_video(video_id):
        if row["path"] and row["id"] != own and Path(row["path"]).parent.name == clip_dir.name:
            taken.setdefault(Path(row["path"]).stem, set()).add((row["start_s"], row["end_s"]))
    for candidate in candidates:
        window, usual, n = _window(candidate), candidate.file_stem, 1
        name = usual
        while taken.get(name, set()) - {window}:
            n += 1
            name = f"{usual}-{n}"
        taken.setdefault(name, set()).add(window)
        if n > 1:
            candidate.file_name = name


def _edited(opts: dict) -> bool:
    """Whether the creator made this clip again by hand (D33): it holds a key
    only a person sets on one clip, or a split no run writes, turned off for
    this clip (null) or on for it alone ("clip"). A split saved as "user"
    doesn't count on its own: one set up before processing is saved so on
    every clip the run makes, and Apply sends `edit` with one drawn there."""
    if any(k in opts for k in _BY_HAND):
        return True
    if "gaming" not in opts:
        return False
    split = opts["gaming"]
    return split is None or (isinstance(split, dict) and split.get("by") == "clip")


def _clip_split(split, job_split, gaming_job: bool) -> dict:
    """An edited clip's split, as {"gaming": ...} to lay over the job's, or {}
    for the job's own (D33). One a person set for this clip (off, drawn, or on
    for it alone) stays whatever the job; "user" may also be a split set up
    for an earlier run, which nothing tells apart. One a run found or
    remembered stays only in a Gaming / Reaction job, with its layout, and
    takes the webcam a person chose for this job when there is one."""
    if split is None or (isinstance(split, dict) and split.get("by") in ("user", "clip")):
        return {"gaming": split}
    if not gaming_job or not isinstance(split, dict):
        return {}
    if isinstance(job_split, dict) and job_split.get("by") in _JOB_PERSON:
        split = {**split, **{k: job_split[k] for k in _WEBCAMS if k in job_split}, "by": job_split["by"]}
    return {"gaming": split}


def _creator_choices(db: StateDB, video_id: str, config: dict, gaming_opts: dict | None = None,
                     profile: str | None = None) -> dict:
    """The saved options of this video's clips the creator made again by
    hand, by window, for a run that makes those windows again to render them
    with (D33): what "Make it again with my edits" renders, less what the job
    decides. Only clips of this output (Shorts, or Longform's `profile`),
    never a story reel. A clip nobody edited isn't here: it renders as the
    job says, as it always did.

    A Sports job takes only what a person set on the clip alone: a match
    keeps the job's framing and look. `gaming_opts` is the job's split
    (_gaming_prepare), for the webcam a person chose for it."""
    from core import modes

    gaming_job, sport_job = modes.is_gaming(config), bool(modes.sport(config))
    job_split = (gaming_opts or {}).get("gaming")
    out = {}
    for row in db.clips_for_video(video_id):
        try:
            opts = json.loads(row["render_opts"] or "{}")
        except ValueError:
            continue
        if not isinstance(opts, dict) or opts.get("reel") or opts.get("profile") != profile or not _edited(opts):
            continue
        if sport_job:
            choice = {k: opts[k] for k in _BY_HAND if k in opts}
        else:
            choice = {k: v for k, v in opts.items() if k not in _JOB_DECIDES and k != "gaming"}
            if "gaming" in opts:
                choice.update(_clip_split(opts["gaming"], job_split, gaming_job))
        out[(round(float(row["start_s"]), 2), round(float(row["end_s"]), 2))] = choice
    return out


def _with_choices(job_opts: dict | None, choices: dict | None) -> dict | None:
    """A clip's render options: the job's, with the creator's saved choices
    over them. Without choices, the job's own, the same object."""
    if not choices:
        return job_opts
    return {**(job_opts or {}), **choices}


def _made_seconds(candidate, render_opts_json: str) -> float:
    """How long a clip plays as rendered, before its end card: its window,
    or what the edit it was rendered with keeps of it, at its speed. A story
    reel trims each clip's card by it."""
    window = candidate.end - candidate.start
    try:
        opts = json.loads(render_opts_json) if render_opts_json else {}
    except ValueError:
        return window
    edit = opts.get("edit") if isinstance(opts, dict) else None
    if not edit:
        return window
    from video_editor.timeline import made_seconds

    try:
        return made_seconds(edit, window)
    except (TypeError, ValueError):
        return window


def _remote_renderer(config: dict):
    """Remote rendering's dispatcher when it is on, else None. Never lets a
    problem with it stop a video: that renders here instead."""
    try:
        from remote_render import dispatch

        return dispatch.renderer_for(config)
    except Exception as e:
        print(f"      (remote rendering unavailable, rendering here: {e})")
        return None


def _vertical_live_requested(config: dict) -> bool:
    from core import modes

    return modes.is_vertical_live(config)


def _gaming_prepare(source: Path, candidates: list, clip_dir: Path, config: dict) -> dict | None:
    """Gaming / Split-Screen's once-per-video webcam search (gaming/run.py),
    as the render options every clip gets. Fails closed: on any error the
    clips still render, each deciding for itself or falling back to the
    standard layout."""
    try:
        from gaming import run as gaming_run

        return {"gaming": gaming_run.prepare(source, candidates, config, clip_dir)}
    except Exception as e:
        print(f"      (Gaming webcam search failed, each clip decides for itself: {e})")
        return {"gaming": {}}


def _try_gaming_render(intermediate: Path, render_path: Path, opts: dict, config: dict,
                       ass_path: Path | None, vf_extra: str, normalize: bool,
                       place_captions=None, **ad) -> dict | None:
    """One clip in the gaming layout (gaming/run.py). None means the standard
    renderer takes it: a camera filling the frame, or any error at all."""
    try:
        from gaming import run as gaming_run

        g = opts.get("gaming")
        return gaming_run.render(intermediate, render_path, g if isinstance(g, dict) else {}, config,
                                 ass_path=ass_path, vf_extra=vf_extra, normalize=normalize,
                                 place_captions=place_captions, **ad)
    except Exception as e:
        if config.get("clips", {}).get("whole"):
            # Detection can fail; preserve the entire frame using the existing
            # fit composition. A render failure propagates instead of cropping.
            from core.modes import probe_size
            from gaming import compose, layout

            width, height = probe_size(intermediate)
            settings = {"preset": "blurred", "cam": None, "game_box": [0, 0, 1, 1], "panels": []}
            plan = layout.plan(width, height, settings)
            compose.render(intermediate, render_path, plan, ass_path=ass_path,
                           vf_extra=vf_extra, normalize=normalize)
            return {**settings, "layout": plan.kind, "used_preset": plan.preset, "used_cam": None}
        print(f"      (Gaming layout failed, using the standard layout: {e})")
        return None


def _gaming_scoring_inputs(config: dict, video, db: StateDB, games: list, hype_out: dict,
                           heard: dict | None = None):
    """(the gaming profile, what chat's reactions mark, what the game's sound
    marks) for a gaming stream. Failure-safe: anything that goes wrong scores
    it as a gaming stream with whatever is known, never as nothing."""
    from analysis import gaming

    try:
        if not games and hype_out.get("games"):
            games = hype_out["games"]
            db.set_video_games(video.video_id, games)
        profile = gaming.profile_for(config, games, video.title)
    except Exception as e:
        print(f"      (gaming profile: {e}; scoring as a generic game)")
        profile = gaming.GamingProfile(weights=dict(gaming.STANDARD_WEIGHTS))
    chat = None
    if hype_out.get("messages"):
        try:
            from analysis.chat_moments import chat_signal

            k = gaming.knowledge()
            chat = chat_signal(hype_out["messages"], video.duration, k.get("chat_classes") or {},
                               float(k.get("chat_lag_seconds", 6)), k.get("chat_ignore") or [])
        except Exception as e:
            print(f"      (chat moments unavailable: {e})")
    sounds = None
    if heard:
        try:
            from analysis.game_audio import sound_signal

            k = gaming.knowledge()
            seconds = max(v.size for v in heard.values())
            # Weighted for the game played in each part of the stream.
            sounds = sound_signal(heard, k.get("sound_groups") or {}, profile.genre_track(seconds),
                                  k.get("genre_sounds") or {})
        except Exception as e:
            print(f"      (game sounds unavailable: {e})")
    return profile, chat, sounds


class MatchReading:
    """A Sports job's reading of the video beside transcription (sports/): the
    match's sound (the crowd and the whistle, from the sound model) and the
    sport's own pass (soccer: the score box), both started before Whisper and
    finished into what find_clips takes.

    The Shorts and the Longform paths share it, so a match is read the same
    way whichever output it is for. Each part is optional: whatever can't be
    read, the match is scored without."""

    def __init__(self, config: dict, video):
        from core import modes

        self.config, self.video = config, video
        self.name = modes.sport(config)
        self._heard: dict = {}
        self._read: dict = {}
        self._threads = [
            threading.Thread(target=self._listen, daemon=True, name="game-sounds-prepass"),
            threading.Thread(target=self._prepass, daemon=True, name="sport-prepass"),
        ]
        for thread in self._threads:
            thread.start()

    def _listen(self) -> None:
        try:
            import sports
            from analysis import game_audio, panns

            if not panns.available():
                print("      (match sounds: the sound model isn't installed, scoring without it)")
                return
            self._heard["heard"] = game_audio.listen(self.video.path, sports.sound_groups(self.name))
        except Exception as e:
            print(f"      (match sounds unavailable: {e})")

    def _prepass(self) -> None:
        try:
            import sports

            self._read.update(sports.prepass(self.config, self.video.path, self.video.duration))
        except Exception as e:
            print(f"      ({self.name}: reading the video failed: {e})")

    def finish(self, hype_out: dict | None = None):
        """(the sport's profile, what chat's reactions mark, what the match's
        sound marks), once both passes are done: long before Whisper, bar a
        stuck decode, or a sport whose own pass takes longer on a long video
        (sports.prepass_wait: basketball's scoreboard took 25 minutes on a
        79-minute game)."""
        import sports

        waits = (900, sports.prepass_wait(self.config, float(getattr(self.video, "duration", 0) or 0)))
        for thread, wait in zip(self._threads, waits):
            cancel.wait(thread, wait, self.video.video_id)
            if thread.is_alive():
                what = "the match's sound" if thread is self._threads[0] else "its reading of the video"
                print(f"      ({self.name}: {what} still running after {wait:.0f}s; going on without it)")
        return _sport_inputs(self.config, self.video, hype_out or {}, self._heard.get("heard"), self._read)


def _sport_inputs(config: dict, video, hype_out: dict, heard: dict | None, prepass: dict):
    """(the sport's profile, what chat's reactions mark, what the match's
    sound marks) for a job with a sport. The profile carries the crowd and
    the whistle as curves of their own and whatever the sport's prepass read
    (soccer: the scoreboard). Failure-safe: a match with none of it is still
    scored, as a match."""
    import sports
    from analysis import gaming

    profile = sports.profile_for(config, video)
    for key, value in (prepass or {}).items():
        setattr(profile, key, value)
    chat = None
    if hype_out.get("messages"):
        try:
            from analysis.chat_moments import chat_signal

            k = gaming.knowledge()
            chat = chat_signal(hype_out["messages"], video.duration, k.get("chat_classes") or {},
                               float(k.get("chat_lag_seconds", 6)), k.get("chat_ignore") or [])
        except Exception as e:
            print(f"      (chat moments unavailable: {e})")
    sounds = None
    profile.curves = {}
    if heard:
        try:
            from analysis.game_audio import sound_signal

            groups = sports.sound_groups(profile.name)
            seconds = max(v.size for v in heard.values())
            track = profile.genre_track(seconds)
            sounds = sound_signal(heard, groups, track, profile.sound_weights())
            # The crowd and the whistle (and a sport's own, like basketball's
            # buzzer) each as a curve of their own: the moments are typed by
            # which of them agree.
            for name in profile.sound_curves():
                if name in heard:
                    one = sound_signal({name: heard[name]}, groups, track, {profile.name: {name: 1.0}})
                    if one is not None:
                        profile.curves[name] = one.game
            # ...and how sure the sound model is that a crowd is cheering, as
            # it heard it: what dates a goal the scoreboard confirms.
            if "crowd" in heard:
                profile.curves["crowd_heard"] = heard["crowd"]
        except Exception as e:
            print(f"      (match sounds unavailable: {e})")
    board = getattr(profile, "board", None)
    if board is not None and board.box:
        teams, final = board.teams(), board.final()
        # "goal(s)", "basket(s)": the sport's own word for a score.
        scored = (profile.event_label(profile.scoring_types[0]).lower()
                  if getattr(profile, "scoring_types", None) else "goal")
        print(f"      Scoreboard: {len(board.changes)} {scored}(s) read"
              + (f", {teams[0]} v {teams[1]}" if teams else "")
              + (f", {final[0]}-{final[1]} at the end" if final else ""))
    resolve = getattr(profile, "resolve_footage", None)
    if resolve is not None and resolve(board) == "sideline":
        chosen = (profile.option or {}).get("footage") == "sideline"
        print("      Footage: club or phone" + ("" if chosen else " (no score box on screen)"))
    return profile, chat, sounds


def _listening_for(config: dict, video, url: str) -> str | None:
    """The names Whisper listens for in a sport's video (sports.hotwords). A
    sport that reads the video's description (basketball: its players, and
    who won) gets it asked for when the download was reused: a file already
    on disk comes back without one (_cached_or_download), and on an NBA game
    Whisper then listened for the two teams alone."""
    import sports

    if not getattr(video, "description", "") and sports.reads_description(config):
        from sources.dispatch import description

        video.description = description(url)
    return sports.hotwords(config, video)


def _cached_or_download(url: str, data_dir: Path, db: StateDB, vertical: bool = False):
    """Reprocessing must never depend on the platform being reachable: when
    the source file is already on disk, use it (with title/channel from the
    DB) instead of re-contacting YouTube/Twitch — which can rate-limit or
    bot-block repeat requests."""
    from core.models import DownloadedVideo
    from sources import dispatch

    source, video_id = dispatch.identify(url)
    # Vertical Live keeps its own copy (sources/vertical.py): the horizontal
    # file of the same video must never stand in for the vertical one. An
    # uploaded file is what it is, so it has only the one copy.
    if vertical and source != "local":
        from sources.vertical import SUFFIX

        cached = cached_source(data_dir / "downloads", f"{video_id}{SUFFIX}")
    else:
        cached = cached_source(data_dir / "downloads", video_id)
    if cached is None:
        return dispatch.download(url, data_dir / "downloads", vertical=vertical)

    if source == "local":
        # A copy whose import was stopped part-way has no index and cannot be
        # read. It used to pass as "already downloaded", and the job then died
        # in transcription with PyAV's InvalidDataError, which reads like a
        # codec problem and is not one (#122). New imports cannot leave one
        # behind; this is for copies that older versions already did.
        from video.encoding import readable_video

        if not readable_video(cached):
            discard(cached)
            raise ValueError(
                "This file did not finish importing, so its copy could not be read. "
                "Remove it from the queue and add the file again."
            )

    import subprocess

    # Cached files from before the H.264-only YouTube selector can be AV1 —
    # every analysis/render pass software-decodes those, which once made a
    # 25-min video slower than a 2-hour H.264 VOD. Swap for H.264 while the
    # platform is reachable; otherwise the slow cached copy still works.
    codec = subprocess.run(
        [ffprobe(), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(cached)],
        capture_output=True, text=True,
    ).stdout.strip()
    if codec in ("av1", "vp9") and source != "local":  # a file from the PC has nowhere to come from again
        print(f"      Cached source is {codec} (slow to decode) — re-downloading as H.264")
        try:
            fresh = dispatch.download(url, data_dir / "downloads", vertical=vertical)
            # The replacement usually lands as .mp4 while the slow copy was
            # .webm, and yt-dlp writes the new name rather than overwriting
            # the old one — so without this the video is on disk twice, at a
            # couple of GB each. Only the file we just replaced is removed.
            if fresh.path.resolve() != cached.resolve() and cached.exists():
                discard(cached)
                print(f"      Removed the superseded {cached.suffix} copy")
            return fresh
        except Exception:
            print("      Re-download failed — using the cached copy")

    row = db.conn.execute(
        "SELECT title, channel_name FROM videos WHERE video_id = ?", (video_id,)
    ).fetchone()
    title = (row["title"] if row and row["title"] else "") or ""
    channel = (row["channel_name"] if row else "") or ""

    # A cached file usually means a row written when it was downloaded. Not
    # always: the database can be reset, moved, or lost while downloads/
    # survives, and files get copied in by hand. Falling back to the ID there
    # is not just an ugly label — an empty channel attaches the video to no
    # creator, so catchphrase learning and preference history silently never
    # run on it. One metadata request is cheap next to re-fetching several GB.
    if not title or title == video_id or not channel:
        try:
            fetched_title, fetched_channel = dispatch.metadata(url)
            title = title if title and title != video_id else fetched_title
            channel = channel or fetched_channel
            if row and (title != (row["title"] or "") or channel != (row["channel_name"] or "")):
                db.conn.execute(
                    "UPDATE videos SET title = ?, channel_name = ? WHERE video_id = ?",
                    (title, channel, video_id),
                )
                db.conn.commit()
        except Exception as e:
            # Offline, rate-limited, or a local upload. The whole point of this
            # branch is that reprocessing works without the platform, so this
            # stays non-fatal and the ID remains the fallback.
            print(f"      (could not fetch title/channel: {e})")

    probe = subprocess.run(
        [ffprobe(), "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(cached)],
        capture_output=True, text=True,
    )
    duration = float(probe.stdout.strip() or 0)
    print("      Source already downloaded — skipping the download")
    return DownloadedVideo(
        video_id=video_id,
        title=title or video_id,
        path=cached,
        duration=duration,
        channel=channel,
    )


def _safe_name(name: str, fallback: str) -> str:
    """Make a name safe as a Windows folder: strip reserved characters,
    trailing dots/spaces, and overlong text."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip().rstrip(". ")
    return cleaned[:60].strip() or fallback


# What the Highlights post style (#125, removed) saved with a clip: its title
# card's words in the render options, and its look in the caption style.
_OLD_CARD_KEYS = ("headline", "subline")
_OLD_STYLE_KEYS = ("post_style", "card_position")


def _plain_caption_style(style):
    """A caption style without the removed Highlights post style's keys:
    the person's own caption settings, as they always were."""
    if not isinstance(style, dict) or not any(k in style for k in _OLD_STYLE_KEYS):
        return style
    return {k: v for k, v in style.items() if k not in _OLD_STYLE_KEYS}


def _drop_post_style(opts: dict) -> dict:
    """A clip's render options without what the removed Highlights post
    style saved: no title card words, and a caption style with no post style
    or card position (one left empty goes, so the job's style applies).
    The same dict when it had none of them."""
    style = opts.get("caption_style")
    plain = _plain_caption_style(style)
    if plain is style and not any(k in opts for k in _OLD_CARD_KEYS):
        return opts
    out = {k: v for k, v in opts.items() if k not in _OLD_CARD_KEYS}
    if plain is not style:
        if plain:
            out["caption_style"] = plain
        else:
            del out["caption_style"]
    return out


END_PAD = 0.4            # a clip's render runs this far past its end: Whisper's word ends run early


def _render_files(
    source: Path,
    candidate: ClipCandidate,
    segments: list[Segment],
    clip_dir: Path,
    config: dict,
    render_opts: dict | None = None,
    content_language: str = "en",
) -> tuple[Path, str]:
    """Pure file work — cut, track, crop, captions, color. NO database access
    and NO LLM call, so it is safe to run in a worker thread. Returns the
    finished clip path and the persisted render-options JSON.

    render_opts (all optional, persisted per clip, set by the user or the AI
    edit assistant): captions, caption_style, caption_lines, crop, filter,
    adjust.
    """
    from video.filters import combined_chain

    # Rendering a clip is FFmpeg plus per-frame tracking — minutes each, and a
    # video can queue a dozen. Checking on entry means a cancelled job burns
    # through its remaining queue instead of rendering clips nobody will see.
    # Safe for the API's re-render paths too: this only fires when the video
    # the worker is actively processing has been cancelled.
    cancel.check_active()

    # A clip saved with the removed Highlights post style renders with the
    # person's own caption style and no title card, and is saved without it.
    opts = _drop_post_style(render_opts or {})
    if config["clips"].get("whole") or opts.get("whole"):
        config = {**config, "clips": {**config["clips"], "whole": True, "outro": False}}
        opts["whole"] = True
    # A campaign's clip (server/clipto.py): "Ad" on its first seconds. Kept with
    # the clip, so every later render of it does the same.
    ad = bool(config["clips"].get("ad_label") or opts.get("ad_label"))
    stem = candidate.file_stem
    final_path = clip_dir / f"{stem}.mp4"
    clip_dir.mkdir(parents=True, exist_ok=True)

    # The end card is part of PRODUCING the clip, not something applied to it
    # afterwards -- the same way CapCut exports its outro. So when it is on,
    # everything below renders to a scratch file and the final clip is written
    # once, by the concat in outro.finish(), already containing the card.
    #
    # This is not a style preference. A clip open in the app's preview holds a
    # Windows handle that forbids DELETING the file but permits WRITING it, so
    # every version that replaced a finished clip lost its card to whichever
    # clips you happened to be looking at -- one run managed 37 of 49 and spent
    # twelve minutes stalling on locks it could never win.
    from video import outro as _outro

    wants_card = _outro.enabled(config)
    render_path = clip_dir / f"{stem}.pre-card.mp4" if wants_card else final_path

    # Longform rendering profile (render_opts["profile"], set only by the
    # longform module): 16:9 1920x1080 output, no vertical crop/tracking.
    # Absent for every existing Shorts clip — their path is unchanged.
    landscape = bool(opts.get("profile"))
    # Loudness: on unless this clip opted out (see settings/editor).
    normalize = bool(opts.get("normalize_audio", True))
    # Podcast: opt-in, per video. Multi-cam footage is framed shot by shot, one
    # steady crop on whoever is talking in each (see video/podcast.py). Read
    # from the job config or a persisted per-clip flag.
    # When false the tracking path below is entered exactly as before.
    podcast = bool(opts.get("podcast") or config["clips"].get("podcast"))
    # Vertical Live (core/modes.py): the source is already a finished 9:16
    # composition. One encode of the whole frame at 1080x1920: no tracking,
    # no crop, no layout change. Read from the job config or the per-clip flag,
    # so editor re-renders keep it.
    from core import modes

    vertical_live = not landscape and (modes.is_vertical_live(opts) or modes.is_vertical_live(config))
    # A match (the Sports toggle, sports/): framed by the ball and the play.
    # From the job or the clip's saved options, so re-renders keep it.
    sport_name = modes.sport(opts) or modes.sport(config)
    # The phone screen a sport's crop fills (the Sports row's Crop): the
    # clip's own, else the job's. Only "full" is ever written; absent is the
    # default, the picture kept clear of the apps' text.
    job_sport = (config.get("clips") or {}).get("sport")
    sport_screen = (opts.get("sport_screen")
                    or (job_sport.get("screen") if isinstance(job_sport, dict) else None)) if sport_name else None
    # Gaming / Split-Screen (gaming/): opt-in, per video or per clip. Tried
    # first inside the tracked branch; anything it declines or fails at goes
    # on to the standard layout below. Off -> never imported.
    # A split turned off for this clip in the editor ("gaming": null) stays
    # off in a job that has it on (D33).
    gaming = (not landscape and not vertical_live and not podcast
              and (modes.is_gaming(opts)
                   or (modes.is_gaming(config) and not ("gaming" in opts and opts["gaming"] is None))))
    # Two people (video/two_people.py): opt-in, per video. Both people on
    # screen, one above the other. The clip's own Layout choice wins over it;
    # it wins over Podcast, since the person asked for both of them.
    two_people = (not landscape and not vertical_live and not gaming and not sport_name
                  and (opts.get("crop") == "two_boxes" or (opts.get("crop") is None and (
                      modes.two_people(opts) or modes.two_people(config)))))
    if two_people:
        podcast = False
    people_kept = None       # its shots, saved with the clip
    gaming_kept = None
    framing_quality = None   # the sport framing's quality, saved with the clip
    canvas = (1920, 1080) if landscape else (1080, 1920)

    # Color: preset filter (per-clip wins over job/config default) + manual
    # brightness/saturation/contrast adjustments.
    filter_name = opts.get("filter") or config["clips"].get("filter") or "none"
    vf_extra = combined_chain(filter_name, opts.get("adjust"))
    if landscape:
        fit = (
            "scale=1920:1080:force_original_aspect_ratio=decrease:flags=lanczos,"
            "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1"
        )
        vf_extra = f"{fit},{vf_extra}" if vf_extra else fit
    elif vertical_live:
        # Nothing at all for a 1080x1920 source: the trim and captions need an
        # encode anyway, a rescale on top would only cost quality.
        fit = modes.fit_filter(*modes.probe_size(source))
        if fit:
            vf_extra = f"{fit},{vf_extra}" if vf_extra else fit

    # Manual edits from the Shorts editor (trim/cuts/mutes/volume/fades) —
    # non-destructive: stored in render_opts, applied fresh on every render.
    edit = None
    if opts.get("edit"):
        from video_editor.timeline import EditList

        edit = EditList.from_dict(opts["edit"], duration=candidate.duration)

    lines = None
    # Per-clip style wins; otherwise the job/config default chosen at generate time.
    caption_style = _plain_caption_style(opts.get("caption_style") or config["clips"].get("caption_style"))
    if caption_style:
        # One of the editor's presets, an old saved style mapped to one.
        from video.caption_presets import normalize

        caption_style = normalize(caption_style)
    from video import caption_presets
    from video import two_people as two_people_mod

    # Captions the app itself put in a layout's own place start from their
    # usual one again: this render says where they go.
    if caption_presets.placed_by_app(opts):
        caption_style = {k: v for k, v in caption_style.items() if k != "y"}
        opts = {k: v for k, v in opts.items() if k != "captions_placed"}
    # Where someone other than the main speaker talks, when the caption style
    # asks for them in a second colour (#126). Empty for every other clip.
    turns: list = []
    if captions_on(config, opts):
        lines = opts.get("caption_lines")  # user-corrected caption text, if any
        if _wants_second_speaker(config, opts):
            from video.captions import (
                DEFAULT_STYLE,
                build_caption_lines,
                line_fit,
                paint_turns,
                tag_lines,
                words_of,
            )

            turns = _speaker_turns(source, candidate, segments, config, opts)
            # What was heard, with what a person said in the editor laid over
            # it (speaker_edits): theirs is the last word on any stretch.
            said = paint_turns(turns, opts.get("speaker_edits"))
            # Lines end where the speaker changes; saved ones keep the user's
            # grouping and are marked with who says them. Before the cuts
            # below: the turns are timed on the clip as it was heard.
            if lines is not None:
                # Also with nobody else talking: a mark an earlier render left
                # on a saved line must not colour it now.
                lines = tag_lines(lines, said, words_of(segments, candidate))
            elif said:
                wpc = {**DEFAULT_STYLE, **(caption_style or {})}["words_per_caption"]
                lines = build_caption_lines(segments, candidate, wpc, said,
                                            fit=line_fit(caption_style, canvas, content_language))
        if edit is not None and (edit.keep is not None or abs(edit.speed - 1) >= 0.01):
            # Sections were cut out and/or the clip was sped up: every
            # surviving caption shifts to its new time on the edited timeline.
            from video.captions import DEFAULT_STYLE, build_caption_lines, line_fit
            from video_editor.captions import remap_lines

            if lines is None:
                wpc = {**DEFAULT_STYLE, **(caption_style or {})}["words_per_caption"]
                lines = build_caption_lines(segments, candidate, wpc,
                                            fit=line_fit(caption_style, canvas, content_language))
            lines = remap_lines(lines, edit)
    # Watermark & branding (opts["watermark"], else the job/config default).
    # Text folds into the ASS burn now; the image overlay runs after the
    # final render. Absent -> no branding, path unchanged.
    from video_editor import watermark as _wm

    wm_cfg = opts["watermark"] if "watermark" in opts else config["clips"].get("watermark")
    wm_assets = Path(config["paths"]["data_dir"]) / "branding" / "assets"

    def text_file(style: dict | None, usual: list | None = None) -> Path | None:
        """The words burned into the clip, as one ASS file: its captions in
        `style`, the hook title, the watermark's text, a campaign's "Ad".
        None without any."""
        path = None
        if captions_on(config, opts):
            path = build_captions(
                segments, candidate, clip_dir / f"{stem}.ass",
                style=style,
                lines=lines,
                canvas=canvas,
                language=content_language,
                **({"usual": usual} if usual else {}),
            )
        # Hook title (big text, top third, first few seconds) burns through the
        # same ASS/subtitles path as captions — correct at final resolution.
        if edit is not None and edit.hook:
            from video.captions import caption_font_for
            from video_editor.overlay import ensure_hook

            path = ensure_hook(
                path, clip_dir / f"{stem}.ass", edit.hook, canvas=canvas,
                font=caption_font_for(content_language, None) or "Arial Black",
            )
        if wm_cfg and _wm.has_text(wm_cfg):
            path = _wm.ensure_text(
                path, clip_dir / f"{stem}.ass", wm_cfg, canvas, duration=candidate.duration
            )
        if ad:
            from video_editor import ad_label

            path = ad_label.ensure_ad(
                path, clip_dir / f"{stem}.ass", canvas,
                ad_label.busy_rows(style, canvas, language=content_language),
            )
        return path

    ass_path = text_file(caption_style)

    def place_captions(y: float, usual: list | None = None) -> Path | None:
        """The words again with the captions centred at `y` (a share of the
        height), for a layout with a better place for them than the usual one
        (Dual blur, Two people), saved with the clip; in the `usual` stretches
        (seconds) they stay at the usual one. Only captions still at their
        usual place: one a person chose, or put back at the bottom after the
        app had moved them ("captions_placed" says where to), is kept."""
        nonlocal ass_path, caption_style, opts
        if captions_on(config, opts) and "captions_placed" not in opts:
            style = caption_presets.normalize(caption_style)
            if style["position"] == "bottom" and style.get("y") is None:
                caption_style = {**style, "y": y}
                opts = {**opts, "captions_placed": y}
                ass_path = text_file(caption_style, usual)
        return ass_path

    # Whisper's word timestamps often end a hair BEFORE the word is finished
    # being spoken, so a cut exactly at the last word's end clips its audio —
    # the caption shows the word but the voice cuts out. Pad the cut a beat
    # past the transcript end. Captions were already built above from the
    # unpadded window, so no extra words appear on screen. Never past
    # render_opts["stop_by"] (_stop_by): a sport clip's end is put just before
    # the next shot, and the pad showed 0.4 s of it, then the end. A stop the
    # end was moved past by hand is out of date: the pad is as ever then.
    from dataclasses import replace

    pad = 0 if config["clips"].get("whole") else END_PAD
    stop = opts.get("stop_by")
    if isinstance(stop, (int, float)) and float(stop) >= candidate.duration - 0.01:
        pad = max(0.0, min(pad, float(stop) - candidate.duration))
    padded = replace(candidate, end=candidate.end + pad)

    # Staging files for this render. Cleaned in a finally: a failed render, a
    # crash mid-tracking or a cancel used to leave its multi-hundred-MB
    # intermediate behind forever, and repeated testing quietly filled the
    # disk with them.
    scratch: list[Path] = []
    try:
        # Vertical Live takes the single-encode branch below, like longform:
        # the tracked path (intermediate cut, face tracking, TalkNet, layout
        # decisions, frames through Python) is never entered.
        if config["clips"].get("vertical", True) and not landscape and not vertical_live:
            # Cut a horizontal intermediate, track the subject, render 9:16.
            intermediate = clip_dir / f"{stem}.source.mp4"
            scratch.append(intermediate)
            cut_clip(source, padded, intermediate)

            if edit is not None:
                # Apply manual edits BEFORE tracking, so the tracker and
                # captions see the final (edited) timeline.
                from video_editor.export import apply_edits

                edited = clip_dir / f"{stem}.edited.mp4"
                scratch.append(edited)
                apply_edits(intermediate, edit, edited)
                discard(intermediate)
                intermediate = edited

            if gaming:
                gaming_kept = _try_gaming_render(intermediate, render_path, opts, config,
                                                 ass_path, vf_extra, normalize, place_captions,
                                                 **({"ad_label": True} if ad else {}))
            if gaming_kept is not None:
                pass  # rendered in the gaming layout (split or game only)
            elif podcast:
                # Separate podcast path (video/podcast.py): per shot, one static
                # crop on the person TalkNet hears talking, moving to a new
                # speaker inside a long shot; every change SNAPS on its frame,
                # with no split screen or letterbox. It reuses the tracker's
                # helpers and score_faces; the stream branch below is untouched.
                from video import podcast as podcast_mod

                tracking_cfg = config["tracking"]
                decision = podcast_mod.analyze(
                    intermediate,
                    model_name=tracking_cfg["detector"],
                    sample_fps=tracking_cfg["sample_fps"],
                )
                # The editor's Layout buttons still win on a podcast clip.
                crop_mode = opts.get("crop", "track")
                if crop_mode == "center":
                    decision = {"mode": "track", "path": [(0.0, 0.5)]}
                elif crop_mode == "letterbox":
                    decision = {"mode": "fit_blur", "region": None}
                podcast_mod.render_clip(
                    intermediate, render_path, decision, ass_path=ass_path,
                    vf_extra=vf_extra, normalize=normalize,
                )
            else:
                from video import cuts, tracker  # lazy: tracker imports torch
                from video.cropper import render_vertical

                crop_mode = opts.get("crop", "track")
                # The play's moment, for a sport that frames around it; not
                # once cuts or a speed change have moved the clip's timeline
                # (the camera's scale stands).
                hints = opts.get("sport_moment") if isinstance(opts.get("sport_moment"), dict) else None
                if hints is not None and edit is not None and (edit.keep is not None
                                                               or abs(edit.speed - 1) >= 0.01):
                    hints = {k: v for k, v in hints.items() if k == "scale"} or None
                sport_framing = (_sport_framing(intermediate,
                                                {**config, "sport_screen": sport_screen} if sport_screen else config,
                                                sport_name, hints)
                                 if sport_name and crop_mode in ("track", "bias_left", "bias_right")
                                 else None)
                if sport_framing is not None:
                    framing_quality = sport_framing.pop("quality", None)
                if crop_mode == "center":
                    tracking = {"mode": "track", "path": [(0.0, 0.5)]}
                elif two_people:
                    tracking_cfg = config["tracking"]
                    tracking = two_people_mod.analyze(
                        intermediate,
                        model_name=tracking_cfg["detector"],
                        sample_fps=tracking_cfg["sample_fps"],
                        shot_aware=cuts.shot_aware_on(tracking_cfg),
                        no_subject=tracking_cfg.get("shot_aware_no_subject", "center"),
                    )
                    # Saved even when no shot has both, so a longer cut of the
                    # clip is looked at again.
                    people_kept = tracking.get("two_people") or {"v": two_people_mod.VERSION}
                    if tracking.get("two_people"):
                        # Which stretch of the video it is about: the editor checks.
                        people_kept = {**people_kept, "start": round(candidate.start, 3)}
                    if tracking.get("two_people") and ass_path is not None:
                        # Clear of both faces: between the chin above and the head below.
                        ass_path = place_captions(people_kept["captions_y"], two_people_mod.usual_spans(people_kept))
                elif sport_framing is not None:
                    # A match (sports/): the ball and the play, not a face.
                    tracking = sport_framing
                    if crop_mode in ("bias_left", "bias_right"):
                        shift = -0.12 if crop_mode == "bias_left" else 0.12
                        tracking["path"] = [(t, x + shift) for t, x in tracking["path"]]
                else:
                    tracking_cfg = config["tracking"]
                    tracking = tracker.compute_tracking(
                        intermediate,
                        model_name=tracking_cfg["detector"],
                        sample_fps=tracking_cfg["sample_fps"],
                        force_fit_blur=(crop_mode == "letterbox"),
                        # On unless set off (ARCHITECTURE.md §5, video/cuts.py).
                        shot_aware=cuts.shot_aware_on(tracking_cfg),
                        no_subject=tracking_cfg.get("shot_aware_no_subject", "center"),
                    )
                    if crop_mode == "letterbox" and tracking["mode"] == "fit_blur":
                        # USER-forced letterbox means "show me the WHOLE frame" —
                        # reaction/gaming mixes need both the person and the
                        # content. Cropping tight to the detected person (the
                        # automatic letterbox behavior) threw away the game side.
                        tracking["region"] = None
                    if tracking["mode"] == "track" and crop_mode in ("bias_left", "bias_right"):
                        shift = -0.12 if crop_mode == "bias_left" else 0.12
                        tracking["path"] = [(t, x + shift) for t, x in tracking["path"]]
                render_vertical(
                    intermediate, tracking, render_path, ass_path=ass_path, vf_extra=vf_extra,
                    normalize=normalize,
                )
        else:
            if edit is not None:
                # Horizontal (or Vertical Live) output: cut plain first, then
                # apply edits and burn captions in the same pass (they land
                # AFTER the cuts).
                from video_editor.export import apply_edits

                plain = clip_dir / f"{stem}.plain.mp4"
                scratch.append(plain)
                cut_clip(source, padded, plain, vf_extra=vf_extra)
                # final: this pass writes the clip (or what the card joins),
                # with its first frame at 0 in every app.
                apply_edits(plain, edit, render_path, ass_path=ass_path, normalize=normalize,
                            final=True)
            else:
                cut_clip(source, padded, render_path, ass_path=ass_path, vf_extra=vf_extra,
                         normalize=normalize, final=True)
    finally:
        # NEVER raise from here. This runs in a `finally`, so an exception
        # would REPLACE whatever the render actually failed with — and the
        # caller treats any exception as a failed clip, so a clip that had
        # already been written would be thrown away too. That is issue #74:
        # a leaked decoder handle made these unlinks fail on Windows, and the
        # resulting WinError 32 buried the real error for every clip.
        for p in scratch:
            discard(p)

    if ass_path is not None:
        if ad:
            from video_editor import ad_label

            opts["ad_label"] = ad_label.placed(ass_path, canvas)   # where it stands, for the editor
        discard(ass_path)
        # A bundled caption font's files were copied beside it for the burn:
        # gone once no clip in this folder still has captions to burn.
        from video.fonts import release

        release(ass_path.parent)

    # Image watermark: one overlay pass on the finished clip (only when set).
    if wm_cfg and _wm.has_image(wm_cfg, wm_assets):
        _wm.apply_image(render_path, wm_cfg, canvas, wm_assets)

    # Animations (HyperFrames, video/hyperframes.py): one more overlay pass,
    # each laid from its start with its alpha, only when the clip has any.
    if opts.get("overlays"):
        from video import hyperframes as _hf

        _hf.apply_overlays(render_path, opts["overlays"],
                           _hf.animations_dir(Path(config["paths"]["data_dir"])))

    # Writes final_path complete, with the card. Never raises and never loses
    # the clip: if the card cannot be made it still writes final_path without
    # one, because every step here WRITES the destination rather than
    # replacing it, which is what a held file permits.
    if wants_card:
        _outro.finish(render_path, final_path, config)

    # A clip the gaming layout handed to the standard renderer (the camera
    # filled the frame) is saved as what it got, so the editor shows that and
    # a re-render frames it the same way.
    if gaming and gaming_kept is None:
        opts = {k: v for k, v in opts.items() if k != "gaming"}
    # The other speaker's turns are the ones this file was burned with, or
    # none: never ones left over from an earlier render.
    opts = {k: v for k, v in opts.items() if k not in ("speaker_turns", "framing")}
    # So are the shots of Two people: a clip made again another way keeps none
    # (a language's captions would follow them).
    opts = {k: v for k, v in opts.items() if k != "two_people"}
    if two_people:
        opts = {k: v for k, v in opts.items() if k != "podcast"}     # it has no say in them
    job_captions = bool(config["clips"].get("captions", True)) and opts.get("job_captions", True)
    # A run with captions off burns none, whatever a clip had switched on in
    # an earlier one: saved, that switch would put them back at its next edit.
    if not config["clips"].get("captions", True) and opts.get("captions"):
        opts = {k: v for k, v in opts.items() if k != "captions"}
    render_opts_json = json.dumps(
        {
            **opts,
            # For the editor: its caption preview colours from these, and its
            # lines break where they do.
            **({"speaker_turns": turns} if turns else {}),
            **({"caption_style": caption_style} if caption_style else {}),
            **({"filter": filter_name} if filter_name != "none" else {}),
            # Persist podcast (a video-level job flag) per clip, so an editor
            # re-render keeps the letterbox instead of falling back to tracking.
            **({"podcast": True} if podcast else {}),
            # Two people: which shots show both, and where, so the editor opens
            # the clip with the same crops and a re-render looks again.
            **({"two_people": people_kept} if people_kept is not None else {}),
            # Same for Vertical Live: a re-render must keep the whole frame,
            # never fall back to tracking. Always written when set, whatever
            # else the clip has (a job with no caption style or filter would
            # otherwise save nothing at all).
            **({"vertical_live": True} if vertical_live else {}),
            # Gaming: the webcam and layout this clip got, so a re-render
            # keeps them (and the editor can show and change them).
            **({"gaming": gaming_kept} if gaming_kept is not None else {}),
            # Persist the resolved branding so a later re-render reapplies it,
            # even when it came from the job/config default (not per-clip opts).
            **({"watermark": wm_cfg} if wm_cfg else {}),
            # The sport, so a re-render frames the ball again, not a face.
            **({"sport": sport_name} if sport_name else {}),
            # A job run with captions off, so an edit doesn't bring them back.
            **({"job_captions": False} if not job_captions else {}),
            # The screen it filled, when not the default: a re-render keeps it.
            **({"sport_screen": sport_screen} if sport_name and sport_screen == "full" else {}),
            # How sure the sport's framing was (tracked, assisted, wide or
            # uncertain, and what that rests on): this render's, never an old one.
            **({"framing": framing_quality} if framing_quality else {}),
        }
    ) if (opts or caption_style or filter_name != "none" or wm_cfg or vertical_live or sport_name or people_kept
          or not job_captions) else ""
    return final_path, render_opts_json


def _wants_second_speaker(config: dict, opts: dict) -> bool:
    """Whether a clip's captions burn the other speaker in a second colour:
    captions on (captions_on) and the option ticked in its caption style."""
    if not captions_on(config, opts):
        return False
    style = opts.get("caption_style") or config["clips"].get("caption_style")
    return bool((style or {}).get("second_speaker"))


def _speaker_turns(
    source: Path, candidate: ClipCandidate, segments: list[Segment], config: dict, opts: dict
) -> list:
    """Where in the clip someone other than the main speaker talks
    (analysis/voice_turns.py). Empty when it can't be told, whatever the
    reason: a clip never fails to render over the colour of its captions.

    Only imported here, so a clip without the option never loads the models.
    A piece of a video sent by another PC to render (remote_render/) can't be
    listened to for who its main speaker is: its turns came with the job."""
    from analysis import voice_turns

    if not voice_turns.in_library(source, Path(config["paths"]["data_dir"])):
        return list(opts.get("speaker_turns") or [])
    try:
        return voice_turns.turns_for(source, candidate, segments, config)
    except cancel.CancelledError:
        raise
    except Exception as e:
        print(f"      (second speaker's caption colour skipped: {e})")
        return []


def _sport_moment(candidate, sport_profile) -> dict | None:
    """Where a basketball clip's play is, seconds into the clip, and its kind
    (from the clip's selection), for its framing to plan around, and how
    tall the game camera shows the players when it isn't as a national
    broadcast does (its scores' `sport_scale`: sports/basketball/reactions.
    people_scale): saved in its render options, so a re-render and a render
    PC have it too. None for other sports and for clips with neither."""
    if sport_profile is None or getattr(sport_profile, "name", "") != "basketball":
        return None
    scores = getattr(candidate, "subscores", None) or {}
    out: dict = {}
    t, kind = scores.get("sport_t"), scores.get("sport_event")
    if isinstance(t, (int, float)) and kind:
        rel = float(t) - float(candidate.start)
        if 0 <= rel <= float(candidate.end) - float(candidate.start) + 1.0:
            out = {"t": round(rel, 2), "kind": str(kind)}
    scale = scores.get("sport_scale")
    if isinstance(scale, (int, float)) and scale != 1.0:
        out["scale"] = float(scale)
    return out or None


def _stop_by(candidate) -> float | None:
    """The latest a clip may run to, seconds from its start, when the next
    shot starts just after its end (its scores' `sport_stop`, from a sport's
    look at its footage: sports/basketball/leadin.py): the render's pad stops
    there. Saved in its render options, so a re-render and a render PC have
    it too. None for every other clip."""
    stop = (getattr(candidate, "subscores", None) or {}).get("sport_stop")
    if not isinstance(stop, (int, float)):
        return None
    rel = math.floor((float(stop) - float(candidate.start)) * 100 + 1e-6) / 100
    return rel if 0 < rel <= float(candidate.end) - float(candidate.start) + 1.0 else None


WORD_GAP = 0.1   # kept before the next word: Whisper puts a word's start a little after its first sound
MIN_PAD = 0.15   # the most WORD_GAP may leave of END_PAD: its own last word's end runs early too (#151)
ONSET_GAP = 0.02  # kept before a next word that starts inside MIN_PAD: none of its sound plays
END_TAIL = 0.2   # kept past a last word whose end the sound can't place: Whisper's early end (#151)
NO_ROOM = 0.1    # less tail than this before the next word leaves no room for the last word: ask the sound


def _word_stop(candidate, segments, quiet=None, dip=None, resume=None) -> float | None:
    """The latest a clip that is not a sport's may run to, seconds from its
    start, when the next transcript word starts inside the render's end pad
    (END_PAD): WORD_GAP before that word, so the clip never ends on the first
    sound of the next sentence, often the next speaker's (#249). The last
    word, whose end Whisper puts early, keeps up to MIN_PAD of tail (#151),
    but never into the next word: one starting inside MIN_PAD stops the clip
    ONSET_GAP before it, and never before the clip's own end. Saved in its render
    options like _stop_by, so a re-render, a render PC and the editor's cut
    agree. None when the next word is further away, or there is none.

    The next word is the first one starting at or after the clip's end and
    ending after it (a word over the end is already cut by the end itself,
    and a word ending right at the end, often the clip's own last word given
    no length at its segment's end, is the clip's); a segment without word
    timings counts by its own start. Silence is not a word: a quiet gap keeps
    the whole pad.

    quiet(t0, t1), when given, is the quietest moment of the audio between
    two times (_quietest): when Whisper squashed the clip's last word onto
    the next one (_squashed_last_word), the clip stops there instead, inside
    the pad and never before its own end. Only when the next word sits right
    on it (at most SQUASHED_NEXT on): one a little further on has a real
    start, and the quietest moment of the pad can fall inside it ("buddy."
    then "You" 0.1 s on: the cut landed in "you").

    dip(t), when given, is where the sound of the clip's last word has
    ended (_end_dip): asked only when the next word leaves less than
    NO_ROOM of tail, because then the transcript leaves no room for the last word
    itself, whose real end is often later than Whisper's ("waterfall!" and
    "Not" both at 227.16, the word running to 227.36: the cut took its end
    off). The clip stops there, never earlier than the word rule and never
    past the pad; when the sound shows no gap it keeps END_TAIL, even if
    that touches the very start of the next word: the speaker finishes.
    Not when the next word has no length (_squashed_word_at): the sound
    there is a run of words Whisper could not time, and any tail plays them.

    resume(t), when given, is where a new sound starts after a gap in the
    pad (_next_sound): the speaker finished and someone, or the next
    sentence, starts inside the pad, often words Whisper left out ("Okay,
    perfect." then "Let me take this one off", missing from the transcript:
    the pad played "let me take th"). Asked for every such clip, whatever
    the transcript says; the clip stops in that gap, never before its own
    end, and never later than the rest of this rule."""
    stop = _transcript_stop(candidate, segments, quiet=quiet, dip=dip)
    if resume is None:
        return stop
    start, end = float(candidate.start), float(candidate.end)
    t = resume(end)
    if t is None:
        return stop
    duration = round(end - start, 2)
    rel = max(duration, math.floor((float(t) - start) * 100 + 1e-6) / 100)
    if rel >= (stop if stop is not None else round(duration + END_PAD, 2)):
        return stop
    return rel


def _transcript_stop(candidate, segments, quiet=None, dip=None) -> float | None:
    """_word_stop without its resume step."""
    start, end = float(candidate.start), float(candidate.end)
    nxt = None
    for seg in segments or ():
        if nxt is not None and float(seg.start) >= nxt:
            break
        if float(seg.end) < end - 0.005:
            continue
        words = getattr(seg, "words", None)
        if words:
            starts = (float(w["start"]) for w in words
                      if isinstance(w, dict) and isinstance(w.get("start"), (int, float))
                      and not (isinstance(w.get("end"), (int, float))
                               and float(w["end"]) <= end + 0.005))
        else:
            starts = (float(seg.start),) if float(seg.end) > end + 0.005 else ()
        for t in starts:
            if t >= end - 0.005:
                nxt = t if nxt is None else min(nxt, t)
                break
    if nxt is None:
        return None
    duration = end - start
    cap = math.floor((nxt - WORD_GAP - start) * 100 + 1e-6) / 100
    if cap >= duration + END_PAD:
        return None
    if quiet is not None and nxt - end <= SQUASHED_NEXT and _squashed_last_word(segments, end):
        # Whisper gave the clip's last word next to no length and put the
        # next word right on it ("roof." 251.12-251.14, "Okay" 251.16):
        # neither time is the real one, and a cut at the end stopped on the
        # first sound of "roof" (#249). The quietest moment of the pad is
        # where that word has ended and the next has not begun.
        t = quiet(end, end + END_PAD)
        if t is not None:
            rel = math.floor((float(t) - start) * 100 + 1e-6) / 100
            return max(round(duration, 2), min(rel, round(duration + END_PAD, 2)))
    onset = math.floor((nxt - ONSET_GAP - start) * 100 + 1e-6) / 100
    stop = max(cap, min(round(duration + MIN_PAD, 2), onset), round(duration, 2))
    if dip is not None and stop < round(duration + NO_ROOM, 2) and not _squashed_word_at(segments, nxt):
        t = dip(end)
        if t is None:
            return round(duration + END_TAIL, 2)
        rel = math.floor((float(t) - start) * 100 + 1e-6) / 100
        return max(stop, min(rel, round(duration + END_PAD, 2)))
    return stop


def _squashed_word_at(segments, t: float) -> bool:
    """The transcript word starting at `t` has no length: Whisper squashed a
    run of words there ("I", "don't", "like" all at 307.83), so neither its
    times nor the clip's last word's say where the sound is."""
    for seg in segments or ():
        for w in getattr(seg, "words", None) or ():
            if isinstance(w, dict) and isinstance(w.get("start"), (int, float)) \
                    and abs(float(w["start"]) - t) <= 0.005:
                e = w.get("end")
                return isinstance(e, (int, float)) and float(e) - float(w["start"]) < 0.005
    return False


SQUASHED_WORD = 0.1  # a last word Whisper gives less than this long was squashed onto the next one
SQUASHED_NEXT = 0.05  # ...and the next word put no further on than this: right on it


def _squashed_last_word(segments, end: float) -> bool:
    """The transcript word ending at `end` (the clip's last) is shorter than
    SQUASHED_WORD: Whisper's times there are not the word's real ones."""
    for seg in segments or ():
        if abs(float(seg.end) - end) > 0.005:
            continue
        for w in reversed(getattr(seg, "words", None) or ()):
            if not isinstance(w, dict):
                continue
            s, e = w.get("start"), w.get("end")
            if isinstance(s, (int, float)) and isinstance(e, (int, float)) and abs(float(e) - end) <= 0.005:
                return float(e) - float(s) < SQUASHED_WORD
    return False


QUIET_FRAME = 0.02  # seconds of audio _quietest weighs at a time
PCM_RATE = 16000


def _read_pcm(path, t0: float, t1: float):
    """A video's audio from t0 to t1 as 16-bit mono samples at PCM_RATE (an
    array.array). None when FFmpeg can't read it."""
    import array
    import subprocess

    from core.binaries import ffmpeg

    try:
        r = subprocess.run(
            [ffmpeg(), "-hide_banner", "-v", "error", "-ss", f"{max(0.0, t0):.3f}",
             "-t", f"{max(0.0, t1 - t0):.3f}", "-i", str(path), "-vn", "-ac", "1",
             "-ar", str(PCM_RATE), "-f", "s16le", "-"],
            capture_output=True, timeout=30,
        )
        samples = array.array("h")
        samples.frombytes(r.stdout[: len(r.stdout) // 2 * 2])
    except Exception:
        return None
    return samples


def _energies(samples) -> list[int]:
    n = int(PCM_RATE * QUIET_FRAME)
    return [sum(x * x for x in samples[i:i + n]) for i in range(0, len(samples) - n + 1, n)]


def _frame_energies(path, t0: float, t1: float) -> list[int] | None:
    """The energy of each QUIET_FRAME of a video's audio from t0 to t1 (mono,
    16 kHz). None when FFmpeg can't read it."""
    samples = _read_pcm(path, t0, t1)
    return None if samples is None else _energies(samples)


def _quietest(path, t0: float, t1: float) -> float | None:
    """The start, in the video's seconds, of the quietest QUIET_FRAME of its
    audio between t0 and t1 (the earliest of equals). None when FFmpeg can't
    read it."""
    frames = _frame_energies(path, t0, t1)
    if not frames:
        return None
    best = min(range(len(frames)), key=lambda i: (frames[i], i))
    return max(0.0, t0) + best * QUIET_FRAME


DIP_LOOK = 0.3     # seconds before a transcript end that show how loud its last word is
DIP_WINDOW = 0.3   # seconds after it searched for the end of that word's sound: Whisper's early end and a little more
DIP_DB = 6.0       # a fall this far below the loudest sound before it is a gap
NEW_SOUND_DB = 10.0  # a sound this much louder than the last word is the next one starting
GAP_FRAMES = 2     # for _next_sound, a gap lasts this many QUIET_FRAMEs: a shorter dip is part of the sound
RISE_DB = 4.0      # after a gap, GAP_FRAMES this close to the last word's loudest are a new sound starting...
RISE_ABOVE = 5.0   # ...when also this much louder than the gap: not the room's noise going up and down
PITCH_TOL = 0.1    # two voiced frames this close in pitch (or an octave apart) are one voice going on


def _levels(samples) -> list[float]:
    import math

    return [10 * math.log10(e + 1.0) for e in _energies(samples)]


def _pitch(samples, i: int) -> float | None:
    """The pitch, in Hz, of the voice in the 40 ms of samples from index i
    (autocorrelation at half the rate, 70-500 Hz). None when unvoiced."""
    rate = PCM_RATE // 2
    x = [(samples[j] + samples[j + 1]) / 2 for j in range(i, min(i + 640, len(samples) - 1), 2)]
    if len(x) < 200:
        return None
    m = sum(x) / len(x)
    x = [v - m for v in x]
    e0 = sum(v * v for v in x)
    if e0 <= 0:
        return None
    best, lag = 0.0, 0
    for d in range(rate // 500, rate // 70 + 1):
        c = sum(x[j] * x[j + d] for j in range(len(x) - d))
        if c > best:
            best, lag = c, d
    return rate / lag if lag and best / e0 > 0.45 else None


def _same_voice(a: float, b: float) -> bool:
    return any(abs(a * f / b - 1.0) <= PITCH_TOL for f in (0.5, 1.0, 2.0))


def _voiced_through(samples, k: int, frames: int) -> bool:
    """The voice runs at one pitch from the QUIET_FRAME before k through the
    one after `frames` frames from k: a dip there is the sound going softer
    for a moment, not a gap."""
    if k == 0:
        return False
    n = int(PCM_RATE * QUIET_FRAME)
    first = _pitch(samples, (k - 1) * n)
    if first is None:
        return False
    for i in range(k, k + frames + 1):
        p = _pitch(samples, i * n)
        if p is None or not _same_voice(p, first):
            return False
    return True


def _gap_at(samples, level: list[float], k: int, loud: float) -> bool:
    """GAP_FRAMES frames from k are all DIP_DB under `loud`, and the voice
    does not run through them (_voiced_through)."""
    run = level[k:k + GAP_FRAMES]
    if len(run) < GAP_FRAMES or max(run) > loud - DIP_DB or k == 0:
        return False
    return not _voiced_through(samples, k, GAP_FRAMES)


def _end_dip(path, end: float) -> float | None:
    """Where, in the video's seconds, the sound of the word ending at `end`
    in the transcript really ends (Whisper puts word ends early, #151): the
    first gap within DIP_WINDOW after it, a frame at least DIP_DB quieter
    than the loudest one before it, at its quietest. `end` itself when the
    QUIET_FRAME at it or the next is already DIP_DB under the word (it has
    ended there), and when a sound NEW_SOUND_DB louder than the word comes
    after it: that is the next word, often another voice ("sexy..." then a
    shouted "Look!"). None when there is no such gap, or no audio."""
    import math

    look = min(DIP_LOOK, max(0.0, end))
    frames = _frame_energies(path, end - look, end + DIP_WINDOW)
    if not frames:
        return None
    level = [10 * math.log10(e + 1.0) for e in frames]
    k0 = int(round(look / QUIET_FRAME))
    before, after = level[:k0], level[k0:]
    if not after:
        return None
    if before and (min(after[:2]) <= max(before) - DIP_DB
                   or max(after) > max(before) + NEW_SOUND_DB):
        return end
    loudest = None
    for k, x in enumerate(after):
        loudest = x if loudest is None else max(loudest, x)
        if x <= loudest - DIP_DB:
            while k + 1 < len(after) and after[k + 1] < after[k]:
                k += 1
            return end + k * QUIET_FRAME
    return None


def _next_sound(path, end: float) -> float | None:
    """Where a clip ending at `end` should stop because a new sound starts
    inside its pad (END_PAD): a gap (GAP_FRAMES at least DIP_DB under the
    last word's loudest) that starts by `end` or after it, then GAP_FRAMES
    back within RISE_DB of that loudest and RISE_ABOVE over the gap, all
    before `end` + END_PAD. The quietest frame from the gap to that rise
    (the earliest of equals), in the video's seconds: a short dip at the
    word's end can come before the real pause ("way," then "but" 0.12 s
    on: the first dip sat on Whisper's end of "way"), never before `end`.
    None when the pad holds no such gap and rise (the speaker goes quiet,
    or the sound never stops), or no audio."""
    look = min(DIP_LOOK, max(0.0, end))
    samples = _read_pcm(path, end - look, end + END_PAD)
    if not samples:
        return None
    level = _levels(samples)
    k0 = int(round(look / QUIET_FRAME))
    if k0 == 0 or len(level) <= k0:
        return None
    loudest = max(level[:k0 - 1]) if k0 > 1 else level[0]
    for k in range(k0 - 1, len(level)):
        if _gap_at(samples, level, k, loudest):
            j = k + GAP_FRAMES - 1
            while j + 1 < len(level) and level[j + 1] <= loudest - DIP_DB:
                j += 1
            floor = min(level[k:j + 1])
            for r in range(j + 1, len(level) - GAP_FRAMES + 1):
                rise = level[r:r + GAP_FRAMES]
                if min(rise) >= loudest - RISE_DB and max(rise) >= floor + RISE_ABOVE:
                    best = min(range(max(k, k0), r), key=lambda i: (level[i], i), default=k0)
                    return max(end, end - look + best * QUIET_FRAME)
            return None
        loudest = max(loudest, level[k])
    return None


def _shift_sport_moment(moment: dict | None, old_start: float, new_start: float, length: float) -> dict | None:
    """A clip's sport_moment (_sport_moment) after an edit moved its start:
    still the same second of the video, now timed from the new start. None
    when there was none, or when the edit left the play outside the clip."""
    if not isinstance(moment, dict):
        return None
    camera = {"scale": moment["scale"]} if isinstance(moment.get("scale"), (int, float)) else {}
    if not isinstance(moment.get("t"), (int, float)):
        return camera or None
    rel = float(moment["t"]) + float(old_start) - float(new_start)
    if not 0 <= rel <= float(length) + 1.0:
        return camera or None
    return {**moment, "t": round(rel, 2)}


def _refine_windows(sport_profile, candidates: list, video, segments, config: dict) -> list:
    """A sport's last word on its clips' windows, right after they're chosen
    and before anything is built on them: titles, captions, plugins, the
    database (basketball moves a start off a TV cutaway onto the court,
    sports/basketball/leadin.py). Sports without it, and every other job,
    never get here. A failure keeps the windows as they were found."""
    refine = getattr(sport_profile, "refine_windows", None)
    if refine is None or not candidates:
        return candidates
    found = [(c.start, c.end) for c in candidates]
    try:
        out = refine(candidates, video.path, segments, config)
        return out if isinstance(out, list) else candidates
    except cancel.CancelledError:
        raise
    except Exception as e:
        for c, (start, end) in zip(candidates, found):
            c.start, c.end = start, end      # it edits in place: undo a half-done pass
        print(f"      (clip starts kept as found: {e})")
        return candidates


def _sport_framing(clip_path: Path, config: dict, sport_name: str, hints: dict | None = None) -> dict | None:
    """The sport's own framing for a clip (sports/), or None to use the face
    tracker as always: a sport without framing, or a failure, never stops a
    clip from rendering. `hints`: the clip's render_opts["sport_moment"]."""
    try:
        import sports

        return sports.framing(sport_name, clip_path, config, hints)
    except cancel.CancelledError:
        raise
    except Exception as e:
        print(f"      ({sport_name} framing failed: {e}; framing it the usual way)")
        return None


def _register_clip(
    db: StateDB,
    video_id: str,
    candidate: ClipCandidate,
    final_path: Path,
    meta: ClipMetadata,
    render_opts_json: str,
    config: dict | None = None,
) -> RenderedClip | None:
    """DB write for one rendered clip. Main thread only (sqlite connections
    are not shareable across threads).

    The branded end card is appended HERE rather than in _render_files,
    because this is the one place every finished video passes through. The
    longform Highlights and Edited Stream modes build their output with
    longform.assemble and never call _render_files at all, so hooking the
    renderer silently left two of the four longform profiles with no end card.
    Hooking the funnel means a mode added later cannot miss it either.
    """
    clip_id = db.add_clip(
        video_id,
        candidate.start,
        candidate.end,
        candidate.score,
        candidate.hook,
        path=str(final_path),
        status="queued",  # awaiting a daily schedule slot
        title=meta.title,
        description=meta.description,
        hashtags=json.dumps(meta.hashtags),
        scores=json.dumps(candidate.subscores or {}),
        render_opts=render_opts_json,
    )
    if clip_id is None:
        # Same window already in the DB (re-run): point the existing row at
        # the fresh render and updated scores.
        row = db.conn.execute(
            "SELECT id FROM clips WHERE video_id = ? AND start_s = ? AND end_s = ?",
            (video_id, round(candidate.start, 2), round(candidate.end, 2)),
        ).fetchone()
        if row and _keeps_project_export(db, row["id"]):
            # Its file is an editor export (K2, E5): the row keeps it. The
            # fresh render stays on disk for this run (a story reel may join
            # it) and Storage frees it with the other unused clip files.
            print(f"      Kept the editor's export of the clip at {candidate.start:.0f}s-{candidate.end:.0f}s")
            return None
        if row:
            fresh = {"path": str(final_path), "scores": json.dumps(candidate.subscores or {})}
            rendered = json.loads(render_opts_json) if render_opts_json else {}
            existing = db.get_clip(row["id"])
            kept = json.loads(existing["render_opts"]) if existing and existing["render_opts"] else {}
            if isinstance(kept, dict) and _drop_post_style(kept) is not kept:
                # Saved with the removed Highlights post style: this file was
                # made without it, and the row loses it too.
                kept = _drop_post_style(kept)
                fresh["render_opts"] = json.dumps(kept)
            # A Marketplace plugin's rating (plugins/steps.py), now or on the
            # run before: the score posting orders by follows it, or goes
            # back to the unrated one. The title and metadata stay.
            try:
                old = json.loads(existing["scores"]) if existing and existing["scores"] else {}
            except ValueError:
                old = {}
            if (candidate.subscores or {}).get("plugin_ratings") or (isinstance(old, dict)
                                                                     and old.get("plugin_ratings")):
                fresh["score"] = candidate.score
            old_edits = old.get("plugin_edits") if isinstance(old, dict) else None
            if old_edits or (candidate.subscores or {}).get("plugin_edits"):
                # Edits plugins suggested (plugins/steps.py): the creator's
                # decisions carry over to the same suggestions and a used one
                # stays, marked remade when the file this points at was made
                # without the row's saved edit (plugins/edit_marks.py).
                from plugins import edit_marks

                scores = dict(candidate.subscores or {})
                scores["plugin_edits"] = edit_marks.carry(old_edits, scores.get("plugin_edits"), kept, rendered)
                if not scores["plugin_edits"]:
                    del scores["plugin_edits"]
                fresh["scores"] = json.dumps(scores)
            if rendered.get("speaker_turns") != kept.get("speaker_turns"):
                # The other speaker's turns: the row's must be the ones this
                # file was burned with, or the editor colours its preview by
                # a render that is gone.
                kept = {k: v for k, v in kept.items() if k != "speaker_turns"}
                if rendered.get("speaker_turns"):
                    kept["speaker_turns"] = rendered["speaker_turns"]
                fresh["render_opts"] = json.dumps(kept)
            from core import modes

            # How this file is framed: the row's must be the same, or the
            # editor opens the clip in a layout its file no longer has (a
            # plain clip made again with Two people, or the other way). A
            # match keeps what the creator saved on the clip, as its look.
            for key in ("two_people", "captions_placed") if modes.sport(config or {}) else _FRAMED_BY:
                if rendered.get(key) != kept.get(key) or (key in rendered) != (key in kept):
                    kept = {k: v for k, v in kept.items() if k != key}
                    if key in rendered:
                        kept[key] = rendered[key]
                    fresh["render_opts"] = json.dumps(kept)
            for key in ("captions", "caption_style"):
                # The caption look this file was burned with: the row must
                # carry it, or the editor opens the clip in the old style.
                if rendered.get(key) != kept.get(key):
                    kept = {k: v for k, v in kept.items() if k != key}
                    if key in rendered:
                        kept[key] = rendered[key]
                    fresh["render_opts"] = json.dumps(kept)
            for key in ("sport_moment", "framing"):
                # A basketball clip's play and how sure its framing was: this
                # file's, so a re-render plans around the same play.
                if rendered.get(key) != kept.get(key):
                    kept = {k: v for k, v in kept.items() if k != key}
                    if rendered.get(key):
                        kept[key] = rendered[key]
                    fresh["render_opts"] = json.dumps(kept)
            db.set_clip(row["id"], **fresh)
        print(f"      Re-rendered (kept existing metadata): {final_path.name}")
        return None

    print(f"      -> {final_path}  ({meta.title})")
    return RenderedClip(source_video_id=video_id, candidate=candidate, path=final_path)
