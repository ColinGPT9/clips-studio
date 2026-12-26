---
name: clips-kitty-game-plugin
description: Make a Clips Kitty plugin that finds the best moments of any game or show in a recording, from the first question to a plugin tested on real videos, or repair one that exists. Use when someone says things like "make a Clips Kitty plugin for Valorant", "make a gaming pipeline for my game, like the GTA 6 one", "find the best moments of my Rocket League games automatically", "clip my kills, goals or boss fights by itself", "teach Clips Kitty my game", "my plugin picks the wrong moments", "my plugin misses good clips" or "the game was updated and my plugin finds nothing", or wants to post such a plugin in the Clips Kitty Marketplace. To clip one video with the app as it is, use the clips-kitty skill instead.
license: Apache-2.0
compatibility: For an assistant that can run commands, write files and look at pictures on the person's PC. Needs Python 3.11, Git and FFmpeg (the skill says how to get them), and the internet to install the SDK. Commands are for Windows, with the differences on macOS and Linux.
---

# A Clips Kitty plugin for any game

[Clips Kitty](https://github.com/ColinGPT9/clips-studio) is a free Windows app that turns long
videos and streams into short clips. A plugin is a small Python program that tells it where the
good moments of one game are. The app also calls it a pipeline, and the GTA 6 one is an example.
Clips Kitty does the rest: cutting, framing, captions, posting.

The person knows the game and may never have written code. You do the technical part and use plain
words with them. **The hard part is not the code. It is finding the sign on the screen or in the
sound that is there at every great moment and at no other time.** Most of this skill is about that.

If you read this from the internet, `references/` is beside this file:
`https://raw.githubusercontent.com/ColinGPT9/clips-studio/main/skills/clips-kitty-game-plugin/`
and then the path. Read every page as it is, not a summary.

## 1. Ask four things

Ask all four in one message, and leave out what the person has told you already.

1. **My game or show:** what is it called?
2. **A great moment is when:** what happens, and what do you see or hear then? What should be left out?
3. **My recording on this PC:** which file? Best two, the second from another map or a game that went badly.
4. **Moments in it that I would post:** three to six, each with its time and a few words.

**Two recordings: build with one**, the one with more of their moments. Don't open the other before step
5.8, even when some of their moments are in it: it is the only way to learn how the plugin does on a new video.

When something is missing:

- **No times.** Do steps 2 and 3, look at the pages of step 4, pick up to ten places that look like
  what they described, and ask "would you post this one?" with the time of each. Their yes and no is
  the list. Don't write a finder before you have it: nobody could say whether it works.
- **One recording.** Go on, and say now that the plugin may pick wrong moments in the next video.
- **No recording.** Stop here and ask for one: 20 minutes or more of the game, at 720p or more,
  as they would give it to Clips Kitty. What you remember about the game is not enough.

## 2. Check the tools

```powershell
py -3.11 --version
git --version
ffmpeg -version
ffprobe -version
```

If one is missing, ask before you install it:

```powershell
winget install --id Python.Python.3.11 -e
winget install --id Git.Git -e
winget install --id Gyan.FFmpeg -e
```

FFprobe comes with FFmpeg. A program that was just installed is often not found until the person
closes and reopens you: say so, and what to write then to go on. Besides the SDK you need nothing else:
ask before you install anything more.

**macOS and Linux:** use the system's own installer (`brew install python@3.11 git ffmpeg`, or the
Linux distribution's). Their Python often refuses `pip install`, so make a virtual environment in the
folder that will hold the plugin's folder, never inside it: `python3.11 -m venv sdk`, then
`source sdk/bin/activate`. From then on `python` stands for `py -3.11` in every command here. On
Windows install the SDK without one, so that the person's commands also work in a new terminal.

## 3. Install the SDK and start the plugin

In an empty folder of the person's, which will hold the plugin's folder:

```powershell
py -3.11 -m pip install "clipskitty-sdk[yaml,test] @ git+https://github.com/ColinGPT9/clips-studio#subdirectory=sdk/python"
py -3.11 -m clipskitty_sdk new SHORT-NAME --template blank --publisher your-github-name
```

- **SHORT-NAME** becomes the plugin's id, and later the name of its repository. Choose it for the
  game, such as `quarkbloom-highlights`. Renaming it later is work.
- Leave `your-github-name` as it is until the person wants to post the plugin.
- If it isn't a game, change `category` in `clipskitty.yaml`: a plugin with `category: gaming` is
  offered in Clips Kitty only while Gaming / Reaction is on.

**Now read `AGENTS.md` in the new folder to the end.** It has the rules, every call and every command,
for the SDK that is installed. Where it and this skill differ, it wins.

Keep recordings, pictures and your own trial scripts in a folder beside the plugin, never inside it.

## 4. Find the sign

Do this before you write any of the plugin.

**Look at the whole recording once.** `sheet` writes pages of small pictures, each with its time. Run
it in the folder that holds the plugin's folder, and look at every page. You learn what the normal
game looks like, and where the menus, loading screens, cuts, other maps and the end of a game are:
what will fool you later.

```powershell
py -3.11 -m clipskitty_sdk sheet "C:/Videos/match.mp4" --every 15 --out work/all
```

Half an hour took 20 seconds on our PC and gives five pages. For a stream of hours take `--every 60`.

**Look closely at each of the person's moments** in that recording, from 10 seconds before to 10 seconds after, first
the whole picture, then the part where something changes:

```powershell
py -3.11 -m clipskitty_sdk sheet "C:/Videos/match.mp4" --from 90 --to 110 --every 1 --out work/m1
py -3.11 -m clipskitty_sdk sheet "C:/Videos/match.mp4" --from 90 --to 105 --every 0.5 --region "0,0,1,0.12" --wide 1500 --out work/m1-top
```

**Write a list** for each moment: every number that changed, every banner, icon, bar or colour that
came or went, whether it got loud, and what the game showed by itself right after it, such as a replay,
a slow close-up or a player's card. Keep what is on the list of every moment of one kind. Cross out
what the normal game shows too. Two kinds of moment, such as a goal and a save, may need two signs.

**Try the cheapest first:**

1. A number that the game counts itself, such as kills, goals, money or lives. It is the surest sign.
2. A banner, an icon or a bar at a fixed place, by its colour.
3. A change of the whole picture: dark, bright, a cut.
4. Loudness. Good for lifting a moment the picture has shown, rarely enough alone.
5. Words that are said. Clips Kitty writes them down once the person has added the recording there:
   "Words need a transcript" in the reference below says where the file is, and why a phrase heard once
   is no sign. Install no speech program.
6. The person's own AI model looking at a picture. Slow: only to check a few moments.

[references/signs-by-game.md](references/signs-by-game.md) says where to start for each kind of game,
what fools each sign and which recipe has the code. Read its first part and the part for this game.

**Count before you build.** Run the check for one sign over the whole recording and list every time
it fires. This one looks for a colour; save it beside the plugin's folder as `probe.py`:

```python
import tempfile

from clipskitty_sdk import media, read_job, signals, testing

PLUGIN, VIDEO = "SHORT-NAME", "C:/Videos/match.mp4"

with tempfile.TemporaryDirectory() as folder:
    job = read_job(testing.make_job(folder + "/job", PLUGIN, video=VIDEO))
    seen = [frame.t for frame in media.frames(job, fps=2, region="0.30,0.10,0.40,0.10")
            if signals.colour_share(frame, "e0303a") > 0.5]
for first, last in signals.stretches(seen, min_length=0):
    print(f"{int(first // 60)}:{first % 60:04.1f} for {last - first:.1f} s")
```

- It fires at every moment and nearly nowhere else: that is the sign.
- It fires elsewhere too: look at pictures of three of those places. Is there something that is only
  there at the real ones? If not, throw the sign away. Don't rescue it with a limit that only fits
  this recording.
- It misses some: look at those. Often the number or banner moves when a panel opens, or is covered.
- Nothing you can read marks the moment: tell the person now, and say which kinds you can find.

Reading a long video takes minutes. Read it once, write the readings to a file in your work folder,
and try your rules on that file. Start long commands in the background if yours are cut off after a
time, and give your own FFmpeg commands `-nostdin -y`, or they can wait forever for an answer.

## 5. Build the smallest finder

1. **One sign, one kind of moment**, about 25 lines. AGENTS.md shows two such finders. The
   [signals cookbook](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md)
   has a whole program for each kind of sign: open the one you need, not all.
2. **Run it on the whole recording**: `py -3.11 -m clipskitty_sdk run SHORT-NAME --video "C:/Videos/match.mp4"`.
   The sample video proves only that it starts.
3. **Compare with the person's moments**: found, missed, and how many others.
4. **Look at pictures of every moment it found**, the person's own too: the first seconds, the event, the last ones.
   - Is the reason true? When it names a number, read that number in the picture at that second. When it ties a
     value to an event ("won with 20% life left"), take the value at or before the event: one from after it
     tells another story. Words in it must be said inside the clip and mean what you take them for.
   - Would this person post it? One you would call weak in your last message, leave out or score lowest.
   - Does it show what led to it, end before a cut, and still hold the words or the reaction they described?
5. **Teach it to say no.** For each wrong one, find what is different on the screen and add that check. Run it
   again and compare the two lists: only the wrong one may be gone. Then go through these, also when nothing
   was wrong yet, because this recording may not show them. Give each a test with made-up numbers or a drawn picture:
   - **The place shows something else.** In a menu, behind a webcam or with another character, the box shows
     the game's world, and grass is a green life bar. Ask for something that never changes and is always
     there in the game, by its shape or a line, not by a count of coloured pixels. Ask once, where a look is
     read: without it every reading of that look is `None`, messages and boxes too. Test each reading on a
     picture that has the sign but not the fixed thing.
   - **A cut.** Two things belong together only when no cut lies between them: `board.apart(a, b)` is small, or
     without `counters`, no `media.scene_cuts` between them. The same goes for a value read before or after an event.
   - **Another map.** What is behind a number or icon changes. Compare only the sign itself, and draw it on
     a dark, a light and a busy ground.
   - **A fixed limit**, such as 5,000 coins. Use a share of what the player has at that time. Set a limit near
     the person's own examples, not at the outer edge of what could count, then list what lies just outside it
     and look there. Look also at the ten seconds after each clip: is it still going on?
   - **Covered or unclear.** What can't be read is unknown, never low or zero.
   - **It happened to somebody else.**
6. **Try it where nothing is.** For a colour, a bar or an icon, move the box to three or four other places in the
   same recording, clear of the real one, and run it. It must find nothing there. Run it on
   a video of another game too, if there is one.
7. Then the next kind of moment, one at a time. Keep a list: each kind the person named, the sign that finds
   it, and what is missed when that sign isn't there. Where a kind hangs on words alone, look for a second sign on
   the screen. What still can't be found belongs in `README.md` and in the note under a run
   (`job.finish(notes=...)`), which Clips Kitty shows when the plugin found nothing.
8. **The recording it was not made with.** Run it once, change nothing, look at every clip and
   compare with the person's moments in it. This is the real result. Say in how much of the video the sign could be read, and open five pictures where it couldn't: if
   you can read it there yourself, the reader is wrong, not the video. If you repair something because of this
   recording, it is used up too: say so, and ask for a third. With only one recording, do the five pictures on that.

Finish with `validate` and the tests, as AGENTS.md says, and write what it can't see into `README.md`. Keep its
parts on using and sharing the plugin.

## 6. Tell the person

In plain words, no code, with times as minute:second:

- **Found, missed, wrong:** "I found 4 of your 5 moments. I missed 11:40. I found 6 more: 2:15 ..., with
  the reason for each. Please look at them and tell me which you would not post."
- Which recording it was made with, and what came out on the other one. If there was none, say that
  nobody knows yet how it does on the next video.
- What it can't see, which kinds rest on a single example, and what you only guessed because it is in no recording.
- **At most three questions**, the ones that change the plugin most.
- **How to use it.** In Clips Kitty 3.0.0 or newer: **Marketplace › Browse**, at the bottom **For developers: install a
  pipeline you're writing**, pick the plugin's folder. Then add a video, turn on **Gaming / Reaction**
  and choose the plugin under **Gaming detector**. (A plugin that isn't for a game: turn on
  **Pipeline** and choose it there.) If it uses `counters`, it needs a Clips Kitty newer than 3.0.0;
  if there is none yet, the plugin has to wait for it.
- **How to post it**, also when they didn't ask: anyone can, it is free, and you can go through it with them.
  "Sharing it" in AGENTS.md has the steps,
  [Marketplace publishing](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/marketplace-publishing.md) the rest.

Installing it into their app, pushing it to GitHub and posting it are the person's steps. Do one of
them only when they ask for it.

## Coming back to a plugin

Read its `README.md`, `AGENTS.md` and `src/` first, and run it on a recording you know, so that you
have a list from before your change. Compare that list with the new one after every change.

| They say | Do |
|---|---|
| **It finds wrong moments** | Ask for the times and what is wrong with each. Look at the pictures. Find what they have in common that the good ones don't, and add one check. Lower the score instead when the moment is real but dull. |
| **It misses some** | Ask for the times. Was the sign there? Then it was covered, moved or under a limit: repair the reading. Was it not there? Then this is another kind of moment and needs a sign of its own. |
| **It finds nothing** | Read the note under the run. Then `frame` with the plugin's regions on their video: is the box still around the number or banner? A webcam, a frame around the game or a smaller game window moves everything. |
| **The game was updated** | Measure the regions and colours again on a new recording. Keep the old ones too if old videos should still work. |
| **Another way the game is shown**, such as a broadcast or another screen size | With `counters`, one more `Layout`. Else a second set of regions, and use the one whose fixed part of the display is there. Test both kinds of video. |
| **A second game** | A plugin of its own, from step 1. Take the reading code along if the second game shows the same kind of number, not the rules. |

Before a new version is posted, raise `version` in `clipskitty.yaml` and add a line to `CHANGELOG.md`.

## Read when you need it

- [references/two-real-plugins.md](references/two-real-plugins.md): how the League of Legends and GTA 6
  plugins chose their signs, what fooled them and how good they are. Read it when you choose between signs.
- [Troubleshooting](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/troubleshooting.md): when `run`, `validate` or `counters` says something you don't understand.
- [Your first game pipeline](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/first-game-pipeline.md): the whole way for a person who wants to do it by hand.
