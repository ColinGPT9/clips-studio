"""The Local server against a real OpenAI-compatible server (#363). Manual:
skipped unless CLIPS_KITTY_LOCAL_SERVER_URL names one, for example Ollama's
own /v1 started on a spare port:

    set CLIPS_KITTY_LOCAL_SERVER_URL=http://127.0.0.1:8936
    set CLIPS_KITTY_LOCAL_SERVER_MODEL=gemma4:e4b
    py -3.11 -m pytest tests/test_local_server_real.py -s

Nothing is downloaded: the models must already be on that server.
"""

import os

import pytest

URL = os.environ.get("CLIPS_KITTY_LOCAL_SERVER_URL", "")
MODEL = os.environ.get("CLIPS_KITTY_LOCAL_SERVER_MODEL", "gemma4:e4b")
pytestmark = pytest.mark.skipif(not URL, reason="needs CLIPS_KITTY_LOCAL_SERVER_URL (a running local server)")


@pytest.fixture
def data(tmp_path, monkeypatch):
    from llm.providers import local_server as ls

    monkeypatch.setattr(ls, "OWN_PORTS", set())
    folder = tmp_path / "data"
    folder.mkdir()
    ls.update(folder, address=URL, model=MODEL)
    return folder


def test_test_button(data):
    from llm.providers import local_server as ls
    from server.local_server_api import chat_turn

    result = ls.run_test(data, chat=chat_turn())
    for step in result["steps"]:
        print(f"  {'OK ' if step['ok'] else 'NO '} {step['id']}: {step['message']}")
    print(f"  summary: {result['summary']}")
    assert result["steps"][0]["ok"] and result["steps"][1]["ok"]


def test_clip_picking(data):
    pytest.importorskip("numpy")
    from analysis.highlights import find_highlights
    from core.models import Segment
    from llm.registry import create_backend

    lines = [
        "okay chat we're finally at the last boss, I've died to this thing like nine times",
        "if I die again I'm literally deleting the game, I swear",
        "wait wait wait he's at one hit, one hit, ONE HIT",
        "NO WAY! WE DID IT! WE ACTUALLY DID IT! CHAT! NINE TRIES!",
        "I'm shaking, my hands are literally shaking right now",
        "okay let me get some water and then we'll look at the loot",
        "so the loot is, uh, a hat. Nine tries for a hat. Incredible.",
        "anyway thanks for the subs, let's go to the next area",
    ]
    segments = []
    t = 0.0
    for _ in range(4):
        for text in lines:
            segments.append(Segment(start=t, end=t + 7.5, text=text))
            t += 7.5
    backend = create_backend({"backend": f"local_server/{MODEL}", "data_dir": str(data)})
    clips, rejected = find_highlights(segments, backend, min_score=0, max_clips=2, min_duration=10,
                                      max_duration=60)
    for c in clips:
        print(f"  clip {c.start:.0f}-{c.end:.0f}s score {c.score}: {c.hook}")
    assert clips or rejected, "the model's answer gave no candidates at all"


def test_ai_chat_turn(data):
    from llm.registry import create_backend
    from server.agent import box_tools, run_cloud

    backend = create_backend({"backend": f"local_server/{MODEL}", "data_dir": str(data)})
    ran = []

    def call_tool(name, arguments):
        ran.append((name, arguments))
        return "Nothing is queued right now.", None

    from server.mcp import TOOLS

    # AI Chat's whole tool list, as the app sends it, with a stand-in for running them.
    tools = box_tools(TOOLS, False)
    answer = run_cloud("Use the queue_status tool to check my queue, then tell me what's in it.", [], tools,
                       call_tool, backend)
    print(f"  steps: {answer.get('steps')}")
    print(f"  tools run: {ran}")
    print(f"  reply: {str(answer.get('reply'))[:300]}")
    assert ran and ran[0][0] == "queue_status"
