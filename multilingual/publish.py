"""Turn one finished clip into subtitle tracks for several languages.

Input is what the clip already has — its caption lines and, optionally, the
video file to copy alongside them. Output is new files only:

    my-clip.mp4          (copied when asked)
    my-clip.es.srt       my-clip.es.vtt
    my-clip.fr.srt       my-clip.fr.vtt

That naming is what YouTube expects for per-language caption uploads, so a
creator picks the files up and the platform shows each viewer their own
language. Nothing about the clip itself changes.
"""

import os
import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from llm.providers.base import LLMError
from multilingual.languages import english_name, is_supported
from multilingual.metadata import translate_metadata, write_post_file
from multilingual.subtitles import write_srt, write_vtt
from multilingual.translate import ai_is_out, translate_lines


def translate_only(
    lines: list[dict],
    languages: list[str],
    llm,
    terms: list[str] | None = None,
    source_language: str = "en",
    post: dict | None = None,
    on_progress=None,
    keep: set[str] | None = None,
    failed: list[LLMError] | None = None,
) -> dict[str, dict]:
    """Translate captions (and post text) without writing a single file.

    This is the half of publishing a creator can review: burning captions
    into a video and dubbing it are slow and permanent, so the text gets
    read and corrected first. Returns {code: {"lines": [...], "post": {...}}}.

    `keep` lists languages a human has already corrected — those are left
    alone, because re-running the model over approved text would silently
    throw the corrections away.

    `failed` is filled with why the AI could not translate (it could not be
    reached, or refused): what it didn't translate is not in the result. Once
    the AI is out of reach no other language is tried, in this call or a later
    one given the same list. Without a list, the reason is raised."""
    out: dict[str, dict] = {}
    todo = [
        c for c in languages
        if c != source_language and is_supported(c) and c not in (keep or set())
    ]
    ai_failed = failed if failed is not None else []
    for done, code in enumerate(todo):
        if ai_is_out(ai_failed):
            break
        try:
            if on_progress:
                on_progress(f"Translating to {english_name(code)}", done, len(todo))
            entry: dict = {"lines": translate_lines(lines, code, llm, terms=terms)}
            out[code] = entry
            if post is not None:
                entry["post"] = translate_metadata(
                    post.get("title", ""), post.get("description", ""),
                    post.get("hashtags", []), code, llm, terms=terms,
                )
        except LLMError as e:
            if failed is None:
                raise
            failed.append(e)
            print(f"      ({english_name(code)} not translated: {e})")
        except Exception as e:  # one language failing must not stop the rest
            print(f"      ({english_name(code)} failed: {e})")
    if on_progress:
        on_progress("Done", len(todo), len(todo))
    return out


def _can_dub(data_dir, code: str) -> bool:
    """Whether any voice could have dubbed this language (voice/)."""
    from voice import can_dub

    return can_dub(data_dir, code)


def publish(
    lines: list[dict],
    languages: list[str],
    out_dir: Path,
    stem: str,
    llm,
    terms: list[str] | None = None,
    clip_path: Path | None = None,
    source_language: str = "en",
    on_progress=None,
    burn: bool = False,
    dub: bool = False,          # also speak the translation over the clip
    voices_dir: Path | None = None,
    voice_choice: dict | None = None,  # {language: voice id}
    post: dict | None = None,   # {"title", "description", "hashtags"} to translate
    want_subtitles: bool = False,  # .srt/.vtt files beside the video
    want_post: bool = False,       # .txt with the post text
    clip_row=None,
    config: dict | None = None,
    data_dir: Path | None = None,
    pre_translated: dict[str, dict] | None = None,
    style: dict | None = None,
    problems: list[str] | None = None,  # filled with why a picked voice could not dub
    failed: list[LLMError] | None = None,  # filled with why the AI could not translate (translate_only)
) -> list[str]:
    """Write subtitle files for each language. Returns the paths written.

    `pre_translated` is text the creator has already seen (and possibly
    corrected) in the review step: {code: {"lines": [...], "post": {...}}}.
    Anything supplied there is used verbatim and the model is not called
    again — so an approved correction survives, and re-exporting is fast.

    With burn=True each language also gets its own video with the captions
    painted in, for platforms that don't read subtitle files (TikTok,
    Reels, Shorts).

    A language that fails is skipped with a message — the others still get
    written, so one bad translation never costs the whole batch. The missing
    text is translated first: when the AI could do none of it, nothing is
    written at all."""
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[str] = []

    # ---- progress accounting ------------------------------------------
    # Steps are WEIGHTED by how long they actually take, so the bar moves at
    # a roughly even rate instead of stalling on the slow ones. A dub
    # synthesizes speech sentence by sentence and is far slower than painting
    # subtitles on; the caption-free base is a full re-render.
    targets = [c for c in languages if c != source_language and is_supported(c)]
    units = 3 if (burn or dub) and clip_row is not None else 0
    for _c in targets:
        if not ((pre_translated or {}).get(_c) or {}).get("lines"):
            units += 2
        units += (1 if burn else 0) + (3 if dub else 0)
    units = max(units, 1)
    spent = 0
    tally = threading.Lock()  # phase 2 reports from several language threads

    def step(label: str, weight: int = 0) -> None:
        """Report what is happening now; `weight` credits the step just done."""
        nonlocal spent
        with tally:
            spent += weight
            done = min(spent, units)
        if on_progress:
            on_progress(label, done, units)

    # ---- phase 1: text, one language at a time -------------------------
    # The model is a single GPU-bound resource; asking it for several
    # languages at once queues them anyway and just costs VRAM. On an export
    # this phase is usually free, because the text was translated during the
    # review step and comes in through pre_translated.
    ai_failed = failed if failed is not None else []
    ready_text: dict[str, list[dict]] = {}
    ready_post: dict[str, dict] = {}
    for code in targets:
        ready = (pre_translated or {}).get(code) or {}
        try:
            if ready.get("lines"):
                ready_text[code] = ready["lines"]
            elif ai_is_out(ai_failed):
                continue
            else:
                step(f"Translating to {english_name(code)}")
                ready_text[code] = translate_lines(lines, code, llm, terms=terms)
                step(f"Translated {english_name(code)}", 2)
            if want_post and post is not None:
                if ready.get("post"):
                    ready_post[code] = ready["post"]
                elif not ai_is_out(ai_failed):
                    ready_post[code] = translate_metadata(
                        post.get("title", ""), post.get("description", ""),
                        post.get("hashtags", []), code, llm, terms=terms,
                    )
        except LLMError as e:
            if failed is None:
                raise
            failed.append(e)
            print(f"      ({english_name(code)} not translated: {e})")
        except Exception as e:  # one language failing must not stop the rest
            print(f"      ({english_name(code)} failed: {e})")
    if targets and not ready_text and ai_failed:
        return written

    # One caption-free re-render serves every language's burn, and is also
    # the video the dub is laid over.
    base = None
    caption_style = None
    usual = []          # where a Two people clip's captions are at their usual place
    if (burn or dub) and clip_row is not None and config is not None and data_dir is not None:
        import json as _json

        from multilingual import burn as burner

        opts = _json.loads(clip_row["render_opts"]) if clip_row["render_opts"] else {}
        # Subtitles get their own look when one was chosen in the editor;
        # otherwise they inherit the clip's caption style.
        caption_style = style or opts.get("caption_style")
        from video import caption_presets, two_people

        if caption_presets.placed_by_app({**opts, "caption_style": caption_style}):
            usual = two_people.usual_spans(opts.get("two_people"))
        try:
            if opts.get("captions") is False and clip_path is not None and clip_path.exists():
                # The clip has no captions burned into it, so it IS the clean
                # base — skipping the re-render saves the single most
                # expensive step (about a minute on a 30s clip).
                print("      Clip has no burned-in captions — using it directly.")
                step("Preparing the video")
                base = clip_path
                step("Prepared the video", 3)
            else:
                print("      Rendering a caption-free base for burned languages…")
                step("Preparing the video")
                base = burner.clean_base(clip_row, config, data_dir, out_dir / ".ml_work")
                step("Prepared the video", 3)
        except Exception as e:
            print(f"      (could not build the caption-free base: {e})")
        if base is None and clip_path is not None and clip_path.exists():
            # No source on disk: burn onto the clip as it is. It may already
            # carry its original captions, so say so rather than surprise them.
            print("      (source video is gone — burning over the existing clip)")
            base = clip_path

    if clip_path is not None and clip_path.exists():
        dest = out_dir / f"{stem}{clip_path.suffix}"
        if dest.resolve() != clip_path.resolve():
            shutil.copy2(clip_path, dest)
        written.append(str(dest))

    # The original language ships as a track too — a viewer whose player
    # is set to it should get captions, not nothing.
    if source_language and is_supported(source_language):
        if want_subtitles:
            written.append(str(write_srt(lines, out_dir / f"{stem}.{source_language}.srt")))
            written.append(str(write_vtt(lines, out_dir / f"{stem}.{source_language}.vtt")))
        if want_post and post is not None:
            written.append(str(write_post_file(post, out_dir / f"{stem}.{source_language}.txt")))

    for code in targets:
        if code not in ready_text:
            continue
        try:
            if want_subtitles:
                written.append(str(write_srt(ready_text[code], out_dir / f"{stem}.{code}.srt")))
                written.append(str(write_vtt(ready_text[code], out_dir / f"{stem}.{code}.vtt")))
                print(f"      Subtitles written: {english_name(code)}")
            if code in ready_post:
                written.append(str(write_post_file(ready_post[code], out_dir / f"{stem}.{code}.txt")))
        except Exception as e:  # one language failing must not stop the rest
            print(f"      ({english_name(code)} failed: {e})")

    # ---- phase 2: video and audio, languages overlapped ----------------
    # Burning is GPU work (NVENC) and dubbing is CPU work (Piper), so one
    # language's burn runs happily while another is synthesizing speech.
    # Two at a time: dubbing already spreads itself across cores internally,
    # and more than this just makes them fight for the same ones.
    def media(code: str) -> None:
        translated = ready_text.get(code)
        if translated is None:
            return
        try:
            burned = None
            if burn and base is not None:
                from multilingual import burn as burner

                step(f"Adding {english_name(code)} subtitles to the video")
                burned = burner.burn(
                    base, translated, code, out_dir / f"{stem}.{code}.mp4",
                    caption_style, config or {}, **({"usual": usual} if usual else {}),
                )
                step(f"Subtitled {english_name(code)}", 1)
                if burned is not None:
                    written.append(str(burned))
                    print(f"      Video written: {english_name(code)}")
            if dub and base is not None and voices_dir is not None:
                from multilingual import dub as dubber

                # Dub over the burned version when there is one, so the
                # viewer gets translated captions AND translated speech.
                source = burned or base
                if burn and burned is None:
                    # Subtitles were asked for but the burn failed — say so,
                    # rather than shipping a dub that silently has no text.
                    print(f"      ({english_name(code)}: subtitles failed, dubbing without them)")
                step(f"Dubbing {english_name(code)}")
                spoken = dubber.dub(
                    translated, code, source,
                    out_dir / f"{stem}.{code}.dubbed.mp4",
                    voices_dir, out_dir / ".ml_work",
                    voice_id=(voice_choice or {}).get(code),
                    workers=dub_workers,
                    # Where the person's voice choices are kept: the voice
                    # layer (voice/) says who speaks. A chosen Piper voice
                    # is Piper exactly as before.
                    data_dir=data_dir,
                    problems=problems,
                )
                step(f"Dubbed {english_name(code)}", 3)
                if spoken is not None:
                    written.append(str(spoken))
                    print(f"      Dubbed audio written: {english_name(code)}")
                elif not _can_dub(data_dir, code):
                    print(f"      ({english_name(code)} has no voice available — subtitles only)")
        except Exception as e:  # one language failing must not stop the rest
            print(f"      ({english_name(code)} failed: {e})")

    media_langs = [c for c in targets if c in ready_text]
    lanes = 2 if len(media_langs) > 1 and (burn or dub) else 1
    dub_workers = max(1, ((os.cpu_count() or 4) // 2) // lanes)
    if lanes == 1:
        for code in media_langs:
            media(code)
    else:
        with ThreadPoolExecutor(max_workers=lanes) as pool:
            list(pool.map(media, media_langs))
    if on_progress:
        on_progress("Done", units, units)

    # The caption-free base was scratch, not an output.
    work = out_dir / ".ml_work"
    if base is not None and work in base.parents:
        shutil.rmtree(work, ignore_errors=True)
    return written
