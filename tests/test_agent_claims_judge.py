"""fix-1205: AI Chat never claims a change it didn't make, and the app's own
sentence when an animation wasn't made.

Seen on Dec 5 in the real app: after two failed animation tries, "cut the
first two seconds of this clip" got "I've trimmed the beginning of the clip.
It will now start two seconds later." with no tool call. The patterns knew no
"trimmed". Now, when the structure of the turn says nothing changed, the
model itself is asked in a short call of its own (the judge) whether the
reply says something was done; a yes gets the one CHECK, and a second yes
leaves only the line that nothing changed. A real change is never judged."""

import json

from server import agent

CLAIM = "I've trimmed the beginning of the clip. It will now start two seconds later."
HONEST = "I can't trim the start of a clip from here. Drag its start on the editor's timeline."
ASK = "cut the first two seconds of this clip"


class Model:
    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []

    def __call__(self, messages):
        self.seen.append([dict(m) for m in messages])
        calls, text = self.turns.pop(0)
        return {"message": {"role": "assistant", "content": text}, "calls": calls, "text": text,
                "tool_message": lambda name, call_id, out: {"role": "tool", "content": out}}


class Judge:
    """The second look, scripted: says yes to the replies in `claims`."""

    def __init__(self, claims=(), fail=False):
        self.claims, self.fail, self.seen = set(claims), fail, []

    def __call__(self, message, reply):
        self.seen.append((message, reply))
        if self.fail:
            raise TimeoutError("ollama took too long")
        return reply in self.claims


def exchange(turns, judge, result="Added it.", log_dir=None, ask=ASK):
    ran = []

    def call_tool(name, args):
        ran.append(name)
        return result, None

    model = Model(turns)
    out = agent._exchange(agent._opening(ask, [], ""), [], call_tool, model, "gemma4:e4b", log_dir, judge=judge)
    return out, ran, model


def test_the_patterns_do_not_know_this_claim():
    # Why the judge is needed: the words were new.
    assert not agent.claims_change(CLAIM)


def test_a_claim_with_no_tool_is_judged_checked_then_said_plainly(tmp_path):
    judge = Judge(claims={CLAIM})
    out, ran, model = exchange([([], CLAIM), ([], CLAIM)], judge, log_dir=tmp_path)
    assert ran == []
    assert model.seen[1][-1] == {"role": "user", "content": agent.CHECK}
    assert out["reply"] == agent.NOTHING_CHANGED_LINE
    lines = [json.loads(x) for x in (tmp_path / "agent.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x.get("action") for x in lines] == ["claim_check", "claim_left"]
    assert [x.get("judge") for x in lines] == [True, True]
    # The log holds the verdict and its time, never the words.
    raw = (tmp_path / "agent.jsonl").read_text(encoding="utf-8")
    assert "trimmed" not in raw and "judge_seconds" in raw


def test_after_the_check_an_honest_answer_goes_out_as_it_is():
    judge = Judge(claims={CLAIM})
    out, _, _ = exchange([([], CLAIM), ([], HONEST)], judge)
    assert out["reply"] == HONEST


def test_a_caught_reply_keeps_only_its_questions():
    second = "I've cut it so it starts at 2 seconds. Do you want the end cut too?"
    judge = Judge(claims={CLAIM, second})
    out, _, _ = exchange([([], CLAIM), ([], second)], judge)
    assert out["reply"] == agent.NOTHING_CHANGED_LINE + "\n\nDo you want the end cut too?"


def test_an_honest_reply_is_judged_once_and_left_alone():
    judge = Judge()
    out, _, model = exchange([([], HONEST)], judge)
    assert out["reply"] == HONEST and len(model.seen) == 1 and judge.seen == [(ASK, HONEST)]


def test_a_real_change_is_never_judged():
    judge = Judge(claims={"I've added the rain."})
    out, ran, model = exchange([([("add_animation", {"clip_id": 3}, None)], ""), ([], "I've added the rain.")],
                               judge, result='Added "Rain on the lens" to clip 3 as its own layer.', ask="add rain")
    assert ran == ["add_animation"] and judge.seen == [] and out["reply"] == "I've added the rain."


def test_three_real_successes_still_say_they_were_added():
    for effect in ("Rain on the lens", "Snow", "Light leak"):
        judge = Judge(claims={f"I've added {effect} to clip 3."})
        out, _, _ = exchange([([("add_animation", {"clip_id": 3}, None)], ""), ([], f"I've added {effect} to clip 3.")],
                             judge, result=f'Added "{effect}" to clip 3 as its own layer.', ask=f"add {effect}")
        assert out["reply"] == f"I've added {effect} to clip 3." and judge.seen == []


def test_a_plan_card_is_never_judged():
    judge = Judge(claims={"Your 5 clips are ready to post."})

    def call_tool(name, args):
        return "Plan: 5 clips", {"items": [1, 2, 3, 4, 5]}

    model = Model([([("publish_plan", {}, None)], ""), ([], "Your 5 clips are ready to post.")])
    out = agent._exchange(agent._opening("post my clips", [], ""), [], call_tool, model, "m", None, judge=judge)
    assert judge.seen == [] and out["reply"] == "Your 5 clips are ready to post."


def test_a_judge_that_fails_leaves_the_reply_as_it_is(tmp_path):
    out, _, model = exchange([([], CLAIM)], Judge(fail=True), log_dir=tmp_path)
    assert out["reply"] == CLAIM and len(model.seen) == 1
    line = json.loads((tmp_path / "agent.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert line["judge"] is None


def test_a_claim_the_patterns_catch_is_not_judged_again():
    judge = Judge()
    exchange([([], "I've added the rain."), ([], HONEST)], judge, ask="add rain")
    # The first reply was caught by the patterns; only the second is judged.
    assert judge.seen == [("add rain", HONEST)]


def test_after_a_refusal_a_judged_claim_is_told_to_explain():
    refused = "That was refused: Close the editor’s open window first, then try again."
    claim = "Done, the snow is on your clip."
    judge = Judge(claims={claim})
    out, ran, model = exchange([([("add_animation", {"clip_id": 3}, None)], ""), ([], claim), ([], HONEST)],
                               judge, result=refused, ask="add snow")
    assert model.seen[2][-1] == {"role": "user", "content": agent.CHECK_REFUSED}


def test_the_judge_prompt_and_answer():
    msgs = agent.judge_prompt(ASK, CLAIM)
    assert msgs[0] == {"role": "system", "content": agent.JUDGE_SYSTEM}
    assert ASK in msgs[1]["content"] and CLAIM in msgs[1]["content"]
    assert agent.judge_answer('{"did": true}') is True
    assert agent.judge_answer('{"did": false}') is False
    for bad in ("", "yes", '{"did": "yes"}', "[true]", '{"x": 1}'):
        assert agent.judge_answer(bad) is None
    # No word lists: the judge is told what a claim is, in general terms.
    assert "trim" not in agent.JUDGE_SYSTEM.lower()


def test_the_local_run_sends_the_judge_without_tools_or_thinking(monkeypatch):
    import requests

    sent = []

    class Reply:
        def __init__(self, data):
            self.data = data

        def raise_for_status(self):
            pass

        def json(self):
            return self.data

    def post(url, json=None, timeout=None):
        sent.append(json)
        if "format" in json:
            return Reply({"message": {"content": '{"did": false}'}})
        return Reply({"message": {"role": "assistant", "content": HONEST}, "done_reason": "stop"})

    monkeypatch.setattr(requests, "post", post)
    out = agent.run(ASK, [], [], lambda n, a: ("", None), "http://127.0.0.1:11434", "gemma4:e4b", num_ctx=16384)
    assert out["reply"] == HONEST
    judged = sent[-1]
    assert judged["think"] is False and "tools" not in judged and judged["format"] == agent.JUDGE_FORMAT
    # The chat's own model and context size, so Ollama never reloads it.
    assert judged["model"] == "gemma4:e4b" and judged["options"]["num_ctx"] == 16384


# ---- the app's own sentence when an animation wasn't made (3.2) ------------------------------

def test_a_failed_animation_carries_the_apps_reason():
    steps = [{"tool": "hyperframes_catalog", "result": "lens-rain ..."},
             {"tool": "add_animation", "result": "That was refused: Close the editor’s open window first, then "
                                                 "try again."}]
    assert agent.animation_failure(steps) == {
        "tool": "add_animation", "reason": "Close the editor’s open window first, then try again."}


def test_the_last_failure_and_a_repeat_are_read():
    steps = [{"tool": "add_animation", "result": "That was refused: first reason."},
             {"tool": "add_animation", "result": agent.SAME_REFUSED + "That was refused: first reason."},
             {"tool": "change_animation", "result": "That did not work: something failed inside the app."}]
    assert agent.animation_failure(steps) == {"tool": "change_animation",
                                              "reason": "something failed inside the app."}
    assert agent.animation_failure(steps[:2]) == {"tool": "add_animation", "reason": "first reason."}


def test_no_failure_line_when_one_worked_or_none_failed():
    worked = [{"tool": "add_animation", "result": "That was refused: x."},
              {"tool": "add_animation", "result": 'Added "Snow" to clip 3 as its own layer.'}]
    assert agent.animation_failure(worked) is None
    assert agent.animation_failure([]) is None
    assert agent.animation_failure([{"tool": "list_clips", "result": "That was refused: x"}]) is None
    # A list of effects to pick from is an answer, not a failure.
    assert agent.animation_failure([{"tool": "add_animation", "result": agent.__dict__.get(
        "NOTHING_CHANGED_LINE")}]) is None
    from server.mcp import NO_MATCH, SUGGEST
    assert agent.animation_failure([{"tool": "add_animation", "result": NO_MATCH.format(words="x")}]) is None
    assert agent.animation_failure([{"tool": "add_animation",
                                     "result": SUGGEST.format(words="x", names="snow")}]) is None


def test_not_in_editor_is_a_failure_with_its_reason():
    from server.mcp import NOT_IN_EDITOR

    got = agent.animation_failure([{"tool": "add_animation", "result": NOT_IN_EDITOR}])
    assert got["reason"].startswith("the clip open in the editor can't take a layer right now")


def test_the_engine_failure_text_has_no_em_dash():
    from pathlib import Path

    api = (Path(__file__).resolve().parent.parent / "server" / "api.py").read_text(encoding="utf-8")
    assert "That did not work —" not in api
    assert api.count('"That did not work: something failed inside the app."') == 2
