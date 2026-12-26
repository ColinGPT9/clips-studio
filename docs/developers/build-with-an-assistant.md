# Make a plugin for your game

Clips Kitty finds good moments in any video, but it doesn't know your game. A plugin does: a small program that knows what a great moment looks like there, like [the one for GTA 6](https://github.com/ColinGPT9/Grand-Theft-Auto-6-Clips-Kitty-Plugin). The app also calls it a pipeline. You don't have to write it yourself. An AI coding assistant can, such as Claude Code, Codex, GitHub Copilot, Cursor or Google's Antigravity. You know the game, it knows the code.

It works for games and also for shows, such as a cooking stream.

## What you need

- **An AI coding assistant that runs on your PC** and may run commands and read files there. A chat page in the browser can't watch your recording.
- **A recording of your game** as a video file, 20 minutes or more. Two are much better, the second from another map or a game that went badly.
- **A few moments you would post**, with their times. Three to six are enough.

The assistant checks for Python 3.11, Git and FFmpeg, and asks before it installs what is missing. You also need Clips Kitty 3.0.0 or newer. A plugin that reads a score beside the game's clock needs the first release after 3.0.0.

## Give your assistant the skill

A skill is a folder of instructions that an assistant reads before it starts. Ours is called `clips-kitty-game-plugin`.

**The simplest way: do nothing.** The text below begins with the skill's address, and the assistant reads it there. That works in every assistant that can open web pages or download files.

**With GitHub's command line,** version 2.90 or newer. It is a preview, so it may still change. It puts the skill where your assistant finds it in every folder:

```powershell
gh skill install ColinGPT9/clips-studio clips-kitty-game-plugin --agent claude-code --scope user
```

In place of `claude-code` write `codex`, `github-copilot`, `cursor`, `antigravity` or `gemini-cli` for another assistant. Gemini CLI also gets it with the Clips Kitty extension: `gemini extensions install https://github.com/ColinGPT9/clips-studio`.

**By hand:** on [the project's page](https://github.com/ColinGPT9/clips-studio), press **Code**, then **Download ZIP**, and unpack the file. Inside is the folder `skills\clips-kitty-game-plugin`. Copy it, with everything in it, into the folder you work in:

| Assistant | Where the folder goes |
|---|---|
| Claude Code | `.claude/skills/clips-kitty-game-plugin` |
| Codex, Antigravity, Gemini CLI | `.agents/skills/clips-kitty-game-plugin` |
| Cursor, GitHub Copilot | either of the two |

## Paste this

Make an empty folder, open it in your assistant, fill in the four [brackets] and paste the text:

```text
Make me a Clips Kitty plugin that finds the best moments of my game or show. First read this skill to the end and follow it:
https://raw.githubusercontent.com/ColinGPT9/clips-studio/main/skills/clips-kitty-game-plugin/SKILL.md

My game or show: [its name]
A great moment is when: [what happens, and what you see or hear then; also what to leave out]
My recording on this PC: [the file; a second one from a game that went differently makes the plugin much better]
Moments in it that I would post: [minute:second and a few words for each, three to six of them]

I have never made a plugin: do the technical part yourself and use plain words with me.
```

Filled in for Quarkbloom Arena, a made-up game:

```text
Make me a Clips Kitty plugin that finds the best moments of my game or show. First read this skill to the end and follow it:
https://raw.githubusercontent.com/ColinGPT9/clips-studio/main/skills/clips-kitty-game-plugin/SKILL.md

My game or show: Quarkbloom Arena
A great moment is when: I make a big play. A red "quark burst" banner shows at the top and the crowd gets loud. Leave out the shop and the time I wait to come back.
My recording on this PC: C:\Videos\friday.mp4 and, from an evening when we lost, C:\Videos\sunday.mp4
Moments in it that I would post: 1:35 my first burst. 4:10 two bursts in a row. 9:48 the burst that wins the match. 14:20 I get away with almost no health.

I have never made a plugin: do the technical part yourself and use plain words with me.
```

## What happens then

**The assistant** looks through your recording, searches for something on the screen or in the sound that marks your moments and nothing else, writes the plugin and runs it on the whole recording. Then it tries it on your second one.

**You** answer its questions and allow the commands it wants to run. At the end it gives you a list with times. Open the recording at each one and say in your own words what is wrong: "12:30 is only the shop." That is the most useful thing you can do. A first version is seldom right.

## Is it good?

- It found most of your moments, and you know why it missed the others.
- What it says about a moment is true. When it says "3 kills" or "a fifth of your life left", you see that in the video.
- You would post most of the other moments it found. A few dull ones are normal; a menu or a loading screen is a mistake.
- It did well on **a recording it was not made with**. This counts most. A plugin can be perfect on its own recording and wrong everywhere else.
- It says what it can't see. No plugin sees everything. The SDK can't read words on the screen, for example, or tell a laugh from a shout.

## Use it in Clips Kitty

1. Open **Marketplace › Browse**. At the bottom, choose **For developers: install a pipeline you're writing** and pick the plugin's folder.
2. Add a video and turn on **Gaming / Reaction**. A game's plugin isn't offered without it.
3. Choose your plugin under **Gaming detector** and start.

A plugin for a show is not under Gaming: turn on **Pipeline** and choose it there.

## When it finds the wrong moments

Go back to the assistant, in the same folder, and say what you saw, with times:

```text
Read this skill and do what it says under "Coming back to a plugin":
https://raw.githubusercontent.com/ColinGPT9/clips-studio/main/skills/clips-kitty-game-plugin/SKILL.md

My plugin picks wrong moments in C:\Videos\sunday.mp4:
12:30 is only the shop. 18:05 is a burst of the other team.
It also misses 21:40, where I win the match. Repair it and show me the list before and after.
```

The same works when the game was updated and the plugin finds nothing any more.

## Post it for everybody

Anyone can. It is free, and nobody has to wait for a new Clips Kitty. Ask your assistant to go through it with you:

1. Put the plugin into a public repository on your own GitHub account.
2. In the folder above the plugin's, run this with its name and press the green button on the page that opens:

   ```powershell
   py -3.11 -m clipskitty_sdk listing quarkbloom-highlights --section gaming/generic --open
   ```

3. GitHub helps you open a pull request with that one file.

Once it is merged, it reaches everybody's Marketplace within about a day. [Marketplace publishing](marketplace-publishing.md) has the details, and [Your first game pipeline](first-game-pipeline.md#8-share-it) the commands for the first step.

## Without an assistant

[Your first game pipeline](first-game-pipeline.md) goes the whole way by hand, step by step. The [signals cookbook](signals-cookbook.md) has the code for each kind of sign.

<details>
<summary><b>Your assistant can't read a skill? The long text</b></summary>

This one works without the skill. Fill in the same four brackets.

```text
Make me a plugin for Clips Kitty, a free Windows app that turns long videos into short clips. The plugin finds the moments worth a clip in my game or show. I have never made one: do the technical part yourself and use plain words with me.

My game or show: [its name]
A great moment is when: [what happens, and what you see or hear then; also what to leave out]
My recording on this PC: [the file, such as C:\Videos\match.mp4; a second one, from a game that went differently, makes the plugin much better]
Moments in it that I would post: [minute:second and a few words for each, three to six of them]

1. Check that Python 3.11, Git and FFmpeg run here. If one is missing, ask me first, then install it with winget (Python.Python.3.11, Git.Git, Gyan.FFmpeg). Tell me if I have to close and reopen you after that.
2. Install the SDK: py -3.11 -m pip install "clipskitty-sdk[yaml,test] @ git+https://github.com/ColinGPT9/clips-studio#subdirectory=sdk/python"
3. Start the plugin in this folder: py -3.11 -m clipskitty_sdk new SHORT-NAME --template blank --publisher your-github-name (choose a short name that fits my game or show; leave your-github-name as it is until I want to post the plugin).
4. Read AGENTS.md in the new folder to the end and do what it says. Look at my recording before you write code, and use what really marks my moments there: a number, a banner, a colour, a sound. If it isn't a game, change category in clipskitty.yaml.
5. Go on until the plugin has run on my whole recording. Then tell me:
- how many of my moments it found, and the times of those it missed
- the times of the other moments it found, each with the reason, so I can look at them
- what I do next, step by step, to use it in Clips Kitty and to post it for others (README.md and AGENTS.md in its folder say how)
```

On macOS or Linux, `py -3.11` is `python3.11`, and the assistant uses your system's installer in place of winget.

</details>
