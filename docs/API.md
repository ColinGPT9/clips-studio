# The local API

Clips Kitty is a desktop app on top of a **local HTTP service**. The desktop
window is one client of it. Anything else can be another: a Discord bot that
clips a stream on command, a batch runner, a web front end, an OBS integration,
a script that queues last night's VOD every morning.

Nothing needs to be added to the app for that to work. The service is already
running whenever Clips Kitty is open, on `127.0.0.1:8765`.

The service has about 175 HTTP routes and a WebSocket. This document covers the
subset meant to be built against. Most of the rest are the desktop UI talking
to itself, and are listed as internal below. Every route, with its stability
label (stable, experimental or internal), is in the generated
[API reference](developers/api-reference.md).

> **Every example here was run against a live instance**, and the responses are
> real (with the video titles swapped for made-up ones). If something in this
> file does not work, that is a bug worth reporting.

---

## Contents

- [Start it](#start-it)
- [Security: read this before binding anything](#security-read-this-before-binding-anything)
- [Which data directory you are talking to](#which-data-directory-you-are-talking-to)
- [Supported and internal](#supported-and-internal)
- [Conventions](#conventions)
- [Readiness](#readiness)
- [Submitting work](#submitting-work)
- [Watching progress](#watching-progress)
- [The queue](#the-queue)
- [Results](#results)
- [Models](#models)
- [Languages and export](#languages-and-export)
- [Publishing to YouTube](#publishing-to-youtube)
- [Streamer integrations](#streamer-integrations)
- [Watched channels](#watched-channels)
- [MCP: let an AI agent drive it](#mcp-let-an-ai-agent-drive-it)
- [WebSocket events](#websocket-events)
- [A complete example](#a-complete-example)
- [Gotchas](#gotchas)

---

## Start it

If the desktop app is open, the API is already up. It is the same process
tree, and the app is just a window onto it.

Headless, which is usually what an integrator wants:

```bash
python main.py serve --port 8765
```

Confirm it is alive:

```bash
curl http://127.0.0.1:8765/health
# {"ok":true}
```

**FastAPI's interactive docs are served too**, and they are generated from the
running code rather than written by hand, so they never drift:

| | |
|---|---|
| `http://127.0.0.1:8765/docs` | Swagger UI. Every endpoint, try them in the browser |
| `http://127.0.0.1:8765/redoc` | the same thing, easier to read |
| `http://127.0.0.1:8765/openapi.json` | the schema, for generating a client |

Use those for the full list. Use this document for which ones to build on and
what actually happens when you call them.

## Security: read this before binding anything

**There is no authentication. None.** Not a token, not a password, not an
origin check.

That is a deliberate trade for a single-user desktop app on loopback, and it
means anything that can reach the port can:

- read every video title, transcript and clip on the machine
- stream the video files themselves out of `/media/{clip_id}`
- queue downloads, delete clips, delete videos, change settings

`main.py` binds `127.0.0.1` by default and prints a warning if you change it:

```
WARNING: binding 0.0.0.0 — this API has no authentication.
```

**Requests must be addressed to `127.0.0.1` or `localhost`.**
- **Other hosts are refused.** A request whose `Host` header names anything else
  gets a 400. That stops a web page from reaching the API through DNS rebinding,
  where its own domain is pointed at this computer.
- **This is not authentication.** Any program running on this computer can still
  call the API.

**Exposing this to a network is not a supported configuration.** If you need
remote access, put your own authenticated service in front of it and keep the
API itself on loopback. `--host 0.0.0.0` exists for containers, where
"localhost" means the container and nothing on the host can reach in anyway.

## Which data directory you are talking to

Easy to lose an hour to, so it is near the top:

| How it is running | Where its database and videos live |
|---|---|
| Installed build | `%LOCALAPPDATA%\Clips Studio\data`, or the folder chosen in Settings > Where Clips Kitty keeps its files |
| A source checkout | `<repo>/data` |

`GET /storage/location` (below) answers which one this engine uses. Settings >
"Where Clips Kitty keeps its files" can move an installed build's data folder to
another drive; the folder chosen is kept in `%LOCALAPPDATA%\Clips Studio\storage.json`.
`CLIPS_STUDIO_DATA_DIR` and an absolute `paths.data_dir` in settings.yaml still
win over that, in that order.

These are **separate libraries with separate databases**. A checkout resolves
the relative `paths.data_dir` against the repo, not the working directory, so a
dev instance and an installed instance disagree about which videos exist even
though they serve identical routes on the same machine, and will happily fight
over the same port.

The engine's temp files live inside the data folder too: each engine process
works in `<data>/tmp/run-<process id>-<start time>`, and TMP, TEMP and TMPDIR
point there for everything it starts (FFmpeg, yt-dlp, Node, HyperFrames'
Chrome). Each HyperFrames run gets its own folder inside it, removed when the
run ends. A run folder holds a `.clips-kitty-run` marker naming the machine
that made it. In the background after it starts, an engine removes only run
folders that carry that marker, were made on the same machine (another PC or
container sharing the data folder keeps its folders), belong to an engine that
is no longer running, and are real folders, not links or junctions. Loose
files and any other folder in `<data>/tmp` are left alone, and nothing outside
it is touched. matplotlib's font cache is kept in `<data>/cache/matplotlib`
and PyTorch's kernel cache in `<data>/cache/torchinductor`.

What still uses `%TEMP%`: a frozen engine's matplotlib start-up hook makes an
empty folder there as it starts, which the engine removes straight away; and
when the ProgramData path can't be used (it has non-ASCII letters), the
English-only copy of espeak-ng's data for voice-overs is kept in
`%TEMP%\clips-kitty-espeak-ng-data` on purpose, so it is not rebuilt every
run. The desktop window (Electron) and Ollama are separate programs with
their own temp habits. Folders that versions before this one left in
`%TEMP%` are not removed.

Two consequences worth knowing before you debug something confusing:

- A video that is `done` in the installed app is unknown to a source run, so
  the "already processed" guard does not fire and it downloads again.
- If you run a second instance for development, give it `--port 8766`. It still
  runs its own worker thread and will claim jobs from *its* queue.

## Supported and internal

The endpoints in this document are the ones intended to be built on. They will
not change shape without a note in [CHANGELOG.md](../CHANGELOG.md).

These are the routes labelled **stable** in
[`server/api_stability.py`](../server/api_stability.py), and
`tests/test_api_contract.py` fails if one stops accepting what it accepted.
A few routes this document only mentions in passing are **experimental**: meant
for outside use, but not yet promised. The [API reference](developers/api-reference.md)
lists every route with its label.

**Everything else is internal**: branding assets, creator memory, caption
editing, the AI edit endpoints, feedback submission. They exist to serve one
specific screen and they change when that screen changes. They are visible in
`/docs`, they work, and depending on them is at your own risk.

That line is drawn now because it cannot be drawn retroactively. If something
internal is genuinely useful to you, open an issue asking for it to be
promoted, rather than pinning yourself to a version.

The app moves fast. The line above is a commitment to *tell you*, not a
guarantee of never changing.

## Conventions

- **JSON in, JSON out.** `Content-Type: application/json` on anything with a body.
- **Job IDs are integers.** `149`. Passing a non-integer gets a 422, not a 404.
- **Video IDs are strings with a platform prefix.** YouTube uses its own
  11-character ID (`aB3dEfGhIjK`), Twitch prefixes `tw_`, Kick prefixes `kick_`,
  an imported file gets `local_`. They cannot collide, which is the point.
- **Clip IDs are integers**, unique across all videos.
- **Errors** are `{"detail": "..."}` with 400 (bad request), 404 (no such
  thing), or 409 (queue full). Validation failures are FastAPI's standard 422
  with a list of field errors.
- **No pagination anywhere.** `GET /videos` returns every video, `GET /jobs`
  every job. Fine for a personal library; know it before you point this at
  10,000 rows.
- **Times are seconds as floats.** Timestamps are naive local ISO-8601
  (`2026-08-15T13:56:15`), not UTC, with no timezone marker.

---

## Readiness

### `GET /health`

```json
{"ok": true, "app_version": "1.1.4", "api_version": 1}
```

The liveness check. Cheap enough to poll.

- **`api_version`** changes only when a supported endpoint changes shape. A tool
  can check it once and tell its user to update Clips Kitty, instead of failing
  in some stranger way later.
- **`app_version`** is the installed release.

### `GET /health/preflight`

Whether it can actually *do* anything, which is a different question.

```json
{
  "ready": true,
  "checks": [
    {"name": "ffmpeg",  "ok": true, "detail": "8.1.2-essentials_build", "fix": "", "blocking": true},
    {"name": "ollama",  "ok": true, "detail": "running, 2 model(s) installed", "fix": "", "blocking": true},
    {"name": "model",   "ok": true, "detail": "gemma:7b installed", "fix": "", "blocking": true},
    {"name": "whisper", "ok": true, "detail": "large-v3-turbo, small bundled", "fix": "", "blocking": false},
    {"name": "gpu",     "ok": true, "detail": "NVIDIA GeForce RTX 3060 (13 GB)", "fix": "", "blocking": false},
    {"name": "disk",    "ok": true, "detail": "67 GB free", "fix": "", "blocking": false}
  ]
}
```

Seven checks: `ffmpeg`, `ffprobe`, `ollama`, `model`, `whisper`, `gpu`, `disk`.
**Call this before submitting work.** A failing `blocking` check means the job
will be accepted and then die: no model installed is the common one. `fix`
carries a human-readable remedy when a check fails.

`gpu` and `disk` are non-blocking: it runs on the CPU, slowly.

### `GET /system/stats`

```json
{
  "cpu_percent": 4.2, "ram_percent": 61.0,
  "data_dir_bytes": 48216342528, "disk_free_bytes": 72341598208,
  "gpu": {"name": "NVIDIA GeForce RTX 3060", "vram_used": 1024, "vram_total": 12288, "gpu_percent": 3},
  "display_adapter": null,
  "build_sha": "", "started_at": 1755261234.5, "uptime_seconds": 8134.2
}
```

`gpu` is `null` on a machine without one. NVIDIA cards are read through the
NVIDIA driver. AMD and Intel cards are read from Windows' adapter list and
Task Manager's GPU counters, with the same four fields plus `"vendor"`
(`"amd"` or `"intel"`) and `"live"`. When `live` is `false`, that Windows has
no GPU counters: `vram_used` and `gpu_percent` are `0` because they could not
be measured, not because the card is idle. `display_adapter` names AMD or
Intel graphics built into the processor (`{"name", "vendor", "vram_total",
"integrated": true}`) when `gpu` is `null`, and is `null` otherwise.

### `GET /storage/location`

Experimental. Where this engine keeps its files, and what decided that.

```json
{
  "path": "E:\\Clips Kitty", "source": "pointer", "pinned": false, "available": true,
  "default": false, "default_path": "C:\\Users\\you\\AppData\\Local\\Clips Studio\\data",
  "status": "ok", "drive": "E:", "free_bytes": 310000000000, "clips": 214, "move": null
}
```

`source` is `env` (`CLIPS_STUDIO_DATA_DIR`), `settings` (an absolute
`paths.data_dir`), `pointer` (moved in Settings) or `default`; `pinned` is true
for the first two, and Settings can't move a pinned folder. `available` is false
in a source checkout, where the folder can't be moved from Settings. `?measure=1`
adds `bytes`, the folder's size with the editor's own downloads (it walks the whole folder, so it can take a few
seconds). `move` describes a move that stopped or a kept old copy, for the
Settings card. Moving itself (`/storage/location/check`, `prepare`, `resume`,
`use`, `remove-old`, `forget-partial`) is internal: it needs the desktop app's
session header and runs with the engine stopped.

When the folder chosen in Settings is missing (a USB drive unplugged) or holds
another library, the engine does not start: `main.py` exits with code 78 and
says why on stderr. It never falls back to an empty library somewhere else.

## Submitting work

### `POST /jobs`

The main entry point. Only `url` is required.

```bash
curl -X POST http://127.0.0.1:8765/jobs \
  -H "Content-Type: application/json" \
  -d '{"url": "https://www.youtube.com/watch?v=aB3dEfGhIjK"}'
```

```json
{"job_id": 149}
```

Takes YouTube, Twitch and Kick links. Optional fields, all defaulting to the
values in `config/settings.yaml`:

| Field | Type | What it does |
|---|---|---|
| `force` | bool | process again even if this video is already done. A clip you edited is made again with its saved `render_opts` (below) |
| `max_clips` | int | cap clips from this video, 1-50 (a larger number is held to 50): only the highest-scoring are made. Not used by Longform Highlights, which is one video of every moment over the bar |
| `min_score` | int | quality bar, 0–100 |
| `captions` | bool | burn captions in (default true) |
| `caption_style` | object | font, size, colour, position, `words_per_caption`; `second_speaker` (bool) with `second_speaker_color` burns anyone but the main speaker in another colour; `animation` (`none`, `pop`, `fade`, `bounce`, `karaoke`, `slide`) and `safe_zone` (`off`, `tiktok`, `reels`, `shorts`), both off unless set. The font can be one of the fonts the app ships (`GET /fonts`). See [editor-suite/api/step3-captions.md](editor-suite/api/step3-captions.md) |
| `long_clips` | bool | 61–180s clips, for TikTok monetisation |
| `podcast` | bool | multi-camera: each shot gets a steady crop on whoever is talking |
| `two_people` | bool | keeps both people on screen, one above the other, instead of moving to whoever talks; a shot with one person or none, or two too close together for a box each, is framed as usual. Wins over `podcast`. Not with `gaming`, `sport`, `vertical_live`, `longform` or `whole` |
| `longform` | object | `{"mode": ...}`: `short_clips`, `clips_140`, `highlights` or `edited_stream`; add `"shorts": true` to make the 9:16 Shorts in the same job |
| `focus` | string | what the clips should be about, in plain words (up to 600 characters): a topic, a moment, a time range ("1:35-1:55", "near the end") or a style (funny, laughing, hype, reactions). It only adds points to what matches and never removes a clip; a must-have that was never said is reported in the video's `outcome.intent`, never invented |
| `sport` | object | a match: `{"name": "soccer", "highlights": "goals", "period": "full", "teams": "Team A"}`. `highlights` is `best`, `goals`, `goals_celebrations`, `saves`, `chances`, `attacking`, `cards`, `penalties` or `custom` (with `request`, the moments in words); `period` is `full`, `first_half`, `second_half` or `extra_time`; `footage` is `auto` (the default), `broadcast` or `sideline` (club or phone footage); `events` is the match's events as text, one per line ("18:16 Goal", "45+2' yellow card"); `reels` is any of `recap`, `teams` and `players`, the story reels to join from the clips; `teams` is optional. `GET /sports` lists them. Not with `gaming` or `podcast`. See [SPORTS.md](SPORTS.md) |
| `filter` | string | colour preset from `video/filters.py` |
| `watermark_profile_id` | int | branding profile applied to every clip. A text watermark's `font` is one of the families `GET /fonts` lists, burned in its heaviest upright file (new profiles get Montserrat); a profile saved with a Windows font keeps it, and one with no font burns in Arial |
| `webhook_url` | string | http(s) URL to POST once when this job finishes |
| `webhook_secret` | string | signs that POST, so the listener can trust it |
| `pipeline` | object or string | an installed Marketplace pipeline picks the moments instead of Clips Kitty's own scoring: `{"id": "publisher/name", "version": "1.2.0", "settings": {...}}`, or just the id. Not with `sport`, `gaming_scoring` or `longform` |
| `understand` | list | up to 3 installed Marketplace plugins that say what happens in each moment once it is found, in this order; their notes go to the AI that writes the titles, descriptions and hashtags. Each item is shaped like `pipeline`; one item alone is taken as a list of one |
| `rate` | list | up to 3 installed Marketplace plugins that give each moment a new score once it is found (and any understanding is done), in this order; the last one's score counts. A moment rated under `min_score` is set aside, unless it is a must-have. Shaped like `understand` |
| `edit` | list | up to 3 installed Marketplace plugins that suggest edits for the clips that will be made, once they are chosen (after any rating and the clip limit), in this order; each is handed what the ones before it suggested. The suggestions wait for the creator in the timeline editor and change no clip. Shaped like `understand` |

**`rate` and `understand`** work on the moments whoever found them: Clips
Kitty's own scoring, `sport`, `gaming_scoring` or a `pipeline`. They can't be
combined with `longform` (`shorts` included): "Rate & understand can't be
combined with Longform: Longform picks and writes its clips its own way. Turn
one of them off." Naming the job's own `pipeline` again is refused too:
"rate: example-dev/x is this job's pipeline, so it already scores and
describes the moments it finds". Each item must be installed, turned on and
able to do that step, or the job is refused with a message that names the
item, for example `rate[0]: the pipeline example-dev/x isn't installed`.
`{"clear": ["rate"]}` on `PATCH /jobs/{id}` drops one. Scores decide which
clips are made and their order, so where a watched channel or the daily
schedule posts only the best few, a rater decides which clips those are.
Developer guide: [Steps](developers/steps.md).

**`edit`** works on the clips a Shorts run makes, whoever found the moments.
It can't be combined with `longform`: "Suggest edits can't be combined with
Longform: Longform picks and writes its clips its own way. Turn one of them
off." The job's own `pipeline` may be named under it, and then has an edit
run of its own after the clips are chosen. Each item must be installed,
turned on and able to suggest edits, for example `edit[0]: the pipeline
example-dev/x can't suggest edits for clips: its manifest needs moments in
inputs and edits in outputs`. Each suggestion is kept in the clip's
`scores.plugin_edits` ([below](#get-videosvideo_idclips)); the clip itself is
made exactly as it would be without `edit`, and the edit step never writes a
clip's `render_opts` (what a run writes to a clip it makes again is under
**Clips the video already has**, below). Clips Kitty doesn’t put a suggestion into a clip by itself. Using one in the editor comes in a later update.
An edit plugin that couldn't run holds nothing back: its suggestions change
no clip, so watched channels and `then` publish as they would without it.
`{"clear": ["edit"]}` on `PATCH /jobs/{id}` drops it. The word means three
things: this job field is a list of plugins, while a clip's `render_opts.edit`
and the preview's `edit` are the timeline editor's edit list; a job's `edit`
never reaches a clip's render options. Developer guide:
[Steps › Suggest edits](developers/steps.md#suggest-edits-the-edit-step).

Apps without the Marketplace (2.0.0 and earlier) ignore `pipeline`, `rate`,
`understand` and `edit` without an error. `GET /plugins` tells them apart: those apps
don't have it.

**Two responses that are not failures and not `job_id`:**

```json
{"job_id": null, "already_processed": true, "video_id": "tw_2833826919"}
{"job_id": null, "already_queued": true, "video_id": "aB3dEfGhIjK", "queued_job_id": 148}
```

Re-submitting a finished video is silently a no-op without `force`, because
processing costs an hour and produces duplicate clips. **Check for `job_id`
being `null`** rather than assuming a job was created. Retry with
`{"force": true}` if you meant it.

**Clips the video already has.** A run that makes a window again keeps the
clip's title, description, hashtags and status. A clip the creator edited
(its `render_opts` hold `edit`, `crop`, `caption_lines`, `speaker_edits`,
`adjust`, `captions` or `normalize_audio`, or `"gaming": null`, or a `gaming`
with `by` `clip`) is made with its saved `render_opts`, except `profile`,
`podcast`, `two_people`, `vertical_live`, `sport` and `speaker_turns`, which the job
decides. In a Sports job only those per-clip keys are used, and the job's
caption style, filter, watermark and card words stay. In a Gaming / Reaction
job, an edited clip's `gaming` with `by` `video`, `creator` or none keeps its
layout and takes the job's webcam when a person chose it (`by` `user` or
`creator`); outside a Gaming / Reaction job, a `gaming` a run found or
remembered (`by` `video`, `creator` or none) is dropped. A `gaming` with `by`
`user` or `clip`, or `null`, stays in any job but Sports, and an edited clip
with no `gaming` gets the job's. Any other clip is made with the job's
options. No run changes the choices saved on a clip you edited: a run records
the split it rendered with and who is heard talking, and adds a Highlights
card where the clip had none; for clips nobody edited it also updates the
Highlights card words and the split to this run's.

Other outcomes:

- `409`: the queue is full (the cap is a real limit, not a greyed-out button)
- `422`: no `url` field

> Two known warts, both harmless: this returns **200**, not 201, and it accepts
> a stray `status_code` query parameter that does nothing. Do not send it.

### Webhooks: being told instead of asking

Pass `webhook_url` and the engine POSTs once, when the job reaches a terminal
state. That is the whole feature: no polling loop in your dock, your cron job or
your n8n flow for the forty minutes a stream takes.

```json
{"event": "job.done", "job_id": 149, "job_type": "process", "status": "done",
 "video_id": "aB3dEfGhIjK", "title": "Friday stream", "clips": 38, "error": ""}
```

`event` is `job.done`, `job.failed` or `job.cancelled`, so a listener can switch
on one field. Every key is always present, including on a job that failed before
its video was identified.

Add `webhook_secret` and the body is signed:

```
X-Clips-Kitty-Signature: sha256=<hmac-sha256 of the exact body bytes>
```

Verify against the **raw bytes you received**, not a re-serialised copy of them:
key order and spacing would differ and every signature would fail.

Three deliberate limits:

- **One attempt.** A retry queue turns a listener that was down into a burst of
  duplicate deliveries later, and `GET /jobs/{id}` is always there.
- **A 10 second timeout.** Delivery runs on the worker thread between two jobs,
  so a listener that accepts the connection and then hangs would stall the queue.
- **A failed delivery never fails the job.** It is a line in the job log.

`webhook_url` must be `http` or `https`; anything else is rejected at submission
with a `400`, rather than discovered forty minutes later.

### `POST /jobs/batch`

Several links at once, each with its own settings.

```bash
curl -X POST http://127.0.0.1:8765/jobs/batch \
  -H "Content-Type: application/json" \
  -d '{"items": [{"url": "https://www.twitch.tv/videos/123456789"}, {"url": "not a link"}]}'
```

```json
{
  "created": [{"url": "https://www.twitch.tv/videos/123456789", "job_id": 150, "video_id": "tw_123456789"}],
  "skipped": [{"url": "not a link", "reason": "unrecognized"}]
}
```

**Deliberately tolerant**: one bad link in a list of twelve reports itself and
the other eleven still queue. `reason` is one of `unrecognized`,
`already_processed`, `already_queued`, `queue_full`, `bad_option`. Always read
`skipped`. The request succeeds with a 200 even when nothing was queued.

### `POST /videos/local`

A file already on this computer. No download, same pipeline.

```json
{"path": "D:/streams/friday.mp4", "title": "Friday stream", "channel": "examplechannel"}
```

`title` defaults to the filename. **Set `channel`**: creator profiles key off
it, so an empty one means catchphrase learning and preference history quietly
do not run for that video. Accepts the same option fields as `POST /jobs`.

A path that is not a readable video gives `400`:

```json
{"detail": "not a video file this app can open: C:/does/not/exist.mp4"}
```

### `GET /sports`

The sports a job's `sport` option can name, with the choices each takes:

```json
[
  {
    "id": "soccer", "label": "Soccer",
    "highlights": [{"id": "best", "label": "Best moments"}, {"id": "goals", "label": "All goals"}],
    "periods": [{"id": "full", "label": "Full match"}, {"id": "first_half", "label": "1st half"}]
  }
]
```

(Shortened: soccer has nine highlight choices and four periods.) A `sport`
naming anything else is refused with a `400` that lists what is allowed.

## Watching progress

### `GET /jobs`

Every job, newest last. Note this is a **bare array**, not an object:

```json
[
  {
    "id": 149, "type": "process", "status": "done", "error": "",
    "video_id": "aB3dEfGhIjK", "title": "Friday stream",
    "position": 3, "attempts": 0, "interrupted": 0,
    "created_at": "2026-08-15T13:56:15", "started_at": "2026-08-15T13:56:15",
    "updated_at": "2026-08-15T14:41:02", "finished_at": "2026-08-15T14:41:02",
    "payload": "{\"url\": \"...\", \"force\": false}"
  }
]
```

`status` is `queued`, `running`, `done` or `failed`.

### `GET /jobs/{id}`

One job, same shape. `404 {"detail": "no such job"}` if it is gone.

### `GET /jobs/{id}/log`

```json
{"log": "…", "missing": false}
```

The run's own log file, last 300 lines. `?tail=2000` for more. `missing` is
true when the file has been cleaned up. The in-memory event stream only holds
minutes, which is no use for a batch that failed at 3am. **This is the endpoint
to surface when a job fails**; `error` on the job row is one line, and the log
is why.

### `POST /jobs/{id}/retry`

Re-queue a failed job with its original settings. A dub in an ElevenLabs or OpenRouter voice is run
again only for the Clips Kitty app itself (403 for anyone else, and nothing is queued), as
`POST /translate` starts one. A dub in such a voice that the app was closed in the middle of is not
queued again at the next start: it ends as `failed` and waits for a retry.

### `DELETE /jobs/{id}`

```json
{"deleted": 149}
```

Removes a queued job. Also works on a running one. See `POST /cancel` first.

### `POST /cancel`

```bash
curl -X POST http://127.0.0.1:8765/cancel \
  -H "Content-Type: application/json" -d '{"video_id": "aB3dEfGhIjK"}'
```

```json
{"cancelling": "aB3dEfGhIjK"}
```

**Cooperative, not immediate.** The pipeline stops at its next stage boundary
(or aborts the download). A job cancelled during transcription keeps running
until transcription finishes. Accepts `video_id` or `url`; `400` with neither.

A cancelled download can leave a `.part` file in `data/downloads/`. See
`POST /storage/cleanup`.

## The queue

### `GET /queue`

The grouped view the UI renders, and the one endpoint to poll if you only poll
one:

```json
{
  "processing": [], "queued": [], "completed": [], "failed": [],
  "paused": false,
  "estimate": {"queued_seconds": 0, "per_video_seconds": 2400, "samples": 6, "confident": true},
  "capacity": 5, "max_active": 5
}
```

`max_active` is the cap on videos waiting or running at once (**5**);
`capacity` is how many more you may add right now. When `capacity` hits zero,
`POST /jobs` returns `409` and `POST /jobs/batch` skips with
`"reason": "queue_full"`.

Job objects here are **richer than in `GET /jobs`**. They add `log_path`,
`display_title`, `channel`, `url`, `source_seconds`, `video_status` and the
`settings` snapshot. A finished **Make clips again** (the app's own, queued by
an internal route) also has `result`, what it did, such as
`{"made": 3, "new": 3, "again": 0, "removed": 2, "replaced": 2, "kept": 1, "unchanged": 1}`;
no other job has the key. A queued job of a [watched folder](#watched-folders) has
`"waiting_for_recording": true` while something is being recorded in one: it keeps
its place, and the videos behind it go first. Its `job` event with `"status": "done"` carries the
same `result`, and `GET /jobs` shows the column as stored (JSON text, `""`
for every other job). Details:
[docs/editor-suite/api/step2-remake.md](editor-suite/api/step2-remake.md).

`estimate.confident` is false below three samples, because a 3-hour stream and
a 20-minute upload do not cost the same and two data points cannot tell you
which you have. Do not show a countdown when it is false.

### `POST /queue/pause` · `POST /queue/resume`

```json
{"paused": true}
```

Stops claiming new work. Whatever is running keeps running. **The pause state
lives in the database**, so it survives a restart, and a paused queue that
nobody un-paused looks exactly like a broken app. Check `paused` before
reporting that nothing is happening.

## Results

### `GET /videos`

Every processed video, newest first. A bare array:

```json
[
  {
    "video_id": "aB3dEfGhIjK", "title": "Friday stream",
    "channel_id": "", "channel_name": "examplechannel",
    "status": "done", "duration": 10842.0, "clip_count": 38,
    "creator_id": 4, "creator_name": "examplechannel",
    "process_seconds": 2831.4,
    "created_at": "2026-08-12T21:49:50", "updated_at": "2026-08-12T22:09:28"
  }
]
```

Each video also carries `outcome`: what its last run made of it, or `null`.
It holds numbers such as `clips`, `candidates`, `best_score`, `min_score`
and `rejected` (by reason) and, when the run made no clips, a `cause`
(`no_candidates`, `no_people`, `duplicates`, `below_threshold`, `rated_out`
or `null`). `outcome.intent` and `outcome.sport` are described with `focus` and
`sport`. A run with `understand`, `rate` or `edit` adds:

- `steps`: one entry for each plugin run, in order:
  `{"plugin", "version", "name", "steps", "ok", "given", "noted", "rated", "set_aside"}`,
  plus `error` when it didn't run. `error` is one sentence for the creator,
  such as "It isn't installed any more." An edit run's entry has `steps`
  `["edit"]`, `given` the clips it was handed and `suggested` how many of them
  it suggested an edit for; its `noted`, `rated` and `set_aside` are 0.
- `rated_out`: how many moments a plugin rated under the minimum score, when
  any were. The cause `rated_out` means every moment was set aside that way.

### `GET /videos/{video_id}/clips`

```json
[
  {
    "id": 80, "video_id": "aB3dEfGhIjK",
    "start_s": 3574.12, "end_s": 3590.64, "score": 98,
    "title": "The one about the sandwich",
    "description": "A short summary written by the model.",
    "hashtags": ["#clip", "#stream", "#funny"],
    "hook": "the transcript line the clip was chosen for",
    "path": "C:\\Users\\you\\AppData\\Local\\Clips Studio\\data\\clips\\…\\clip_03574-03590.mp4",
    "status": "queued", "scheduled_for": null,
    "created_at": "2026-08-12T22:00:50",
    "scores": {"text": 88, "audio": 54, "visual": 72, "reaction": 66,
               "engagement": 85, "action": 10, "trending": true,
               "source": "transcript", "rerank_position": 2},
    "render_opts": {"caption_style": {"font": "Arial", "font_size": 84,
                    "words_per_caption": 3, "uppercase": true}, "podcast": true}
  }
]
```

`score` is the final 0–100 ranking; `scores` is the breakdown that produced it,
which is the interesting part if you are building your own selection on top.

A clip a plugin suggested edits for (the job's `edit`) carries them in
`scores.plugin_edits`, one entry for each suggestion:

```json
"plugin_edits": [
  {"id": "3f1c0a9e7b2d", "plugin": "example-dev/quarkbloom-trimmer", "version": "1.0.0",
   "name": "Quarkbloom Trimmer", "window": [812.0, 841.5], "min_length": 10.0,
   "edit": {"cuts": [[815.6, 820.6]], "title_overlay": {"text": "Triple bloom!", "seconds": 3}},
   "reason": "Cuts the respawn wait", "state": "new"}
]
```

`id` is the same whenever the same plugin suggests the same edit, in every
run and every version, so the creator's decision carries over a forced re-run.
`window` is the clip's start and end when it was suggested, and `edit` holds
`cuts`, `mutes`, `volume`, `fade_in`, `fade_out`, `speed`, `title_overlay` and
`crop` as Clips Kitty fitted them, its times in seconds of the video. `state`
is `new`, `hidden` (put away by the creator, or used once and no longer in the
clip's saved edit) or `used`. A used entry has `applied`, what it put in the
clip and is still there: `{"removed", "mutes", "muted_words", "values"}`, the
cuts it took out, the mutes it added, the words those hide in the captions
(`{start, end, word}`) and `{field: {before, after}}` for each of `volume`,
`fade_in`, `fade_out`, `speed`, `hook` and `crop` it changed, all in video
seconds. It may also have `remade: true`: the clip's file was made again
without its saved edit (the edit was saved while a run was making the clip),
and the editor says so. Nothing in
`plugin_edits` changes a clip by itself.

`PATCH /clips/{clip_id}` with `{"suggestion": {"id": "3f1c0a9e7b2d", "state":
"hidden"}}` hides one, and `"state": "new"` shows it again. Nothing renders. A
suggestion is used only by a render that applies it (`suggestions`, under
[`render_first`](#publishing-to-youtube)): any other state is 400 "suggestion:
state must be hidden or new; a suggestion is used by applying it", and an id
the clip doesn't have is 404 "no such suggestion on this clip". A used
suggestion whose parts the clip's saved edit still holds can't be hidden or
shown: that is 409 "suggestion: some of it is still in the clip's saved
edit. Take it back and apply your edits, and Clips Kitty hides it then".
A clip from a `sport` job also carries the moment it is: `sport_event`
(`goal`, `save`...), `sport_label`, `sport_minute` (from the match clock),
`sport_t` (seconds into the video), `sport_team`, `sport_player`, `sport_period`,
`sport_why` (the signals that marked it) and `sport_bonus`. A story reel (the
`reels` option) carries `sport_reel` (`recap`, `team` or `player`) and
`sport_parts` instead, and `reel` and `of` (its team or player) in its render
options; re-rendering one is refused. The video's `outcome.sport`
says what the match gave: the moments found by type, the replays grouped and
the score read.

> **An unknown video ID returns `200 []`, not 404.** A typo in a video ID is
> indistinguishable from a video with no clips. Check `GET /videos` first.

### `GET /media/{clip_id}`

The rendered MP4.

```
curl -r 0-63 http://127.0.0.1:8765/media/80
→ 206 Partial Content, video/mp4, Content-Range: bytes 0-63/8922466
```

Supports range requests, so it can be the `src` of a `<video>` element and seek
properly. `404` if the clip or its file is gone. **`HEAD` returns 405**. Use a
one-byte range request if you only want the size.

### `GET /clips/{clip_id}/captions`

```json
{"lines": [{"start": 0.0, "end": 0.98, "text": "the first caption line"}]}
```

Clip-relative seconds. `GET /clips/{clip_id}/words` is the same data at word
granularity as `{"words": [{"start", "end", "word"}]}`, and returns
`{"words": []}` when the transcript file has been cleaned up.

## Models

### `GET /models`

```json
{
  "active": "ollama/gemma:7b",
  "installed": [{"name": "gemma:7b", "size_gb": 5.01}],
  "recommended": {"model": "gemma3:12b", "reason": "Sized for 13 GB of VRAM — …", "size_gb": 8},
  "recommendations": [{"hardware": "8 GB VRAM", "model": "gemma:7b", "note": "…"}],
  "other_models": [{"purpose": "Translation / multilingual", "model": "qwen3:8b / qwen3:14b", "note": "…"}]
}
```

`recommended` is the single answer for *this* machine, measured from actual
VRAM, and its `size_gb` is about how much setup downloads for it, in GB.
`recommendations` is the whole table.

### `POST /models/activate`

```json
{"tag": "gemma3:12b"}
```

`400 {"detail": "'x' is not pulled yet"}` if it is not installed. Anything
Ollama serves works. The app has no allow-list.

### `POST /models/pull`

Downloads a model. Returns immediately; **progress arrives on the WebSocket**
as `{"type": "model_pull", "tag": …, "status": "done"}` (or `"error"`). A 12 GB model
on a slow connection is not an HTTP request you want to hold open. `"done"` comes only
once Ollama has said the pull succeeded and lists the model; a download that stopped
short is an `"error"`. Asking for a tag that is already downloading starts nothing and
returns `{"started": tag, "already": true}`.

### The speech model for AMD and Intel cards: `/models/gpu-speech`

Internal (the Settings row and the setup wizard). AMD and Intel cards run Whisper
large-v3-turbo through DirectML from a 1.95 GB ONNX download; NVIDIA and
processor-only PCs answer `"offered": false` and never download it.

`GET /models/gpu-speech`:

```json
{
  "offered": true, "installed": false, "card": "AMD Radeon RX 9060 XT",
  "folder": "C:\\Users\\you\\AppData\\Local\\Clips Studio\\data\\models\\whisper-onnx\\large-v3-turbo",
  "size_bytes": 1949795296, "size_text": "1.95 GB", "missing_bytes": 1537795296, "missing_text": "1.54 GB",
  "download": {"status": "downloading", "completed": 412000000, "total": 1949795296,
               "file": "encoder.onnx", "error": null, "done": false}
}
```

`missing_bytes` (and `missing_text`) is what a download would still fetch: less than the full
size once a cut or cancelled download has started, since the next one carries on.
`download.status` is `idle`, `starting`, `downloading`, `done`, `error` or `cancelled`;
`error` is a plain sentence (no internet, not enough space, a damaged file, the files not at
their address). Ask again while it runs; the app asks every second.

| Route | What it does |
|---|---|
| `POST /models/gpu-speech/download` | Starts the download: `{"started": true}`, `{"started": true, "already": true}` while one runs, or `{"started": false, "installed": true}`. `409` on a PC that isn't offered it. Each file is checked against its pinned size and SHA-256 before it is moved into place; a cut download carries on from where it stopped. |
| `POST /models/gpu-speech/cancel` | Stops it: `{"cancelled": true}`, or `false` when nothing was running. What arrived is kept for the next try. |

### Where the AI runs: `/ai`

Local (Ollama and Whisper on this machine) is the default. For a machine that
cannot run the models, a cloud provider can do the AI work, or the transcription,
on **the user's own API key**, billed by that provider. There is no Clips Kitty key
or proxy. See [AI-BACKENDS.md](AI-BACKENDS.md) for what each provider does.

`GET /ai`:

```json
{
  "active": {"provider": "ollama", "model": "gemma:7b", "local": true},
  "transcription": {"backend": "local", "model": ""},
  "providers": [
    {"id": "ollama", "label": "This PC — Ollama", "local": true, "has_key": false, "key_tail": "", "…": "…"},
    {"id": "openrouter", "label": "OpenRouter", "local": false, "stt": true,
     "stt_models": ["openai/whisper-large-v3-turbo", "…"],
     "preferred": {"text": "google/gemma-4-26b-a4b-it", "stt": "openai/whisper-large-v3-turbo",
                   "text_family": "google/gemma"},
     "key_label": "OpenRouter API key", "key_url": "…", "pricing_url": "…", "privacy": "…",
     "has_key": true, "key_tail": "9f3a"}
  ]
}
```

No route ever returns a key; `key_tail` is its last four characters.

| Route | What it does |
|---|---|
| `PUT /ai/providers/{id}/key` `{"api_key"}` | Checks the key with the provider, then keeps it. A key that fails is not saved; `400` says why in plain words. |
| `DELETE /ai/providers/{id}/key` | Deletes the stored key. |
| `GET /ai/providers/{id}/models` | Models that can do the job, from the provider, with the user's key: `{"models": [{"id", "name", "context", "json_schema", "tools", "note"}]}`. Cached for a day; `?refresh=true` asks again. |
| `POST /ai/providers/{id}/test` `{"model"}` | Key, reachability and whether the model is offered, without spending tokens: `{"ok", "kind"?, "message"}`. |
| `POST /ai/activate` `{"provider", "model"}` | Which model does the AI work. `"ollama"` switches back to local (the last local model used); a cloud provider needs a saved key. |
| `POST /ai/transcription` `{"backend", "model"}` | `"local"` (Whisper here, the default) or a provider with `stt`. |

A cloud provider's failure fails the job with a message that says what to do
(bad key, out of credit, rate limited, model not offered). Nothing ever falls
back to another provider or to the local model.

#### The person's own local server: `/ai/local-server`

An OpenAI-compatible server the person already runs on this PC or their home
network (LM Studio, Jan, llama-server, KoboldCpp, Ollama's `/v1`), set up in
Settings > Advanced settings. These routes are internal: they need the
`X-Clips-Kitty-Session` header and refuse a request from a web page, like the
voice routes. The engine makes every request to the server; the key is never in
an answer (`has_key`, `key_tail` only).

| Route | What it does |
|---|---|
| `GET /ai/local-server` | `{"address", "default_address", "model", "in_use", "has_key", "key_tail", "tested", "privacy", "loopback"}`. `tested` is the last Test per model: `{"json", "tools", "short", "at"}` (`short`: its context length was too short). |
| `PUT /ai/local-server` `{"address"?, "model"?}` | Saves them. Only `http://` on loopback (127.x, `localhost`, `::1`), 10.x, 172.16-31.x, 192.168.x or a `*.local` name with at least one such address (the request goes to that address; the name's other ones are never used); anything else is `400` with a plain sentence, and so is a name no computer on the network answers to. With `/v1` added when no path is given. A new host or port is another server: the saved key and every `tested` result are forgotten. |
| `PUT /ai/local-server/key` `{"api_key"}` | Saves the optional key. |
| `DELETE /ai/local-server/key` | Removes it. |
| `GET /ai/local-server/models` | `{"models": [{"id", "name", "tools"}], "notice", "note"}` from the server's `/models`; `409` when nothing answers, `400` when the list doesn't come within 15 seconds. `notice` is a sentence when the saved model is not in the list, or when the server lists models but none has a usable name (letters, numbers and `._:/@+-`), else `""`. `note` is a sentence when only some were left out for their names, else `""`. |
| `POST /ai/local-server/test` `{"model"?}` | `{"ok", "steps": [{"id": "reachable" \| "models" \| "json" \| "tools", "ok", "message"}], "summary"}`. Spends one clip-picking answer (a prompt of some 5,700 tokens) and one AI Chat turn with its whole tool list on the server, so a context length that is too short fails here even when the server cuts the prompt without an error. |
| `POST /ai/local-server/use` `{"on"}` | On: `model` becomes `local_server/<model>` and the previous choice is remembered. Off: back to it (or Ollama when its key or sign-in has gone). AI Chat moves with it: a model picked with `PUT /agent/model` counts only on the side of this switch it was picked on. Answers with `GET /ai`'s body. |

These routes answer with the sentences the section shows. One that sends people to
Settings > Advanced settings (a missing key, a model the server doesn't have, an answer that isn't
OpenAI-compatible, a `.local` name not found) says "above" instead, because the person is already
there; a job and AI Chat keep the Settings wording.

While it is in use, `GET /ai` has `"active": {"provider": "local_server", "model", "local": false,
"server": true}` and `"local_server": {"label", "model", "in_use": true}`. `POST /ai/activate` and
`POST /models/activate` refuse a `local_server` choice (`400`): only the switch turns it on. A
server that is not running fails a job before anything is downloaded, with a plain message, and
nothing falls back to another AI. A job that translates, dubs or exports in other languages fails
with the plain reason too when any AI, this one, Ollama or a cloud one, could not be reached or
refused: the original words are never saved as a translation.

## Languages and export

### `GET /languages`

```json
{
  "languages": [{"code": "es", "name": "Spanish", "native": "Español",
                 "can_dub": true, "caption_font": null}],
  "dubbing_available": true
}
```

20 languages. `caption_font` is non-null where burned captions need a specific
font for the script. Chinese gets Microsoft YaHei, Hindi gets Nirmala UI,
because the default Latin fonts render those as empty boxes, permanently, in
the video.

**`dubbing_available` reflects whether the speech engine is importable.** It
is true in installed builds from 1.1.3, which bundle it, and false in a source
checkout without the optional dependency. `can_dub` describes the language, not
your installation. Check both.

### `POST /translate`

```json
{"clip_ids": [80, 81], "languages": ["es", "pt"], "stage": "translate"}
```

`stage` is `translate` (produce text for review) or `export` (write files).
With `export`, `folder` is where they land, and `burn`, `dub`, `subtitles` and
`post_text` choose what gets written. `400 {"detail": "no clips selected"}` on
an empty list.

### `POST /clips/{clip_id}/export`

```json
{"folder": "D:/clips/friday"}
```

Copies the clip out with its final filename. Returns `{"exported": [...]}`, and
**returns 200 with an empty list rather than 404 when the clip does not
exist**. Check the array, not the status.

`POST /export/batch` takes `{"clip_ids": [...], "folder": "..."}`.

Both take an optional `preset`. Without one (or with `null` or `"original"`)
the clip is copied exactly as above. `"default"` is the preset saved in
Settings → Export, and an object is a preset of its own: a size, shape,
quality, codec, frame rate, sound and an optional size limit. Anything but
Original is encoded in the background instead of copied: the answer is
`{"exported": [], "jobs": [...], "skipped": [...]}` at once, the file appears
when its job is done, and progress arrives as `export` events on `/ws`. A
preset needs the `X-Clips-Kitty-Session` header (see Plugins). The preset's
fields, the job routes and the events are internal for now:
[docs/editor-suite/api/step1-export.md](editor-suite/api/step1-export.md).

Every clip that is copied out gets `exported_at` set to the time of the export.
Clip JSON from `GET /videos/{video_id}/clips` carries `exported_at`, an ISO
timestamp or `""`. Set or clear it by hand with `PATCH /clips/{clip_id}` and
`{"exported": true}` or `{"exported": false}`. Marking a clip that is already
marked keeps its original time.

Clip JSON also carries `edited_at`, an ISO timestamp or `""`: when a person
last changed the clip's title, description or hashtags (`PATCH /clips/{clip_id}`
with a different value), or asked for it to be rendered again (set as the
render is queued, so one that fails leaves it set too). The app's **Make clips
again** keeps such a clip; its routes are internal for now:
[docs/editor-suite/api/step2-remake.md](editor-suite/api/step2-remake.md).

And `media_version`, a short string that changes whenever the clip's file
does (`""` when it has none). A clip's id can stay the same while its file is
written again in place (Make clips again, an end card added later), so put
it on the video URL to show the file as it is now:
`/media/{clip_id}?v={media_version}`. The engine ignores the `v`.

## Publishing to YouTube

Optional, and **off unless the user has switched it on** in Settings. While it is
off, `GET /youtube/status` returns `{"enabled": false}` and every other endpoint
here returns **404**. A disabled feature looks absent rather than refused. Check
status first; do not treat a 404 as a fault.

Publishing needs the user's own Google Cloud OAuth client. Nothing is proxied
through a server, and **no endpoint here ever returns a token or a client
secret**, in any form.

### Is it available?

```bash
curl http://127.0.0.1:8765/youtube/status
```

```json
{
  "enabled": true,
  "backend": "windows-dpapi",
  "has_client": true,
  "connected": true,
  "scopes": ["https://www.googleapis.com/auth/youtube.upload",
             "https://www.googleapis.com/auth/youtube.readonly"],
  "playlists_available": false,
  "channel": {"id": "UCxxxxxxxx", "title": "My Channel", "handle": "@mychannel"},
  "settings": {"enabled": true, "privacy": "public", "category_id": "22",
               "made_for_kids": false, "playlists_enabled": false,
               "notify_subscribers": true, "region": "US"},
  "quota": {"uploads_used": 3, "uploads_limit": 100, "remaining": 97, "resets_at": ""}
}
```

`quota` counts **uploads**, not units. Since June 2026 `videos.insert` has its own
daily bucket (100 per Google Cloud project) separate from the 10,000-unit pool
the other endpoints share. The count is advisory: two installs sharing one key
cannot see each other, so a 403 from YouTube is always the truth.

### Publish a clip

```bash
curl -X POST http://127.0.0.1:8765/clips/812/publish   -H 'Content-Type: application/json'   -d '{"title": "The comeback", "description": "No way", "tags": ["gaming"],
       "privacy": "public", "made_for_kids": false}'
```

```json
{"publish_job_id": 4, "render_job_id": null}
```

Returns immediately. Watch the `publish` WebSocket events, or poll
`GET /clips/812/publish`.

| Field | Notes |
|---|---|
| `title` | required, 100 characters |
| `description` | 5,000 characters. Timestamps become chapters. |
| `tags` | 500 characters in total, not a count |
| `category_id` | see `GET /youtube/categories` |
| `privacy` | `public` / `unlisted` / `private` |
| `publish_at` | RFC 3339 with an offset. Forces `privacy` to `private`. |
| `made_for_kids` | YouTube requires an explicit answer |
| `contains_synthetic_media` | altered/synthetic-content disclosure |
| `license` | `youtube` or `creativeCommon` |
| `embeddable`, `public_stats_viewable`, `notify_subscribers` | booleans |
| `default_language`, `playlist_id`, `thumbnail` | optional |
| `render_first` | `{start?, end?, render_opts?, suggestions?}`: re-render before uploading |

**`render_first` is how "no manual export" works.** Pass the editor's pending
`render_opts` and the clip is re-rendered through the ordinary `render` job
first, then uploaded. Omit it and the existing rendered file is used as-is.
Either way the clip's own `render_opts` are never modified. The project stays
editable.

`render_first.suggestions` says which edits a plugin suggested this render
puts in the clip, as the editor used them: `{"used": [{"id", "applied"}]}`,
at most 8, with `applied` shaped as in `scores.plugin_edits`
([above](#get-videosvideo_idclips)). The internal `POST /clips/{clip_id}/render`
(Apply edits) takes the same field. Only what the render really changed, and
only parts of each suggestion, is recorded, so a client can never mark more
than it put in. Each value's `before`, which Take it back puts back, is taken
as the client sent it, checked only to be a value the editor could hold. A
wrong shape is a 400, such as "suggestions: expected {used: [{id,
applied}]}".

### Scheduling

Send `publish_at`. The video is uploaded **now**, set private, and YouTube
publishes it at that time. There is no local timer and nothing has to stay
running; once the call returns, this app has no further part in it.

Must be at least 15 minutes ahead, and must carry an offset (`...Z` or
`+01:00`). A bare local time is rejected rather than guessed at.

### Publishing state

```bash
curl http://127.0.0.1:8765/clips/812/publish
```

```json
{
  "upload": {"clip_id": 812, "youtube_id": "dQw4w9WgXcQ", "privacy": "public",
             "actual_privacy": "private", "state": "locked_private",
             "publish_at": "", "channel_title": "My Channel"},
  "job": null
}
```

**Compare `privacy` against `actual_privacy`.** When they differ and `state` is
`locked_private`, YouTube overrode the request, which is what happens to every
upload from a Google Cloud project that has not passed YouTube's compliance
audit. It is permanent and cannot be undone in Studio. Surface it; do not report
success.

`state` is one of `uploaded`, `locked_private`, `rejected`, `failed`.

### The rest

| Endpoint | Purpose |
|---|---|
| `PATCH /youtube/settings` | enable/disable and publishing defaults |
| `PUT`/`DELETE /youtube/credentials` | install or remove the user's OAuth client |
| `POST`/`GET /youtube/connect` | start the browser consent, then poll it |
| `POST /youtube/disconnect` | revoke and forget the token |
| `GET /youtube/categories?region=US` | assignable categories |
| `GET /youtube/playlists` | needs the full `youtube` scope (opt-in) |
| `GET /youtube/uploads?limit=50` | publishing history |
| `POST /publish/{job_id}/cancel` | cancel an upload in flight |
| `GET /clips/{id}/frame?t=12.5` | a JPEG frame, for a thumbnail picker |
| `POST /clips/{id}/thumbnail` | choose a thumbnail by `path` or by `t` |

Of these, `GET /youtube/status`, `POST /clips/{id}/publish` and
`GET /clips/{id}/publish` are **supported**; the rest exist to serve the Settings
screen and may change with it.

### One thing that will surprise you

An upload interrupted by a crash or a quit is marked `interrupted` and is
**never retried automatically**. From the outside there is no way to tell whether
YouTube finished receiving the file, and a retry that guesses wrong posts the
video to someone's channel twice. Ask the user to check their channel instead.

## Streamer integrations

For a tool that sits next to a livestream, such as the Clips Kitty OBS Plugin.

- **Your tool** decides the stream has really ended, then hands it over.
- **Clips Kitty** finds the VOD the platform publishes afterwards, queues it once,
  and reports progress in terms a small dock can show.

Clips Kitty does not need to be running while the stream is live. Launch it
after the stream, wait for `GET /health`, then post the stream.

### `POST /integrations/streams`

```json
{
  "session_id": "3f2a9c1e-7b64-4d8a-9e21-5c0b6a1f4d77",
  "source": "obs",
  "platform": "twitch",
  "channel": "yourchannel",
  "started_at": 1757790000,
  "ended_at": 1757801400,
  "preset": "standard"
}
```

| Field | Notes |
|---|---|
| `session_id` | Yours: 8 to 64 letters, digits and hyphens. A UUID works. Posting the same id again returns the existing stream and creates nothing. |
| `platform` | `twitch`, `youtube` or `kick`. |
| `channel` | The channel handle, without `@`. Needed to find the VOD automatically. |
| `started_at`, `ended_at` | Unix seconds, as your tool saw them. The VOD is matched by start time. |
| `preset` | An `id` from `GET /integrations/presets`. |

Returns the stream, as below, plus `"created": true` or `false`.

### `GET /integrations/streams/{session_id}`

```json
{
  "session_id": "3f2a9c1e-7b64-4d8a-9e21-5c0b6a1f4d77",
  "source": "obs", "platform": "twitch", "channel": "yourchannel",
  "started_at": 1757790000.0, "ended_at": 1757801400.0, "preset": "standard",
  "state": "processing",
  "vod_url": "https://www.twitch.tv/videos/2869889709", "video_id": "tw_2869889709",
  "job_id": 212, "waiting_behind": 0, "error": "",
  "progress": {"stage": "analyze", "label": "Finding the best moments",
               "percent": 57, "eta_seconds": 1480, "elapsed_seconds": 1930}
}
```

| `state` | Meaning | Extra fields |
|---|---|---|
| `waiting_for_vod` | Looking for the VOD every 5 minutes, for up to 2 hours after the stream ended. | |
| `needs_link` | It can't look (Kick, or no channel name) or didn't find the VOD. `error` says which, in words a streamer can read. Post the link. | |
| `queued` | In the queue. | `waiting_behind`: videos ahead of it. `queue_paused`: `true` while it waits for someone to press Start. |
| `processing` | Running. | `progress`: stage, label, percent and `eta_seconds` (`null` for the first few percent). |
| `complete` | Done, or that VOD had already been processed. | `clips`: how many were made. |
| `error` | The job failed, or the queue was full. | `error` for the streamer, `details` for a log. |
| `cancelled` | Cancelled here, or removed from the queue in the app. | |

Poll it every few seconds while a dock is open. It reads the queue live, so it
never goes stale.

**It never starts other videos.** Clips Kitty does not start processing on its
own; the queue starts stopped. A stream you hand over counts as the go-ahead for
that stream only.
- **Nothing else waiting, queue stopped:** the queue starts.
- **Other videos already waiting:** it stays stopped and `queue_paused` is
  `true`. Tell the user to press Start in Clips Kitty.

The percentages use the same stage weights as the app, so a dock and the app
never disagree about the same job.

### `POST /integrations/streams/{session_id}/link`

```json
{"url": "https://kick.com/yourchannel/videos/12345678-1234-1234-1234-123456789abc"}
```

For `needs_link`: queues that link instead. Once the stream is queued,
processing or complete, posting again returns it unchanged.

### `DELETE /integrations/streams/{session_id}`

Removes a queued job, or cancels a running one, and marks the stream
`cancelled`. A finished stream is left as it is.

### `GET /integrations/presets`

```json
[
  {"id": "standard", "name": "Standard", "description": "Vertical clips with captions.", "options": {}},
  {"id": "podcast", "name": "Podcast", "description": "For multi-camera podcasts: each shot gets a steady crop on whoever is talking.", "options": {"podcast": true}},
  {"id": "long_clips", "name": "Long clips", "description": "Clips between 61 and 180 seconds long.", "options": {"long_clips": true}},
  {"id": "highlights", "name": "Stream highlights", "description": "A horizontal highlights video of the stream.", "options": {"longform": {"mode": "highlights"}}}
]
```

Named bundles of options `POST /jobs` already accepts. Show `name` and
`description`, and send `id`.

### Publishing a batch: plan first, then execute

`POST /publish/plan` works out what publishing a set of clips would do and
**creates nothing**:

```json
{"clip_ids": [80, 81, 82], "start_at": "2026-09-18T12:00:00-05:00", "every_hours": 1}
```

```json
{"items": [{"clip_id": 80, "title": "...", "description": "...",
            "privacy": "private", "publish_at": "2026-09-18T17:00:00Z"}],
 "warnings": []}
```

The description is resolved exactly as the worker will build it, standing block
and hashtags included, so the preview is the truth rather than an approximation.
Scheduled items come back **private**: YouTube rejects `publishAt` on anything
else, and flips them public itself at the time.

Omit `start_at` and `every_hours` to upload as soon as each is ready. An interval
without a start is refused, as is a start inside the 15 minute lead time, because
a batch must not slip past a check a single upload has to pass.

`warnings` is where a plan bigger than today's remaining quota says so, before
anything is spent.

`POST /publish/plan/execute` takes the items back and creates one ordinary
publish job per clip:

```json
{"started": [{"clip_id": 80, "publish_job_id": 12}],
 "skipped": [{"clip_id": 81, "reason": "This clip has no rendered file yet."}]}
```

**One clip's problem never costs the batch.** Titles are optional on the way
back: an agent that only moved the schedule does not have to repeat metadata it
never touched, and the clip's own title is used.

### Thumbnails made on this machine

`POST /clips/{clip_id}/thumbnail/generate?count=3` looks through the clip for
frames with a face in them, crops each to 16:9 around the face, burns the clip's
hook across the bottom and writes up to four candidates.

```json
{"generated": 3}
```

**Zero is a normal answer**, not an error: a clip with no readable frame gets
none, and the three fixed suggestions (a quarter, half and three quarters in)
are still there. Everything degrades rather than fails, so a missing face
cascade means a centre crop and a machine with no usable font means no burned
text.

Fetch one with `GET /clips/{clip_id}/thumbnail/generated/{index}`, where index 0
is the best-ranked. Keep one with the normal chooser:

```json
{"generated": 0}
```

`POST /clips/{clip_id}/thumbnail` takes exactly one of `image` (base64),
`t` (seconds into the clip) or `generated` (an index). Candidates are replaced
each time you generate, so an index only refers to the most recent run.

Nothing here calls out to anything: the faces come from the Haar cascades
already bundled for the tracker, the frames from the bundled FFmpeg's decoder,
and the type from a font already on the machine.

### The posting schedule on WoopSocial and Upload-Post

These routes serve the desktop app's Posting schedule and Settings and are
**internal** (they may change with those screens). Each answers 404 unless the
provider it needs is switched on, except `GET /publish/schedule` and
`POST /publish/retry`: posts made earlier stay readable, and a retry says what
to turn on.

`GET /publish/schedule?provider=` lists every post still in the plan, from both
providers (`provider` narrows it to `woopsocial` or `upload_post`), soonest
first. Posts sent without a time are listed by `sent_at`, when they were sent;
one waiting for room with no time comes last. A clip posted to a platform again
keeps its earlier post in the list. Posts removed on the service are left out.
With more than 200, the oldest posted ones are left out first.

```json
{"posts": [{"clip_id": 80, "platform": "youtube", "provider": "woopsocial",
            "state": "queued", "scheduled_for": "2026-12-19T14:00:00Z", "sent_at": "",
            "account_label": "mychannel", "post_url": "", "error": "",
            "error_kind": "", "retries": 0, "retry_at": "", "freed": false,
            "request_id": "post123", "title": "..."}]}
```

`state` is one of `sending`, `queued`, `processing`, `published`, `failed`,
`skipped` or `waiting_space` (a send waiting for room on
WoopSocial). `error_kind` says why a post failed: `transient`, `daily_limit`,
`space`, `needs_person` or `unknown`. `retry_at` is when the next automatic
retry is due (`""` for none). `freed` is true when the clip's copy on
WoopSocial was freed; the clip itself is still in Clips Kitty. For a post to two
accounts of a platform where one went out and one failed, `account_label` says
which: `"Posted on @one, failed on @two"`.

When WoopSocial has no room, or was busy, a clip someone publishes isn't dropped:
it stays in the schedule and goes out from there. `POST /woopsocial/batch` lists
those clips in `waiting` (`[{"clip_id", "reason", "scheduled_for"}]`), apart from
`skipped`, and `POST /woopsocial/clips/{id}/publish` answers 200 with the reason
in `waiting`. Don't send them again.

The schedule keeps one entry per clip and platform. So while a clip has a post
on a platform that is `sending`, `queued`, `processing`, `waiting_space`, or
`failed` with a `retry_at`, publishing that clip to that platform again
(`POST /woopsocial/clips/{id}/publish`, `POST /uploadpost/clips/{id}/publish`)
answers 400 with the reason, before anything is uploaded. The batch routes
leave that platform out and say why in `skipped`. Once the post has gone out,
failed for good or was removed on the service, the clip can be posted there
again.

`POST /publish/sync` with `{"provider": ""}` (or `woopsocial` / `upload_post`)
reads what the services really have and updates the rows: a post deleted there
becomes `removed` and leaves the schedule (its slot in the daily plan is free
again), a time moved there shows here (for a post to several accounts of a
platform, `scheduled_for` is when the next of them goes out), and published or
failed posts get their link or reason. It sends **only GET requests** to the
services and never changes anything there. It answers
`{"checked", "changed", "removed", "published", "failed", "time_changed", "errors", "notes", "removed_posts"}`.
`removed` counts one per platform; `removed_posts` names the clips, once per clip and
service: `[{"clip_id", "provider", "title"}]`.
Nothing is marked removed when the key could not be confirmed in the same pass,
or when the post was sent under another WoopSocial project. Posts deleted on
the site are followed however many there are, all of them included. An Upload-Post post counts as
removed only when its schedule entry answers 404 **and** its status answers
"not found". The app also runs this every 15 minutes in the background, and
every minute while the Posting schedule is open. `"retry_waiting": true` (the
Refresh button) also tries the posts waiting for room again now. `GET /woopsocial/schedule`
(WoopSocial's posts only) and `POST /woopsocial/refresh` keep working for older
callers; the refresh now also runs the sync and adds `removed` and
`time_changed` to its answer.

`GET /woopsocial/space` counts the copies Clips Kitty itself uploaded to
WoopSocial's media library, from its own records (no request to WoopSocial):
`{"copies", "bytes", "bytes_unknown", "freeable_hint", "recently_freed"}`.
WoopSocial reports no total or limit, so none is given.

`POST /woopsocial/space/free` with `{"dry_run": true}` lists the copies that
could be freed; `{"dry_run": false}` frees them. A copy qualifies only when
Clips Kitty uploaded it, WoopSocial reports its post published on every account
right now, no post still waiting, sending or failed on WoopSocial uses it, and
its clip is still in Clips Kitty with its file. **Nothing in Clips Kitty is ever
deleted**: the clip, its file, its editor project and exports all stay, and
posting it again uploads it afresh. When an upload or a post finds WoopSocial's
storage full, the app frees the oldest such copies itself, only as many as the
clip needs, and tries once more. The answer's `count` is how many copies, `clips`
how many clips they are copies of. This route is not offered to AI Chat or MCP.

`POST /publish/retry` with `{"clip_id": 80, "platforms": ["youtube"]}` sends a
failed or waiting post again, on either provider (the schedule's Try again). The
service is asked first: a post that went out after all, or that was posted again
on WoopSocial's site with the same upload, is recorded instead of being sent
twice, and only the accounts that failed are sent to. Upload-Post's own retry is
used there, with the clip it already has. A WoopSocial post that failed before its
planned time is sent again for that time while it is more than 5 minutes ahead. It answers
`{"results": [{"clip_id", "platform", "sent", "reason"}]}`, or a 400 that says so
when the post's service is switched off.
`POST /woopsocial/retry` does the same for WoopSocial's posts only.

`GET /publish/slots?provider=woopsocial&count=3&per_day=5&gap_hours=1` answers when
the next clips would go out on a daily plan, around the posts already scheduled
(`{"times": ["..."], "queued": 2}`): what the Publish window shows before its Yes.
`provider` is `woopsocial` or `upload_post`; both batch routes take `per_day` and
`gap_hours` and use the same plan.

`GET /publish/activity` lists the last 50 posting schedule events (see WebSocket
events) since the app started, oldest first.

**Choosing the account.** `POST /woopsocial/clips/{clip_id}/publish`,
`/woopsocial/batch` and `/woopsocial/batch/plan` take
`"accounts": {"youtube": "<account id or username>"}`. A platform left out (or
given `"all"`) goes to every account connected to it at that moment: the exact ids
are read before anything is sent and kept on every row, so a retry, Try again or a
send that waited for room goes to those accounts and never to one connected later.
One that isn't connected any more gets nothing, and the row says so. With
`"channel_rule": "named"` (the MCP tools) a platform left out is
refused with a 400 that lists its accounts when several are connected; `"all"` still means
every one. `"card"` is AI Chat's plan card: the plan answers `channels` instead (below), and
its button is refused the same way. Several accounts
go in a list: `{"youtube": ["one", "two"]}`. Names may start with `@`, and the
letter case of names and platforms doesn't matter; a bare name, a list of names and
`{"platform": "youtube", "username": "one"}` are read too. An account that isn't
connected, a choice that can't be understood and one that can't be checked because
WoopSocial doesn't answer are refused with a 400 before anything is uploaded: a
chosen account never becomes every account. The plan answers `accounts` (the ids it
resolved, for every platform with a connected account, also where none was named; or the
names as given with a warning when the accounts can't be read just then; the batch checks
them) and `account_labels` (the names of the accounts each platform goes to). Send those
`accounts` with the batch, so the posts go where the plan said. With `"card"`, a platform
that has a connected account but none in `accounts` (connected since the plan, or not
known then) is refused until it is ticked.

`POST /publish/retry` and `POST /woopsocial/retry` take `"accounts": {"youtube": "<id>"}`
too, for a post that doesn't say which channel it is for: one an older version made, with
several channels connected now and its first try unknown, or one whose channel isn't
connected any more. Such a post isn't sent by itself; Try again answers its result with
`"choose": [{"id", "name"}]`, the channels to pick from (never one the post already went
out on), and the pick is sent with the next call.

A job's `"then": {"action": "publish", "platforms": ["youtube"], "accounts": {...}}`
(`POST /jobs`) keeps the exact ids from the moment it is queued (the job's payload
gets them, with `"pinned": true`); a channel named that isn't connected is refused
with a 400. Queued while WoopSocial is off or can't be read, it is kept as asked, and
when the job ends a platform with several channels connected and none named isn't
posted: its posts wait in the schedule, with the reason, until a person picks the
channel in Try again.
`POST /uploadpost/clips/{clip_id}/publish` and `/uploadpost/batch` take
`"profile"`: an existing Upload-Post profile (a name that doesn't exist is
refused with a 400; it is never created). `"remember_profile": true` keeps the
choice in Settings.

## Watched channels

Clips Kitty watches a YouTube, Twitch or Kick channel. When the channel posts,
Clips Kitty queues the video exactly once, like a pasted link, and then
publishes the clips through WoopSocial, asks first, or leaves them alone,
depending on the watch's settings. This is what the Watch page in the app uses.
With [Clipto Mining](CLIPTO-MINING.md) on, a channel's videos also go to the
creator's open campaign.

Nothing happens until automation is switched on (`PATCH /automation`) and the
watch is enabled. Watching only happens while Clips Kitty is running. Anything
posted while it was closed is found on the next look, and the watch's `backlog`
choice decides what happens to it.

How each channel is read:

- **YouTube:** the channel's RSS feed. If the feed fails or comes back empty,
  the uploads playlist through yt-dlp.
- **Twitch:** past broadcasts, through yt-dlp.
- **Kick:** Kick's own channel videos endpoint. It is unofficial; if it stops
  answering, the watch's `last_error` says so.

### `GET /automation` · `PATCH /automation`

```json
{"enabled": true, "delete_sources": false, "interval_minutes": 15, "watches": 2,
 "watching": 1, "folders": 1, "folders_watching": 1,
 "presets": [{"id": "standard", "name": "Standard", "description": "...", "options": {}}]}
```

PATCH takes either field, or both:

- `enabled`: switch watching on or off.
- `delete_sources`: delete each watched video's download once its clips are
  published. The clips and the library entry stay, and videos no watch queued
  are never touched.

The interval comes from `poll_interval_minutes` in settings.yaml, and is never
less than 5 minutes.

`watches` and `watching` count channels. `folders` and `folders_watching` count
[watched folders](#watched-folders), which `enabled` does not switch: each has
its own.

### `POST /automation/watches`

```json
{"platform": "youtube", "channel": "https://www.youtube.com/@LinusTechTips",
 "publish": {"mode": "auto", "platforms": ["youtube", "tiktok"]}}
```

`"enabled": false` puts the channel on the list switched off.

`channel` accepts a channel link, an `@handle` or a bare name. `publish` is
optional and takes the same fields as the watch's `publish` below, so a
hands-off channel is one request. A YouTube channel
is resolved to its `UC...` id, so the handle and the id name the same watch.
Returns the watch plus `"created": true`, or `false` if the channel was already
watched. A channel that can't be found or read returns 400 with a message a
person can read.

The first look records everything already on the channel with status
`earlier`. Existing video watches never queue their back catalogue on addition.

For viewer-made Twitch clips, use the separate `twitch_clips` platform:

```json
{"platform":"twitch_clips","channel":"some_channel","min_views":10000,
 "lookback_days":45,"backfill":true,"max_pending":5,"options":{"gaming":true,"captions":true},
 "publish":{"mode":"auto","platforms":["youtube","tiktok"],"per_day":5}}
```

Requires any connected Twitch user account; a viewer account can read a public
channel. `min_views` is 0–10,000,000 (default 0); `lookback_days` is 1–90
(default 7). Under-target clips are never recorded and are re-read on each poll.
Clips already qualifying on first look are `earlier` unless `backfill` is true.
Backfills have `reached_at: 0`, distinguishing them from observed crossings.
That provenance persists even when the upcoming limit defers a backfill to
a later poll or an app restart; admission does not manufacture a crossing.
Counts can lag on Twitch; a crossing timestamp is when this app first observed
the clip qualifying, not an exact Twitch view event.

Clip watches default to `min_minutes: 0` and `backlog: "all"`. Jobs always use
`whole: true` and Gaming layout, without a finder, moment limits or trimming.
One candidate spans `[0, ffprobe duration]`; captions and titles remain, the
viewer title is the default post title, and no webcam uses full-frame fit.
Whole mode disables end padding and the outro. Public clip URLs use IDs like
`tw_clip_Slug`. Existing VOD, YouTube and Kick watches keep their behavior.

Busy channels default to five upcoming clips (`max_pending`, 1–100), matching
the default five posts/day. Processing, review and scheduled posts occupy a
place until delivery; excess clips remain unrecorded and are rechecked when
space opens. For deferred clips, `reached_at` is the qualifying admission poll,
not the moment the target was crossed while the queue was full.
Clips overlapping at least half the shorter accepted clip's window on the same
Twitch VOD are skipped as duplicate moments. This requires both clips' actual
`video_id` and `vod_offset`; missing metadata is never guessed. The queue and
schedule limits still apply when overlap cannot be verified.

The publishing path reuses `publish_clips(once=True)` and the shared next free
schedule slot. Clip-watch default footer is
`Clipped by {clipper} on twitch.tv/{source_channel}`. `{clipper}` expands to the
viewer who made the clip; other source placeholders remain available.

`whole` is also an additive option on job create, batch items and queued-job
patches. It cannot share a job with Longform, long clips, Sports, a finder
pipeline, Rate or Suggest edits. Understand may annotate the whole candidate.

### `GET /automation/watches` · `PATCH` / `DELETE /automation/watches/{id}`

```json
{
  "id": 1, "platform": "youtube", "channel_key": "UC0123456789abcdefABCDEF",
  "name": "Some Channel", "enabled": true,
  "preset": "standard", "options": {"max_clips": 5},
  "publish": {"mode": "auto", "platforms": ["youtube", "tiktok"], "per_day": 5,
              "gap_hours": 1, "day_start": "09:00",
              "hashtags": ["creatorname", "twitch"], "ai_hashtags": true, "footer": "",
              "overrides": {"youtube": {"privacy": "private"},
                            "tiktok": {"privacyLevel": "PUBLIC_TO_EVERYONE", "allowDuet": false}}},
  "backlog": "newest", "min_minutes": 3,
  "last_ok_poll_at": 1790190000.0, "next_poll_at": 1790190900.0, "last_error": "",
  "counts": {"baseline": 15, "queued": 2, "skipped": 1},
  "creator": {"id": 7, "name": "Some Channel", "learning": true, "videos": 2, "facts": 23}
}
```

`creator` is the creator profile the channel's videos learn into, the one the
app's Creators page shows. It is made when the channel is added, so
it is there before the first video, and every video the watch queues is
learned into it, whatever the download calls the channel. `videos` counts the
finished ones and `facts` what has been learned from them (facts and
storylines). It is `null` for a YouTube channel whose name could not be read.
Removing the watch keeps the profile and what it learned.

PATCH takes any of the following, and changes only what it is sent:

| Field | Notes |
|---|---|
| `enabled` | Whether this watch is looked at. |
| `preset` | An `id` from `GET /automation` (the same presets as integrations). |
| `options` | The same per-video options as `PATCH /jobs/{id}`, validated the same way. |
| `publish.mode` | `off`: leave the clips alone. `ask`: stop at "ready to publish" (the default). `auto`: publish as soon as the clips exist, and retry on failure (see below). |
| `publish.platforms` | Lower-case names of connected WoopSocial platforms. With none chosen, an automatic watch asks instead. The desktop shows connected profile handles in publishing settings and approval cards. `/woopsocial/connections` adds an `accounts` list containing only `id`, `platform` and `username`, alongside `connected`. |
| `publish.max_posts` | How many of each video's clips to post, best-scoring first. `0` (the default) posts every clip; the rest stay in the library. |
| `publish.spread` | `true` (the default) spaces posts on the daily budget below. `false` posts each clip the moment it is made, like the Publish dialog with "Space them out" off; pair it with a small `max_posts`. |
| `publish.per_day`, `publish.gap_hours` | A daily budget, queued around existing reservations with the requested minimum gap, including across midnight. One clip sent to several platforms uses one shared slot. WoopSocial's free plan allows about 5 YouTube posts a day. |
| `publish.day_start` | Local `"HH:MM"` for each day's first post, preserved across daylight-saving changes, or `""` to start as soon as the scheduler allows. |
| `publish.hashtags` | The creator's own, set once. They lead every caption, ahead of the AI's, so nothing trims them off. |
| `publish.ai_hashtags` | `false` leaves out the hashtags the AI chose, so only the ones above are used. |
| `publish.footer` | Optional text under each caption. Links and "clipped from" wording can get TikTok posts flagged as unoriginal content. |
| `publish.accounts` | "Post to": `{"youtube": "<WoopSocial account id>"}`, or a list of ids. Saved as the exact ids: a platform left out, or `""`, is saved as every account connected to it then (`[]` when they can't be read; the one connected account is used when it publishes, and with several the clips wait for a person to choose). A channel connected later never gets the watch's clips until it is chosen. An older watch saved without ids keeps the accounts connected the first time they are read. A chosen account that isn't connected any more gets nothing, and the item says so. |
| `publish.overrides` | Per platform, the fields WoopSocial takes: `youtube.privacy` (`public`, `unlisted`, `private`); `tiktok.privacyLevel` (`PUBLIC_TO_EVERYONE`, `FOLLOWER_OF_CREATOR`, `MUTUAL_FOLLOW_FRIENDS`, `SELF_ONLY`) and the booleans `allowComment`, `allowDuet`, `allowStitch`, `isYourBrand`, `isBrandedContent`; `instagram.postType` (`REEL`, `STORY`); `facebook.postType` (`REEL`, `VIDEO`, `STORY`); `pinterest.pinterestBoardId`. |
| `backlog` | What to do when several videos appeared while Clips Kitty wasn't watching: `newest` (default), `all`, `day` (the last 24 hours) or `none`. Videos that aren't taken are listed as `skipped`, never dropped. |
| `min_minutes` | Shorter videos (Shorts) are skipped. |
| `min_views` | Clip-watch view target, applied before deduplication on the next poll. |
| `lookback_days` | Clip-watch lookback, 1–90 days; daily windows split further at Twitch's approximate 1,000-result cap. |
| `backfill` | On clip-watch creation, queue already-qualified clips instead of listing them as earlier; changing it later does not reset deduplication. |
| `max_pending` | Clip watches: at most this many processing/review/upcoming items (default 5). Scheduled items hold their place until delivered. |

`DELETE` stops watching and forgets the watch's list. Jobs and clips it
produced stay in the library.

### Watched folders

`GET /automation/folders` · `POST /automation/folders` · `GET /automation/folders/{id}/recordings`
(experimental)

A folder that OBS, Streamlabs or another recorder saves to. A finished recording
in it is queued like a file added with `POST /videos/local`, and its clips are
published with the same settings as a channel's. See
[docs/WATCHED-FOLDERS.md](WATCHED-FOLDERS.md) for what counts as finished.

```json
{"path": "D:\\Recordings", "creator": "Some Name", "options": {"max_clips": 5},
 "publish": {"mode": "ask", "platforms": ["youtube"]}}
```

`creator`, `options`, `preset` and `publish` are optional. `export_folder` can
name the folder finished clips are saved in, which is then refused as `path`.
Returns 400 with a sentence for a folder that can't be watched, and
`"created": false` for one that is watched already. The files in the folder are
only ever read.

A folder is a watch: the answer has the fields of `GET /automation/watches`
(with `platform` `"folder"`, and the creator's name, or `""`, as `name`), plus `path`, `folder`
(its last part) and `looked_at`. `PATCH`, `DELETE` and `check` on
`/automation/watches/{id}`, and the routes under `/automation/items/{id}`, work
for it as they do for a channel; `PATCH` takes `"name": ""` to clear the
creator, and refuses `publish.discord_destination_id`. Switching it on again
lists what is there without clipping it. `GET /automation/watches`, and
`GET /automation/items` without a `watch_id`, leave folders out. `queue` and
`publish` for a recording answer 403 to a web page. A program that sends no
`Origin` header is not affected.

`GET /automation/folders/{id}/recordings?already_there=false&limit=50&offset=0`
returns `{"total": 3, "items": [...]}`, newest first. The items are those of
`GET /automation/items`, plus `file` (the file name) and `gone` (it is not in
the folder now); `url` is `""`. With `already_there=true` it lists what was
there when the folder was switched on (`status` `earlier`), which
`POST /automation/items/{id}/queue` clips.

For a recording, that route and `/publish` answer 403 to a web page of another
origin.

### `GET /automation/activity`

What the watcher is doing right now, and its last steps, newest first. The
Watched channels page shows this as its live panel.

```json
{
  "now": {"state": "busy", "text": "Making clips of \u201cStream highlights\u201d",
          "progress": {"stage": "analyze", "label": "Finding the best moments",
                       "percent": 57, "eta_seconds": 1480, "elapsed_seconds": 1930}},
  "watching": 2, "folders_watching": 1, "next_check_at": 1790195678.5,
  "events": [{"at": 1790194778.5, "text": "Queued \u201cStream highlights\u201d for clipping",
              "kind": "queued"}]
}
```

`now.state` is `off`, `watching`, `waiting` (a video is in the queue) or `busy`
(checking a channel, clipping, or sending clips). `kind` is one of `found`,
`queued`, `done`, `posted`, `waiting`, `retry`, `error` or `info`. The steps
are kept in memory, so a restart starts the list afresh; every `automation`
WebSocket event is a cue to read this again.

### `GET /automation/slots?per_day=5&gap_hours=1&day_start=09:00&count=3`

When the next posts would go out with those settings, after everything already
scheduled. It reserves nothing; the Watched channels page shows it as a preview.

```json
{"times": ["2026-09-24T13:00:00+00:00", "2026-09-24T14:00:00+00:00",
           "2026-09-24T15:00:00+00:00"], "already_scheduled": 4}
```

Returns 400 with the reason when the settings cannot work, such as 10 posts
3 hours apart, which does not fit in a day.

### `POST /automation/watches/{id}/check`

Look at the channel now instead of waiting for the next interval.

### `GET /automation/items?watch_id=`

The videos a watch has seen, newest first.

Items also return `views` (snapshot at qualification), `reached_at` (Unix seconds
of an observed crossing, otherwise 0), and `clipper` (viewer display name).

```json
{
  "id": 7, "watch_id": 1, "platform": "youtube", "video_id": "XM04mbymDsE",
  "url": "https://www.youtube.com/watch?v=XM04mbymDsE", "title": "...",
  "published_at": 1790184627.0, "detected_at": 1790185000.0,
  "status": "complete", "reason": "", "job_id": 214,
  "publish_state": "done", "publish_error": "", "clips": 6,
  "deliveries": [{"clip_id": 901, "platform": "youtube", "state": "published",
                  "post_url": "https://www.youtube.com/watch?v=...",
                  "scheduled_for": "2026-09-24T13:00:00+00:00", "error": ""}]
}
```

| `status` | Meaning |
|---|---|
| `earlier` | Already on the channel when the watch was added. |
| `waiting_for_video` | Live, premiering or still processing on the platform. Checked again every 15 minutes, for up to a week. `reason` says which. |
| `waiting_for_queue` | Ready, but the queue is full. With [Clipto Mining](CLIPTO-MINING.md), `clipto` says `looking` while a campaign is looked for and `campaign` once it has one. |
| `queued` · `processing` · `complete` · `failed` · `cancelled` | Read live from the video's job, as in `GET /integrations/streams/{session_id}`, with the same extra fields. |
| `skipped` | Set aside. `reason` says why: too short, posted while Clips Kitty wasn't watching, already clipped, members-only. |

`publish_state` is empty until the clips exist. Then it is one of:

- `off`: publishing is off for this watch.
- `ask`: waiting to be told. `publish_error` says why if an automatic publish
  could not start, for example WoopSocial not being set up.
- `publishing`
- `done`

**When a plugin the job chose didn't run.** If the job named plugins under
`rate` or `understand` and one of them couldn't run, an `auto` watch doesn't
post the clips: the item goes to `ask` with `publish_error` "Clips Kitty made
these clips without {names}, so they weren't posted automatically. Check them
and publish, or turn off Rate & understand in this channel's settings." An
`ask` watch says "Clips Kitty made these clips without {names}. Check them
before you publish." A job whose options name neither is never held this way, and neither is one
whose only skipped plugin was named under `edit`: its suggestions change no
clip.
When a rater set every moment aside, the item is `done` with "{names} rated
every moment under the minimum score ({min_score}), so there were no clips to
publish." A job's own `then` publish is held the same way, with a line in its
log. The command-line daily upload is not held.

**Which clips a publish sends.** The first publish of an item sends the
video's best `max_posts` clips by score (all of them with `0`), and the item
remembers which ones. Every later publish of that item (the button again,
Retry failed, the re-send of rejected posts) sends only clips from that first
choice, even when a forced re-run has changed the scores since. A clip
trimmed in the editor since stays part of that choice. When none of the
chosen clips is left, the item is `done` with "The clips chosen when this
video was first published aren't there any more, so there was nothing to
send." An item published before Clips Kitty remembered the choice chooses
again, once.

`deliveries` holds one row per clip and platform. Its state is `sending`,
`queued`, `processing`, `published`, `failed` or `skipped`.

**Hands-off retries.** For a watch whose `publish.mode` is `auto`, a failure
is tried again instead of waiting for a person, since nobody may be at the PC:

- **A failed download or processing run** is re-queued (the same job) after
  30 minutes and then after 3 hours. `retries` counts these, and `retry_at` is
  when the next one is due (unix seconds, 0 when none is scheduled).
- **A publish that could not start** because WoopSocial was unreachable, busy
  or rate limiting is tried every 15 minutes, 6 times, then falls back to
  `ask`. `publish_attempts` and `publish_retry_at` track this. Setup problems,
  such as no key, no platforms or an unconnected account, go to `ask` at once.
- **Posts a platform rejected** are sent again after 6 hours and after 24
  hours. `delivery_retries` counts these. Only the rejected ones go; nothing
  published or on its way is ever sent twice.

`source_freed` is 1 once the video's download was deleted (`delete_sources`), and 2 if there was none to delete.

### `POST /automation/items/{id}/queue`

Clip a video that was set aside (`earlier` or `skipped`). The person asking is
the go-ahead, so the minimum length does not apply. A video that is still live
waits as `waiting_for_video`.

### `POST /automation/items/{id}/publish`

Publish a finished video's clips with its watch's settings. This is both the
answer to `ask` and the retry for failed deliveries. Only clips not already
sent, or on their way, to a platform go out, so pressing it twice never posts
anything twice. It returns at once; the upload runs in the background.
Returns 409 until the clips exist.

### Clipto Mining: `/clipto`

For the desktop app itself: internal, may change in any release. What it does for the
person is in [Clipto Mining](CLIPTO-MINING.md). `GET /automation` says `clipto: true` while
a watched channel has it on, or posts or links are left after it was turned off.

Every route here except the callback and the two bridge ones needs the
`X-Clips-Kitty-Session` header. What the person can't do now is answered with 409 and a
sentence to show. No answer holds an amount of money, or anything of a sign-in but whether
it holds.

- `GET /clipto/status?wait=5`: `{here, browser, browsers, problem, signin: {site, api}, sites, signed_in,
  signed_out, said, window_open, checking, accounts}`. `here`: the desktop app has said what the PC has. `sites` has one
  `{id, name, state, note}` for `content_rewards` and one for `vyro`: `state` is `ok`, `ended` or empty, `note` a
  sentence to show beside it. `signed_in`: one site is enough. `signin` has Content Rewards' two halves, the
  site and the connection, and `vyro` once that was used. `said`: why the last sign-in there didn't take, as a
  sentence, else empty. `checking`: the sign-in window was closed, and the site is looked at. `accounts`: what the
  person has to link on a site before links that wait can go in, a sentence each.
  `wait` gives the desktop app up to 5 seconds to say what the PC has. `browser=msedge` answers as it would be
  with that browser, which was only picked so far.
- `PATCH /clipto/settings` `{"browser": "chrome" | "msedge"}`.
- `POST /clipto/try` `{browser?}`: starts that browser once without a window. `{problem}`, empty when it works.
- `POST /clipto/sign-in` `{site?, browser?}`: opens the sign-in window of `content_rewards` (when left out, at
  what is missing or has run out there; the connection is asked first whether it still holds) or `vyro`. Another
  `browser` than the one in use is used from the moment the person is signed in in it.
  `GET /clipto/callback` is where that window comes back.
- `GET /clipto/campaigns?q=`: open campaigns by name or link, the person's own creators first:
  `{campaigns: [{uuid, address, name, brand, platforms, pool, reason, site}], problem, more}`.
  `more` is a sentence for an empty answer: a site's campaigns aren't in it before the person is signed in there.
- `POST /clipto/campaigns/add` `{campaign, watch_id?}`: keeps a campaign for its creator's channel.
  Answers `{watch_id, name}`, or `{channel, name}` when that channel isn't watched yet; `channel` is
  `null` when the campaign's page names none. Add the channel, then ask again with its id.
- `GET /watches/{id}/clipto`: `{on, without, links, left, in, accounts, cannot, doing, happened}`. `doing` is
  `{text, at}`, with `campaign` and `address` when it waits because of one campaign's page. A line of
  `happened` is `joined`, `sends` (the link is going in), `in`, `waits` (not in yet, and why), `checks` (it was
  cut off, and the site is asked), `unsure` (nobody can say, and where to look), `approved`, `refused`, `failed`,
  `skipped`, `normal` or `ended`. `again` on one that waits for an account the person has to link: when the link is
  tried next, in Unix seconds.
- `PUT /watches/{id}/clipto` `{on?, without?, agreed?}`: `without` is `nothing` or `normal`, for a
  video without a campaign. Turning it on needs `agreed: true`, the person's one OK. It
  also switches that channel and automation on, so other channels whose `enabled` is true start too.
- `POST /watches/{id}/clipto/stop`: after it was turned off, takes the posts that are left off the schedule.
- `POST /watches/{id}/clipto/forget` `{campaign}`: takes back a campaign the person added.

The background browser
that joins campaigns runs in the desktop app's main process
(`ui/src/main/campaignBrowser.ts`), and it fetches its work from the engine the way live
edits do. The two bridge routes need the second secret it shares with the engine only, and refuse
any request with an `Origin` header.

- `POST /clipto/bridge/poll` `{installed, normal, blocked, signin_open, hold}`: which of
  Chrome and Edge this PC has, the person's normal one, which this PC's rules block, and
  whether the sign-in window is open. Answers `{job}` at once when there is one, else
  `{"job": null}` after `hold` seconds (25 at most). A job is `{job, name, browser, args, limit_s}`;
  `name` is `try`, `sign_in`, `check_sign_in`, `read`, `join`, `submit_page` or, on Vyro, `links` (the
  person's own posts in a campaign). `args.site` is `vyro` for a job there. A campaign
  is named by its id, never by an address.
- `POST /clipto/bridge/done` `{job, ok, result?, error?}`: how it ended. `error` is
  `signed_out`, `robot_check`, `changed`, `gone`, `ended`, `apply`, `invite`, `region`, `offline`,
  `timeout`, `no_browser`, `blocked`, `signin_open`, `crashed` or `not_allowed`. Answers
  `{taken}`: false when the engine stopped waiting.

The desktop app asks only while `GET /automation` says `clipto: true` or its switch-on box
is open.

### `POST /automation/items/{id}/skip`

Set aside a video that hasn't been queued yet, or decline an `ask`.

## Plugins

**Experimental.** Community pipelines: plugins that find a video's moments,
say what happens in them and rate them, or suggest edits for the clips, while
Clips Kitty does the rest.
Installing one never runs anything from it; a job runs it when its options
say `pipeline: {"id": "publisher/name"}`, or name it under `understand`,
`rate` or `edit` ([`POST /jobs`](#post-jobs)). Each plugin's `details.steps` says which
of these it can be chosen for (`Finds moments`, `Understands moments`,
`Understands what it finds`, `Rates moments`, `Suggests edits`), and
`details.time_limit` how long a run that rates, understands or suggests edits
may take. Developer guide:
[Getting started](developers/getting-started.md) and [Steps](developers/steps.md).

Routes that fetch, install, change or remove plugins need the
`X-Clips-Kitty-Session` header. The desktop app sends it; a script reads it from
`<data folder>/plugins/session.secret`. It keeps web pages and stray calls out;
it is not a password against software already running as you.

```bash
# Installed app: %LOCALAPPDATA%\Clips Studio\data. A checkout: data/ in the repository.
SECRET=$(cat data/plugins/session.secret)
curl -X POST localhost:8765/plugins/plan -H "X-Clips-Kitty-Session: $SECRET" \
  -H 'Content-Type: application/json' \
  -d '{"source": {"kind": "git", "url": "https://github.com/example-dev/example-plugin",
                  "commit": "<40-character commit hash>"}}'
# → {"plan_id": "...", "ok": true, "plugin": {...}, "details": {"permissions": [...],
#    "data_warnings": ["⚠ Sends ..."], ...}, "errors": [], "warnings": [], "technical": [],
#    "update": null, "text": "Install ...?\n..."}
curl -X POST localhost:8765/plugins/install -H "X-Clips-Kitty-Session: $SECRET" \
  -H 'Content-Type: application/json' -d '{"plan_id": "..."}'
```

A plan's `text` is the install screen as plain text, without the buttons (the
SDK's `install` command shows it). Its `warnings` are in plain words for the
person installing; `technical` holds the precise lines behind them (the
manifest's own warnings, files that couldn't be fetched); a model file that can
run code when it is opened adds a plain line to `warnings` as well. A download
or Git that fails answers with a fixed sentence for its cause (no connection,
files no longer at the address, a full disk, a damaged download, or anything
else); what went wrong is in the engine's log.

`GET /plugins` lists what is installed (no header needed);
`POST /plugins/{publisher}/{name}/enable`, `/disable`, `/rollback`, `/pin`,
`/unpin`, `DELETE /plugins/{publisher}/{name}` and
`PUT /plugins/{publisher}/{name}/secrets` change one plugin. A source is
`{"kind": "folder", "path": ...}`, `{"kind": "git", "url": ..., "commit": ...}`
(with `"path"` for a plugin in a subfolder), or a registry listing,
`{"kind": "index", "id": "publisher/name", "version": "1.2.0"}`.

`GET /marketplace` lists and searches the installable listings in the indexes
the app knows (`?q=`, `category`, `tag`, `kind`, `section`), each listing with
the same details a plan shows and whether it is installed; it reads only cached
copies. `section` also matches the sections inside it, so `section=gaming`
includes `gaming/generic`. Each listing carries its `section`, its labels
(`badges`: `official` or `community`, plus `compatible` and `featured` when they
apply), its numbers (`metrics`, each from its own source) and, on each of its
`versions`, the `compatibility` record when there is one; the answer's
`sections` lists the sections of each installable kind. Each listing's
`problems_here` says what the engine can tell would stop it running on this PC
(`{"need": "app" | "python", "text": ...}`: a Clips Kitty version outside its
range, no Python for a plugin that runs with one), and each of its `versions`
has its own `problem_here`. `GET /plugins` gives installed plugins the same
`problems_here`.
The answer's `indexes` names each list with its `kind`: `bundled` (the copy
that came with the app), `online` (Clips Kitty's online list, the catalog's
index on the project's main branch) or `other` (an address in
`plugins.registry_urls`); `online` says whether the Marketplace checks that
list by itself, when its copy was fetched (`fetched_at`), whether that copy is
in use (`in_use`: one older than the bundled list is set aside) and how the
last try went (`tried_at`, `error`). What the online list adds is never counted
and shows as Community, or as Official when it is in one of the project's own
repositories (DECISIONS D29, D37).
`POST /marketplace/refresh` (session header) fetches Clips Kitty's online list
and the indexes in `plugins.registry_urls` again and answers
`{"checked": true, "indexes": [{"url", "ok", "error"}]}`; with
`{"automatic": true}`, as the Marketplace sends when it opens (and the app at start, when a pipeline is installed), it fetches only
the online list, and only when the automatic checks are on (`PUT
/marketplace/online`), its copy is a day old and no check was tried in the last
hour, or the last day after a list that wasn't there or couldn't be read
(`{"checked": false, "indexes": []}` otherwise); one check runs at a time. `error` is one
of a few fixed sentences (no connection, nothing at the address, the website's
error, too large, not a list Clips Kitty can read, not https://, couldn't be
saved); the details of what went wrong go to the engine's log.
`GET /marketplace/online` (no header) answers like `online` above, and
`PUT /marketplace/online` `{"enabled": false}` (session header) switches the
automatic checks off for this Windows account (or on again). See
[Marketplace publishing](developers/marketplace-publishing.md).

`GET /marketplace/catalog` (`?q=`, `kind`, `section`; no header) lists the rest
of Awesome Clips Kitty: its apps, models, workflows, integrations and tools.
They are not installed from here; each entry has an `id` (`apps/<name>`, the
folder and file it comes from), its `source` (GitHub,
Hugging Face or a home page, and the project's own website, `homepage`, and
download page, `download`, when the list has them), `setup` when given
(`installer`, or `technical` for one that needs the command line or Python),
its `relationship` to Clips Kitty (`built-with`
or `related`), its `license`, its labels and its numbers. `kind` is one of
`app`, `model`, `workflow`, `integration` or `tool` (anything else is a 400).
The answer also carries the `sections`, `kinds`, `relationships`, what each
label means (`badges`) and `metrics_at`, the date the numbers were read.

`GET /marketplace/counting` (no header) says whether installs from the
Marketplace are counted:
`{"enabled": true, "locked_off": false, "active": false, "text": "..."}`.
`locked_off` is true when settings say `plugins.count_installs: false`;
`active` is false while the bundled index has no install counter address (no
other index can count installs), which is the case today, so nothing is counted. `PUT /marketplace/counting`
`{"enabled": false}` switches counting off for this Windows account (or on again), needs the
session header, and answers the same way. `POST /plugins/install` answers with
`counted`: whether that install was counted, which only a first install from a
listing can be. What a count sends: [Security](developers/security.md#what-clips-kitty-sends-when-you-install).

`GET /plugin-models` lists every model the installed plugins name, once, with
where it is, its licence and size, and which plugins use it (no header).
`POST /plugin-models/plan` `{"plugin": "publisher/name", "model": "<name>"}` says what
downloading one would fetch, from Hugging Face's metadata, and
`POST /plugin-models/download` (add `"allow_pickle": true` to accept a
pickle-format file) downloads it into the shared model folder; both need
the session header. See [Model references](developers/model-references.md).

## Connected Accounts

Twitch connections belong to the main desktop engine and are reusable by other
integrations. The experimental `/connected-accounts` routes provide provider
configuration, public desktop device authorization, sanitized account status,
testing, disconnection, own-channel watch creation, and bounded Twitch operations.
Every route, including metadata reads, requires `X-Clips-Kitty-Session`.

No endpoint returns OAuth tokens. The public Twitch client ID is configured in
Settings; no embedded client secret or Clips Kitty cloud account is required.
Only named stream/VOD, live clip, timestamp link, chat, and host-owned EventSub
actions are accepted. Their OAuth scopes and connected broadcaster identity are
checked by the trusted host. A watched channel is not an authorization grant.

See [Connected Accounts](CONNECTED_ACCOUNTS.md) for setup, scopes, request examples,
storage, lifecycle, and live acceptance checks, and the generated
[route reference](developers/api-reference.md#connected-accounts) for the full list.
Plugins use the [supported SDK](developers/connected-accounts-sdk.md), whose
per-run capabilities bind the installed permissions, account, channel, and source
VOD. Native plugins still run as the OS user; these API controls are not an OS
sandbox. WoopSocial retains its existing independent authorization workflow.

The `/stream-workflows/{account_id}` routes add explicit viewer-nomination
collection, verified stream/VOD/source timing, and catch-up digest preparation,
approval, and JSON export. They use the same desktop session guard. Digest
delivery stays unsent until an application transport is configured; these
routes do not implement Discord authentication or bot posting. See
[Stream workflows](STREAM_WORKFLOWS.md) for request shapes and retention rules.

## MCP: let an AI agent drive it

Clips Kitty ships an **MCP server**, so Claude, Cursor or any MCP client can use the
endpoints above in plain language: queue a stream, follow the job, read the clips it
chose, export one. It is a translation layer over this same API, talking to the running
engine on `127.0.0.1:8765`, and it needs no API key of any kind, because the model that
picks the clips is the one on this machine, or a cloud model the user chose in Settings →
AI on their own key, which the MCP client never sees.

```bash
claude mcp add clips-kitty -- python main.py mcp
```

Gemini CLI has an extension for it. It finds the app by itself when the setup program installed it
(version 2.0 or newer), and says what to do when Clips Kitty isn't there:

```bash
gemini extensions install https://github.com/ColinGPT9/clips-studio
```

Then open Clips Kitty, restart Gemini CLI, and start it in a folder you told it to trust: in other
folders it doesn't connect extensions like this one. Windows doesn't let other programs start the
Microsoft Store version, so that one can't be used from Gemini CLI yet.

If Clips Kitty is in a folder of your own, set `CLIPS_KITTY_FOLDER` to the folder with
`Clips Kitty.exe` in it. The extension is `gemini-extension.json` and `integrations/gemini/`, and it
brings both skills in `skills/`: one for using the app, one for making a plugin for any game.

Installed builds ship the engine as `api.exe` in the app's `resources\backend` folder, so
the command there is `api.exe mcp`. `CLIPS_STUDIO_API` overrides the address if the engine
is on another port.

Twenty-eight tools. Processing: `queue_video`, `queue_local_file`, `start_queue`,
`job_status`, `queue_status`, `list_videos`, `list_clips`, `clip_captions`,
`set_clip_text`, `export_clip`, `engine_status`. Scheduling through WoopSocial: `woopsocial_status`,
`schedule_clips_plan`, `schedule_clips_execute`. Several platforms through Upload-Post:
`uploadpost_status`, `uploadpost_publish`, `uploadpost_result`. YouTube: `youtube_status`,
`publish_plan`, `publish_plan_execute`, `publish_status`. Where a clip went, any provider:
`clip_posts`. Animations with HyperFrames: `hyperframes_catalog`, `hyperframes_guide`,
`add_animation`, `change_animation`, `remove_animations`. Voice-overs: `make_voiceover`.

`make_voiceover` (`script`, and `clip_id` or `project_id`; optional `voice`, `language`,
`start`, `captions`, `speed`, `line`) speaks a script with the person's chosen voice (Settings >
Voice: the built-in voice, their own Voicebox or VoiceStudio, or ElevenLabs or OpenRouter on
their own key)
and puts it on the clip's editor project as its own voice track, one piece per script line, with
captions timed to the words. Its answer names the voice that spoke and lists each line with its
id; `line` with new words in `script` speaks just that line again (the later lines of the same
voice-over move by the change in length, nothing else moves). It never switches voice on its own:
a closed voice app, a missing or refused ElevenLabs or OpenRouter key, an empty account or an open
window in the editor comes back as a plain sentence and nothing is added. A clip with no editor
project is refused (open it on the Editor page once first). A redo with no `language` keeps the
line's own. ElevenLabs is used through this tool only when it is the voice chosen in Settings >
Voice, at most 5,000 characters a call and 20,000 characters an hour across every app's calls
(the characters are held before speaking, so calls made at the same time can't pass it; the count
is kept while the engine runs and starts again when it restarts), and the answer says how many
characters were sent to the person's ElevenLabs account. With no voice picked, ElevenLabs speaks
with one of its own ready-made voices, never one of the person's cloned voices. Voicebox has no
speed setting, so with it the answer's `speed` is 1 and a note says so. OpenRouter has the same
limits with a count of its own, for its free voices too, and only the voice maker chosen in
Settings can be used: a voice of another one is refused, as it can cost many times more. A request
to OpenRouter that failed after it was sent counts too, since it may have been billed. Its voice
ids are `openrouter:<model>|<voice>`. Its answer says about how many cents were used (characters when
the price is not known), or, for a free voice, how many of the day's free requests, and that the voice
is not for videos that earn money. Lines spoken before a
failure are kept for an hour, so asking again with the same words and voice uses them instead of
speaking (and paying for) them again. Caption timing: with the built-in voice and ElevenLabs each
word starts within one frame of the spoken word; Voicebox and VoiceStudio give no word times, so
the engine times them itself (in tests about 87% within one frame, the rest at most about 0.14 s
off). OpenRouter's ElevenLabs, Grok and HeyGen voices report word times; its other voices are timed
by the engine. It calls
`POST /clips/{id}/voiceover` (or `POST /editor/{project_id}/voiceover` and
`.../voiceover/{line}/redo`); these routes are internal, refuse a request from a web page, and
change with the app. A call to them without the desktop app's session header is held to the same
limits as the tool, whatever its `agent` says. These limits keep out apps that call the engine
like any other program; a program that reads the desktop app's session secret (its file in the
data folder is readable by plugins and local scripts) is treated as the app itself and is not
limited.

ElevenLabs on the older open routes: `GET /voices/preview` makes an ElevenLabs sample only for a
request with the desktop app's session header and the app's own Origin (any other gets 403 and
nothing is sent to ElevenLabs), and `POST /translate` with `dub` refuses (403, nothing queued) a
dub that ElevenLabs would speak unless it has the same. A dub's job log says how many characters
each language sent to ElevenLabs. OpenRouter's voices, the free ones included, follow the same two
rules.

The app's own AI Chat box uses the same tools with one difference for files on the PC: there
`queue_local_file` is offered only while the person has attached a video to the message
(the paperclip, or a drop on the panel), without a `path` argument, and the engine sets the
attached file's path itself; without an attachment the box refuses it and says to attach the
file. A box-only `open_attached_video` (`shape`) opens the attached video in Clips Kitty
Editor through the window. Outside MCP clients see neither change: `queue_local_file` keeps
its `path`. The window sends the attachment as `attachment: {path, force}` on
`POST /agent/chat` (and `attached_video`, a video id, for "these clips" later in the chat);
`POST /agent/attachment` (internal) checks a file with Add videos' limits when it is
attached. The reply's `attachment` says what happened (`queued` with `job_id` and
`video_id`, `already` with `clips`, `inqueue` with `job_id` when the same file's run is still
queued or running and nothing new was queued, `edit` with `shape`, `refused` with `reason`, or
`unused`). With a video attached, an empty message is queued by code with no model call and
no focus. Any other message goes to the model, which is always offered both of the attached
video's tools and reads the words as it reads them for a link: write a clear instruction
("clip this video about the car chases", "open it in the editor"); a vague one ("send")
may get a question back. Posting always needs the person's click on the plan card. If the
model fails after the video was queued, the reply still carries the `attachment` (status
200, the failure as `reply`), so the window can follow and stop the run.

AI Chat never reads the channel out of the person's words. Where several channels of a
platform are connected, the `plan` of `schedule_clips_plan` carries `channels`:
`{"youtube": [{"id", "name", "ticked"}]}`, the tick boxes of the plan card. Ticked are the
ones the model's call named (`"all"` ticks every one). Nothing is ticked when it named none,
or one that isn't connected, and the button waits until the person ticks one. The button
sends exactly the ticked accounts. `accounts_read` is false when WoopSocial's accounts could
not be read: they are checked when the button is pressed. For such a plan the reply is the
app's own line, with `plan_line: {"before"}` (what else the reply did) so the window can say
it in its language. A platform with one connected channel has nothing to tick.

On the Editor page, with a project open there, the box also offers three of the editor's own tools
(`clip_update` for the volume and the mute, `clip_speed`, `title_add`), read live from the editor's MCP server
(`kitty_editor/chat_tools.py`), and `cut_out` (`from` and `to`, in seconds of the video as it was when the
person asked): the engine makes that cut with the editor's `clips_split` and `clips_remove`, whole or not at all.
While the video has a title there are two more (`kitty_editor/chat_titles.py`): `title_change` (`title`, and any of `words`,
`color`, `size`, `place`, `start`, `seconds`) and `title_remove` (`title`), each one undo step made with the editor's `edit_apply`
or `clips_remove`. With several titles and none named in the message, the reply asks which one and nothing changes.
Before a tool for titles or animations runs, the model is asked once what the message is about, so an animation never goes for a title.
Before the first cut the model is asked once which part the message names, and a cut on the wrong side of it is not made. "Undo that" is done by the app with that
server's `edit_undo`: one or two short questions to the model first sort what the message asks for. They are not in Clips Kitty's own MCP
server: outside agents use the editor's server through Settings, Connect AI apps. The engine fills
in the project's `path`; the model never sees it. A reply that edited the project has
`edit_line: {"steps"}`: how many times Ctrl+Z in the editor takes it back. Once one of these tools ran,
the app writes the reply from the project before and after it, never the model: `said` has its lines
(`{"text", "values"}`, `{name}` in the text stands for a value) so the window can say them in its
language, and `reply` the same in English. In the reply's `steps`
these tools' `result` is a plain sentence, not their data. An edit the editor did not answer in
time is never reported as refused: the project is read again, and when that does not settle it the
reply says to look at the project.

With a `schedule_clips_plan` plan the reply also has `plan_note`, the card in the tool's own
terms without its channel. Sent back as `plan` on that reply's history entry, it lets the next
message change the plan and keep the rest.

### Animations (HyperFrames)

Clips Kitty uses [HyperFrames](https://github.com/heygen-com/hyperframes) (HeyGen,
Apache-2.0) as published: their npm package, their composition format, their catalog
blocks and their own `lint`, `check` and `render`. `python scripts/fetch_hyperframes.py`
installs the pinned package and their pinned headless Chrome into `vendor/hyperframes/`;
it needs Node 22.19 or newer (`scripts/fetch_node.py` puts one in `vendor/node/`, which a
checkout uses before the Node on PATH). That is the checkout's setup. An installed copy carries all of
it: Node.js in `resources/node` and HyperFrames with its Chrome in `resources/hyperframes`
(`scripts/fetch_node.py` and `scripts/fetch_hyperframes.py --stage` at build time), with
its cache per user in `%LOCALAPPDATA%\Clips Studio\hyperframes-cache`.
`GET /animations/status` says whether it is set up.

`add_animation` takes exactly one of: a ready-made `effect` with its `variables`
(`hyperframes_catalog` lists both; `block` is the older name for it), a whole composition as
`html` (`hyperframes_guide` says how, from their docs), or a `request` in plain words.
Ready-made effects are Clips Kitty's own templates (`lens-rain`, `rain`, in
`video/hf_templates/`) and HyperFrames' catalog blocks; their components are listed but are
snippets, not layers. The variables are checked against the effect's own types (an enum by
value or label, a colour as a code or a plain word, a number clamped). A `request` is written
only by a cloud model (OpenRouter or a direct provider on the user's own key, through the
app's providers, so OpenRouter requests carry the attribution headers), then checked,
rendered, measured and reviewed over the clip's frames, at most 2 revisions. With a model on
this PC the engine writes nothing and answers `{"suggest": [up to 3 effects]}` instead.
Leave `duration` out: an effect that covers the frame (`[whole clip]` in the listing) and a
request last the whole clip (at most 120 s; `capped` says when it was cut), a card keeps its
own length; `until_end` runs it to the clip's end. Every finished MOV passes a measured
visibility check or is refused in a plain sentence (invisible, too faint, still), and a
record (`anim-<id>.json`: effect, variables, length, fit, blend, the check's numbers) and the
composition (`anim-<id>.html`) are kept next to it (`GET /animations/record?file=`).
On 9:16 a 16:9 effect that fills the frame covers it (sides cropped); a 16:9 card is fitted by
what it shows into the platforms' safe band. A light leak keeps its `blend` (screen), as the
layer's own blend in the editor and in the burn. The engine makes a transparent ProRes 4444 MOV
at the clip's size and frame rate
(`POST /clips/{id}/animations`). Where it goes then:

- **The clip's Clips Kitty Editor project, as a layer of its own**, when the request names
  the project open on the Editor page (`project_id`; the "AI Chat" box fills it in
  from the page it is on) or the clip's file is an export of an editor project that still
  exists. The animation is one clip on a lane of its own, on top of the captions and the
  logo, named "Animation: ...", that can be moved, trimmed, resized, faded and deleted like
  any other layer. Nothing re-renders: the reply has `editor: true`, `project_id` and
  `applied`: `"applied"`; `"held"` when the editor's window has the project open (it then
  closes and opens again with it); or `"later"` when no editor is installed (it goes in when
  the project next opens). The layer shows in the editor's preview at once; the clip's video
  file gets it at the next export from the editor. That export writes the layers back to
  `render_opts.overlays`, each with `in` (seconds of the file skipped), `speed` and `editor`
  (its size, place, opacity and fades as left in the editor).
- **Otherwise the clip itself:** the tool re-renders the clip through
  `POST /clips/{id}/render` with `render_opts.overlays` (the reply's `overlays`). Each
  overlay is laid on after the image watermark from its `start`, alpha kept; an entry with
  `in` or `speed` is trimmed to what the editor showed. The source video is never touched,
  and the clip gets a new id.

`remove_animations` calls `DELETE /clips/{id}/animations` (optional `?project_id=` and
`?which=`: `all`, the default, `last` or a layer's name): with an editor project, those
animation layers and their lanes are deleted there (`editor: true`, `count`, `names`, and the
`layers` left); without one (`editor: false`), the tool re-renders the clip with no overlays.
`change_animation` calls `PATCH /clips/{id}/animations` (`which`, `start`, `duration`,
`until_end`, `variables`): a length that fits in the layer's file is a retime; a longer one or
new settings make it again from its record and replace it on the same lane. Both go through
the same queue as an add, so a project the editor's window holds is changed when it lets go.
`add_animation` with `replace_last` makes a new one and puts it in the last one's place.
`GET /clips/{id}/animations` lists what a clip has, plus `editor` (`project_id`, `mode`,
`layers`, `length`) when the clip has such a project. A clip without overlays renders exactly as
before. A clip whose file is an editor export whose project was deleted is refused before
anything is made (409, `reason: "project_deleted"`): `add_animation` says to open the clip
in the Editor first, then ask again. Its re-render is refused as before (409,
`reason: "project_export"`, since that would undo the editor's changes), in one plain
sentence.

`GET /animations/catalog?query=&kind=&page=&per_page=` pages the catalog with previews and
typed variables, and `GET /animations/effect?name=` gives one effect. `GET
/animations/progress?run=` reads how far AI Chat's make is (stage, frames, the seconds left).

For the editor's Library > Animations page ("Animations by hand", no AI):
`GET /animations/catalog?all=1` lists every template and block (no components), unsearched and
unpaged, each with its page `group` ("Clips Kitty", "Over the video", "Text and cards", "Other
blocks", "Can't be added"), `addable`/`reason`, `has_preview` and `poster`, plus `groups` and the
HyperFrames `version`. `GET /animations/preview?name=` gives one effect's preview as pictures in
the data folder (`{name, poster, frames}`, 12 frames 360 px wide, or `{name, error}`): only the
poster and MP4 the catalog itself names are fetched (https on `static.heygen.ai`, at most 25 MB,
once), and the in-app templates' come with the app. A make may say `source: "page"` or `"chat"`;
the layer's record (`GET /animations/record`) then has `by`, with `hyperframes` (the version that
made it) and, for a template, `template_rev`. While the editor shows the project, an add, a change
and a delete each go in as one undo step there (the live edits below); otherwise as before.

`POST /editor/projects/{id}/animations/apply` (internal, the desktop app's) puts the
animations queued for a project in after the editor's window let go of it.

**Live edits on the project the editor shows** (internal, the desktop app's own, step KL).
While Clips Kitty Editor shows a project, a change goes into it as one undo step there,
with no close and reopen:

- `GET /editor/live/{id}`: `{live, reason}`; `reason` is `"off"`, `"not_polling"`,
  `"no_live_editor"` or `"not_shown"` when a change would not go in live.
- `POST /editor/live/{id}/read` (`?document=1` for the document with unsaved edits):
  `{rev, playhead, selection, ui_micros, document?}`.
- `POST /editor/live/{id}/apply` `{commands, rev?}`: Concat commands from an allow-list
  (clips, titles, styles, speed, transforms, keys, tracks, fonts, media inside the
  project's folder) as one undo step: `{rev_before, rev_after, created_id}`.
- `POST /editor/projects/{id}/layout/apply_live`: the Layout picker's change, made with
  `.../layout`, put in live. The old layout's video stays until the project closes in the
  editor, so its undo still plays. Refused for a reason other than `not_live`, the layout
  made is dropped: the person was told to try again, so it never goes in at the next open.
- `DELETE /editor/projects/{id}/layout`: drop the layout made with `.../layout` (the app
  says it could not go in, for example while the editor exports).

A refusal is a 409 whose `detail` has `reason` and a plain `message`: `not_live` (use the
close-and-reopen route instead), `export`, `sheet` (a window open in the editor), `drag`,
`conflict` (with the editor's `rev`: another edit came first), `not_allowed`, `path`,
`busy`, `timeout` or `failed`. Nothing changed then. The engine never holds the editor's
token: the desktop app's main process carries each change to the editor
(`/editor/live/bridge/*`, guarded by a second secret it shares with the engine only).

#### Keeping HyperFrames up to date

Clips Kitty pins one HyperFrames version (`VERSION` in `video/hyperframes.py`) and the
sha512 integrity npm published for it (`INTEGRITY` in `scripts/fetch_hyperframes.py`).
`.github/workflows/hyperframes-update.yml` watches for a newer one, the way the Clips Kitty
Editor's weekly check watches Concat. It runs on Mondays at 06:41 UTC, by hand, and on a
pull request that changes it. It has a read-only token and no secrets, and it pushes and
opens nothing.

- It asks the npm registry for HyperFrames' newest version (`--check`).
- On every run it installs the pinned version in a temp folder and renders one live catalog
  block with it. Their catalog comes from their main branch, so it can change under a
  pinned version; if that render breaks, the run is red and says so.
- When a newer version is out, it installs that one in a temp folder too and makes the same
  animation through the app's own code: a catalog block with words in its variables, their
  lint and check, a MOV with alpha from `make()`, and a look that the alpha isn't empty.
  Then the run ends red, so GitHub sends its failed-run notice. Its summary names the new
  version, shows each step's result and lists the update steps.

The update itself is made on a PC:

1. `python scripts/update_hyperframes.py --apply X` writes the new version and its
   registry integrity into the two pins. It installs nothing.
2. `python scripts/fetch_hyperframes.py --force` installs it into `vendor/hyperframes/`.
3. `python -m pytest tests/test_hyperframes.py tests/test_update_hyperframes.py`, then add
   one animation to a clip in the app.
4. For the installer and the Store package: if their pinned Chrome changed, set
   `CHROME_VERSION` in `scripts/fetch_hyperframes.py`; run
   `python scripts/fetch_hyperframes.py --print-pin` and paste its `TREE_SHA256` and
   `TREE_FILES` lines there; and change the HyperFrames and Chrome versions in `NOTICE`.
5. Open a pull request with the changed files.

`python scripts/update_hyperframes.py --check` and `--try X` do on a PC what the workflow
does. `--try` uses its own temp folder and never touches `vendor/hyperframes/`. Nothing
from a downloaded package runs before its integrity matches.

Queueing only adds to the queue, which stays stopped until someone starts it, so
`start_queue` is the Queue page's Start queue button (`POST /queue/resume`).
`set_clip_text` changes one clip's title, description or hashtags through
`PATCH /clips/{id}`, the call the clip editor's text boxes make; only the fields passed
change, and it never posts anything.
`clip_posts` is read-only (`GET /clips/{id}/posts`, or every clip of a video): one line
per post, LIVE with its link, scheduled, failed with the reason, or published with the
link not known yet, which is normal for a few minutes after a post goes out.

The publishing tools are deliberately two steps. `publish_plan` returns a
proposal and says in its own output that nothing has been uploaded; an agent is
told to get a clear yes before calling `publish_plan_execute`. Uploads cannot be
taken back and each one spends the user's daily quota.

stdio only, newline-delimited JSON-RPC, protocol version `2025-06-18` (an older version
from the client is accepted and echoed back). **No dependency was added for it**: the
transport is standard library in `server/mcp.py`, because requirements.txt is pinned per
line and an SDK would also mean a new hidden import and a re-frozen backend.

The tools carry the traps in their own output, since an agent reads nothing else: a
`job_id` of `null` means "not queued" rather than "failed", an unknown video id returns an
empty clip list rather than a 404, and a paused queue looks exactly like a stalled app.

An agent skill for clients that support them is in [`skills/clips-kitty/`](../skills/clips-kitty/). The one that makes a plugin for a game is [`skills/clips-kitty-game-plugin/`](../skills/clips-kitty-game-plugin/) ([guide](developers/build-with-an-assistant.md)).

### Connect AI apps (Settings → AI)

The app's **Connect AI apps** card shows these setup lines, already filled with the real
paths on that PC: `claude mcp add` lines for Claude Code, the `mcpServers` JSON for Claude
Desktop, `[mcp_servers.*]` tables for Codex's `config.toml`, and plain command lines for any
other stdio MCP client. Two servers:

- `clips-kitty`: this MCP server (`api.exe mcp` in an install, `python main.py mcp` in a
  checkout, with `CLIPS_STUDIO_API` added when the engine is not on 8765). It works whenever
  the app runs, as above.
- `clips-kitty-editor`: Clips Kitty Editor's own MCP (Concat's), started as
  `clips-kitty-editor.exe --mcp window`. It edits **only the project open on the Editor
  page**, and only while the card's switch **Let AI apps edit the open project** is on (off by
  default). With it off the editor writes no `automation.json` and `--mcp window` exits with
  "Clips Kitty Editor is not serving AI apps", which names the switch. While it is on, the editor serves its API on
  loopback only, with its own token, at most two apps at once, and refuses creating or opening
  other projects, exporting, changing the frame size, and files outside the project's folder and
  the clips folder. Its edits land in the open editor itself (no second copy of the project),
  refused while an export runs, a dialog is open or something is being dragged. Every
  change shows a notice beside the project's name in the editor and is one undo step. A
  title added with no lane goes on a lane above the picture. Turning the switch off or closing
  the app removes the listing.

The app never installs, signs in to or bundles another AI app. Web ChatGPT and claude.ai
can't reach an app on the PC.

The card reads and sets the switch with `GET /editor/ai-apps` and `PUT /editor/ai-apps`
(`{"on": true}`), session-guarded and internal: `{on, serving, reason, lines}`, where
`reason` is `serving`, `no_project`, `old_editor`, `taken`, `failed` or `off`.

## WebSocket events

```
ws://127.0.0.1:8765/ws
```

Connect and listen. The server never expects a message from you. Seven event
types:

```json
{"type": "queue"}
{"type": "job", "job_id": 149, "job_type": "process", "status": "running", "title": "Friday stream", "remaining": 2}
{"type": "progress", "job_id": 149, "stage": "transcribe", "video_id": "aB3dEfGhIjK"}
{"type": "model_pull", "tag": "gemma3:12b", "status": "done"}
{"type": "publish", "publish_job": 4, "clip_id": 812, "stage": "publish", "phase": "upload", "fraction": 0.42, "message": "Uploading to YouTube"}
{"type": "automation"}
{"type": "clip_replaced", "old": 812, "new": 845, "video_id": "aB3dEfGhIjK"}
```

Three more come from the posting schedule (WoopSocial and Upload-Post):

```json
{"type": "publish_sync", "provider": "woopsocial", "removed": 1, "time_changed": 0, "published": 2, "failed": 0}
{"type": "publish_space", "reason": "auto", "message": "Freed space on WoopSocial: ...", "freed": [{"clip_id": 80, "title": "...", "bytes": 41000000}]}
{"type": "publish_retry", "clip_id": 80, "title": "...", "platform": "youtube", "attempt": 1, "of": 3, "sent": true}
```

Each also carries `at` (unix seconds) and `event_id`, and the last 50 can be read
back from `GET /publish/activity`.

`publish_sync` comes only when a sync changed something. `publish_space` lists
the clips whose WoopSocial copies were freed (`reason` is `auto` or `button`);
the clips themselves are still in Clips Kitty.

- **`queue`** carries no data. It means "something changed, re-fetch
  `GET /queue`". You will see it often; it is the cheapest way for the server
  to stay honest without duplicating the queue in the event stream.
- **`job`** fires on status transitions. `error` is present when it failed.
- **`progress`** is the pipeline talking. `stage` moves through `download`,
  `downloaded`, `converting source to H.264`, `transcribe`, `analyze`,
  `looking`, `ranking`, `render`, `done`. A YouTube download (or the look at the
  video before it) that got no data for 90 seconds is tried once more over IPv4,
  once; if that try gets no data for 90 seconds either, the job fails with
  "The download stopped twice. Check your internet connection, then press
  Retry." A `download_retry` event with no
  `fraction` says so, and that download's progress comes on as `download_retry`
  events from then on (the label reads "Download stalled, trying again over
  IPv4"). `looking` events, one per clip the
  local vision model is shown (`current` and `total`), only come from gaming
  and sport jobs. Render events carry `clip` and `total`. A job
  with `understand` or `rate` also has `understand` events (a plugin saying
  what happens in the moments) and `ranking` events from each plugin that
  rates them; both carry `plugin`, the plugin's name, and the job's progress
  label reads "Understanding moments with {plugin}" or "Rating moments with
  {plugin}". A job with `edit` also has `edit` events, from each plugin
  suggesting edits for the clips, after `ranking` and before `render`; they
  carry `plugin` too, and the label reads "Suggesting edits with {plugin}".
  **`job_id` is `null` for prefetch downloads**, which belong to a future job,
  not the running one: never attribute them to the current job.
- **`model_pull`** is download progress for `POST /models/pull`.
- **`automation`** carries no data, like `queue`: a watch found something or
  moved a video along. Re-fetch `GET /automation/items`.
- **`clip_replaced`** is a clip rendered again with new edits or times. It is
  back under a new id (`new`; `old` is gone), with its title, translations and
  uploads moved over to it. Anything holding the old id should follow it.
- **`publish`** is a YouTube upload. `phase` moves through `prepare`, `upload`,
  `metadata`, then one of `done` / `failed` / `cancelled`. The terminal one
  also sets `terminal` to the same value, and `done` carries `youtube_id`,
  `url`, and any `warnings`. A later `checked` event may arrive about a minute
  after `done` if YouTube rejected the video or locked it to private.
  **It is deliberately not a `job` event**: publish jobs live in their own
  table and have nothing to do with the video pipeline's progress, so a client
  tracking pipeline state should ignore `publish` entirely.

Events are dropped rather than queued for a slow client (a 200-event buffer per
connection). Treat the WebSocket as a hint to re-read state, not as the state
itself.

## A complete example

**[`examples/drive_the_api.py`](../examples/drive_the_api.py) is a working
program** that walks the whole path: preflight, submit, follow the WebSocket,
read the clips, and it is kept running as part of the repo:

```bash
python main.py serve                                  # in another terminal
python examples/drive_the_api.py                      # preflight only
python examples/drive_the_api.py --url https://twitch.tv/videos/123456789
python examples/drive_the_api.py --file "D:/footage/stream.mp4"
```

The shorter version below is the same idea in one file with polling instead of
a WebSocket. It was run end to end against a live instance.

```python
"""Queue a video and wait for its clips. Requires: pip install requests"""

import time
import requests

API = "http://127.0.0.1:8765"
URL = "https://www.youtube.com/watch?v=aB3dEfGhIjK"

# 1. Can it actually work right now?
pre = requests.get(f"{API}/health/preflight", timeout=10).json()
blocking = [c for c in pre["checks"] if c["blocking"] and not c["ok"]]
if blocking:
    raise SystemExit("not ready: " + "; ".join(f"{c['name']}: {c['fix']}" for c in blocking))

# 2. Submit. A null job_id is an answer, not a failure.
r = requests.post(f"{API}/jobs", json={"url": URL}, timeout=30).json()
if r.get("already_processed"):
    video_id = r["video_id"]
    print(f"already done: {video_id}")
else:
    job_id = r["job_id"]
    print(f"queued job {job_id}")

    # 3. Poll. The WebSocket is nicer; this keeps the example to one file.
    while True:
        job = requests.get(f"{API}/jobs/{job_id}", timeout=10).json()
        print(f"  {job['status']}")
        if job["status"] in ("done", "failed"):
            break
        time.sleep(15)

    if job["status"] == "failed":
        log = requests.get(f"{API}/jobs/{job_id}/log", timeout=10).json()
        raise SystemExit(job["error"] + "\n" + log["log"][-2000:])
    video_id = job["video_id"]

# 4. Read the clips.
clips = requests.get(f"{API}/videos/{video_id}/clips", timeout=30).json()
for c in sorted(clips, key=lambda c: -c["score"]):
    print(f"{c['score']:3}  {c['start_s']:8.1f}s  {c['title']}")
    print(f"     {API}/media/{c['id']}")
```

The same thing in one line, for a video that is already processed:

```bash
curl -s http://127.0.0.1:8765/videos/aB3dEfGhIjK/clips \
  | python -c "import json,sys; [print(c['score'], c['title']) for c in json.load(sys.stdin)]"
```

## Gotchas

Collected because each one has cost somebody time:

1. **`POST /jobs` can return `{"job_id": null}`.** Already processed or already
   queued. Check the field, not the status code.
2. **`GET /videos/{unknown}/clips` returns `200 []`.** A typo looks like a video
   with no clips.
3. **`POST /clips/{id}/export` returns 200 for a clip that does not exist.**
   Check `exported`.
4. **`HEAD /media/{id}` is a 405.** Use a range request.
5. **A paused queue is invisible** unless you read `paused`. It persists across
   restarts.
6. **Cancelling is cooperative.** The job keeps running to the next stage
   boundary.
7. **A source checkout and an installed build have different libraries** on the
   same machine, and both want port 8765.
8. **`dubbing_available` and `can_dub` are different questions**: one is
   your installation, the other is whether the language has a voice at all.
9. **One worker, one video at a time.** GPU contention makes parallel jobs
   pointless on consumer hardware, so a queued job waits. That is not a hang.
10. **No pagination.** `GET /videos` returns everything.

---

## Building something?

- **Get it listed:** add it to [Awesome Clips Kitty](https://github.com/ColinGPT9/awesome-clips-kitty)
  with a pull request ([how](https://github.com/ColinGPT9/awesome-clips-kitty/blob/main/CONTRIBUTING.md)), so people
  can find it there and in the Marketplace.
- **Need an internal endpoint?** Open an issue saying what you are building. The
  fastest way to get one promoted to supported is for somebody to need it.

For changing the app itself rather than building beside it, see
[EXTENDING.md](EXTENDING.md): adding a language, a platform, an AI model or an
export format. [ARCHITECTURE.md](../ARCHITECTURE.md) explains how the pipeline
fits together.
