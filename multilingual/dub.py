"""AI dubbing: speak the translated captions over the clip.

Local and free, like everything else here — Piper runs on the CPU, its
voices are ~60 MB each, and nothing is downloaded until a language is
actually dubbed. Piper is an OPTIONAL dependency: without it the rest of
multilingual publishing works exactly the same and the UI simply doesn't
offer dubbing.

Timing is the hard part of dubbing, not the voice. Translated speech runs
longer than English, so each utterance is synthesized, measured, and (only
when it misses its slot) re-synthesized at an adjusted speaking rate —
Piper stretches phonemes properly, which sounds better than speeding up
audio after the fact. Anything that still doesn't fit keeps its natural
pace rather than turning into chipmunk speech; a slight overlap into a
pause is less jarring.

The original audio stays underneath at low volume so music and room tone
survive. That also means the creator's own voice is faintly audible —
removing it properly needs a source-separation model, which is a heavier
dependency than this stage is worth.
"""

import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from core.binaries import ffmpeg, ffprobe
from core.paths import discard
from video.encoding import final_movflags

# Default voice per language; creators pick a different one in the UI.
# Languages absent from Piper's catalogue simply aren't in here.
VOICES: dict[str, str] = {
    "en": "en_US-lessac-medium",
    "es": "es_ES-davefx-medium",
    "pt": "pt_BR-cadu-medium",
    "fr": "fr_FR-siwis-medium",
    "de": "de_DE-thorsten-medium",
    "hi": "hi_IN-pratham-medium",
    "id": "id_ID-news_tts-medium",
    "ru": "ru_RU-denis-medium",
    "ar": "ar_JO-kareem-medium",
    "zh": "zh_CN-huayan-medium",
    "vi": "vi_VN-vais1000-medium",
    "tr": "tr_TR-dfki-medium",
    "ur": "ur_PK-aegis_female-medium",
    "bn": "bn_BD-google-medium",
    "it": "it_IT-paola-medium",
    "hu": "hu_HU-anna-medium",
}
# Filipino, Thai and Korean have no Piper voice: subtitles only, which the
# UI states rather than skipping them silently.

RATE_MIN, RATE_MAX = 0.72, 1.45   # speaking-rate range that still sounds human
DUCK = 0.12                        # original audio kept this loud underneath


def available() -> bool:
    """True when Piper can be imported.

    Piper IS bundled as of 1.1.3, so this is normally true in an installed
    copy. It stays a check rather than an assumption because a source checkout
    without the optional dependency should still run everything else, with
    dubbing reported unavailable rather than failing — server.api gates every
    dubbing route on this.

    Bundling it required dropping the two `sys.executable -m piper` calls that
    used to live below. In a frozen build sys.executable is api.exe, not
    python.exe, and a PyInstaller executable cannot run `-m module`: they
    worked in a checkout and would have failed silently in the shipped app,
    which is the same trap that hid the missing FFmpeg path from yt-dlp.
    Everything now goes through Piper's Python API in-process.
    """
    try:
        import piper  # noqa: F401

        return True
    except Exception:
        return False


def supported(language: str) -> bool:
    return language in VOICES


def ensure_voice(language: str, voices_dir: Path, voice_id: str | None = None) -> str | None:
    """Download the chosen voice (or this language's default) if needed."""
    from multilingual.voices import resolve

    name, _speaker = resolve(voice_id, language)
    if not name:
        return None
    voices_dir.mkdir(parents=True, exist_ok=True)

    # Ask the directory what it holds; never build a path out of `name`.
    # resolve() has already checked its shape and does block traversal, but a
    # regex is a promise a scanner cannot verify, and `voices_dir /
    # f"{name}.onnx"` is still a path expression assembled from an API
    # parameter however well guarded it is. Matching against a listing asks
    # the same question in a form that cannot leave the folder even if the
    # shape check is one day loosened — which is the guarantee
    # _installed_name() was written to give, and this was going around it.
    installed = _installed_name(voices_dir, name)
    if installed:
        return installed

    print(f"      Downloading the {language} voice ({name})…")
    try:
        from piper.download_voices import download_voice

        download_voice(name, voices_dir)
    except Exception as e:
        print(f"      (voice download failed: {e})")
        return None

    installed = _installed_name(voices_dir, name)
    if not installed:
        print("      (voice download produced no model file)")
        return None
    return installed


def _installed_name(voices_dir: Path, name: str) -> str | None:
    """The voice's name as the FILESYSTEM spells it, not as the caller did.

    The returned string is identical to `name`, so piper is invoked exactly
    as before. What changes is where the string comes from: a directory
    listing rather than an API parameter. That makes the guarantee structural
    instead of a promise — the value can only be the name of a model file
    that really sits in this folder, so it cannot be a path leading somewhere
    else, and it cannot start with "-" and become a piper flag.

    resolve() already validates the shape, and this is the second half of the
    same job: shape checks say what a value looks like, this says the file
    exists. It is also the part a scanner can follow, since taint stops at
    the filesystem.
    """
    for model in voices_dir.glob("*.onnx"):
        if model.stem == name:
            return model.stem
    return None


def _duration(path: Path) -> float:
    r = subprocess.run(
        [ffprobe(), "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


# One loaded voice per model file. Loading builds an ONNX session and reads
# the model off disk, and the old process-per-utterance approach paid that on
# every line of a clip.
_voices: dict[str, object] = {}
# Synthesis is serialised on purpose. It is called from a ThreadPoolExecutor
# (see the lanes below), and espeak-ng phonemization keeps process-global
# state, so two lanes phonemizing at once can corrupt each other's output.
# Same reasoning as the YOLO inference lock in video/tracker.py: the GPU work
# was never the parallel part worth having, and a wrong result is worse than
# a slower one.
_speak_lock = threading.Lock()


def _load_voice(model: Path):
    """The PiperVoice for this model, loaded once and kept.

    espeak_data_dir is left at its default, which Piper derives from its own
    package directory — that resolves correctly both in a checkout and inside
    the frozen bundle, where the data ships alongside the module. The one
    exception is a folder path with non-English letters, which espeak-ng
    cannot open: voice/espeak_data.py then hands over an English-path copy.
    """
    key = str(model)
    voice = _voices.get(key)
    if voice is None:
        from piper import PiperVoice

        from voice import espeak_data

        data = espeak_data.piper_dir()
        voice = PiperVoice.load(model) if data is None else PiperVoice.load(model, espeak_data_dir=data)
        _voices[key] = voice
    return voice


def _speak(text: str, voice: str, voices_dir: Path, out: Path, rate: float = 1.0,
           speaker: int | None = None) -> bool:
    """Synthesize one utterance to `out` as a wav.

    In-process rather than `python -m piper`: sys.executable is api.exe in a
    frozen build and cannot run `-m module`, so shelling out worked in a
    checkout and would have failed silently in the shipped app.
    """
    import wave

    from piper import SynthesisConfig

    # Same laundering ensure_voice() does: the stem comes back from a directory
    # listing, so the path cannot point outside this folder. Every caller today
    # already passes a name ensure_voice() returned, which is why no scanner
    # flags the line — the safety lives one function away and would vanish
    # quietly the first time _speak() is called from anywhere else. It costs a
    # glob to make it a property of this function instead.
    installed = _installed_name(voices_dir, voice)
    if installed is None:
        print(f"      (voice model missing: {voice}.onnx)")
        return False
    model = voices_dir / f"{installed}.onnx"

    config = SynthesisConfig(length_scale=float(rate))
    if speaker is not None:
        config.speaker_id = int(speaker)

    with _speak_lock:
        try:
            piper_voice = _load_voice(model)
            with wave.open(str(out), "wb") as wav:
                piper_voice.synthesize_wav(text, wav, syn_config=config)
        except Exception as e:
            # Unicode is the historical failure here: the old subprocess path
            # encoded stdin with the Windows locale codec and silently lost
            # every Hindi, Arabic, Chinese, Urdu, Bengali, Korean and Thai
            # utterance. In-process there is no encoding step to get wrong.
            print(f"      (speech failed: {e})")
            return False

    return out.exists() and out.stat().st_size > 0


def _names_another_engine(voice_id: str | None) -> bool:
    """Whether a voice id belongs to an engine other than Piper
    ("kokoro:af_heart"). A Piper id has no such prefix."""
    from voice.base import split

    return split(voice_id)[0] not in ("", "piper")


def _note_problem(problems: list[str] | None, language: str, why: str) -> None:
    if problems is not None:
        from multilingual.languages import english_name

        problems.append(f"{english_name(language)} was not dubbed: {why}")


def _fit(layer, text: str, wav: Path, slot: float) -> bool:
    """One sentence through the voice layer, with the same timing fit as
    Piper's: spoken once, measured, and spoken again at another pace only
    when it misses its slot (and only by a voice that has a pace)."""
    if not layer.say(text, wav):
        return False
    spoken = _duration(wav)
    if spoken > 0 and not (0.9 <= spoken / slot <= 1.1):
        rate = max(RATE_MIN, min(RATE_MAX, slot / spoken))
        if layer.paced:
            # A second take that fails is a failed sentence: the first take
            # is not passed off as the one that was asked for.
            return bool(layer.say(text, wav, length_scale=rate))
        _retime(wav, rate)
    return True


def _has_words(text: str) -> bool:
    """Whether there is anything in a sentence to say aloud (a line of
    dots or music notes has nothing, and no voice is at fault for it)."""
    return any(ch.isalnum() for ch in text)


def _retime(wav: Path, rate: float) -> None:
    """Make a finished take `rate` times as long (the same number Piper is
    handed as its pace) by changing its tempo, not its pitch. For a voice
    that has no pace of its own (Voicebox); the take is kept as it was when
    FFmpeg can't."""
    fitted = wav.with_name(f"{wav.stem}.fit.wav")
    try:
        r = subprocess.run(
            [ffmpeg(), "-y", "-v", "error", "-nostdin", "-i", str(wav.resolve()),
             "-filter:a", f"atempo={1.0 / rate:.4f}", "-c:a", "pcm_s16le", str(fitted.resolve())],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        if r.returncode == 0 and fitted.exists() and fitted.stat().st_size > 44:
            os.replace(fitted, wav)
    except OSError:
        pass
    finally:
        if fitted.exists():
            discard(fitted)


def _utterances(lines: list[dict]) -> list[tuple[str, float, float]]:
    """Caption lines regrouped into spoken sentences with their time span."""
    from multilingual.translate import _group_sentences

    out = []
    for text, idx in _group_sentences(lines):
        if not text.strip() or not idx:
            continue
        out.append((text.strip(), float(lines[idx[0]]["start"]), float(lines[idx[-1]]["end"])))
    return out


def dub(
    lines: list[dict],
    language: str,
    base_video: Path,
    out_path: Path,
    voices_dir: Path,
    work_dir: Path,
    voice_id: str | None = None,
    workers: int | None = None,
    data_dir: Path | None = None,
    problems: list[str] | None = None,
    voice_only: bool = False,
) -> Path | None:
    """A copy of `base_video` speaking `lines` in `language`, or None.

    voice_only: only the spoken lines, each at its time from 0, as a sound
    file (`out_path`, .m4a) with no video and none of the clip's own sound
    (`base_video` is not read): a language tab's voice lane in the editor
    (step KF).

    voice_id picks WHICH voice ("es_MX-claude-high", or "fr_FR-upmc-medium#1"
    for a specific speaker inside a multi-speaker voice; "kokoro:af_heart" or
    another id the voice layer lists, voice/base.py).

    data_dir is where the person's voice choices are kept (Settings → Voice,
    voice/settings.py). With it, the voice layer says who speaks: a chosen
    Piper voice, or a language the built-in Kokoro voice does not speak, is
    Piper exactly as below; otherwise the built-in voice or the person's own
    voice app. Without it (and with no voice id naming another engine) this
    is Piper as it always was, and the layer is not consulted.

    problems, when given, collects in plain words why a voice the person
    picked could not speak (their voice app closed during the job, the
    built-in voice missing), so the job can say so instead of finishing as if
    the dub had been made. When that voice (the built-in one or a voice app;
    Piper is as it was) fails on any sentence or answers with silence, no
    dub is written for the language at all."""
    from multilingual.voices import resolve

    layer = None
    if data_dir is not None or _names_another_engine(voice_id):
        from voice import VoiceError, can_dub, dub_plan, paid_service

        try:
            layer, routed = dub_plan(data_dir, language, voice_id, voices_dir)
        except VoiceError as e:
            if e.code != "no_voice":
                print(f"      ({e})")
                _note_problem(problems, language, str(e))
            elif can_dub(data_dir, language) or paid_service(data_dir, language, voice_id) == "openrouter":
                # The voice that was picked (the person's voice app, or a
                # voice id) has nothing for this language. A language no
                # voice at all speaks is said by the caller instead.
                from multilingual.languages import english_name

                print(f"      ({english_name(language)} was not dubbed: {e})")
            return None
        # The person's default Piper voice for this language (Settings →
        # Voice), when the request names none. With nothing saved this is
        # None, and Piper's usual voice speaks as it always did.
        voice_id = voice_id or routed

    if layer is None:
        if not available() or not supported(language):
            return None
        voice = ensure_voice(language, voices_dir, voice_id)
        if voice is None:
            return None
        _name, speaker = resolve(voice_id, language)
    utterances = _utterances(lines)
    if not utterances:
        return None

    work_dir.mkdir(parents=True, exist_ok=True)
    # Why the picked voice (the built-in one, or the person's voice app)
    # could not speak a sentence. One is enough to stop this language's dub:
    # a dub with sentences missing is not written as if it were whole.
    unspoken: list[str] = []

    def synth(job: tuple[int, tuple[str, float, float]]) -> tuple[Path, float] | None:
        i, (text, start, end) = job
        wav = work_dir / f"{language}_{i:03d}.wav"
        if layer is not None:
            if unspoken:
                return None  # the dub is already lost; don't keep asking
            if _fit(layer, text, wav, max(0.4, end - start)):
                return (wav, start)
            if _has_words(text):
                unspoken.append(layer.failed or "The voice could not say a sentence.")
            return None
        if not _speak(text, voice, voices_dir, wav, speaker=speaker):
            return None
        slot = max(0.4, end - start)
        spoken = _duration(wav)
        # Only re-synthesize when it genuinely misses the slot; Piper
        # stretching phonemes beats post-hoc speed changes.
        if spoken > 0 and not (0.9 <= spoken / slot <= 1.1):
            rate = max(RATE_MIN, min(RATE_MAX, slot / spoken))
            _speak(text, voice, voices_dir, wav, rate=rate, speaker=speaker)
        return (wav, start)

    # Each utterance is its own Piper PROCESS that reloads the voice model,
    # so a clip's worth of them is mostly startup cost sitting idle. They
    # share no state, so running a few at once is safe and roughly halves
    # the wall time. Capped low: Piper is CPU-bound and each worker holds
    # its own copy of the model.
    # `workers` lets the caller shrink the pool when it is dubbing several
    # languages at once, so the lanes share cores instead of fighting.
    lanes = workers or ((os.cpu_count() or 4) // 2)
    lanes = max(1, min(4, lanes, len(utterances)))
    with ThreadPoolExecutor(max_workers=lanes) as pool:
        done = list(pool.map(synth, enumerate(utterances)))  # map keeps order
    if layer is not None and getattr(layer, "paid_chars", 0):
        # A paid voice (ElevenLabs or OpenRouter on the person's own account):
        # the job log says how much this language's dub sent, made or not
        # (review round 3).
        service = getattr(layer, "paid_name", "") or "ElevenLabs"
        if getattr(layer, "paid_free", False):
            print(f"      (Free. This sent {layer.paid_chars:,} characters to {service}.)")
        else:
            print(f"      (This sent {layer.paid_chars:,} characters to {service}, on your own account.)")
    pieces: list[tuple[Path, float]] = [p for p in done if p is not None]
    if unspoken:
        # The voice failed part-way (the person's voice app closed or
        # answered with an error or with silence, the built-in voice
        # stopped). Nothing is mixed: the job says why and ends as failed.
        from multilingual.languages import english_name

        for i in range(len(utterances)):
            take = work_dir / f"{language}_{i:03d}.wav"
            if take.exists():
                discard(take)
        print(f"      ({english_name(language)} was not dubbed: {unspoken[0]})")
        _note_problem(problems, language, unspoken[0])
        return None
    if not pieces:
        return None

    if voice_only:
        return _voice_track(pieces, out_path)

    # Original audio ducked underneath, each utterance delayed to its slot.
    inputs: list[str] = ["-i", str(base_video.resolve())]
    for wav, _ in pieces:
        inputs += ["-i", str(wav.resolve())]
    chains = [f"[0:a]volume={DUCK}[bed]"]
    labels = ["[bed]"]
    for n, (_wav, start) in enumerate(pieces, start=1):
        ms = int(start * 1000)
        chains.append(f"[{n}:a]adelay={ms}|{ms},volume=1.6[v{n}]")
        labels.append(f"[v{n}]")
    chains.append(
        f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:dropout_transition=0[aout]"
    )
    cmd = [
        ffmpeg(), "-y", "-v", "error", *inputs,
        "-filter_complex", ";".join(chains),
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
        # A language's own clip, posted as it is: its first frame at 0 with or
        # without the edit list (a plain remux puts the B-frames' delay back).
        "-shortest", *final_movflags(),
        str(out_path.resolve()),
    ]
    # errors="replace": ffmpeg's stderr is bytes, and the locale codec has
    # undefined slots that would raise while merely reporting a failure.
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    for wav, _ in pieces:
        discard(wav)
    if r.returncode != 0:
        print(f"      (dub mix failed: {(r.stderr or '')[-200:]})")
        return None
    return out_path


# A language tab's voice lane is held under -1.5 dBFS (the renders' true peak).
VOICE_LIMIT = 0.8414


def _voice_track(pieces: list[tuple[Path, float]], out_path: Path) -> Path | None:
    """The spoken pieces alone, each delayed to its time, in one AAC file."""
    inputs: list[str] = []
    chains: list[str] = []
    labels: list[str] = []
    for n, (wav, start) in enumerate(pieces):
        inputs += ["-i", str(wav.resolve())]
        ms = int(start * 1000)
        chains.append(f"[{n}:a]adelay={ms}|{ms},volume=1.6[v{n}]")
        labels.append(f"[v{n}]")
    # Its peaks held under the renders' true peak (a built-in dub's lines
    # at 1.6 went over full scale, +1.6 dBTP: ux:voice-2), limited at a high
    # rate so the peaks between samples are held too.
    chains.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0:dropout_transition=0,"
                  f"aresample=192000,alimiter=limit={VOICE_LIMIT}:attack=5:release=50:level=disabled,"
                  f"aresample=48000[aout]")
    cmd = [ffmpeg(), "-y", "-v", "error", *inputs, "-filter_complex", ";".join(chains),
           "-map", "[aout]", "-vn", "-c:a", "aac", "-b:a", "160k", str(out_path.resolve())]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    for wav, _ in pieces:
        discard(wav)
    if r.returncode != 0:
        print(f"      (voice track failed: {(r.stderr or '')[-200:]})")
        return None
    return out_path
