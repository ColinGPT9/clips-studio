# Two real plugins: which sign, and why

## League of Legends: the score

<!-- LEAD: this repository is not public yet. Check the address before the release. -->
[github.com/ColinGPT9/League-of-Legends-Clips-Kitty-Plugin](https://github.com/ColinGPT9/League-of-Legends-Clips-Kitty-Plugin), about 330 lines.

**The sign.** The player's kills, deaths and assists at the top right, both teams' kills, and the
game's clock beside them. `counters` reads them twice a second. Two kills within a few seconds are a
double kill, whether or not anybody says a word.

**Why this one.** The game counts it itself, it is on the screen all the time, and the clock counts up.
The first version was ten lines on top of the template, and its first run gave a triple kill and a
double kill, both real. Loudness and words came after that, and mostly add to it: they lift a
fight that somebody reacts to. Only a stolen Baron or dragon and "clip it" are found by words alone.

**What fooled it, and the repair**

| What happened | Now |
|---|---|
| Eight kills on the other side of the map. The score was right, the clip worthless | The player's own numbers have to change in the fight too |
| "It's hard to steal the drake" became a stolen dragon | Only "steals", "stole" and "stolen" count, and not after "not" or "if" |
| A streamer who pauses while talking was "loud" each time he went on | Loud is the loudest tenth of this video's seconds |
| A clip ended in the middle of a sentence, or began when the fight was half over | The end moves to where the sentence stops; a team fight gets 12 seconds before it, not 8 |
| Two fights 16 seconds apart became one long clip | Only what is 10 seconds apart or less is joined |

**How good it is.** Four recordings were used to build it. Then it ran once on three videos nobody
had looked at while building it, 1.6 hours together, with the good moments marked by eye before:
4 of 4 multikills found, 4 of the 9 other good moments, 15 clips, of which 8 good, 6 decent and 1
wrong. A video of another game gave no clip. All misses were in one edited video: funny deaths, an
escape, a win. The score shows none of those, and the plugin's README says so.

**What to take from it.** Its game is in one small file of regions, limits and words, its rules in
another, so the rules can be tested on made-up scores without a video.

## Grand Theft Auto 6: what is said

[github.com/ColinGPT9/Grand-Theft-Auto-6-Clips-Kitty-Plugin](https://github.com/ColinGPT9/Grand-Theft-Auto-6-Clips-Kitty-Plugin)

**The sign.** The words of the player, from the transcript Clips Kitty makes: a chase, a crash, a
mission done, a funny exchange. Changes in picture and sound close by are support, and the
creator's own AI model, when there is one, checks the picks.

**Why this one.** A chase or a joke moves no number on the screen, and the SDK can't recognise cars
or police in a picture. What the player says is the only thing that names the moment.

**What fooled it, and the repair**

| What happened | Now |
|---|---|
| Stories about something earlier, plans, "what if" and "just kidding" read like events | Such sentences are recognised and left out, also when it gets loud beside them |
| Loudness and cuts alone picked noise | They only support something that was said |
| A clip lost the build-up or the reaction | It keeps the sentence before and the reaction after, and never cuts the sentence that proves the moment |

**How good it is.** Its rules were tested on made-up transcripts, and it was looked at on parts of a
few real streams. There is **no count on videos it had not seen**. In parts of a launch stream it
caught one whole scene from build-up to end, and missed one that played out mostly on the screen.
A moment nobody talks about is always missed.

## What both show

- Take the sign the game itself gives. Only when there is none, take words, and expect to miss what is silent.
- Every repair came from looking at one wrong clip and asking what was different there.
- Loudness was never enough alone.
- Say what it can't see. People forgive a plugin that misses an escape when its page says so.
