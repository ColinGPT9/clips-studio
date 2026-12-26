# Which sign to try first, by kind of game

**These are starting points to measure, not facts about your game.** Two games of one kind can show
their score in different ways, and an update can change it. Look at the recording first, then count
how often a sign fires.

Recipes are on one page, the [signals cookbook](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md).

## What the SDK can read

| Sign | Call | Recipe |
|---|---|---|
| A number that only goes up, beside a clock that counts up | `counters.read`, then `board.runs` or `board.changes` | [Read a score](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#read-a-score-or-another-number-on-the-screen) |
| How full a bar is: life, a boss's health, progress | the recipe's own code: the bar's edge, and a filling in one piece | [How full a bar is](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#how-full-a-bar-is) |
| Any other number: money, lives, a score without a clock | the recipe's own code; you teach it the digits | [A number without a clock](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#a-number-without-a-clock) |
| A banner, a tinted screen | `media.frames` with a region, `signals.colour_share` | [A colour share](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#a-colour-share) |
| An icon at a fixed place | the same, with a small region | [An icon by colour](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#an-icon-by-colour-at-a-fixed-spot) |
| The screen goes dark or bright | `signals.brightness`, `signals.difference` | [A brightness change](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#a-brightness-change) |
| It gets loud | `media.loudness`, `signals.spikes` | [A loudness spike](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#a-loudness-spike) |
| A cut | `media.scene_cuts` | [Scene cuts](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#scene-cuts) |
| Something is said | `text.said`, `text.hits` | [Words said](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#words-said) |
| What a picture shows, for a few moments | `local_model.can_see`, `local_model.ask` with `media.jpeg` | [Asking the local model](https://github.com/ColinGPT9/clips-studio/blob/main/docs/developers/signals-cookbook.md#asking-the-local-model-about-a-frame) |

**A sign that always looks the same**, such as a "you won" screen, can be compared with a kept look:
take one frame of it with `media.frames` (32x8 pixels are 768 bytes), keep its `rgb` as hex in your
code, make it a frame again with `media.Frame(0, 32, 8, bytes.fromhex(LOOK))`, and ask how far each
frame is from it with `signals.difference`. Something that moves behind the sign spoils this.

**What it can't do:**

- **Read words on the screen.** "VICTORY" or a player's name is only a shape or a colour to it. So a
  line in a kill feed doesn't say who made the kill, unless the game marks yours with a colour.
- **Read a clock that counts down.** `counters` needs one that counts up, and says so in `board.why`.
- **Tell one sound from another.** It knows how loud a second is, not that it was a shot or a laugh.
- **Recognise things**: a car, a boss, a face. Only the person's own AI model can say what is in a
  picture. It may be wrong, it is slow, and not everyone has one that can see.

## What fools every sign

- Menus, loading screens, the end screen, an advertisement or another game, in the same video.
- A stream's own screens, such as "starting soon" and "next up": big and colourful, like a banner.
- Cuts. A number that jumps at a cut is no event.
- A panel, chat, webcam or alert that covers the sign for a few seconds, or a panel that pushes it aside.
- Replays and kill cams: the same moment twice. Leave them out, but in some games they point at a great
  moment: see the next part.
- Watching a team mate or another player after you are out: their numbers, not yours.
- The player's display moves: another character, another screen size, a webcam in front of it. Then the box shows
  the game's world, and grass can pass for a green bar.
- The display has another size: many games let each player set it. Look for that setting before you fix a box, and
  say in the note when the sign was hardly found.

So count a sign only in a look where something that never changes is there too, such as the bar's edge
or a symbol.

## Matches with a score and a clock

MOBAs, arena and hero shooters, round shooters, fighting games, football, hockey, basketball, car football.

- **Marks a great moment:** the person's own kills or goals go up, several close together. In a team
  game, both teams' kills close together are a fight. In sport, every goal.
- **Read it with:** `counters`, when the clock counts up and stays on the screen. Look at the clock
  first. Round timers in shooters and the clocks of many sports games count **down**: then read the
  score with the number recipe. That recipe looks for a big fall, so write your own rule for "it went
  up by one and stayed", or look for the goal's banner.
- **Fools it:** fights the person has no part in (ask that their own numbers change too); a score table that
  opens over it; a new round or half that sets the number back; a replay.
- **What the game praises by itself.** Right after a great play many sports games, and broadcasts, show a replay, a
  slow close-up or a player's card: a sign that needs no words. Count the play before it, and leave the replay out of
  the clip. Timeouts, fouls and breaks bring the same pictures, so ask for more, such as points a few seconds before,
  and look at a few that have none. The score is often gone meanwhile: `board.clock(t)` is `None` then.
- **In basketball** points come every few seconds, so a score alone picks nothing. Look for a lead that
  changes near the end, for what the game praises, or for loudness on top.

## A number without a clock

Tower defence, survival, city builders, idle and money games, arcade scores.

- **Marks a great moment:** much of it goes or comes at once: a huge purchase, half of the lives gone.
  Often a bar as well: a boss's health, a wave's progress.
- **Read it with:** the number recipe, or the bar recipe. `signals.colour_share` alone can't tell a bar from grass.
- **Fools it:** things that fly over the number or the bar; a covered digit makes a million look like a thousand; the number slides aside when a
  panel opens; a cut to another game. Measure "big" against what the player has at that time.
- **The end of the game** often covers the numbers. Look for a sign of the won and the lost screen.

## Bosses and role-playing games

Action role-playing games, online role-playing games and their raids, dungeon crawlers, games known for being hard.

- **Marks a great moment:** a wide health bar at the top or bottom appears, empties and goes. A death
  often darkens or tints the whole screen, with one big line of text in the middle.
- **Read it with:** the bar recipe, a few times a second. Text printed on a bar hides where it ends: measure a
  strip above or below the text, and compare with the value when the game writes one. Bar almost
  empty, then gone, and the player's own health still there: the boss is dead. For a death screen,
  `signals.brightness` of the whole picture and the colour of the middle.
- **Fools it:** the bar hides in a menu or a cut scene and comes back; it goes when the player dies too;
  a second phase fills it again. Dark caves and loading screens look like a death. In a hard game the
  person dies often: ask which deaths they want, perhaps only the ones with a scream.
- **In online role-playing games** players often move and restyle their own display. What you measure is
  this person's screen: say so in `README.md`, and look for a sign the game draws itself, such as a
  message in the middle. Some games also redden the picture's edges at low life: good beside the bar, not
  enough alone, since other things are red too. Another character of the same player can have another display.

## Battle royale and kill messages

- **Marks a great moment:** a message in the middle when you knock or kill someone, a kill counter
  that goes up, the number of players left getting small, the winner's screen.
- **Read it with:** the message's colour in a small region in the middle (`signals.colour_share`); the
  counter with the number recipe, since the clock on the screen is often the circle's countdown.
- **Fools it:** other messages in the same place, such as a revive or a pickup; watching others after
  your own end; a feed at the side that shows everybody's kills. Most of the match nothing happens, so
  few clips is right.

## Racing

- **Marks a great moment:** the place gets better, the last lap begins, a crash, the finish.
- **Read it with:** `counters` for a lap such as `3/12` when a race clock counts up beside it. The place
  goes up and down, so the number recipe reads it, with a rule of your own. A crash has no number:
  try loudness, and a change of the picture with `signals.difference`.
- **Fools it:** many places lost and won in the first corner; a pit stop; a restart; a replay after the race.
  Changing cameras look like cuts.

## Open worlds and story

- **Marks a great moment:** often only the player says it. There may be a banner for a mission done or
  failed, a wanted level, a screen for being arrested or dead.
- **Read it with:** the banner's or icon's colour first, if there is one. Then `text.said` with what this
  person really says at such moments, together with a change of sound or picture close by.
- **Fools it:** talk about earlier games, plans and "imagine if". "I will steal it" is no theft: take
  words for what has happened. A moment nobody talks about is missed: say so.

## Horror and reaction

- **Marks a great moment:** a scream or a sudden sound after quiet, and the person's own words after it.
- **Read it with:** `media.loudness` and `signals.spikes`. A quiet stretch before it makes it surer.
  With a transcript, `text.said` for "oh my god" and what they say themselves.
- **Fools it:** a person who pauses while talking is a spike each time they go on. Then ask whether a
  second is among the loudest tenth of this video instead. Music, alerts and donations are loud too.

## Cards and board games

- **Marks a great moment:** a life total or a pot that falls or jumps, a win or lose screen, a reaction to a draw.
- **Read it with:** the number recipe for life or chips; the end screen by its colour or its kept look.
- **Fools it:** numbers in handwriting-like or outlined lettering are hard to read; every card effect
  flashes. The great play is often not the turn where the number falls, but the one before: begin earlier.

## Shows that are no game

Cooking, podcasts, talk, music, sport filmed with a camera.

- **Marks a great moment:** what is said, a laugh or applause, a graphic such as a name or a score line.
- **Read it with:** `text.said`, `media.loudness`, and `signals.colour_share` for the graphic. For a
  few moments, `local_model.ask` about one picture.
- **Fools it:** music, an intro that comes in every episode, and people announcing what they will do.
- Change `category` in `clipskitty.yaml`, so that it is offered without Gaming / Reaction.

## Words need a transcript

Clips Kitty hands a plugin what was said when `clipskitty.yaml` has `transcript` in `inputs` and
`transcript.read` in `permissions`. To try words on a recording you need the same file:

1. The person adds the recording to Clips Kitty once and lets it make clips, if they haven't already.
2. Its transcript is then the newest `.json` in the folder `transcripts` of Clips Kitty's data folder:
   `%LOCALAPPDATA%\Clips Studio\data\transcripts`, or below the folder that Settings > **Where Clips
   Kitty keeps its files** shows. Its last `end` has to be close to the recording's length. With the Microsoft
   Store version the first folder can be missing. Windows keeps a Store app's files elsewhere, here in
   `%LOCALAPPDATA%\Packages\ClipsStudio.ClipsStudio_315g1r74a6w58\LocalCache\Local\Clips Studio\data\transcripts`.
3. `run` takes it as it is, beside `--video`: `--transcript "C:/.../transcripts/local_1a2b3c.json"`.

**Words don't tell a mood.** People complain with the same words they joke with. Count how many of the places a
word finds this person would post. Unless it is more than half, leave that kind out or score it lowest, and say so.

**A phrase heard once is an example, no sign.** It may not name an event alone: praise such as "what a sniper" is no
kill. Ask for something on the screen too, or let the reason say only what was said.

Don't install a speech program instead of Clips Kitty's file. It writes some words differently, and your
plugin gets Clips Kitty's. Without the file you can't measure words, so say that they are untested.
