"""Stand-ins for Voicebox, VoiceStudio and ElevenLabs on fixed loopback
ports, for trying the voice-over tool by hand or in a desktop test without
the real apps or a real ElevenLabs account.

    py -3.11 scripts/voice_standins.py --folder D:/some/test-folder

Starts (each only with its flag missing from --skip):

    Voicebox     http://127.0.0.1:8901   CLIPS_STUDIO_VOICEBOX_URL
    VoiceStudio  http://127.0.0.1:8902   VOICESTUDIO_USER_DATA=<folder>/voicestudio (its backend.json)
    ElevenLabs   http://127.0.0.1:8903   CLIPS_STUDIO_ELEVENLABS_URL

and prints the environment the engine needs to use them. The only
ElevenLabs key the stand-in takes is the made-up "test-key-not-real-000";
keys starting "bad-key-", "no-credits-", "busy-" or "forbidden-" give 401,
402, 429 and 403. Stopping a stand-in (Ctrl+C, or --skip) is the "closed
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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--folder", required=True, help="where VoiceStudio's backend.json is written")
    parser.add_argument("--skip", default="", help="comma list of voicebox, voicestudio, elevenlabs to leave out")
    parser.add_argument("--voicebox-port", type=int, default=8901)
    parser.add_argument("--voicestudio-port", type=int, default=8902)
    parser.add_argument("--elevenlabs-port", type=int, default=8903)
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
        print("Stand-ins running. Start the engine with:")
        for key, value in env.items():
            print(f"  {key}={value}")
        if "elevenlabs" not in skip:
            print(f"ElevenLabs stand-in key: {voice_fakes.EL_KEY}")
        print("Ctrl+C stops them.", flush=True)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
