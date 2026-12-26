# Signals cookbook

Small recipes for reading a game's video: what is on one part of the screen, what the score or another number says, how full a bar is, how bright or loud it is, where the scenes cut, what is said, and what the creator's local model sees. Each recipe is a whole `src/main.py` that runs as written, and each says what it found on the SDK's sample video, how long that took, and how it fails.

> Clips Kitty 2.1.0 is the first release that runs plugins, and it comes with SDK 1.3.0.

Every recipe here **needs SDK 1.2.0**, which added `media`, `signals`, `text` and `local_model` ([changelog](../../sdk/python/CHANGELOG.md)). Only [reading a score](#read-a-score-or-another-number-on-the-screen) needs SDK 1.4.0, which comes with the next Clips Kitty release.

**To try one:** make a plugin with `py -m clipskitty_sdk new my-recipe --template blank` (bash: `python -m clipskitty_sdk new my-recipe --template blank`), put the recipe in its `src/main.py`, set the `inputs`, `outputs` and `permissions` lines in its `clipskitty.yaml` to the recipe's, and run it with `run my-recipe --sample`. [Your first game pipeline](first-game-pipeline.md) walks through a whole plugin.

**The sample video** is 40 seconds of 640x360: a red banner at the top (the region `0.30,0.10,0.40,0.10`) and a white square in the top right corner from 22 to 27 s, a loud sound from 22 to 27 s, scene cuts at 10, 20 and 30 s, and a transcript that says "quark burst" from 21 to 26 s. `python -m clipskitty_sdk sample sample.mp4` writes it.

**The costs** were measured on the sample, on the Linux PC these pages were checked on, with FFmpeg 6.1.1 (reading a score, a number or a bar: on a Windows PC). They grow with the length of the video.

**A recording holds more than the game.** There are menus, loading screens, cuts, other maps and things that cover the screen in it, and any of them can look like your sign. The recipes are short, so most of them don't check for that. In your plugin, count a sign only while something the game always shows during play is on the screen too, and leave a moment out when you can't be sure.

**The rules every recipe keeps.** It imports only the standard library and `clipskitty_sdk`, at the top of the file. Clips Kitty runs plugins on its own Python, which has nothing else. From SDK 1.2.0 on, a plugin that imports a module the SDK of the Clips Kitty running it doesn't have stops as soon as it starts, with "This pipeline needs a newer version of Clips Kitty. Update Clips Kitty, or ask the pipeline's developer which version it needs." Its error lines are plain sentences, because creators see them.

## A region's frames

`media.frames` reads one part of the screen, a few times a second, each frame shrunk to a few pixels, which keeps it quick. A region is four numbers from 0 to 1: left, top, width and height, as parts of the frame, so it fits a recording of any size. `python -m clipskitty_sdk frame VIDEO --at SECONDS --region "..."` draws one on a frame, to measure your own.

```yaml
inputs: [video]
outputs: [ranges]
permissions: [video.read, ffmpeg]
```

```python
from clipskitty_sdk import media, run

BANNER = media.Region.parse("0.30,0.10,0.40,0.10")  # left, top, width, height, as fractions of the frame


def main(job):
    red = 0
    for frame in media.frames(job, fps=4, region=BANNER):  # 4 a second, each shrunk to 32x8 pixels
        r, g, b = frame.pixel(16, 4)  # the middle of the region
        if r > 180 and g < 100 and b < 100:
            red += 1
    job.finish(notes=f"The middle of the banner's part of the screen is red in {red} frames.")


if __name__ == "__main__":
    run(main)
```

- **Needs:** SDK 1.2.0; `video` in `inputs`, and `video.read` and `ffmpeg` in `permissions`.
- **On the sample:** "The middle of the banner's part of the screen is red in 20 frames." (22.0 to 26.75 s, 4 a second.)
- **Cost:** 0.35 s.
- **How it fails:** a stream that moves the game (a webcam over it, the game shown smaller) puts something else in the region. Without `ffmpeg` or `video.read` in the permissions, the run stops with "This pipeline needs FFmpeg: add ffmpeg to permissions in clipskitty.yaml" or "This pipeline needs the video: add video.read to permissions in clipskitty.yaml". A video FFmpeg can't read stops it with FFmpeg's last line.
- Each `Frame` has `t` (seconds), `width`, `height`, `rgb` (3 bytes a pixel, row by row) and `pixel(x, y)`. `size=None` keeps the full size, which is much slower.

## A colour share

`signals.colour_share` says how much of a frame, from 0 to 1, is one colour. `signals.stretches` joins the times it shows into (first, last) stretches, and `signals.around` puts a lead-in and a tail around each one and fits it to the clip lengths the creator chose.

```yaml
inputs: [video]
outputs: [ranges]
permissions: [video.read, ffmpeg]
```

```python
from clipskitty_sdk import media, run, signals

BANNER = media.Region.parse("0.30,0.10,0.40,0.10")


def main(job):
    shows = [frame.t for frame in media.frames(job, fps=4, region=BANNER)
             if signals.colour_share(frame, "e0303a") > 0.5]  # most of the region is the banner's red
    for start, end in signals.stretches(shows):  # (first, last) time of each stretch it shows
        job.add_range(*signals.around(job, start, end), label="banner",
                      reason=f"the banner shows from {start:g} to {end:g} s")


if __name__ == "__main__":
    run(main)
```

- **Needs:** SDK 1.2.0; `video` in `inputs`, and `video.read` and `ffmpeg` in `permissions`.
- **On the sample:** one moment, 16.0 to 29.75 s, "the banner shows from 22 to 26.75 s".
- **Cost:** 0.35 s.
- **How it fails:** anything else of that colour in the region counts as the banner. A colour is a match when each of red, green and blue is within `tolerance` (60 by default, out of 255) of it, so a wide tolerance also matches nearby colours. A banner that fades in is seen late.

## A brightness change

`signals.brightness` is how bright a frame is, from 0 (black) to 255 (white). A big jump from one frame to the next is a flash, a cut to a brighter or darker scene, or a menu opening.

```yaml
inputs: [video]
outputs: [ranges]
permissions: [video.read, ffmpeg]
```

```python
from clipskitty_sdk import media, run, signals


def main(job):
    before = None
    for frame in media.frames(job, fps=2, size=(16, 9)):  # the whole screen, shrunk
        now = signals.brightness(frame)  # 0 (black) to 255 (white)
        if before is not None and abs(now - before) > 60:
            job.add_range(*signals.around(job, frame.t, frame.t), label="flash",
                          reason=f"the screen's brightness jumps from {before:.0f} to {now:.0f}")
        before = now


if __name__ == "__main__":
    run(main)
```

- **Needs:** SDK 1.2.0; `video` in `inputs`, and `video.read` and `ffmpeg` in `permissions`.
- **On the sample:** three moments, 4.0 to 14.0, 14.0 to 24.0 and 24.0 to 34.0 s, where the background changes at 10, 20 and 30 s ("the screen's brightness jumps from 53 to 208", then 208 to 90, then 90 to 220). Each is as long as the shortest clip the job allows, 10 seconds.
- **Cost:** 0.35 s.
- **How it fails:** it can't tell a flash from a cut, a fade to black or a menu: any change of brightness looks the same. `signals.difference(a, b)` compares two frames colour by colour (0 to 255), for changes that keep the brightness.

## An icon by colour at a fixed spot

A HUD icon that lights up, at the same place every time, is a small region and a colour. Shrink it less (`size=(8, 8)`) and ask for nearly all of it.

```yaml
inputs: [video]
outputs: [ranges]
permissions: [video.read, ffmpeg]
```

```python
from clipskitty_sdk import media, run, signals

ICON = media.Region.parse("0.92,0.05,0.05,0.09")  # the top right corner


def main(job):
    shown = [frame.t for frame in media.frames(job, fps=2, region=ICON, size=(8, 8))
             if signals.colour_share(frame, "ffffff", tolerance=30) > 0.8]  # nearly all of it white
    for start, end in signals.stretches(shown, gap=0.5):
        job.add_range(*signals.around(job, start, end), label="icon",
                      reason=f"the white icon shows from {start:g} to {end:g} s")


if __name__ == "__main__":
    run(main)
```

- **Needs:** SDK 1.2.0; `video` in `inputs`, and `video.read` and `ffmpeg` in `permissions`.
- **On the sample:** one moment, 16.0 to 29.5 s, "the white icon shows from 22 to 26.5 s" (2 frames a second).
- **Cost:** 0.33 s.
- **How it fails:** a background close to the icon's colour counts as the icon. With the default tolerance of 60, the sample's light grey (`d0d0d0`, from 10 to 20 s) would count as white, which is why this recipe uses 30. The spot moves when a game's HUD is scaled, or the stream's layout changes.

## Read a score or another number on the screen

Many games write what happens on the screen, as a number: a shooter's kills, a football game's goals, the lap in a racing game. When that number goes up, something happened, whether or not anybody said a word or got loud. `counters.read` reads such numbers beside the game's clock and gives you the time of every change. It learns how the digits look from the clock itself, whose last digit counts 0 to 9 every ten seconds. So there is no font to install, no AI model and nothing to download.

**What the game needs:** a clock that counts up (`12:34`) and stays on screen, and a number in the same lettering that only goes up during a game.

**Try it without a game first.** Save this as `board.py` in the folder that holds your plugin's folder, not inside it, and run it with `py board.py` (bash: `python board.py`). It draws `scoreboard.mp4`, two minutes of a made-up scoreboard: three kills at 20, 27 and 34 seconds, a death at 70 and one more kill at 90.

```python
from clipskitty_sdk import testing

testing.counter_video(".", [(20, "kills"), (27, "kills"), (34, "kills"), (70, "deaths"), (90, "kills")])
```

**Measure the clock and the number.** `frame` draws a box on one frame of the video. Open the picture, move the box and run it again until it fits. PowerShell:

```powershell
py -m clipskitty_sdk frame scoreboard.mp4 --at 30 --region "0.7067,0.0230,0.0248,0.0108" --out clock.png
py -m clipskitty_sdk frame scoreboard.mp4 --at 30 --region "0.6533,0.0200,0.0492,0.0163" --out kills.png
```

bash:

```bash
python -m clipskitty_sdk frame scoreboard.mp4 --at 30 --region "0.7067,0.0230,0.0248,0.0108" --out clock.png
python -m clipskitty_sdk frame scoreboard.mp4 --at 30 --region "0.6533,0.0200,0.0492,0.0163" --out kills.png
```

- **The clock:** the box fits the text exactly, from the first digit to the last.
- **A number:** leave room for one more digit than it will ever have (three for a score that can reach 25; with slashes, one more for each number), and make the box at most twice as high as the digits. Nothing else may be in the box: no icon, no name, no other number.
- **To get the four numbers from pixels:** divide the left edge and the width by the picture's width, and the top edge and the height by its height. Take a recording where the game fills a 16:9 picture. On 1920x1080, a clock that starts 1357 pixels from the left and is 48 wide has `0.7068` and `0.0250`.

**The plugin:**

```yaml
inputs: [video]
outputs: [ranges]
permissions: [video.read, ffmpeg]
```

```python
from clipskitty_sdk import counters, run, signals

MY_GAME = counters.Layout("your own view", clock="0.7067,0.0230,0.0248,0.0108",
                          numbers={"kills/deaths/assists": "0.6533,0.0200,0.0492,0.0163"})


def main(job):
    board = counters.read(job, [MY_GAME])
    for kills in board.runs("kills", gap=10):  # each kill no more than 10 seconds after the one before
        if kills.count >= 2 and not kills.hidden:  # hidden: nobody saw when they were made
            start, end = signals.around(job, kills.start, kills.end, lead=8, tail=5, keep="end")
            job.add_range(start, end, score=min(100, 60 + 10 * kills.count), label="multikill",
                          reason=f"{kills.count} kills from {kills.start:g} to {kills.end:g} s")
    job.finish(notes=board.why)


if __name__ == "__main__":
    run(main)
```

Run it on the drawn board with `py -m clipskitty_sdk run my-recipe --video scoreboard.mp4` (bash: `python -m clipskitty_sdk run my-recipe --video scoreboard.mp4`), then on your own recording with your own regions.

**For another game,** change the names in `numbers` and what counts as a moment:

| Game | `numbers` | What makes a moment |
|---|---|---|
| A shooter | `{"kills/deaths/assists": "..."}`, or `{"kills": "..."}` | `board.runs("kills", gap=10)` with a `count` of 2 or more, as above |
| A football game | `{"home": "...", "away": "..."}`, a region for each team's score | every goal: each `c` in `board.changes` that isn't `c.hidden`, from `c.t - 15` to `c.t + 8` |
| A game of two teams | `{"blue": "...", "red": "..."}`, a region for each team's kills | a big fight: `board.runs(("blue", "red"), gap=13)` with a `count` of 5 or more |
| A racing game | `{"lap/laps": "..."}` for `LAP 3/12`, with only `3/12` in the region | the last lap begins at the `t` of the last change of `"lap"` |

**In a video with cuts,** two changes a few seconds apart can be minutes of the game apart. `board.runs` knows that. When you compare two times yourself, such as a kill and a death, ask `board.apart(a, b)`, not `b - a`.

**To test it,** put what turns a board into moments in a function of its own, such as `find(job, board)`. A test draws a board with `video = testing.counter_video(tmp_path, [(20, "kills"), (27, "kills")])`, makes a job with `job = read_job(testing.make_job(tmp_path / "job", PLUGIN, video=video))`, gives your function `counters.read(job, [testing.COUNTER_LAYOUT])`, and looks at `job.ranges`, a list of `{"start": ..., "end": ...}`.

A game that looks different in a broadcast than on a player's own screen gets a `Layout` for each: `counters.read(job, [OWN_VIEW, BROADCAST])` uses the one it finds, and `board.layout` says which.

- **Needs:** SDK 1.4.0, which comes with the next Clips Kitty release; `video` in `inputs`, and `video.read` and `ffmpeg` in `permissions`. Before you post the plugin, set `requires` in `clipskitty.yaml` to `{clips_kitty: ">3.0.0", plugin_api: 1}`, so that nobody installs it into a Clips Kitty that can't run it ([Versioning](versioning.md#which-release-runs-plugins)).
- **On the sample:** nothing. The SDK's sample video has no scoreboard, and the plugin's note says "The video is too small to read (360p; 720p or more works)". On `scoreboard.mp4`: one moment, 12.0 to 39.0 s, "3 kills from 20 to 34 s", with the score 90. The kill at 90 s stands alone, so it gives none.
- **Cost:** about 10 s on the two minutes of `scoreboard.mp4`. On four real recordings of one game at 1080p, an hour of video took 2.5 to 5 minutes, and up to a minute more when the score had to be looked for; the PC was busy with other work.
- **What works best:** the game fills a 1080p picture, or a window at least three quarters as wide in it, wherever the window is. Tried on one game so far: in two long recordings of players' own screens it gave the changes that were in view to within a second, checked against the pictures. The same two at 720p were read as well.
- **When nothing is found,** `board.found` is `False` and `board.why` says the reason in a sentence a creator can read, so pass it on, as the recipe does. Then look at the clock's box again: is it exactly around the text, at a second where the game runs? Then at the number's: is there room for one more digit, and nothing else inside? [Troubleshooting](troubleshooting.md#reading-a-score) has every sentence and what to do. When only some numbers can't be read, `found` is `True` and `why` names them.
- **How it fails:** it can't read a game without a clock, a clock that counts down (many shooters' round timers do), or numbers that go down, such as health, money or lives ([the next recipe](#a-number-without-a-clock) is for those). Small pictures are not promised: under 720p mostly nothing is found, and a co-stream or a broadcast shown in part of the picture, or at 720p, may be read in part or not at all. A score that a scene change moves to another place isn't followed. A video cut into pieces under about 10 seconds mostly can't be read. A look that isn't clear is left out, not guessed, so a change can come a few seconds late or be missing, and in a small broadcast `why` doesn't always say so.

## A number without a clock

Money, lives, health: `counters` needs a clock and a number that only goes up. These go down too, and often stand alone. This recipe reads such a number with the digits you show it once, and finds the moments where at least half of it goes at once: a huge purchase, a life bar that almost empties.

Most of the work is knowing when **not** to believe the number:

- **A sign that isn't sure makes the whole number unknown.** A covered digit turns 1,031,424 into 1,031. A hole where a digit should be, a shape that is like no digit or like two of them, or commas in the wrong place, and the look is thrown away.
- **A fall has to last.** When the number is back within 5 seconds, something covered a digit.
- **Nothing is compared across a cut**, or across more than a second without the number. After a cut it may be another game, another map or a menu.
- **A low number that shows only once** is kept when the picture changes right after it, because a lost game often ends that way. It gets a lower score. Anywhere else it is left out.
- **Big and small are measured against what the player has at that time**, not with a fixed number from one recording.
- **Only the digit itself is compared**, cut out from what is behind it. A picture of the whole box, map and all, fails on the next map.

**Try it without a game first.** Save this as `purse.py` in the folder that holds your plugin's folder, not inside it, and run it with `py purse.py` (bash: `python purse.py`). It draws `purse.mp4`, a minute of a made-up game's money: a big purchase at 12 seconds, a covered number from 20 to 22, a cut to another map at 30, and nearly everything lost at 44, half a second before the game is over.

```python
import subprocess

FONT = {"0": "75557", "1": "26227", "2": "71747", "3": "71717", "4": "55711", "5": "74717", "6": "74757",
        "7": "71111", "8": "75757", "9": "75717", ",": "00022"}  # five rows of three dots, as bits


def purse(t):
    """The made-up game at t seconds: the number it shows ("" for none) and its background."""
    if t < 12:
        return f"{48200 + 13 * int(t):,}", (20, 30, 40)
    if t < 30:
        text = f"{9350 + 13 * int(t):,}"  # a big purchase
        return text[:1] if 20 <= t < 22 else text, (20, 30, 40)  # for two seconds something covers its end
    if t < 44:
        return f"{560 + 13 * int(t):,}", (90, 120, 100)  # the video was cut: another map
    return ("85" if t < 44.5 else ""), ((90, 120, 100) if t < 44.5 else (0, 0, 0))  # all gone, and the game is over


ffmpeg = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
                           "-s", "320x180", "-r", "4", "-i", "-", "-vf", "scale=1280:720:flags=neighbor",
                           "-pix_fmt", "yuv420p", "purse.mp4"], stdin=subprocess.PIPE)
for n in range(4 * 60):
    text, background = purse(n / 4)
    picture = bytearray(bytes(background) * (320 * 180))
    for i, sign in enumerate(text):
        for y in range(10):
            for x in range(6):
                if int(FONT[sign][y // 2]) & 4 >> x // 2:
                    at = ((12 + y) * 320 + 20 + 8 * i + x) * 3
                    picture[at:at + 3] = b"\xff\xff\xff"
    ffmpeg.stdin.write(picture)
ffmpeg.stdin.close()
ffmpeg.wait()
```

**The plugin:**

```yaml
inputs: [video]
outputs: [ranges]
permissions: [video.read, ffmpeg]
```

```python
import re
import statistics

from clipskitty_sdk import media, run, signals

NUMBER = media.Region.parse("0.05,0.05,0.20,0.09")  # around the number, with room for its longest value
SIZE = (240, 60)  # each look is made this big, so a digit is as high in every recording
WHITE = 170  # red, green and blue of the lettering are all above this
WRITTEN = r"0|[1-9]\d{0,2}(,\d{3})*"  # as the game writes it, 9,350. Without commas it is r"0|[1-9]\d*"
SHARE = 0.5  # a fall counts when at least this much of what the player had is gone
DIGITS = {  # printed by learn.py, for the drawn video
    "0": "9999897369970599705997059971699999955555",
    "1": "0393056930999300393003930149419999955555",
    "2": "9999933369000499999997111971119999955555",
    "3": "9999933369000499999911159111599999955555",
    "4": "9604996049960499999911159000490004955555",
    "5": "9999897333970009999911169111699999955555",
    "6": "9999998333960009999997159971599999955555",
    "7": "9999933369000490004900049000490004955555",
    "8": "9999998369960499999997159971599999955555",
    "9": "9999998369960499999911159111599999955555",
}


def shapes(frame):
    """The white shapes in the box from left to right: left, right, top and bottom edge, and the shape's (x, y)."""
    wide, rgb, out = frame.width, frame.rgb, []
    white = {(i % wide, i // wide) for i, dot in enumerate(zip(rgb[0::3], rgb[1::3], rgb[2::3])) if min(dot) > WHITE}
    while white:
        shape, edge = set(), [white.pop()]
        while edge:
            x, y = edge.pop()
            shape.add((x, y))
            near = {(x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)} & white
            white -= near
            edge += near
        xs, ys = {x for x, _ in shape}, {y for _, y in shape}
        out.append((min(xs), max(xs) + 1, min(ys), max(ys) + 1, shape))
    return sorted(out, key=lambda s: s[:2])


def signs(frame):
    """The number's signs from left to right: "," or a digit's look, or "?" for what can't be told."""
    found = shapes(frame)
    big = [s for s in found if s[3] - s[2] > 0.4 * frame.height and s[2] > 0 and s[3] < frame.height]
    if not big:
        return []
    top, bottom = (statistics.median_low(s[n] for s in big) for n in (2, 3))  # the line the digits stand on
    tall = bottom - top
    out, end, touched = [], None, False
    for x0, x1, y0, y1, shape in found:
        gap = 0 if end is None else (x0 - end) / tall
        if abs(y0 - top) < 0.15 * tall and abs(y1 - bottom) < 0.15 * tall and 0 < x0 and x1 < frame.width:
            hole = gap > 0.6  # room for a digit that something covers
            out += ["?"] * hole + [look(x0, x1, y0, y1, shape) if x1 - x0 < 0.95 * tall else "?"]
            end, touched = x1, False
        elif end is None or not -0.05 < gap < 0.45 or y1 - y0 < 0.2 * tall or x1 - x0 < 0.1 * tall:
            continue  # before the number, away from it, or a speck
        elif y0 > top + 0.5 * tall and y1 > bottom - 0.1 * tall:
            out.append(",")
            end = x1
        elif y1 - y0 > 0.5 * tall:
            touched = True
    return out + ["?"] * touched  # the last one may be a digit that something bright touches


def look(x0, x1, y0, y1, shape):
    """A digit as 5 x 7 cells, each from 0 (empty) to 9 (full), and how wide it is for its height."""
    out = ""
    for r in range(7):
        ys = range(y0 + (y1 - y0) * r // 7, y0 + (y1 - y0) * (r + 1) // 7)
        for c in range(5):
            xs = range(x0 + (x1 - x0) * c // 5, x0 + (x1 - x0) * (c + 1) // 5)
            out += str(sum((x, y) in shape for y in ys for x in xs) * 9 // max(1, len(xs) * len(ys)))
    return out + str((x1 - x0) * 9 // (y1 - y0)) * 5


def number(frame):
    """The number in the box, or None when one of its signs isn't sure."""
    text = ""
    for sign in signs(frame):
        if len(sign) > 1:
            far = sorted((sum(abs(int(a) - int(b)) for a, b in zip(sign, known)), digit)
                         for digit, known in DIGITS.items())
            sign = far[0][1] if len(far) > 1 and far[0][0] < 60 and far[1][0] > far[0][0] + 8 else "?"
        text += sign
    text = text.rstrip(",")
    return int(text.replace(",", "")) if re.fullmatch(WRITTEN, text) else None


def falls(looks, cuts):
    """(time, before, after, sure) of each big fall in `looks`, a list of (time, number)."""
    out, scene, seen = [], 0, []
    for t, now in looks:
        # After a cut, or more than a second without a number, it may be another game: nothing is compared across that.
        if seen and (t - seen[-1][0] > 1 or any(seen[-1][0] < cut <= t for cut in cuts)):
            scene += 1
        seen.append((t, now, scene))
    for t, now, scene in seen:
        had = sorted(n for s, n, where in seen if where == scene and t - 3 <= s < t)[-2:]
        if len(had) < 2 or now > had[0] * (1 - SHARE) or (out and t - out[-1][0] <= 3):
            continue
        later = [n for s, n, where in seen if where == scene and t < s <= t + 5]
        if later and max(later) > (had[0] + now) / 2:
            continue  # it was back within 5 seconds: a digit was covered or misread
        if later or any(t < cut <= t + 1 for cut in cuts):  # seen once: only right before a cut
            out.append((t, had[0], now, bool(later)))
    return out


def main(job):
    looks = [(frame.t, number(frame)) for frame in media.frames(job, fps=2, region=NUMBER, size=SIZE)]
    looks = [(t, n) for t, n in looks if n is not None]
    for t, before, after, sure in falls(looks, media.scene_cuts(job)):
        score = min(100, 50 + 50 * (before - after) // before) if sure else 65
        job.add_range(*signals.around(job, t, t, lead=8, tail=4), score=score, label="big_fall",
                      reason=f"it falls from {before:,} to {after:,} at {t:g} s")
    job.finish(notes="" if looks else "The number couldn't be read in this video.")


if __name__ == "__main__":
    run(main)
```

Run it on the drawn video with `py -m clipskitty_sdk run my-recipe --video purse.mp4` (bash: `python -m clipskitty_sdk run my-recipe --video purse.mp4`).

**For your game:**

1. **Measure the number** with `frame --region`. Leave room for its longest value and a little space on every side, and make the box at most twice as high as the digits. Keep icons and signs such as `$` out of it. A sign that the box's edge cuts through is ignored.
2. **Set `SIZE`** to the box's own proportions, 60 high. A box of 220 x 42 pixels gets `(314, 60)`.
3. **Set `WHITE` and `WRITTEN`.** This recipe reads white lettering. For another colour, change the test in `shapes`.
4. **Teach it the digits.** Look at pictures of the recording at whole seconds where the number is clear, write down what it says, and put that into `KNOWN` in this script. Save it as `learn.py` beside `purse.py`, with your recording in place of `purse.mp4`. It prints the lines for `DIGITS`:

```python
import sys
import tempfile

from clipskitty_sdk import media, read_job, testing

sys.path.insert(0, "my-recipe/src")
import main  # noqa: E402  (the plugin's own code cuts the number into signs)

# What the number says at these seconds, read from pictures. Together they need every digit from 0 to 9.
KNOWN = {0: "48,200", 1: "48,213", 6: "48,278", 13: "9,519", 15: "9,545", 28: "9,714", 35: "1,015", 2: "48,226"}

with tempfile.TemporaryDirectory() as folder:
    job = read_job(testing.make_job(folder + "/job", "my-recipe", video="purse.mp4"))
    digits = {}
    for frame in media.frames(job, fps=1, region=main.NUMBER, size=main.SIZE):
        signs = main.signs(frame) if frame.t in KNOWN else None
        if signs and len(signs) == len(KNOWN[frame.t]):
            digits.update(zip(KNOWN[frame.t], signs))
        elif frame.t in KNOWN:
            print(f"at {frame.t:g} s the box doesn't show {len(KNOWN[frame.t])} clear signs")
for digit in "0123456789":
    print(f'    "{digit}": "{digits.get(digit, "not seen yet")}",')
```

5. **Check it against pictures** before you look for moments: print a few of the numbers it reads with their times, and open the picture at each one. Then look at every second where it says the number fell.

- **Needs:** SDK 1.2.0; `video` in `inputs`, and `video.read` and `ffmpeg` in `permissions`.
- **On the sample:** nothing, "The number couldn't be read in this video." On `purse.mp4`: two moments, 4.0 to 16.0 s, "it falls from 48,343 to 9,506 at 12 s", with the score 90, and 36.0 to 48.0 s, "it falls from 1,119 to 85 at 44 s", with 65. The covered number and the cut give none.
- **Cost:** 2 s on the minute of `purse.mp4`. Two minutes of a real 1080p recording took 13 s, so an hour takes about 6 minutes. Nearly half of that is `media.scene_cuts`, which looks at the whole picture.
- **How it fails:** digits that touch each other or something as bright as they are can't be told apart, so that look is unknown. On the real recording, with a busy picture behind the number, about half of the looks could be split into digits. A number that moves when a panel opens needs a box for each place. A fall that takes longer than 3 seconds isn't one fall here. A bright flash can count as a cut and hide a real fall. A digit covered for more than 5 seconds passes for a fall. A panel that covers the number without changing much of the picture, as some GAME OVER signs do, needs a check of its own for that panel: look at how a won and a lost game end.

## How full a bar is

A life bar, a boss's health, a wave's progress. How much of a region has the bar's colour isn't enough: when the bar is hidden or stands elsewhere, the region shows the game's world, and a few tufts of grass look like a green bar that is nearly empty. So this recipe asks for two more things in every look: the bar's edge, which is always there, and a filling that is **one piece from the left end**. Without them it says `None`, which is not the same as an empty bar.

**Try it without a game first.** Save this as `bar.py` in the folder that holds your plugin's folder, not inside it, and run it with `py bar.py` (bash: `python bar.py`). It draws `bar.mp4`, a minute of a made-up game: life falls to 18% at 22 seconds and is back at 26. From 40 to 50 there is a meadow and no bar. At 50 life is low again, and at 54 the video is cut to another scene with full life.

```python
import subprocess

FULL, EDGE, BAR = 312, "x=64:y=648:w=320:h=36:color=white:t=4", "x=68:y=652:h=28:color=0x3caf32:t=fill"
LIFE = [(0, 20, 1.0), (20, 22, 0.6), (22, 26, 0.18), (26, 40, 0.7), (50, 54, 0.18), (54, 60, 1.0)]  # from, to, how full
SCENES = [(0, 40, "0x203040"), (40, 50, "0x806040"), (50, 54, "0x98a0a8"), (54, 60, "0x301020")]

boxes = [f"drawbox=x=0:y=0:w=iw:h=ih:color={colour}:t=fill:enable='gte(t,{a})*lt(t,{b})'" for a, b, colour in SCENES]
for a, b, full in LIFE:
    when = f"enable='gte(t,{a})*lt(t,{b})'"
    boxes += [f"drawbox={EDGE}:{when}", f"drawbox={BAR}:w={round(FULL * full)}:{when}"]
# From 40 to 50 the game is somewhere else, without the bar: tufts of grass where it would be.
boxes += [f"drawbox=x={x}:y=640:w=24:h=60:color=0x3caf32:t=fill:enable='gte(t,40)*lt(t,50)'" for x in (90, 180, 300)]
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=black:s=1280x720:r=4:d=60",
                "-vf", ",".join(boxes), "-pix_fmt", "yuv420p", "bar.mp4"], check=True)
```

**The plugin:**

```yaml
inputs: [video]
outputs: [ranges]
permissions: [video.read, ffmpeg]
```

```python
from clipskitty_sdk import media, run, signals

BAR = media.Region.parse("0.05,0.90,0.25,0.05")  # the bar with its edge
SIZE = (80, 9)  # small, but the edge is still a line of its own: here one dot
FILLING, EDGE = (60, 175, 50), (255, 255, 255)
LOW, SAFE = 0.25, 0.5  # of the whole bar


def near(dot, colour):
    return all(abs(a - b) <= 60 for a, b in zip(dot, colour))


def life(frame):
    """How full the bar is, from 0 to 1, or None when no bar can be seen."""
    wide, high = frame.width, frame.height
    edge, inside = (sum(near(frame.pixel(x, y), EDGE) for x in range(wide)) for y in (0, high // 2))
    if edge < 0.9 * wide or inside > 0.5 * wide:  # it has to be a line: a white sky is white below it too
        return None
    full = [2 * sum(near(frame.pixel(x, y), FILLING) for y in range(1, high - 1)) >= high - 2 for x in range(1, wide - 1)]
    end = max((x + 1 for x, yes in enumerate(full) if yes), default=0)
    return end / len(full) if sum(full) >= 0.9 * end else None  # one piece from the left, or it is something else


def close_calls(looks, cuts):
    """(first, last, least) of each time life was low and came back. `looks` is a list of (time, life)."""
    out, low = [], []
    for t, now in looks:
        if low and (t - low[-1][0] > 3 or any(low[-1][0] < cut <= t for cut in cuts)):
            low = []  # out of sight for too long, or another scene: nobody knows how it went on
        if now is None:
            continue
        if now == 0:
            low = []  # dead
        elif now <= LOW or (low and now < SAFE):
            low.append((t, now))
        elif low:
            if len(low) > 1:  # one look alone may be a mistake
                out.append((low[0][0], t, min(n for _, n in low)))
            low = []
    return out


def main(job):
    looks = [(frame.t, life(frame)) for frame in media.frames(job, fps=4, region=BAR, size=SIZE)]
    seen = sum(now is not None for _, now in looks)
    for first, last, least in close_calls(looks, media.scene_cuts(job)):
        job.add_range(*signals.around(job, first, last, lead=8, tail=4), score=80, label="close_call",
                      reason=f"life is down to {least:.0%} at {first:g} s and back at {last:g} s")
    job.finish(notes=f"The bar was in view in {seen / max(1, len(looks)):.0%} of the video.")


if __name__ == "__main__":
    run(main)
```

Run it on the drawn video with `py -m clipskitty_sdk run my-recipe --video bar.mp4` (bash: `python -m clipskitty_sdk run my-recipe --video bar.mp4`).

**For your game:**

1. **Measure the bar** with `frame --region`, its edge included, and set `SIZE` so that the edge is a line of its own. No edge? Ask for something else that never changes beside the bar, such as a symbol or a name. Many games let each player set how big the display is: look for that setting before you fix the box, and say in the note when the bar isn't found.
2. **Text on the bar** hides where the filling ends. Take a strip above or below the text.
3. **Take the colour from the picture**, at both ends and in the middle, since many bars are shaded. A bar that turns yellow or red when it is low needs those colours too. A bar that empties the other way is read from the right.
4. **Check it against pictures:** print ten readings with their times, low ones too, and look at each. When the game writes the value beside or on the bar, compare with that.
5. **Try it where no bar is:** move `BAR` to three or four other places that don't touch the real bar. It must find nothing there.
6. **When a reason ties life to an event**, such as "wins with 20% left", take the last reading at or before the event. A hit that comes afterwards tells another story.

- **Needs:** SDK 1.2.0; `video` in `inputs`, and `video.read` and `ffmpeg` in `permissions`.
- **On the sample:** nothing, "The bar was in view in 0% of the video." On `bar.mp4`: one moment, 14.0 to 30.0 s, "life is down to 18% at 22 s and back at 26 s". The meadow and the cut give none.
- **Cost:** 1.5 s on the minute of `bar.mp4`, with the scene cuts.
- **How it fails:** a bar that slides after a change shows a little late how much is left. `scene_cuts` can take a bright flash in a fight for a cut, and then a real close call is left out. The bar says that life was low, not that it was exciting. An empty bar with its edge still there is a death in many games; when the edge goes too, look for the death screen instead.

## A loudness spike

`media.loudness` gives one number a second, the video's loudness in LUFS (-70 for silence). `signals.spikes` finds the seconds at least `louder_by` dB above the half minute around them, so a video that is loud all along is compared with itself.

```yaml
inputs: [video]
outputs: [ranges]
permissions: [video.read, ffmpeg]
```

```python
from clipskitty_sdk import media, run, signals


def main(job):
    loudness = media.loudness(job)  # one number a second
    loud = signals.spikes(loudness, louder_by=6.0)  # the seconds at least 6 dB above the half minute around them
    for start, end in signals.merge(signals.stretches(loud, min_length=0)):
        job.add_range(*signals.around(job, start, end), label="loud",
                      reason=f"loud from {start:g} to {end:g} s")


if __name__ == "__main__":
    run(main)
```

- **Needs:** SDK 1.2.0; `video` in `inputs`, and `video.read` and `ffmpeg` in `permissions`.
- **On the sample:** one moment, 16.0 to 30.0 s, "loud from 22 to 27 s".
- **Cost:** 0.24 s.
- **How it fails:** loud isn't the same as exciting, and a quiet highlight is missed. Commentary or music at the same volume all along hides the crowd. A loud stretch longer than about a quarter of a minute raises its own surroundings, so its middle stops counting. A video with no sound gives no numbers, and so no moments.

## Scene cuts

`media.scene_cuts` gives the times the picture changes by more than `threshold` (0 to 1, FFmpeg's scene score; 0.3 by default). Starting a moment on a cut keeps a clip from opening in the middle of a shot.

```yaml
inputs: [video]
outputs: [ranges]
permissions: [video.read, ffmpeg]
```

```python
from clipskitty_sdk import media, run, signals


def main(job):
    cuts = media.scene_cuts(job)  # the times the picture changes
    loud = signals.stretches(signals.spikes(media.loudness(job)), min_length=0)
    for start, end in loud:
        before = [t for t in cuts if t <= start]
        first = before[-1] if before else start  # start on the last cut before it
        job.add_range(*signals.around(job, first, end, lead=0), label="loud",
                      reason=f"loud from {start:g} s; the scene starts at {first:g} s")


if __name__ == "__main__":
    run(main)
```

- **Needs:** SDK 1.2.0; `video` in `inputs`, and `video.read` and `ffmpeg` in `permissions`.
- **On the sample:** cuts at 10, 20 and 30 s, and one moment, 20.0 to 30.0 s, "loud from 22 s; the scene starts at 20 s".
- **Cost:** 0.54 s, with the loudness.
- **How it fails:** a game with one camera that never cuts gives no cuts, and fast action gives a cut every second; raise or lower `threshold` to suit. A cut long before the loud part makes a long moment, which `around` cuts to the longest clip the job allows.

## Words said

`text.said` says when each word or phrase is said in the transcript Clips Kitty made, as whole words in any case or spacing. It needs no FFmpeg.

```yaml
inputs: [transcript]
outputs: [ranges]
permissions: [transcript.read]
```

```python
from clipskitty_sdk import run, signals, text

WORDS = text.words_of("quark burst, triple bloom")  # or a setting: text.words_of(job.settings["words"])


def main(job):
    for start, end, word in text.said(job, WORDS):
        job.add_range(*signals.around(job, start, end, lead=4, tail=6), label="words_said",
                      reason=f'the commentary says "{word}"')


if __name__ == "__main__":
    run(main)
```

- **Needs:** SDK 1.2.0; `transcript` in `inputs` and `transcript.read` in `permissions`. No FFmpeg.
- **On the sample:** one moment, 19.5 to 32.0 s, 'the commentary says "quark burst"' ("quark burst" is said from 23.5 to 26.0 s).
- **Cost:** under 0.01 s.
- **How it fails:** the transcript is what the speech recogniser heard, so a misheard or unusual word is missed. It matches only the words you list: a word said another way, or in another language, needs its own entry. A plugin without `transcript` in its inputs and `transcript.read` in its permissions gets no transcript, and the run stops with "text: this job has no transcript: add transcript to inputs and transcript.read to permissions". `text.hits(job, moment, words)` says which words are said during one moment, for a rater.

## Asking the local model about a frame

`local_model.ask` asks the creator's local model, the one they chose in Clips Kitty, with pictures when `local_model.can_see` says it can look at them. This recipe understands moments others found: it says what happens on screen in each one, and the notes reach the AI that writes the clips' titles ([Steps](steps.md)).

```yaml
inputs: [moments, video]
outputs: [context]
permissions: [video.read, ffmpeg, ollama]
```

```python
from clipskitty_sdk import local_model, media, run

QUESTION = "In one short sentence, what happens on screen?"


def main(job):
    if not local_model.can_see(job):
        job.finish(notes="The creator's local model can't look at pictures, so this adds no notes.")
        return
    for m in job.moments:
        picture = media.jpeg(job, (m.start + m.end) / 2)  # the middle frame, at most 896 pixels a side
        job.understand(m, local_model.ask(job, QUESTION, images=[picture]))


if __name__ == "__main__":
    run(main)
```

- **Needs:** SDK 1.2.0; `moments` and `video` in `inputs`, `context` in `outputs`, and `video.read`, `ffmpeg` and `ollama` in `permissions`; and a local model in the creator's Clips Kitty.
- **To try it:** `run my-recipe --sample` alone names no local model, as Clips Kitty does when its AI runs at a cloud provider, so it stops with the sentence below. With Ollama running on this PC, add `--ollama-model` and the name of a model you have in it that can look at pictures: `py -m clipskitty_sdk run my-recipe --sample --ollama-model <the model's name>` (bash: `python -m clipskitty_sdk run …`). `--ollama-host` changes the address, which is `http://localhost:11434` unless you pass it. In a test, `testing.run_plugin` takes `ollama_model=` and `ollama_host=` ([SDK reference](sdk.md)).
- **It needs the creator to use a local model in Clips Kitty.** When Clips Kitty's AI runs at a cloud provider, the job names no local model and this refuses: "No local model is set in Clips Kitty (its AI may run at a cloud provider), and this helper only uses a model on this PC". It talks only to a model on this PC (127.0.0.1, localhost or ::1), refuses an address anywhere else, never falls back to another address and never calls a cloud service. Its requests ignore proxy settings on purpose, so the frames never leave the PC. The model is always the one Clips Kitty names; a plugin can't choose another here.
- **On the sample,** with a stand-in for the model that answers every question with one sentence: each of the 5 sample moments gets that sentence as its note. No real model was run for this page.
- **Cost:** 0.45 s for the 5 frames and the stand-in's answers. A real model's own time comes on top, for each moment, and depends on the model and the PC; it wasn't measured.
- **How it fails:** without `ollama` in the permissions it stops with "This pipeline doesn't ask for the local model: add ollama to permissions in clipskitty.yaml"; when Ollama isn't running, with "The local model didn't answer at …: is Ollama running?", naming the address. A model that can't look at pictures gets no question here. A model's answer can be wrong, and a note is cut to 160 characters. With `json=True`, `ask` asks for JSON only (read it with `json.loads`).

There is no recipe for reading words on screen (OCR), only for [numbers beside a clock](#read-a-score-or-another-number-on-the-screen) and [numbers without one](#a-number-without-a-clock): words need packages Clips Kitty can't install for a plugin yet ([Pipeline development](pipeline-development.md)).
