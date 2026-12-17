"""AI Chat's microphone in the window, in Electron and in the Store package.

- lib/dictation.ts (the recording, the words at the cursor, the plain lines)
  and main/mediaPermissions.ts (who may use the microphone) are run with
  Node; the components are read as source, as the other UI tests here do.
- ui/build/appxManifest.cjs (the microphone in the Store manifest) is run
  with Node on electron-builder's own template when it is installed, and on
  a copy of it otherwise; scripts/msix_capabilities.py checks a package.
"""

import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui"
SRC = UI / "src"
LIB = SRC / "renderer" / "src" / "lib"
COMPONENTS = SRC / "renderer" / "src" / "components"
MAIN = SRC / "main"


def _node(script: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _run_ts(tmp_path, source: Path, body: str):
    copy = tmp_path / source.name
    copy.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    return _node(
        f"const m = await import({json.dumps(copy.as_uri())});"
        f"const out = await (async () => {{ {body} }})();"
        "console.log(JSON.stringify(out));"
        "process.exit(0);"
    )


def _src(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---- lib/dictation.ts ----------------------------------------------------------------


def test_the_listening_clock(tmp_path):
    out = _run_ts(tmp_path, LIB / "dictation.ts",
                  "return [0, 7.9, 59, 60, 90.2, 120, -3, NaN].map(m.elapsedLabel)")
    assert out == ["0:00", "0:07", "0:59", "1:00", "1:30", "2:00", "0:00", "0:00"]


def test_words_go_in_at_the_cursor(tmp_path):
    out = _run_ts(tmp_path, LIB / "dictation.ts", """
      return [
        m.insertAtCursor('', ' make three Shorts ', 0, 0),
        m.insertAtCursor('Clip this', 'from the start', 9, 9),
        m.insertAtCursor('Make  Shorts', 'three', 5, 5),
        m.insertAtCursor('Make Shorts.', 'three', 4, 4),
        m.insertAtCursor('Make two Shorts', 'three', 5, 8),
        m.insertAtCursor('Make Shorts', 'please', null, null),
        m.insertAtCursor('Make', '   ', 2, 2),
        m.insertAtCursor('abc', 'x', 99, 99),
      ]
    """)
    assert out[0] == {"value": "make three Shorts", "caret": 17}
    assert out[1] == {"value": "Clip this from the start", "caret": 24}
    assert out[2] == {"value": "Make three Shorts", "caret": 10}
    assert out[3] == {"value": "Make three Shorts.", "caret": 10}
    assert out[4] == {"value": "Make three Shorts", "caret": 10}
    assert out[5] == {"value": "Make Shorts please", "caret": 18}
    assert out[6] == {"value": "Make", "caret": 2}
    assert out[7] == {"value": "abc x", "caret": 5}


def test_plain_lines_for_a_microphone_that_cannot_listen(tmp_path):
    out = _run_ts(tmp_path, LIB / "dictation.ts", """
      const t = (s) => s
      return ['NotFoundError', 'NotAllowedError', 'NotReadableError', 'NoMediaRecorder', 'Weird', null]
        .map((name) => m.micProblem(name ? { name } : null, t))
    """)
    assert out[0] == "No microphone was found. Plug one in and try again."
    assert "Settings > Privacy > Microphone" in out[1] and out[1].startswith("Windows is blocking")
    assert "Another app" in out[2]
    assert out[3] == "This window cannot record sound."
    assert out[4] == out[5] == "The microphone could not be opened."
    for line in out:
        assert "\u2014" not in line   # no em dashes in new words


def test_the_recording_format(tmp_path):
    out = _run_ts(tmp_path, LIB / "dictation.ts", """
      return [
        m.pickMimeType(() => true),
        m.pickMimeType((t) => t === 'audio/webm'),
        m.pickMimeType((t) => t.startsWith('audio/ogg')),
        m.pickMimeType(() => false),
        m.pickMimeType(() => { throw new Error('x') }),
      ]
    """)
    assert out == ["audio/webm;codecs=opus", "audio/webm", "audio/ogg;codecs=opus", "", ""]


_FAKE_MEDIA = """
  const log = []
  const track = { stop: () => log.push('track stopped') }
  const stream = { getTracks: () => [track] }
  class FakeRecorder {
    static isTypeSupported(t) { return t === 'audio/webm;codecs=opus' }
    constructor(s, opts) { this.mimeType = opts?.mimeType ?? ''; log.push('recorder ' + this.mimeType) }
    start(ms) { log.push('start ' + ms); this.ondataavailable({ data: new Blob(['abc']) }) }
    stop() {
      log.push('stop')
      this.ondataavailable({ data: new Blob(['de']) })
      setTimeout(() => this.onstop && this.onstop(), 0)
    }
  }
  const asked = []
  const deps = { getUserMedia: async (c) => { asked.push(c); return stream }, MediaRecorder: FakeRecorder }
"""


def test_a_recording_asks_for_sound_only_and_lets_the_microphone_go(tmp_path):
    out = _run_ts(tmp_path, LIB / "dictation.ts", _FAKE_MEDIA + """
      const rec = await m.startRecording(deps)
      const blob = await rec.stop()
      return { log, video: asked[0].video, audio: !!asked[0].audio, size: blob.size, type: blob.type }
    """)
    assert out["video"] is False and out["audio"] is True
    assert out["size"] == 5 and out["type"] == "audio/webm;codecs=opus"
    assert out["log"] == ["recorder audio/webm;codecs=opus", "start 250", "stop", "track stopped"]


def test_a_cancelled_recording_is_dropped(tmp_path):
    out = _run_ts(tmp_path, LIB / "dictation.ts", _FAKE_MEDIA + """
      const rec = await m.startRecording(deps)
      rec.cancel()
      rec.cancel()
      return log
    """)
    assert out == ["recorder audio/webm;codecs=opus", "start 250", "stop", "track stopped"]


def test_no_recorder_is_a_named_error(tmp_path):
    out = _run_ts(tmp_path, LIB / "dictation.ts", """
      try { await m.startRecording({ getUserMedia: async () => ({}) }); return 'opened' }
      catch (e) { return e.name }
    """)
    assert out == "NoMediaRecorder"


# ---- main/mediaPermissions.ts --------------------------------------------------------


def test_only_the_apps_own_page_may_record_sound(tmp_path):
    out = _run_ts(tmp_path, MAIN / "mediaPermissions.ts", """
      const own = 'file:///C:/Program%20Files/Clips%20Kitty/resources/app.asar/out/renderer/index.html'
      const dev = 'http://localhost:5173/'
      const r = (p, d, devUrl) => m.allowRequest(p, d, devUrl)
      return {
        audio: r('media', { requestingUrl: own, isMainFrame: true, mediaTypes: ['audio'] }),
        camera: r('media', { requestingUrl: own, isMainFrame: true, mediaTypes: ['video'] }),
        both: r('media', { requestingUrl: own, isMainFrame: true, mediaTypes: ['audio', 'video'] }),
        none: r('media', { requestingUrl: own, isMainFrame: true, mediaTypes: [] }),
        frame: r('media', { requestingUrl: own, isMainFrame: false, mediaTypes: ['audio'] }),
        web: r('media', { requestingUrl: 'https://www.paypal.com/donate', isMainFrame: true, mediaTypes: ['audio'] }),
        devAudio: r('media', { requestingUrl: dev + 'index.html', isMainFrame: true, mediaTypes: ['audio'] }, dev),
        devOff: r('media', { requestingUrl: dev, isMainFrame: true, mediaTypes: ['audio'] }),
        otherPort: r('media', { requestingUrl: 'http://localhost:3000/', isMainFrame: true, mediaTypes: ['audio'] }, dev),
        clipboard: r('clipboard-sanitized-write', { requestingUrl: own }),
        fullscreen: r('fullscreen', { requestingUrl: own }),
        webFullscreen: r('fullscreen', { requestingUrl: 'https://example.com' }),
        notifications: r('notifications', { requestingUrl: own }),
        geolocation: r('geolocation', { requestingUrl: own }),
        capture: r('display-capture', { requestingUrl: own }),
        missing: r('media', undefined),
      }
    """)
    assert out["audio"] is True and out["devAudio"] is True
    assert out["clipboard"] is True and out["fullscreen"] is True
    for key in ("camera", "both", "none", "frame", "web", "devOff", "otherPort", "webFullscreen",
                "notifications", "geolocation", "capture", "missing"):
        assert out[key] is False, key


def test_permission_checks_match(tmp_path):
    out = _run_ts(tmp_path, MAIN / "mediaPermissions.ts", """
      const c = (p, o, d, devUrl) => m.allowCheck(p, o, d, devUrl)
      return [
        c('media', 'file:///', { mediaType: 'audio' }),
        c('media', 'file:///', { mediaType: 'video' }),
        c('media', 'file:///', { mediaType: 'unknown' }),
        c('media', 'https://example.com', { mediaType: 'audio' }),
        c('media', '', { mediaType: 'audio', securityOrigin: 'file:///' }),
        c('clipboard-sanitized-write', 'file:///', {}),
        c('clipboard-read', 'file:///', {}),
        c('media', 'http://localhost:5173', { mediaType: 'audio' }, 'http://localhost:5173/'),
      ]
    """)
    assert out == [True, False, False, False, True, True, False, True]


def test_electron_installs_the_handlers_before_the_window():
    index = _src(MAIN / "index.ts")
    perms = _src(MAIN / "mediaPermissions.ts")
    assert "setupMediaPermissions(session.defaultSession, process.env.ELECTRON_RENDERER_URL)" in index
    ready = index.index("app.whenReady()")
    assert ready < index.index("setupMediaPermissions(session.defaultSession") < index.index("createWindow()", ready)
    assert "setPermissionRequestHandler" in perms and "setPermissionCheckHandler" in perms
    # No Electron at run time in the decisions, so Node can test them.
    assert re.search(r"^import type \{ Session \} from 'electron'$", perms, re.MULTILINE)


# ---- the components ------------------------------------------------------------------


def test_the_mic_button_is_beside_the_message_box_and_never_sends():
    src = _src(COMPONENTS / "Assistant.tsx")
    assert "<MicButton disabled={busy || ready === null} onText={putDictated} onNote={setMicNote} />" in src
    start = src.index("const putDictated")
    body = src[start:src.index("\n  }\n", start)]
    assert "insertAtCursor(" in body and "selectionStart" in body
    assert "send(" not in body           # the words are put in the box, never sent
    assert "ref={inputRef}" in src
    assert "data-chat-mic-note" in src and 'role="alert"' in src


def test_the_mic_button_is_keyboard_friendly_and_labelled():
    src = _src(COMPONENTS / "MicButton.tsx")
    assert 'type="button"' in src
    assert "aria-label={label}" in src and "title={label}" in src and "aria-pressed={listening}" in src
    assert "e.key !== 'Escape'" in src
    assert "RECORD_SECONDS" in src                     # stops by itself at the limit
    assert "recording.current?.cancel()" in src       # leaving lets the microphone go
    assert "api.dictate(" in src and "send" not in src.replace("sends", "")
    for line in re.findall(r"t\('([^']+)'\)", src):
        assert "\u2014" not in line
    for text in ("Speak instead of typing. The words stay on your PC.", "Listening",
                 "Stop listening and put the words in the box (Esc)"):
        assert f"t('{text}')" in src


def test_the_window_sends_the_sound_with_the_session():
    src = _src(LIB / "api.ts")
    start = src.index("dictate: async (audio: Blob)")
    body = src[start:src.index("\n  },\n", start)]
    assert "await sessionHeaders()" in body and "'/agent/dictate'" not in body
    assert "/agent/dictate`" in body and "body: audio" in body
    assert "headers['Content-Type'] = audio.type" in body


# ---- the Store package ---------------------------------------------------------------

_TEMPLATE = """<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
   xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities">
  <Capabilities>
    <rescap:Capability Name="runFullTrust"/>
  </Capabilities>
</Package>
"""


def _template() -> str:
    real = UI / "node_modules" / "app-builder-lib" / "templates" / "appx" / "appxmanifest.xml"
    return real.read_text(encoding="utf-8") if real.is_file() else _TEMPLATE


def test_the_manifest_gets_the_microphone_once(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    manifest = tmp_path / "AppxManifest.xml"
    manifest.write_text(_template(), encoding="utf-8")
    hook = UI / "build" / "appxManifest.cjs"
    script = (f"const h = require({json.dumps(str(hook))});"
              f"(async () => {{ await h.default({json.dumps(str(manifest))});"
              f" await h.default({json.dumps(str(manifest))}); }})()")
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    text = manifest.read_text(encoding="utf-8")
    assert text.count('<DeviceCapability Name="microphone"/>') == 1
    caps = text[text.index("<Capabilities>"):text.index("</Capabilities>")]
    assert caps.index('Name="runFullTrust"') < caps.index("DeviceCapability")   # device capabilities last

    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import msix_capabilities
    finally:
        sys.path.pop(0)
    assert msix_capabilities.missing(text) == []
    assert msix_capabilities.missing(_template()) == ["microphone"]


def test_electron_builder_calls_the_hook():
    yml = _src(UI / "electron-builder.yml")
    assert re.search(r"^appxManifestCreated: build/appxManifest\.cjs$", yml, re.MULTILINE)


def test_the_package_check(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import msix_capabilities
    finally:
        sys.path.pop(0)
    good = tmp_path / "good.appx"
    with zipfile.ZipFile(good, "w") as z:
        z.writestr("AppxManifest.xml", _TEMPLATE.replace(
            "</Capabilities>", '  <DeviceCapability Name="microphone"/>\n  </Capabilities>'))
    bad = tmp_path / "bad.appx"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("AppxManifest.xml", _TEMPLATE)
    empty = tmp_path / "empty.appx"
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("other.txt", "x")
    assert msix_capabilities.check_appx(good) == []
    assert msix_capabilities.check_appx(bad) == [
        "bad.appx does not declare the microphone capability in AppxManifest.xml."]
    assert msix_capabilities.check_appx(empty) == ["empty.appx has no AppxManifest.xml."]
    build = _src(ROOT / "scripts" / "build_msix.py")
    assert "msix_capabilities.check_appx(packages[0])" in build


def test_the_store_notes_say_the_sound_stays_on_the_pc():
    sheet = _src(ROOT / "docs" / "msstore-submission-sheet.md")
    listing = _src(ROOT / "docs" / "store-listing.md")
    assert "never\nuploaded and never saved" in sheet
    assert "runFullTrust, microphone" in sheet
    assert "never uploaded" in listing
