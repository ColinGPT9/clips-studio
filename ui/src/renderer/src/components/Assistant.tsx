import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { SERVER_ID } from '../lib/agentModels'
import { AI_CHANGED, openAISetup } from '../lib/aiSetup'
import { api, errorText, type AgentModelList, type EditorShape } from '../lib/api'
import {
  afterStoppedRun,
  animationNotice,
  chatState,
  freshChannels,
  historyFor,
  newRunId,
  openPlatforms,
  planAccounts,
  planLine,
  editLine,
  EDIT_TOOLS,
  editSaid,
  planNames,
  plainReply,
  progressView,
  scheduledWords,
  stopProgress,
  subscribeChat,
  tickChannel,
  updateChat,
  watchProgress,
  withoutPlanNotes,
  type AttachedVideo,
  type ChatSchedule,
  type ChatTurn,
  type PlanChannel
} from '../lib/assistantChat'
import {
  attachPath,
  dropRunStatus,
  lengthLabel,
  newLineId,
  openEditorLine,
  stopRun,
  removeAttached,
  runStatusLast,
  sayRunStatus,
  takeOutcome
} from '../lib/chatAttach'
import { insertAtCursor } from '../lib/dictation'
import { noAnswer, untilAnswered } from '../lib/engineAnswer'
import { editorStore, openInEditor } from '../lib/editor'
import { videoOpen } from '../lib/editorPlace'
import { t } from '../lib/i18n'
import { CHECKING, isChecking, pullPercent } from '../lib/modelPull'
import { platformLabel } from '../lib/uploadpost'
import { useEvents } from '../lib/useEvents'
import AssistantModelPicker from './AssistantModelPicker'
import MicButton from './MicButton'
import { Paperclip } from './icons'
import { seedOptions } from './queue/AddVideos'

/** Ask AI Chat to do things in plain language.
 *
 *  A model reads the request and calls the app's own tools: find a video,
 *  list its clips, plan uploads. It is the same tool list the MCP server gives
 *  an outside agent, so there is one set of descriptions to keep honest
 *  rather than two.
 *
 *  The model is the box's own, chosen in its picker (AssistantModelPicker):
 *  Ollama, then OpenRouter, then any provider with the person's own key. It
 *  never changes the model that picks clips.
 *
 *  It plans posts but never posts (server/agent.py HUMAN_ONLY): a plan comes
 *  back as a card here, and only a click on that card posts or schedules.
 *
 *  It is the chat core of the one AI Chat panel beside the page, docked
 *  right or left (AssistantPanel), which keeps it on every page; the panel's
 *  header holds the title and close. The conversation lives in
 *  lib/assistantChat, so it carries on as pages change. `where` says which
 *  page the person is on, so "this clip" on the Clips page means the clip
 *  selected there and on the Editor page the clip open in Clips Kitty
 *  Editor, and `onAnswered` lets that page show what a request changed.
 */
export default function Assistant({
  where = '',
  onAnswered
}: {
  where?: string
  onAnswered?: () => void
} = {}): JSX.Element | null {
  const [ready, setReady] = useState<boolean | null>(null)
  const [model, setModel] = useState('')
  const [reason, setReason] = useState('')
  // The provider whose key would fix it, for an "Add your key" button.
  const [settingsFor, setSettingsFor] = useState('')
  // The box's model list and what it is set to. Its own choice, kept by the
  // engine (PUT /agent/model), never the app's model.
  const [models, setModels] = useState<AgentModelList | null>(null)
  // Another source was chosen in the picker but no model from it yet. Asking
  // now would go to the model in use while the panel names the other AI.
  const [unpicked, setUnpicked] = useState(false)
  const [loadingModels, setLoadingModels] = useState(true)
  // The conversation is shared by every page's box (lib/assistantChat), so
  // it carries over when you change page; only the half-typed input is this
  // copy's own.
  const { turns, busy, plan, planNote, schedule, progress, attached, attachNote, runs } = useSyncExternalStore(
    subscribeChat,
    chatState
  )
  const addTurn = (turn: ChatTurn): void => updateChat((now) => ({ turns: [...now.turns, turn] }))
  const setBusy = (value: boolean): void => updateChat({ busy: value })
  const setPlan = (value: typeof plan): void => updateChat({ plan: value })
  const setPlanNote = (value: string): void => updateChat({ planNote: value })
  const setSchedule = (value: ChatSchedule | null): void => updateChat({ schedule: value })
  const [input, setInput] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)
  const askRef = useRef<HTMLButtonElement>(null)
  // The box is off while a message is answered, which takes the cursor out of
  // it. It goes back for the next message, unless the person has put it
  // somewhere else since: another field, the editor, another program.
  const asked = useRef(false)
  useEffect(() => {
    if (busy || !asked.current) return
    asked.current = false
    const active = document.activeElement
    const unchosen = !active || active === document.body || active === askRef.current
    if (unchosen && document.hasFocus() && !editorStore().runtime.focused) inputRef.current?.focus()
  }, [busy])
  // The microphone's plain line when it could not listen or hear (MicButton).
  const [micNote, setMicNote] = useState('')
  const scrollRef = useRef<HTMLDivElement>(null)
  // A clock for the progress block, so the time left counts down between
  // the engine's reports (one poll a second lives in lib/assistantChat).
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!progress) return
    const tick = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(tick)
  }, [progress !== null])
  const shown = progressView(progress, Math.max(now, progress?.at ?? 0), t)
  // The Gemma 4 build to offer when nothing installed can run the box (#121).
  const [install, setInstall] = useState<{ model: string; size_gb: number } | null>(null)
  const [pulling, setPulling] = useState(false)
  const [pullPct, setPullPct] = useState<number | null>(null)
  // Ollama's step, for the checking text once the bytes are in.
  const [pullStatus, setPullStatus] = useState('')
  const [pullError, setPullError] = useState('')
  // Where the download stands with the engine: 'asking' while the POST is on
  // its way, 'running' once the engine has said it is running it (the POST
  // came back, or its record listed it). Only a 'running' download whose
  // record goes missing has stopped; an 'asking' one may not have landed yet.
  const pullStage = useRef<'idle' | 'asking' | 'running'>('idle')

  const showStatus = useCallback(
    (s: { ready: boolean; model: string; reason: string; settings?: string; install?: { model: string; size_gb: number } | null }): void => {
      setReady(s.ready)
      setModel(s.model)
      setReason(s.reason)
      setSettingsFor(s.settings ?? '')
      setInstall(s.install ?? null)
    },
    []
  )

  // Counts picks in the list. An answer that set off before the latest pick
  // is dropped, so a slow reload can't put the old model back.
  const pickSeq = useRef(0)

  // The panel can be open before the engine answers. Until it does, both of
  // these ask again by themselves, and the box says it is checking.
  const stopStatus = useRef<() => void>(() => undefined)
  const stopList = useRef<() => void>(() => undefined)

  const checkStatus = useCallback(
    (spec = ''): void => {
      const seq = pickSeq.current
      const still = (): boolean => seq === pickSeq.current
      stopStatus.current()
      stopStatus.current = untilAnswered(
        () =>
          api.agentStatus(spec).catch((e) => {
            if (noAnswer(e) && still()) setReady(null)
            throw e
          }),
        (s) => {
          if (still()) showStatus(s)
        },
        () => {
          if (still()) setReady(false)
        },
        still
      )
    },
    [showStatus]
  )

  // The list can take a few seconds (each provider with a key is asked), so
  // the box checks its current model first and the list fills in after.
  const listSeq = useRef(0)
  const loadModels = useCallback((): void => {
    const seq = pickSeq.current
    // Only the newest list counts: one asked for before the app's AI was
    // changed can come back last.
    const mine = ++listSeq.current
    setLoadingModels(true)
    stopList.current()
    stopList.current = untilAnswered(
      () => api.agentModels(),
      (list) => {
        if (mine !== listSeq.current) return
        setLoadingModels(false)
        setModels(list)
        // The first usable model, in order, when the remembered one is gone.
        if (list.default && seq === pickSeq.current) checkStatus(list.default)
      },
      () => {
        if (mine === listSeq.current) setLoadingModels(false)
      },
      () => seq === pickSeq.current
    )
  }, [checkStatus])

  useEffect(() => {
    const read = (): void => {
      checkStatus()
      loadModels()
    }
    read()
    // The app's AI was changed in Settings: the box follows it at once,
    // unless it has a choice of its own. Counted like a pick, so a slow
    // answer asked for before the change can't put the old model back.
    const follow = (): void => {
      pickSeq.current += 1
      read()
    }
    window.addEventListener(AI_CHANGED, follow)
    return () => {
      window.removeEventListener(AI_CHANGED, follow)
      stopStatus.current()
      stopList.current()
    }
  }, [checkStatus, loadModels])

  const chooseModel = (spec: string): void => {
    pickSeq.current += 1
    const seq = pickSeq.current
    const still = (): boolean => seq === pickSeq.current
    setModel(spec)
    // "Checking..." until the engine has checked the new model: the box must
    // not look ready for a model it may not be able to run.
    setReady(null)
    setReason('')
    stopStatus.current()
    // Remembered for the box only. Its answer is the check for that model.
    stopStatus.current = untilAnswered(
      () => api.chooseAgentModel(spec),
      (status) => {
        if (still()) showStatus(status)
      },
      (e) => {
        if (!still()) return
        setReady(false)
        setReason(e instanceof Error ? e.message : String(e))
      },
      still
    )
  }

  const picker = (
    <AssistantModelPicker
      groups={models?.groups ?? []}
      value={model}
      loading={loadingModels}
      disabled={busy}
      onChoose={chooseModel}
      onOpen={loadModels}
      onUnpicked={setUnpicked}
    />
  )

  // One download's state, from an event or from the engine's record. Worded
  // as the Models page and setup word it (lib/modelPull): never 100% before
  // the model is installed, and the checking step says to keep the app open.
  const showPull = useCallback(
    (p: { status?: string; completed?: number | null; total?: number | null; error?: string | null }): void => {
      if (p.status === 'done') {
        setPulling(false)
        setPullPct(null)
        pullStage.current = 'idle'
        checkStatus()
      } else if (p.status === 'error') {
        setPulling(false)
        setPullPct(null)
        setPullError(p.error || 'unknown error')
        pullStage.current = 'idle'
      } else {
        setPulling(true)
        setPullError('')
        setPullStatus(p.status ?? '')
        setPullPct(isChecking(p.status) ? null : pullPercent(p.completed, p.total))
      }
    },
    [checkStatus]
  )

  // A download runs in the engine and outlives this component, so its state is
  // read from the events rather than remembered from the click: leave the
  // dashboard mid-download and come back, and the next event puts the
  // percentage back on the button.
  useEvents((e) => {
    if (e.type !== 'model_pull' || !install || e.tag !== install.model) return
    showPull(e)
  })

  // The events can miss the one that matters (a reconnect, a window that fell
  // behind), which left the button at its last percentage for good. So the
  // engine's record is read when the box opens and every few seconds while it
  // downloads, as the Models page does.
  const installTag = install?.model
  const catchUp = useCallback(async (): Promise<void> => {
    if (!installTag) return
    const server = await api
      .pullStatus()
      .then((r) => r.pulls)
      .catch(() => null)
    if (!server) return // engine not answering: the next look, or an event, will say
    const mine = server.find((p) => p.tag === installTag)
    if (mine) {
      if (!mine.done) pullStage.current = 'running'
      showPull(mine)
    } else if (pullStage.current === 'running') {
      // Gone from the engine's record while it ran: the engine restarted,
      // and the download with it.
      pullStage.current = 'idle'
      setPulling(false)
      setPullPct(null)
      setPullError('The download stopped. Try again; it carries on where it stopped.')
      checkStatus()
    }
  }, [installTag, showPull, checkStatus])

  useEffect(() => {
    void catchUp()
  }, [catchUp])

  useEffect(() => {
    if (!pulling) return
    const timer = setInterval(() => void catchUp(), 3000)
    return () => clearInterval(timer)
  }, [pulling, catchUp])

  const startInstall = async (): Promise<void> => {
    if (!install || pulling) return
    setPulling(true)
    setPullPct(null)
    setPullStatus('')
    setPullError('')
    pullStage.current = 'asking'
    try {
      await api.pullModel(install.model)
    } catch (e) {
      pullStage.current = 'idle'
      setPulling(false)
      setPullError(e instanceof Error ? e.message : String(e))
      return
    }
    // Unless a "done" or "error" came in first and settled it.
    if (pullStage.current === 'asking') pullStage.current = 'running'
  }

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight })
  }, [turns, busy])

  /** The paperclip: the native file dialog (the same one as the Editor
   *  page's "Edit a file"), then the engine's check. Nothing is uploaded. */
  const pickAttachment = async (): Promise<void> => {
    if (chatState().busy) return
    const path = await window.studio.pickVideoFile(t('Choose a video for AI Chat'))
    if (path) await attachPath(path, (p) => api.checkAttachment(p))
    document.querySelector<HTMLInputElement>('[data-assistant-input]')?.focus()
  }

  /** The microphone's words, put in the box at the cursor (or over the
   *  selected text) for the person to check. Never sent from here. */
  const putDictated = (words: string): void => {
    const box = inputRef.current
    setInput((value) => {
      const out = insertAtCursor(value, words, box?.selectionStart, box?.selectionEnd)
      requestAnimationFrame(() => {
        const el = inputRef.current
        if (!el) return
        el.focus()
        el.setSelectionRange(out.caret, out.caret)
      })
      return out.value
    })
    setMicNote('')
  }

  /** Make clips again, under the line of a video made before. */
  const remake = (path: string, name: string): void => {
    void send({ remake: { path, name, seconds: 0, width: 0, height: 0, checking: false } })
  }

  const send = async (options: { remake?: AttachedVideo } = {}): Promise<void> => {
    // Read from the store, not this render: another page's box may be busy.
    const now = chatState()
    if (now.busy) return
    if (unpicked && !options.remake) return // the line above the box says why
    const video = options.remake ?? (now.attached && !now.attached.checking ? now.attached : null)
    const text = options.remake ? '' : input.trim()
    // With a video attached the words are optional: none means "Clip this video".
    if (!text && !video) return
    if (!options.remake && now.attached?.checking) return
    if (!options.remake) setInput('')
    asked.current = true
    // The words so far, before this one is added.
    const prior = now.turns
    updateChat({
      plan: null,
      planNote: '',
      schedule: null,
      busy: true,
      ...(options.remake ? {} : { attached: null, attachNote: null })
    })
    addTurn({
      role: 'user',
      text: video
        ? `${options.remake ? t('Make clips again') : text || t('Clip this video')} (${video.name})`
        : text
    })
    // A video's own status line, written again in place until its run ends.
    const line = video ? newLineId() : ''
    if (video) sayRunStatus(line, t('Getting {name} ready…').replace('{name}', () => video.name))
    // This ask's id: an animation it makes reports how far it is under it,
    // and the block above the input shows the time left (N7).
    const run = newRunId()
    watchProgress(run, (id) => api.animationProgress(id))
    try {
      // The words go back, plus each reply's tool names (did it change
      // something, which clip), never the raw tool results: the model re-reads
      // its own answers, and every result again would fill the context. The
      // names let it see that a reply which said "I'm adjusting it" changed
      // nothing (N6).
      // With a video attached, a stopped run's ask and reply stay out (bb X1).
      const history = historyFor(video ? afterStoppedRun(prior, now.runs) : prior)
      // The Generate bar's settings travel with the message. Without
      // them a job asked for in the chat ignored every toggle above it:
      // captions came back burned in however often the box was unticked,
      // because that choice lives in this window and the model never
      // saw it.
      const lastVideo = chatState().lastVideo
      const res = await api.agentChat(text, history, seedOptions(), model, where, run, {
        ...(video ? { attachment: { path: video.path, ...(options.remake ? { force: true } : {}) } } : {}),
        ...(lastVideo ? { attached_video: lastVideo.video_id } : {})
      })
      const steps = (res.steps || []).map((s) => {
        const clip = Number((s.arguments || {}).clip_id)
        return { tool: s.tool, result: s.result, ...(Number.isFinite(clip) && clip > 0 ? { clip } : {}) }
      })
      if (video && !res.reply) {
        // Done by code (clip it, open it): the status line says it, and keeps
        // the steps so the history knows something changed.
        if (steps.length) sayRunStatus(line, chatState().turns.find((x) => x.runStatus === line)?.text ?? '', { steps })
      } else {
        // An animation that wasn't made: the app's own line under the reply.
        const notice = animationNotice(res.animation_failed, t)
        const said = res.plan_line ? planLine(res.plan_line.before, t) : editSaid(res.said, t) || plainReply(res.reply)
        const reply = [said, editLine(res.edit_line, t)].filter(Boolean).join('\n\n')
        addTurn({ role: 'assistant', text: reply || t('Done.'), steps, ...(notice ? { notice } : {}),
          ...(res.plan_note ? { planNote: res.plan_note } : {}) })
        if (video) runStatusLast(line)
      }
      if (video) {
        const out = res.attachment
        // Open it in Clips Kitty Editor, the Editor page's own "Edit a file".
        const openIt = (id: string, shape: EditorShape): void => {
          void openEditorLine(id, out?.name || video.name, async () => {
            await openInEditor({ kind: 'file', path: video.path, shape })
            const s = editorStore()
            return s.openError || (s.notice?.failure ? s.notice.text : '')
          })
        }
        if (out?.state === 'edit') {
          openIt(line, out.shape || 'source')
        } else {
          takeOutcome(line, video, out)
          if (out?.open) openIt(`${line}-open`, out.open)
        }
      }
      // A retitled clip or a new animation shows on the page at once.
      if (res.steps?.length) onAnswered?.()
      if (res.plan?.items?.length) {
        setPlan(res.plan.items)
        setPlanNote((res.plan.warnings || []).join(' '))
        const p = res.plan as unknown as {
          provider?: string
          platforms?: string[]
          every_hours?: number
          per_day?: number
          gap_hours?: number
          start_at?: string
          hashtags?: string[]
          accounts?: Record<string, string | string[]>
          account_labels?: Record<string, string>
          channels?: Record<string, PlanChannel[]>
        }
        setSchedule(
          p.provider === 'woopsocial'
            ? {
                platforms: p.platforms || ['youtube'],
                every_hours: p.every_hours || 0,
                per_day: p.per_day || 0,
                gap_hours: p.gap_hours || 1,
                start_at: p.start_at || '',
                hashtags: p.hashtags || [],
                accounts: p.accounts || {},
                account_labels: p.account_labels || {},
                channels: p.channels || {}
              }
            : null
        )
      }
    } catch (e) {
      if (video) {
        dropRunStatus(line)
        // Nothing was done with it: the chip comes back for another try.
        if (!options.remake && !chatState().attached) updateChat({ attached: video })
      }
      addTurn({ role: 'assistant', text: t(String(e).replace(/^Error:\s*/, '')) })
    } finally {
      stopProgress()
      setBusy(false)
    }
  }

  // Platforms on the card where no channel is ticked: the button waits.
  const unticked = openPlatforms(schedule)

  const confirmPlan = async (): Promise<void> => {
    if (!plan || chatState().busy || openPlatforms(schedule).length) return
    setBusy(true)
    try {
      // A social-platform schedule goes through the batch route; a YouTube
      // plan through the one it has always used.
      if (schedule) {
        // Everything the plan showed, so what is sent is what was agreed:
        // the daily budget, and the hashtags, which used to be dropped here.
        const res = await api.woopSocialBatch({
          clip_ids: plan.map((i) => i.clip_id),
          platforms: schedule.platforms,
          every_hours: schedule.every_hours,
          per_day: schedule.per_day || undefined,
          gap_hours: schedule.per_day ? schedule.gap_hours : undefined,
          // The start the card's times were worked out from, so "tomorrow
          // at 9" is not sent as "now".
          start_at: schedule.start_at || undefined,
          hashtags: schedule.hashtags,
          // Exactly the ticked channels. The engine checks them again now, and
          // posts nothing if one isn't there or a platform was left open.
          accounts: planAccounts(schedule),
          channel_rule: 'card'
        })
        const named = (id: number): string => {
          const title = plan.find((i) => i.clip_id === id)?.title
          return title ? `"${title}"` : `${t('Clip')} ${id}`
        }
        updateChat((now) => ({ turns: withoutPlanNotes(now.turns) }))
        addTurn({ role: 'assistant', text: scheduledWords(res, named, t) })
        setPlan(null)
        setSchedule(null)
        return
      }
      const res = await api.executePublishPlan(plan)
      const parts = [`${t('Uploading')} ${res.started.length}.`]
      for (const row of res.skipped) parts.push(`${t('Skipped clip')} ${row.clip_id}: ${row.reason}`)
      addTurn({ role: 'assistant', text: parts.join(' ') })
      setPlan(null)
    } catch (e) {
      setPlanNote(t(errorText(e)))
      if (schedule) {
        // The boxes follow what is connected now, so the person can pick again.
        const got = await api.woopSocialConnections().catch(() => null)
        if (got) setSchedule(freshChannels(schedule, got.accounts ?? []))
      }
    } finally {
      setBusy(false)
    }
  }

  if (ready === false) {
    return (
      <section className="h-full overflow-y-auto p-3" aria-label={t('Assistant')}>
        {picker}
        {install ? (
          /* Nothing installed can run the box. Say what it needs and offer it,
             rather than sending someone to another page to choose a build. */
          <>
            <p className="text-sm mt-2">
              {t('Install Gemma 4 to use this box.')}{' '}
              <span className="text-xs text-muted">
                {t(
                  'It needs a model that can use tools, like Gemma 4, or choose OpenRouter or another provider in the list. Your clips are still picked by the model you chose.'
                )}
              </span>
            </p>
            <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1">
              <button
                className="btn-accent !px-3 !py-1 text-sm"
                disabled={pulling}
                onClick={startInstall}
              >
                {pulling
                  ? isChecking(pullStatus)
                    ? t(CHECKING)
                    : `${t('Downloading')}${pullPct === null ? '…' : ` ${pullPct}%`}`
                  : t('Install Gemma 4')}
              </button>
              <span className="text-xs text-muted">
                <code>{install.model}</code> · {t('about')} {install.size_gb} GB,{' '}
                {t('one time, stays on your PC')} ·{' '}
                <button
                  className="text-accent hover:underline"
                  onClick={() => window.dispatchEvent(new Event('open-models'))}
                >
                  {t('Models page')}
                </button>
              </span>
            </div>
            {pullError && (
              <p className="text-xs text-warn mt-1">
                {t('Download failed')}: {pullError}
              </p>
            )}
          </>
        ) : (
          <p className="text-xs text-muted mt-2">
            {reason || t('No model available.')}
            {settingsFor && (
              <>
                {' '}
                <button
                  className="text-accent hover:underline"
                  title={
                    settingsFor === SERVER_ID
                      ? t('Opens Settings at Local server, in Advanced settings.')
                      : t('Opens Settings → AI, where you add your key or sign in.')
                  }
                  onClick={() => openAISetup(settingsFor)}
                >
                  {settingsFor === SERVER_ID ? t('Open Advanced settings') : t('Add your key in Settings')}
                </button>
              </>
            )}
          </p>
        )}
      </section>
    )
  }

  return (
    <section
      className="flex flex-col h-full min-h-0 overflow-hidden p-3"
      aria-label={t('Assistant')}
    >
      <div className="shrink-0">{picker}</div>
      <div ref={scrollRef} className="mt-3 flex-1 min-h-0 overflow-y-auto space-y-3 pr-1">
        {turns.length === 0 ? (
          /* Examples rather than a paragraph. The paragraph that was here got
             cut in half whenever the panel was dragged short, and a wall of
             prose is the wrong shape for an empty state anyway: nobody has to
             invent the phrasing if they can start from a real one. Clicking
             fills the box instead of sending, so it can be edited first. */
          <div className="flex flex-wrap gap-1.5 items-baseline">
            <span className="text-sm text-muted mr-0.5">{t('Try:')}</span>
            {[
              // His picks (2026-11-26): what it can do that people miss,
              // HyperFrames animations and posting Shorts. Three, so they
              // stay one or two short rows in the panel.
              t('Clip this stream: '),
              t('Add a HyperFrames animation to my clip'),
              t('Publish my best Shorts, 5 a day')
            ].map((example) => (
              <button
                key={example}
                onClick={() => setInput(example)}
                className="text-xs px-2 py-1 rounded-full border border-raised text-muted hover:border-accent hover:text-ink transition-colors"
              >
                {example.trim()}
              </button>
            ))}
          </div>
        ) : (
          turns.map((turn, i) =>
            turn.runStatus ? (
              /* An attached video's status line (lib/chatAttach), written
                 again in place: one line per video, never one per update. */
              <div key={i}>
                <p className="text-sm text-muted" data-testid="chat-run-status" role="status">
                  {turn.text}
                </p>
                {(() => {
                  // Every run the chat started can be stopped from its line.
                  const live = runs.find((r) => r.line === turn.runStatus && !r.finished)
                  return live ? (
                    <button
                      type="button"
                      className="btn-ghost !px-2 !py-0.5 text-xs mt-1"
                      title={t('Stops making Shorts from this video. Nothing is posted.')}
                      aria-label={t('Stop the run for {name}').replace('{name}', () => live.name)}
                      onClick={() => void stopRun(live.jobId)}
                    >
                      {t('Stop')}
                    </button>
                  ) : null
                })()}
                {turn.action?.kind === 'remake' && (
                  <button
                    type="button"
                    className="btn-ghost !px-2 !py-0.5 text-xs mt-1"
                    title={t('Makes Shorts from this video again, with the settings on the Dashboard.')}
                    disabled={busy}
                    onClick={() => turn.action && remake(turn.action.path, turn.action.name)}
                  >
                    {t('Make clips again')}
                  </button>
                )}
                {turn.suggest && (
                  <div className="mt-1 flex flex-wrap gap-1.5 items-baseline">
                    <span className="text-xs text-muted">{t('Try:')}</span>
                    <button
                      type="button"
                      onClick={() => {
                        setInput(turn.suggest ?? '')
                        document.querySelector<HTMLInputElement>('[data-assistant-input]')?.focus()
                      }}
                      title={t('Puts this in the message box, to edit before you send it.')}
                      className="text-xs px-2 py-1 rounded-full border border-raised text-muted hover:border-accent hover:text-ink transition-colors"
                    >
                      {turn.suggest}
                    </button>
                  </div>
                )}
              </div>
            ) : (
            <div key={i} className={turn.role === 'user' ? 'text-right' : ''}>
              <p
                className={
                  turn.role === 'user'
                    ? 'inline-block bg-raised rounded-lg px-2.5 py-1 text-sm text-left'
                    : 'text-sm whitespace-pre-wrap'
                }
              >
                {turn.text}
              </p>
              {turn.notice && (
                <p className="text-xs text-muted mt-1" role="status" data-testid="chat-anim-notice">
                  {turn.notice}
                </p>
              )}
              {turn.steps?.some((step) => !EDIT_TOOLS.has(step.tool)) && (
                <ul className="mt-1 space-y-0.5">
                  {turn.steps.filter((step) => !EDIT_TOOLS.has(step.tool)).map((step, j) => (
                    <li key={j} className="text-xs text-muted font-mono">
                      {step.tool}
                    </li>
                  ))}
                </ul>
              )}
            </div>
            )
          )
        )}
      </div>

      {plan && (
        // The plan gives way rather than growing: the card clips what does not
        // fit, and what sits below it is the input.
        <div className="mt-2 border border-accent/40 rounded-lg p-2 space-y-1 min-h-0 overflow-y-auto">
          <p className="text-xs font-medium">
            {schedule
              ? `${plan.length} ${t(plan.length === 1 ? 'clip ready to post to' : 'clips ready to post to')} ${schedule.platforms
                  .map((p) => {
                    const names = planNames(schedule, p)
                    return names ? `${platformLabel(p)} (${names})` : platformLabel(p)
                  })
                  .join(', ')}${
                  schedule.per_day
                    ? `, ${schedule.per_day} ${t('a day')}`
                    : schedule.every_hours
                      ? `, ${t('one every')} ${schedule.every_hours}h`
                      : ''
                }. ${t('Nothing has been posted yet.')}`
              : `${plan.length} ${t(
                  plan.length === 1
                    ? 'clip ready to upload. Nothing has been uploaded yet.'
                    : 'clips ready to upload. Nothing has been uploaded yet.'
                )}`}
          </p>
          {schedule && schedule.hashtags.length > 0 && (
            <p className="text-[11px] text-muted">
              {t('Adding')} {schedule.hashtags.map((h) => `#${h}`).join(' ')}
            </p>
          )}
          {plan.slice(0, 6).map((item) => (
            <p key={item.clip_id} className="text-[11px] text-muted">
              {item.title.slice(0, 48)} · {item.publish_at
                ? new Date(item.publish_at).toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })
                : t('as soon as it uploads')}
            </p>
          ))}
          {schedule &&
            Object.entries(schedule.channels).map(([platform, group]) => (
              <div
                key={`to-${platform}`}
                role="group"
                aria-label={`${t('Post to')} (${platformLabel(platform)})`}
                className="pt-1 space-y-1"
              >
                <p className="label" title={t('Which of your connected accounts this platform posts to.')}>
                  {t('Post to')} ({platformLabel(platform)})
                </p>
                <div className="flex flex-wrap gap-x-3 gap-y-1">
                  {group.map((c) => (
                    <label key={c.id} className="flex items-center gap-1.5 text-xs cursor-pointer min-w-0">
                      <input
                        type="checkbox"
                        checked={c.ticked}
                        disabled={busy}
                        onChange={(e) => setSchedule(tickChannel(schedule, platform, c.id, e.target.checked))}
                      />
                      <span className="break-all">@{c.name.replace(/^@/, '')}</span>
                    </label>
                  ))}
                </div>
                {unticked.includes(platform) && (
                  <p className="text-xs text-warn">
                    {t('Which {platform} channel?').replace('{platform}', () => platformLabel(platform))}
                  </p>
                )}
              </div>
            ))}
          {planNote && <p className="text-[11px] text-warn">{planNote}</p>}
          <div className="flex gap-2 pt-1">
            <button
              className="btn-accent !py-1 text-xs"
              disabled={busy || unticked.length > 0}
              title={unticked.length ? t('Pick a channel first.') : undefined}
              onClick={confirmPlan}
            >
              {schedule ? t('Schedule these') : t('Upload these')}
            </button>
            <button
              className="btn-ghost !py-1 text-xs"
              disabled={busy}
              onClick={() => {
                setPlan(null)
                setSchedule(null)
                updateChat((now) => ({ turns: withoutPlanNotes(now.turns) }))
              }}
            >
              {t('Cancel')}
            </button>
          </div>
        </div>
      )}

      {shown && (
        /* While an animation is made (N7): the time left, a thin bar and what
           it is doing now. Only while the engine reports a make. */
        <div className="mt-2 shrink-0 space-y-1" data-anim-progress aria-live="polite">
          <p className="text-xs">{shown.time}</p>
          <div
            className="h-1 rounded-full bg-raised overflow-hidden"
            role="progressbar"
            aria-label={shown.time}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={shown.fraction === null ? undefined : Math.round(shown.fraction * 100)}
          >
            <div
              className={`h-full bg-accent transition-[width] duration-1000 ${
                shown.fraction === null ? 'w-1/6 animate-pulse' : ''
              }`}
              style={shown.fraction === null ? undefined : { width: `${Math.round(shown.fraction * 100)}%` }}
            />
          </div>
          <p className="text-[11px] text-muted">{shown.stage}</p>
        </div>
      )}

      {attached && (
        /* The attached video (Fire Kitty's chip): a path on this PC, never
           uploaded. Shown as being checked until the engine has read it. */
        <div className="mt-3 shrink-0 flex">
          <span
            className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-accent/50 bg-accent/10 pl-2.5 pr-1 py-0.5 text-xs"
            role="group"
            aria-label={t('Attached video')}
            title={`${attached.path}
${t('It stays on your PC. Nothing is uploaded.')}`}
            data-chat-attached
          >
            <span className="truncate">{attached.name}</span>
            <span className="shrink-0 text-muted">
              {attached.checking
                ? `· ${t('Checking…')}`
                : lengthLabel(attached.seconds, t)
                  ? `· ${lengthLabel(attached.seconds, t)}`
                  : ''}
            </span>
            <button
              type="button"
              className="rounded-full px-1.5 text-muted hover:text-ink"
              aria-label={t('Remove the attached video')}
              title={t('Remove the attached video')}
              onClick={() => {
                removeAttached()
                document.querySelector<HTMLInputElement>('[data-assistant-input]')?.focus()
              }}
            >
              ×
            </button>
          </span>
        </div>
      )}
      {attachNote && (
        <p
          className={`mt-2 shrink-0 text-xs ${attachNote.warn ? 'text-warn' : 'text-muted'}`}
          role={attachNote.warn ? 'alert' : 'status'}
          data-chat-attach-note
        >
          {attachNote.text}
        </p>
      )}

      {micNote && (
        <p className="mt-2 shrink-0 text-xs text-warn" role="alert" data-chat-mic-note>
          {micNote}
        </p>
      )}

      {unpicked && (
        <p className="mt-2 shrink-0 text-xs text-warn" role="status" data-chat-unpicked>
          {t('Choose a model in the second list at the top before you ask.')}
        </p>
      )}

      <div className="flex gap-2 mt-3 shrink-0">
        <button
          type="button"
          className="btn-ghost !px-2 !py-1 shrink-0"
          aria-label={t('Attach a video')}
          title={t('Attach a video')}
          disabled={busy || ready === null}
          onClick={() => void pickAttachment()}
        >
          <Paperclip size={16} />
        </button>
        <input
          ref={inputRef}
          className="input flex-1 min-w-0 placeholder:text-ellipsis"
          data-assistant-input
          aria-label={t('Message for AI Chat')}
          value={input}
          disabled={busy || ready === null}
          placeholder={
            ready === null
              ? t('Checking…')
              : attached
                ? t('Say what to do with it, or press Ask to clip it')
                : videoOpen(where)
                  ? t('Ask for a change, like "cut the first 3 seconds"')
                  : t('Ask for something…')
          }
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') void send()
          }}
        />
        <MicButton disabled={busy || ready === null} onText={putDictated} onNote={setMicNote} />
        <button
          ref={askRef}
          className="btn-accent !py-1"
          disabled={busy || unpicked || (!input.trim() && !attached) || Boolean(attached?.checking)}
          onClick={() => void send()}
        >
          {busy ? t('Working…') : t('Ask')}
        </button>
      </div>
    </section>
  )
}
