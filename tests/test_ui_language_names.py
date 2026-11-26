"""Language names wherever a language is listed or picked (2026-11-26).

The owner: "can you say the languages in your native language you have the
app set to and then the text in the other language. i don't want people to
accidentally change it and not be able to get back to it because they dont
speak the languages in the language list".

So a language reads "Chinese (中文)" in an English app, "Chino (中文)" in a
Spanish one and "英语 (English)" in a Chinese one: its name in the interface
language, then its own name in brackets, once when the two are the same.
Never its own name alone, never English alone. The names are CLDR's
(Intl.DisplayNames), both parts isolated (U+2068 ... U+2069) for
right-to-left names, and lists are sorted by the shown name.

lib/languageNames.ts is bundled alone with the app's esbuild and run under
Node; the lists that use it are checked in the source. Also here: the
progress line names the language, not its code, and the "Words to keep"
list leaves a file's name out (the desktop test of 2026-11-26).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src" / "renderer" / "src"
NAMES = UI / "lib" / "languageNames.ts"
I18N = UI / "lib" / "i18n.ts"
LOCALES = UI / "locales"
ESBUILD = ROOT / "ui" / "node_modules" / "esbuild" / "bin" / "esbuild"
FSI, PDI = "⁨", "⁩"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _plain(text: str) -> str:
    return text.replace(FSI, "").replace(PDI, "")


@pytest.fixture(scope="module")
def names(tmp_path_factory):
    """Run JavaScript against the bundled module: `m` is the module."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    if not ESBUILD.exists():
        pytest.skip("esbuild isn't installed (ui/node_modules)")
    out = tmp_path_factory.mktemp("language-names") / "languageNames.mjs"
    r = subprocess.run([node, str(ESBUILD), str(NAMES), "--bundle", "--format=esm", "--platform=node",
                        f"--outfile={out}", "--log-level=error"], capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr

    def run(body: str, before: str = ""):
        script = (f"{before}\nconst m = await import({json.dumps(out.as_uri())});"
                  f"console.log(JSON.stringify(await (async () => {{ {body} }})()));")
        done = subprocess.run([node, "--input-type=module", "-e", script], capture_output=True,
                              text=True, encoding="utf-8", timeout=120)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout)

    return run


# ---- the rule ----------------------------------------------------------------------------------------


def test_shown_name_first_then_own_name(names):
    got = names("""
      const p = (c, u) => m.plainLabel(c, u)
      return [p('zh', 'en'), p('zh', 'es'), p('en', 'zh'), p('en', 'en'), p('es', 'es'), p('ru', 'de'),
              p('ko', 'ja'), p('en', 'tl'), p('tl', 'en'), p('es', 'en')]
    """)
    assert got == ["Simplified Chinese (简体中文)", "Chino simplificado (简体中文)", "英语 (English)", "English",
                   "Español", "Russisch (Русский)", "韓国語 (한국어)", "Ingles (English)", "Filipino",
                   "Spanish (Español)"]


def test_both_parts_are_isolated_for_right_to_left_names(names):
    got = names("return [m.languageLabel('ar', 'en'), m.languageLabel('en', 'ar'), m.languageLabel('en', 'en')]")
    assert got[0] == f"{FSI}Arabic{PDI} ({FSI}العربية{PDI})"
    assert got[1] == f"{FSI}الإنجليزية{PDI} ({FSI}English{PDI})"
    assert got[2] == f"{FSI}English{PDI}"


def test_never_own_name_alone_never_english_alone(names):
    got = names("""
      const codes = Object.keys(m.LANGUAGE_NAMES)
      const out = []
      for (const ui of codes) for (const code of codes) {
        out.push([ui, code, m.plainLabel(code, ui), m.shownName(code, ui), m.ownName(code),
                  m.LANGUAGE_NAMES[code][0]])
      }
      return out
    """)
    assert len(got) == 19 * 19
    for ui, code, label, shown, own, english in got:
        assert label != code, (ui, code)
        assert label.startswith(shown), (ui, code, label)
        assert own, (ui, code)
        if code != ui and shown != own:
            # Its name in the interface language leads: never its own name alone.
            assert label == f"{shown} ({own})", (ui, code, label)
        if ui != "en" and code not in ("en", ui) and english != own:
            # Not English alone ("Filipino" is the same in English, Spanish and Filipino).
            assert label != english, (ui, code, label)
        if code == ui:
            assert label == own, (ui, code, label)          # "Español" in Spanish, once


def test_names_are_capitalised_for_a_list(names):
    got = names("return [m.shownName('zh', 'es'), m.shownName('fr', 'es'), m.ownName('fr'), m.ownName('es')]")
    assert got == ["Chino simplificado", "Francés", "Français", "Español"]


def test_sorted_by_the_shown_name_in_the_interface_language(names):
    got = names("""
      const codes = Object.keys(m.LANGUAGE_NAMES)
      const sorted = m.sortByShown(codes, (c) => c, 'es').map((c) => m.shownName(c, 'es'))
      const want = codes.map((c) => m.shownName(c, 'es')).sort(new Intl.Collator('es').compare)
      return { sorted, want, english: m.sortByShown(['es', 'de', 'ar'], (c) => c, 'en') }
    """)
    assert got["sorted"] == got["want"]
    assert got["sorted"][:3] == ["Alemán", "Árabe", "Bengalí"]
    assert got["english"] == ["ar", "de", "es"]


def test_the_table_is_the_fallback_when_intl_has_no_names(names):
    got = names("return [m.plainLabel('es', 'en'), m.plainLabel('es', 'ja'), m.plainLabel('xx', 'en'),"
                " m.languageLabel('ja', 'en')]",
                before="Intl.DisplayNames = class { constructor() { throw new RangeError('no') } };")
    assert got[0] == "Spanish (Español)"
    assert got[1] == "Spanish (Español)"          # never the own name alone
    assert got[2] == "xx"
    assert got[3] == f"{FSI}Japanese{PDI} ({FSI}日本語{PDI})"


def test_a_locale_intl_lacks_never_gives_an_english_own_name(names):
    # Whisper's jw is Javanese (jv); an unknown code keeps its code.
    got = names("return [m.plainLabel('jw', 'en'), m.ownName('qq'), m.plainLabel('qq', 'en')]")
    assert got == ["Javanese (Jawa)", "", "qq"]


# ---- the editor's rows, its locale and the tab names ------------------------------------------------


def test_option_rows_carry_the_shown_name_and_come_sorted(names):
    got = names("""
      const list = [
        { code: 'en', name: 'English', native: 'English', can_dub: true },
        { code: 'zh', name: 'Chinese (Simplified)', native: '简体中文', can_dub: false },
        { code: 'ar', name: 'Arabic', native: 'العربية', can_dub: true },
      ]
      return [m.optionRows(list, 'zh-TW'), m.optionRows(list, 'en')]
    """)
    zh_tw, en = got
    assert [r["code"] for r in en] == ["ar", "en", "zh"]
    assert en[2] == {"code": "zh", "name": "Chinese (Simplified)", "native": "简体中文",
                     "shown": "Simplified Chinese", "canDub": False}
    assert {r["code"]: r["shown"] for r in zh_tw} == {"en": "英文", "zh": "簡體中文", "ar": "阿拉伯文"}
    assert all(FSI not in r["shown"] and PDI not in r["shown"] for r in zh_tw + en)


def test_the_editors_locale_is_checked(names):
    got = names("return [m.validLocale('zh-TW'), m.validLocale('pt-br'), m.validLocale('x!'),"
                " m.validLocale(''), m.validLocale(7), m.validLocale('a'.repeat(36))]")
    assert got == ["zh-TW", "pt-BR", None, None, None, None]


def test_tab_names_keep_only_plain_names_for_the_codes_made(names):
    got = names("""
      return m.tabNames({ es: ' Spanish (Español) ', fr: 'F\\u2068rench', de: 'x'.repeat(81), it: '',
                          ja: 'Japanese\\n', ko: 7, ru: 'Russian' }, ['es', 'fr', 'de', 'it', 'ja', 'ko'])
    """)
    assert got == {"es": "Spanish (Español)"}
    assert names("return [m.tabNames(null, ['es']), m.tabNames(['x'], ['0'])]") == [{}, {}]


# ---- the lists that use it --------------------------------------------------------------------------


def test_no_list_of_labels_is_built_once_at_load():
    i18n = _read(I18N)
    assert "export const APP_LANGUAGES" not in i18n
    assert "export function appLanguages(): [string, string][]" in i18n
    assert "['system', t('System (Windows) language')]" in i18n
    assert "return labelIn(code, activeLocale())" in i18n
    assert "sortByShown(codes, (c) => c, activeLocale())" in i18n
    settings = _read(UI / "pages" / "Settings.tsx")
    assert "CONTENT_LANGUAGES" not in settings and "APP_LANGUAGES" not in settings
    assert "{appLanguages().map(([code, label]) => (" in settings
    assert "{contentLanguages().map(([code, label]) => (" in settings
    assert "['auto', t('Auto-detect (per video)')]" in settings
    form = _read(UI / "components" / "YouTubeMetadataForm.tsx")
    assert "const LANGUAGES" not in form and "'Chinese'" not in form
    assert "[['', t('Not set')], ...sortByLabel(LANGUAGE_CODES)" in form
    assert "{youtubeLanguages().map(([code, name]) => (" in form
    voice = _read(UI / "components" / "VoiceCard.tsx")
    assert "const languages = sortByLabel([" in voice and "localeCompare" not in voice
    # Nothing else keeps a module-level array of language labels.
    for path in UI.rglob("*.ts*"):
        text = _read(path)
        assert not re.search(r"^(export )?const \w+: \[string, string\]\[\] = \[", text, re.M), path


def test_every_language_label_comes_from_the_one_module():
    i18n = _read(I18N)
    assert "export { LANGUAGE_NAMES } from './languageNames'" in i18n
    assert "import { languageLabel as labelIn, sortByShown } from './languageNames'" in i18n
    module = _read(NAMES)
    assert "new Intl.DisplayNames([locale], { type: 'language', fallback: 'none' })" in module
    assert not re.search(r"^import ", module, re.M)        # pure: bundled alone by the test above
    for path in UI.rglob("*.ts*"):
        if path in (NAMES, I18N):
            continue
        assert "LANGUAGE_NAMES[" not in _read(path), path


@pytest.mark.parametrize("words", ["System (Windows) language", "Not set", "Translating into {language}"])
def test_the_new_words_are_in_every_locale(words):
    files = sorted(LOCALES.glob("*.json"))
    assert len(files) == 18
    for path in files:
        found = json.loads(_read(path)).get(words)
        assert found and found != words, (path.name, words)
        assert "—" not in found
        if "{language}" in words:
            assert found.count("{language}") == 1, path.name


# ---- the progress line names the language (desktop test, 2026-11-26) -------------------------------


def test_the_progress_line_names_the_language_not_its_code():
    engine = _read(ROOT / "kitty_editor" / "languages.py")
    assert 'progress(f"Translating into {code}", n, len(codes))' in engine
    module = _read(UI / "lib" / "editorLanguages.ts")
    assert "const TRANSLATING = /^Translating into ([a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?)$/" in module
    assert "t('Translating into {language}').replace('{language}', languageLabel(one[1]))" in module
    assert "progress(id, stepText(e.message)," in module


# ---- "Words to keep" leaves a file's name out (desktop test, 2026-11-26) ---------------------------


class _NoDb:
    def terms_for(self, creator_id):
        return []

    @property
    def conn(self):
        raise AssertionError("no creator: the database is not read")


def test_a_file_name_title_gives_no_words_to_keep():
    from multilingual import glossary

    for title in ("real_150s", "IMG-2034", "stream.part1", "my_clip_v2"):
        assert glossary.looks_like_file_name(title), title
        assert glossary.build(_NoDb(), None, title) == [], title
    for title in ("Friday stream", "Playing NeonRacer2 Tonight", "", "Hello"):
        assert not glossary.looks_like_file_name(title), title
    assert glossary.build(_NoDb(), None, "Playing NeonRacer2 Tonight") == ["NeonRacer2"]
    assert glossary.build(_NoDb(), None, "Best of road_trip 2026 NeonRacer2") == ["NeonRacer2"]
