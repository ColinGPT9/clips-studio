"""AI Chat's "Attach a video" in the window (lib/chatAttach.ts and the panel).

lib/chatAttach.ts, lib/assistantChat.ts and lib/jobProgress.ts are run with
Node (no bundler: the imports between them are pointed at the copies); the
components are read as source, the way the other UI tests here do it.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent.parent / "ui" / "src"
LIB = UI / "renderer" / "src" / "lib"
COMPONENTS = UI / "renderer" / "src" / "components"


def _run(tmp_path, body: str, data=None):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    for name in ("chatAttach.ts", "assistantChat.ts", "jobProgress.ts"):
        text = (LIB / name).read_text(encoding="utf-8")
        text = re.sub(r"from '\./(assistantChat|jobProgress)'", r"from './\1.ts'", text)
        (tmp_path / name).write_text(text, encoding="utf-8")
    (tmp_path / "data.json").write_text(json.dumps(data if data is not None else {}), encoding="utf-8")
    script = (
        f"const m = await import({json.dumps((tmp_path / 'chatAttach.ts').as_uri())});"
        f"const chat = await import({json.dumps((tmp_path / 'assistantChat.ts').as_uri())});"
        "const fs = await import('node:fs');"
        f"const data = JSON.parse(fs.readFileSync({json.dumps(str(tmp_path / 'data.json'))}, 'utf8'));"
        f"const out = await (async () => {{ {body} }})();"
        "console.log(JSON.stringify(out));"
        "process.exit(0);"
    )
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _src(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---- the lines ---------------------------------------------------------------------


def test_the_made_line_is_fire_kittys(tmp_path):
    out = _run(tmp_path, "return [m.madeLine(4, 12), m.madeLine(1, 0.4), m.madeLine(0, 3), m.madeLine(7, 9.6),"
                         " m.minutesOf(20), m.minutesOf(725), m.lengthLabel(45), m.lengthLabel(725), m.lengthLabel(0)]")
    assert out[:4] == ["Made 4 Shorts from a 12-minute video.", "Made 1 Short from a 1-minute video.",
                       "Made 0 Shorts from a 3-minute video.", "Made 7 Shorts from a 10-minute video."]
    for line in out[:4]:
        assert re.fullmatch(r"Made \d+ Shorts? from a \d+-minute video\.", line)
    assert out[4:] == [1, 12, "45 s", "12 min", ""]


def test_a_status_line_is_written_again_in_place(tmp_path):
    out = _run(tmp_path, """
      chat.resetChat()
      for (let i = 0; i < 50; i++) m.sayRunStatus('job-1', 'line ' + i)
      m.sayRunStatus('job-2', 'other')
      return { lines: m.runStatusLines(), turns: chat.chatState().turns.length }
    """)
    assert out == {"lines": ["line 49", "other"], "turns": 2}


def _watched(body: str) -> str:
    """A queued run of a 12-minute video, then `body`."""
    return """
      chat.resetChat()
      const fetched = []
      m.configureAttach({ fetchJob: async (id) => { fetched.push(id); return data.job ?? { status: 'running' } },
                          ...(data.shorts !== undefined ? { countShorts: async () => data.shorts } : {}) })
      const sent = { path: 'C:/v/stream.mp4', name: 'stream.mp4', seconds: 725, width: 1920, height: 1080, checking: false }
      m.takeOutcome('attach-1', sent, { state: 'queued', name: 'stream.mp4', seconds: 725, job_id: 5, video_id: 'local_a' })
      m.stopPoll()
    """ + body


def test_a_run_folds_only_its_own_jobs_events_and_ends_with_the_made_line(tmp_path):
    out = _run(tmp_path, _watched("""
      const first = m.runStatusLines()
      m.onJobEvent({ type: 'progress', job_id: 99, stage: 'transcribe', fraction: 0.5 })
      const ignored = m.runStatusLines()
      m.onJobEvent({ type: 'job', job_id: 5, status: 'running' })
      m.onJobEvent({ type: 'progress', job_id: 5, stage: 'transcribe', fraction: 0.5 })
      const running = m.runStatusLines()
      m.onJobEvent({ type: 'job', job_id: 5, status: 'done', clips: 3, video_id: 'local_a' })
      await new Promise((r) => setTimeout(r, 10))
      const s = chat.chatState()
      return { first, ignored, running, done: m.runStatusLines(), turns: s.turns.length,
               finished: s.runs[0].finished, lastVideo: s.lastVideo, suggest: s.turns[0].suggest }
    """))
    assert out["first"] == ["stream.mp4 is waiting in the queue."]
    assert out["ignored"] == out["first"]
    assert out["running"][0].startswith("Making Shorts from stream.mp4: Transcribing speech, 27%")
    assert out["done"] == ["Made 3 Shorts from a 12-minute video."]
    assert out["turns"] == 1 and out["finished"] is True
    assert out["lastVideo"] == {"video_id": "local_a", "name": "stream.mp4"}
    assert out["suggest"] == "Add a HyperFrames animation to these clips"


def test_the_shorts_count_leaves_longform_out_when_it_can_ask(tmp_path):
    out = _run(tmp_path, _watched("""
      m.onJobEvent({ type: 'job', job_id: 5, status: 'done', clips: 4, video_id: 'local_a' })
      await new Promise((r) => setTimeout(r, 10))
      return m.runStatusLines()
    """), {"shorts": 1})
    assert out == ["Made 1 Short from a 12-minute video."]


def test_a_failed_or_cancelled_run_says_so(tmp_path):
    failed = _run(tmp_path, _watched("""
      m.onJobEvent({ type: 'job', job_id: 5, status: 'failed', error: 'FFmpeg could not read the file. More detail here.' })
      await new Promise((r) => setTimeout(r, 10))
      return m.runStatusLines()
    """))
    assert failed == ["The run failed. FFmpeg could not read the file."]
    cancelled = _run(tmp_path, _watched("""
      m.onJobEvent({ type: 'job', job_id: 5, status: 'cancelled' })
      await new Promise((r) => setTimeout(r, 10))
      return m.runStatusLines()
    """))
    assert cancelled == ["The run stopped."]
    bare = _run(tmp_path, _watched("""
      m.onJobEvent({ type: 'job', job_id: 5, status: 'failed' })
      await new Promise((r) => setTimeout(r, 10))
      return m.runStatusLines()
    """))
    assert bare == ["The run failed. Open the Queue page for the details."]


def test_the_running_line_is_written_only_when_it_says_something_new(tmp_path):
    out = _run(tmp_path, _watched("""
      let writes = 0
      let last = ''
      chat.subscribeChat(() => {
        const t = chat.chatState().turns[0]?.text
        if (t !== last) { writes++; last = t }
      })
      m.onJobEvent({ type: 'job', job_id: 5, status: 'running' })
      for (let i = 0; i <= 100; i++) m.onJobEvent({ type: 'progress', job_id: 5, stage: 'render', clip: 1, total: 1, fraction: i / 100 })
      // A short video early on: an estimate, never "almost done" yet.
      const r = chat.chatState().runs[0]
      const early = m.runLine({ ...r, status: 'running', progress: { ...r.progress, active: true, fraction: 0.1,
                                                                     startedAt: Date.now() - 2000 } }, Date.now())
      const late = m.runLine({ ...r, status: 'running', progress: { ...r.progress, active: true, fraction: 0.8,
                                                                    startedAt: Date.now() - 20000 } }, Date.now())
      return { writes, line: m.runStatusLines()[0], early, late }
    """))
    # 100 updates of one stage: one line per 10% step at most, never one per update.
    assert out["writes"] <= 12
    assert out["line"].startswith("Making Shorts from stream.mp4:")
    assert out["early"].endswith(", about 1 min left") and out["late"].endswith(", almost done")


def test_a_name_with_dollar_signs_or_braces_is_shown_as_it_is(tmp_path):
    # fix:attach-r4: replace() read "$$" and "$&" in the name, and a name with
    # "{pct}" was filled by the next replace.
    name = "Stream $$$ $& {pct} part.mp4"
    out = _run(tmp_path, """
      chat.resetChat()
      m.configureAttach({ fetchJob: async () => ({ status: 'running' }) })
      const sent = { path: 'C:/v/a.mp4', name: data.name, seconds: 725, width: 0, height: 0, checking: false }
      m.takeOutcome('attach-1', sent, { state: 'queued', name: data.name, seconds: 725, job_id: 5, video_id: 'local_a' })
      m.stopPoll()
      const waiting = m.runStatusLines()[0]
      m.onJobEvent({ type: 'job', job_id: 5, status: 'running' })
      m.onJobEvent({ type: 'progress', job_id: 5, stage: 'transcribe', fraction: 0.5 })
      return { waiting, running: m.runStatusLines()[0] }
    """, {"name": name})
    assert out["waiting"] == f"{name} is waiting in the queue."
    assert out["running"].startswith(f"Making Shorts from {name}: Transcribing speech, ")


def test_the_engines_record_ends_a_run_whose_end_event_was_missed(tmp_path):
    out = _run(tmp_path, _watched("""
      await m.pollOnce()
      const s = chat.chatState()
      return { lines: m.runStatusLines(), finished: s.runs[0].finished, polling: m.pollRunning() }
    """), {"job": {"status": "done", "video_id": "local_a"}, "shorts": 2})
    assert out == {"lines": ["Made 2 Shorts from a 12-minute video."], "finished": True, "polling": False}
    gone = _run(tmp_path, """
      chat.resetChat()
      m.configureAttach({ fetchJob: async () => { throw new Error('404 /jobs/5: no such job') } })
      const sent = { path: 'C:/v/a.mp4', name: 'a.mp4', seconds: 20, width: 0, height: 0, checking: false }
      m.takeOutcome('attach-1', sent, { state: 'queued', name: 'a.mp4', seconds: 20, job_id: 5, video_id: 'local_a' })
      m.stopPoll()
      await m.pollOnce()
      return m.runStatusLines()
    """)
    assert gone == ["The run stopped. The video is no longer in the queue."]


def test_new_chat_clears_the_chip_the_lines_and_stops_the_watch(tmp_path):
    out = _run(tmp_path, _watched("""
      chat.updateChat({ attached: { path: 'C:/v/b.mp4', name: 'b.mp4', seconds: 3, width: 0, height: 0, checking: false },
                        attachNote: { text: 'One video per message. The first one is attached.', warn: false } })
      m.startPoll(5)
      chat.updateChat({ busy: true })
      const refused = chat.newChat()
      chat.updateChat({ busy: false })
      const cleared = chat.newChat()
      await new Promise((r) => setTimeout(r, 30))
      const s = chat.chatState()
      return { refused, cleared, attached: s.attached, note: s.attachNote, runs: s.runs.length,
               lastVideo: s.lastVideo, turns: s.turns.length, polling: m.pollRunning() }
    """))
    assert out == {"refused": False, "cleared": True, "attached": None, "note": None, "runs": 0,
                   "lastVideo": None, "turns": 0, "polling": False}


def test_attaching_checks_with_the_engine_and_shows_its_reason(tmp_path):
    out = _run(tmp_path, """
      chat.resetChat()
      const ok = await m.attachPath('C:/v/a.mp4', async () => ({ name: 'a.mp4', seconds: 45, width: 1080, height: 1920 }))
      const chip = chat.chatState().attached
      const bad = await m.attachPath('C:/v/notes.txt', async () => { throw new Error("That file doesn't look like a video.") })
      const after = chat.chatState()
      // A slow check overtaken by the remove button sets nothing.
      let release
      const slow = m.attachPath('C:/v/c.mp4', () => new Promise((r) => { release = r }))
      m.removeAttached()
      release({ name: 'c.mp4', seconds: 1, width: 1, height: 1 })
      const late = await slow
      return { ok, chip, bad, attached: after.attached, note: after.attachNote, late,
               end: chat.chatState().attached }
    """)
    assert out["ok"] is True
    assert out["chip"] == {"path": "C:/v/a.mp4", "name": "a.mp4", "seconds": 45, "width": 1080, "height": 1920,
                           "checking": False}
    assert out["bad"] is False and out["attached"] is None
    assert out["note"] == {"text": "That file doesn't look like a video.", "warn": True}
    assert out["late"] is False and out["end"] is None


def test_the_engines_other_answers(tmp_path):
    out = _run(tmp_path, """
      chat.resetChat()
      const sent = { path: 'C:/v/a.mp4', name: 'a.mp4', seconds: 150, width: 0, height: 0, checking: false }
      m.takeOutcome('l1', sent, { state: 'already', name: 'a.mp4', seconds: 150, video_id: 'local_x', clips: 3 })
      m.takeOutcome('l0', sent, { state: 'already', name: 'a.mp4', seconds: 150, video_id: 'local_x', clips: 0 })
      m.takeOutcome('l2', sent, { state: 'refused', name: 'a.mp4', seconds: 0, reason: 'The queue is full (5 videos), let one finish or remove one first.' })
      m.sayRunStatus('l3', 'Getting a.mp4 ready…')
      m.takeOutcome('l3', sent, { state: 'unused', name: 'a.mp4', seconds: 150 })
      const s = chat.chatState()
      return { lines: m.runStatusLines(), action: s.turns[0].action, lastVideo: s.lastVideo,
               attached: s.attached && s.attached.path }
    """)
    assert out["lines"] == ["Clips Kitty made 3 Shorts from this video before. They are in the Library.",
                            "Clips Kitty went through this video before and found no Shorts in it.",
                            "The queue is full (5 videos), let one finish or remove one first.",
                            # The model only answered: the line says no run started (bb X1).
                            "No run was started for a.mp4."]
    assert out["action"] == {"kind": "remake", "path": "C:/v/a.mp4", "name": "a.mp4"}
    assert out["lastVideo"] == {"video_id": "local_x", "name": "a.mp4"}
    # The model only answered: the chip is back for the next message.
    assert out["attached"] == "C:/v/a.mp4"


def test_the_same_video_again_says_it_is_already_in_the_queue(tmp_path):
    out = _run(tmp_path, """
      chat.resetChat()
      const sent = { path: 'C:/v/a.mp4', name: 'a $& b.mp4', seconds: 150, width: 0, height: 0, checking: false }
      m.takeOutcome('l1', sent, { state: 'inqueue', name: 'a $& b.mp4', seconds: 150, job_id: 4, video_id: 'local_x' })
      return { lines: m.runStatusLines(), runs: chat.chatState().runs.length }
    """)
    assert out == {"lines": ["a $& b.mp4 is already in the queue."], "runs": 0}


def _stopped(job: dict, after: str = "") -> str:
    """A queued run of job 4, stopped once; the engine's record is `job`."""
    return """
      chat.resetChat()
      const stopped = []
      let job = JOB
      m.configureAttach({ fetchJob: async () => job,
                          countShorts: async () => 2,
                          stopJob: async (run) => { stopped.push([run.jobId, run.status]) } })
      const sent = { path: 'C:/v/a.mp4', name: 'a.mp4', seconds: 150, width: 0, height: 0, checking: false }
      m.takeOutcome('l1', sent, { state: 'queued', name: 'a.mp4', seconds: 150, job_id: 4, video_id: 'local_x' })
      await m.stopRun(4)
      const asked = { lines: m.runStatusLines(), finished: chat.chatState().runs[0].finished }
    """.replace("JOB", json.dumps(job)) + after + """
      m.stopPoll()
      const run = chat.chatState().runs[0]
      return { stopped, asked, lines: m.runStatusLines(), finished: run.finished, status: run.status }
    """


def test_stop_says_stopped_only_when_the_job_ends_cancelled(tmp_path):
    # The 200 only asks: the line waits for the job's real end.
    out = _run(tmp_path, _stopped({"status": "running"}, """
      job = { status: 'cancelled' }
      await m.pollOnce()
      m.onJobEvent({ type: 'job', job_id: 4, status: 'done', clips: 2 })  // late, changes nothing
    """))
    assert out["stopped"] == [[4, "queued"]]
    assert out["asked"]["finished"] is False
    assert "The run stopped." not in out["asked"]["lines"]
    assert out["lines"] == ["The run stopped."] and out["finished"] is True and out["status"] == "cancelled"


def test_a_stop_the_run_outlived_ends_with_its_normal_line(tmp_path):
    # A run that finished anyway says what it made, never "The run stopped."
    out = _run(tmp_path, _stopped({"status": "running"}, """
      m.onJobEvent({ type: 'job', job_id: 4, status: 'done', clips: 2, video_id: 'local_x' })
      await new Promise((r) => setTimeout(r, 0))
    """))
    assert out["lines"] == ["Made 2 Shorts from a 3-minute video."] and out["status"] == "done"


def test_a_stop_that_took_the_job_out_of_the_queue_says_so(tmp_path):
    out = _run(tmp_path, """
      chat.resetChat()
      m.configureAttach({ fetchJob: async () => { throw new Error('404 /jobs/4: no such job') },
                          stopJob: async () => {} })
      const sent = { path: 'C:/v/a.mp4', name: 'a.mp4', seconds: 150, width: 0, height: 0, checking: false }
      m.takeOutcome('l1', sent, { state: 'queued', name: 'a.mp4', seconds: 150, job_id: 4, video_id: 'local_x' })
      await m.stopRun(4)
      m.stopPoll()
      return { lines: m.runStatusLines(), finished: chat.chatState().runs[0].finished }
    """)
    assert out == {"lines": ["The run stopped. The video is no longer in the queue."], "finished": True}


def test_a_stop_that_fails_says_where_to_cancel(tmp_path):
    out = _run(tmp_path, """
      chat.resetChat()
      m.configureAttach({ fetchJob: async () => ({ status: 'running' }),
                          stopJob: async () => { throw new Error('500 /cancel: boom') } })
      const sent = { path: 'C:/v/a.mp4', name: 'a.mp4', seconds: 150, width: 0, height: 0, checking: false }
      m.takeOutcome('l1', sent, { state: 'queued', name: 'a.mp4', seconds: 150, job_id: 4, video_id: 'local_x' })
      await m.stopRun(4)
      m.stopPoll()
      return { lines: m.runStatusLines(), finished: chat.chatState().runs[0].finished }
    """)
    assert out == {"lines": ["Could not stop the run. The Queue page can cancel it."], "finished": False}


def test_every_unfinished_run_line_has_a_stop_button():
    src = _src(COMPONENTS / "Assistant.tsx")
    at = src.index("{t('Stop')}")
    block = src[src.rindex("<button", 0, at):at]
    assert "aria-label={t('Stop the run for {name}')" in block
    assert "stopRun(live.jobId)" in block and 'type="button"' in block
    assert "!r.finished" in src[src.rindex("const live", 0, at):at]
    panel = _src(COMPONENTS / "AssistantPanel.tsx")
    stop = panel[panel.index("stopJob:"):panel.index("tr: t")]
    # The line can still say "waiting" after the worker took the job: a
    # refused removal (409) goes on to Cancel instead of being lost.
    assert "api.deleteJob(run.jobId).then(" in stop and "() => false" in stop
    assert "api.cancelProcessing(run.videoId" in stop and "throw" not in stop


def test_opening_in_the_editor_says_how_it_went(tmp_path):
    out = _run(tmp_path, """
      chat.resetChat()
      await m.openEditorLine('e1', 'a.mp4', async () => '')
      await m.openEditorLine('e2', 'b.mp4', async () => 'The editor could not start.')
      return m.runStatusLines()
    """)
    assert out == ["Opened a.mp4 in Clips Kitty Editor.", "Could not open it in the editor. The editor could not start."]


# ---- the components, as source --------------------------------------------------------


def test_the_input_row_has_fire_kittys_labels():
    src = _src(COMPONENTS / "Assistant.tsx")
    for needle in (
        "aria-label={t('Attach a video')}",
        "title={t('Attach a video')}",
        "aria-label={t('Attached video')}",
        "aria-label={t('Remove the attached video')}",
        "t('Say what to do with it, or press Send to clip it')",
        'data-testid="chat-run-status" role="status"',
        "t('Clip this video')",
        "t('It stays on your PC. Nothing is uploaded.')",
        "t('Make clips again')",
        "t('Choose a video for AI Chat')",
    ):
        assert needle in src, needle
    # Ask sends with no words while a video is attached (it means "Clip this video").
    assert "disabled={busy || unpicked || (!input.trim() && !attached) || Boolean(attached?.checking)}" in src
    # The paperclip uses the existing native dialog; there is no file input.
    assert "window.studio.pickVideoFile(" in src and 'type="file"' not in src


def test_the_panel_takes_drops_by_path_never_by_upload():
    panel = _src(COMPONENTS / "AssistantPanel.tsx")
    for needle in ("onDragEnter=", "onDragOver=", "onDragLeave=", "onDrop={onFileDrop}", "data-chat-drop-target",
                   "window.studio.pathForFile", "t('Drop a video to attach it')",
                   "t('Wait for AI Chat to answer first.')",
                   "t('One video per message. The first one is attached.')", "useEvents(onJobEvent)"):
        assert needle in panel, needle
    for src in (panel, _src(COMPONENTS / "Assistant.tsx"), _src(LIB / "chatAttach.ts")):
        assert not re.search(r"\bfile\.path\b|\bf\.path\b", src)
    preload = _src(UI / "preload" / "index.ts")
    assert "webUtils.getPathForFile(file)" in preload and "pathForFile:" in preload


def test_nothing_hosted_reaches_the_desktop_chat():
    for path in (COMPONENTS / "Assistant.tsx", COMPONENTS / "AssistantPanel.tsx", LIB / "chatAttach.ts"):
        src = _src(path)
        for word in ("hosted/", "chatRun", "hostedChat", "firebase", "Firebase", "AppCheck", "appCheck"):
            assert word not in src.replace("hosted/chatRun.ts there", ""), (path.name, word)


def test_a_file_dropped_elsewhere_never_replaces_the_app():
    entry = _src(UI / "renderer" / "src" / "main.tsx")
    assert "for (const type of ['dragover', 'drop'] as const)" in entry
    assert "e.preventDefault()" in entry and "stopPropagation()" not in entry
    # What the panel already took is left alone.
    assert "if (e.defaultPrevented ||" in entry
    main = _src(UI / "main" / "index.ts")
    assert "win.webContents.on('will-navigate', (e, url) => {\n    if (url !== win.webContents.getURL()) e.preventDefault()" in main


def test_the_run_line_goes_under_the_reply_that_came_with_it(tmp_path):
    """bb X1: "The run stopped." sat above "I'll let you know when it's done",
    which then read as the newest word. The line is moved under the reply."""
    out = _run(tmp_path, """
      chat.resetChat()
      const add = (turn) => chat.updateChat((now) => ({ turns: [...now.turns, turn] }))
      add({ role: 'user', text: 'make shorts (a.mp4)' })
      m.sayRunStatus('l1', 'Getting a.mp4 ready…')
      add({ role: 'assistant', text: 'Queued as job 8.' })
      m.runStatusLast('l1')
      m.runStatusLast('l1')
      m.runStatusLast('missing')
      return chat.chatState().turns.map((t) => t.text)
    """)
    assert out == ["make shorts (a.mp4)", "Queued as job 8.", "Getting a.mp4 ready…"]


def test_the_panel_moves_the_line_under_the_reply():
    src = _src(COMPONENTS / "Assistant.tsx")
    at = src.index("addTurn({ role: 'assistant', text: plainReply(res.reply)")
    assert "if (video) runStatusLast(line)" in src[at:at + 200]
