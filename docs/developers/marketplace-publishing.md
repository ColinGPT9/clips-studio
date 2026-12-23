# Marketplace publishing

How a plugin gets into the Marketplace, how people find it, and what a listing and its labels do and do not mean.

The Marketplace reads **Awesome Clips Kitty**, a curated list of the pipelines, plugins, integrations, apps and tools built with Clips Kitty, kept as small YAML files in its own repository, [ColinGPT9/awesome-clips-kitty](https://github.com/ColinGPT9/awesome-clips-kitty). The same files build its [README](https://github.com/ColinGPT9/awesome-clips-kitty#readme) for people and `index.json` for the app. The format, the inclusion criteria and what the build checks are in [Contributing to Awesome Clips Kitty](https://github.com/ColinGPT9/awesome-clips-kitty/blob/main/CONTRIBUTING.md); this page is the developer's view of it.

Status: the listing and entry formats, the build (`scripts/build_registry_index.py`, which writes `index.json` and the README's generated part), the app's client and search (`plugins/registry.py`, `plugins/catalog.py`), installing from a listing, the compatibility check (`scripts/check_compatibility.py`), the catalog's own repository with its check, its build and its weekly numbers (`.github/workflows/catalog.yml` there) and the Marketplace screen are **built**; the screen is type-checked and not yet looked at on a real PC. The build tools stay in this repository, because the app checks a list with the same code; the catalog's jobs run them from a checkout of it. **Not yet:** an install counter address, so nothing is counted.

Listing, updating and installing are free. Developers pay nothing and Clips Kitty takes no share of what they earn; link to your own pricing, sponsors or support page with `links.funding` and `service`.

## Getting listed

1. Publish your plugin in a public GitHub repository with `clipskitty.yaml` at its root, or in a folder of it. `python -m clipskitty_sdk validate .` must pass.
2. Commit everything, push it, and tag the release `v<version>` if you like (push the tag too).
3. Make the listing file with the SDK, from the folder that holds your plugin's folder: `python -m clipskitty_sdk listing <plugin folder> --section gaming/generic` (in PowerShell, `py -m clipskitty_sdk`). It holds your `id`, `repository`, `path`, `section`, optional `aliases` (`--alias`), the date it was added, and `versions`, each a `version` and its full `commit`, plus its `tag` when `v<version>` points at that commit. The format is in [Listing a pipeline or plugin](https://github.com/ColinGPT9/awesome-clips-kitty/blob/main/CONTRIBUTING.md#listing-a-pipeline-or-plugin). For a new version of a plugin already listed, `--to <its listing>.yaml` adds the version to that file.
4. Post it: `listing` prints GitHub's page for adding the file to [ColinGPT9/awesome-clips-kitty](https://github.com/ColinGPT9/awesome-clips-kitty), with its name and text filled in (`--open` opens it in your browser). Sign in and press the green button: GitHub makes your own copy of the list and helps you open a pull request with that one file. By hand it is the same: add the file as `registry/pipelines/<publisher>/<name>.yaml` in a copy of the catalog, and open a pull request with that one file.

   Its check builds the catalog with your file and says why if it is refused. Leave the catalog's `index.json` and `README.md` alone: after the merge a job rebuilds `index.json` and `README.md`.

Before it writes anything, `listing` checks that the plugin passes `validate`, that the folder has nothing that isn't committed, that the commit is on a branch you pushed, that the repository is the one `clipskitty.yaml` names (when it names one), and that your id's publisher owns it. It refuses a plugin that still has a template's placeholders, such as `your-github-name`, `quarkbloom-arena`, `quark_burst` or the README's "Quarkbloom Arena (a made-up game)" line: a listing is for your real plugin. It runs only git commands that read: it never pushes, never opens a pull request by itself and never fetches anything, so "pushed" means as far as your last push or fetch shows, and it can't check that your `section` is in the catalog's `registry/sections.yaml`.

The publisher in your id must be your GitHub user or organisation, the owner of the repository; `clipskitty` is reserved for the modes that ship with the app. A new version is a new entry in your listing's `versions`; a listed version is never changed or removed. Everything the Marketplace shows about the plugin (name, description, licence, permissions, models) comes from your manifest at the listed commit, so it can't drift from the code. A maintainer adds `checked: <date>` once the listing meets the [inclusion criteria](https://github.com/ColinGPT9/awesome-clips-kitty/blob/main/CONTRIBUTING.md#what-gets-in); until then the README shows it under "Not yet checked".

Only pipelines can be listed today. Other plugin kinds will go in `registry/plugins/<publisher>/<name>.yaml` once they exist (planned). An app, model, workflow, integration or tool that does not run inside Clips Kitty is a directory entry, `registry/<kind>s/<name>.yaml`, not a listing; it is listed only when it is built with Clips Kitty's API or SDK (`relationship: built-with`). A project that does neither is not an entry. If you like how another clipping app picks its moments, write a pipeline that picks them that way inside Clips Kitty, name the project in [`based_on`](plugin-manifest.md#based-on-other-projects) and list the pipeline.

A directory entry can name the page people download it from (`download`) and its own website (`homepage`); its Marketplace button opens the download page when there is one, otherwise the website. `download`, `homepage` and `url` are meant to be pages, not files: an address whose path ends in one of the [listed program, installer, script, disk image or archive endings](https://github.com/ColinGPT9/awesome-clips-kitty/blob/main/CONTRIBUTING.md#download-pages-and-websites), or a GitHub address of a file (a release download, a raw file or a source archive), is refused. Only the end of the path is checked, so an address that passes can still be a file or send the browser on to one. A homepage can't be on a site where many people have pages under one website name, such as GitHub, GitLab or Google Sites (the list is in the same section), because a download link on the same name could be someone else's page. A download link must be the GitHub repository's own releases page, a Microsoft Store page, or a page on exactly the homepage's website name or its `www.` twin (`example.org` and `www.example.org`); any other subdomain, such as `downloads.example.org`, is refused. The build checks these, and the app checks them again when it reads a list and drops a link that fails. The full rules are in [Download pages and websites](https://github.com/ColinGPT9/awesome-clips-kitty/blob/main/CONTRIBUTING.md#download-pages-and-websites).

GitHub is the home of code: the plugin, its manifest, docs, releases and discussions. Hugging Face holds model weights and model cards; your manifest points at them ([Hugging Face](hugging-face.md)), and Hugging Face is never where a plugin is listed from.

## Sections

Each listing names one `section` from the catalog's `registry/sections.yaml`. For pipelines these are `general`, `gaming` with `gaming/generic` and one section per game, listed in `sections.yaml`, `sports` with one per sport (`sports/soccer`, `sports/hockey`, …), `creators` and `podcasts`. The README groups listings by section, search matches a section's words, and `GET /marketplace?section=gaming` returns that section and the ones inside it. (The Marketplace screen groups the directory's other kinds by section; its pipeline list doesn't group or filter by section yet.) `sections.yaml` also lists niches nobody has filled yet ("Wanted"), shown as ideas for developers, never as projects that exist.

## What the checks prove, and what they don't

The build fetches your manifest at each listed commit as plain text and runs the validator the app uses; it never clones, installs or runs your code. Passing proves: the manifest is valid and matches the listing (id, version and kind), the commit is public, and the publisher owns the repository. The app then installs exactly that commit.

It does **not** prove the code is safe or does what it says. Nobody reads plugin code. The Marketplace shows a community listing as "Community · not reviewed by a person", and there is no "Verified" label. See [Security](security.md).

## Labels

| Label | Means | Set by |
|---|---|---|
| ✓ Official | The listing's repository belongs to the Clips Kitty project (GitHub owner `ColinGPT9`), and every listed commit is on one of that repository's own branches or tags (GitHub serves a fork's commits under the parent's address too, so the build checks). It installs with the tier "✓ Official · made by the Clips Kitty project". | The build, from the repository and its history. The app works it out again from the repository, and only for Clips Kitty's own two lists: the one bundled with it and the online one. |
| ✓ Compatible | The latest listed version, at its commit, passed the automated compatibility check on one Clips Kitty version: the manifest is valid, it installs, its requirements are met, and it runs on a sample video and gives an answer Clips Kitty accepts. **A technical label, not a trust or security guarantee.** | `scripts/check_compatibility.py`, which writes `stats/compatibility.json`; the build turns a passed record for that exact version and commit into the label. |
| ★ Featured | A notable project, picked by hand. | A maintainer, with `featured: {reason: ..., date: ...}` in the listing. |
| Community | Everything not official. The default. | The build. What the online list adds from anyone else's repository is Community until a release bundles it, and everything in a list from the settings is Community, whatever it claims: Compatible and Featured come only from the list this project builds and ships with the app. |

The official example pipeline, [`clips-kitty-examples/scene-cut-highlights`](https://github.com/ColinGPT9/awesome-clips-kitty/blob/main/registry/pipelines/clips-kitty-examples/scene-cut-highlights.yaml), is listed with ✓ Official and ✓ Compatible.

### The compatibility check

```text
python scripts/check_compatibility.py example-dev/example-plugin --version 1.2.0 --write
```

It runs five checks in order and stops at the first that fails: `manifest_valid`, `installs` (through the plugin manager, as the app does), `requirements_met`, `starts` (it runs on a generated 40-second sample video and finishes without an error) and `valid_result` (its answer passes the result contract, even when it finds no moments). Each version carries its own record, for one commit on one Clips Kitty version; a new version needs its own check.

What it can't check yet, so such a plugin can't get the label: one that needs a graphics card, an Ollama or bundled model, more than 2 GB of models in all, or a model whose size isn't known. It installs and runs the plugin's code, so it must run on a throwaway machine with no secrets; no workflow in the repository runs it yet. A plugin can pass and still do something its listing doesn't say.

## Licences

- **Your plugin keeps your licence.** The manifest's `license` (an SPDX identifier) is shown on every Marketplace card. Clips Kitty is Apache-2.0; the [SDK](sdk.md) is MIT; code that `new` copied from a template keeps the SDK's MIT notice, in `TEMPLATE-LICENSE.txt`. The example pipeline is MIT too.
- **The catalog's data** (the list and its YAML files) is CC0-1.0. By contributing a listing you agree that the listing file is CC0; your plugin is unaffected.
- **Building on someone else's project**: an adapter that runs another project, includes its code or ports it must respect that project's licence. Say so in the manifest's [`based_on`](plugin-manifest.md#based-on-other-projects); the Marketplace shows it as "Built on", with each project's licence and how your plugin uses it.

## Numbers

Each number is its own figure, from its own source, and is never added to another:

| Number | Source |
|---|---|
| Clips Kitty installs | The install counter (below); listings only |
| GitHub stars, last push, archived, number of discussions | GitHub, for the listing's repository |
| Hugging Face downloads (last 30 days) and likes | Hugging Face, for each model your manifest lists; shown on the model, not added to the plugin |

`scripts/update_registry_metrics.py` reads them every Monday (the catalog repository's `.github/workflows/catalog.yml`) and writes `stats/metrics.json`; the build copies them into the index with the date they were read. The app never asks GitHub or Hugging Face for them itself, so browsing the Marketplace tells nobody what you looked at. No numbers have been written yet. A repository that is archived or has had no commits for over a year is shown with ⚠. There are no ratings; comments and upvotes live in your repository's GitHub Discussions, which the Marketplace links to when they are on.

### The install counter

`plugins/counter.py`. After a **first** install from a listing in the bundled index, the app requests one small file named after the listing at that index's `counter.install` address, with `{asset}` replaced by the id with `/` turned into `__` plus `.count` (`example-dev__example-plugin.count`). An update, a rollback or a version switch is not counted; installing again after removing is. The address must be a release download in one of the project's own GitHub repositories (`https://github.com/ColinGPT9/<repo>/releases/download/<tag>/{asset}`), so the count is GitHub's public download count for that file, which `update_registry_metrics.py` reads back. Other indexes can't count installs.

The request carries no account, no identifier, no cookie, no app version and nothing about anyone's videos; GitHub sees the address it comes from, as it does for any download. Users switch it off in the Marketplace ("Count my installs", stored in `<data_dir>/plugins/counting.json`), and `plugins.count_installs: false` in `settings.yaml` switches it off whatever they chose there. The installed app keeps `settings.yaml` in each Windows account's own app-data folder, so that setting covers one account, not everyone on the PC.

**Nothing is counted yet.** The catalog's `registry/catalog.yaml` has `counter.install: null`, so no request is made. `tests/test_catalog.py` fails if the address is set while the website's privacy policy and the Microsoft Store answers still say "No telemetry".

## Being found

Search runs in the app, over the index, with no server. It folds case and punctuation, and every word of a query must match somewhere: the name counts most, then your listing's `aliases` and your manifest's `games`, then `tags`, `events`, `category` and your listing's `section`, and the description least. A small alias table maps common short names (`wow` to `world of warcraft`, `football` and `soccer` to each other, `lol`, `cs2` and a few more); more are added by pull request.

So, to be found by people looking for exactly what you made:

- **Name it for what it is**: "Quarkbloom Arena Burst Highlights" (for a made-up game) is found by "Quarkbloom", "Quarkbloom Arena bursts" and "burst"; "Gaming Highlights" is found by everything and first for nothing.
- **List the games** as slugs (`quarkbloom-arena`, `soccer`) and the **events** you detect (`team_wipe`, `goal`).
- **Tag the niche**, not the category: `ranked`, `arena`, `chat-spikes`. Up to ten tags.
- Pick the **one category** that fits: gaming, sports, creators, streaming, podcasting, captions, detection, analytics, audio or utilities; and the narrowest **section** that fits: a game's own section rather than `gaming`, or `gaming/generic`.
- Add `aliases` in the listing for names people use that you don't: a season name, an abbreviation.

`tests/test_registry.py` checks that each of the searches in the platform brief ("Marvel Rivals", "WoW", "World of Warcraft PvP", "Minecraft", "Rocket League", "soccer", "Soccer goals", "NHL", "podcast", "Podcast shorts", "Twitch", "captions", "highlights") puts the specialised listing first in a test catalogue that also has broad ones.

## What a listing shows

From your manifest at the latest listed version: name, description, publisher, version, licence, repository, category, tags, games, events, local, remote or hybrid with every ⚠ data line, requirements (GPU, video memory, memory, disk, systems, software), permissions with whether each is enforced, models and their sources, settings, a paid service and its pricing, funding and docs links, examples, and "Built on" from `based_on`. From the catalog: the section, the labels, each version's compatibility record, the numbers above and a link to your Discussions. Plus the install tier, the checks, and whether the user has it installed and an update is available.

A listing about a game, league or product you don't own shows **"Unofficial · not made or endorsed by the makers of …"**, built from your `games`. Whether a rights holder's own plugin can drop it is the owner's call.

Links are shown with their full address; opening one in the browser goes through a dialog that shows the address and says it comes from you, not from Clips Kitty.

## Being blocked or delisted

A version that is harmful goes on the block list, the catalog's `registry/blocklist.yaml` (format: [Blocking](https://github.com/ColinGPT9/awesome-clips-kitty/blob/main/CONTRIBUTING.md#blocking)), with `severity: blocked`: it leaves the index, is refused at install and at run, and copies already installed are flagged in red with a Remove button. A version that is abandoned, broken by a game patch or has a licence problem is **delisted**: it leaves the index but keeps running where installed, shown as "No longer listed" with the reason. Clips Kitty never deletes a user's files on its own.

## More than one index

The app reads three kinds of index, keeps the last good copy of each fetched one, and works offline:

1. **The list bundled with it**: ✓ Compatible, ★ Featured and install numbers come from it alone.
2. **Clips Kitty's online list**: the catalog's `index.json` on its repository's main branch (`https://raw.githubusercontent.com/ColinGPT9/awesome-clips-kitty/main/index.json`). Once your listing's pull request is merged and the catalog's job has rebuilt `index.json`, it reaches creators the next time their Marketplace checks (when it opens, at most once a day, unless that is switched off) or at once when they press **Check for new pipelines**. Until a release bundles it, it shows as Community, without install numbers, whatever it would otherwise carry; only what is in the Clips Kitty project's own repositories shows ✓ Official there too, and only when the build found every commit on that repository's own branches or tags. A new version of a listing already in the bundled list arrives the same way: it is added to that listing with the same label, and installing it isn't counted. A version the bundled list has always comes from the bundled list, with its commit, its compatibility record and its counting. The online list brings new listings and entries, new versions, new sections and blocks; a change to an existing entry or listing, and a removal, arrive with the next release. (Clips Kitty 3.0 and older take the project's own listings and entries only from the bundled list.)
3. **Any index addresses in settings** (`plugins.registry_urls` in `settings.yaml`, `https://` only; none by default): lists other people keep, always Community.

When two indexes list the same id, the first wins (bundled, online, then settings order), except that the online list adds the versions the bundled one lacks (never from a listing whose code is in another repository or folder). Block lists from every index the app has ever cached keep applying, and a new block reaches an installed copy the next time Clips Kitty opens with a pipeline installed, or its Marketplace opens (at most once a day, while the automatic checks at the bottom of Browse are on), at once with **Check for new pipelines**, or with the next app release.
