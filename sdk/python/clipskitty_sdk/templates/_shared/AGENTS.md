# @@NAME@@: notes for AI coding assistants

This folder is a plugin for [Clips Kitty](https://github.com/ColinGPT9/clips-studio), a free desktop app that turns long videos and streams into short clips. A plugin does one part of that: it finds the moments worth a clip, or it rates, describes or suggests edits for moments found before it. Clips Kitty does the rest: downloading, writing down what is said, cutting, framing, captions and posting. Don't build any of that here.

It was started from the SDK's `@@TEMPLATE@@` template. Read `clipskitty.yaml` and `src/main.py` first. Anything about Quarkbloom Arena in them is a made-up game: replace it.

Commands are written for Windows (`py -m clipskitty_sdk`). Where `py` starts another Python than @@PYTHON@@, write `py -@@PYTHON@@ -m`. On macOS and Linux it is `python -m`. Run them in this folder.

## Start with the person

They know the game or the show; you know the code. Ask for what you don't have yet:

- which game, sport or show, and which moments are worth a clip
- a recording of it on this PC, and a second one for the last check, best another map or a game that went badly. Build with one and don't open the other before step 6. If there is only one, say now that the plugin may pick wrong moments in the next video, and go on
- a few of those moments, with their times

Then measure on the recording. Don't go by what you remember about the game.

1. Look at the whole recording as pages of small pictures with their times, `py -m clipskitty_sdk sheet "C:/Videos/match.mp4" --out ../sheet`, then at the seconds around each moment (`--from 85 --to 100 --every 1`). `py -m clipskitty_sdk frame "C:/Videos/match.mp4" --at 95 --region "0.30,0.10,0.40,0.10" --out ../frame.png` is one picture in full size with a box around a part of the screen: left, top, width and height, from 0 to 1.
2. Find a sign that is there every time and at no other time: a banner, an icon, a colour, a number that goes up, a crowd that gets loud, a word that is said.
3. Write the smallest check for that sign and run it on the whole recording: `py -m clipskitty_sdk run . --video "C:/Videos/match.mp4"`.
4. Teach it to say no. A recording also holds menus, loading screens, cuts and other maps.
   - Count a sign only in a look where something that never changes is there too: the edge of the bar, an icon, a name. Ask for it once, where a look is read: without it every reading of that look is `None`, messages and boxes too. A shape or a line will do, a count of coloured pixels won't: when the display is gone, grass is a green life bar.
   - Two things belong together only when no cut lies between them: a small `board.apart(a, b)`, never `b - a`; without `counters`, no `media.scene_cuts` between them. The same goes for a value read around an event, and for a reason take the one at or before the event, not after it.
   - What is behind a number or icon changes with the map. Compare only the sign itself, and test it on a dark, a light and a busy ground.
   - When you can't read what you need to be sure, leave the moment out.
5. Compare with the person's moments, and look at pictures of every one you found. Is its reason true? A number in it has to be the one in the picture at that second. Tell them how many were right, missed and wrong, with the times.
6. Run it on the second recording without changing anything. Say in how much of it the sign could be read, and open five pictures where it couldn't: if you can read it there, the reader is wrong, not the video. Those numbers are the honest result: put them in `README.md`, with what the plugin can't see. With only one recording, there is no such result yet: say that there and in your last message.

A kind of moment that is in no recording is a guess. Say so in the `description` in `clipskitty.yaml` too. Score it by how much the person wants it, but not above their best examples.

## Rules

- **Python @@PYTHON@@ with its standard library and `clipskitty_sdk`, nothing else.** Clips Kitty runs the plugin on its own Python, and packages can't be added to it. So no OpenCV, NumPy, OCR or anything from pip. Import `clipskitty_sdk` at the top of the file. Your own modules go in `src/`.
- Read the video with `clipskitty_sdk.media`, or start FFmpeg from the path in `job.tools.ffmpeg`. Plain `ffmpeg` isn't there on a creator's PC.
- Go through the video once, with few frames a second and only the part of the screen you need. An hour of video should take minutes. A run is stopped after `run.timeout_minutes` in `clipskitty.yaml` (60 for finding moments when it isn't set).
- Ask only for the permissions the code uses: creators see each one before they install. Stay off the internet unless the plugin can't work without it. If it can't, `clipskitty.yaml` has to say where it connects and what it sends.
- It has to work with no setting changed. Keep settings few, and write each `title` so a creator understands it.
- Give every moment a short `reason` that says what was seen, and a `score`: when a creator asks for five clips, Clips Kitty keeps the five best. For a game's plugin (`category: gaming`), moments under the creator's minimum score, 55 at first, are left out, and the creator's AI model may take up to 10 off: 65 or more is safe.
- Measure big and small against what the player has at that time, such as half of the money or a third of the lives, not with a fixed number from one recording.
- Look at how a game ends. A won or lost screen often covers the numbers, so it needs a sign of its own. If you can't find one, say so in `README.md` and to the person.
- Finding nothing is a fine answer. Never fill up with guesses.
- When less than half of the video could be read, or nothing for ten minutes on end, say so in the note, with the times: "The score couldn't be read from 34:30 to 44:40, so moments may be missing."
- When the plugin can't go on, call `job.fail` with a sentence the creator can do something with.
- Write files only in `job.output_dir`, and open text files with `encoding="utf-8"`. Keep recordings, pictures and virtual environments outside this folder. Clips Kitty copies everything in it when it installs the plugin. Leave `TEMPLATE-LICENSE.txt` as it is.

## How a finder is built

Signs become times, times become stretches, stretches become moments. This one finds the red banner in the SDK's sample video:

```python
from clipskitty_sdk import media, run, signals

BANNER = media.Region(0.30, 0.10, 0.40, 0.10)  # left, top, width, height


def main(job):
    job.progress(0.1, "Looking for the banner")
    seen = [frame.t for frame in media.frames(job, fps=4, region=BANNER)
            if signals.colour_share(frame, "e0303a") >= 0.5]
    for first, last in signals.stretches(seen):
        start, end = signals.around(job, first, last)
        job.add_range(start, end, label="quark_burst", reason=f"the banner shows at {first:.0f} s")
    job.finish(notes=f"The banner shows {len(job.ranges)} time(s).")


if __name__ == "__main__":
    run(main)
```

List each `label` under `events` in `clipskitty.yaml`.

## When the game shows a score and a clock

Use `counters`, not your own digit reading: it gives the time of every change of a number such as kills, goals or laps. It needs a clock that counts up and numbers that only go up. It can't read a countdown. For money or lives, start from the recipe for [a number without a clock](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#a-number-without-a-clock), for a life bar from [how full a bar is](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#how-full-a-bar-is). Both say when not to believe what you read.

Measure first, on a recording where the game fills the picture, with `frame --region`: the clock's box exactly around its text (`12:34`), and a number's box with room for one more digit and nothing else in it. This one works on the SDK's drawn scoreboard; put your game's regions in (`numbers={"home": "...", "away": "..."}` is two single numbers):

```python
from clipskitty_sdk import counters, run, signals

MY_GAME = counters.Layout("your own view", clock="0.7067,0.0230,0.0248,0.0108",
                          numbers={"kills/deaths/assists": "0.6533,0.0200,0.0492,0.0163"})


def main(job):
    board = counters.read(job, [MY_GAME])
    for kills in board.runs("kills", gap=10):
        if kills.count >= 2 and not kills.hidden:  # hidden: covered or cut out, so nobody saw when
            start, end = signals.around(job, kills.start, kills.end, lead=8, tail=5, keep="end")
            job.add_range(start, end, score=min(100, 60 + 10 * kills.count), label="multikill",
                          reason=f"{kills.count} kills from {kills.start:g} to {kills.end:g} s")
    job.finish(notes=board.why)  # what couldn't be read, in a sentence for the creator


if __name__ == "__main__":
    run(main)
```

`counters` comes with the first Clips Kitty after 3.0.0: before the plugin is posted, set `requires` in `clipskitty.yaml` to `{clips_kitty: ">3.0.0", plugin_api: 1}`. When nothing is found, read `board.why`. The [recipe](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#read-a-score-or-another-number-on-the-screen) says what to check then, and how to test it in `tests/` with `testing.counter_video`, without a recording.

## What the SDK gives you

```python
media.probe(job)                                            # width, height, fps, duration
media.frames(job, fps=4, region=None, size=(32, 8))         # one frame at a time: t, width, height, rgb, pixel(x, y)
media.jpeg(job, t, max_side=896)                            # a picture, for local_model.ask
media.loudness(job)                                         # one value for each second, in LUFS
media.scene_cuts(job, threshold=0.3)                        # the times the picture changes

signals.colour_share(frame, colour="e0303a", tolerance=60)  # how much of the frame is that colour, 0 to 1
signals.brightness(frame)                                   # 0 to 255
signals.difference(a, b)                                    # how different two frames are, 0 to 255
signals.spikes(values, louder_by=6.0, window=30)            # the positions that stand out from what is around them
signals.stretches(times, gap=1.0, min_length=0.5)           # times joined into (first, last)
signals.merge(ranges, gap=2.0)                              # ranges joined where they are close
signals.around(job, start, end, lead=6.0, tail=3.0, keep="start")  # (start, end), fitted to the clip length the creator chose

counters.Layout(name, clock, numbers)                       # where a view of the game shows them
counters.read(job, layouts, fps=2, progress=(0.0, 0.8))     # a Board; layouts is a list
board.found, board.layout, board.why, board.until, board.changes, board.games, board.seen
board.runs(name, gap)                                       # changes close together: start, end, count, hidden, times; name can be ("blue", "red"), both teams' kills in one fight
board.apart(a, b)                                           # seconds of the game between two times, with what was cut out between them
board.value(name, t)                                        # what a number stood at when it was last read, or None
board.clock(t)                                              # the game's clock in seconds, or None

text.said(job, words)                                       # each time a word is said: (start, end, word)
text.hits(job, moment, words)                               # the words said during a moment
text.words_of(setting)                                      # "ace, clutch" as a list

local_model.can_see(job)                                    # can the creator's own AI model look at pictures?
local_model.ask(job, prompt, images=(), json=False, timeout=120)

job.settings, job.video, job.transcript, job.limits, job.focus, job.moments, job.ranges
job.progress(fraction, message="")
job.log(message)
job.add_range(start, end, score=None, label="", title="", reason="")
job.rate(m, score, reason="")                               # these three are for moments found before this plugin
job.understand(m, text)
job.suggest_edit(m)
job.fail(message, code=1)
job.finish(notes="")
```

`size=None` keeps a region's full size, for anything finer than a colour. `text` needs `transcript` in `inputs` and `transcript.read` in `permissions`; `local_model` needs `ollama`. A model is slow: use it to check a few moments, never to go through the whole video.

## Commands

| Command | What it does |
|---|---|
| `py -m clipskitty_sdk sheet "C:/Videos/match.mp4" --every 15 --out ../sheet` | Pages of small pictures, each with its time. `--region` shows a part of the screen, `--wide 1500` makes it readable. |
| `py -m clipskitty_sdk validate .` | Checks `clipskitty.yaml` and the code as Clips Kitty does. Run it after every change. |
| `py -m clipskitty_sdk run . --sample` | Runs the plugin on a 40-second test video: a red banner and a loud sound from 22 to 27 s, and the words "quark burst". |
| `py -m clipskitty_sdk run . --video "C:/Videos/match.mp4" --set "name=value"` | Runs it on a recording as Clips Kitty would, and prints each moment with its reason. |
| `py -m pytest -q` | Runs the plugin's tests. |
| `py -m clipskitty_sdk install .` | Puts it into the Clips Kitty that is open on this PC. It asks before it installs, so let the person run it. |

If `clipskitty_sdk` is missing: `py -m pip install "clipskitty-sdk[yaml,test] @ git+https://github.com/ColinGPT9/clips-studio#subdirectory=sdk/python"`. FFmpeg has to be on `PATH` too. If you put the SDK in a virtual environment, give the person commands that work in a new terminal.

Once the plugin is for a real game, the sample video no longer has anything for it to find. Change `tests/test_main.py` with it: draw what your game shows with FFmpeg, or give your functions made-up numbers, so the tests run on GitHub without anyone's recordings.

## Sharing it

Anyone can post a plugin in Clips Kitty's Marketplace. This is the person's step: don't push, post or open a pull request unless they ask.

1. They put their GitHub name in place of `your-github-name` in `clipskitty.yaml`, `README.md` and `LICENSE`, and make an empty public repository on GitHub with this folder's name. Then, in this folder:

   ```powershell
   git init -b main
   git add .
   git commit -m "First version"
   git remote add origin ADDRESS-OF-THE-REPOSITORY
   git push -u origin main
   ```

   Uploading the files on GitHub's page is not enough: `listing` reads this folder's git repository. If `git commit` asks who they are, it prints the two lines to run. The e-mail address given there is public; GitHub has one that hides theirs, under Settings, Emails. The first `git push` usually opens a page to sign in to GitHub.
2. In the folder above this one: `py -m clipskitty_sdk listing FOLDER --section gaming/generic --open` writes the listing and opens the page to post it on.

Before each new version, raise `version` in `clipskitty.yaml` and add a line to `CHANGELOG.md`.

## More

[The skill for game plugins](https://github.com/ColinGPT9/clips-studio/blob/main/skills/clips-kitty-game-plugin/SKILL.md): how to find the sign, and what to do when the plugin picks wrong moments, misses some or stops working after a game's update. Read it before a bigger change. [Signals cookbook](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md): a recipe for each kind of sign. [Your first game pipeline](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/first-game-pipeline.md): the whole way, step by step. [SDK](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/sdk.md) and [Plugin manifest](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/plugin-manifest.md): every call and every field. [Steps](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/steps.md): plugins that rate, describe or suggest edits. [Marketplace publishing](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/marketplace-publishing.md): posting it.
