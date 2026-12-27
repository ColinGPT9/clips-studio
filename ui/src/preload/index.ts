// The renderer talks to the local API over HTTP; only narrow native
// affordances are exposed here, so the renderer never gains Node access.
import { contextBridge, ipcRenderer, webUtils } from 'electron'

interface StorageStatus {
  problem: {
    status: string
    path: string
    found: string | null
    older: { path: string; created?: string } | null
  } | null
  notice: { kind: 'went_back' | 'kept'; target: string; source: string } | null
  moving: boolean
  /** A move of an earlier Clips Kitty (it ended meanwhile) is still stopping. */
  waiting?: boolean
  packaged: boolean
}

interface StorageMoveResult {
  result: 'done' | 'stopped' | 'went_back' | 'busy'
  reason?: string
  detail?: string
  target?: string
  clips?: number
  not_moved?: string[]
  /** The folder with copied files that were gone from the library at Carry on. */
  kept?: string
}

contextBridge.exposeInMainWorld('studio', {
  platform: process.platform,
  /** The words of the question before closing, in the app's language. */
  closingWords: (words: Record<string, string>): Promise<void> => ipcRenderer.invoke('closing:words', words),
  // Native audio-file picker (editor's background-music field).
  pickAudioFile: (): Promise<string | null> => ipcRenderer.invoke('pick-audio-file'),
  // Native video-file picker (Dashboard "upload a video file").
  pickVideoFile: (title?: string): Promise<string | null> => ipcRenderer.invoke('pick-video-file', title),
  // Multi-select variant, for queueing a batch of local files at once.
  pickVideoFiles: (): Promise<string[]> => ipcRenderer.invoke('pick-video-files'),
  // The path of a file dropped on the window (AI Chat's "Attach a video").
  // '' for a File with no file on disk behind it. Electron's own way since
  // File.path went away; the engine checks the path before using it.
  pathForFile: (file: File): string => {
    try {
      return webUtils.getPathForFile(file)
    } catch {
      return ''
    }
  },
  // Native image-file picker (watermark logo upload).
  pickImageFile: (): Promise<string | null> => ipcRenderer.invoke('pick-image-file'),
  /** A thumbnail as base64 data rather than a path — the backend never sees a
   *  filename, so it never has to trust one. */
  pickThumbnailImage: (): Promise<
    { name: string; data: string } | { error: string } | null
  > => ipcRenderer.invoke('pick-thumbnail-image'),
  // Export destination: the OS Downloads folder + a folder picker.
  /** Whatever is on the clipboard IF it looks like an API key, else ''.
   *  The main process does the shape check, so the page can never read
   *  arbitrary clipboard contents. */
  readClipboardKey: (): Promise<string> => ipcRenderer.invoke('read-clipboard-key'),
  getDownloadsPath: (): Promise<string> => ipcRenderer.invoke('get-downloads-path'),
  // Where engine.log and ollama.log are, and a way to open that folder, for
  // setup's message when the engine isn't running (#341).
  logsFolder: (): Promise<string> => ipcRenderer.invoke('logs-folder'),
  openLogsFolder: (): Promise<boolean> => ipcRenderer.invoke('open-logs-folder'),
  pickFolder: (): Promise<string | null> => ipcRenderer.invoke('pick-folder'),
  /** The folder a person records into, for Watched folders. */
  pickRecordingsFolder: (): Promise<string | null> => ipcRenderer.invoke('pick-recordings-folder'),
  // Where Clips Kitty keeps its files (Settings, #313): moving the data
  // folder, and the screen shown when a moved folder's drive is missing.
  // Paths the main process acts on are only ones its own picker returned or
  // the engine named (ui/src/main/storageMove.ts).
  storage: {
    status: (): Promise<StorageStatus> => ipcRenderer.invoke('storage:status'),
    dismissNotice: (): Promise<void> => ipcRenderer.invoke('storage:dismiss-notice'),
    pickFolder: (purpose: 'move' | 'find' | 'existing'): Promise<string | null> =>
      ipcRenderer.invoke('storage:pick-folder', purpose),
    canMove: (): Promise<{ ok: boolean; reason?: string }> => ipcRenderer.invoke('storage:can-move'),
    move: (target: string): Promise<StorageMoveResult> => ipcRenderer.invoke('storage:move', target),
    stop: (): Promise<boolean> => ipcRenderer.invoke('storage:stop'),
    restart: (): Promise<boolean> => ipcRenderer.invoke('storage:restart'),
    tryAgain: (): Promise<boolean> => ipcRenderer.invoke('storage:try-again'),
    useFound: (): Promise<boolean> => ipcRenderer.invoke('storage:use-found'),
    usePicked: (confirmOther: boolean): Promise<{ ok: boolean; why?: string; path?: string }> =>
      ipcRenderer.invoke('storage:use-picked', confirmOther),
    useOlder: (): Promise<boolean> => ipcRenderer.invoke('storage:use-older'),
    startEmpty: (): Promise<boolean> => ipcRenderer.invoke('storage:start-empty'),
    openFolder: (path: string): Promise<boolean> => ipcRenderer.invoke('storage:open-folder', path),
    onProgress: (handler: (event: Record<string, unknown>) => void): (() => void) => {
      const listener = (_e: unknown, event: Record<string, unknown>): void => handler(event)
      ipcRenderer.on('storage:progress', listener)
      return () => ipcRenderer.removeListener('storage:progress', listener)
    },
    onProblem: (handler: () => void): (() => void) => {
      const listener = (): void => handler()
      ipcRenderer.on('storage:problem', listener)
      return () => ipcRenderer.removeListener('storage:problem', listener)
    }
  },
  // Donation popup: PayPal in a small in-app window (no external browser).
  openDonateWindow: (): Promise<void> => ipcRenderer.invoke('open-donate-window'),
  // Desktop notification when a queued video finishes. Text only — the main
  // process builds the toast, so the renderer cannot attach actions or links.
  notify: (title: string, body: string, action?: 'clip-approval'): Promise<boolean> =>
    ipcRenderer.invoke('notify', { title, body, action }),
  onClipApproval: (handler: () => void): (() => void) => {
    const listener = (): void => handler()
    ipcRenderer.on('open-clip-approval', listener)
    return () => ipcRenderer.removeListener('open-clip-approval', listener)
  },
  // Open a link in the real browser. The main process allow-lists which
  // hosts are permitted, so this cannot be used to launch arbitrary URLs.
  openExternal: (url: string): Promise<boolean> =>
    ipcRenderer.invoke('open-external', url),
  // The session secret the engine's plugin-manager routes ask for, in an
  // X-Clips-Kitty-Session header. Given only to this app's own pages.
  pluginSession: (): Promise<string> => ipcRenderer.invoke('plugin-session'),
  // A plugin's own links (its repository, docs, developer). The main process
  // shows the full address and opens it only if the user agrees.
  openPluginLink: (url: string): Promise<boolean> => ipcRenderer.invoke('open-plugin-link', url),
  // A link from an Awesome Clips Kitty entry (its download page or home), the same way.
  openCatalogLink: (url: string, ours: boolean): Promise<boolean> =>
    ipcRenderer.invoke('open-catalog-link', url, ours),
  pickPluginFolder: (): Promise<string | null> => ipcRenderer.invoke('pick-plugin-folder'),
  // Whether closing the window keeps Clips Kitty running in the tray, for
  // watched channels. Off unless turned on; the main process remembers it.
  tray: {
    get: (): Promise<{ keepInTray: boolean }> => ipcRenderer.invoke('tray:get'),
    set: (on: boolean): Promise<{ keepInTray: boolean }> => ipcRenderer.invoke('tray:set', on)
  },
  // Whether the PC is kept awake while channels or folders are watched. On unless turned
  // off; the main process remembers it.
  awake: {
    get: (): Promise<{ keepAwake: boolean }> => ipcRenderer.invoke('awake:get'),
    set: (on: boolean): Promise<{ keepAwake: boolean }> => ipcRenderer.invoke('awake:set', on)
  },
  // Clipto Mining's switch-on box or fold is open or closed (./campaignBrowser.ts in
  // the main process): while it is open the engine can find, try and sign in
  // with this PC's Chrome or Edge.
  campaignBox: (open: boolean): Promise<void> => ipcRenderer.invoke('campaign-browser:box', open),

  // Clips Kitty Editor inside this window (ui/src/main/editor.ts). The page
  // names a project by its id only; where the editor and the project are
  // comes from the engine, in the main process.
  editor: {
    show: (projectId: string, opts: { exportFolder: string; destination?: string }): Promise<{ ok: boolean; error?: string }> =>
      ipcRenderer.invoke('editor:show', projectId, opts),
    setBounds: (rect: { x: number; y: number; width: number; height: number }): Promise<{ ok: boolean }> =>
      ipcRenderer.invoke('editor:setBounds', rect),
    setVisible: (visible: boolean): Promise<{ ok: boolean }> => ipcRenderer.invoke('editor:setVisible', visible),
    focus: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('editor:focus'),
    undo: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('editor:undo'),
    blur: (why?: 'pointer' | 'focus'): Promise<{ ok: boolean }> => ipcRenderer.invoke('editor:blur', why),
    close: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('editor:close'),
    getState: (): Promise<Record<string, unknown> | null> => ipcRenderer.invoke('editor:getState'),
    exporting: (): Promise<boolean> => ipcRenderer.invoke('editor:exporting'),
    prepare: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('editor:prepare'),
    unprepare: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('editor:unprepare'),
    reveal: (projectId: string, index: number): Promise<boolean> =>
      ipcRenderer.invoke('editor:reveal', projectId, index),
    ask: (question: {
      message: string
      detail?: string
      buttons: string[]
      defaultId?: number
      cancelId?: number
    }): Promise<number> => ipcRenderer.invoke('editor:ask', question),
    onState: (fn: (s: Record<string, unknown>) => void): (() => void) => {
      const handler = (_e: unknown, s: Record<string, unknown>): void => fn(s)
      ipcRenderer.on('editor:state', handler)
      return () => ipcRenderer.removeListener('editor:state', handler)
    },
    onExport: (fn: (answer: Record<string, unknown>) => void): (() => void) => {
      const handler = (_e: unknown, answer: Record<string, unknown>): void => fn(answer)
      ipcRenderer.on('editor:export', handler)
      return () => ipcRenderer.removeListener('editor:export', handler)
    },
    onMeasure: (fn: () => void): (() => void) => {
      const handler = (): void => fn()
      ipcRenderer.on('editor:measure', handler)
      return () => ipcRenderer.removeListener('editor:measure', handler)
    },
    // The editor's Text & Captions > Other languages page (step "langs"):
    // its asks come in by project id; the page's answers go back the same way.
    languages: (projectId: string, message: Record<string, unknown>): Promise<{ ok: boolean; delivered: boolean }> =>
      ipcRenderer.invoke('editor:languages', projectId, message),
    onLanguagesAsk: (fn: (ask: Record<string, unknown>) => void): (() => void) => {
      const handler = (_e: unknown, ask: Record<string, unknown>): void => fn(ask)
      ipcRenderer.on('editor:languages-ask', handler)
      return () => ipcRenderer.removeListener('editor:languages-ask', handler)
    },
    // The editor's Library > Animations page (Animations by hand), the same way.
    animations: (projectId: string, message: Record<string, unknown>): Promise<{ ok: boolean; delivered: boolean }> =>
      ipcRenderer.invoke('editor:animations', projectId, message),
    onAnimationsAsk: (fn: (ask: Record<string, unknown>) => void): (() => void) => {
      const handler = (_e: unknown, ask: Record<string, unknown>): void => fn(ask)
      ipcRenderer.on('editor:animations-ask', handler)
      return () => ipcRenderer.removeListener('editor:animations-ask', handler)
    },
    // The editor's Text to speech pane with the app's voices (the voice-over tool), the same way.
    voice: (projectId: string, message: Record<string, unknown>): Promise<{ ok: boolean; delivered: boolean }> =>
      ipcRenderer.invoke('editor:voice', projectId, message),
    onVoiceAsk: (fn: (ask: Record<string, unknown>) => void): (() => void) => {
      const handler = (_e: unknown, ask: Record<string, unknown>): void => fn(ask)
      ipcRenderer.on('editor:voice-ask', handler)
      return () => ipcRenderer.removeListener('editor:voice-ask', handler)
    }
  },

  // Updates. The renderer never touches electron-updater directly; it asks
  // the main process and listens for state.
  update: {
    check: (): Promise<{ ok: boolean; reason?: string }> => ipcRenderer.invoke('update:check'),
    download: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('update:download'),
    install: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('update:install'),
    skip: (version: string): Promise<{ ok: boolean }> =>
      ipcRenderer.invoke('update:skip', version),
    prefs: (patch?: { channel?: string }): Promise<{ channel: string; skipped?: string }> =>
      ipcRenderer.invoke('update:prefs', patch),
    /** Clips Kitty's page in the Microsoft Store app (a Store copy's update button). */
    openStore: (): Promise<{ ok: boolean }> => ipcRenderer.invoke('update:openStore'),
    /** Subscribe to update state. Returns an unsubscribe function. */
    onState: (fn: (s: Record<string, unknown>) => void): (() => void) => {
      const handler = (_e: unknown, s: Record<string, unknown>): void => fn(s)
      ipcRenderer.on('update:state', handler)
      return () => ipcRenderer.removeListener('update:state', handler)
    }
  }
})
