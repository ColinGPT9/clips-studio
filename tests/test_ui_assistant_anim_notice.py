"""fix-1205: when an animation wasn't made, AI Chat shows the app's own line
with the engine's reason under the reply (lib/assistantChat.ts
animationNotice, components/Assistant.tsx), so the person never has only the
model's account of it (on Dec 5 it said "try refreshing the page")."""

from pathlib import Path

from test_ui_assistant_chat import _run

UI = Path(__file__).resolve().parent.parent / "ui" / "src" / "renderer" / "src"


def test_the_line_says_what_failed_and_why(tmp_path):
    cases = [
        {"tool": "add_animation", "reason": "Close the editor’s open window first, then try again."},
        {"tool": "change_animation", "reason": "something failed inside the app."},
        {"tool": "add_animation", "reason": "  "},
        None,
    ]
    out = _run(tmp_path, "return data.map((f) => m.animationNotice(f, (s) => s))", cases)
    assert out == [
        "The animation wasn’t made: Close the editor’s open window first, then try again.",
        "The animation wasn’t changed: something failed inside the app.",
        "",
        "",
    ]


def test_the_lead_in_and_the_reason_go_through_t(tmp_path):
    out = _run(tmp_path, "return m.animationNotice(data, (s) => '<' + s + '>')",
               {"tool": "add_animation", "reason": "x"})
    assert out == "<The animation wasn’t made:> <x>"


def test_the_box_shows_it_under_the_reply_as_a_status_line():
    panel = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    assert "animationNotice(res.animation_failed, t)" in panel
    assert 'role="status" data-testid="chat-anim-notice"' in panel and "{turn.notice}" in panel
    chat = (UI / "lib" / "assistantChat.ts").read_text(encoding="utf-8")
    # Never sent back to the model: history is built from the words alone.
    history = chat[chat.index("export function historyFor"):]
    history = history[:history.index("\n}\n")]
    assert "notice" not in history
    api = (UI / "lib" / "api.ts").read_text(encoding="utf-8")
    assert "animation_failed?: { tool: string; reason: string }" in api
    assert "—" not in chat[chat.index("export function animationNotice"):][:800]
