# Releasing Clips Kitty

How to turn a commit into something a creator can install.

## Build

```
pip install torch==2.13.0 torchvision==0.28.0 --index-url https://download.pytorch.org/whl/cu130
pip install -r requirements.txt -r requirements-build.txt
pip install -U yt-dlp
pip install --no-deps --require-hashes -r requirements-export.txt
pip uninstall -y onnxruntime onnxruntime-directml
pip install --no-deps --require-hashes -r requirements-directml.txt
python scripts/build_installer.py
```

**The onnxruntime lines go last.** The installer ships Microsoft's
`onnxruntime-directml` (1.24.4, pinned with its hash in
`requirements-directml.txt`): the same ONNX Runtime plus DirectML, the layer
games and apps use to reach any DirectX 12 card, so AMD Radeon and Intel Arc
cards get a GPU path like NVIDIA's (`core/dml.py`). faster-whisper, Piper,
Kokoro and RapidOCR each pull in the plain `onnxruntime`, and both packages
write the same `onnxruntime` folder, so the plain one is removed and the
DirectML one installed without dependencies. Any later `pip install` that
names one of those packages can put the plain one back: run the two lines
again. The build check stops when `onnxruntime-directml` is missing, at
another version, sharing its folder with the plain package, or without its
`DirectML.dll`, and `clips-studio.spec` stops a freeze that would leave the
DLL out. Its licence is `licences/Microsoft-DirectML-LICENSE.txt`.

**The ONNX copies of the YOLO weights are made during the build.**
`requirements-export.txt` installs `onnx` and `onnxslim` for
`scripts/export_vision_onnx.py`, which both build scripts run before freezing:
it turns `yolov8n.pt`, `yolov8n-pose.pt` and the basketball detector into the
`.onnx` files AMD and Intel cards run through DirectML, and stops the build
when a file's sha256 differs from `config/vision-onnx.json`. The spec keeps
both packages out of the installer. Copies already in the repo root that match
the record are kept, so a build only exports what is missing or wrong, and a
failed check changes no file. The bytes depend on the torch and ultralytics
versions the record names (`versions` in `config/vision-onnx.json`): keep torch
at the version on the first line above and ultralytics at that version too
(`pip install ultralytics==<recorded>`), or re-record with
`--write-manifest` and rerun `scripts/gpu_parity.py` before committing.
The speaker-detection model gets the same treatment from
`scripts/export_talknet_onnx.py` (`talknet.onnx`, checked against
`config/talknet-onnx.json`, needs `onnx` only); it is skipped when the TalkNet
weights are not in `models/`. So does the game-sound model, from
`scripts/export_panns_onnx.py` (`panns.onnx`, checked against
`config/panns-onnx.json`).

**The torch line goes first.** Installed after `requirements.txt`, it does
nothing: ultralytics has already pulled the CPU-only torch from PyPI, and pip
calls that "already satisfied". If that has happened, remove it first with
`pip uninstall -y torch torchvision`, then run the torch line again.

**The build Python is checked before anything is frozen.** PyInstaller packs
whatever that Python has installed, so `scripts/check_release_deps.py` (run by
both build scripts) stops the build when the Python is not 3.11 or when an
installed package is outside what `requirements.txt` and
`requirements-build.txt` allow, with one plain line per problem:

```
yt-dlp is 2026.8.19; requirements.txt wants >=2026.11.23
```

It also writes `build/BUILD-VERSIONS.txt`: the Python and every installed
package with its version. The installer build copies it into `release/`. Run
the check on its own with `python scripts/check_release_deps.py`.

**Never `pip install -U -r requirements.txt`.** That upgrades every package to
the newest version the ranges allow, versions nobody has run the app on.
Install the files as above, which raises only what is below a floor, and
upgrade yt-dlp on its own: it is the one package that should always be newest,
because sites change. **yt-dlp and yt-dlp-ejs move together:** each yt-dlp asks
for one exact yt-dlp-ejs and ignores any other, which breaks the YouTube
cookies fallback. When a newer yt-dlp asks for another one, the build check
stops and names it: change both lines in `requirements.txt`, then run
`pip install -r requirements.txt -r requirements-build.txt` again and, as
always after a pip install, the two onnxruntime lines.

The front end is installed with `npm ci`, exactly as `ui/package-lock.json`
says. After packing, the build checks that `resources/legal/` (LICENSE,
NOTICE and the licence texts in `licences/`) and the engine's
`THIRD-PARTY-LICENSES.txt` are in `release/win-unpacked`, and in the `.appx`
for the Store build. It stops if any is missing.

**The torch line is not optional and not in `requirements.txt`.** It cannot be:
the Windows wheel on PyPI is CPU-only, so the CUDA build is chosen by the index
you install from, and whichever one this machine happens to have is the one
that ships. Building on the default wheel produces an installer that works and
has no GPU support whatsoever. The build refuses to start in that case, and
warns if the CUDA is too old for current cards, but the reliable fix is to run
the torch line first, as above.

One command, and it stops at the first failure with an explanation. Expect
**about two and a half hours**: 149 minutes at 0.1.0, nearly all of it
compressing 10 GB of payload twice, once into the `.7z` and once into the
`.zip`, and around 30 GB of free disk while it works.

The first run also downloads what the installer bundles but the repo does not
store. FFmpeg, the Ollama runtime and the Whisper weights, roughly 3 GB into
`vendor/`. That happens once; later builds find them and skip it. To refresh
one deliberately, run its script with `--force`:

```
python scripts/fetch_ffmpeg.py --force     # pinned version + SHA-256; bump both on purpose
python scripts/fetch_ollama.py --force     # pinned version + SHA-256; bump both together
python scripts/fetch_whisper.py --force
```

Clips Kitty Editor is staged by hand before every build, from the fork's
Windows Actions build (`build-windows.yml` in ColinGPT9/clips-kitty-editor):

```
python scripts/fetch_editor.py --from-zip <artifact.zip>    # or --from-dir <unzipped bundle>
```

It checks the zip and every file against the pin in `scripts/fetch_editor.py`
and fills `build/editor/`, which ships as `resources/editor`. Both build
scripts stop with a plain message when it is missing or changed, and check the
packed copy file by file afterwards. To move to a new editor build, run
`python scripts/fetch_editor.py --print-pin <bundle> --zip <artifact.zip>`,
paste the dict it prints over `PIN`, and update the version and commit in the
"Clips Kitty Editor" section of NOTICE. Then set `release_tag` to
`clips-kitty-editor-<version>-<first 8 of the commit>` and `zip_url` to match,
and publish the new zip as below.

With no option, `python scripts/fetch_editor.py` keeps a `build/editor/` that
already matches the pin (no network), and otherwise downloads the zip from
`PIN["zip_url"]`, a release asset on the fork. `--from-zip` and `--from-dir`
never use the network. Until the asset is published, the download stops with
"The editor zip is not published yet ... The owner needs to publish it first".

### Publish the editor zip (at packaging, only on the owner's go)

The editor's zip is published as a release on its own fork, next to the
source code it was built from. Nothing does this automatically, and it is not
done before the owner says to package and publish. For the pinned build:

| | |
|---|---|
| Repository | `ColinGPT9/clips-kitty-editor` |
| Tag (new, on commit `a7ae71414ce347f7395bd22d402016f2e2fbe419`) | `clips-kitty-editor-0.2.12-a7ae7141` |
| Release title | `Clips Kitty Editor 0.2.12 (a7ae7141)` |
| Asset name | `clips-kitty-editor-windows-x86_64.zip` |
| The file | the artifact `clips-kitty-editor-windows-x86_64` of the fork's `build-windows.yml` run 47586852079, as GitHub's "download artifact" gives it (164,826,545 bytes) |
| Its SHA-256 | `80e94be9f1e7e609b525d39040bd21fd02f489d746e0b6a233c93d63b669f5b8` |

1. Check the zip first: `certutil -hashfile <zip> SHA256` must print the
   SHA-256 above. A different number means a different file: stop.
2. On GitHub, open the fork's Releases, "Draft a new release", create the tag
   above on the commit above (not on the default branch's tip), use the title
   above, and attach the zip renamed to the asset name above. Say in the notes
   that it is built from that commit, under AGPL-3.0-or-later, and that its
   source is the tagged commit.
3. Publish it as a normal release (not a pre-release or a draft).
4. Check: `python scripts/fetch_editor.py --dest <empty folder>` downloads it
   and reports the 30 files checked.

The animations need nothing by hand. Step 2 fetches the pinned Node.js 22
(`scripts/fetch_node.py`: the win-x64 zip and its SHASUMS256.txt from
nodejs.org, node.exe and LICENSE only) and HyperFrames with its pinned Chrome
(`scripts/fetch_hyperframes.py`, which needs a system Node 22 and npm on the
build PC), and both build scripts stage them with `--stage` into `build/node`
and `build/hyperframes` just before packing, checked against their pins. They
ship as `resources/node` and `resources/hyperframes`. To move to a newer Node
22, edit `PIN` in `scripts/fetch_node.py`; to a new HyperFrames or Chrome,
install it, run `python scripts/fetch_hyperframes.py --print-pin` and paste the
two lines it prints, then update the "Animations" section of NOTICE.

`--skip-backend` and `--skip-ui` reuse the previous run's output. Use them
when only the icon or the packaging config changed, but **never** when
Python code changed, or you will ship a stale engine.

## What comes out

Everything lands in `release/`:

Measured at 0.1.0, the first build carrying the bundled runtime and weights:

| File | Size | What it is |
|---|---|---|
| `nsis-web/ClipsStudio-Web-Setup-<v>.exe` | 813 KB | What people download. Fetches the payload and installs it. |
| `nsis-web/clips-studio-<v>-x64.nsis.7z` | 5.88 GiB | The payload the setup downloads. |
| `nsis-web/latest.yml` | 586 B | Version + SHA512 of both. The update checker reads this. |
| `ClipsStudio-<v>-x64.zip` | 6.90 GiB | Offline alternative: unzip, run `Clips Kitty.exe`. |

Installed, that unpacks to about **10 GB**. Roughly 4 GB of the growth is the
bundled Ollama runtime and the two Whisper models; the rest is CUDA PyTorch,
which was always the bulk of it.

## Publishing

Two destinations, and which file goes where is not a preference.

**A GitHub release asset is capped at 2 GiB.** The payload passed that before
anything was bundled (2.09 GiB at 0.1.0) and carrying Ollama and the Whisper
weights roughly doubles it. Uploading it to a release does not work, and no
amount of retrying changes that.

So the big files live in a Hugging Face repository, which has no such cap,
costs nothing and serves from a CDN. This project already pushes to Hugging
Face for the website (see [MIRRORS.md](MIRRORS.md)); this is a second repo,
`ColinGPT9/clips-studio-releases`, for release payloads.

| Where | What |
|---|---|
| Hugging Face `clips-studio-releases` | `clips-studio-<v>-x64.nsis.7z`, `latest.yml`, `ClipsStudio-<v>-x64.zip` |
| GitHub release | `ClipsStudio-Web-Setup-<v>.exe` and the release notes |

Tag the GitHub release to match the version in `ui/package.json` (`v0.1.0` for
`0.1.0`).

> **The setup and its payload must go up together.** The Web Setup fetches
> `clips-studio-<v>-x64.nsis.7z` **by name, from the URL in the `publish`
> block of `ui/electron-builder.yml`**. Publish the setup before the payload
> has finished uploading and every download fails partway through with a
> confusing error, because the installer is a downloader with nothing to
> download.

Files that big need Git LFS on the Hugging Face side, or the `hf` CLI, which
handles the chunking itself:

```
hf upload ColinGPT9/clips-studio-releases release/nsis-web/ . --repo-type=model
```

**`huggingface-cli` no longer works.** It was deprecated and now exits with
"use `hf` instead" rather than uploading anything, so the old command in this
file silently did nothing. Upload one file at a time if you want to control the
order, which matters here. See the warning above about `latest.yml`.

**Then paste the card.** `docs/hf-release-card.md` is the README for that model
repo, and nothing uploads it: no workflow references the file at all. Copy it
into the Hugging Face web editor by hand after the upload. It is worth the
thirty seconds, because that card is what Hugging Face search and Google index
for the repo, and it drifts silently when skipped.

Expect it to be faster than the file sizes suggest. Hugging Face deduplicates
against what is already in the repo, and consecutive releases share most of
their bundled runtime, so a 6 GB payload can be a couple of hundred MB of
genuinely new data.

### Updates come from the feed file, not from the release page

The app never reads the GitHub releases API. `electron-updater` fetches one
YAML file from the Hugging Face repo and compares versions, so **an update
exists the moment that file is uploaded**, before you have written a single
line of release notes, and whether or not the GitHub release is still a draft.
Upload the payload first and the feed file last.

Channels are separate files rather than GitHub's pre-release flag, which only
the GitHub provider understood:

| Channel in the app | Fetches | Falls back to |
|---|---|---|
| Stable (default) | `latest.yml` |: |
| Beta | `beta.yml` | `latest.yml` |
| Alpha | `alpha.yml` | `latest.yml` |

The fallback is what keeps the old promise that alpha and beta users also see
finished releases. It also means **a pre-release channel with no file is not an
error**: between pre-releases those users quietly get the stable feed.

To ship something stable users must not be pulled onto, upload it as
`alpha.yml` or `beta.yml` and leave `latest.yml` alone.

### The website's download buttons name the version

Every "Download for Windows" button across `site/` points to
`releases/download/v<version>/ClipsKitty-Web-Setup-<version>.exe` and must
be updated when `ui/package.json` changes. The CI website job runs
`python scripts/check_site_downloads.py`, which checks **all** buttons
against that version (both the release tag and the installer filename) and
fails on missing or stale links. The check is local and does not require the
release to be published yet. It does not verify that the asset has actually
been uploaded to GitHub: that still belongs in the post-publish checks.

Clips Kitty Web, the browser version, carries the version as well. It lives in
its own repo, ColinGPT9/clips-kitty-web (moved out of this one on 2026-12-02),
and builds its download link from `VERSION` in `web/lib/content.ts` there.
**Bump it only after the payload is on Hugging Face**, then run that repo's
`scripts/check_sync.py`: it checks that its copies of the scoring prompt and the
Vertical Live numbers still match this repo. Nothing else checks them: the
browser version once stayed on 1.1.3 through 1.1.4, 1.2.0 and 2.0.0.

The version-free `releases/latest/download/...` form would avoid this, but
GitHub's "latest" **skips pre-releases**, while the project ships alphas, that
URL 404s. Switch to it when a release goes out without the pre-release flag.

Check after publishing:

- [ ] Payload, zip and feed file uploaded to Hugging Face; Web Setup on the
      GitHub release
- [ ] Nothing over 2 GiB was attached to the GitHub release
- [ ] `win32.clips-kitty-gemini.zip` attached to the GitHub release too
      (`py scripts/build_gemini_extension.py` makes it in `release/`). Gemini CLI installs
      from the newest release: without this file it downloads the setup program and fails
- [ ] Tag matches `ui/package.json`
- [ ] `VERSION` bumped in ColinGPT9/clips-kitty-web (`web/lib/content.ts`), and
      its `scripts/check_sync.py` passes
- [ ] Feed file uploaded **last**, after the payload finished
- [ ] Named `alpha.yml` / `beta.yml` if stable users should not get it
- [ ] Release notes mention the SmartScreen warning (see below)
- [ ] Release notes written for creators: they appear inside the app, in the
      update bar's "What's new"
- [ ] Downloaded the Web Setup on a machine that has never run Clips Kitty,
      and installed it end to end

## Testing it the way a stranger meets it

A development machine has Python, FFmpeg and Ollama lying around, so it will
pass an install test it should fail. The claim being made. Install one thing
and nothing else: can only be checked somewhere none of that exists.

**Windows Sandbox** is the cheap way to get that: a throwaway Windows that
boots clean and is destroyed on close.

1. **BIOS**: enable virtualization. On AMD it is called **SVM Mode**, usually
   under Advanced → CPU Configuration; on Intel, VT-x. `systeminfo` reports
   `Virtualization Enabled In Firmware: Yes` once it is on.
2. **Feature**, in an admin PowerShell:
   ```
   Enable-WindowsOptionalFeature -Online -FeatureName Containers-DisposableClientVM -All
   ```
3. Launch [`scripts/test-install.wsb`](../scripts/test-install.wsb):

   ```
   & "$env:WINDIR\System32\WindowsSandbox.exe" scripts\test-install.wsb
   ```

   Double-clicking often does nothing: enabling the feature does not always
   register a handler for `.wsb`, and Windows then has no idea what the file
   is. Launching the exe explicitly sidesteps it.

   The Web Setup lands on the sandbox desktop. Only `release/sandbox-test` is
   mapped, which holds the installer and nothing else: mapping
   `release/nsis-web` would put the payload beside it, and an installer that
   finds its payload locally never downloads one, which is the entire thing
   being tested.

What to confirm in there:

- [ ] The setup downloads its payload: this is the only real proof the
      Hugging Face URL baked into the exe is correct
- [ ] The wizard never asks you to install anything
- [ ] The model pull starts by itself and reports progress
- [ ] A clip renders end to end

Two things the sandbox cannot tell you. **CUDA does not work in it**, so the
app will report no GPU and run on CPU: expected there, and no reflection on a
real install. And everything is destroyed on close, including the ~6 GB it
downloaded, so do not close the window mid-run.

No virtualization available? A second Windows user account is a weaker
substitute: it gives a clean `%LOCALAPPDATA%`, so the first-run wizard and the
per-user install are genuinely exercised, but system-wide Python and any Ollama
on the default port are still visible and the "nothing else needed" claim goes
untested.

## What the installer does and does not carry

**Included:** the Electron app, the frozen Python engine, every Python
dependency, CUDA PyTorch, FFmpeg, the Ollama runtime, the YOLO, TalkNet
and Whisper weights, and Clips Kitty Editor (`resources/editor`, a separate
AGPL-3.0-or-later program with its own licence files; about 404 MB installed). No Python install, no second installer, no PATH edits,
no terminal. A creator installs Clips Kitty and nothing else.

The bundled Ollama listens on **127.0.0.1:11435**, not its default 11434, so
it cannot collide with one the creator already runs. Electron starts it, tells
the engine where it is via `CLIPS_STUDIO_OLLAMA_HOST`, and kills the process
tree on quit. Its models go to `%LOCALAPPDATA%\Clips Studio\data\models`,
except on installs where 1.1.3 or 1.1.4 already downloaded them to
`%LOCALAPPDATA%\Clips Kitty\data\models`, which keep using that folder.

**Not included:** the language model itself. Not for packaging reasons. It
would fit, but licensing ones: Gemma and friends ship under terms the person
downloading has to accept, and bundling them would mean accepting on their
behalf. It is also 5 GB whose right size depends on their VRAM. The app pulls
it on first launch behind a progress bar, which works because Ollama's pull
API reports progress; that is the same reason the Whisper weights *are*
bundled, since their download has no such hook and looked exactly like a hang.

The app reports anything missing at `GET /health/preflight`, in words a
creator can act on.

Installed copies keep videos, clips and the database in
`%LOCALAPPDATA%\Clips Studio\data`, never inside Program Files. Uninstalling
leaves that alone: removing a program must not delete someone's footage.

## SmartScreen

The installer is **not code-signed**, so Windows shows "Windows protected
your PC" on first run and the user has to click *More info → Run anyway*.
Say so plainly in the release notes; a creator who was not warned assumes
it is a virus and stops.

This clears once a certificate is bought (an OV certificate warns until it
builds reputation; an EV certificate does not warn at all). Signing is off
in `ui/electron-builder.yml`, and turning it back on is documented there.

## Version bump

Version lives in `ui/package.json` only. Bump it, commit, then build. The
artifact names and `latest.yml` follow from it.

## The Marketplace's list

The app ships a copy of [Awesome Clips Kitty](https://github.com/ColinGPT9/awesome-clips-kitty)'s index,
`plugins/catalog_index.json`: what the Marketplace shows before the app has been
online, and the copy it takes labels from. Before building, run
`python scripts/sync_catalog_index.py` and commit the file if it changed, so the
release carries the list as it is then.

## The other two channels

Everything above is the standalone installer, which is the primary channel and
the one this document is about. Two others exist and are deliberately separate
so a problem in either cannot affect it.

### Microsoft Store

`python scripts/build_msix.py` produces an appx from the same source. It is a
different wrapper, not a different app: the only runtime differences are that a
Store copy is updated by the Store rather than by `electron-updater`, and its
donate button opens the system browser. Both are decided at runtime in
`ui/src/main/distribution.ts`.

The package version is **not** the app version. The Store forbids a major of
0, so 0.1.2 ships as package `1.1.2.0`. The script computes that; do not set it
by hand.

Full process in [MSSTORE.md](MSSTORE.md), and a tick-list for the first
submission in [msstore-checklist.md](msstore-checklist.md). Later releases use
**Start update** on the existing Partner Center product: never a new product,
which would discard the ratings and the Store URL.

### winget

[`packaging/winget/`](../packaging/winget/) points at the installer this
document already produces, so there is nothing extra to build. Each release
needs the version, URL and SHA256 updated in the manifest and a pull request to
`microsoft/winget-pkgs`. No account, no certificate, no certification.

### Per-release, once all three are live

| | Rebuild needed | Where |
|---|---|---|
| Installer | yes | GitHub release + Hugging Face payload |
| Microsoft Store | yes, separate appx | Partner Center → Start update |
| winget | no | manifest PR with the new URL and hash |
