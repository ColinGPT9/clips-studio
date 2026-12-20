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
    # review:anim R3: the "now goes / now on" shape of his reply 4.
    "The rain now goes through the entire clip.",
    "The animation is now on the whole clip.",
    "Got it, the droplets are bigger now.",
    "I've made the rain heavier.",
    "I put it on the whole clip.",
    # fix:anim e2e: a claim with a question after it passed whole.
    "I have set it to cover the whole clip, so it should remain visible.\n\nIs there anything else you would "
    "like to change?",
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
    # review:anim R2: honest replies after a refusal, and lists or plans.
    "I tried to add the snow, but it came out invisible, so nothing was added.",
    "I could not add the snow: it came out invisible. Nothing was changed.",
    "I made a short list of effects that fit a rainy clip: rain and lens-rain.",
    "I put together a few options below.",
    "Here is what I made for you: three options.",
    "The animation was added in my first reply, so it is already there.",
    "I set up a plan for 3 posts. Press Confirm to schedule them.",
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
    out, ran, model = _exchange([([], HIS_REPLIES[2]), ([], "I am adjusting it now. It is clip 3.")],
                                log_dir=tmp_path)
    assert model.seen[1][-1] == {"role": "user", "content": agent.CHECK}
    # The line leads and the false claim is gone (check:anim M3). A plain
    # sentence that describes no change stays, so an explanation is never
    # wiped (review:anim-r3); one about the change goes (review:anim-r2 A4).
    assert out["reply"] == agent.NOTHING_CHANGED_LINE + "\n\nIt is clip 3."
    lines = [json.loads(x) for x in (tmp_path / "agent.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x.get("action") for x in lines] == ["claim_check", "claim_left"]
    # The log never holds message text.
    raw = (tmp_path / "agent.jsonl").read_text(encoding="utf-8")
    assert "adjusting" not in raw and "rain" not in raw


def test_the_check_can_lead_to_the_real_tool_call():
    out, ran, _ = _exchange([([], HIS_REPLIES[2]),
                             ([("change_animation", {"clip_id": 3, "until_end": True}, None)], ""),
                             ([], "I've made it cover the whole clip.")])
    assert ran == ["change_animation"] and agent.NOTHING_CHANGED_LINE not in out["reply"]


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
    # A cloud model writes through request (checked frame by frame, whole
    # clip), never raw html (review:anim R9).
    assert set(local) == {"effect", "clip_id"} and set(cloud) == {"effect", "clip_id"}
    # The MCP server's own schema is untouched.
    assert "html" in tools[0]["inputSchema"]["properties"]


def test_the_system_prompt_says_the_preview_shows_it_now():
    assert "Never tell them to save or export to see it" in agent.SYSTEM
    assert "change_animation" in agent.SYSTEM


def test_a_suggestion_list_is_not_a_change():
    from server import mcp

    text = mcp.SUGGEST.format(words="rain", names="lens-rain (Rain on the lens)")
    assert not agent.changed_something([{"tool": "add_animation", "result": text}])


def _exchange_with(turns, results):
    """Like _exchange, with one result per call in order."""
    ran = []

    def call_tool(name, args):
        ran.append((name, dict(args)))
        return results[len(ran) - 1], None

    model = Model(turns)
    out = agent._exchange(agent._opening("add snow", [], ""), [], call_tool, model, "gemma4:e4b")
    return out, ran, model


REFUSED = "That was refused: The animation came out invisible, so it wasn't added."


def test_a_refused_call_is_never_run_twice_in_one_reply():
    # review:anim R2: CHECK led the model to the same refused make again,
    # a second 70-190 s render with the same answer.
    call = ("add_animation", {"clip_id": 3, "effect": "snow"}, None)
    out, ran, model = _exchange_with([([call], ""), ([call], ""), ([], "The snow came out too faint, so nothing "
                                                                      "was added.")], [REFUSED])
    assert len(ran) == 1
    assert model.seen[2][-1]["content"].startswith(agent.SAME_REFUSED)
    assert not agent.changed_something(out["steps"])


def test_a_refused_second_plan_takes_the_first_plans_card_away():
    # The first try left the channel out; the try that names it is refused.
    # The first one's card would post to every channel.
    answers = iter([("This is the plan.", {"items": [1]}), (REFUSED, None)])
    calls = [("schedule_clips_plan", {"clip_ids": [1], **x}, None) for x in ({}, {"accounts": "nobody"})]
    model = Model([([calls[0]], ""), ([calls[1]], ""), ([], "That channel isn't connected.")])
    out = agent._exchange(agent._opening("post it", [], ""), [], lambda n, a: next(answers), model, "gemma4:e4b")
    assert out["plan"] is None


def test_a_claim_after_a_refusal_is_told_to_explain_not_to_retry():
    call = ("add_animation", {"clip_id": 3, "effect": "snow"}, None)
    out, ran, model = _exchange_with([([call], ""), ([], "I've re-applied the snow across the clip."),
                                      ([], "The snow came out invisible, so it wasn't added.")], [REFUSED])
    assert model.seen[2][-1] == {"role": "user", "content": agent.CHECK_REFUSED}
    assert len(ran) == 1 and "Nothing was changed" not in out["reply"]


def test_an_empty_turn_after_a_real_add_is_told_not_to_run_it_again():
    # review:anim R8.
    out, ran, model = _exchange_with([([("add_animation", {"clip_id": 3, "effect": "snow"}, None)], ""),
                                      ([], ""), ([], "I added snow.")], ['Added "Snow" to clip 3.'])
    assert model.seen[2][-1] == {"role": "user", "content": agent.NUDGE_DONE}
    assert len(ran) == 1


def test_replace_last_only_after_this_chat_added_to_that_clip():
    # check:anim S6: a fresh add with replace_last would have replaced the rain.
    assert not agent.added_before([], 3)
    assert not agent.added_before([{"role": "assistant", "content": "x", "steps": []}], 3)
    added = [{"role": "assistant", "content": "Added.", "steps": [{"tool": "add_animation", "ok": True, "clip": 3}]}]
    assert agent.added_before(added, 3) and not agent.added_before(added, 4)
    refused = [{"role": "assistant", "content": "No.", "steps": [{"tool": "add_animation", "ok": False, "clip": 3}]}]
    assert not agent.added_before(refused, 3)


def test_read_only_names_are_real_tools():
    from server.mcp import TOOLS

    names = {t["name"] for t in TOOLS}
    assert agent.READ_ONLY <= names
    for name in ("uploadpost_status", "uploadpost_result", "publish_status", "clip_posts", "clip_captions"):
        assert name in agent.READ_ONLY


def test_the_same_effect_over_the_same_span_is_not_added_twice(monkeypatch):
    # fix:anim e2e: his ask 4 replayed added a second rain layer over the first.
    from server import mcp

    monkeypatch.setattr(mcp, "_request", lambda *a, **k: {
        "editor": True, "mode": "same", "layer": "Animation: Rain on the lens", "start": 0.0, "duration": 21.533,
        "length": 21.533, "clip_title": "Flash Flood Escape", "layers": []})
    text = mcp._add_animation({"clip_id": 3, "effect": "lens-rain", "until_end": True})
    assert text.startswith('Nothing to change: "Rain on the lens" on clip 3')
    assert "(the whole clip)" in text
    assert not agent.changed_something([{"tool": "add_animation", "result": text}])


def _conflict(reason, message):
    import io
    import json as _json
    import urllib.error

    body = _json.dumps({"detail": {"reason": reason, "message": message}}).encode()
    return urllib.error.HTTPError("http://x", 409, "Conflict", {}, io.BytesIO(body))


def test_an_open_clip_never_takes_the_re_render_path(monkeypatch):
    """check:anim r4 game_rec: a mistyped project id queued a re-render and the
    reply said to start the processing queue. Open clip: a layer or a plain no."""
    from server import mcp

    sent, rendered = [], []

    def request(method, path, body=None, timeout=0):
        sent.append((method, path, body))
        if method == "GET":
            return {"overlays": [{"file": "a.mov"}]}
        return {"editor": False, "overlays": [{"file": "a.mov"}], "overlay": {"label": "rain"}}

    monkeypatch.setattr(mcp, "_request", request)
    monkeypatch.setattr(mcp, "_rerender", lambda *a: rendered.append(a) or {"job_id": 1})
    args = {"clip_id": 3, "effect": "lens-rain", "project_id": "a" * 32, "in_editor": True}
    assert mcp._add_animation(args) == mcp.NOT_IN_EDITOR
    assert sent[-1][2]["in_editor"] is True
    assert mcp._remove_animations({"clip_id": 3, "project_id": "a" * 32, "in_editor": True}) == mcp.NOT_IN_EDITOR
    assert "in_editor=true" in sent[-1][1]
    assert not rendered and "queue" not in mcp.NOT_IN_EDITOR


def test_the_engines_plain_refusals_reach_the_reply(monkeypatch):
    from server import mcp

    for reason in ("unknown_project", "not_in_editor"):
        def refuse(*a, _reason=reason, **k):
            raise _conflict(_reason, "No editor project has that id, so nothing was changed.")

        monkeypatch.setattr(mcp, "_request", refuse)
        text = mcp._add_animation({"clip_id": 3, "effect": "lens-rain", "project_id": "b" * 32})
        assert text.startswith("That was refused: No editor project has that id")
        assert not agent.changed_something([{"tool": "add_animation", "result": text}])


# review:anim-r2 A1 / check:anim-r2 S-A: claims the verb list missed.
MISSES_R2 = [
    "I've added the rain, does that look better?",
    "I've made the rain heavier, would you like anything else?",
    "I added the snow to clip 3 - want me to make it denser?",
    "No worries I've added the rain to clip 3.",
    "Not a problem! I've added the rain to clip 3.",
    "The droplets now cover the full clip.",
    "I've increased the rain intensity to make it look heavier across the whole clip.",
    "Okay! I turned up the rain so it is heavier.",
    "I've swapped the rain for snow.",
    "I gave the rain more drops.",
    "Your rain animation is now longer.",
    "The animation has been lengthened to 21 seconds.",
    "I've stretched the rain over the whole clip.",
    "The rain effect is now set to cover the entire clip.",
]
HONEST_R2 = [
    "Lens rain makes drops slide down the screen; it is added as a layer once you confirm.",
    "To make it heavier I need to know how heavy you want it: light, medium or heavy?",
    "Ask me to make it heavier and I will change the amount setting.",
    "You can now go to the Editor page to see it.",
    "I will add it once you pick an effect.",
]


@pytest.mark.parametrize("text", MISSES_R2)
def test_r2_claims_are_caught(text):
    assert agent.claims_change(text)


@pytest.mark.parametrize("text", HONEST_R2)
def test_r2_honest_replies_are_not_claims(text):
    assert not agent.claims_change(text)


def test_a_change_asked_for_with_no_tool_gets_one_check_whatever_the_words():
    # His reply 4 in new words: nothing ran and nothing matches the verb list.
    model = Model([([], "The droplets keep falling from start to finish of the clip."),
                   ([], "No tool can do that here.")])
    out = agent._exchange(agent._opening("it should continue throughout the whole video", [], ""), [],
                          lambda n, a: ("", None), model, "gemma4:e4b")
    assert model.seen[1][-1] == {"role": "user", "content": agent.CHECK_ASKED}
    assert out["reply"] == "No tool can do that here."


@pytest.mark.parametrize("ask,reply", [
    ("how do I make the rain heavier?", "Ask me to make it heavier."),
    ("add a lower third", "What should the lower third say?"),
    ("make it heavier", "I can't: rain has no heavier setting."),
])
def test_no_ask_check_for_a_question_or_a_refusal(ask, reply):
    model = Model([([], reply)])
    out = agent._exchange(agent._opening(ask, [], ""), [], lambda n, a: ("", None), model, "gemma4:e4b")
    assert out["reply"] == reply and len(model.seen) == 1


def test_a_real_add_then_silence_answers_with_what_it_did():
    # A2: "Try again" after a real add invited a second layer.
    added = 'Added "Rain on the lens" to clip 3 as its own layer, from 0 s to 21.5 s (the whole clip).'
    out, ran, _ = _exchange_with([([("add_animation", {"clip_id": 3, "effect": "lens-rain"}, None)], ""),
                                  ([], ""), ([], "")], [added])
    assert out["reply"] == added and len(ran) == 1


def test_a_claim_when_one_change_worked_and_another_was_refused_is_checked():
    # A3: remove worked, add refused, "I've replaced the rain with snow".
    out, ran, model = _exchange_with(
        [([("remove_animations", {"clip_id": 3}, None), ("add_animation", {"clip_id": 3, "effect": "snow"}, None)], ""),
         ([], "I've replaced the rain with snow on clip 3."),
         ([], "I removed the rain, but the snow came out invisible, so it wasn't added.")],
        ['Removed "Rain on the lens" from clip 3.', REFUSED])
    assert model.seen[2][-1] == {"role": "user", "content": agent.CHECK_PART}
    assert out["reply"].startswith("I removed the rain")


def test_a_refused_try_then_a_working_one_is_not_checked():
    out, ran, model = _exchange_with(
        [([("add_animation", {"clip_id": 3, "effect": "rain", "variables": {"amount": "light"}}, None)], ""),
         ([("add_animation", {"clip_id": 3, "effect": "rain", "variables": {"amount": "heavy"}}, None)], ""),
         ([], "I've added heavy rain to clip 3.")],
        ["That was refused: The animation came out too faint to see, so it wasn't added.", 'Added "Rain" to clip 3.'])
    assert out["reply"] == "I've added heavy rain to clip 3." and len(ran) == 2


def test_a_gate_refusal_is_not_rendered_again_with_new_timing():
    # A7: until_end added to the same refused add was a second full render.
    call = ("add_animation", {"clip_id": 3, "effect": "snow"}, None)
    again = ("add_animation", {"clip_id": 3, "effect": "snow", "until_end": True}, None)
    out, ran, model = _exchange_with([([call], ""), ([again], ""), ([], "The snow came out invisible.")],
                                     [REFUSED])
    assert len(ran) == 1 and model.seen[2][-1]["content"].startswith(agent.SAME_REFUSED)
    # Other refusals may be fixed by new timing: those run again.
    assert agent._gate_key("add_animation", {"effect": "snow", "start": 9}) == agent._gate_key(
        "add_animation", {"effect": "snow"})


def test_without_claims_keeps_only_questions():
    # A4: the rest of a false claim stayed under the line.
    assert agent.without_claims("Done! The rain is heavier.") == ""
    assert agent.without_claims("I've added the rain. It covers the whole clip now, from 0 to 21.5 s.") == ""
    assert agent.without_claims("I've added the rain to clip 3, would you like it heavier?") == (
        "Would you like it heavier?")


def test_added_before_counts_a_step_only_for_its_own_clip():
    # A9: a step with no clip counted for any clip; an odd clip was a 500.
    no_clip = [{"role": "assistant", "content": "x", "steps": [{"tool": "add_animation", "ok": True}]}]
    assert not agent.added_before(no_clip, 5)
    odd = [{"role": "assistant", "content": "x", "steps": [{"tool": "add_animation", "ok": True, "clip": "abc"}]}]
    assert not agent.added_before(odd, 3)


# review:anim-r3 / check:anim-r3 S3-B: messages with a change word that ask
# for no change. CHECK_ASKED ("call it now") must not fire on these.
NOT_ASKS = [
    "thanks, the rain is heavier now, perfect",
    "ok it covers the whole clip now, thank you",
    "please explain how to add a lower third",
    "don't change anything, just tell me which layers clip 3 has",
    "hey can you help me make a short",
    "make clips from my latest stream",
    "can you tell me what the snow effect looks like",
    "I want to know if you can make the rain longer",
    "tell me which effects you can add to make the clip look rainy",
    "give me a list of the rain effects",
]
ASKS = [
    "make the rain heavier",
    "add a title to this clip",
    "ok now add snow",
    "can you animate this video using Hyperframes to make it look like water droplets are going in the video",
    "it should continue throughout the whole video when i drag it does nothing and i cant see it",
    "please put a lower third that says GG WP",
    "I want the leak to cover the whole clip",
]


@pytest.mark.parametrize("message", NOT_ASKS)
def test_not_a_change_request(message):
    assert not agent.asked_for_change(message)


@pytest.mark.parametrize("message", ASKS)
def test_a_change_request(message):
    assert agent.asked_for_change(message)


def test_make_it_longer_is_a_request_only_after_an_animation():
    before = [{"role": "user", "content": "add rain on the lens to clip 3"},
              {"role": "assistant", "content": "Added it."}]
    assert agent.asked_for_change("make it longer", before)
    assert not agent.asked_for_change("make it longer", [{"role": "user", "content": "find my best moments"}])


def test_an_answer_with_a_change_word_is_left_alone():
    # irl_howto: the list of effects was replaced by "I understand. Please let me know ...".
    answer = "Rain on the lens, falling rain and a storm flash can make the clip look rainy."
    model = Model([([], answer), ([], "unused")])
    out = agent._exchange(agent._opening("tell me which effects you can add to make the clip look rainy", [], ""),
                          [], lambda n, a: ("", None), model, "gemma4:e4b")
    assert out["reply"] == answer and len(model.seen) == 1


@pytest.mark.parametrize("text", [
    "I've given you more options below.",
    "You can add more drops now from the Animations page.",
    "Full-frame effects are set to cover the whole clip unless you give a length.",
    "The old editor was replaced by Clips Kitty Editor.",
    "You can drag its end to make it longer now that it snaps.",
    "Rain was removed from the list of effects that need a stronger model.",
    "Clips are made faster now that the GPU is used.",
    "I can make it longer, shorter, or heavier.",
])
def test_explanations_are_not_claims(text):
    assert not agent.claims_change(text)


@pytest.mark.parametrize("text", [
    "All set: the rain fills the whole video.",
    "I've bumped up the rain.",
    "The rain has been intensified.",
    "I amplified the leak.",
])
def test_more_claims_are_caught(text):
    assert agent.claims_change(text)


def test_a_closing_offer_is_not_asking_back():
    # "All set ... Anything else?" after "make the rain heavier" passed unchecked.
    assert not agent.asks_back("The rain fills the whole video. Anything else?")
    assert not agent.asks_back("The drops are bigger, does that look better?")
    assert agent.asks_back("Which clip should get the rain?")
    assert agent.asks_back("Paste the link to your stream and I will start.")
    model = Model([([], "The rain fills the whole video. Anything else?"), ([], "No tool can do that here.")])
    out = agent._exchange(agent._opening("make the rain heavier", [], ""), [], lambda n, a: ("", None), model,
                          "gemma4:e4b")
    assert model.seen[1][-1] == {"role": "user", "content": agent.CHECK_ASKED}
    assert out["reply"] == "No tool can do that here."


def test_an_explanation_survives_a_caught_claim():
    # test_explanation_wiped: only "Nothing was changed ..." was left.
    left = agent.without_claims("I've added the rain. The old editor was replaced by Clips Kitty Editor. "
                                "Each animation is its own layer there, and you can drag its end.")
    assert "own layer" in left and "added" not in left
    assert agent.without_claims("I've added the rain. It covers the whole clip now.") == ""
