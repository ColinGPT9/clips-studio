# New work submitted: Clips Kitty Twitch Highlights

This entry is the Twitch community-to-highlight workflow built during the
hackathon submission period. It enhances the existing open-source Clips Kitty
engine. It does not claim that the entire desktop application, editor,
Marketplace, SDK or publishing infrastructure was created for this event.

## New Twitch work and dated source evidence

The dates below are read from preserved Git commit metadata. Commit links show
the actual changes; these records are evidence, not an organizer eligibility decision.

| Contribution | Date (author offset preserved) | Commit |
|---|---|---|
| Twitch connected accounts, the plugin account gateway and stream workflows (#182) | 2026-10-25T13:45:42-04:00 | [0a5ccaf](https://github.com/ColinGPT9/clips-studio/commit/0a5ccafbbf2181cb4334e2b96e3bd1c32b141754) |
| Bind Twitch recordings to viewer nominations in desktop | 2026-10-26T17:06:49-04:00 | [41482f7](https://github.com/ColinGPT9/clips-studio/commit/41482f7a924886d69ac2e04804523e119da036eb) |
| Allow viewer-authorized EventSub on selected public channels | 2026-10-27T12:20:40-04:00 | [9e8075d](https://github.com/ColinGPT9/clips-studio/commit/9e8075d45827c1096fa70a8d5e9bf18170f83a74) |
| Collect Twitch nominations from a viewer-selected channel | 2026-10-27T15:40:26-04:00 | [8310ff4](https://github.com/ColinGPT9/clips-studio/commit/8310ff4f963a75ded7c800141a15f39a7e9bb182) |
| Allow selected public channels in desktop VOD timestamp links | 2026-10-27T16:14:40-04:00 | [8f07f8d](https://github.com/ColinGPT9/clips-studio/commit/8f07f8dca52068f59208d193cb8b0b4aed005efc) |
| Show live Twitch activity and add optional local host narration | 2026-10-27T23:27:35-04:00 | [4583758](https://github.com/ColinGPT9/clips-studio/commit/5ed44dc54ab98005f80d8e72b0c04af1f230f6a4) |

The new workflow lets a viewer select a broadcaster, receive community
nominations through EventSub, discover the corresponding recording, check its
timing before binding it, and see live chat activity in the desktop app. Codex
session `01a179b9-a6c3-7760-bbdf-dabc10d0b1d3` records implementation and checks.

## Existing foundation and license

The pre-existing engine supplies editing, local model execution, rendering,
export, general Marketplace/SDK and publishing infrastructure. Its Git history
and AGPL-3.0 license are preserved. The SDK has its separate MIT license.
The source archive includes the repository licenses and existing notices.
No repository reset, rewritten commit date or rebranding is used as evidence
that old code is new. GTA detector improvements are separately disclosed in the
linked plugin repository; its frozen behavior remains version 0.5.2.

## What the official rules require

The [official rules](https://twitchcon-codex.devpost.com/rules), section 4,
require a new project built during the submission period and a repository URL
with the source, assets and setup needed for judging. They do not state that
the Git hosting repository itself must be newly created.

The Intellectual Property subsection explicitly permits submissions that use
open-source software and enhance its functionality, subject to its licenses.
This permission does not remove the new-project requirement. The submitted
scope is the new Twitch workflow above, built on the disclosed existing engine.
The organizers make the eligibility determination. If further clarification is
needed, ask whether this specific new enhancement is accepted; simply copying
an older project into a fresh repository would not resolve that question.

## What the demo establishes

Actual viewer authorization, EventSub chat reception, start/stop controls and
visible activity were recorded in the real desktop app on a large channel's GTA V stream.
A continuous excerpt of that same broadcast was separately processed by the
installed GTA pipeline and shown in the editor. The demo does not assert that
live nominations generated the selected clip or that live clock alignment and
social delivery were verified. Setup and test evidence are linked in this folder.
