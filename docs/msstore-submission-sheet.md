# Partner Center paste sheet: Clips Kitty 0.1.2

Every field, in the order Partner Center asks for it. Open this beside the
dashboard and work down. [MSSTORE.md](MSSTORE.md) explains *why* for anything
that looks odd; this file is just the values.

**Start:** Partner Center → Apps and games → Clips Kitty → **Start submission**

---

## 1. Pricing and availability

| Field | Value |
|---|---|
| Markets | All markets |
| Visibility | **Available and discoverable in the Store** |
| Pricing | **Free** |
| Free trial | No free trial |
| Publish date | **Manual publish**: do not let it go live automatically |

Manual publish matters: it lets you read the certification report before
anyone can install it.

## 2. Properties

| Field | Value |
|---|---|
| Category | **Multimedia design** |
| Subcategory | Video editing |
| Privacy policy URL | `https://colingpt9.github.io/clips-studio/privacy.html` |
| Website | `https://colingpt9.github.io/clips-studio/` |
| Support contact | `https://github.com/ColinGPT9/clips-studio/issues` |

**Product declarations. The two that are easy to miss:**

- ☑ **This product uses live generative AI**: required by policy 11.16,
  because clip titles are written by a language model from user input. The
  in-app Feedback Hub is the reporting route it also requires.
- ☑ **This product uses a third-party purchase API**. The donate button opens
  PayPal. Policy 10.8.2 requires the declaration, and requires making clear
  Microsoft is not the fundraiser. Store builds open it in the system browser
  rather than in-app, which is the route the policy names.

**System requirements:**

| | Minimum | Recommended |
|---|---|---|
| Memory | **16 GB** | **16 GB** |
| everything else | Not specified | Not specified |

Memory is the only one to fill in. 16 GB is not padding: below it a video is
analysed and then rendering fails, which is in KNOWN-ISSUES.md and would
otherwise become one-star reviews.

Leave Video memory, Processor and Graphics blank on purpose. A GPU makes the
app much faster but is not required, and anything entered under Minimum becomes
a hard requirement: the Store warns the customer and blocks them from rating
the app. "NVIDIA GPU" there would exclude every AMD and Intel user, all of whom
can run it. The description already says a graphics card helps, which is the
honest version of that claim.

## 3. Age ratings

Complete the IARC questionnaire. Every answer is **No** for Clips Kitty. The
two that need thought rather than reflex:

- **Does the app allow users to share content?** No. This question is about
  users sharing with *each other* and being exposed to other users' content,
  and nothing here does that. The optional YouTube publishing feature uploads
  the user's own clip to their own channel using their own Google API key; no
  user is ever exposed to another user's content through Clips Kitty.
- **Does it display user-generated or uncurated content?** The user's own
  video, to themselves. Nothing from other users.

Expect PEGI 3 / ESRB Everyone.

## 4. Packages

Upload: **`release\ClipsStudio-1.1.2-x64.appx`** (7.60 GB)

The next package, with Clips Kitty Editor and the animations inside, is about
**7.9 GB** (2.1.0's was 7.52 GB). The editor was measured from its pinned folder: 404 MB
installed, about 0.16 GB compressed into the package (30 files in
`resources/editor`). The animations, measured from their staged folders: Node.js
87 MB installed (about 0.03 GB compressed, `resources/node`) and HyperFrames with
its headless Chrome 401 MB (about 0.16 GB, 5,797 files in `resources/hyperframes`).
The Store's limit is 25 GB.

Node.js (`node.exe`, signed by the OpenJS Foundation) and chrome-headless-shell
(Chromium, from Chrome for Testing, not code-signed, nor are esbuild.exe and
sharp's libvips DLLs) are separate programs inside the package, with their
licences beside them (NOTICE, "Animations"). The app's own code and these
programs are never downloaded, and the built-in animations need no download.
Only when the person picks an animation from HyperFrames' online catalog does
the app download that animation's HTML and JS (with its CSS and a short preview
video) and render it in the bundled headless Chrome. Nothing is installed. The
certification note below declares this (policy 10.2.2).

Clips Kitty Editor is a second program inside the package: its own exe with
its own licence (AGPL-3.0-or-later, its LICENSE, THIRD_PARTY_NOTICES.md and
PATCHES.md beside it), started by the app as a child process. Its exe and its
FFmpeg, ggml and whisper DLLs are not code-signed; the Microsoft runtime and
ONNX Runtime DLLs carry Microsoft's signatures. The Store re-signs the
package as a whole.

The unsigned one in `release/`, not the signed copy in `build/msix-signing/`.
Microsoft re-signs after certification; the local signature exists only so the
package could be installed for testing.

Verified before upload:

```
Identity Name   ClipsStudio.ClipsStudio
Publisher       CN=82A1C822-C6B7-41D5-889B-160627060939
Version         1.1.2.0
Architecture    x64
Capabilities    runFullTrust, microphone (device capability)
```

The microphone is for AI Chat's microphone button and is added by
`ui/build/appxManifest.cjs`; `scripts/build_msix.py` stops the build if the
finished package lacks either capability (`scripts/msix_capabilities.py`).

## 5. Store listing

Copy from [store-listing.md](store-listing.md): product name, short
description, full description, feature bullets, and the seven search terms.

**Screenshots**: `docs/store-screenshots/`, all four:

| File | Shows |
|---|---|
| `1-dashboard.png` | the URL box, options, processed list, live CPU/RAM/GPU |
| `2-queue.png` | a completed job |
| `3-models.png` | installed models and the hardware table |
| `4-settings.png` | app and content language, appearance, notifications |

None contains a face, a video title or a channel name.

**Store logos and display images**. All from `docs/store-art/`:

| Slot on the page | File | Size |
|---|---|---|
| 9:16 Poster art | `poster-art-2x3.png` | 1440x2160 |
| 1:1 Box art | `box-art-1x1.png` | 1080x1080 |
| 16:9 Super hero art | `super-hero-art-16x9.png` | 1920x1080 |
| 1:1 App tile icon | `display-tile-300.png` | 300x300 |
| 1:1 | `display-tile-150.png` | 150x150 |
| 1:1 | `display-tile-71.png` | 71x71 |

Partner Center labels the poster slot "9:16" but asks for 2:3 dimensions. The
pixel sizes are what it validates; the label is simply wrong.

The three display tiles are optional, without them the Store upscales the
150x150 out of the package into the 300x300 slot, and that icon is the first
thing anyone sees.

**Skip entirely:** trailers, all Xbox images (branded key art, titled hero art,
featured promotional square art), Short title and Voice title. Every one of
those is Xbox-only or needs a trailer you do not have yet.

Regenerate any of these with `python scripts/build_appx_assets.py`; the folder
is gitignored, so the script is what is versioned.

## 6. Submission options

**Publishing hold:** select *Don't publish this submission until I select
Publish now*. That is what lets you read the certification report before
anyone can install it.

### Restricted capability justification

Partner Center detects `runFullTrust` in the manifest and asks why it is
needed. It is the only restricted capability the package declares. The other
one, `microphone`, is an ordinary device capability: Windows asks the user
first, and Partner Center asks no justification for it (see the privacy line
in the notes below).

**The field is limited to about 500 characters**, so this is the version that
fits. Paste exactly:

```
Clips Kitty is a Win32 desktop app packaged with the Desktop Bridge, so runFullTrust is required and is the only restricted capability declared.

It launches child processes bundled in the package: a Python engine, FFmpeg, Ollama for the local AI model, Clips Kitty Editor, and Node.js with headless Chromium for animations. AppContainer cannot launch these.

It reads and writes only video files the user picks. No telemetry. Optional YouTube publishing is off by default and needs the user's own Google key.
```

If even that is rejected as too long, this says the same in 459:

```
Clips Kitty is a Win32 desktop app packaged with the Desktop Bridge, so runFullTrust is required for it to run, and it is the only restricted capability.

It launches child processes bundled in the package: a Python engine, FFmpeg, Ollama for the local AI model, its video editor, and Node.js with headless Chromium for animations. AppContainer cannot do this.

No telemetry. Optional YouTube publishing is off by default and uses the user's own Google API key.
```

Every claim there is verifiable in the package: `resources/backend/api.exe`,
`_internal/ffmpeg/ffmpeg.exe` and `_internal/ollama/ollama.exe` are all
spawned by `ui/src/main/index.ts`, `resources/editor/clips-kitty-editor.exe`
(Clips Kitty Editor, shown inside the app window) by `ui/src/main/editor.ts`,
`resources/node/node.exe` by the engine (`video/hyperframes.py`, to run
HyperFrames from `resources/hyperframes`), which starts
`resources/hyperframes/chrome/chrome-headless-shell.exe` to film an animation,
and `runFullTrust` is the only restricted entry under
`<Capabilities>` in the manifest (the other is `<DeviceCapability Name="microphone"/>`).

### Notes for certification

Paste into **Notes for certification**:

```
Clips Kitty processes video locally using an AI model that is downloaded on
first run, so the first launch shows a model download of roughly 3-5 GB with a
progress bar. This is model weights (data), not executable code. Nothing is
uploaded; all processing happens on the device.

To test: paste any short YouTube link on the Dashboard. The app will prompt to
download a model first if none is present. A machine with 16 GB of RAM is
required - on less, clips are analysed but rendering fails with an
out-of-memory error.

No account or login is needed to use the app. There is no Clips Kitty
account or server at any point.

Dubbing uses a built-in AI voice that runs on the device; optionally it can use a local voice app the user installed themselves, on this PC only.

Microphone: the AI Chat panel has a microphone button. Only when the user
clicks it, the app records their speech and turns it into text on the device
with its own built-in speech recognition (Whisper). The audio is never
uploaded and never saved; the text goes into the message box for the user to
read, and nothing is sent until they press Ask. To test: open AI Chat, click
the microphone, say a sentence, click it again.

The app can optionally publish a finished clip to the user's own YouTube
channel. It is off by default and must be switched on in Settings, and it
requires the user to create their own free Google Cloud API key first, so a
reviewer cannot exercise it without setting up a Google Cloud project. The
upload goes directly from the device to YouTube; no data reaches us.

The donate button opens PayPal in the system browser (third-party purchase
API, declared in Product declarations).

Optional plugins (policy 10.2.2): the user can add plugins from the in-app
Marketplace. They are scripts run by the app's own engine with the Python
standard library and the Clips Kitty SDK only; no other software is installed.
The app works fully without them, and none is installed by default.

Animations (policy 10.2.2): the app renders animations on clips on the
device with HyperFrames, run by Node.js and a headless Chromium
(chrome-headless-shell) that are both inside the package. The app's own code
and these programs are never downloaded, and the built-in animations need no
download. Only when the person picks an animation from HyperFrames' online
catalog (on the Animations page, or when AI Chat uses one) does the app
download that animation's HTML and JS (with its CSS and a short preview video)
and render it in the bundled headless Chrome, in a page that cannot reach the
PC or its local network. Nothing is installed and no other software runs.

Uninstalling the app deletes its data folder: videos, clips, projects and
AI models.
```

Then **Submit to the Store**.

---

## After submitting

Certification is usually a few hours to three days. Status appears on the
submission page and email arrives at each stage.

**If it fails**, the report names the policy number. Fix it and use **Update**
on the same submission. You do not start over. Microsoft's own published
figures show 623 overturned out of 1,118 appeals, so if a rejection looks
wrong, appeal: `reportapp@microsoft.com`.

**If it passes**, it will not go live until you publish, because you chose
manual. Read the report, then publish.

**Then:**

- Store link for the README and website:
  `https://apps.microsoft.com/detail/9NB6XT7DSQZZ` (404s until it publishes)
- Note in `CHANGELOG.md` that 0.1.2 is on the Store
- Consider submitting the [winget manifest](../packaging/winget/): it needs no
  account, no certificate and no certification, and reaches a different crowd

**Next release:** Partner Center → **Start update**, never a new product. A new
product would discard the ratings, reviews and the Store URL.
