"""The voice-over tool's routes (server/voiceover_api.py), end to end with
each of the four voices: the built-in voice (stood in for: no model files),
Voicebox and VoiceStudio (stand-in servers on loopback), ElevenLabs and
OpenRouter (stand-ins with a made-up key).

- the editor shows the project: the voice-over goes in through the live
  bridge as ONE kittyPatch (kind "voiceover");
- it does not: through a headless editor (the stand-in DocEditor);
- a closed voice app, a missing or refused ElevenLabs key, an open editor
  window: said in plain words, nothing added, no file left behind;
- redo one line; the MCP tool's route by clip id; a clip with no editor
  project is refused, never given a new one.
"""

from __future__ import annotations

import copy
import json
import wave
from pathlib import Path

import pytest
from fakes.doc_editor import DocEditor, apply_patch, view_of, write_project
from voice_fakes import EL_KEY, closed_port, elevenlabs, openai_server, voicebox

from kitty_editor import doc, live, ops, registry

LINES = "Welcome back.\nThis is the second line.\nAnd that is all."
SECRET = "pane-session-secret-for-tests"


def _tab():
    return {"id": "tl1", "name": "Timeline 1", "video": {"width": 1080, "height": 1920, "rateNum": 60, "rateDen": 1},
            "tracks": [{"id": "T1", "kittyRole": "picture"}, {"id": "T2", "kittyCaptions": True}],
            "clips": [{"id": "c1", "kind": "video", "mediaId": "m1", "trackId": "T1", "start": 0.0, "duration": 30.0,
                       "sourceStart": 0.0, "speed": 1.0, "kittyRole": "picture"},
                      {"id": "c2", "kind": "text", "trackId": "T2", "start": 20.0, "duration": 1.5, "offsetY": 0.3,
                       "text": {"content": "own caption", "fontFamily": "Montserrat"}},
                      {"id": "c3", "kind": "text", "trackId": "T2", "start": 22.0, "duration": 1.5, "offsetY": 0.3,
                       "text": {"content": "another one", "fontFamily": "Montserrat"}}]}


class Data:
    def __init__(self, root: Path):
        self.data_dir = root / "data"
        self.data_dir.mkdir(parents=True)
        self.project_id = registry.new_id()
        self.home = registry.root(self.data_dir) / self.project_id
        self.project_dir = self.home / "p" / "Clip"
        self.project_dir.mkdir(parents=True)
        (self.home / "media").mkdir()
        write_project(self.project_dir, {"name": "Clip", "media": [{"id": "m1", "path": str(self.home / "media" / "c.mp4"),
                                                                    "kind": "video", "duration": 30.0}],
                                         "timelines": [_tab()], "activeTimelineId": "tl1", "video": _tab()["video"]})
        registry.save(self.data_dir, {
            "schema": 1, "id": self.project_id, "name": "Clip", "kind": "clip", "state": "ready", "progress": 1.0,
            "message": "", "created_at": registry.now(), "last_opened_at": registry.now(),
            "canvas": {"width": 1080, "height": 1920, "fps_num": 60, "fps_den": 1}, "shape": "9:16",
            "project_dir": str(self.project_dir), "export_dir": str(self.home / "out"), "export_name": "Clip",
            "clip": {"id": 7, "video_id": "vid1", "start_s": 10.0, "end_s": 40.0, "file": "", "file_stamp": None},
            "notes": [], "exports": [], "source_timeline": "tl1"})


class LiveBridge:
    """The editor's window, as the live bridge reaches it: the project's
    document held in memory, one kittyPatch at a time (the stand-in's patch
    applier). `window`: a refusal code for ready()."""

    def __init__(self, data: Data, window: str = ""):
        self.data, self.window = data, window
        self.document = doc.load(data.project_dir)
        self.rev = 1
        self.playhead = 6.5
        self.patches: list[tuple[str, dict]] = []

    def shown(self, project_id):
        return project_id == self.data.project_id

    def ready(self, project_id, path, timeout=5.0):
        if self.window:
            raise live.Refused(self.window, detail="the export window is open")

    def read(self, project_id, path, *, document=True, timeout=5.0):
        if not document:
            return live.Snapshot(document=None, rev=self.rev, playhead=self.playhead)
        return live.Snapshot(document=doc.view(self.document), rev=self.rev, raw=copy.deepcopy(self.document),
                             playhead=self.playhead)

    def apply(self, project_id, path, command, *, rev, timeout=15.0):
        n = iter(range(7000, 99000))
        self.document = apply_patch(self.document, command, lambda p: f"{p}{next(n)}")
        self.patches.append((path, command))
        self.rev += 1
        return live.Applied(rev_before=rev, rev_after=self.rev)

    def view(self):
        return doc.view(self.document)


@pytest.fixture
def env(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from core import binaries
    from kitty_editor import build
    from server import voiceover_api
    from voice import align
    from voice.engines import elevenlabs as el
    from voice.engines import kokoro, piper

    monkeypatch.setenv("CLIPS_STUDIO_VOICEBOX_URL", f"http://127.0.0.1:{closed_port()}")
    studio = tmp_path / "no-voicestudio"
    studio.mkdir()
    (studio / "backend.json").write_text(json.dumps({"schema": 1, "url": f"http://127.0.0.1:{closed_port()}"}),
                                         encoding="utf-8")
    monkeypatch.setenv("VOICESTUDIO_USER_DATA", str(studio))
    monkeypatch.setattr(el, "_sleep", lambda s: None)
    el._forget()
    spoken = []

    def kokoro_speak(text, language, voice_name, out, speed=1.0, seed=None, timed=None):
        spoken.append(("kokoro", text, speed))
        out.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(b"\x00\x10" * int(24000 * 0.07 * len(text)))
        return 24000

    monkeypatch.setattr(kokoro, "readiness", lambda: (True, ""))
    monkeypatch.setattr(kokoro, "speak", kokoro_speak)
    monkeypatch.setattr(piper, "installed", lambda: True)
    whisper = []

    def fake_words(wav_path, text, **k):
        whisper.append(text)
        assert k.get("online") is None
        from voice import wav as wavs

        return align.snap(text, [], wavs.info(wav_path)[1])

    monkeypatch.setattr(align, "words", fake_words)
    data = Data(tmp_path)
    editor = DocEditor()
    monkeypatch.setattr(build, "open_session", editor)
    monkeypatch.setattr(binaries, "editor_exe", lambda: "the-editor")

    class DB:
        def get_clip(self, clip_id):
            return {"id": 7, "path": ""} if clip_id in (7, 8) else None

        def close(self):
            pass

    events = []

    class Broadcaster:
        def publish(self, event):
            events.append(event)

    app = FastAPI()
    voiceover_api.install(app, config={"captions": {"words_per_caption": 3}}, db=DB, data_dir=data.data_dir,
                          broadcaster=Broadcaster(), session_secret=SECRET)

    class Env:
        pass

    e = Env()
    # `client` is the editor's own pane (it sends the session header);
    # `bare` is any other app on this PC.
    from plugins import session

    e.app, e.client, e.data, e.spoken, e.whisper, e.editor, e.events = (
        app, TestClient(app, headers={session.HEADER: SECRET}), data, spoken, whisper, editor, events)
    e.bare = TestClient(app)
    return e


def _voice_items(view, part=None):
    tl = view["timelines"][0]
    return [c for c in tl["clips"] if isinstance(c.get("kittyVoice"), dict)
            and (part is None or c["kittyVoice"]["part"] == part)]


def _no_files_left(env):
    folder = registry.folder(env.data.data_dir, env.data.project_id) / "voiceover"
    return not folder.exists() or not list(folder.iterdir())


# ---- the four voices ---------------------------------------------------------------------------------

def test_the_built_in_voice_makes_a_voice_over_in_the_shown_editor_as_one_undo_step(env):
    bridge = LiveBridge(env.data)
    env.app.state.live_bridge = bridge
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover",
                        json={"script": LINES, "start": 2.0, "progress_id": "page-1"})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["applied"] == "live" and got["engine"] == "kokoro" and got["engine_name"] == "the built-in voice"
    assert [line["text"] for line in got["lines"]] == LINES.splitlines()
    assert len(bridge.patches) == 1                              # ONE kittyPatch: one undo step
    (_path, command), = bridge.patches
    ops.check(command, kind="voiceover", roots=live.roots_of(env.data.data_dir, env.data.project_id))
    view = bridge.view()
    sounds = _voice_items(view, "sound")
    assert [round(c["start"], 3) for c in sounds] == [line["start"] for line in got["lines"]]
    assert _voice_items(view, "caption")
    # The WAVs live in the project's own folder.
    for record in bridge.document["media"].values():
        if record["path"].endswith(".wav"):
            assert Path(record["path"]).parent == registry.folder(env.data.data_dir, env.data.project_id) / "voiceover"
    assert env.whisper == LINES.splitlines()                     # timed by this PC's Whisper, online None
    assert env.client.get("/editor/voiceover/progress?run=page-1").json()["finished"] is True
    assert env.events[-1]["type"] == "editor_voiceover"
    assert env.editor.calls == []                                # no headless editor


def test_without_the_editor_showing_it_the_saved_project_gets_it(env):
    got = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "Saved one."}).json()
    assert got["applied"] == "saved"
    assert "edit_apply" in env.editor.calls
    assert len(_voice_items(view_of(env.data.project_dir), "sound")) == 1


def test_voicebox_makes_a_voice_over_and_a_closed_voicebox_says_so(env, monkeypatch):
    from voice import settings as voice_settings

    env.app.state.live_bridge = LiveBridge(env.data)
    voice_settings.update(env.data.data_dir, engine="voicebox", fallback_to_builtin=True)
    with voicebox() as fake:
        monkeypatch.setenv("CLIPS_STUDIO_VOICEBOX_URL", fake.base)
        got = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "From Voicebox."}).json()
        assert got["engine"] == "voicebox" and got["engine_name"] == "Voicebox"
        assert fake.bodies("/generate/stream")[0]["text"] == "From Voicebox."
    before = env.app.state.live_bridge.view()
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "Closed now."})
    assert r.status_code == 409 and r.json()["detail"] == {"message": "Open Voicebox to use it.", "code": "not_running"}
    assert env.app.state.live_bridge.view() == before and env.spoken == []       # never the built-in voice


def test_voicestudio_makes_a_voice_over_and_a_closed_one_says_so(env, monkeypatch, tmp_path):
    from voice import settings as voice_settings

    env.app.state.live_bridge = LiveBridge(env.data)
    voice_settings.update(env.data.data_dir, engine="voicestudio", fallback_to_builtin=True)
    with openai_server() as fake:
        open_studio = tmp_path / "voicestudio-open"
        open_studio.mkdir()
        (open_studio / "backend.json").write_text(json.dumps({"schema": 1, "url": fake.base}), encoding="utf-8")
        monkeypatch.setenv("VOICESTUDIO_USER_DATA", str(open_studio))
        got = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "From VoiceStudio."}).json()
        assert got["engine"] == "voicestudio"
        assert fake.bodies("/v1/audio/speech")[0]["input"] == "From VoiceStudio."
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "Closed now."})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_running"
    assert "VoiceStudio" in r.json()["detail"]["message"] and env.spoken == []


def test_elevenlabs_makes_a_voice_over_with_its_own_word_times(env, monkeypatch):
    from voice import settings as voice_settings
    from voice.engines import elevenlabs as el

    bridge = LiveBridge(env.data)
    env.app.state.live_bridge = bridge
    with elevenlabs() as fake:
        monkeypatch.setenv(el.ENV_URL, fake.base)
        el.save_key(env.data.data_dir, EL_KEY)
        voice_settings.update(env.data.data_dir, engine="elevenlabs")
        got = env.client.post(f"/editor/{env.data.project_id}/voiceover",
                              json={"script": "One two three four.\nFive.", "speed": 1.6}).json()
        bodies = fake.bodies("/v1/text-to-speech/v-rachel/with-timestamps")
    assert got["engine"] == "elevenlabs" and got["voice"] == "elevenlabs:v-rachel" and got["voice_name"] == "Rachel"
    assert got["speed"] == 1.2 and got["notes"][0] == "ElevenLabs speaks between 0.7x and 1.2x, so 1.2x was used."
    assert [b["text"] for b in bodies] == ["One two three four.", "Five."]
    assert bodies[0]["next_text"] == "Five." and bodies[1]["previous_text"] == "One two three four."
    assert env.whisper == []                                     # ElevenLabs' own times: no Whisper
    captions = _voice_items(bridge.view(), "caption")
    first = min(captions, key=lambda c: c["start"])
    assert first["text"]["content"] == "One two three"
    # The stand-in says each character takes 0.06 s: "four." starts at 14 * 0.06 s.
    second = sorted(captions, key=lambda c: c["start"])[1]
    assert second["text"]["content"] == "four." and abs(second["start"] - (got["start"] + 14 * 0.06)) < 0.0011
    assert EL_KEY not in json.dumps(got)


@pytest.mark.parametrize("key,status,code", [(None, 409, "no_key"), ("bad-key-000000000", 400, "bad_key"),
                                             ("no-credits-000000", 402, "no_credits"),
                                             ("busy-000000000000", 429, "limited")])
def test_an_elevenlabs_key_problem_says_so_and_adds_nothing(env, monkeypatch, key, status, code):
    from voice import settings as voice_settings
    from voice.engines import elevenlabs as el

    bridge = LiveBridge(env.data)
    env.app.state.live_bridge = bridge
    voice_settings.update(env.data.data_dir, engine="elevenlabs", fallback_to_builtin=True)
    with elevenlabs() as fake:
        monkeypatch.setenv(el.ENV_URL, fake.base)
        if key:
            el.save_key(env.data.data_dir, key)
        r = env.client.post(f"/editor/{env.data.project_id}/voiceover",
                            json={"script": LINES, "voice": "elevenlabs:v-rachel"})
    assert (r.status_code, r.json()["detail"]["code"]) == (status, code)
    assert bridge.patches == [] and env.spoken == [] and _no_files_left(env)
    assert not key or key not in r.text


# ---- refusals ------------------------------------------------------------------------------------------

def test_an_open_editor_window_is_said_before_anything_is_spoken(env):
    env.app.state.live_bridge = LiveBridge(env.data, window="sheet")
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": LINES})
    assert r.status_code == 409 and "Close the" in r.json()["detail"]["message"]
    assert env.spoken == []


def test_a_blank_script_or_an_unknown_project_is_refused(env):
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": " \n "})
    assert r.status_code == 400 and r.json()["detail"]["message"] == "Type at least one line first."
    assert env.client.post(f"/editor/{registry.new_id()}/voiceover", json={"script": "x"}).status_code == 404


def test_a_web_page_is_refused(env):
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "x"},
                        headers={"Origin": "https://example.com"})
    assert r.status_code == 403 and env.spoken == []


def test_a_voice_named_by_its_name_is_found_and_an_unknown_one_gets_close_names(env, monkeypatch):
    from voice.engines import kokoro, piper

    monkeypatch.setattr(piper, "voices", lambda language, voices_dir: [])

    monkeypatch.setattr(kokoro, "voices", lambda language=None: [
        {"id": "kokoro:af_heart", "voice": "af_heart", "name": "Heart", "country": "", "quality": "",
         "language": "en", "engine": "kokoro", "commercial_ok": True}])
    env.app.state.live_bridge = LiveBridge(env.data)
    got = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "Hi.", "voice": "heart"}).json()
    assert got["voice"] == "kokoro:af_heart" and got["voice_name"] == "Heart"
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "Hi.", "voice": "Hearth"})
    assert r.status_code == 400 and r.json()["detail"]["message"] == \
        'There is no voice called "Hearth". Voices that come close: Heart.'


# ---- redo one line, and listing -----------------------------------------------------------------------

def test_redo_one_line_and_list_the_lines(env):
    bridge = LiveBridge(env.data)
    env.app.state.live_bridge = bridge
    made = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": LINES, "start": 1.0}).json()
    listed = env.client.get(f"/editor/{env.data.project_id}/voiceover").json()["lines"]
    assert [x["line"] for x in listed] == [x["line"] for x in made["lines"]]
    second = listed[1]
    caption = next(c for c in _voice_items(bridge.view(), "caption") if c["kittyVoice"]["line"] == second["line"])
    picked = env.client.get(f"/editor/{env.data.project_id}/voiceover?item={caption['id']}").json()["line"]
    assert picked["line"] == second["line"] and picked["text"] == "This is the second line."
    third_before = listed[2]["start"]
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover/{second['line']}/redo",
                        json={"text": "This is the second line, longer than it was before."})
    assert r.status_code == 200, r.text
    redo = r.json()
    assert redo["moved"] == 1 and redo["stopped"] is None and len(bridge.patches) == 2
    after = env.client.get(f"/editor/{env.data.project_id}/voiceover").json()["lines"]
    assert after[1]["item"] == second["item"] and after[1]["text"].endswith("before.")
    assert after[2]["start"] == pytest.approx(third_before + (after[1]["duration"] - second["duration"]), abs=0.002)
    assert after[0] == listed[0]


def test_redo_of_a_line_that_is_gone_says_so(env):
    env.app.state.live_bridge = LiveBridge(env.data)
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover/{'0' * 32}/redo", json={"text": "x"})
    assert r.status_code == 404 and r.json()["detail"]["message"] == "That voice-over line is no longer in the project."


# ---- the MCP tool's route ------------------------------------------------------------------------------

def test_the_clip_route_finds_the_clips_project_and_redoes_by_line(env):
    bridge = LiveBridge(env.data)
    env.app.state.live_bridge = bridge
    got = env.client.post("/clips/7/voiceover", json={"script": LINES}).json()
    assert got["project_id"] == env.data.project_id and got["clip_id"] == 7 and got["clip_title"] == "Clip"
    line = got["lines"][0]["line"]
    again = env.client.post("/clips/7/voiceover", json={"script": "Welcome back, everyone.", "line": line}).json()
    assert again["line"] == line and again["text"] == "Welcome back, everyone."


def test_a_clip_with_no_editor_project_is_refused_never_given_one(env):
    r = env.client.post("/clips/8/voiceover", json={"script": LINES})
    assert r.status_code == 409 and r.json()["detail"]["message"].startswith("This clip has no editor project yet.")
    assert env.spoken == []
    assert env.client.post("/clips/99/voiceover", json={"script": LINES}).status_code == 404


def test_with_no_start_it_begins_at_the_editors_playhead(env):
    env.app.state.live_bridge = LiveBridge(env.data)
    got = env.client.post("/clips/7/voiceover", json={"script": "At the playhead."}).json()
    assert got["start"] == 6.5 and got["lines"][0]["start"] == 6.5
    shut = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "Saved, no playhead."})
    assert shut.json()["start"] == 6.5          # still shown: its playhead
    env.app.state.live_bridge = None
    assert env.client.post(f"/editor/{env.data.project_id}/voiceover",
                           json={"script": "Not shown."}).json()["start"] == 0.0


# ---- fix round 1 -----------------------------------------------------------------------------------------

def test_a_redo_by_clip_with_no_language_keeps_the_lines_own(env, monkeypatch):
    from voice.engines import kokoro

    monkeypatch.setattr(kokoro, "speaks", lambda language: language in ("en", "es"))
    env.app.state.live_bridge = LiveBridge(env.data)
    made = env.client.post("/clips/7/voiceover", json={"script": "Hola a todos.", "language": "es",
                                                      "voice": "kokoro:ef_dora"}).json()
    assert made["language"] == "es"
    line = made["lines"][0]["line"]
    again = env.client.post("/clips/7/voiceover", json={"script": "Hola otra vez.", "line": line})
    assert again.status_code == 200, again.text
    listed = env.client.get(f"/editor/{env.data.project_id}/voiceover").json()["lines"]
    assert listed[0]["language"] == "es" and listed[0]["voice"] == "kokoro:ef_dora"
    # A make by clip with no language is English, as before.
    assert env.client.post("/clips/7/voiceover", json={"script": "Hello."}).json()["language"] == "en"


def test_the_pane_never_gets_the_built_in_voices_for_a_closed_voice_app(env):
    import voice
    from voice import settings as voice_settings

    env.app.state.live_bridge = LiveBridge(env.data)
    voice_settings.update(env.data.data_dir, engine="voicebox", fallback_to_builtin=True)
    loose = voice.voices(env.data.data_dir, "en", "voicebox")
    strict = voice.voices(env.data.data_dir, "en", "voicebox", strict=True)
    assert loose["voices"] and strict["voices"] == [] and strict["default"] is None
    assert strict["message"] == "Open Voicebox to use it."
    # A built-in voice sent with the pane's engine (Voicebox) is refused, never spoken.
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover",
                        json={"script": "Hi.", "voice": "kokoro:af_heart", "engine": "voicebox"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "wrong_engine"
    # A voice named by its name looks only at the closed app: it says so.
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "Hi.", "voice": "Heart"})
    assert r.status_code == 409 and r.json()["detail"]["message"] == "Open Voicebox to use it."
    assert env.spoken == [] and env.app.state.live_bridge.patches == []


def test_apps_use_elevenlabs_only_when_chosen_capped_and_said(env, monkeypatch):
    from server import voiceover_api
    from voice import settings as voice_settings
    from voice.engines import elevenlabs as el

    env.app.state.live_bridge = LiveBridge(env.data)
    with elevenlabs() as fake:
        monkeypatch.setenv(el.ENV_URL, fake.base)
        el.save_key(env.data.data_dir, EL_KEY)
        # Settings say the built-in voice: an app can't pick ElevenLabs by id.
        r = env.client.post("/clips/7/voiceover", json={"script": "Paid?", "voice": "elevenlabs:v-rachel"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_chosen"
        r = env.client.post(f"/editor/{env.data.project_id}/voiceover",
                            json={"script": "Paid?", "voice": "elevenlabs:v-rachel", "agent": True})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_chosen"
        voice_settings.update(env.data.data_dir, engine="elevenlabs")
        long = "\n".join(["word " * 600] * 2)
        r = env.client.post("/clips/7/voiceover", json={"script": long})
        assert r.status_code == 400 and r.json()["detail"]["code"] == "too_long"
        assert fake.bodies("/v1/text-to-speech/v-rachel/with-timestamps") == []
        got = env.client.post("/clips/7/voiceover", json={"script": "One two.\nThree."}).json()
        assert got["characters"] == len("One two.") + len("Three.")
        assert voiceover_api.PAID_CHARS.format(n="14") in got["notes"]
        # The pane itself is not capped, and says what it sent too.
        pane = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": long}).json()
        assert pane["characters"] > voiceover_api.AGENT_PAID_CHARS


def test_a_failure_part_way_keeps_the_lines_already_spoken_for_the_next_try(env, monkeypatch):
    from server import voiceover_api
    from voice.base import VoiceError
    from voice.engines import kokoro

    env.app.state.live_bridge = LiveBridge(env.data)
    real = kokoro.speak
    fail = {"on": True}

    def flaky(text, language, voice_name, out, speed=1.0, seed=None, timed=None):
        if fail["on"] and text == "This is the second line.":
            raise VoiceError("The voice stopped.", "failed")
        return real(text, language, voice_name, out, speed=speed, seed=seed, timed=timed)

    monkeypatch.setattr(kokoro, "speak", flaky)
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": LINES})
    assert r.status_code >= 400 and env.app.state.live_bridge.patches == []
    folder = registry.folder(env.data.data_dir, env.data.project_id) / "voiceover"
    kept = json.loads((folder / voiceover_api.TAKES_FILE).read_text(encoding="utf-8"))
    assert len(kept) == 1 and len(list(folder.glob("*.wav"))) == 1
    fail["on"] = False
    before = len(env.spoken)
    got = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": LINES}).json()
    assert [s[1] for s in env.spoken[before:]] == LINES.splitlines()[1:]     # line 1 not spoken again
    assert voiceover_api.REUSED.format(n=1) in got["notes"]
    assert not (folder / voiceover_api.TAKES_FILE).exists()                   # used: no longer kept
    assert len(list(folder.glob("*.wav"))) == 3


def test_a_saved_project_that_cant_be_opened_is_said_before_anything_is_spoken(env):
    for f in env.data.project_dir.iterdir():
        f.unlink()
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": LINES})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "damaged"
    assert env.spoken == [] and env.editor.calls == []


# ---- fix round 2 -----------------------------------------------------------------------------------------

def test_an_ask_without_the_session_header_is_an_apps_ask_whatever_it_says(env, monkeypatch):
    from voice.engines import elevenlabs as el

    env.app.state.live_bridge = LiveBridge(env.data)
    with elevenlabs() as fake:
        monkeypatch.setenv(el.ENV_URL, fake.base)
        el.save_key(env.data.data_dir, EL_KEY)
        # Settings say the built-in voice: without the pane's header, agent
        # false does not unlock ElevenLabs, for a make or a redo.
        r = env.bare.post(f"/editor/{env.data.project_id}/voiceover",
                          json={"script": "Paid?", "voice": "elevenlabs:v-rachel", "agent": False})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_chosen"
        made = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "Free one."}).json()
        line = made["lines"][0]["line"]
        r = env.bare.post(f"/editor/{env.data.project_id}/voiceover/{line}/redo",
                          json={"text": "Paid?", "voice": "elevenlabs:v-rachel"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_chosen"
        assert fake.bodies("/v1/text-to-speech/v-rachel/with-timestamps") == []
        # The pane (with the header) may.
        ok = env.client.post(f"/editor/{env.data.project_id}/voiceover",
                             json={"script": "Paid.", "voice": "elevenlabs:v-rachel"})
        assert ok.status_code == 200, ok.text
        assert ok.json()["engine"] == "elevenlabs"


def test_apps_have_an_hourly_elevenlabs_limit_across_calls(env, monkeypatch):
    from server import voiceover_api
    from voice import settings as voice_settings
    from voice.engines import elevenlabs as el

    monkeypatch.setattr(voiceover_api, "AGENT_PAID_HOUR", 30)
    env.app.state.live_bridge = LiveBridge(env.data)
    with elevenlabs() as fake:
        monkeypatch.setenv(el.ENV_URL, fake.base)
        el.save_key(env.data.data_dir, EL_KEY)
        voice_settings.update(env.data.data_dir, engine="elevenlabs")
        first = env.bare.post("/clips/7/voiceover", json={"script": "Twenty characters ok"})
        assert first.status_code == 200, first.text
        sent = len(fake.bodies("/v1/text-to-speech/v-rachel/with-timestamps"))
        r = env.bare.post("/clips/7/voiceover", json={"script": "Another twenty chars"})
        assert r.status_code == 429 and r.json()["detail"]["code"] == "hour_full"
        assert "20 in the last hour" in r.json()["detail"]["message"]
        assert len(fake.bodies("/v1/text-to-speech/v-rachel/with-timestamps")) == sent
        # The person's own pane is not held to it.
        assert env.client.post(f"/editor/{env.data.project_id}/voiceover",
                               json={"script": "Another twenty chars"}).status_code == 200


def test_a_redo_by_clip_keeps_to_the_line_limit_and_takes_speed_one(env):
    from kitty_editor import voiceover

    env.app.state.live_bridge = LiveBridge(env.data)
    made = env.client.post("/clips/7/voiceover", json={"script": "Quick.", "speed": 1.2}).json()
    line = made["lines"][0]["line"]
    r = env.client.post("/clips/7/voiceover", json={"script": "x" * (voiceover.LINE_MAX + 1), "line": line})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "too_long"
    kept = env.client.post("/clips/7/voiceover", json={"script": "Still quick.", "line": line})
    assert kept.status_code == 200
    assert env.spoken[-1] == ("kokoro", "Still quick.", 1.2)        # no speed: the line's own
    one = env.client.post("/clips/7/voiceover", json={"script": "Now plain.", "line": line, "speed": 1})
    assert one.status_code == 200
    assert env.spoken[-1] == ("kokoro", "Now plain.", 1.0)          # an explicit 1 is 1


def test_the_built_in_voice_gives_its_own_word_times_without_whisper(env, monkeypatch):
    from voice.engines import kokoro

    real = kokoro.speak

    def timed_speak(text, language, voice_name, out, speed=1.0, seed=None, timed=None):
        rate = real(text, language, voice_name, out, speed=speed, seed=seed)
        if timed is not None:
            n = len(text.split())
            from voice import wav as wavs

            length = wavs.info(out)[1]
            timed["words"] = [{"word": w, "start": length * k / n, "end": length * (k + 1) / n}
                              for k, w in enumerate(text.split())]
        return rate

    monkeypatch.setattr(kokoro, "speak", timed_speak)
    env.app.state.live_bridge = LiveBridge(env.data)
    got = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "Timed by the model."})
    assert got.status_code == 200, got.text
    assert env.whisper == []                                    # no Whisper for the built-in voice


# ---- fix round 3 ----------------------------------------------------------------------------------------

def test_apps_asking_at_the_same_time_cant_pass_the_hourly_limit(env, monkeypatch):
    """The characters are held before speaking: a second app's ask made
    while the first is still speaking sees them."""
    import threading

    from server import voiceover_api
    from voice import settings as voice_settings
    from voice.engines import elevenlabs as el

    monkeypatch.setattr(voiceover_api, "AGENT_PAID_HOUR", 30)
    env.app.state.live_bridge = LiveBridge(env.data)
    speaking, go_on = threading.Event(), threading.Event()
    real_speak = el.speak

    def slow_speak(*a, **k):
        speaking.set()
        assert go_on.wait(30)
        return real_speak(*a, **k)

    monkeypatch.setattr(el, "speak", slow_speak)
    with elevenlabs() as fake:
        monkeypatch.setenv(el.ENV_URL, fake.base)
        el.save_key(env.data.data_dir, EL_KEY)
        voice_settings.update(env.data.data_dir, engine="elevenlabs")
        answers = {}
        first = threading.Thread(target=lambda: answers.setdefault(
            "first", env.bare.post("/clips/7/voiceover", json={"script": "Twenty characters ok"})))
        first.start()
        assert speaking.wait(30)
        second = env.bare.post("/clips/7/voiceover", json={"script": "Another twenty chars"})
        go_on.set()
        first.join(60)
        assert answers["first"].status_code == 200, answers["first"].text
        assert second.status_code == 429 and second.json()["detail"]["code"] == "hour_full"
        assert "20 in the last hour" in second.json()["detail"]["message"]
        assert len(fake.bodies("/v1/text-to-speech/v-rachel/with-timestamps")) == 1


def test_a_held_budget_is_given_back_when_nothing_was_sent(env, monkeypatch):
    from server import voiceover_api
    from voice import settings as voice_settings
    from voice.engines import elevenlabs as el

    monkeypatch.setattr(voiceover_api, "AGENT_PAID_HOUR", 30)
    env.app.state.live_bridge = LiveBridge(env.data)
    with elevenlabs() as fake:
        monkeypatch.setenv(el.ENV_URL, fake.base)
        el.save_key(env.data.data_dir, "no-credits-000000")
        voice_settings.update(env.data.data_dir, engine="elevenlabs")
        r = env.bare.post("/clips/7/voiceover", json={"script": "Twenty characters ok", "voice": "elevenlabs:v-rachel"})
        assert r.status_code == 402
        el.save_key(env.data.data_dir, EL_KEY)
        ok = env.bare.post("/clips/7/voiceover", json={"script": "Another twenty chars", "voice": "elevenlabs:v-rachel"})
        assert ok.status_code == 200, ok.text


def test_voicebox_never_reports_a_speed_it_did_not_use(env, monkeypatch):
    from voice import settings as voice_settings

    env.app.state.live_bridge = LiveBridge(env.data)
    voice_settings.update(env.data.data_dir, engine="voicebox")
    with voicebox() as fake:
        monkeypatch.setenv("CLIPS_STUDIO_VOICEBOX_URL", fake.base)
        got = env.bare.post("/clips/7/voiceover", json={"script": "Fast please.", "speed": 1.5}).json()
        plain = env.bare.post("/clips/7/voiceover", json={"script": "Plain.", "speed": 1}).json()
    assert got["engine"] == "voicebox" and got["speed"] == 1.0
    assert "Voicebox has no speed setting, so it spoke at its usual speed (1x)." in got["notes"]
    assert plain["speed"] == 1.0 and not any("speed setting" in n for n in plain["notes"])


def test_each_spoken_line_is_levelled_in_its_own_file(env, monkeypatch):
    """ux:voice-2: a plain volume stopped at the take's peaks, about 6 LU
    under the clip's speech. Each take (whichever engine spoke it) is
    levelled in its own file, so its piece plays at volume 1."""
    from kitty_editor import sections

    levelled = []
    monkeypatch.setattr(sections, "level_speech", lambda path: levelled.append(Path(path).suffix) or True)
    monkeypatch.setattr(sections, "loudness_gain", lambda *a: pytest.fail("not measured for a volume"))
    bridge = LiveBridge(env.data)
    env.app.state.live_bridge = bridge
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": LINES, "start": 2.0})
    assert r.status_code == 200, r.text
    assert levelled == [".wav"] * len(LINES.splitlines())
    for c in _voice_items(bridge.view(), "sound"):
        assert "volume" not in c or c["volume"] == pytest.approx(1.0)


def test_each_spoken_line_is_brought_to_the_renders_loudness(env, monkeypatch):
    """bb:voice-1: a built-in line was about 10 LU under the clip's speech.
    A take that can't be levelled in its file gets the volume that brings
    it nearest on its piece; a kept take keeps it."""
    from kitty_editor import sections

    measured = []
    monkeypatch.setattr(sections, "level_speech", lambda path: False)
    monkeypatch.setattr(sections, "loudness_gain",
                        lambda path, start, length: measured.append((Path(path).suffix, start)) or 3.2)
    bridge = LiveBridge(env.data)
    env.app.state.live_bridge = bridge
    r = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": LINES, "start": 2.0})
    assert r.status_code == 200, r.text
    assert measured == [(".wav", 0.0)] * len(LINES.splitlines())
    for c in _voice_items(bridge.view(), "sound"):
        assert c["volume"] == pytest.approx(3.2)


# ---- ux:voice-2: an app's voice-over goes on the clip's own tab ------------------------------------

def test_an_apps_voice_over_goes_on_the_clips_own_tab_with_a_language_tab_showing(env):
    from kitty_editor import languages

    bridge = LiveBridge(env.data)
    env.app.state.live_bridge = bridge
    before = bridge.view()
    after = copy.deepcopy(before)
    n = iter(range(100))
    tab = languages._tab_for(after["timelines"][0], "es", {"c2": "subtítulo", "c3": "otro"},
                             lambda p: f"new:z{p}{next(n)}", set(), False)
    after["timelines"].append(tab)
    after["activeTimelineId"] = tab["id"]
    m = iter(range(5000, 6000))
    bridge.document = apply_patch(bridge.document, doc.patch(bridge.document, before, after), lambda p: f"{p}{next(m)}")
    spanish = bridge.view()["timelines"][1]["id"]
    assert bridge.view()["activeTimelineId"] == spanish
    got = env.bare.post("/clips/7/voiceover", json={"script": "An app asked for this."})
    assert got.status_code == 200, got.text
    answer = got.json()
    assert answer["own_tab"] is True and answer["switched"] is True
    view = bridge.view()
    assert view["activeTimelineId"] == "tl1"
    assert _voice_items(view, "sound"), "on the clip's own tab"
    assert not [c for c in view["timelines"][1]["clips"] if isinstance(c.get("kittyVoice"), dict)]
    assert len(bridge.patches) == 1, "one undo step"
    # A redo of that line by the app finds it there, whichever tab shows.
    line = answer["lines"][0]["line"]
    redo = env.bare.post("/clips/7/voiceover", json={"script": "Said again.", "line": line})
    assert redo.status_code == 200, redo.text


def test_the_panes_voice_over_stays_on_the_shown_tab(env):
    bridge = LiveBridge(env.data)
    env.app.state.live_bridge = bridge
    got = env.client.post(f"/editor/{env.data.project_id}/voiceover", json={"script": "From the pane.", "start": 1.0})
    assert got.status_code == 200, got.text
    assert got.json()["own_tab"] is False and got.json()["switched"] is False


# ---- OpenRouter ------------------------------------------------------------------------------------------

HEYGEN, FREE = "heygen/heygen-voice-1-turbo", "heygen/heygen-voice-1-turbo:free"
OR_SPEECH = "/api/v1/audio/speech"


@pytest.fixture
def router(env, monkeypatch):
    """The env with a stand-in OpenRouter, HeyGen's paid model chosen."""
    from voice_fakes import OR_KEY, openrouter, use_openrouter

    from llm.providers import keys
    from voice import settings as voice_settings

    env.app.state.live_bridge = LiveBridge(env.data)
    with openrouter() as fake:
        use_openrouter(monkeypatch, fake.base)
        keys.save_key(env.data.data_dir, "openrouter", OR_KEY)
        voice_settings.update(env.data.data_dir, engine="openrouter", openrouter_model=HEYGEN)
        env.fake = fake
        env.choose = lambda **k: voice_settings.update(env.data.data_dir, **k)
        yield env


def test_openrouter_makes_a_voice_over_with_its_own_word_times(router):
    got = router.client.post(f"/editor/{router.data.project_id}/voiceover", json={"script": LINES, "speed": 1.4}).json()
    assert got["engine"] == "openrouter" and got["voice"] == f"openrouter:{HEYGEN}|nadine"
    assert (got["voice_name"], got["engine_name"]) == ("Nadine", "HeyGen Voice Turbo on OpenRouter")
    assert got["speed"] == 1.0
    assert got["notes"][0] == "HeyGen Voice Turbo has no speed setting, so it spoke at its usual speed (1x)."
    assert got["characters"] == sum(len(x) for x in LINES.split("\n"))
    assert "This used less than 1 cent of your OpenRouter credit." in got["notes"]
    assert router.whisper == [] and router.spoken == []
    assert [b["input"] for b in router.fake.bodies(OR_SPEECH)] == LINES.split("\n")
    assert len(router.app.state.live_bridge.patches) == 1


def test_a_free_voice_over_says_free_its_requests_and_not_for_money(router):
    router.choose(openrouter_model=FREE)
    url = f"/editor/{router.data.project_id}/voiceover"
    got = router.client.post(url, json={"script": LINES}).json()
    n = len(LINES.split("\n"))
    assert len(router.fake.bodies(OR_SPEECH)) == n
    assert got["notes"][-1] == (f"Free. It used {n} of your free requests for today. "
                                "This voice is not for videos that earn money.")
    assert not any("your own account" in note or "credit" in note for note in got["notes"])
    redo = router.client.post(f"{url}/{got['lines'][0]['line']}/redo", json={"text": "Again."}).json()
    assert redo["notes"][-1].startswith("Free. It used 1 of your free requests for today.")


def test_a_paid_voice_over_says_about_how_many_cents(router, monkeypatch):
    from voice.engines import openrouter

    url = f"/editor/{router.data.project_id}/voiceover"

    def said(cost):
        monkeypatch.setattr(openrouter, "spent", lambda *_a: cost)
        return router.client.post(url, json={"script": "One line."}).json()["notes"][-1]

    assert said({"kind": "cents", "cents": 1}) == "This used about 1 cent of your OpenRouter credit."
    assert said({"kind": "cents", "cents": 12}) == "This used about 12 cents of your OpenRouter credit."
    assert said({"kind": "cents", "cents": 120}) == "This used about $1.20 of your OpenRouter credit."
    assert said({"kind": "unknown", "cents": None}) == "This sent 9 characters to OpenRouter, on your own account."


def test_a_maker_with_no_word_times_is_timed_on_this_pc(router):
    router.choose(openrouter_model="google/gemini-3.8-flash-tts")
    got = router.client.post(f"/editor/{router.data.project_id}/voiceover", json={"script": "One line."}).json()
    assert got["voice_name"] == "Kore" and router.whisper == ["One line."]


def test_a_line_of_another_maker_is_redone_in_its_own_voice_from_the_pane_only(router):
    pid = router.data.project_id
    line = router.client.post(f"/editor/{pid}/voiceover", json={"script": "First words."}).json()["lines"][0]["line"]
    router.choose(openrouter_model=FREE)
    (seen,) = router.client.get(f"/editor/{pid}/voiceover").json()["lines"]
    assert (seen["voice_name"], seen["maker"], seen["free"]) == ("Nadine", "HeyGen Voice Turbo", False)
    r = router.bare.post(f"/editor/{pid}/voiceover/{line}/redo", json={"text": "New words."})
    assert r.status_code == 409 and r.json()["detail"] == {
        "message": "That line uses HeyGen Voice Turbo, which is not your chosen voice maker in Settings > Voice. "
                   "Nothing was spoken.", "code": "not_chosen"}
    assert len(router.fake.bodies(OR_SPEECH)) == 1
    got = router.client.post(f"/editor/{pid}/voiceover/{line}/redo",
                             json={"text": "New words.", "voice": seen["voice"], "engine": "openrouter"}).json()
    assert got["voice"] == f"openrouter:{HEYGEN}|nadine"
    assert router.fake.bodies(OR_SPEECH)[-1]["model"] == HEYGEN


def test_apps_use_openrouter_only_when_chosen_and_only_the_chosen_maker(router, monkeypatch):
    from server import voiceover_api

    def ask(**body):
        r = router.bare.post("/clips/7/voiceover", json={"script": "Paid?", **body})
        return r.status_code, r.json()["detail"]["code"] if r.status_code != 200 else "", r

    router.choose(engine="builtin")
    assert ask(voice=f"openrouter:{HEYGEN}|bram")[:2] == (409, "not_chosen")
    router.choose(engine="openrouter")
    # A dearer maker than the one picked, named by its id.
    status, code, r = ask(voice="openrouter:elevenlabs/eleven-v3|george")
    assert (status, code) == (409, "not_chosen") and "ElevenLabs v3" in r.json()["detail"]["message"]
    status, code, r = ask(script="\n".join(["word " * 600] * 2))
    assert (status, code) == (400, "too_long") and "OpenRouter is paid" in r.json()["detail"]["message"]
    assert router.fake.bodies(OR_SPEECH) == []
    assert ask()[0] == 200
    monkeypatch.setattr(voiceover_api, "AGENT_PAID_HOUR", 8)
    assert ask()[:2] == (429, "hour_full")
    router.choose(openrouter_model=FREE)
    assert "This free voice has a daily limit" in ask()[2].json()["detail"]["message"]


def test_an_app_that_keeps_asking_after_failures_runs_into_its_limit(router, monkeypatch):
    """A failed request may have been billed: it counts for the hour."""
    from voice_fakes import or_error

    from server import voiceover_api

    monkeypatch.setattr(voiceover_api, "AGENT_PAID_HOUR", 30)
    router.fake.routes[("POST", OR_SPEECH)] = or_error(500, "Down.")
    first = router.bare.post("/clips/7/voiceover", json={"script": "Twenty characters ok"})
    assert first.status_code == 502, first.text
    assert router.bare.post("/clips/7/voiceover", json={"script": "Twenty characters ok"}).status_code == 429
    assert len(router.fake.bodies(OR_SPEECH)) == 1


@pytest.mark.parametrize("key,status,code", [("no-credits-00000", 402, "no_credits"), ("gone-0000000000", 409, "model_gone"),
                                             ("bad-key-12345678", 400, "bad_key"), ("", 409, "no_key")])
def test_an_openrouter_problem_says_so_and_adds_nothing(router, key, status, code):
    from llm.providers import keys

    keys.wipe_key(router.data.data_dir, "openrouter")
    if key:
        keys.save_key(router.data.data_dir, "openrouter", key)
    router.choose(fallback_to_builtin=True)
    r = router.client.post(f"/editor/{router.data.project_id}/voiceover", json={"script": LINES})
    assert r.status_code == status and r.json()["detail"]["code"] == code, r.text
    assert router.spoken == [] and router.app.state.live_bridge.patches == []


def test_a_voice_over_is_noted_as_running_while_it_is_made(env, monkeypatch):
    """A move of the files, or closing the app, asks first
    (server/storage_api.py busy_list, server/unfinished.py). A make, a redo, and one that fails."""
    from server import unfinished
    from voice.base import VoiceError
    from voice.engines import kokoro

    env.app.state.live_bridge = LiveBridge(env.data)
    real, seen, fail = kokoro.speak, [], []

    def watched(*args, **kwargs):
        seen.append(unfinished.count("voiceover"))
        if fail:
            raise VoiceError("The voice stopped.", "failed")
        return real(*args, **kwargs)

    monkeypatch.setattr(kokoro, "speak", watched)
    url = f"/editor/{env.data.project_id}/voiceover"
    made = env.client.post(url, json={"script": "One line."}).json()
    assert seen == [1] and unfinished.count("voiceover") == 0
    line = made["lines"][0]["line"]
    assert env.client.post(f"{url}/{line}/redo", json={"text": "Another line."}).status_code == 200
    assert seen == [1, 1] and unfinished.count("voiceover") == 0
    fail.append(True)
    assert env.client.post(url, json={"script": "A third line."}).status_code >= 400
    assert seen == [1, 1, 1] and unfinished.count("voiceover") == 0
