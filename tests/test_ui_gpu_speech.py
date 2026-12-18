"""The screens for the AMD/Intel speech model download (#227, #296).

The screens have no React test harness, so what they must keep doing is
checked in their source, as the other test_ui_* files do:

- Settings (Setup) shows components/GpuSpeechRow, which renders nothing
  unless the engine says this PC is offered the model (NVIDIA and CPU-only
  PCs never see it), and has Download, a progress bar and Cancel.
- The setup wizard offers it ticked, with the size shown, and starts it only
  from the Continue button: nothing downloads by itself.
- The words go through t().
- The client calls the routes the engine has.
"""

import re
from pathlib import Path

from test_ui_i18n_editor import untranslated

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src" / "renderer" / "src"


def _source(relative: str) -> str:
    return (UI / relative).read_text(encoding="utf-8")


def test_the_row_shows_nothing_unless_the_engine_offers_it():
    row = _source("components/GpuSpeechRow.tsx")
    assert "if (!info || !info.offered) return null" in row


def test_the_row_has_download_progress_and_cancel():
    row = _source("components/GpuSpeechRow.tsx")
    assert "api.gpuSpeechDownload()" in row and "api.gpuSpeechCancel()" in row
    assert 'role="progressbar"' in row and "t('Cancel')" in row and "t('Download')" in row
    assert "info.size_text" in row
    assert "runs on the processor until you download" in row


def test_the_row_downloads_only_on_a_click():
    row = _source("components/GpuSpeechRow.tsx")
    # The only call sits in the Download button's handler.
    assert row.count("api.gpuSpeechDownload()") == 1
    assert re.search(r"const download = async \(\): Promise<void> => \{[^}]*api\.gpuSpeechDownload\(\)", row)
    assert "onClick={() => void download()}" in row


def test_the_wizard_offers_it_ticked_and_starts_it_from_continue_only():
    wizard = _source("components/SetupWizard.tsx")
    assert "const [speechTick, setSpeechTick] = useState(true)" in wizard
    assert "Download speech-to-text for your graphics card" in wizard and "speechSize(speech)" in wizard
    assert wizard.count("api\n        .gpuSpeechDownload()") + wizard.count("api.gpuSpeechDownload()") == 1
    start = wizard.index("const next = (): void => {")
    body = wizard[start:wizard.index("setStep((n) => n + 1)", start)]
    assert "gpuSpeechDownload()" in body and "speechTick" in body and "step === 1" in body
    assert "<button className=\"btn-accent\" onClick={next}>" in wizard
    # The "Skip setup" link never starts it.
    finish = wizard[wizard.index("const finish = (): void => {"):]
    assert "gpuSpeechDownload" not in finish[:finish.index("}")]


def test_settings_shows_the_row_in_setup():
    settings = _source("pages/Settings.tsx")
    assert "<GpuSpeechRow info={speech} refresh={refreshSpeech} />" in settings
    assert "useGpuSpeech()" in settings


def test_the_new_words_go_through_t():
    assert untranslated(_source("components/GpuSpeechRow.tsx")) == []


def test_the_client_calls_the_engines_routes():
    api = _source("lib/api.ts")
    server = (ROOT / "server" / "api.py").read_text(encoding="utf-8")
    for path in ("/models/gpu-speech", "/models/gpu-speech/download", "/models/gpu-speech/cancel"):
        assert f"'{path}'" in api
        assert f'"{path}"' in server


def test_the_wizard_shows_one_prompt_for_one_download():
    """While the box (or its progress row) is on screen, the setup check's own
    "Speech-to-text model" row, which points to Settings, is left out."""
    wizard = _source("components/SetupWizard.tsx")
    assert "c.name === 'gpu_speech'" in wizard
    assert "pre.checks.filter((c) => speechShown(c, offerSpeech))" in wizard
    assert "speechShown(c, !!speech?.offered)" in wizard
    # The box keeps its size and says when it downloads.
    assert "speechSize(speech)" in wizard and "It downloads when you press Continue." in wizard


def test_after_a_cut_download_the_button_says_what_is_left():
    row = _source("components/GpuSpeechRow.tsx")
    assert "export function speechSize(info: GpuSpeech): string" in row
    assert "t('{size} left')" in row and "info.missing_text" in row
    assert "{`${t('Download')} (${speechSize(info)})`}" in row
    assert "missing_text: string" in _source("lib/types.ts")


def test_the_row_names_the_card_before_the_download():
    row = _source("components/GpuSpeechRow.tsx")
    before = row[row.index("const stopped ="):]
    assert "t('Your graphics card:')" in before and "info.card" in before
