"""The AI Chat box's model picker in the window.

lib/agentModels.ts is run with Node (no imports, so no bundler); the
components are read as source, the way the other UI tests here do it.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent.parent / "ui" / "src" / "renderer" / "src"


def _run(tmp_path, module_name: str, body: str, data=None):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / module_name
    module.write_text((UI / "lib" / module_name).read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "data.json").write_text(json.dumps(data), encoding="utf-8")
    script = (
        f"const m = await import({json.dumps(module.as_uri())});"
        "const fs = await import('node:fs');"
        f"const data = JSON.parse(fs.readFileSync({json.dumps(str(tmp_path / 'data.json'))}, 'utf8'));"
        f"console.log(JSON.stringify((() => {{ {body} }})()));"
    )
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


GROUPS = [
    {"id": "ollama", "label": "Ollama (this PC)", "settings": False, "message": "", "models": [
        {"spec": "ollama/gemma4:e4b", "name": "gemma4:e4b", "tools": True, "note": ""},
        {"spec": "ollama/gemma3:4b", "name": "gemma3:4b", "tools": False, "note": ""}]},
    {"id": "openrouter", "label": "OpenRouter", "settings": False, "message": "", "models": [
        {"spec": "openrouter/google/gemma-4-26b-a4b-it", "name": "Google: Gemma 4 26B A4B", "tools": True,
         "note": ""}]},
    {"id": "openai", "label": "OpenAI", "settings": True, "message": "Add your key in Settings", "models": []},
    {"id": "chatgpt", "label": "ChatGPT plan", "settings": False,
     "message": "The box can't use this plan yet. Choose another model.", "models": []},
]


def test_the_sections_keep_the_engines_order_and_mark_tools(tmp_path):
    sections = _run(tmp_path, "agentModels.ts", "return m.pickerSections(data)", GROUPS)
    assert [s["label"] for s in sections] == ["Ollama (this PC)", "OpenRouter", "OpenAI", "ChatGPT plan"]
    local = sections[0]["options"]
    assert [(o["value"], o["badge"]) for o in local] == [
        ("ollama/gemma4:e4b", "Uses tools"), ("ollama/gemma3:4b", "No tools")]
    assert "can't use tools" in local[1]["tooltip"]


def test_a_provider_without_a_key_is_one_row_that_opens_settings(tmp_path):
    sections = _run(tmp_path, "agentModels.ts", "return m.pickerSections(data)", GROUPS)
    openai = sections[2]["options"]
    assert openai == [{"value": "settings:openai", "name": "", "badge": "Add your key in Settings",
                       "tooltip": "Opens Settings → AI, where you add your key or sign in.", "disabled": False}]
    # A plan that can't run the box is said, and can't be picked.
    assert sections[3]["options"][0]["disabled"] is True
    assert _run(tmp_path, "agentModels.ts", "return [m.settingsProvider('settings:openai'), "
                "m.settingsProvider('ollama/gemma4:e4b')]") == ["openai", ""]


def test_the_closed_picker_shows_the_models_own_name(tmp_path):
    got = _run(tmp_path, "agentModels.ts",
               "return [m.shortName('openrouter/google/gemma-4-26b-a4b-it', data), "
               "m.shortName('anthropic/claude-x', data)]", GROUPS)
    assert got == ["Google: Gemma 4 26B A4B", "claude-x"]


GROUPS_KEYED = [
    {"id": "ollama", "label": "Ollama (this PC)", "settings": False, "has_key": True, "message": "", "models": [
        {"spec": "ollama/gemma4:e4b", "name": "gemma4:e4b", "tools": True, "note": ""},
        {"spec": "ollama/gemma3:4b", "name": "gemma3:4b", "tools": False, "note": ""}]},
    {"id": "openrouter", "label": "OpenRouter", "settings": True, "has_key": False,
     "message": "Add your key in Settings", "models": []},
    {"id": "openai", "label": "OpenAI", "settings": True, "has_key": False, "message": "Add your key in Settings",
     "models": []},
    {"id": "anthropic", "label": "Anthropic Claude", "settings": False, "has_key": True, "message": "", "models": [
        {"spec": "anthropic/claude-x", "name": "Claude X", "tools": True, "note": ""}]},
    {"id": "gemini", "label": "Google Gemini", "settings": False, "has_key": True,
     "message": "Couldn't load the models. Try again in a moment.", "models": []},
    {"id": "chatgpt", "label": "ChatGPT plan", "settings": True, "has_key": False, "message": "Sign in in Settings",
     "models": []},
]


def _dropdowns(tmp_path, groups, value):
    return _run(tmp_path, "agentModels.ts", "return m.pickerDropdowns(data[0], data[1])", [groups, value])


def test_three_dropdowns_in_his_order(tmp_path):
    got = _dropdowns(tmp_path, GROUPS_KEYED, "ollama/gemma4:e4b")
    assert [d["name"] for d in got] == ["Ollama", "OpenRouter", "Provider key"]
    assert [d["id"] for d in got] == ["ollama", "openrouter", "provider"]
    # Only the dropdown holding the box's model is marked as chosen.
    assert [d["chosen"] for d in got] == [True, False, False]
    ollama = got[0]["sections"]
    assert len(ollama) == 1 and ollama[0]["label"] == ""
    assert [(o["value"], o["badge"]) for o in ollama[0]["options"]] == [
        ("ollama/gemma4:e4b", "Uses tools"), ("ollama/gemma3:4b", "No tools")]


def test_openrouter_without_a_key_says_add_your_openrouter_key(tmp_path):
    router = _dropdowns(tmp_path, GROUPS_KEYED, "")[1]["sections"]
    assert router == [{"label": "", "options": [{
        "value": "settings:openrouter", "name": "", "badge": "Add your OpenRouter key in Settings",
        "tooltip": "Opens Settings → AI, where you add your key or sign in.", "disabled": False}]}]
    keyed = _dropdowns(tmp_path, GROUPS, "openrouter/google/gemma-4-26b-a4b-it")[1]
    assert keyed["chosen"] is True
    assert [o["value"] for o in keyed["sections"][0]["options"]] == ["openrouter/google/gemma-4-26b-a4b-it"]


def test_provider_key_lists_only_providers_with_a_key_grouped_by_provider(tmp_path):
    provider = _dropdowns(tmp_path, GROUPS_KEYED, "anthropic/claude-x")[2]
    assert provider["chosen"] is True
    # OpenAI (no key) and the ChatGPT plan (not signed in) are left out.
    assert [s["label"] for s in provider["sections"]] == ["Anthropic Claude", "Google Gemini"]
    assert provider["sections"][0]["options"][0]["value"] == "anthropic/claude-x"
    # A provider with a key whose list failed says so, and can't be picked.
    assert provider["sections"][1]["options"][0]["disabled"] is True


def test_provider_key_with_no_key_at_all_is_one_row(tmp_path):
    none = [g for g in GROUPS_KEYED if g["id"] not in ("anthropic", "gemini")]
    provider = _dropdowns(tmp_path, none, "")[2]
    assert provider["sections"] == [{"label": "", "options": [{
        "value": "settings:openai", "name": "", "badge": "Add a provider key in Settings",
        "tooltip": "Opens Settings → AI, where you add your key or sign in.", "disabled": False}]}]
    # Before the list has come back, nothing claims a key is missing.
    assert _dropdowns(tmp_path, [], "")[2]["sections"] == []


def test_a_model_not_in_the_list_still_shows_in_its_own_dropdown(tmp_path):
    got = _run(tmp_path, "agentModels.ts",
               "return ['ollama/x', 'openrouter/a/b', 'deepseek/y'].map(m.dropdownOf)")
    assert got == ["ollama", "openrouter", "provider"]


def test_the_picker_is_a_source_then_that_sources_models():
    """Like Settings → AI: one small source choice, then one model dropdown
    (and, for Provider key only, the provider between them). One compact row,
    never three dropdowns always shown."""
    picker = (UI / "components" / "AssistantModelPicker.tsx").read_text(encoding="utf-8")
    assert "sourceModels(groups, value, source, provider)" in picker
    assert "pickerDropdowns(" not in picker and "dropdowns.map(" not in picker
    # The source select, the Provider key's provider select, the model select.
    assert picker.count("<select") == 3
    assert "{source === 'provider' && providers.length > 0 && (" in picker
    assert "sources.map((s) =>" in picker and "data-picker-source" in picker and "data-picker-model" in picker
    assert 'className="flex items-center gap-1 min-w-0" role="group"' in picker
    assert "grid-cols-3" not in picker and "@container" not in picker
    # The chosen model's full name is in its dropdown's tooltip, and the
    # box-only rule is kept.
    assert "`${fullName()}. ${t(sourceInfo.tooltip)} ${boxOnly}`" in picker
    assert "your clips are still picked by the model chosen in the sidebar" in picker
    # The chosen one is highlighted.
    assert "!border-accent text-accent" in picker
    assert "Manage models in Settings" not in picker and "MANAGE" not in picker
    # Choosing only ever changes the box's model, and only from the model
    # dropdown: the source's onChange sets the source and nothing else.
    assert picker.count("onChoose(picked)") == 1
    source_select = picker[picker.index("data-picker-source"):picker.index("sources.map((s) =>")]
    assert "setSource(e.target.value as DropdownId)" in source_select
    assert "onChoose" not in source_select and "setProvider" not in source_select


def test_the_box_sends_its_model_and_never_switches_the_apps():
    box = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    picker = (UI / "components" / "AssistantModelPicker.tsx").read_text(encoding="utf-8")
    assert "api.agentChat(text, history, seedOptions(), model, where, run, {" in box
    assert "api.chooseAgentModel(spec)" in box
    assert "<AssistantModelPicker" in box
    # Its picker is in both the ready box and the not-ready one, so a model
    # that can't run can be swapped from where the message is.
    assert box.count("{picker}") == 2
    for source in (box, picker):
        assert "activateModel" not in source and "activateAI" not in source
    assert "openAISetup(setup)" in picker and "openAISetup(settingsFor)" in box


def test_the_ui_strings_go_through_t_and_have_no_em_dashes():
    for name in ("Assistant.tsx", "AssistantModelPicker.tsx"):
        source = (UI / "components" / name).read_text(encoding="utf-8")
        for value in re.findall(r"""\b(?:placeholder|title|aria-label)\s*=\s*(['"])(.*?)\1""", source):
            raise AssertionError(f"{name}: hard-coded attribute {value[1]}")
        assert "—" not in re.sub(r"(?s)/\*.*?\*/|//[^\n]*", "", source), name
    lib = (UI / "lib" / "agentModels.ts").read_text(encoding="utf-8")
    assert "—" not in re.sub(r"(?s)/\*.*?\*/|//[^\n]*", "", lib)


def test_the_cloud_model_label_is_shared_by_the_sidebar_and_the_dashboard(tmp_path):
    status = {"active": {"provider": "openrouter", "model": "google/gemma-4-26b-a4b-it", "local": False},
              "providers": [{"id": "openrouter", "label": "OpenRouter"}], "signin": []}
    local = {**status, "active": {"provider": "ollama", "model": "gemma3:4b", "local": True}}
    got = _run(tmp_path, "activeModel.ts", "return [m.cloudModelLabel(data[0]), m.cloudModelLabel(data[1])]",
               [status, local])
    assert got == ["OpenRouter · google/gemma-4-26b-a4b-it", ""]
    for page in ("components/ModelSwitcher.tsx", "pages/Dashboard.tsx"):
        assert "cloudModelLabel" in (UI / page).read_text(encoding="utf-8"), page
    dashboard = (UI / "pages" / "Dashboard.tsx").read_text(encoding="utf-8")
    assert "{cloudModel || settings.model}" in dashboard


def test_choosing_a_model_says_checking_until_the_engine_answers():
    # The box looked ready for about 7 s after a pick, before the check said
    # whether that model could run at all.
    box = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    choose = box[box.index("const chooseModel"):box.index("const picker")]
    assert choose.index("setReady(null)") < choose.index("api.chooseAgentModel(spec)")
    # A slower answer for an earlier pick never overrides the latest one.
    assert "const still = (): boolean => seq === pickSeq.current" in choose
    assert "if (still()) showStatus(status)" in choose and "if (!still()) return" in choose
    # Picked while the engine is away: asked again until it answers, and no raw "Failed to fetch".
    assert "stopStatus.current = untilAnswered(" in choose
    assert re.search(r"placeholder=\{\s*ready === null\s*\? t\('Checking…'\)", box)


# ---- source first, then that source's models (like Settings → AI) -----------

def _source(tmp_path, body, data):
    return _run(tmp_path, "agentModels.ts", body, data)


def _values(dropdown):
    return [o["value"] for s in dropdown["sections"] for o in s["options"]]


def test_the_sources_are_his_three_in_his_order(tmp_path):
    got = _source(tmp_path, "return m.SOURCES.map((s) => [s.id, s.name])", None)
    assert got == [["ollama", "Ollama (this PC)"], ["openrouter", "OpenRouter"], ["provider", "Provider key"]]


def test_a_local_server_is_its_own_source_never_a_provider_key(tmp_path):
    server = {"id": "local_server", "label": "Local server", "settings": False, "has_key": True, "message": "",
              "models": [{"spec": "local_server/m", "name": "m", "tools": True, "note": ""}]}
    body = """
    const [groups, value] = data;
    return [m.sourcesFor(groups, value).map((s) => s.name), m.startSource(value),
            m.sourceModels(groups, value, 'server'), m.providerChoices(groups).map((c) => c.value)];
    """
    names, start, models, providers = _source(tmp_path, body, [[*GROUPS_KEYED, server], "local_server/m"])
    assert names == ["Ollama (this PC)", "OpenRouter", "Provider key", "Local server"]
    assert start == "server"
    assert _values(models) == ["local_server/m"] and models["chosen"] is True
    assert "local_server" not in providers
    # Nobody else sees the choice.
    names = _source(tmp_path, "return m.sourcesFor(data, 'ollama/gemma4:e4b').map((s) => s.name)", GROUPS_KEYED)
    assert names == ["Ollama (this PC)", "OpenRouter", "Provider key"]


def test_the_sidebar_and_the_box_follow_the_switch_and_name_no_key():
    sidebar = (UI / "components" / "ModelSwitcher.tsx").read_text(encoding="utf-8")
    box = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    pages = [(UI / "pages" / name).read_text(encoding="utf-8") for name in ("Models.tsx", "Dashboard.tsx")]
    for source in (sidebar, box, *pages):
        assert "window.addEventListener(AI_CHANGED" in source
    assert "t('Your own server · change in Advanced settings')" in sidebar
    assert "openAISetup('local_server')" in sidebar


def test_every_way_to_change_the_apps_ai_tells_the_app():
    # "Use" on the Models page didn't: AI Chat stayed on the local server, and
    # asked it, until a restart.
    callers = 0
    for path in UI.rglob("*.tsx"):
        source = path.read_text(encoding="utf-8")
        for part in source.split("api.activateModel(")[1:]:
            callers += 1
            assert "tellAIChanged()" in part[:120], path.name
    assert callers == 2  # the Models page and the sidebar
    card = (UI / "components" / "AICard.tsx").read_text(encoding="utf-8")
    assert "if (next) tellAIChanged()" in card
    for part in card.split("api.activateAI(")[:-1]:
        assert "run(" in part[-60:]
    # Changed by something else (a tool using the API): the sidebar's own look tells it.
    sidebar = (UI / "components" / "ModelSwitcher.tsx").read_text(encoding="utf-8")
    assert "refresh().then((changed) => changed && tellAIChanged())" in sidebar


def test_the_local_server_section_shows_no_outdated_test_or_hidden_key():
    from llm.providers import local_server as ls

    card = (UI / "components" / "LocalServerCard.tsx").read_text(encoding="utf-8")
    # The last line follows the switch as it is now, in the engine's own words.
    ends = card[card.index("const summary ="):]
    assert ends.index("view?.in_use") < ends.index(f"t('{ls.ALL_OK_IN_USE}')") < ends.index(f"t('{ls.ALL_OK}')")
    save = card[card.index("const saveKey"):card.index("const chooseModel")]
    assert "setResult(null)" in save
    untick = card[card.index("setNeedsKey(e.target.checked)"):]
    assert "setKey('')" in untick[:120]
    follow = card[card.index("const got = await answer"):card.index("const test = async")]
    assert "void refreshModels()" in follow


def test_ai_chat_rechecks_after_a_test_an_address_and_a_key():
    card = (UI / "components" / "LocalServerCard.tsx").read_text(encoding="utf-8")
    assert "void follow()" in card and "await follow()" in card[card.index("api.testLocalServer()"):]
    for call in ("const got = await answer", ".saveLocalServer({ address: value })", "api.putLocalServerKey(key)",
                 "api.deleteLocalServerKey()", "api.saveLocalServer({ model })", "api.useLocalServer(on)"):
        after = card[card.index(call):]
        assert "tellTheApp()" in after[:260], call


def test_only_the_chosen_sources_models_are_listed(tmp_path):
    body = """
    const [groups, value] = data;
    return ['ollama', 'openrouter', 'provider'].map((s) => m.sourceModels(groups, value, s, 'anthropic'));
    """
    ollama, router, provider = _source(tmp_path, body, [GROUPS_KEYED, "ollama/gemma4:e4b"])
    # Ollama: Ollama's models only. No OpenRouter rows, no key rows.
    assert _values(ollama) == ["ollama/gemma4:e4b", "ollama/gemma3:4b"]
    assert not any(v.startswith(("openrouter", "settings:", "anthropic")) for v in _values(ollama))
    assert ollama["chosen"] is True
    # OpenRouter (no key here): only the one row that opens Settings.
    assert _values(router) == ["settings:openrouter"]
    # Provider key, Anthropic chosen: Anthropic's models only.
    assert _values(provider) == ["anthropic/claude-x"]
    assert provider["chosen"] is False
    keyed = _source(tmp_path, "return m.sourceModels(data[0], data[1], 'openrouter')",
                    [GROUPS, "ollama/gemma4:e4b"])
    assert _values(keyed) == ["openrouter/google/gemma-4-26b-a4b-it"] and keyed["chosen"] is False


def test_the_source_starts_on_the_model_in_use(tmp_path):
    got = _source(tmp_path, "return data.map(m.startSource)",
                  ["ollama/gemma4:e4b", "openrouter/google/gemma-4-26b-a4b-it", "anthropic/claude-x", ""])
    # Before there is a model: Ollama, this PC.
    assert got == ["ollama", "openrouter", "provider", "ollama"]
    body = """
    const g = data;
    return [m.startProvider(g, 'anthropic/claude-x'), m.startProvider(g, 'ollama/gemma4:e4b'),
            m.startProvider(g.filter((x) => x.id !== 'anthropic' && x.id !== 'gemini'), ''),
            m.providerOf('anthropic/claude-x', g), m.providerOf('deepseek/y', g)];
    """
    # The model's own provider; else the first with a key; else none.
    assert _source(tmp_path, body, GROUPS_KEYED) == ["anthropic", "anthropic", "", "anthropic", "deepseek"]


def test_provider_key_lists_the_providers_like_settings(tmp_path):
    got = _source(tmp_path, "return m.providerChoices(data)", GROUPS_KEYED)
    # Keyed first, then the ones that only open Settings; the ChatGPT plan
    # without a sign-in opens Settings too, and Ollama/OpenRouter never show.
    assert [(c["value"], c["hasKey"]) for c in got] == [
        ("anthropic", True), ("gemini", True), ("settings:openai", False), ("settings:chatgpt", False)]
    assert got[2]["badge"] == "Add your key in Settings"
    # No provider with a key: the model dropdown is one row to Settings.
    none = [g for g in GROUPS_KEYED if g["id"] not in ("anthropic", "gemini")]
    row = _source(tmp_path, "return m.sourceModels(data, '', 'provider', '')", none)
    assert _values(row) == ["settings:openai"]


def test_changing_the_source_does_not_change_the_model(tmp_path):
    """The lists are worked out from the source alone; the value (the model
    in use) is never rewritten, and the picker's source change never calls
    onChoose (checked in the component test above)."""
    body = """
    const [groups, value] = data;
    const before = value;
    const shown = ['openrouter', 'provider', 'ollama'].map((s) => m.sourceModels(groups, value, s, '').chosen);
    return [before === value, shown];
    """
    same, shown = _source(tmp_path, body, [GROUPS, "ollama/gemma4:e4b"])
    assert same is True
    # Only the Ollama list holds it; the others show "Choose a model".
    assert shown == [False, False, True]
    picker = (UI / "components" / "AssistantModelPicker.tsx").read_text(encoding="utf-8")
    assert "t('Choose a model')" in picker
    # The source follows the model only when the model itself changes.
    assert "if (shownFor.current === value) return" in picker


def test_a_local_server_refusal_does_not_ask_for_a_key():
    """AI Chat's link under a refusal opens Advanced settings for the local
    server (#363); "Add your key" is for the providers."""
    src = (Path(__file__).resolve().parents[1] / "ui/src/renderer/src/components/Assistant.tsx").read_text(
        encoding="utf-8")
    assert "settingsFor === SERVER_ID ? t('Open Advanced settings') : t('Add your key in Settings')" in src


def test_nothing_is_asked_while_the_list_shown_is_not_the_model_in_uses():
    # "Ollama (this PC)" chosen with no model yet: Ask went to the AI before.
    picker = (UI / "components" / "AssistantModelPicker.tsx").read_text(encoding="utf-8")
    box = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    assert "const unpicked = !!value && !holds" in picker
    assert "onUnpicked={setUnpicked}" in box and "disabled={busy || unpicked ||" in box
    assert "if (unpicked && !options.remake) return" in box


def test_ai_chats_refusals_are_the_sentence_alone():
    api = (UI / "lib" / "api.ts").read_text(encoding="utf-8")
    for path in ("'/agent/chat'", "'/agent/model'"):
        assert "plainRequest<" in api[:api.index(path)][-1300:], path


def test_the_local_server_section_uses_a_typed_key_and_keeps_a_running_test():
    card = (UI / "components" / "LocalServerCard.tsx").read_text(encoding="utf-8")
    assert "if (e.key === 'Enter') void saveKey()" in card
    assert "!(await saveKey())" in card[card.index("const test = async"):]
    assert "let running:" in card[:card.index("export default function")]
