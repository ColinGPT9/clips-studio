"""Titles, descriptions and hashtags in the language a video is spoken in (#379),
and Hungarian as a language like the others.

A Hungarian creator's clips were published with English titles: the prompt is
in English and never said which language to write in. The pipeline knows the
language, so it is asked for by name. An English video's prompt is unchanged,
byte for byte.
"""

import json
import re
from pathlib import Path

import pytest

from analysis import metadata
from core.models import ClipCandidate, Segment
from multilingual.languages import LANGUAGES, SAMPLES

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src" / "renderer" / "src"


class _LLM:
    def __init__(self, items=None):
        self.prompts, self.items = [], items or []

    def generate(self, prompt, json_mode=False, **_):
        self.prompts.append(prompt)
        return json.dumps({"items": self.items}, ensure_ascii=False)


def _ask(items=None, segments=True, **kw):
    llm = _LLM(items)
    said = [Segment(0.0, 20.0, "Na srácok, figyeljetek!"), Segment(30.0, 50.0, "Ezt nem hiszem el!")] if segments else []
    clips = [ClipCandidate(0.0, 20.0, 80, hook="first"), ClipCandidate(30.0, 50.0, 70, hook="second")]
    return llm, metadata.generate_metadata_batch(clips, said, "GTA 6 magyarul", llm, **kw)


def test_the_spoken_language_is_asked_for_by_name():
    llm, _ = _ask(language="hu")
    assert "Write every title, description and hashtag in Hungarian" in llm.prompts[0]
    llm, _ = _ask(language="pt")
    assert "hashtag in Brazilian Portuguese" in llm.prompts[0]


@pytest.mark.parametrize("kw", [{"language": "en"}, {"language": ""}, {"language": "nn"},
                                {"language": "hu", "segments": False}])
def test_an_english_an_unknown_or_a_silent_video_keeps_the_same_prompt(kw):
    changed, _ = _ask(**kw)
    plain, _ = _ask(segments=kw.get("segments", True))
    assert changed.prompts == plain.prompts and "LANGUAGE:" not in plain.prompts[0]


def test_both_paths_hand_over_the_language():
    for name in ("core/pipeline.py", "longform/process.py"):
        source = (ROOT / name).read_text(encoding="utf-8")
        assert '{"language": content_lang} if content_lang != "en" else {}' in source, name
        # known before it is used
        assert source.index("content_lang = forced_lang") < source.index('{"language": content_lang}'), name


@pytest.mark.parametrize("index", [1, "1", "CLIP 1", "clip 1:", 1.0])
def test_a_clip_numbered_by_its_heading_keeps_its_words(index):
    _, got = _ask([{"index": index, "title": "Kétmillió", "description": "Egy skin.", "hashtags": ["#játék"]}])
    assert (got[1].title, got[1].description, got[1].hashtags) == ("Kétmillió", "Egy skin.", ["#játék"])
    assert got[0].title == "first"


@pytest.mark.parametrize("index", [None, "", "two", -1, 2, "CLIP 7", [1]])
def test_a_number_that_is_no_clip_is_still_left_out(index):
    _, got = _ask([{"index": index, "title": "X", "description": "Y", "hashtags": ["#z"]}])
    assert [m.title for m in got] == ["first", "second"]


def test_hashtags_keep_a_letters_own_marks():
    assert metadata._clean_hashtags(["#Küldetés", "#őrült_játék"]) == ["#küldetés", "#őrült_játék"]
    assert metadata._clean_hashtags(["#हिन्दी", "#ภาษาไทย", "#ক্লিপ"]) == ["#हिन्दी", "#ภาษาไทย", "#ক্লিপ"]
    # as before: signs and emoji go, a Turkish capital İ is a plain i
    assert metadata._clean_hashtags(["#gta-6!", "#fire\U0001f525", "#❤\ufe0f", "#İstanbul"]) == [
        "#gta6", "#fire", "#istanbul"]


def test_every_language_is_everywhere_the_app_lists_them():
    codes = set(LANGUAGES)
    assert "hu" in codes and codes == set(SAMPLES)
    names = (UI / "lib" / "languageNames.ts").read_text(encoding="utf-8")
    listed = re.search(r"LANGUAGE_NAMES[^=]*= \{(.*?)\n\}", names, re.S).group(1)
    assert set(re.findall(r"^  (\w+): \[", listed, re.M)) == codes
    assert {p.stem for p in (UI / "locales").glob("*.json")} == codes - {"en"}
    i18n = (UI / "lib" / "i18n.ts").read_text(encoding="utf-8")
    loaded = re.search(r"const LOCALES[^=]*= \{(.*?)\}", i18n, re.S).group(1)
    assert set(re.findall(r"\w+", loaded)) == codes - {"en"}
    form = (UI / "components" / "YouTubeMetadataForm.tsx").read_text(encoding="utf-8")
    assert set(re.findall(r"'(\w+)'", re.search(r"LANGUAGE_CODES = \[(.*?)\]", form).group(1))) == codes


def test_the_hungarian_file_is_whole():
    hu = json.loads((UI / "locales" / "hu.json").read_text(encoding="utf-8"))
    for path in (UI / "locales").glob("*.json"):
        for key in json.loads(path.read_text(encoding="utf-8")):
            if key in hu:
                assert set(re.findall(r"\{\w+\}", key)) == set(re.findall(r"\{\w+\}", hu[key])), key
    assert len(hu) >= 350 and all(v.strip() for v in hu.values())


def test_hungarian_captions_and_voices():
    from multilingual import dub, voices
    from video import fonts
    from video.captions import caption_font_for
    from voice.engines.openrouter_models import BY_ID, MICROSOFT, MICROSOFT_PLACES

    assert dub.VOICES["hu"] == voices.DEFAULTS["hu"] == "hu_HU-anna-medium"
    # whatever caption font is picked, the one burned has every Hungarian letter
    for family in fonts.families():
        assert fonts.covers(caption_font_for("hu", family), "áéíóöőúüűÁÉÍÓÖŐÚÜŰ"), family
    assert MICROSOFT_PLACES["hu"] == "hu-HU" and "hu" in BY_ID[MICROSOFT].languages
    assert "hu" in BY_ID["elevenlabs/eleven-v3"].languages
    assert "hu" not in BY_ID["x-ai/grok-voice-tts-1.0"].languages  # not on xAI's list
