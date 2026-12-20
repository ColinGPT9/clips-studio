"""Stand-ins for Voicebox, VoiceStudio, ElevenLabs and OpenRouter on fixed loopback
ports, for trying the voice-over tool by hand or in a desktop test without
the real apps or a real ElevenLabs or OpenRouter account.

    py -3.11 scripts/voice_standins.py --folder D:/some/test-folder

Starts (each only with its flag missing from --skip):

    Voicebox     http://127.0.0.1:8901   CLIPS_STUDIO_VOICEBOX_URL
    VoiceStudio  http://127.0.0.1:8902   VOICESTUDIO_USER_DATA=<folder>/voicestudio (its backend.json)
    ElevenLabs   http://127.0.0.1:8903   CLIPS_STUDIO_ELEVENLABS_URL
    OpenRouter   http://127.0.0.1:8945   CLIPS_STUDIO_OPENROUTER_URL

and prints the environment the engine needs to use them. The only
ElevenLabs key the stand-in takes is the made-up "test-key-not-real-000";
keys starting "bad-key-", "no-credits-", "busy-" or "forbidden-" give 401,
402, 429 and 403. OpenRouter's stand-in takes only the made-up
"test-openrouter-key-not-real-000" (its sign-in page gives that one too), and
keys that start like the names in voice_fakes.OR_ERRORS get that error. With
OpenRouter's address set, the engine sends whatever OpenRouter key it has
stored to the stand-in: use a data folder with no real keys in it. No key is
printed or written to a file here.

--real-speech: OpenRouter's stand-in speaks with the built-in Kokoro voice
(English and the languages it knows) instead of a tone, so captions can be
checked against real words. It loads the Kokoro model in this process.

Stopping a stand-in (Ctrl+C, or --skip) is the "closed
voice app" case. Everything answers on this PC only; nothing is downloaded,
and no real service is called. Standard library only (the fakes are the
tests' own: tests/voice_fakes.py).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

import voice_fakes  # noqa: E402


def builtin_speaker(folder: Path):
    """Speech from the built-in voice, with the time of each character
    spread over its word's own time: what a timed OpenRouter answer holds."""
    import uuid
    import wave
    from array import array

    sys.path.insert(0, str(ROOT))
    from core.paths import discard
    from voice import align
    from voice.engines import kokoro

    folder.mkdir(parents=True, exist_ok=True)

    def speak(text: str, _voice: str, rate: int):
        language = "es" if any(c in text.lower() for c in "\u00e1\u00e9\u00ed\u00f3\u00fa\u00f1\u00bf\u00a1") else "en"
        path = folder / f"{uuid.uuid4().hex}.wav"
        timed: dict = {}
        try:
            made = kokoro.speak(text, language, kokoro.default_voice(language), path, timed=timed)
            # The times moved onto the sound, as the app does with its own.
            words = align.settle(timed["words"], path) if timed.get("words") else None
            with wave.open(str(path), "rb") as w:
                samples = array("h", w.readframes(w.getnframes()))
        finally:
            discard(path)
        if made != rate:
            step = made / rate
            last = len(samples) - 1
            samples = array("h", [samples[min(last, int(n * step))] for n in range(int(len(samples) / step))])
        if not words:
            return samples.tobytes(), None
        times, at, end = [], 0, 0.0
        for word in words:
            found = text.find(word["word"], at)
            if found < 0:
                return samples.tobytes(), None
            times += [{"text": c, "start": end, "end": end} for c in text[at:found]]
            span = (word["end"] - word["start"]) / len(word["word"])
            times += [{"text": c, "start": round(word["start"] + n * span, 3),
                       "end": round(word["start"] + (n + 1) * span, 3)} for n, c in enumerate(word["word"])]
            at, end = found + len(word["word"]), word["end"]
        times += [{"text": c, "start": end, "end": end} for c in text[at:]]
        return samples.tobytes(), times

    return speak


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--folder", required=True, help="where VoiceStudio's backend.json is written")
    parser.add_argument("--skip", default="", help="comma list of voicebox, voicestudio, elevenlabs, openrouter to leave out")
    parser.add_argument("--voicebox-port", type=int, default=8901)
    parser.add_argument("--voicestudio-port", type=int, default=8902)
    parser.add_argument("--elevenlabs-port", type=int, default=8903)
    parser.add_argument("--openrouter-port", type=int, default=8945)
    parser.add_argument("--real-speech", action="store_true", help="OpenRouter's stand-in speaks with Kokoro")
    args = parser.parse_args(argv)
    skip = {s.strip() for s in args.skip.split(",") if s.strip()}
    env: dict[str, str] = {}
    with ExitStack() as stack:
        if "voicebox" not in skip:
            fake = stack.enter_context(voice_fakes.voicebox(port=args.voicebox_port))
            env["CLIPS_STUDIO_VOICEBOX_URL"] = fake.base
        if "voicestudio" not in skip:
            fake = stack.enter_context(voice_fakes.openai_server(port=args.voicestudio_port))
            folder = Path(args.folder) / "voicestudio"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "backend.json").write_text(json.dumps({"schema": 1, "url": fake.base}), encoding="utf-8")
            env["VOICESTUDIO_USER_DATA"] = str(folder)
        if "elevenlabs" not in skip:
            fake = stack.enter_context(voice_fakes.elevenlabs(port=args.elevenlabs_port))
            env["CLIPS_STUDIO_ELEVENLABS_URL"] = fake.base
        if "openrouter" not in skip:
            speaker = builtin_speaker(Path(args.folder) / "spoken") if args.real_speech else None
            fake = stack.enter_context(voice_fakes.openrouter(port=args.openrouter_port, speaker=speaker))
            env["CLIPS_STUDIO_OPENROUTER_URL"] = fake.base
        print("Stand-ins running. Start the engine with:")
        for key, value in env.items():
            print(f"  {key}={value}")
        if "elevenlabs" not in skip:
            print(f"ElevenLabs stand-in key: {voice_fakes.EL_KEY}")
        if "openrouter" not in skip:
            print(f"OpenRouter stand-in key: {voice_fakes.OR_KEY}")
        print("Ctrl+C stops them.", flush=True)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
