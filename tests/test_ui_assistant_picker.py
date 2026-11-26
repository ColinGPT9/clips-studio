"""The Ask Clips Kitty box's model picker in the window.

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


def test_the_picker_is_three_selects_and_no_long_list():
    picker = (UI / "components" / "AssistantModelPicker.tsx").read_text(encoding="utf-8")
    assert "pickerDropdowns(groups, value)" in picker
    assert picker.count("<select") == 1 and "dropdowns.map(one)" in picker
    # Side by side when the panel is wide; one per row, each with its name
    # before it, when it is narrow, so model names stay readable.
    assert 'grid grid-cols-1 @[34rem]:grid-cols-3' in picker
    assert '@container' in picker and '@[34rem]:hidden' in picker
    # The chosen model's full name is in its dropdown's tooltip.
    assert 'title={holds && value ? `${fullName(d)}. ${tip}` : tip}' in picker
    # The chosen one is highlighted; the others show their own name.
    assert "!border-accent text-accent" in picker and "{t(d.name)}" in picker
    assert "Manage models in Settings" not in picker and "MANAGE" not in picker
    # Choosing only ever changes the box's model.
    assert "onChoose(picked)" in picker


def test_the_box_sends_its_model_and_never_switches_the_apps():
    box = (UI / "components" / "Assistant.tsx").read_text(encoding="utf-8")
    picker = (UI / "components" / "AssistantModelPicker.tsx").read_text(encoding="utf-8")
    assert "api.agentChat(text, history, seedOptions(), model, where)" in box
    assert "api.chooseAgentModel(spec)" in box
    assert "<AssistantModelPicker" in box
    # Its picker is in both the ready box and the not-ready one, so a model
    # that can't run can be swapped from where the message is.
    assert box.count("{picker}") == 2
    for source in (box, picker):
        assert "activateModel" not in source and "activateAI" not in source
    assert "openAISetup(provider)" in picker and "openAISetup(settingsFor)" in box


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
    assert choose.index("setReady(null)") < choose.index("await api.chooseAgentModel(spec)")
    # A slower answer for an earlier pick never overrides the latest one.
    assert choose.count("seq === pickSeq.current") + choose.count("seq !== pickSeq.current") == 2
    assert "placeholder={ready === null ? t('Checking…')" in box
