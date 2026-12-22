---
name: clips-kitty
description: Turn long videos and streams into short vertical clips with Clips Kitty, running locally on this computer. Use when someone wants clips, Shorts, Reels or TikToks made from a YouTube, Twitch or Kick link or a video file, or wants to read back or export clips Clips Kitty already made.
---

# Clips Kitty

Clips Kitty finds the moments worth posting in a long video, crops them to 9:16 with the
speaker kept in frame, burns in captions and writes titles. Everything runs on the user's
own machine: no account, no upload, no API key.

## Connecting

The tools come from Clips Kitty's MCP server, which talks to the engine on
`127.0.0.1:8765`.

```bash
claude mcp add clips-kitty -- python main.py mcp     # from a source checkout
```

In an installed build the engine's binary is `api.exe`, inside the app's `resources\backend`
folder, so the command is `api.exe mcp`.

In Gemini CLI the Clips Kitty extension has connected the tools already. If the only tool is
`clips_kitty_help`, Clips Kitty is missing, too old or can't be started: call it and pass on what it says.

**Clips Kitty has to be running**, either the app itself or `python main.py serve`. If a
tool reports the engine is not answering, say so and stop: starting it is the user's call,
not something to work around.

## How to work

1. **Queue** with `queue_video` (a link) or `queue_local_file` (a file on disk), then
   **start** with `start_queue`: the queue stays stopped until someone starts it.
2. **Check back** with `job_status`. Processing a two-hour stream takes tens of minutes on
   a good machine. Never sit in a polling loop: report the job id, and check when the user
   next asks or after a long wait.
3. **Read the results** with `list_clips`, which gives each clip's id, score and title.
4. **Export** with `export_clip` when the user names a folder.

## Things that will otherwise catch you out

- **A queued job is not guaranteed.** `queue_video` returns "Not queued" when that video
  was processed before, because redoing it costs an hour and duplicates its clips. Offer
  `list_clips` on the existing video, or `force` if they really meant it.
- **An unknown video id looks like a video with no clips**, because the API returns an
  empty list either way. Check `list_videos` before concluding a video produced nothing.
- **A paused queue looks like a broken app.** `queue_status` reports it. Check it before
  telling anyone nothing is happening.
- **Scores are the model's ranking, 0-100**, not a promise. The user picks what to post.
- **Gaming uses its own framing.** Set `gaming=true` for its webcam/game layout and
  existing layout detector. Omit `gaming_layout` for automatic detection, or pass the
  user's selected layout and boxes. An installed game-specific detector is chosen with
  `pipeline={"id":"publisher/name"}`; discovery and permissions remain in the app.

## What it will not do

There is no cloud tier, and the user's footage is never uploaded anywhere unless they
publish a clip.

## Publishing

Posting goes through accounts the user connects themselves in Settings: WoopSocial for
scheduled posts (`woopsocial_status`, `schedule_clips_plan`, `schedule_clips_execute`),
Upload-Post for several platforms at once (`uploadpost_status`, `uploadpost_publish`, `uploadpost_result`), and
YouTube on their own Google key (`youtube_status`, `publish_plan`, `publish_plan_execute`).
Nothing posts without the user's clear yes: show the plan first, because posts go to their
real accounts and cannot be taken back.

With several channels of one platform connected, a plan or a post has to say which:
`accounts` as `{"youtube": "channel name"}`, or `{"youtube": "all"}` when the user wants
every one. Left out, it is refused with the list of channels; ask the user which one.
`schedule_clips_plan` names the exact accounts of its plan: pass them to
`schedule_clips_execute` as they are, so the posts go where the plan said.

`clip_posts` tells where a clip (or every clip of a video) was posted, and gives the link
once the post is live. A post can show as published a few minutes before its link is
known; check again then.
