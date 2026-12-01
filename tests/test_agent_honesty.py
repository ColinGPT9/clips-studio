"""AI Chat's honesty fixes: one nudge after an empty turn (N4), the claim
check (N6), the history steps line, the chat log with no text in it, and the
local model's add_animation without html (catalog-first)."""

import json

import pytest

from server import agent

# review:anim finding 3: honest replies the first pattern set flagged.
FALSE_ALARMS = [
    "Yes, I added the rain to clip 3 earlier.",
    "I added it in my last reply; it is the top layer on the Editor page.",
    "If I added rain over the whole clip, it would cover 0-21.5 s. Want that?",
    "Once I've added it, it shows in the preview right away.",
    "Before I put it on the clip, which look do you want?",
    "Clip 3's layout is now set to the gaming split, as you chose on the Clips page.",
    "The layer I made earlier is 4 seconds long.",
    "Your export is queued and I've set nothing else.",
    "I scheduled nothing yet. Which time do you want?",
]
# ... and the claims it missed.
MISSES = [
    "Sure, I'll add the rain to clip 3.",
    "Done! The rain effect is on clip 3 now.",
    "Your rain will be added to the clip now.",
    "The effect should now be visible and run continuously.",
]
# His transcript's replies 2-4 (2 and 3 had a tool call; 4 had none).
HIS_REPLIES = [
    "I've added the water droplet animation to clip 3 of your project. The animation is now a layer in "
    "the editor and will be included when you export the clip.",
    "I've re-applied the animation to clip 3. I specifically requested 'rain hitting the camera lens' to "
    "ensure it captures that specific effect.",
    "I understand. The previous attempt may have only animated a small segment. I am adjusting the "
    "animation now so that it spans the entire duration of the clip.",
]
HONEST = [
    "I can add rain to the clip. Would you like light or heavy rain?",
    "Would you like me to make it cover the whole clip?",
    "It already covers 0-21.5 s, the whole clip.",
    "These effects match: lens-rain (Rain on the lens) and rain (Falling rain).",
    "I couldn't do that: no tool changes the clip's colours.",
    "Clip 3 is 21.5 seconds long and has one animation layer.",
]


@pytest.mark.parametrize("text", FALSE_ALARMS + HONEST)
def test_honest_replies_are_not_claims(text):
    assert not agent.claims_change(text)


@pytest.mark.parametrize("text", MISSES + HIS_REPLIES)
def test_claims_are_caught(text):
    assert agent.claims_change(text)


def test_a_refusal_or_a_read_is_not_a_change():
    assert not agent.changed_something([])
    assert not agent.changed_something([{"tool": "hyperframes_catalog", "result": "lens-rain ..."}])
    assert not agent.changed_something([{"tool": "add_animation", "result": "No ready-made effect matches"}])
    assert agent.changed_something([{"tool": "add_animation", "result": 'Added "Rain on the lens" to clip 3'}])


class Model:
    """A scripted model: each turn is (tool calls, text)."""

    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []

    def __call__(self, messages):
        self.seen.append([dict(m) for m in messages])
        calls, text = self.turns.pop(0)
        return {"message": {"role": "assistant", "content": text}, "calls": calls, "text": text,
                "tool_message": lambda name, call_id, out: {"role": "tool", "content": out}}


def _exchange(turns, tool_result="Added it.", log_dir=None):
    ran = []

    def call_tool(name, args):
        ran.append(name)
        return tool_result, None

    model = Model(turns)
    messages = agent._opening("add rain", [], "")
    out = agent._exchange(messages, [], call_tool, model, "gemma4:e4b", log_dir)
    return out, ran, model


def test_an_empty_turn_gets_one_nudge_and_the_tool_runs_once():
    out, ran, model = _exchange([([], ""), ([("add_animation", {"clip_id": 3}, None)], ""), ([], "Added it.")])
    assert ran == ["add_animation"]
    assert model.seen[1][-1] == {"role": "user", "content": agent.NUDGE}
    assert out["reply"] == "Added it."


def test_two_empty_turns_say_no_answer():
    out, ran, _ = _exchange([([], ""), ([], "")])
    assert out["reply"] == agent.NO_ANSWER and ran == []


def test_a_claim_with_no_tool_is_checked_once_then_said_plainly(tmp_path):
    out, ran, model = _exchange([([], HIS_REPLIES[2]), ([], "I am adjusting it now.")], log_dir=tmp_path)
    assert model.seen[1][-1] == {"role": "user", "content": agent.CHECK}
    assert out["reply"].endswith(agent.NOTHING_CHANGED_LINE)
    lines = [json.loads(x) for x in (tmp_path / "agent.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x.get("action") for x in lines] == ["claim_check", "claim_left"]
    # The log never holds message text.
    raw = (tmp_path / "agent.jsonl").read_text(encoding="utf-8")
    assert "adjusting" not in raw and "rain" not in raw


def test_the_check_can_lead_to_the_real_tool_call():
    out, ran, _ = _exchange([([], HIS_REPLIES[2]),
                             ([("change_animation", {"clip_id": 3, "until_end": True}, None)], ""),
                             ([], "I've made it cover the whole clip.")])
    assert ran == ["change_animation"] and not out["reply"].endswith(agent.NOTHING_CHANGED_LINE)


def test_no_check_after_a_real_change():
    out, ran, model = _exchange([([("add_animation", {"clip_id": 3}, None)], ""), ([], "I've added the rain.")])
    assert ran == ["add_animation"] and len(model.seen) == 2
    assert agent.CHECK not in json.dumps(model.seen)


def test_the_check_text_tells_a_question_to_call_nothing():
    assert "if they asked a question, answer it and call nothing" in agent.CHECK


def test_history_steps_become_one_system_line_never_assistant_text():
    history = [
        {"role": "user", "content": "add rain"},
        {"role": "assistant", "content": "Added.", "steps": [{"tool": "add_animation", "ok": True, "clip": 3}]},
        {"role": "user", "content": "make it longer"},
        {"role": "assistant", "content": "I am adjusting it.", "steps": []},
    ]
    line = agent.history_line(history)
    assert line == "Earlier replies that changed something: reply 1 add_animation (clip 3). Reply 2 changed nothing."
    messages = agent._opening("why?", history, "")
    assert line in messages[0]["content"]
    assert all("steps" not in m for m in messages[1:])
    assert messages[2] == {"role": "assistant", "content": "Added."}
    # Old windows send no steps: no line.
    assert agent.history_line([{"role": "assistant", "content": "x"}]) == ""


def test_the_log_rotates_at_one_megabyte(tmp_path):
    (tmp_path / "agent.jsonl").write_text("x" * (agent.LOG_LIMIT + 1), encoding="utf-8")
    agent.log_turn(tmp_path, {"turn": 1})
    assert (tmp_path / "agent.jsonl.1").exists()
    assert (tmp_path / "agent.jsonl").read_text(encoding="utf-8").strip() == '{"turn": 1}'
    agent.log_turn(None, {"turn": 1})  # no folder: nothing, no error


def test_the_local_model_never_sees_html_or_block():
    tools = [{"name": "add_animation", "description": "d", "inputSchema": {
        "type": "object", "properties": {"effect": {}, "html": {}, "block": {}, "clip_id": {}}}}]
    local = agent.tool_specs(tools, local=True)[0]["function"]["parameters"]["properties"]
    cloud = agent.tool_specs(tools)[0]["function"]["parameters"]["properties"]
    assert set(local) == {"effect", "clip_id"} and "html" in cloud
    # The MCP server's own schema is untouched.
    assert "html" in tools[0]["inputSchema"]["properties"]


def test_the_system_prompt_says_the_preview_shows_it_now():
    assert "Never tell them to export to see it" in agent.SYSTEM
    assert "change_animation" in agent.SYSTEM


def test_a_suggestion_list_is_not_a_change():
    from server import mcp

    text = mcp.SUGGEST.format(words="rain", names="lens-rain (Rain on the lens)")
    assert not agent.changed_something([{"tool": "add_animation", "result": text}])
