"""Step V1 in the desktop app: Settings → Voice and the dubbing dialog.

The app has no React test harness, so, as tests/test_ui_step4.py does, the
card and the dialog are checked in their source: that they talk to the
routes the engine has (docs/editor-suite/api/stepV1-voice.md), that every
word goes through t(), and that they keep what the user guide says (the
window never talks to a voice app itself, the "not for monetised videos" tag
is shown only for a voice the engine marks as not cleared, a dub sends only
a voice the person picked).
"""

import re
from pathlib import Path

from test_ui_i18n_editor import untranslated

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src" / "renderer" / "src"


def _source(relative: str) -> str:
    return (UI / relative).read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return " ".join(text.split())


def _engine_ids() -> list[str]:
    """voice/settings.py's ENGINES, read from its source (no import, so this
    runs where the engine's own dependencies are not installed)."""
    source = (ROOT / "voice" / "settings.py").read_text(encoding="utf-8")
    found = re.search(r"^ENGINES = \(([^)]*)\)", source, re.M)
    assert found, "voice/settings.py no longer names its engines"
    return re.findall(r'"(\w+)"', found.group(1))


# ---- Settings → Voice ---------------------------------------------------------------------------

def test_the_card_shows_no_english_that_bypasses_t():
    assert untranslated(_source("components/VoiceCard.tsx")) == []


def test_the_card_sits_right_after_the_ai_card():
    settings = _source("pages/Settings.tsx")
    assert "import VoiceCard from '../components/VoiceCard'" in settings
    assert re.search(r"<AICard [^\n]*/>\n(\s*\{/\*.*?\*/\}\n)?\s*<VoiceCard />", settings, re.S)


def test_the_card_uses_the_voice_routes_with_the_session_header():
    api = _source("lib/api.ts")
    helper = api[api.index("async function voiceRequest"):]
    helper = helper[:helper.index("\n}\n")]
    assert "headers: await sessionHeaders()" in helper and "plainRequest<T>(" in helper
    # A voice error's plain line is what the card shows.
    helper = api[api.index("async function plainRequest"):]
    helper = helper[:helper.index("\n}\n")]
    assert "message" in helper and "detail" in helper

    assert "voice: () => voiceRequest<VoiceStatus>('/voice')" in api
    assert "voiceRequest<VoiceStatus>('/voice/engine', { method: 'POST'" in _flat(api)
    assert ("voiceRequest<VoiceList>( `/voice/voices?language=${encodeURIComponent(language)}` + (engine ? "
            "`&engine=${encodeURIComponent(engine)}` : '') + (strict ? '&strict=true' : '') )") in _flat(api)
    # The editor's voice-over pane lists voices strictly: a closed voice app
    # lists none, never the built-in voices in its place.
    assert "return api.voiceList(language, engine, true)" in _source("lib/editorVoice.ts")
    assert "`/voice/preview?language=${encodeURIComponent(language)}`" in api
    assert "`&voice=${encodeURIComponent(voice)}`" in api
    # The sample is played from the engine's own address (the app's content
    # policy allows media from there only).
    assert "return `${API_BASE}${got.url}`" in api

    card = _source("components/VoiceCard.tsx")
    for call in ("api.voice()", "api.setVoice(", ".voiceList(shown)", "api.voiceSample("):
        assert call in card, call


def test_the_window_never_talks_to_a_voice_app_itself():
    card = _source("components/VoiceCard.tsx")
    assert "fetch(" not in card
    # The only address in the card is the example in the address box.
    assert re.findall(r"https?://[^\s'\"`<]+", card) == ["http://127.0.0.1:8880"]
    for port in ("17493", "3900"):
        assert port not in card
        assert port not in _source("lib/api.ts")
        assert port not in _source("lib/editorLanguages.ts")


def test_every_engine_has_a_tooltip_and_its_name_goes_through_t():
    card = _source("components/VoiceCard.tsx")
    tips = card[card.index("const TIP"):]
    tips = tips[:tips.index("\n}\n")]
    assert re.findall(r"^  (\w+): '", tips, re.M) == _engine_ids()
    assert "<span>{t(e.name)}</span>" in card
    # The tooltip carries the engine's line on who answers for a voice's
    # licence (VoiceStudio, another local voice app).
    assert "title={[t(TIP[e.id]), e.licence_note && t(e.licence_note)].filter(Boolean).join(' ')}" in card


def test_choosing_an_engine_saves_it_at_once():
    card = _flat(_source("components/VoiceCard.tsx"))
    assert "void run(() => api.setVoice({ engine })).finally(() => setPicked((now) => (now === engine ? null : now)))" in card
    assert "api.setVoice({ voices: { [shown]: e.target.value } })" in card
    assert "api.setVoice({ fallback_to_builtin: e.target.checked })" in card
    assert "api.setVoice({ custom_address: address.trim() })" in card


# ---- ux:voice-2: a voice that cannot work yet is never saved ------------------------------------

def _choose(card: str) -> str:
    body = card[card.index("const choose = (e: VoiceEngine): void => {"):]
    return body[:body.index("// The ElevenLabs part of the card")]


def test_the_arrow_keys_save_only_the_voice_they_rest_on():
    """ux:voice-2: from Built-in, ArrowDown four times saved Voicebox,
    VoiceStudio and then "Another local voice app" with no address. The
    arrow keys still move the checked radio (a normal radio group), but a
    choice they pass is saved only after a pause; a click or Space saves at
    once."""
    card = _flat(_source("components/VoiceCard.tsx"))
    assert "export const PICK_PAUSE_MS = 800" in card
    radio = card[card.index('name="voice-engine"'):]
    radio = radio[:radio.index("/>")]
    assert "checked={showing === e.id}" in radio
    assert "byArrow.current = k.key.startsWith('Arrow')" in radio
    assert "onChange={() => choose(e)}" in radio
    assert "const showing = picked ?? status.engine" in card
    choose = _choose(card)
    # The arrow keys' choice waits for the pause; a new key press clears the wait.
    assert "const arrow = byArrow.current byArrow.current = false" in choose
    assert "window.clearTimeout(waiting.current.timer)" in choose
    assert ("if (arrow) { const timer = window.setTimeout(() => saveEngine(e.id), PICK_PAUSE_MS) "
            "waiting.current = { timer, engine: e.id } return }") in choose
    assert choose.rstrip().endswith("saveEngine(e.id) }")
    # Landing back on the saved voice saves nothing.
    assert "if (e.id === status.engine) { setPicked(null) return }" in choose
    # A choice still waiting when the card closes is saved, not lost.
    assert "void api.setVoice({ engine: held.engine }).catch(() => undefined)" in card


def test_a_voice_that_needs_an_address_or_a_key_is_never_saved_before_it():
    card = _flat(_source("components/VoiceCard.tsx"))
    assert ("const needsSetup = (e: VoiceEngine): boolean => (e.id === 'elevenlabs' && !e.has_key) || "
            "(e.id === 'custom' && !status.settings.custom_address)") in card
    choose = _choose(card)
    assert "if (needsSetup(e)) return" in choose
    assert choose.index("if (needsSetup(e)) return") < choose.index("saveEngine(e.id)")
    # Its box shows for the picked one; Save saves the address and the voice together.
    assert "{showing === 'custom' && (" in card
    assert "api.setVoice({ custom_address: address.trim(), engine: 'custom' })" in card
    assert "{t('Enter its address and press Save. Your voice changes once it is saved.')}" in card
    assert "const unchanged = customPending ? !address.trim() : address.trim() === status.settings.custom_address" in card


def test_removing_the_key_of_the_usual_voice_goes_back_and_says_so():
    card = _flat(_source("components/VoiceCard.tsx"))
    remove = card[card.index("const removeKey"):]
    remove = remove[:remove.index("const loadModels")]
    assert "const next = await api.removeElevenLabsKey()" in remove
    # fix:voice-fix-1: a fixed sentence looked up in the app's words, the
    # voice's name put in after, never a whole sentence the server built.
    assert ("t('The key is removed, so your voice is {name} again. Paste a key to use ElevenLabs.').replace( "
            "'{name}', () => (back.back_name ? t(back.back_name) : '') )") in remove
    assert '<p className="text-xs text-muted" role="status" aria-live="polite"> {notice} </p>' in card


def test_a_save_that_finishes_leaves_a_newer_pick_alone():
    """fix:voice-fix-1: Voicebox being saved, then "Another local voice app"
    picked before the save answers: its address box stays open, the radio
    stays on it. Only the pick that was saved is cleared."""
    card = _flat(_source("components/VoiceCard.tsx"))
    assert ".finally(() => setPicked(null))" not in card
    assert "setPicked((now) => (now === 'custom' ? null : now))" in card


def test_the_pane_names_another_voice_app_as_settings_does():
    module = _flat(_source("lib/editorVoice.ts"))
    assert "name: t(e.name)," in module
    assert "'Your voice app'" not in module
    # check:voice-fix-2: the error sentences and the address box use the same name.
    card = _flat(_source("components/VoiceCard.tsx"))
    assert "Your voice app" not in card
    for name in ("voice/__init__.py", "voice/engines/openai_local.py"):
        assert '"Your voice app"' not in (ROOT / name).read_text(encoding="utf-8")


def test_the_reachability_line_is_the_engines_own_words():
    card = _flat(_source("components/VoiceCard.tsx"))
    assert "const line = list?.message || chosen?.message || ''" in card
    assert "{orLine && (" in card and "<span>{t(orLine)}</span>" in card
    # OpenRouter's lines are looked up with the name left out; the others are as they came.
    assert "? '' : openRouterWords(shownLine, shown)" in card
    # Nothing in the card writes that line itself.
    assert "to use it" not in card.replace('("Open Voicebox to use it.")', "")



# ---- ux:voice: ElevenLabs is chosen only with a key that works -----------------------------------

def test_choosing_elevenlabs_without_a_key_keeps_the_usual_voice():
    """Clicking ElevenLabs, or passing it with the arrow keys, before a key
    is saved only opens the key box: nothing is saved, so the usual voice
    and the dubs stay as they are."""
    card = _flat(_source("components/VoiceCard.tsx"))
    onchange = card[card.index('name="voice-engine"'):]
    onchange = onchange[:onchange.index("/>")]
    assert "checked={showing === e.id}" in onchange
    assert "const elPending = picked === 'elevenlabs' && !eleven?.has_key" in card
    # The key box shows for a picked-but-waiting ElevenLabs too.
    assert "const elShown = !!eleven && showing === 'elevenlabs'" in card
    assert "{elShown && eleven && (" in card


def test_elevenlabs_becomes_the_usual_voice_only_after_its_key_is_accepted():
    card = _flat(_source("components/VoiceCard.tsx"))
    save = card[card.index("const saveKey"):]
    save = save[:save.index("const removeKey")]
    # The key is saved (the engine checks it with ElevenLabs first), and only
    # then is ElevenLabs made the usual voice.
    assert save.index("await api.setElevenLabsKey(key)") < save.index("api.setVoice({ engine: 'elevenlabs' })")
    assert "if (elPending && next.engine !== 'elevenlabs')" in save
    # A refused key is shown right under the key box, not at the card's foot.
    assert "(text) => setKeyError(text)" in save
    box = card[card.index('id="voice-elevenlabs-key"'):]
    assert box.index("{keyError && (") < box.index("{t('Default voice')}")
    assert '<p className="text-xs text-red-400" role="alert"> {t(hereWording(keyError))}' in card


def test_the_key_box_has_a_visible_label_and_a_placeholder():
    card = _flat(_source("components/VoiceCard.tsx"))
    assert '<label htmlFor="voice-elevenlabs-key" className="label block"> {t(\'Your ElevenLabs key\')} </label>' in card
    assert "id=\"voice-elevenlabs-key\"" in card
    assert ": t('Paste your key here')}" in card
    assert "placeholder={eleven.has_key ? `${t('Key ending')} ••••${eleven.key_tail || ''}` : t('Paste your key here')}" in card


def test_settings_says_its_own_words_for_the_elevenlabs_lines():
    """The engine's lines send the person to Settings > Voice; in Settings
    they point at the key box below instead, and there is no Check again
    for ElevenLabs (it is not an app to open)."""
    card = _source("components/VoiceCard.tsx")
    flat = _flat(card)
    assert "if (line.startsWith('Add your ElevenLabs key')) return 'Paste your ElevenLabs key below.'" in flat
    assert ("if (line.startsWith('ElevenLabs did not accept your key')) return "
            "'ElevenLabs did not accept your key. Paste it again below.'") in flat
    assert "const shownLine = status.engine === 'elevenlabs' ? '' : line" in flat
    assert "{chosen?.optional && !chosen.cloud && ( <button" in flat
    # Each result line is announced (Save pressed with Enter says what happened).
    assert flat.count('role="status" aria-live="polite"') >= 3
    assert flat.count('role="alert"') == 2
    # The card's own replacements never send the person to Settings > Voice.
    words = card[card.index("export function hereWording"):]
    words = words[:words.index("\n}\n")]
    for said in re.findall(r"return '([^']*)'", words):
        assert "Settings" not in said, said
    assert "{t(hereWording(keyError))}" in flat and "{t(elLine)}" in flat


def test_the_engine_lines_reworded_for_settings_match_the_engine():
    """hereWording keys on the engine's own sentences: they must still start
    that way in voice/engines/elevenlabs.py."""
    source = (ROOT / "voice" / "engines" / "elevenlabs.py").read_text(encoding="utf-8")
    assert re.search(r'^NO_KEY = "Add your ElevenLabs key', source, re.M)
    assert re.search(r'^NO_KEY_FIRST = "Add your ElevenLabs key', source, re.M)
    assert re.search(r'^BAD_KEY = "ElevenLabs did not accept your key', source, re.M)


def test_hearing_an_elevenlabs_voice_says_it_uses_credits():
    card = _flat(_source("components/VoiceCard.tsx"))
    assert "const paidSample = status.engine === 'elevenlabs'" in card
    assert ("title={paidSample ? t('Uses a few ElevenLabs credits the first time you hear each voice.') "
            ": orSample}") in card
    # No other voice but OpenRouter's has a line there.
    assert "const orSample = status.engine !== 'openrouter' ? undefined : orRow?.free ?" in card


def test_each_engine_explanation_reaches_the_radio_itself():
    """A screen reader reads the radio's title: the explanation is not only
    on the hover label."""
    card = _flat(_source("components/VoiceCard.tsx"))
    radio = card[card.index('name="voice-engine"'):]
    radio = radio[:radio.index("onChange")]
    assert "title={[t(TIP[e.id]), e.licence_note && t(e.licence_note)].filter(Boolean).join(' ')}" in radio


def test_the_address_box_and_standing_in_show_only_where_they_apply():
    card = _flat(_source("components/VoiceCard.tsx"))
    assert "{showing === 'custom' && (" in card
    before, after = card.split("{t('Use the built-in voice when it is closed')}")
    assert before.rstrip().endswith("<span>")
    # Never for ElevenLabs: the built-in voice never stands in for it.
    assert "{chosen?.optional && !chosen.cloud && ( <label" in before
    assert "checked={status.settings.fallback_to_builtin}" in before


def test_the_tag_shows_only_for_a_voice_marked_not_cleared():
    card = _source("components/VoiceCard.tsx")
    assert card.count("commercial_ok") == 2
    assert card.count("commercial_ok === false") == 2
    assert "{selected?.commercial_ok === false && (" in card
    assert "{t('not for monetised videos')}" in card


def test_a_voice_that_voicebox_has_not_downloaded_cannot_be_picked():
    card = _source("components/VoiceCard.tsx")
    assert "<option key={v.id} value={v.id} disabled={v.ready === false}>" in card


def test_hear_this_voice_plays_what_the_engine_made():
    card = _flat(_source("components/VoiceCard.tsx"))
    assert "setPlayer(await api.voiceSample(shown, list?.default))" in card
    assert "<audio key={player} src={player} controls autoPlay" in card
    assert "▶ {t('Hear this voice')}" in card


def test_no_control_is_disabled_while_a_change_is_saved():
    """A browser drops the focus of a control that becomes disabled, so the
    arrow keys would stop after one step. A change made while another is
    being saved is ignored instead."""
    card = _flat(_source("components/VoiceCard.tsx"))
    assert "disabled={busy" not in card
    assert "aria-busy={busy}" in card
    assert "if (working.current) return false" in card
    # Nothing but "there are no voices" disables the list and the button.
    assert card.count("disabled={voices.length === 0}") == 2
    # Save stays in the tab order when there is nothing to save.
    assert "aria-disabled={unchanged}" in card
    assert "if (unchanged) return" in card


def test_the_app_may_play_sound_from_the_engine():
    page = (ROOT / "ui" / "src" / "renderer" / "index.html").read_text(encoding="utf-8")
    assert "media-src http://127.0.0.1:8765" in page


# ---- dubbing in the editor's Other languages page (step "langs") ---------------------------------

def test_the_old_install_hint_is_gone():
    module = _source("lib/editorLanguages.ts")
    assert "pip install" not in module
    assert "piper-tts" not in module


def test_the_editor_is_given_the_engines_line_when_the_voice_app_is_closed():
    module = _flat(_source("lib/editorLanguages.ts"))
    assert "const r = await api.voicesFor(language)" in module
    assert "message: r.message ? t(r.message) : ''" in module
    # A voice Voicebox has not downloaded is shown but cannot be picked.
    assert "ready: v.ready !== false" in module


def test_the_default_is_offered_and_only_a_picked_voice_is_sent():
    module = _flat(_source("lib/editorLanguages.ts"))
    assert "default: r.default," in module
    # Only a voice that is set is sent; none: the engine uses the default.
    assert "if (dub && voices) { for (const code of languages) if (voices[code]) picked[code] = voices[code] }" in module


def test_a_paid_dub_tells_the_editor_its_service_and_about_how_many_characters():
    """ux:voice-2: a language ticked earlier stayed ticked out of sight and
    was dubbed (and, with ElevenLabs, paid for). The editor names every
    ticked language beside Make and, for a paid dub, about how many
    characters it sends: the app says who speaks the dub and the clip's
    caption characters (GET .../languages "characters")."""
    module = _flat(_source("lib/editorLanguages.ts"))
    assert ("const paidDub = voice?.engines.find((e) => e.id === voice.engine && e.cloud && e.paid && e.has_key)"
            ) in module
    assert ("paid: paidDub ? { name: paidDub.name, characters: Math.max(0, Math.round(tabs.characters ?? 0)) } "
            ": null") in module
    assert "api.voice().catch(() => null)" in module
    for path in ("lib/editorLanguages.ts",):
        assert "paid?: { name: string; characters: number } | null" in _source(path)
    main = (ROOT / "ui" / "src" / "main" / "editorLanguages.ts").read_text(encoding="utf-8")
    assert "paid?: { name: string; characters: number } | null" in main
    engine = (ROOT / "kitty_editor" / "languages.py").read_text(encoding="utf-8")
    assert '"characters": characters}' in engine


# ---- the setup wizard ----------------------------------------------------------------------------

def test_the_setup_wizard_names_the_voice_check():
    wizard = _source("components/SetupWizard.tsx")
    labels = wizard[wizard.index("const LABEL"):]
    labels = labels[:labels.index("\n}\n")]
    assert "voice: 'Voice'" in labels
    assert 'name="voice"' in (ROOT / "core" / "preflight.py").read_text(encoding="utf-8")


# ---- OpenRouter's voices -----------------------------------------------------------------------------

def _run_ts(script: str):
    """Runs `script` with the app's own lib/openRouterVoice.ts (as `o`) and
    lib/editorVoice.ts (as `e`), bundled by the app's own esbuild."""
    import json
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None or not (ROOT / "ui" / "node_modules" / "esbuild").is_dir():
        pytest.skip("needs node and the app's own packages")
    bundle = (
        "const b = require('esbuild').buildSync({ stdin: { contents: "
        "\"export * as o from './lib/openRouterVoice'; export * as e from './lib/editorVoice'; "
        "export * as main from '../../main/editorVoice'\", "
        "resolveDir: 'src/renderer/src', loader: 'ts' }, bundle: true, write: false, format: 'cjs', "
        "platform: 'node', logLevel: 'silent', define: { 'import.meta.env': '{}' } });"
        "globalThis.window = new EventTarget(); globalThis.localStorage = { getItem: () => null, setItem() {} };"
        "globalThis.document = { documentElement: {}, addEventListener() {} };"
        "const module_ = { exports: {} }; new Function('module', 'exports', 'require', b.outputFiles[0].text)"
        "(module_, module_.exports, require); const { o, e } = module_.exports; "
        "globalThis.main = module_.exports.main;")
    r = subprocess.run([node, "-e", bundle + f"Promise.resolve((() => {{ {script} }})()).then((x) => console.log(JSON.stringify(x)))"],
                       cwd=ROOT / "ui", capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_a_price_is_said_in_words_a_creator_understands():
    assert _run_ts("""return [null, {kind: 'free', cents: 0}, {kind: 'under_cent', cents: null}, {kind: 'cents', cents: 1},
        {kind: 'cents', cents: 7}, {kind: 'cents', cents: 120}, {kind: 'unknown', cents: null}].map(o.priceWords)""") == [
        "", "Free", "less than 1 cent a minute", "about 1 cent a minute", "about 7 cents a minute",
        "about $1.20 a minute", "See the price on OpenRouter"]


def test_the_engines_openrouter_lines_are_matched_to_the_cards_words():
    """openRouterWords looks the engine's sentences up with the name left
    out: they must still be written that way in the engine."""
    import json

    from voice.engines import openrouter as engine

    lines = [engine.GONE.format(name="Grok Voice"), engine.VOICE_GONE.format(name="Grok Voice"),
             engine.NO_LANGUAGE.format(name="Grok Voice", language="Thai"), engine.DOWN.format(name="Grok Voice"),
             engine.BAD_KEY, engine.VOICE_NO_LANGUAGE.format(language="Thai"), engine.NO_CREDITS, "Open Voicebox to use it."]
    got = _run_ts(f"return {json.dumps(lines)}.map((x) => o.openRouterWords(x, 'th'))")
    assert got[:2] == ["OpenRouter no longer offers Grok Voice. Pick another one.",
                       "Grok Voice no longer has that voice. Pick another one."]
    assert got[2].startswith("Grok Voice does not speak ") and "Thai" in got[2] and got[3] == lines[3]
    assert got[4] == "OpenRouter did not accept your key. Remove it above and paste it again."
    assert got[5:] == lines[5:]
    assert not any("Settings > Voice" in line for line in got)


def test_a_key_refused_in_the_voice_card_is_pasted_again_there():
    """The key route's own line, made by the code that makes it, points at
    Settings > AI; under the Voice card's key box it must not."""
    import json

    from llm.providers import openrouter
    from llm.providers.http import error_from

    refused = str(error_from(openrouter.SPEC, 401, {"error": {"code": 401, "message": "No auth"}}))
    other = "Couldn't reach OpenRouter. Check your internet connection."
    assert "Settings \u2192 AI" in refused
    assert _run_ts(f"return {json.dumps([refused, other])}.map(o.keyBoxWords)") == [
        "OpenRouter did not accept your key. Paste it again.", other]
    assert "throw new Error(keyBoxWords(errorText(e)))" in _source("components/OpenRouterVoice.tsx")


def test_running_a_failed_job_again_is_asked_as_the_app():
    api = _flat(_source("lib/api.ts"))
    retry = api[api.index("retryJob:"):api.index("deleteJob:")]
    assert "headers: await sessionHeaders()" in retry


def test_the_pane_is_told_what_the_chosen_voice_maker_takes():
    row = ("{id: 'openrouter', name: 'OpenRouter', ready: true, code: 'ok', message: '', model_name: 'Grok Voice', "
           "paid: true, pace: true, speed: {min: 0.7, max: 1.5}, languages: ['en', 'ko']}")
    got = _run_ts(f"""const row = {row}; const free = {{...row, model_name: 'HeyGen Voice Turbo (free)', paid: false,
        pace: false, speed: null}}; const langs = (engine) => e.languageRows({{engine, engines: [row]}}).map((x) => x.code);
        return [e.engineRow(row), e.engineRow(free), langs('openrouter').sort(), langs('builtin')]""")
    assert got[0] == {"id": "openrouter", "name": "OpenRouter · Grok Voice", "ready": True, "code": "ok", "message": "",
                      "paid": True, "pace": True, "speed": {"min": 0.7, "max": 1.5}}
    assert (got[1]["paid"], got[1]["pace"], got[1]["speed"]) == (False, False, {"min": 0.5, "max": 2})
    assert got[2:] == [["en", "ko"], ["en"]]


def test_a_redo_finds_the_lines_own_voice_after_another_maker_was_chosen():
    got = _run_ts("""const line = {engine: 'openrouter', voice: 'openrouter:a|x', language: 'en', voice_name: 'X', maker: 'A',
        free: false}; return e.usedVoiceRows([line, line, {...line, voice: 'openrouter:b|y', voice_name: 'Y', maker: 'B',
        free: true}, {...line, voice: 'openrouter:c|z', language: 'es'}, {...line, voice: 'openrouter:now|k'},
        {engine: 'kokoro', voice: 'kokoro:af_heart', language: 'en'}], [{id: 'openrouter:now|k'}], 'en')""")
    assert got == [{"id": "openrouter:a|x", "label": "X", "detail": "A · uses your credit", "ready": True},
                   {"id": "openrouter:b|y", "label": "Y", "detail": "B · not for monetised videos", "ready": True}]


def test_a_make_or_redo_that_failed_can_be_tried_again():
    """The page asks for Try again beside every failed make or redo and says
    which it was; the main process takes it away for an editor whose button
    only reads the voices again (forVoicePane, below)."""
    got = _run_ts("""const told = []; const turns = [];
        const body = {detail: {message: 'No credits.', code: 'no_credits'}};
        window.studio = {editor: {voice: async (_id, m) => { told.push(m); return {delivered: true}; }}};
        globalThis.fetch = async () => ({ok: false, status: 402, json: async () => body});
        const ask = (kind, params) => e.onVoiceAsk({project_id: 'p', seq: told.length + 1, kind, params});
        return (async () => {
            for (const engine of ['openrouter', 'elevenlabs', 'voicebox', 'voicestudio', 'custom', 'builtin'])
                for (const [kind, more] of [['voice.make', {lines: ['Hi.']}], ['voice.redo', {line: 'a'.repeat(32), text: 'Hi.'}]])
                    await ask(kind, {engine, voice: engine + ':x', language: 'en', ...more});
            const made = told.filter((m) => m.kind === 'failed'); told.length = 0;
            await ask('voice.options', {});
            return [made.map((m) => [m.retry, m.after, m.text, m.code]), told.map((m) => [m.kind, m.retry])];
        })()""")
    assert got[0] == [[True, after, "No credits.", "no_credits"] for after in ("make", "redo")] * 6
    assert got[1] == [["failed", True]]


def test_try_again_is_offered_only_by_an_editor_that_makes_it_again():
    got = _run_ts("""const m = globalThis.main; const failed = (more) => ({kind: 'failed', re: 3, text: 'No.', retry: true, ...more});
        return [m.hasVoiceRetry(['voice', 'voice-retry']), m.hasVoiceRetry(['voice']), m.hasVoiceRetry(undefined),
            m.forVoicePane(failed({after: 'make'}), true), m.forVoicePane(failed({after: 'redo'}), false),
            m.forVoicePane(failed({}), false), m.forVoicePane({kind: 'done', re: 3}, false),
            m.validVoiceMessage(failed({after: 'make'})) !== null]""")
    said = {"kind": "failed", "re": 3, "text": "No."}
    assert got == [True, False, False, {**said, "retry": True}, {**said, "retry": False}, {**said, "retry": True},
                   {"kind": "done", "re": 3}, True]
    main = (ROOT / "ui" / "src" / "main" / "editor.ts").read_text(encoding="utf-8")
    assert "forVoicePane(message, target.voiceRetry)" in main and "hasVoiceRetry(state.features)" in main


def test_the_pane_says_before_making_that_a_voice_may_not_earn_money():
    got = _run_ts("""const no = {commercial_ok: false}, ask = {commercial_ok: null};
        return [['openrouter', [no, no], ''], ['builtin', [no], ''], ['openrouter', [ask, no], ''], ['openrouter', [], ''],
            ['openrouter', [no], 'Pick another one.']].map(([engine, voices, message]) => e.voicesLine({engine, voices, message}))""")
    assert got == ["Free voices. Not for videos that earn money.", "These voices are not for videos that earn money.",
                   "", "", "Pick another one."]
    assert "message: voicesLine(got)," in _source("lib/editorVoice.ts")


def test_a_refused_key_is_not_called_ready_and_is_said_once():
    card, part = _flat(_source("components/VoiceCard.tsx")), _flat(_source("components/OpenRouterVoice.tsx"))
    assert "{e.optional && e.ready && !e.key_refused && <span" in card
    assert "refused={!!orRow.key_refused && !keyRefused(error)}" in card
    # Read again after a sample that failed, and after one that worked.
    hear = card[card.index("const hear = async"):card.index("return ( <div ref={card}")]
    assert hear.count("await api.voice().then(setStatus, () => undefined)") == 2
    # Under the key and its Remove, so "above" is true.
    assert part.index("<SavedKey row") < part.index("{refused && (") < part.index("<Makers row")


def test_the_openrouter_part_of_the_card():
    part = _source("components/OpenRouterVoice.tsx")
    flat = _flat(part)
    assert untranslated(part) == [] and "fetch(" not in part and "disabled={busy" not in part
    # The key goes through Settings > AI's own routes, and no AI choice is touched.
    assert "api.putAIKey('openrouter', typed)" in flat and ".connectAI('openrouter')" in flat
    for never in ("activateAI", "setTranscription", "setVoiceKey"):
        assert never not in part, never
    # OpenRouter becomes the usual voice only after its key was taken.
    assert flat.index("api.putAIKey(") < flat.index("return speakWithIt()")
    card = _flat(_source("components/VoiceCard.tsx"))
    assert "(e.id === 'openrouter' && !e.has_key)" in card, "nothing is saved before it has a key"
    assert "t('Free. Counts towards your free daily limit.')" in card


def test_the_openrouter_key_is_removed_in_the_voice_card_after_asking():
    """ux:orvoice-1: it pointed at the AI card, which hid the key until
    OpenRouter was clicked there."""
    flat = _flat(_source("components/OpenRouterVoice.tsx"))
    assert flat.count("api.deleteAIKey('openrouter')") == 1 and flat.count("onClick={remove}") == 1
    assert "{asking ? (" in flat and flat.index("{asking ? (") < flat.index("onClick={remove}")
    assert "AI that runs on OpenRouter stops working too." in flat
    # The AI card reads the key again, and the card says which voice speaks now.
    gone = flat[flat.index("api.deleteAIKey('openrouter')"):]
    assert gone.index("tellKeyChanged('voice')") < gone.index("await api.voice()") < gone.index("onRemoved(back)")
    assert "t('Your voice is {name} again.').replace('{name}', () => t(back))" in _flat(_source("components/VoiceCard.tsx"))


def test_what_is_free_what_is_paid_and_where_credits_are_added():
    import json

    card, part = _flat(_source("components/VoiceCard.tsx")), _flat(_source("components/OpenRouterVoice.tsx"))
    assert "builtin: 'Free. Speaks on this PC." in card and "{e.id === 'builtin' && <span" in card
    assert "You pay OpenRouter for what you use; one voice maker is free." in part and "<AddCredits />" in part
    assert "{needsCredits(error) && <AddCredits />}" in card
    # The maker's line about earning money is read without a tooltip.
    assert "{chosen && <p className=\"text-xs text-muted\">{t(chosen.licence_note)}</p>}" in part
    from voice.engines import openrouter as engine

    assert _run_ts(f"return {json.dumps([engine.NO_CREDITS, engine.KEY_LIMIT])}.map(o.needsCredits)") == [True, False]


def test_the_two_cards_tell_each_other_about_the_one_key():
    ai = _flat(_source("components/AICard.tsx"))
    assert "if (next && openRouterKey(next) !== openRouterKey(status)) tellKeyChanged('ai')" in ai
    assert "onKeyChanged('ai'," in ai and "t('Your voice is {name} again.')" in ai
    assert "onKeyChanged('voice', () => void run(() => api.voice()))" in _flat(_source("components/VoiceCard.tsx"))
    assert "tellKeyChanged('voice')" in _source("components/OpenRouterVoice.tsx")
    # Picked here, the key then saved on the other card: the voice follows.
    assert ("if (orRow?.has_key && picked === 'openrouter' && status?.engine !== 'openrouter') saveEngine('openrouter') "
            "}, [orRow?.has_key])") in _flat(_source("components/VoiceCard.tsx"))
