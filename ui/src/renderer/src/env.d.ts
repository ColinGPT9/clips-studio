declare module '*.css'

/** Importing an image gives you its URL — Vite copies the file into the
 *  build and hands back a hashed path. Bundled rather than referenced from
 *  disk so it survives being packed into the installer, and so the renderer's
 *  strict CSP treats it as same-origin. */
declare module '*.png' {
  const src: string
  export default src
}

/** What the main process says about the data folder (ui/src/main/storageMove.ts). */
interface StorageIpcStatus {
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

/** How a move of the data folder ended. */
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

/** What the main process reports about updates. */
interface UpdateState {
  // 'store': installed from the Microsoft Store, which updates the app itself.
  // `version` is then what the Store offers (absent when it couldn't be asked).
  state: 'checking' | 'available' | 'none' | 'downloading' | 'ready' | 'error' | 'dev' | 'store'
  version?: string
  /** 'store' only: the version running, whether the Store has a newer one,
   *  and whether the user chose to skip that one (the bar stays hidden). */
  current?: string
  behind?: boolean
  skipped?: boolean
  notes?: string
  date?: string
  /** A web-installer update downloads twice: the small setup, then the app
   *  files. Which of the two the numbers describe. */
  phase?: 'installer' | 'package'
  percent?: number
  transferred?: number
  total?: number
  bytesPerSecond?: number
  message?: string
  action?: 'check' | 'download'
}

interface Window {
  studio: {
    platform: string
    /** The words of the question before closing (lib/closingWords.ts). */
    closingWords?: (words: Record<string, string>) => Promise<void>
    pickAudioFile: () => Promise<string | null>
    pickVideoFile: (title?: string) => Promise<string | null>
    /** Multi-select, for queueing a batch of local files at once. */
    pickVideoFiles: () => Promise<string[]>
    /** A dropped file's path on this PC ('' when there is none). */
    pathForFile: (file: File) => string
    pickImageFile: () => Promise<string | null>
    pickThumbnailImage: () => Promise<
      { name: string; data: string } | { error: string } | null
    >
    /** Whatever is on the clipboard IF it looks like an API key, otherwise
     *  an empty string. The shape check happens in the main process, so the
     *  page can never read arbitrary clipboard contents. */
    readClipboardKey: () => Promise<string>
    getDownloadsPath: () => Promise<string>
    logsFolder: () => Promise<string>
    openLogsFolder: () => Promise<boolean>
    pickFolder: () => Promise<string | null>
    pickRecordingsFolder: () => Promise<string | null>
    /** Where Clips Kitty keeps its files (Settings, #313). Absent in the
     *  browser shim and in a preload older than the renderer. */
    storage?: {
      status: () => Promise<StorageIpcStatus>
      dismissNotice: () => Promise<void>
      pickFolder: (purpose: 'move' | 'find' | 'existing') => Promise<string | null>
      /** Absent in a preload older than the renderer. */
      canMove?: () => Promise<{ ok: boolean; reason?: string }>
      move: (target: string) => Promise<StorageMoveResult>
      stop: () => Promise<boolean>
      restart: () => Promise<boolean>
      tryAgain: () => Promise<boolean>
      useFound: () => Promise<boolean>
      usePicked: (confirmOther: boolean) => Promise<{ ok: boolean; why?: string; path?: string }>
      /** Absent in a preload older than the renderer. */
      useOlder?: () => Promise<boolean>
      startEmpty: () => Promise<boolean>
      openFolder: (path: string) => Promise<boolean>
      onProgress: (handler: (event: Record<string, unknown>) => void) => () => void
      onProblem: (handler: () => void) => () => void
    }
    openDonateWindow: () => Promise<void>
    /** Desktop notification. Resolves false if the OS refused it. */
    notify: (title: string, body: string, action?: 'clip-approval') => Promise<boolean>
    onClipApproval?: (handler: () => void) => () => void
    /** Opens an allow-listed URL in the user's browser. Resolves false if
     *  the main process refused it. */
    openExternal: (url: string) => Promise<boolean>
    /** The session secret for the engine's plugin-manager routes (an
     *  X-Clips-Kitty-Session header). Absent in the browser shim and in a
     *  preload older than the renderer. */
    pluginSession?: () => Promise<string>
    /** Opens a plugin's link (from its developer) in the browser after a
     *  native dialog showing the full address. Resolves false if refused or
     *  cancelled. Absent in the browser shim and in an older preload. */
    openPluginLink?: (url: string) => Promise<boolean>
    /** Opens a link from an Awesome Clips Kitty entry the same way; `ours`
     *  says it is in one of Clips Kitty's own lists, which the dialog names.
     *  Absent in the browser shim and in an older preload. */
    openCatalogLink?: (url: string, ours: boolean) => Promise<boolean>
    /** Folder picker for installing a plugin from a folder on this PC. */
    pickPluginFolder?: () => Promise<string | null>
    /** Absent in the browser shim and in a preload older than the renderer. */
    tray?: {
      get: () => Promise<{ keepInTray: boolean }>
      set: (on: boolean) => Promise<{ keepInTray: boolean }>
    }
    /** Keeping the PC awake while channels or folders are watched. Absent in the browser shim. */
    awake?: {
      get: () => Promise<{ keepAwake: boolean }>
      set: (on: boolean) => Promise<{ keepAwake: boolean }>
    }
    /** Clipto Mining's switch-on box is open or closed. Absent in the browser
     *  shim: Clipto Mining then needs the desktop app. */
    campaignBox?: (open: boolean) => Promise<void>
    /** Clips Kitty Editor inside the window (ui/src/main/editor.ts). Absent
     *  in the browser shim and in a preload older than the renderer: the
     *  Editor page is then never offered. */
    editor?: {
      show: (
        projectId: string,
        opts: { exportFolder: string; destination?: string }
      ) => Promise<{ ok: boolean; error?: string }>
      setBounds: (rect: { x: number; y: number; width: number; height: number }) => Promise<{ ok: boolean }>
      setVisible: (visible: boolean) => Promise<{ ok: boolean }>
      focus: () => Promise<{ ok: boolean }>
      /** The editor's own undo, with the keys left on the page. */
      undo?: () => Promise<{ ok: boolean }>
      blur: (why?: 'pointer' | 'focus') => Promise<{ ok: boolean }>
      close: () => Promise<{ ok: boolean }>
      getState: () => Promise<Record<string, unknown> | null>
      /** Asked of the editor at once, not from the last poll: is it exporting? */
      exporting?: () => Promise<boolean>
      /** Start the editor hidden, with no project, while one is made (FL2 F1). */
      prepare?: () => Promise<{ ok: boolean }>
      /** Close an editor started by prepare that never got its project. */
      unprepare?: () => Promise<{ ok: boolean }>
      reveal: (projectId: string, index: number) => Promise<boolean>
      ask: (question: {
        message: string
        detail?: string
        buttons: string[]
        defaultId?: number
        cancelId?: number
      }) => Promise<number>
      onState: (fn: (s: Record<string, unknown>) => void) => () => void
      onExport: (fn: (answer: Record<string, unknown>) => void) => () => void
      onMeasure: (fn: () => void) => () => void
      /** The editor's Other languages page (step "langs"): an answer or news
       *  for it, and its asks. Absent in a preload older than the renderer. */
      languages?: (projectId: string, message: Record<string, unknown>) => Promise<{ ok: boolean; delivered: boolean }>
      onLanguagesAsk?: (fn: (ask: Record<string, unknown>) => void) => () => void
      /** The editor's Library > Animations page (Animations by hand). */
      animations?: (projectId: string, message: Record<string, unknown>) => Promise<{ ok: boolean; delivered: boolean }>
      onAnimationsAsk?: (fn: (ask: Record<string, unknown>) => void) => () => void
      /** The editor's Text to speech pane with the app's voices (the voice-over tool). */
      voice?: (projectId: string, message: Record<string, unknown>) => Promise<{ ok: boolean; delivered: boolean }>
      onVoiceAsk?: (fn: (ask: Record<string, unknown>) => void) => () => void
    }
    update: {
      check: () => Promise<{ ok: boolean; reason?: string }>
      download: () => Promise<{ ok: boolean }>
      install: () => Promise<{ ok: boolean }>
      skip: (version: string) => Promise<{ ok: boolean }>
      prefs: (patch?: { channel?: string }) => Promise<{ channel: string; skipped?: string }>
      openStore: () => Promise<{ ok: boolean }>
      onState: (fn: (s: UpdateState) => void) => () => void
    }
  }
}
