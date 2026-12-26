"""Running all day for watched channels and folders: the PC is kept awake and a dead engine
is started again (ui/src/main/allDay.ts, engineLog.ts restartWait).

Both files have no Electron in them and run here under Node; how index.ts
uses them is checked as text."""

import json
from pathlib import Path

import pytest
from test_ui_engine_log import MAIN, _function_body, _run

RENDERER = MAIN.parent / "renderer" / "src"
WATCHING = {"enabled": True, "watching": 2}


def _day(tmp_path, steps: str):
    """Run `steps` with `day` (an AllDay) and `log` (what the blocker was told)."""
    folder = json.dumps(str(tmp_path))
    return _run(tmp_path, MAIN / "allDay.ts",
                "const log = []; let n = 0;"
                "const blocker = { start: (t) => { log.push('start ' + t); return ++n }, stop: (id) => log.push('stop ' + id) };"
                f"const make = () => m.setupAllDay({{ folder: {folder}, blocker }}); let day = make(); {steps}"
                "console.log(JSON.stringify(log));")


def _heard(status) -> str:
    return f"day.heard({json.dumps(status)});"


def test_awake_while_channels_are_watched_and_given_back_after(tmp_path):
    held = ["start prevent-app-suspension"]
    assert _day(tmp_path, "") == []
    assert _day(tmp_path, _heard({"enabled": True, "watching": 0}) + _heard({"enabled": False, "watching": 3})) == []
    assert _day(tmp_path, _heard(WATCHING) * 3) == held                         # once, not once a minute
    assert _day(tmp_path, _heard(WATCHING) + _heard(None)) == held              # an engine that is down changes nothing
    assert _day(tmp_path, _heard(WATCHING) + _heard({"enabled": False, "watching": 2})) == [*held, "stop 1"]
    assert _day(tmp_path, _heard({"enabled": False, "watching": 0, "clipto": True})) == held    # links are left
    folder = {"enabled": False, "watching": 0, "folders_watching": 1}    # it has its own On/Off
    assert _day(tmp_path, _heard(folder) + _heard({**folder, "folders_watching": 0})) == [*held, "stop 1"]
    assert _day(tmp_path, _heard(WATCHING) + "day.release();" + _heard(WATCHING)) == [*held, "stop 1"]


def test_the_switch_in_advanced_settings_is_on_at_first_and_kept(tmp_path):
    assert _day(tmp_path, "log.push(day.keepAwake());") == [True]
    off = "day.setKeepAwake(false); day = make(); log.push(day.keepAwake());"
    assert _day(tmp_path, _heard(WATCHING) + off + _heard(WATCHING)) == ["start prevent-app-suspension", "stop 1", False]
    assert json.loads((tmp_path / "awake.json").read_text()) == {"keepAwake": False}
    assert _day(tmp_path, _heard(WATCHING) + "day.setKeepAwake(true);") == ["start prevent-app-suspension"]
    settings = (RENDERER / "pages" / "Settings.tsx").read_text(encoding="utf-8")
    advanced = settings[settings.index("t('Advanced settings')"):]
    assert "<KeepAwakeSetting />" in advanced


@pytest.mark.parametrize("exit_, expected", [
    ({}, 5),
    ({"tries": 1}, 15), ({"tries": 2}, 60), ({"tries": 3}, 300), ({"tries": 4}, 900), ({"tries": 40}, 900),
    ({"tries": 4, "ranMs": 600_000}, 5),            # it ran well: from the start again
    ({"code": None}, 5), ({"code": 0}, 5),          # killed, or gone by itself
    ({"code": 78}, None),                           # its files are missing
    ({"stopping": True}, None),
    ({"needed": False}, None),
])
def test_a_dead_engine_comes_back_while_channels_are_watched(tmp_path, exit_, expected):
    exit_ = {"code": 1, "ranMs": 40_000, "tries": 0, "stopping": False, "needed": True, **exit_}
    assert _run(tmp_path, MAIN / "engineLog.ts",
                f"console.log(JSON.stringify(m.restartWait({json.dumps(exit_)})));") == expected


def test_index_starts_it_again_and_takes_it_back_when_the_engine_is_stopped():
    index = (MAIN / "index.ts").read_text(encoding="utf-8")
    start = _function_body(index, "startBackend")
    assert "needed: allDay?.needed() === true" in start and "reviveBackend(wait)" in start
    assert start.index("reviveBackend(wait)") < start.index("shouldRestartEngine({")
    assert "if (!quitting && !backend) startBackend(true)" in _function_body(index, "reviveBackend")
    assert "clearTimeout(reviving)" in _function_body(index, "stopChildren")
    # Closing the window meanwhile leaves the app in the tray.
    assert "return reviving !== null" in _function_body(index, "isWatching")
    assert "isNeeded(" in _function_body(index, "isWatching")
    assert "heard: allDay.heard" in index
    assert "allDay?.release()" in index[index.index("app.on('before-quit'"):]
    assert Path(MAIN / "campaignBrowser.ts").read_text(encoding="utf-8").count("'/automation'") == 1    # asked once, for both


def test_a_sign_in_that_ended_is_told_once(tmp_path):
    """One Windows notification each time, however often the engine says so;
    kept in the page's own storage, so a restart doesn't tell it again."""
    whole = (RENDERER / "lib" / "clipto.ts").read_text(encoding="utf-8")
    alone = tmp_path / "told" / "told.ts"           # without the page's other files, which Node can't load
    alone.parent.mkdir()
    alone.write_text(whole[whole.index("const TOLD"):], encoding="utf-8")
    out = _run(tmp_path, alone,
               "const said = []; const kept = {}; globalThis.localStorage = { getItem: (k) => kept[k] ?? null,"
               " setItem: (k, v) => { kept[k] = v }, removeItem: (k) => { delete kept[k] } };"
               "const tell = (cr, vyro) => m.tellSignedOut({ sites: [{ id: 'content_rewards', state: cr }, { id: 'vyro', state: vyro }] },"
               " (title, body) => said.push(body), { content_rewards: 'cr', vyro: 'vyro' });"
               "tell('ok', ''); tell('ended', ''); tell('ended', ''); tell('ended', 'ok'); const once = said.length;"
               "tell('ok', 'ended'); tell('ended', 'ended'); tell('ended', 'ended'); console.log(JSON.stringify([once, said]));")
    assert out == [1, ["cr", "vyro", "cr"]]
    source = (RENDERER / "lib" / "queueNotifications.ts").read_text(encoding="utf-8")
    body = source[source.index("async function noticeSignedOut"):]
    assert body.index("automation.clipto !== true) return") < body.index("clipto.status()")     # off: not asked


def test_an_account_to_link_is_told_once(tmp_path):
    """The engine says it at every try of the link; Windows once a week."""
    whole = (RENDERER / "lib" / "clipto.ts").read_text(encoding="utf-8")
    alone = tmp_path / "told" / "accounts.ts"
    alone.parent.mkdir()
    alone.write_text(whole[whole.index("const ACCOUNTS_TOLD"):], encoding="utf-8")
    out = _run(tmp_path, alone,
               "const said = []; const kept = {}; globalThis.localStorage = { getItem: (k) => kept[k] ?? null,"
               " setItem: (k, v) => { kept[k] = v } };"
               "const tell = (day, ...accounts) => { m.tellAccounts(accounts, (title, body) => said.push(body), (a) => a + '!', 1e12 + day * 864e5); return said.length };"
               "console.log(JSON.stringify([tell(0), tell(0, 'a'), tell(0), tell(1, 'a'), tell(1, 'a', 'b'), tell(8, 'a'), said]));")
    assert out == [0, 1, 1, 1, 2, 3, ["a!", "b!", "a!"]]
