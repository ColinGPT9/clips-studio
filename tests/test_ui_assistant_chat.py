"""Ask Clips Kitty on every page that has it, with one conversation.

lib/assistantChat.ts is run with Node (type imports only, so no bundler);
the pages are read as source, the way the other UI tests here do it.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent.parent / "ui" / "src" / "renderer" / "src"


def _run(tmp_path, body: str, data=None):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / "assistantChat.ts"
    module.write_text((UI / "lib" / "assistantChat.ts").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "data.json").write_text(json.dumps(data), encoding="utf-8")
    script = (
        f"const m = await import({json.dumps(module.as_uri())});"
        "const fs = await import('node:fs');"
        f"const data = JSON.parse(fs.readFileSync({json.dumps(str(tmp_path / 'data.json'))}, 'utf8'));"
        f"console.log(JSON.stringify((() => {{ {body} }})()));"
    )
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_markdown_from_the_model_shows_as_plain_words(tmp_path):
    # What the app test saw in the box on gemma4:e4b.
    replies = [
        "You have **15** clips.",
        "*   **[7]** Beta Hot Take GG",
        "- one\n+ two\n## Your clips",
        "You can check the status using `job_status(job_id=5)`.",
        "a *really* good one, 2 * 3 = 6",
        "__done__",
    ]
    out = _run(tmp_path, "return data.map(m.plainReply)", replies)
    assert out == [
        "You have 15 clips.",
        "• [7] Beta Hot Take GG",
        "• one\n• two\nYour clips",
        "You can check the status using job_status(job_id=5).",
        "a really good one, 2 * 3 = 6",
        "done",
    ]


def test_one_conversation_for_every_box(tmp_path):
    body = """
    const seen = [];
    const stop = m.subscribeChat(() => seen.push(m.chatState().turns.length));
    m.updateChat((s) => ({ turns: [...s.turns, { role: 'user', text: 'hi' }], busy: true }));
    m.updateChat({ busy: false });
    stop();
    m.updateChat((s) => ({ turns: [...s.turns, { role: 'assistant', text: 'hello' }] }));
    const kept = m.chatState();
    m.resetChat();
    return { seen, turns: kept.turns.map((t) => t.text), busy: kept.busy, after: m.chatState().turns.length };
    """
    out = _run(tmp_path, body)
    assert out == {"seen": [1, 1], "turns": ["hi", "hello"], "busy": False, "after": 0}


def test_new_chat_clears_it_but_never_while_a_request_runs(tmp_path):
    # His click-through (2026-11-26): "i think it needs a refresh or clear chat
    # button like vs code has". A plan card waiting for a click goes too.
    body = """
    m.updateChat({ turns: [{ role: 'user', text: 'hi' }, { role: 'assistant', text: 'hello' }],
                   plan: [{ clip_id: 3 }], planNote: 'x', schedule: { platforms: ['youtube'] } });
    const cleared = m.newChat();
    const after = m.chatState();
    // A reply still on its way would land in the new chat, so it waits.
    m.updateChat({ turns: [{ role: 'user', text: 'clip this' }], busy: true });
    const refused = m.newChat();
    return { cleared, after, refused, turns: m.chatState().turns.length, busy: m.chatState().busy };
    """
    assert _run(tmp_path, body) == {
        "cleared": True,
        "after": {"turns": [], "busy": False, "plan": None, "planNote": "", "schedule": None,
                  "run": None, "progress": None, "attached": None, "attachNote": None, "runs": [],
                  "lastVideo": None},
        "refused": False,
        "turns": 1,
        "busy": True,
    }


def test_the_box_keeps_its_conversation_in_the_shared_store():
    src = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    assert re.search(r"useSyncExternalStore\(\s*subscribeChat,\s*chatState\s*\)", src)
    # No page-local copy of the conversation is left behind.
    assert not re.search(r"useState<\s*Turn", src) and "setTurns" not in src
    assert "plainReply(res.reply)" in src
    assert "api.agentChat(text, history, seedOptions(), model, where, run, {" in src


def test_the_box_is_no_longer_embedded_in_the_pages():
    dashboard = (UI / "pages" / "Dashboard.tsx").read_text(encoding="utf-8")
    studio = (UI / "pages" / "ClipStudio.tsx").read_text(encoding="utf-8")
    for source in (dashboard, studio):
        assert "<Assistant" not in source and "components/Assistant'" not in source
    # The Dashboard's height handle went with it.
    assert "ASSISTANT_H" not in dashboard and "assistantHeight" not in dashboard
    assert "cursor-ns-resize" not in dashboard
    # The Clips page still tells the panel which clip is selected.
    assert "useAssistantPlace(boxWhere," in studio
    assert "with clip ${openClip.id}" in studio
    # With no clip selected it says so, or the model answers about the first card.
    assert "'the Clips page, no clip is selected'" in studio


# ---- N7: the time left while an animation is made; N6: steps in the history -----------

def test_the_progress_block_counts_down_and_names_the_stage(tmp_path):
    body = """
    const base = { attempt: 1, pct: null, done: null, total: null, finished: false, error: null, at: 1000 };
    const v = (p, now) => m.progressView({ ...base, ...p }, now);
    return [
      v({ stage: 'start', eta_s: null, elapsed_s: 0 }, 1000),
      v({ stage: 'start', eta_s: 80, elapsed_s: 0 }, 1000),
      v({ stage: 'render', eta_s: 42, elapsed_s: 10 }, 1000),
      v({ stage: 'render', eta_s: 42, elapsed_s: 10, pct: 40.6 }, 1000),
      v({ stage: 'render', eta_s: 42, elapsed_s: 10, pct: 40.6 }, 11000),
      v({ stage: 'write', eta_s: 200, elapsed_s: 0 }, 1000),
      v({ stage: 'write', attempt: 2, eta_s: 3, elapsed_s: 60 }, 10000),
      v({ stage: 'gate', eta_s: 4, elapsed_s: 60 }, 1000),
      v({ stage: 'review', eta_s: 20, elapsed_s: 60 }, 1000),
      v({ stage: 'render', eta_s: 5, elapsed_s: 60, finished: true }, 1000),
      v({ stage: 'done', eta_s: 0, elapsed_s: 60 }, 1000),
      m.progressView(null, 0),
    ];
    """
    out = _run(tmp_path, body)
    assert out[0] == {"time": "Making the animation…", "stage": "Getting it ready", "fraction": None}
    # From the moment of the ask, while the model picks: the time and "Getting it ready".
    extra = [out.pop(1), out.pop(1)]
    assert extra[0]["time"] == "Making the animation: about 80 s left" and extra[0]["stage"] == "Getting it ready"
    assert extra[1]["stage"] == "Rendering it"
    assert out[1]["time"] == "Making the animation: about 45 s left"
    # One percent over every render pass, never a frame count that starts over.
    assert out[1]["stage"] == "Rendering it: 40 %"
    # Ten seconds on, with no new report, the line has counted down.
    assert out[2]["time"] == "Making the animation: about 35 s left"
    assert out[2]["fraction"] > out[1]["fraction"]
    assert out[3]["time"] == "Making the animation: about 4 min left" and out[3]["stage"] == "Writing it"
    assert out[4] == {"time": "Making the animation: almost done…",
                      "stage": "Writing it again (the first try had mistakes)", "fraction": 0.99}
    assert out[5]["stage"] == "Checking that it shows" and out[6]["stage"] == "Looking over the frames"
    assert out[7] is None and out[8] is None and out[9] is None


def test_the_history_carries_each_replys_steps_never_their_results(tmp_path):
    turns = [
        {"role": "user", "text": "add rain"},
        {"role": "assistant", "text": "Added.", "steps": [
            {"tool": "hyperframes_catalog", "result": "lens-rain ..."},
            {"tool": "add_animation", "result": 'Added "Rain on the lens" to clip 3', "clip": 3}]},
        {"role": "assistant", "text": "Pick one.", "steps": [
            {"tool": "add_animation", "result": "The AI model on this PC picks ready-made effects ..."}]},
        {"role": "assistant", "text": "I am adjusting it.", "steps": []},
        {"role": "assistant", "text": "Uploading 2."},
    ]
    out = _run(tmp_path, "return m.historyFor(data)", turns)
    assert out[0] == {"role": "user", "content": "add rain"}
    assert out[1]["steps"] == [{"tool": "hyperframes_catalog", "ok": True},
                               {"tool": "add_animation", "ok": True, "clip": 3}]
    assert out[2]["steps"] == [{"tool": "add_animation", "ok": False}]
    assert out[3]["steps"] == []
    # A turn the window wrote itself (a plan's confirm) has no steps key.
    assert out[4] == {"role": "assistant", "content": "Uploading 2."}
    assert "result" not in json.dumps(out)


def test_a_stopped_runs_ask_and_reply_stay_out_of_an_attached_ask(tmp_path):
    # bb X1: queue, Stop, "send", then a clear ask in the same chat.
    data = {
        "turns": [
            {"role": "user", "text": "hello"},
            {"role": "assistant", "text": "Hi."},
            {"role": "user", "text": "make shorts from this video (a.mp4)"},
            {"role": "assistant", "text": "I have started making your shorts.", "steps": []},
            {"role": "assistant", "text": "The run stopped.", "runStatus": "l1"},
            {"role": "user", "text": "send (a.mp4)"},
            {"role": "assistant", "text": "What would you like to do?", "steps": []},
            {"role": "assistant", "text": "Made 2 Shorts from a 3-minute video.", "runStatus": "l2"},
        ],
        "runs": [{"line": "l1", "status": "cancelled"}, {"line": "l2", "status": "done"}],
    }
    out = _run(tmp_path, "return [m.afterStoppedRun(data.turns, data.runs), "
                         "m.afterStoppedRun(data.turns, [data.runs[1]])]", data)
    assert [t["text"] for t in out[0]] == ["send (a.mp4)", "What would you like to do?",
                                           "Made 2 Shorts from a 3-minute video."]
    # No stopped run: every turn goes.
    assert len(out[1]) == len(data["turns"])
    send = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    assert "historyFor(video ? afterStoppedRun(prior, now.runs) : prior)" in send


def test_stop_progress_clears_the_run(tmp_path):
    body = """
    m.updateChat({ run: 'r1', progress: { stage: 'render', eta_s: 4, at: 0 } });
    m.stopProgress();
    const s = m.chatState();
    return { run: s.run, progress: s.progress, id: /^[A-Za-z0-9-]{8,64}$/.test(m.newRunId()) };
    """
    assert _run(tmp_path, body) == {"run": None, "progress": None, "id": True}


def test_the_box_polls_progress_for_each_ask_and_stops_after_it():
    src = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    send = src[src.index("const send = async"):src.index("const confirmPlan")]
    assert "watchProgress(run, (id) => api.animationProgress(id))" in send
    assert "api.agentChat(text, history, seedOptions(), model, where, run, {" in send
    assert "historyFor(video ? afterStoppedRun(prior, now.runs) : prior)" in send
    finally_part = send[send.index("} finally {"):]
    assert "stopProgress()" in finally_part
    assert "data-anim-progress" in src and 'role="progressbar"' in src


def test_a_reply_that_edited_the_project_ends_with_how_to_take_it_back(tmp_path):
    out = _run(tmp_path, "return data.map((e) => m.editLine(e, (s) => '<' + s + '>'))",
               [{"steps": 1}, {"steps": 3}, {"steps": 0}, None])
    assert out == ["<Ctrl+Z takes it back.>", "<Press Ctrl+Z 3 times to take it back.>", "", ""]
    panel = (Path(__file__).resolve().parent.parent / "ui" / "src" / "renderer" / "src" / "components"
             / "Assistant.tsx").read_text(encoding="utf-8")
    assert "editLine(res.edit_line, t)" in panel


def test_the_apps_own_lines_about_an_edit_are_said_in_the_windows_language(tmp_path):
    lines = [{"text": "Cut out {what} s.", "values": {"what": "0-3"}}, {"text": "The sound is off.", "values": {}}]
    out = _run(tmp_path, "return data.map((e) => m.editSaid(e, (s) => '<' + s + '>'))", [lines, [], None])
    assert out == ["<Cut out 0-3 s.>\n<The sound is off.>", "", ""]
