"""When the AI can't be reached or refuses, nothing is a translation (#363,
round 3): the translate, export, dub and editor Languages jobs end with the
plain reason and never keep the original words as if they were translated.
For Ollama, a cloud provider on the person's key and a local server."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

sys.path.insert(0, str(Path(__file__).resolve().parent / "fakes"))

from openai_standin import StandIn

from core.state import StateDB
from llm.providers import http, keys
from llm.providers import local_server as ls
from llm.providers.base import LLMError
from multilingual import publish
from multilingual.metadata import translate_metadata
from multilingual.translate import BATCH, OLLAMA_OFF, translate_lines

pytest.importorskip("yaml")

from server import jobs

LINES = [{"start": 0.0, "end": 2.0, "text": "We lost the whole base."},
         {"start": 2.0, "end": 4.0, "text": "Nobody saw it coming."}]
VID = "vid00000001"


def closed_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Says:
    """An AI that answers each call with the next of `turns`: an error is
    raised, "ok" translates, anything else is the raw answer."""

    def __init__(self, *turns):
        self.turns, self.calls = list(turns), 0

    def generate(self, prompt, json_mode=False):
        turn = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        if isinstance(turn, Exception):
            raise turn
        return "\n".join(f"{n}: hola {n}" for n in range(1, BATCH + 1)) if turn == "ok" else turn


REFUSED = LLMError("invalid_key", "OpenRouter didn't accept the API key.")
BUSY = LLMError("provider_down", "OpenRouter isn't answering right now.")
EMPTY = LLMError("bad_response", "The model sent back an empty answer.")
MANY = [{"start": float(i), "end": i + 1.0, "text": f"Sentence {i}."} for i in range(BATCH * 3)]


# ---- one language -----------------------------------------------------------------


@pytest.mark.parametrize("error", [REFUSED, BUSY, EMPTY])
def test_nothing_translated_raises_the_reason(error):
    with pytest.raises(LLMError) as e:
        translate_lines(LINES, "es", Says(error))
    assert e.value is error


def test_a_refused_key_is_not_asked_again_for_every_line():
    llm = Says(REFUSED)
    with pytest.raises(LLMError):
        translate_lines(MANY, "es", llm)
    assert llm.calls == 1


@pytest.mark.parametrize("turns", [("ok", BUSY, "ok"), (BUSY, "ok", "ok"), ("ok", REFUSED)])
def test_some_lines_failing_keeps_their_original_text(turns):
    out = translate_lines(MANY, "es", Says(*turns))
    assert len(out) == len(MANY)
    texts = {line["text"].split()[0] for line in out}
    assert texts == {"hola", "Sentence"}


def test_an_answer_that_cannot_be_read_keeps_the_original_as_before():
    assert translate_lines(LINES, "es", Says("no numbers here")) == LINES
    assert translate_lines(LINES, "es", Says(ValueError("a bug"))) == LINES


@pytest.mark.parametrize("error", [requests.ConnectionError("HTTPConnectionPool(host=...)"),
                                   requests.ReadTimeout("x"), requests.HTTPError("500")])
def test_ollamas_raw_errors_become_plain_words(error):
    for ask in (lambda llm: translate_lines(LINES, "es", llm),
                lambda llm: translate_metadata("T", "D", ["#a"], "es", llm)):
        with pytest.raises(LLMError) as e:
            ask(Says(error))
        assert "Ollama" in e.value.message and "HTTPConnection" not in e.value.message


# ---- several languages --------------------------------------------------------------


def test_a_language_made_before_the_ai_went_away_is_kept():
    failed = []
    llm = Says("ok", BUSY)
    out = publish.translate_only(LINES, ["es", "fr", "de"], llm, failed=failed)
    assert list(out) == ["es"] and failed == [BUSY]
    assert llm.calls == 2  # German is not tried


def test_one_language_without_an_answer_does_not_stop_the_next():
    failed = []
    out = publish.translate_only(LINES, ["es", "fr"], Says(EMPTY, "ok"), failed=failed)
    assert list(out) == ["fr"] and failed == [EMPTY]


def test_without_a_list_the_reason_is_raised(tmp_path):
    with pytest.raises(LLMError):
        publish.translate_only(LINES, ["es"], Says(REFUSED))
    with pytest.raises(LLMError):
        publish.publish(LINES, ["es"], tmp_path, "clip", Says(REFUSED), want_subtitles=True)


def test_a_refused_post_is_not_saved_as_translated():
    failed = []
    out = publish.translate_only(LINES, ["es"], Says("ok", REFUSED), failed=failed,
                                 post={"title": "The base", "description": "", "hashtags": []})
    assert out["es"]["lines"][0]["text"].startswith("hola") and "post" not in out["es"] and failed == [REFUSED]


# ---- the jobs, with the real backends --------------------------------------------------


@pytest.fixture
def env(tmp_path, monkeypatch):
    for module in ("numpy", "cv2", "PIL"):  # a translation job builds its AI through core.pipeline
        pytest.importorskip(module)
    monkeypatch.setattr(http, "sleep", lambda s: None)
    monkeypatch.setattr(ls, "OWN_PORTS", set())
    monkeypatch.setattr(jobs, "_release_voice", lambda: None)
    data = tmp_path / "data"
    data.mkdir()
    db = StateDB(data / "state.db")
    db.upsert_video(VID, title="A stream")
    clip = db.add_clip(VID, 10.0, 40.0, 70, "h", path="", status="queued", title="The base",
                       render_opts=json.dumps({"caption_lines": LINES}))
    servers = []
    out = tmp_path / "exports"

    def backend(kind):
        """The app's AI in one of the ways it can be out of reach, and the
        start of what the job must say."""
        llm = {"ollama_host": f"http://127.0.0.1:{closed_port()}", "data_dir": str(data)}
        if kind == "ollama_off":
            return {**llm, "backend": "ollama/gemma:7b"}, OLLAMA_OFF
        if kind == "cloud_refused":
            keys.save_key(data, "openrouter", "not-a-real-key")
            answer = SimpleNamespace(status_code=401, headers={}, text="",
                                     json=lambda: {"error": {"message": "No auth credentials found"}})
            monkeypatch.setattr(http, "transport", lambda *a, **k: answer)
            said = "OpenRouter didn't accept the API key. Check it, or paste a new one in Settings → AI."
            return {**llm, "backend": "openrouter/google/gemma-3-12b-it"}, said
        address = f"http://127.0.0.1:{closed_port()}"
        said = http.NOT_RUNNING
        if kind == "server_refuses":
            servers.append(StandIn("needs_key").start())
            address, said = servers[-1].address, http.KEY_NEEDED
        ls.save(data, {"address": address, "model": "standin-small"})
        return {**llm, "backend": "local_server/standin-small"}, said

    def worker(kind):
        cfg, said = backend(kind)
        w = jobs.Worker({"paths": {"data_dir": str(data)}, "llm": cfg, "clips": {}})
        monkeypatch.setattr(w, "_source_language", lambda *a: "en")
        return w, said

    yield SimpleNamespace(db=db, clip=clip, data=data, out=out, worker=worker)
    db.close()
    for s in servers:
        s.stop()


KINDS = ["ollama_off", "cloud_refused", "server_off", "server_refuses"]


@pytest.mark.parametrize("kind", KINDS)
def test_translate_job_says_why_and_saves_nothing(env, kind):
    worker, said = env.worker(kind)
    with pytest.raises(LLMError) as e:
        worker._translate_clips(env.db, {"stage": "translate", "clip_ids": [env.clip], "languages": ["es", "fr"]})
    assert e.value.message == said and list(env.db.translations_for(env.clip)) == []


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("asked", [{"subtitles": True, "post_text": True}, {"burn": True}, {"dub": True}])
def test_export_job_says_why_and_writes_nothing(env, kind, asked, monkeypatch):
    import voice

    monkeypatch.setattr(voice, "check_dub", lambda *a: [])
    worker, said = env.worker(kind)
    with pytest.raises(LLMError) as e:
        worker._translate_clips(env.db, {"stage": "export", "clip_ids": [env.clip], "languages": ["es"],
                                         "folder": str(env.out), **asked})
    assert e.value.message == said
    assert not env.out.exists() or list(env.out.iterdir()) == []


@pytest.mark.parametrize("kind", KINDS)
def test_saved_text_exports_without_the_ai_and_the_rest_is_named(env, kind):
    worker, said = env.worker(kind)
    env.db.save_translation(env.clip, "es", json.dumps([{**line, "text": "hola"} for line in LINES]),
                            json.dumps({"title": "La base", "description": "", "hashtags": []}))
    job = {"stage": "export", "clip_ids": [env.clip], "folder": str(env.out), "subtitles": True, "post_text": True}
    worker._translate_clips(env.db, {**job, "languages": ["es"]})  # no error: the AI isn't needed
    assert "hola" in next(env.out.glob("*.es.srt")).read_text(encoding="utf-8")
    with pytest.raises(LLMError) as e:
        worker._translate_clips(env.db, {**job, "languages": ["es", "fr"]})
    assert e.value.message.startswith(said) and e.value.message.endswith("The other files were made.")
    assert list(env.out.glob("*.es.srt")) and not list(env.out.glob("*.fr.*"))


@pytest.mark.parametrize("kind", KINDS)
def test_editor_languages_job_says_why_and_keeps_nothing(env, kind, monkeypatch):
    from kitty_editor import languages, registry

    home = env.data / "project"
    monkeypatch.setattr(registry, "load", lambda *a: {"clip": {"id": env.clip, "video_id": VID}})
    monkeypatch.setattr(languages, "folder", lambda *a: home)
    monkeypatch.setattr(languages, "read_project", lambda m: {})
    monkeypatch.setattr(languages, "source_timeline", lambda p, m: {"id": "TL1"})
    monkeypatch.setattr(languages, "caption_items", lambda t, m: [
        {"id": f"c{i}", "start": line["start"], "duration": 2.0, "title": {"text": line["text"]}}
        for i, line in enumerate(LINES)])
    monkeypatch.setattr(languages, "_words", lambda c: c["title"]["text"])
    worker, said = env.worker(kind)
    with pytest.raises(LLMError) as e:
        worker._editor_languages(env.db, {"project_id": "p", "languages": ["es"]})
    assert e.value.message == said and not languages.has_pending(env.data, "p")


def test_the_reason_is_said_once_for_many_clips(env):
    worker, said = env.worker("server_off")
    with pytest.raises(LLMError) as e:
        worker._translate_clips(env.db, {"stage": "translate", "clip_ids": [env.clip, env.clip], "languages": ["es"]})
    assert e.value.message == said
