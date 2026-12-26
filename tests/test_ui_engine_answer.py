"""What is on the screen before the engine answers (lib/engineAnswer.ts).

The window opens before the engine does, by up to a minute on a busy PC. What
was asked once at that moment stayed empty: AI Chat said "No model available."
until the app was closed. The helper runs under Node here with a clock that
only moves when told; where it is used is read in the components' source."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent.parent / "ui" / "src" / "renderer" / "src"

CLOCK = """
let now = 0, next = 1; const timers = new Map();
Date.now = () => now;
globalThis.setTimeout = (fn, ms) => { timers.set(next, { at: now + ms, fn }); return next++ };
globalThis.clearTimeout = (id) => void timers.delete(id);
const settle = async () => { for (let i = 0; i < 20; i++) await Promise.resolve() };
const run = async (ms) => {
  const end = now + ms;
  await settle();
  for (;;) {
    const due = [...timers].filter(([, x]) => x.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
    if (!due) break;
    timers.delete(due[0]); now = due[1].at; due[1].fn(); await settle();
  }
  now = end;
};
const nobody = () => Promise.reject(new TypeError('Failed to fetch'));
const got = [];
"""


def _run(body: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    script = f"const m = await import({json.dumps((UI / 'lib' / 'engineAnswer.ts').as_uri())});{CLOCK}{body}"
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _src(rel: str) -> str:
    return (UI / rel).read_text(encoding="utf-8")


def test_it_asks_again_until_the_engine_answers_and_then_never():
    asked, said, wrong = _run("""
        const at = [];
        m.untilAnswered(() => { at.push(now / 1000); return now < 95000 ? nobody() : Promise.resolve('hello') },
                        (a) => got.push(a), () => got.push('failed'));
        await run(600000);
        console.log(JSON.stringify([at, got.filter((x) => x === 'hello'), got.includes('failed')]));
    """)
    # Every two seconds, and every ten after a minute.
    assert asked == [*range(0, 61, 2), 70, 80, 90, 100]
    assert said == ["hello"] and wrong is False


def test_an_answer_that_is_an_error_is_an_answer():
    asked, said = _run("""
        let asked = 0;
        m.untilAnswered(() => { asked++; return asked < 3 ? nobody() : Promise.reject(new Error('500 /agent/status')) },
                        () => got.push('said'), (e) => got.push(e.message));
        await run(600000);
        console.log(JSON.stringify([asked, got]));
    """)
    assert asked == 3 and said == ["500 /agent/status"]


def test_it_stops_when_told_also_with_an_answer_on_its_way():
    asked, said = _run("""
        let asked = 0, answer;
        const stop = m.untilAnswered(() => { asked++; return nobody() }, () => got.push('said'), () => got.push('failed'));
        await run(5000); stop(); await run(600000);
        const late = m.untilAnswered(() => new Promise((r) => (answer = r)), () => got.push('late'));
        late(); answer('x'); await run(600000);
        console.log(JSON.stringify([asked, got]));
    """)
    assert asked == 3 and said == []


def test_it_stops_asking_when_nobody_wants_it_any_more():
    """The person picked something meanwhile: no further question, and the wait is over."""
    asked, said = _run("""
        let asked = 0, wanted = true;
        m.untilAnswered(() => { asked++; return nobody() }, () => got.push('said'), () => got.push('failed'), () => wanted);
        await run(5000); wanted = false; await run(600000);
        console.log(JSON.stringify([asked, got]));
    """)
    assert asked == 4 and said == ["failed"]


def test_ai_chat_waits_for_the_engine_and_a_pick_still_wins():
    box = _src("components/Assistant.tsx")
    check = box[box.index("const checkStatus = useCallback("):box.index("const loadModels = useCallback(")]
    load = box[box.index("const loadModels = useCallback("):box.index("const chooseModel")]
    # "No model available." is only for an engine that answered.
    assert "untilAnswered(" in check and ".catch(() => setReady(false))" not in check
    assert "if (noAnswer(e) && still()) setReady(null)" in check
    assert check.count("still()") >= 2 and "seq === pickSeq.current" in check
    assert "untilAnswered(" in load and "mine === listSeq.current" in load
    assert "if (list.default && seq === pickSeq.current) checkStatus(list.default)" in load
    # A newer question takes the place of the one that waits, and both end with the panel.
    assert "stopStatus.current()" in check and "stopList.current()" in load
    ends = load[load.index("return () => {"):]
    assert "stopStatus.current()" in ends and "stopList.current()" in ends


@pytest.mark.parametrize(("where", "asks"), [
    ("pages/Dashboard.tsx", ("api.videos", "api.woopSocialStatus", "api.publishActivity")),
    ("components/queue/AddVideos.tsx", ("api.queue", "api.creatorGamingLayoutByName(creator)")),
    ("components/ModelSwitcher.tsx", ("api.systemStats",)),
    ("lib/editorStatus.ts", ("editorApi.status",)),
])
def test_what_is_on_the_screen_at_the_start_asks_until_the_engine_answers(where, asks):
    source = _src(where)
    for ask in asks:
        assert re.search(r"untilAnswered\(\s*(?:\(\) => )?" + re.escape(ask), source), (where, ask)


def test_the_start_page_doesnt_say_there_are_no_videos_before_the_engine_answers():
    source = _src("pages/Dashboard.tsx")
    assert re.search(r"videosKnown \? t\('Nothing yet - [^']+'\) : t\('Loading…'\)", source)
    assert "setVideosKnown(true)" in source.split("setVideos(list)")[1][:60]
