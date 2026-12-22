"""Setup says how big its download is, and warns a PC with too little memory."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from core import preflight
from llm.manager import RECOMMENDATIONS, download_gb, recommend_for

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "ui" / "src" / "renderer" / "src"


# ---- the size --------------------------------------------------------------------------


def test_every_recommended_model_has_its_size():
    """A model added or changed without its size would leave setup with "several GB"."""
    for _hardware, model, _note, gb in RECOMMENDATIONS:
        assert isinstance(gb, int) and 1 <= gb < 100, model
    for vram in (None, 4, 6, 8, 12, 24):
        for vendor in (None, "amd", "intel"):
            rec = recommend_for(vram, vendor=vendor)
            assert download_gb(rec.get("first_pull") or rec["model"]), rec
    assert download_gb("qwen3:8b") is None


def test_the_models_route_says_what_setup_downloads(tmp_path, monkeypatch):
    for module in ("fastapi", "httpx", "yaml", "numpy", "yt_dlp"):
        pytest.importorskip(module)
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    import llm.manager
    import server.api
    from main import BUNDLED_CONFIG, load_config

    settings = tmp_path / "settings.yaml"
    shutil.copy(ROOT / "config" / "settings.yaml", settings)
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path / "data")
    monkeypatch.setattr(llm.manager, "installed_models", lambda host, timeout=15: [])
    client = TestClient(server.api.create_app(config, settings), base_url="http://127.0.0.1")
    monkeypatch.setattr(server.api, "_gpu_sizing", lambda: (12.0, None))
    rec = client.get("/models").json()["recommended"]
    assert (rec["model"], rec["size_gb"]) == ("gemma3:12b", 8)
    # An AMD card's setup starts with the small model: its size, not the big one's.
    card = SimpleNamespace(vendor="amd", name="AMD Radeon", integrated=False)
    monkeypatch.setattr(server.api, "_gpu_sizing", lambda: (16.0, card))
    rec = client.get("/models").json()["recommended"]
    assert (rec["first_pull"], rec["size_gb"]) == ("gemma3:4b", 3)


def _said(tmp_path, cases: list) -> list:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    copy = tmp_path / "setupDownloads.ts"
    copy.write_text((SRC / "lib" / "setupDownloads.ts").read_text(encoding="utf-8"), encoding="utf-8")
    script = tmp_path / "run.mjs"
    script.write_text(f"import {{ setupDownloads }} from {json.dumps(copy.as_uri())};"
                      f"console.log(JSON.stringify({json.dumps(cases)}.map((c) => setupDownloads(c, (s) => s))))",
                      encoding="utf-8")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", str(script)],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_the_first_page_says_how_much_and_promises_no_time(tmp_path):
    pc = {"modelThere": False, "ownAi": False, "model": "gemma:7b", "sizeGb": 5, "cardSpeech": "", "speechMissing": False}
    fresh, asking, there, cloud, card, source = _said(tmp_path, [
        pc, {**pc, "model": None, "sizeGb": None}, {**pc, "modelThere": True}, {**pc, "ownAi": True},
        {**pc, "modelThere": True, "cardSpeech": "1.95 GB"}, {**pc, "speechMissing": True}])
    assert fresh == {"size": "about 5 GB", "also": "", "line":
                     "This PC downloads the AI model gemma:7b, about 5 GB. How long that takes depends on your internet connection."}
    assert asking["size"] == "" and "several GB" in asking["line"]
    assert there["line"] == "The AI model is already on this PC, so nothing big is downloaded."
    assert "no AI model is downloaded" in cloud["line"]
    assert "nothing big" not in card["line"] and "another 1.95 GB" in card["also"]
    assert source["also"] == "The first video also downloads the speech-to-text model, once: up to 3 GB."
    for said in (fresh, asking, there, cloud, card, source):
        assert not re.search(r"minute|hour", said["line"] + said["also"])
    wizard = (SRC / "components" / "SetupWizard.tsx").read_text(encoding="utf-8")
    assert "about a minute" not in wizard
    assert "{downloads.line}" in wizard and "(${downloads.size})" in wizard


# ---- the memory ------------------------------------------------------------------------


@pytest.mark.parametrize(("installed", "usable", "said"), [
    (8, 7.8, 8), (12, 11.7, 12), (4, 3.9, 4),
    (16, 15.8, None), (16, 13.4, None), (16, 16, None), (32, 31.7, None),
    (None, 7.3, 8), (None, 13.6, 14), (None, 14.0, None), (None, 15.8, None), (None, 31.7, None),
    (None, None, None),
])
def test_only_a_pc_with_less_than_16_gb_is_warned(monkeypatch, installed, usable, said):
    monkeypatch.setattr(preflight, "installed_memory_gb", lambda: installed)
    monkeypatch.setattr(preflight, "usable_memory_gb", lambda: usable)
    check = preflight.check_memory()
    if said is None:
        assert check is None
        return
    assert check.name == "memory" and not check.ok and check.blocking is False
    assert check.detail == f"{said} GB of memory"          # the wizard reads the number
    assert check.fix.startswith(f"This PC has {said} GB of memory") and "OpenRouter" in check.fix


def test_the_warning_is_only_for_ai_on_this_pc_and_never_stops_anyone(monkeypatch, tmp_path):
    monkeypatch.setattr(preflight, "installed_memory_gb", lambda: 8)
    monkeypatch.setattr(preflight, "check_ollama", lambda host, model: [])
    base = {"paths": {"data_dir": str(tmp_path)}}
    local = preflight.run({**base, "model": "gemma:7b"})
    assert "memory" in {c.name for c in local.checks}
    assert not any(c.blocking for c in local.checks if c.name == "memory")
    online = preflight.run({**base, "llm": {"backend": "openrouter/some/model", "data_dir": str(tmp_path)}})
    assert "memory" not in {c.name for c in online.checks}


def test_the_memory_is_read_without_ever_raising():
    installed, usable = preflight.installed_memory_gb(), preflight.usable_memory_gb()
    assert installed is None or 1 <= installed < 10000
    if installed and usable:
        assert usable <= installed + 0.1


def test_setup_and_settings_say_it_through_the_openrouter_prompt():
    wizard = (SRC / "components" / "SetupWizard.tsx").read_text(encoding="utf-8")
    prompt = (SRC / "components" / "LowMemoryPrompt.tsx").read_text(encoding="utf-8")
    assert "<OpenRouterPrompt" in prompt
    assert "This PC has {n} GB of memory, and Clips Kitty is made for 16 GB." in prompt
    # On the first page too: the next one starts the download by itself.
    first, second = wizard.index("{step === 0 && ("), wizard.index("{step === 1 && (")
    line = 'check={lowMemory} onSetup={finish} />'
    assert wizard.count(line) == 2
    assert first < wizard.index(line) < second < wizard.rindex(line)
    assert "c.name !== 'memory' && speechShown(c, shown)" in wizard      # not again as a row
    assert wizard.count(".filter((c) => ") == 2 and wizard.count("rowShown(c, ") == 2
    # Not blocking, so not in Settings' list of missing things: a line of its own.
    settings = (SRC / "pages" / "Settings.tsx").read_text(encoding="utf-8")
    card = settings[settings.index("function SetupCard("):settings.index("function NotificationsCard(")]
    assert "find((c) => c.name === 'memory')" in card and "{lowMemory && <LowMemoryPrompt check={lowMemory} />}" in card
    assert "addEventListener(AI_CHANGED, read)" in card


def test_set_up_openrouter_works_with_settings_already_open():
    """Setup run again from Settings: the AI card is there already, so it has
    to hear the ask, not only read it when it mounts."""
    card = (SRC / "components" / "AICard.tsx").read_text(encoding="utf-8")
    assert "addEventListener('open-settings', asked)" in card
    assert "[hint, ask, status]" in card and "-${ask}`}" in card
