from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_update_failures_are_visible_only_after_user_action_and_retryable():
    main = (ROOT / "ui/src/main/updater.ts").read_text(encoding="utf-8")
    banner = (ROOT / "ui/src/renderer/src/components/UpdateBanner.tsx").read_text(encoding="utf-8")
    types = (ROOT / "ui/src/renderer/src/env.d.ts").read_text(encoding="utf-8")

    assert "UPDATE_LOG_LIMIT = 64 * 1024" in main
    assert "import { open } from 'node:fs/promises'" in main
    assert "let updateLogQueue: Promise<void> = Promise.resolve()" in main
    assert "autoUpdater.logger = {" in main

    log_writer = main.split("function writeUpdateLog", 1)[1].split("\n}\n", 1)[0]
    assert "const handle = await open(path, 'a+')" in log_writer
    assert "await handle.writeFile(boundedEntry)" in log_writer
    assert "const { size } = await handle.stat()" in log_writer
    assert "await handle.read(" in log_writer
    assert "await handle.truncate(0)" in log_writer
    assert "previous.subarray(0, bytesRead)" in log_writer
    assert "await handle.close()" in log_writer
    assert "await appendFile(" not in log_writer
    assert "await readFile(" not in log_writer
    assert "await writeFile(" not in log_writer
    assert "readFileSync" not in log_writer
    assert "writeFileSync" not in log_writer

    desktop = main.split("autoUpdater.autoDownload = false", 1)[1]
    error_handler = desktop.split("autoUpdater.on('error', (err) => {", 1)[1].split("\n  })", 1)[0]
    assert "if (willRetryOnStable) return" in error_handler
    assert "!manualCheckInProgress" not in error_handler
    assert "...(manualCheckInProgress ? { action: 'check' } : {})" in error_handler

    store_handler = main.split("if (isMicrosoftStore())", 1)[1].split("autoUpdater.autoDownload = false", 1)[0]
    assert "if (failure && manualCheckInProgress)" in store_handler
    assert "manualCheckInProgress = true" in store_handler
    assert "storeCheck().catch(() => undefined)" in store_handler
    assert "if (failure) writeUpdateLog('ERROR'" in store_handler

    check_handler = desktop.split("ipcMain.handle('update:check', async () => {", 1)[1].split("\n  })", 1)[0]
    assert "manualCheckInProgress = true" in check_handler
    assert "return await check()" in check_handler
    assert "manualCheckInProgress = false" in check_handler

    download_handler = desktop.split("ipcMain.handle('update:download', async () => {", 1)[1].split("\n  })", 1)[0]
    assert "action: 'download'" in download_handler

    assert "if (s.state === 'error')" in banner
    assert "t('Details saved to update.log.')" in banner
    assert "window.studio.update.download()" in banner
    assert "window.studio.update.check()" in banner
    assert "action?: 'check' | 'download'" in types
    assert "quiet?: boolean" not in types


def test_a_quiet_launch_check_failure_still_leaves_checking():
    """The launch check sends 'checking' first. If it then fails quietly, the
    error still has to reach the renderer, or Settings stays on "Checking..."
    with its button disabled. Without an action the bar at the top stays
    hidden; Settings shows its "Could not check" line."""
    main = (ROOT / "ui/src/main/updater.ts").read_text(encoding="utf-8")
    banner = (ROOT / "ui/src/renderer/src/components/UpdateBanner.tsx").read_text(encoding="utf-8")
    settings = (ROOT / "ui/src/renderer/src/pages/Settings.tsx").read_text(encoding="utf-8")

    desktop = main.split("autoUpdater.autoDownload = false", 1)[1]
    error_handler = desktop.split("autoUpdater.on('error', (err) => {", 1)[1].split("\n  })", 1)[0]
    before_send = error_handler.split("send('update:state'", 1)[0]
    assert "return" not in before_send.replace("if (willRetryOnStable) return", "")
    assert "state: 'error'" in error_handler

    error_bar = banner.split("if (s.state === 'error') {", 1)[1].split("role=\"alert\"", 1)[0]
    assert "if (!s.action) return null" in error_bar

    assert "disabled={state?.state === 'checking'}" in settings
    assert "case 'error':" in settings


def test_the_new_banner_strings_go_through_t():
    banner = (ROOT / "ui/src/renderer/src/components/UpdateBanner.tsx").read_text(encoding="utf-8")
    assert "import { t } from '../lib/i18n'" in banner
    for text in ("Update failed.", "The update could not be completed.", "Details saved to update.log.", "Retry"):
        assert f"t('{text}')" in banner, text
