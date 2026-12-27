# Changelog

What changed, written for people who use Clips Studio rather than people who
read the commits. Dates are release dates.

Clips Kitty is a stable release, and new versions come often. Things listed as
fixed were often broken in a way that only showed up on somebody else's machine.

---

## Unreleased

### Added

- **Hungarian, the 20th language.** The app in Hungarian (Settings > Language), Hungarian as the
  content language, and clips translated, subtitled or dubbed into it. The built-in dubbing has three
  Hungarian voices. The translation needs a check by people who speak it:
  [how to help](docs/TRANSLATING.md). (#379)

- **Dual blur, a twelfth gaming layout.** The webcam on top and the whole video in the middle of
  the part below it, with a blurred copy of it above and below. Nothing is cut off, so the webcam's
  corner of the video shows small there too, and captions go into the blurred band between the two
  when it is high enough for them, so they cover neither the face nor the game. Move the divider or
  put the game on top as in Split, remember it for a creator, and switch to or from it in Clips
  Kitty Editor. Pick it from the layout cards; it is never chosen by itself. Thanks to @niloysannyal for the idea. (#300)

- **Two people: keep both on screen.** A new choice for regular videos, beside Podcast when you add
  a video, in a watched channel's settings and for AI apps that queue videos: both people one above
  the other, instead of the picture moving to whoever talks. The person on the left goes on top.
  Parts of a clip with one person on screen, or with two too close together to give each a box, are
  framed as usual, so nobody is shown twice, and captions sit between the two faces. The clip opens
  in Clips Kitty Editor as Two boxes, where each box can be moved. Off unless you tick it; ticked with Podcast, it decides the framing. Not with
  Gaming / Reaction, Sports, Vertical Live or Longform. Thanks to @niloysannyal for the idea. (#300)

- **Clipto Mining: your clips in the creator's campaign, by itself.** Many creators pay for clips
  of their streams. Turn on **Clipto Mining** on a watched channel, sign in to Content Rewards or Vyro once,
  and Clips Kitty does the rest for every new video: it finds the creator's campaign, joins it, makes
  the clips, posts them on your accounts and puts each post's link in. Or start from a campaign:
  **Add a campaign** finds one by its name or link and adds the creator's channel for you. You choose
  Chrome or Edge, and what happens to a video without a campaign: do nothing, or post normally. It
  works with both sites: one sign-in is enough, and when one is out, the other goes on.
  Campaign clips say "Ad" on their first seconds. It is off until you turn it on, it needs WoopSocial, and Clips Kitty takes no share. A campaign's
  rules and its payments are between you and the campaign. The new guide,
  [Clipto Mining](docs/CLIPTO-MINING.md), says how it works.

- **Watching keeps going by itself.** While channels or folders are watched, Clips Kitty keeps the
  PC awake (the screen can still turn off) and starts its engine again when it stops. The switch is
  in Settings, Advanced settings: "Keep the PC awake while channels or folders are watched".

- **Watched folders: your own recordings are clipped by themselves.** Do you record with OBS or
  Streamlabs? On the Watched channels page, press **Add a folder** and pick where your recordings are
  saved. When a recording is finished, Clips Kitty clips it with that folder's own clip and publishing
  settings. It waits while a recording is still running or paused, takes a recording that was saved as
  both MKV and MP4 only once, and starts none while another one is being recorded. Recordings that were
  already there are only listed, with a **Clip this** button. Your files are never moved, changed or
  deleted. More in [docs/WATCHED-FOLDERS.md](docs/WATCHED-FOLDERS.md).

- **Ask Google's Gemini CLI to make your Shorts.** One command connects it:
  `gemini extensions install https://github.com/ColinGPT9/clips-studio`. Then open Clips Kitty and start
  Gemini again, in a folder you told it to trust: it can queue videos, read back the clips, fix titles,
  add animations and post them, through the MCP server the app already has. It needs Clips Kitty installed with the setup program; Windows does not let other programs start
  the Microsoft Store version. (#381)

- **AI Chat can edit the project open in the editor.** Ask it to cut out a stretch, change the speed or
  the volume, mute, or add, change or remove a title ("cut the first 3 seconds"), and it happens in the editor at once with
  the editor's own tools; Ctrl+Z or "undo that" takes it back. It says so instead of cutting when a
  title, animation, voice-over or dub would be left behind, and makes no cut when it isn't clear
  which part should go: it gives both ways to say it.

- **Use an AI app you already run.** Settings, Advanced settings has a new section, "Local server
  (LM Studio and others)", for people who already run LM Studio, Jan, llama-server, KoboldCpp or
  another OpenAI-compatible server on their PC or home network. Enter the address, pick a model,
  press Test (it says whether clip picking and AI Chat will work with that model, and when its
  context length is too short), then turn on
  "Use for clip picking and AI Chat". Only addresses on this PC or your home network are accepted.
  Clips Kitty installs, downloads and starts nothing; a server that stops makes the job stop with a
  plain message, never a switch to another AI. Turning it on moves AI Chat to it too, and turning it
  off gives AI Chat back the model it had. The normal setup and the AI card are unchanged. The
  usual ports of Jan, KoboldCpp, llama-server and Ollama show under the address, a refused address
  is said right under the field and stays there to be fixed, and Test results are read out by
  screen readers. (#363)

- **Choose how many clips a video gives.** Each video on the Dashboard has **Max clips**. **Auto**
  makes every clip that passes the quality bar, as before. Pick a number, for example 3, and only
  the highest-scoring clips are made, so the video finishes sooner. The queue card shows the limit,
  watched channels have their own **Max clips**, and AI Chat can set it when you ask for a number of
  clips. Longform Highlights and Edited Stream make one long video, so they have none. (#258)

- **Choose which drive Clips Kitty keeps its files on.** Settings has a new card, "Where Clips
  Kitty keeps its files", above Export location. Change folder... moves everything Clips Kitty
  makes and downloads (your clips, source videos, editor projects, AI models and your library) to
  another drive or folder, also on the Microsoft Store version. Clips Kitty pauses while it copies,
  checks every file, and only then switches; your files stay where they were until the copy has
  been checked, and stopping, a full drive or an unplugged drive leaves everything as it was, with
  Carry on and Remove the partial copy in Settings. Afterwards it asks whether to remove the old
  copy; only files that were copied and checked are removed, and anything changed since the move,
  or still used through a folder link you made, is kept. A move waits for Clips Kitty Editor to save
  and close, and a voice-over, thumbnail or animation being made or a post on its way is named before anything stops. Folders it can't safely use (Windows' own folders, OneDrive, network drives, FAT32 drives,
  too little space) are refused with a sentence saying why. If the drive is missing when Clips
  Kitty starts, it says where your files are and offers Try again and Find my files... instead of
  starting an empty library. A folder you pick stays on the PC if you uninstall Clips Kitty: Setup's
  "I already have a Clips Kitty folder..." and Settings' "Use the files in this folder" pick it up
  again without copying. Exported clips keep going to your export folder. Clips Kitty Editor's own
  downloads (its speech, voice and cut-out models, its sounds and your saved voices) move along and
  come back when you use the default folder again, so nothing is downloaded twice. If Clips Kitty
  itself ends during a move, the move stops before it switches; a folder that can't be read stops
  the move and is named; and clips made while you used an older copy are never left out of reach:
  both libraries can be picked in Settings, also when the drive went away while the files were
  moving back. If it never comes back, what had already been copied from it is kept in a folder
  named "Saved from a stopped move", and Clips Kitty says where. A copied file whose original was
  deleted after a move stopped goes into that folder too, with Carry on and with Remove the partial
  copy. (#313)
- **Talk to AI Chat.** Press the microphone beside the message box and speak; press it again, or
  Esc, to stop. Your words are put in the box for you to check, and nothing is sent by itself. Your PC
  turns the speech into text, and the recording isn't kept. Up to two minutes at a time.

- **The Dashboard shows AMD and Intel graphics cards** with their memory, instead of "CPU-only mode".
  On a new install, setup downloads a small AI model for them first and says which bigger one to try
  on the Models page. (#227, #296)
- **AMD and Intel graphics cards can download a speech-to-text model for the card.** On a PC
  with an AMD or Intel card, the setup wizard offers it (1.95 GB, ticked; it downloads when you
  press Continue), and Settings, under Setup, has a Download button with a progress bar and Cancel.
  It is the same Whisper large-v3-turbo model NVIDIA cards use; until it is downloaded,
  speech-to-text runs on the processor as before. A cut or cancelled download carries on where it
  stopped, and the button says how much is left; every file is checked before it is used, and the
  next video uses the card without a restart. AI Chat's microphone and voice-over word timings use
  it too, also with the data folder moved. If the card ever hands back broken results, that video
  is transcribed again on the processor instead of failing. NVIDIA and processor-only PCs never
  see it. (#227, #296)
- **Tracking runs on AMD and Intel graphics cards.** Following people and heads in every clip,
  finding the facecam for gaming layouts, the reactions check, and the ball and players in soccer
  and basketball now run on the card through DirectML instead of the processor. The installer
  carries the files it needs (about 38 MB), so there is nothing to download. The card finds the
  same people, heads and balls the processor does, so clips are framed the same way, only faster.
  If the card fails partway through, or hands back broken results, that video carries on on the
  processor. NVIDIA and processor-only PCs are unchanged. (#227, #296)
- **Telling who is talking and hearing game sounds run on AMD and Intel graphics cards too.** The
  speaker detection that keeps the crop on whoever talks, and the listening for sounds like
  explosions and gunfire in gaming videos, now run on the card through DirectML. There is nothing
  to download. If the card fails partway through, that video carries on on the processor. NVIDIA
  and processor-only PCs are unchanged. These cards are tested by the people who own them: please
  send a report from the app saying how it went. (#227, #296)
- **Voice-overs in the editor.** Concat's own text to speech pane in Clips Kitty Editor, now named
  **Voice-over from text** (the speaker on the timeline's tray, File → Voice-over from text), speaks
  with your Clips Kitty voices: type or paste a
  script and press **Make voice-over**. Each line becomes its own piece on a new voice track under
  the clip, with captions timed to the spoken words on top, in your clip's own caption style. The
  whole voice-over is one step, so one Ctrl+Z takes it back. Select one line's piece and the pane
  turns to **Redo this line**: only that line is spoken again, the later lines of that voice-over
  move to make room and nothing else on the timeline moves. It works on gaming split clips too:
  the voice track goes under every picture lane and the clip's own lanes are left as they were. AI Chat
  can make one too ("make a voice-over on this clip that says ...", or "draft a 20 second voice-over
  script for this clip and add it", which reads the clip and writes the words), and so can Claude
  or any app on Clips Kitty's MCP server, with its new `make_voiceover` tool; theirs always goes on
  the clip's own tab, never a language tab, and the answer says so. Each line is brought to the
  loudness of Clips Kitty's clips with its own peaks held, whichever voice speaks it, so the voice
  is about as loud as the clip's own speech (in our test with the built-in voice, within 1 LU).
  The clip's own sound is not turned down, so where the two play together the saved video is
  louder: lower the clip's volume on the timeline under the voice if you want the voice to stand
  out. If a voice-over fails (out of credits, a voice app that closed), **Try again** beside the
  message asks for it once more; its tooltip says when that uses your credits. When the Save replaces the clip, its peaks are held just under the top (see below). Tab goes through every field of the pane in order, Script to Make voice-over.
- **Pick who speaks a voice-over:** the built-in voice (Kokoro, with the older dubbing voices for
  other languages), your own Voicebox or VoiceStudio while it is open, or **ElevenLabs on your own
  key**. ElevenLabs is a paid service: it uses your own ElevenLabs account and credits. Paste your
  key in Settings → Voice; it is checked with ElevenLabs, kept on this PC like your other keys,
  sent only to ElevenLabs, and only its last four characters are ever shown. With no voice
  picked, one of ElevenLabs' own ready-made voices speaks, never one of your cloned voices. Dubs
  can use it too when you start them in the app, and the job's log says how many characters each
  dub sent. Its samples play only in the app's Settings.
  A voice-over never switches voice on its own: when Voicebox or VoiceStudio is closed, or your
  ElevenLabs key is missing, refused or out of credits, the pane says so and adds nothing, even
  if you let the built-in voice stand in for dubs. AI Chat and other apps use ElevenLabs only when
  it is your chosen voice, at most 5,000 characters at a time and 20,000 in an hour, and every
  voice-over made with it says how many characters it sent. If a voice-over stops part-way, the
  lines already spoken are used again on your next try instead of being paid for twice. A
  voice-over stays on the clip's own tab; language tabs don't copy it.
  In Settings → Voice, a voice is saved only once it can work: **Another local voice app** once
  its address is saved, ElevenLabs once its key works, and moving through the list with the arrow
  keys saves only the voice you stop on. Removing the ElevenLabs key while it is your voice goes
  back to the voice you used before it, and the card says so.
- **OpenRouter voices, on your own OpenRouter key.** In Settings → Voice, pick **OpenRouter** and
  choose a voice maker: Gemini, ElevenLabs, Microsoft, Grok or HeyGen. Each shows about what a
  one-minute voice-over costs at OpenRouter's price today, and one is free with a daily limit (for
  trying, not for videos that earn money). They work for voice-overs, dubs, samples, AI Chat and the
  `make_voiceover` tool. It is the same key as in Settings → AI; if you have none, sign in or paste it
  right there, and your AI settings stay as they are. **Remove** in the card takes the key away again.
  If OpenRouter refuses the key, the card says so and no longer calls it ready. With the free maker, the
  editor says under **Voice** that its voices are not for videos that earn money, before you make anything.
  After a voice-over you read about how many cents it used, or that it was free. The built-in voice never speaks in its place, a
  request that may already have been charged is never sent twice, and AI Chat and other apps can use
  only the voice maker you picked, within the same limits as ElevenLabs.
- **A dub in a paid voice never starts again by itself.** If Clips Kitty is closed while it makes a dub
  with ElevenLabs or OpenRouter, the dub waits on the Queue page for your **Retry** instead of being paid
  for again at the next start. Only the app itself can retry such a dub.
- **Languages and dubs are under Translate now, and the page says what it will make.** In the
  editor, open **Captions**, then **Translate** (it was **Other languages** under **Text &
  Captions**). Above **Make language tabs** it names every ticked language, also one you ticked last time that is scrolled out of sight, and with an
  ElevenLabs dub about how many characters it will send. A language's **Voice** list follows a
  change in Settings → Voice without reopening the clip, and the Captions panel lists a language
  tab's translated captions (for a language written in another font, such as Japanese, the panel
  may still say **No captions yet**; the captions are on the timeline).
- **How close the captions are to the words:** with the built-in voice and ElevenLabs, each
  caption word starts within one video frame of the spoken word. Voicebox and VoiceStudio don't
  say when each word is spoken, so Clips Kitty times their words itself: in our tests about 87 in
  100 words were within one frame and the rest were at most about 0.14 seconds off.

- **Choose which channel a post goes to.** With two accounts of one platform connected to
  WoopSocial, the Publish window, watched channels and AI Chat can send a post to one of them
  instead of both, and the schedule shows where each post goes. With Upload-Post, pick which
  profile to post from; a profile that doesn't exist is refused instead of being created by a
  typo. A channel you chose stays the only one: if it can't be found or checked, nothing is
  posted and Clips Kitty says why. With several channels connected, AI Chat's plan card shows them
  as tick boxes, and only the ticked ones get the post. Other apps that post through Clips Kitty
  have to say which channel, or all of them. Every post keeps the channels it was made for, so
  a channel you connect later never gets an older post, also when it waits or is tried again; if
  its channel is gone, the schedule says so and Try again lets you pick another. (#359)
- **Clips Kitty makes room on WoopSocial by itself.** When WoopSocial's media library has no
  room, Clips Kitty removes its own copies of clips that are already posted, oldest first and
  only as many as needed, and scheduling carries on. Posts still waiting are never touched.
  Your clips stay in Clips Kitty, so you can post them again later. Settings → WoopSocial also
  has a Free up space button. If there is still no room, the clip waits in the schedule and
  goes out by itself once there is. (#347)
- **Failed posts are tried again.** A post that failed because the service was busy is retried
  up to three times; one that hit the day's limit goes once into the next free slot. Failed
  posts show their reason, when they are tried again and a Try again button, on Upload-Post
  too. Clips Kitty checks with the service first, so a
  failed post that went out after all is not sent again. A post to several platforms that is
  sent again uses one copy of the clip on WoopSocial for all of them. A post that waited for
  room goes out in its own slot, or the next free one, on the plan it was set to, so a backlog
  doesn't all post at once. (#347)

- **Make a plugin for your game with an AI coding assistant.** You don't have to write code: Claude Code,
  Codex, Cursor, GitHub Copilot or another assistant does it. Paste the text from
  [the new guide](docs/developers/build-with-an-assistant.md), say what your game is and which moments in
  your recording you would post, look at what it finds, use it, and post it for everybody if you like. A
  skill, `clips-kitty-game-plugin`, tells the assistant how to find the moments of any game, and every new
  plugin folder holds notes for it. The Marketplace links the guide under its list, for a game that is
  missing.

- **Plugins can read a game's score.** The plugin kit (SDK 1.4.0) reads the numbers a game shows beside
  its clock, such as kills, goals or laps, so a plugin can find "three kills in 14 seconds" without
  anybody saying it. It runs on your PC and needs no AI model. It works best when the game fills the
  picture at 1080p, and it says so when it can't read a video. For developers: `clipskitty_sdk.counters`,
  with a recipe in [the Signals cookbook](docs/developers/signals-cookbook.md).

### Fixed

- **Titles, descriptions and hashtags come in the language of the video.** The local AI often wrote
  them in English for a video in another language, so automatic publishing went out in English too.
  Now it is told which language is spoken, for all 20 languages. English videos are as before. (#379)

- **Gemma 4 no longer costs clips their title, description and hashtags.** It sometimes numbers its
  answers "CLIP 0" instead of 0, and the app threw those answers away.

- **A clip you opened in the editor keeps its video.** With "Delete each watched video's download once its
  clips are published" ticked, Clips Kitty also deleted a download that an editor project still played,
  and the project opened without its video. It now stays until no project uses it any more.

- **Clips keep the exact colours of the video they come from.** In regular vertical clips, reds and
  skin came out a little too bright and orange and strong greens too dark, and coloured captions
  were slightly off in every kind of clip. Nothing is added to the picture: it now matches the
  stream in players, in browsers and on YouTube. The frames offered as a thumbnail match it too.
  Clips you already have stay as they are. To make them again with the right colours, add the video
  again on the Dashboard and press **Process again**.
- **Clips with a look such as Warm or Golden Hour play on every phone.** In gaming and landscape clips,
  looks that shift the colours were saved in a picture format that many phones and apps can't play
  (4:4:4). They are saved like every other clip now.
- **A clip's sound stays with its picture to the very end, and is saved cleaner.** Setting the loudness
  left a tiny skip about three seconds before the end of every clip, and the last words came up to a
  tenth of a second late. The sound is now also saved at 48 kHz, as the sites play it, not at 96: in
  a file of the same size it stays closer to the original. Clips you already have stay as they are.
- **A video processed again opens in the editor as its new clips look.** A clip made again with another
  layout (Gaming / Reaction, Podcast or Two people switched on or off) opened in the old one.
  A clip you had only looked at in the editor now opens as it is now, without a question. One you
  changed there still asks which to open, and says what each choice shows.
  Two clips that start and end in the same seconds now have a file each; before, the older one
  played the newer one's video. And the question before **Process again** says what happens: a
  new clip with the same start and end as one you have replaces it, and clips the run does not pick
  again stay as they are.
- **AI Chat finds its models after every start.** When it was open as you closed Clips Kitty, it could come back
  with "No model available." and stay like that. It now waits for the app to be ready, and so does the
  Dashboard, whose list of videos could stay empty until the next video was done.
- **The progress bar no longer stays at "55%" for a video that has finished.** That happened when it
  ended while you were on a page without the bar, such as the Editor.
- **A video you add while the others are still being sent stays in the list.** The seconds after
  **Add to queue** used to clear the whole list, a video added meanwhile with it, and so did
  **Process again** with a link typed before it.
- **Watermark can be ticked on a new install.** The box on the Dashboard asked for a branding profile
  "below", and there was no place to make one. Ticking it now opens that place, and a profile made
  on the Creators page is used as well. Picking another profile there changes the videos in the
  form, and a watched channel or a waiting video keeps its Watermark tick.
- **A gaming plugin's own settings can be opened.** A plugin picked under Gaming detector could only run
  with its defaults: its settings were shown nowhere. Press **Settings** beside it, on the Dashboard or on
  Watched channels. After installing one, the Marketplace now says where to find it: under Gaming / Reaction,
  not under Pipeline.
- **Enter in the link box waits when something in the form still has to be put right.** The button waited
  already; the Enter key sent the video anyway, without the setting that was marked in red.
- **A watched channel or folder with Gaming / Reaction ticked says which layout it uses:** the one
  remembered for that creator, when there is one.
- **A clip from the very end of a video opens in the editor as quickly as the others,** with its
  framing editable, instead of as one finished picture after a minute.
- **The gaming layout picker no longer says "Head under TikTok's top bar" for a webcam at the
  bottom.** It says when the top of the head is cut off there.
- **"Snap to the webcam's border" works again** in the gaming layout picker once the app has looked
  for people. The picker also starts from the layout remembered for the creator an uploaded file
  is filed under, with **Find it** if that was the choice, and no longer marks part of the picture
  as left out in a layout that shows it all. A layout ticked **Remember for this creator's next
  videos** is remembered as soon as the file is added, not when its turn comes, and a file that
  waits keeps the layout the list showed for it.

- **A clip saved from the editor looks like the video it came from.** Saved clips came out a little
  darker than the original, and a gaming clip's gameplay and webcam a little softer. Both are gone:
  the picture is kept as it is in the original, and nothing is sharpened. The brightness is also right
  when you save a clip you made before this update; the last bit of the gameplay's detail is for clips you open in the editor, or give a
  new **Layout…**, from now on.

- **A clip saved from the editor is as loud as the clip Clips Kitty made.** After **Layout…**
  (Letterbox, Center, Two boxes, a gaming layout, or Auto from the original video), or for a clip
  opened straight from the original video, the editor played the original video's sound, which
  Clips Kitty had not levelled, so what you saved was about 7 dB quieter (in our test, -21.5
  against the clip's -15.2 LUFS). Those clips now carry the editor's new **Even Loudness** effect
  on their pieces: one setting worked out once for the whole clip, the same on every piece, so a
  cut (yours, or Auto's at each camera shot) keeps the same loudness, and each piece's peaks are
  held under the top. In our tests a clip Clips Kitty made at -15.8 LUFS saves at -14.8 LUFS after
  Two boxes, and another made at -16.0 LUFS also saves at -14.8 LUFS, so a saved clip can be
  about 1 dB louder than the one it replaces. With its sound cut every 2.5 seconds it still saves
  at -14.8 LUFS. A volume you turned down stays turned down. Whole videos and files were never
  levelled, so they save at their own loudness as before.
- **A clip's Save no longer peaks over the top.** Right at a cut, the editor's save could let a
  very short peak go a little over full volume (in our tests up to +0.3 dBTP), and a voice-over on
  top of the clip's own sound could reach it too (0.0 to +0.5 dBTP). When an editor Save comes
  back in as the clip's video, Clips Kitty now measures its sound, and only when a peak is over
  -1 dBTP runs it once through a limiter that holds peaks just under the top (-1.3 to -1.5 dBTP in
  our tests, the loudness within 0.1 LU). The picture is copied untouched, with the same length
  and the sound in sync. It takes about a second or two; a Save with nothing over is left exactly
  as the editor made it. This is Clips Kitty's own step, so it stays when the editor is updated.
  If it can't run, your Save still lands as the editor made it. Whole videos, files and language
  tabs saved to your export folder are not changed.
- **A translation that couldn't be made no longer looks finished.** When the AI wasn't running,
  refused the key or was out of credit, translating, dubbing and exporting in other languages ended
  as done with the original words kept as the "translation". Now the job stops and says why, and
  nothing is saved or exported for that language. Text you already have translated still exports
  without the AI.

- **A video whose job failed says so on the Dashboard.** It kept saying "queued" or "transcribed"
  until the next start. The Queue page still has the reason.

- **The posting schedule matches WoopSocial and Upload-Post.** A post deleted or moved on
  their sites used to stay in the schedule as it was sent, still holding a place in the
  posts-a-day plan. Now the schedule checks what is really there when it opens, every minute
  while it is open and every 15 minutes in the background: deleted posts leave it, moved times
  show, and Upload-Post users see their posts there too. Posts that went out keep their link
  there, also the ones sent right away. A slot that becomes free, also between two other posts,
  goes to the next clip you publish. "Space them out" now follows the posts a day and the
  hours you set on Upload-Post too, and a clip switched off for one platform in the Publish
  window is no longer sent there. A clip that still has a post waiting
  on a platform isn't sent there a second time until that post has gone out, so no scheduled
  post drops out of the schedule. The schedule names the clip whose post was deleted, and shows
  which service each post is on. Try again on a WoopSocial post that failed before its planned
  time keeps that time. (#248)
- **The posting schedule works with the keyboard.** It opens with the keyboard in the window,
  Tab stays inside it, and Escape closes it and goes back to the Schedule button.
- **YouTube downloads no longer sit at one percentage forever.** When a download, or the look
  at the video before it, gets no data for a minute and a half, Clips Kitty now tries it once
  more over IPv4, carrying on from what it already downloaded, and the progress bar says
  "Download stalled, trying again over IPv4". If that try gets no data either, the download
  stops with "The download stopped twice. Check your internet connection, then press Retry."
  instead of waiting forever. Cancel and Delete now also stop a download that gets no data. Downloads that move are
  made exactly as before. (#219, #285, #331, #333, #338)
- **Clips no longer end on the first sound of the next word.** Every clip runs a moment past
  its last word so that word is not cut off. When the next sentence, often the next speaker's,
  started inside that moment, the clip ended on its first sound. Now that moment stops just
  before the next word and never cuts into it. When the transcript puts the next word right on
  the last one, the clip listens for where the last word's sound really ends and stops there, so
  the speaker always finishes their word. Where the transcript
  runs the two words together, the clip stops at the quietest moment between them instead. When
  someone starts talking inside that moment with words the transcript missed, the clip stops in
  the pause before them. In
  talk with no punctuation, a clip that ended mid-sentence with the next words said at once now
  runs on to the speaker's next pause, up to 8 seconds later, and a clip no longer ends on a
  sentence that trails off ("...or your") when the talk goes straight on. Clips with a pause after their
  last word are unchanged. (#249)
- **No more leftover folders in your temp folder.** Every start of Clips Kitty left a `tmp...`
  folder in `%TEMP%`, and an animation or render still running when the app closed could leave more.
  The engine now keeps its temporary files in a `tmp` folder inside its own data folder, and each
  time it starts it clears out the folders an earlier run of the app left there, and only those.
  Nothing else in `%TEMP%` or in that folder is touched.
- **Closing the app in the middle of a render no longer leaves its files in the clip's folder.**
  The half-made clip's captions file and in-between video stayed next to your clips. They are
  now removed when that video renders again, as it does when the job carries on at the next start.
- **The ChatGPT plan sign-in is only offered when it can start.** Some builds carried part of
  OpenAI's Codex but not the Codex program itself, so Settings → AI offered a ChatGPT sign-in that
  could never begin. It is now left out there, and anything that asks for it is told plainly that the
  Codex program isn't included.
- **Arabic titles on thumbnails are joined and read from right to left.** Thanks to @DrEssam97. (#369)
- **Translated captions burn in when a clip's title has a comma, a quote or a bracket.** Thanks to
  @Andretuta. (#236)
- **The first clip of a spaced Upload-Post batch goes out right away** instead of being refused.
  Thanks to @Mob1OO. (#358)
- **Cancel stops a video at once while its clips are made, on every PC.** (#370)
- **Stop queue stays stopped.** A watched channel's new video no longer starts the queue again while the
  last one finishes. It waits, and the channel says so.
- **Converting a video to H.264 shows how far it is** and how long it still takes. (#373)
- **Setup says when Clips Kitty's engine isn't running,** what to do about it, and opens the logs folder
  for a bug report. An engine that stops while it starts is started once more. (#372)
- **An update that fails says so,** with the reason and a Retry button, and keeps a log. Thanks to
  @Aaqibhafeezkhan. (#245)
- **Gaming and sports say when Gemma 4 can't see pictures.** Gemma 4 downloaded before autumn 2026 sees
  every picture as black in today's Ollama. The video's log says so now: download the same model again
  on the Models page.

### Changed

- **Clips Kitty asks before it closes in the middle of work.** Closing the window used to stop a video
  without a word. Now one box names what is not finished (a video, a clip being made again, a
  translation, a Layout change, a thumbnail, an animation, an export, an upload, a download) and says
  what happens to it: a video goes back in the queue and carries on the next time you open the app, a
  post that was being uploaded is never sent again by itself. **Keep going** is the default. It is one
  question even with a model download or an export in the editor on top, which used to ask one after
  the other. With nothing running it closes as before.

- **Setup says how big its download is.** The first page said "about a minute". It now names the AI
  model your PC gets and its size (3 to 17 GB, depending on your graphics card), says that the time
  depends on your internet connection, and shows the same size while it downloads. When the model is
  already there, it says so.
- **Set up OpenRouter works when Settings is already open.** After **Run setup again** in Settings the
  link closed setup and stayed where you were. It now goes to the OpenRouter setup.
- **Setup warns a PC with less than 16 GB of memory.** One friendly line says that AI on this PC may be
  very slow or stop partway, with **Set up OpenRouter** (your own key) as the easy way. You see it on
  the first page, before the AI model starts to download. It never stops you, and Settings, under
  Setup, says the same. PCs with 16 GB are not warned, even when graphics
  keep a part of it.

- **The app now runs on Electron 45 (Chromium 156).** It was on Electron 31. This brings two
  years of Chromium security fixes, and it is the change a community contributor made so the app
  can start on macOS (#259). Your settings carry over. File pickers now open in the
  folder you picked from last time, for each kind of file (videos, music, images, plugin folders).
  Running the app from source needs Node.js 22.12 or newer, building the installer 22.19.
- **Animations run on HyperFrames 0.10.33.** It was 0.9.94. Renders that use no WebGL no longer
  refuse to start, and their headless Chrome moves to 158.0.8127.107. Running animations from source
  needs Node.js 22.19 or newer; a checkout uses the Node that `scripts/fetch_node.py` puts in
  `vendor/node` before the one on PATH.
- **Clips Kitty Editor is updated to the newest Concat (0.2.14).** Projects you made in Clips Kitty
  3.0 open as you left them: their cuts, captions and caption looks, gaming sections, language
  tabs and voice-overs, and animations. The first time one opens it is converted to the new
  editor's project file, and the original file is kept beside it.
- **Changes from the app go into the editor as one step.** A new layout, language tabs or an
  animation added while the project is closed is now made by the editor itself, all of it or none
  of it, so a project is never left half changed.
- **Your AI apps still edit the open project in the new editor.** With **Let AI apps edit the open
  project** on (Settings → AI → Connect AI apps, off until you turn it on), Claude Code, Claude
  Desktop or Codex on your PC can change the project open on the Editor page through the editor's
  own MCP server, `clips-kitty-editor.exe --mcp window`. Each change is on screen at once and one
  Ctrl+Z takes it back. With the switch off, no app on your PC can reach the editor. Clips Kitty's
  own MCP server (animations, clips, posts, AI Chat) works beside it, as before.
- **See and move what the crop cut off, in the new editor too.** A tall clip from a wide video
  still opens as the wide video with the cut-off sides shown faded around the frame; you slide
  each camera shot left or right and it stays where you put it, the shots you don't touch keep
  following the action, and right-click → **Automatic framing** puts a shot back. Projects made in 3.0 keep their framing.
- **Updated the engine's download, voice and build packages.** Kick downloads use a newer
  curl_cffi, Piper voices run on piper-tts 1.8, and the YouTube upload library and the app's
  updater got their latest fixes. The object tracker stays on its current version, because newer
  ones bring an extra online add-on that Clips Kitty does not use.
- **Running from source installs versions that fit together.** A fresh install gets a yt-dlp and the
  YouTube scripts it asks for, a curl_cffi with a security fix, and a PyTorch that can still load the
  game-sounds model.
- **Running from source: the editor is set up by one command.** `py scripts/fetch_editor.py` in the
  Clips Kitty folder downloads and checks it, and the app finds it there by itself, with no variable
  to set.

- **New Clips Kitty plugins no longer wait for an app update.** A plugin made by Clips Kitty itself, or
  a new version of one, now shows up in the Marketplace within a day of being on the
  [Awesome Clips Kitty](https://github.com/ColinGPT9/awesome-clips-kitty) list, or when you press
  **Check for new pipelines**, marked ✓ Official.
  Everybody else's plugins already worked that way, and still do.
- **A text watermark can use the editor's fonts.** A new one starts in Montserrat; one you saved keeps
  its font. (#368)
- **Point at a gaming layout card and it says what the layout does.** The tips beside
  **Gaming / Reaction** no longer describe only a half and half split.

## 3.0.0 (2026-12-06): the Clips Kitty Editor, animations and AI Chat

A full video editor now comes inside the app: Edit on any clip opens it in Clips Kitty
Editor, with its cuts, captions and framing ready to change. Animations can be added from
AI Chat or by hand, AI Chat can clip a video you attach, and the editor and animations
work straight after installing. This release also fixes 13 problems reported on GitHub,
takes in fixes from seven contributors, and moves Clips Kitty to the Apache-2.0 licence.

### Added

- **The editor comes with the app.** Clips Kitty Editor is now inside the installer and the
  Microsoft Store package, so the Editor page works straight after installing, with nothing else to
  download or unzip.
- **Animations work straight after installing.** The installer and the Microsoft Store package now
  carry everything the animations need (Node.js, HyperFrames and its headless Chrome), so there is
  no Node to install and no browser download before your first animation.
- **Connect your own AI apps.** New in
  Settings → AI, **Connect AI apps** gives copy-ready setup lines for Claude Code, Claude Desktop,
  Codex and other apps on your PC, and a switch (off by default) that lets them edit the open
  project, each change with a notice and one **Ctrl+Z**.
- **Animations by hand, and a GG pop for gaming clips.** The editor's Library has a new
  **Animations** tab: browse HyperFrames' ready-made animations with their previews, fill in the
  words and colours, pick the time and click **Add**, with no AI. It lands as its own layer and one
  **Ctrl+Z** takes it away; click it later to change its settings or delete just that one. First in
  the list is our own **GG pop**: a big "GG" (or "GG WP", "NICE") that pops in over the game after a
  kill, readable over any game, in every split layout. AI Chat can pick it too.
- **Changing a clip's layout no longer closes the editor.** Pick another layout with **Layout…** on
  the Editor page and it goes straight into the editor as it shows your clip: no blink, unsaved
  changes kept, and one **Ctrl+Z** takes it back. It works on gaming clips in every layout, with each
  section still linked to the main video. If the editor is exporting or has a window open, the bar
  says so and nothing changes.
- **Attach a video to AI Chat.** Click the paperclip, or drag a video from File Explorer onto
  the AI Chat panel, then send it with nothing typed to clip it, or write a clear instruction
  ("clip this video about the car chases", "open it in the editor"). It is clipped with your
  Make Shorts settings, Gaming included, and one line in the chat follows it to "Made 4 Shorts
  from a 12-minute video.", with a Stop button while it runs. Ask for an animation on its
  Shorts once they are made. Posting still needs your click on the plan card. The video stays
  on your PC, nothing is uploaded, and AI Chat can only use the file you attached.
- **Animations are layers in the editor.** An animation added with AI Chat (a lower third,
  a subscribe button, a title card) now opens in Clips Kitty Editor as its own layer on top of the
  captions, so you can drag, trim, resize, fade or delete it like anything else, and your export
  shows it exactly as the editor does. Ask for one while the clip is open in the editor and it
  appears there as a new layer. It works the same on gaming clips in every layout.
- **Ask Clips Kitty is now AI Chat, and it is easier to find and to set up.** The chat panel has
  a new name and a sparkle icon, and hovering it says what it does and that Claude and other AI
  apps can use the same MCP server. An AI Chat button at the top right of every page (the
  Editor page too) brings it back after you close it, and the + in its header (or Ctrl+L)
  starts a new chat, as in VS Code. Its model picker works like Settings → AI:
  choose Ollama, OpenRouter or Provider key, then pick from that source's models only. In
  Settings → Appearance you can dock it on the left instead of the right, which helps with more
  than one monitor. Scrollbars and menus now use the app's navy colours instead of grey, and the
  chat's examples suggest a HyperFrames animation and posting Shorts.
- **Languages are now listed in your own language, with their own name in brackets.** In
  Settings, the Voice card, the YouTube form and the editor's Other languages, a language reads
  "Chinese (中文)" when the app is in English and "英语 (English)" when it is in Chinese, so you
  can always find your way back after choosing the wrong one. Language tabs in the editor are
  named the same way, "Translating into Spanish (Español)" names the language instead of its
  code, and "Dub the voice" is remembered like the languages you picked.
- **Subtitles and dubbing moved into the editor.** They are now in Clips Kitty Editor's own
  Text & Captions page, under Other languages, next to its captions. The button at the top of
  the Editor page is gone, and nothing covers the editor while you pick languages, voices and
  words to keep.
- **Phone preview in the editor.** Pick TikTok, Instagram Reels or YouTube Shorts under Clips Kitty
  Editor's preview to see that app's buttons and text over your 9:16 clip. Captions, titles, webcams
  and Game UI under them get an amber outline with a tooltip, the app's safe area edges become snap
  lines, and it is never in your export. The editor remembers your pick, and starts on the app your
  clip's captions were made for.
- **See and move what the crop cut off.** The editor now opens a clip as the original wide
  video, with the cut-off sides shown faded around the frame, and you slide each shot left or
  right. Each shot starts where the AI framed it; right-click a shot and pick Automatic framing
  to put it back. Layout… has a new Two boxes choice: two crops of the video, one above the
  other, each sliding on its own. In a gaming clip, the webcam and the other parts slide the
  same way inside their boxes.
- **Captions use the editor's looks.** The Caption style on the Dashboard and in a video's
  settings now offers Clips Kitty Editor's 45 text presets, in their own fonts, with Small,
  Medium or Large and Bottom, Middle or Top, as the editor's Captions sheet has them, and a
  live preview. A clip's captions look the same burned in as they do when you open it in the
  editor. The old caption fonts, colours, all caps, word highlight and animations are gone; a
  style you saved before becomes the nearest preset.
- **Gaming clips open in the editor as layers, and captions stay on one line.** A gaming
  clip opens in Clips Kitty Editor with its gameplay, webcam and game UI as their own layers,
  placed as the clip had them, so you can move or resize each one. Layout… at the top of the
  Editor page switches between the 11 gaming layouts and keeps your cuts and captions; it can
  remember the layout for that creator's next videos. Other clips get Automatic, Letterbox and
  Center there. The layers of a gaming clip are tied together: cut, delete, trim, split or
  speed up one and the others do the same. Captions now fit on one line: up to 3 words (your
  words per caption), fewer when they don't fit, so a caption no longer shows two words with
  one below. In the editor, stretching, moving or resizing one caption changes them all, and
  each keeps its own words. A Layout change starts right away, even while a video is being
  processed.
- **One editor, and "Clip Editor" is now "Clips".** Clips Kitty Editor is the only editor: the
  old small editor (Edit this clip) is gone, and every Edit opens the clip in Clips Kitty Editor.
  Subtitles and dubbing in 19 languages are under "Other languages…" at the top of the Editor
  page, and the words you change on your captions there go to your translations once you export.
  YouTube upload and your published links are in the Publish window. Publish and Publish all
  are always on the Clips page; with no account connected, the window says how to connect one.
  The Clips page's "Make clips again…" button is gone. A few of the old editor's
  tools come back in later updates: the word tools, Swap speakers, plugin suggestions, Duck under voice
  and the AI edit chat. Sharpen is in the editor as the Sharpen effect. For now the Publish window sends a clip with its own title and
  description to every platform, without a first comment.
- **A full editor, inside Clips Kitty (when the editor is installed).** The new Editor page
  holds Clips Kitty Editor, a full timeline editor with tracks, captions, sound and export,
  based on Concat. "Edit" on a clip opens that clip in it with the AI's framing kept, its
  cuts as pieces you can drag back, and its captions as text you can change. "Edit a whole
  video" on the Editor page opens a Library video whole, in its own shape or in 16:9, 9:16, 1:1 or 4:5, and you can open a file
  from your PC the same way with no AI run. When you export a clip there, it becomes that
  clip's video in the Library; a whole video or a file is saved to your export folder under
  the name you give it in the Export window (it starts as "name - date"). If the clip was changed meanwhile (made again, for example), the export is saved next
  to it instead and nothing is replaced. After that, anything that would make the clip
  again from the AI's version (Re-render in the clip's panel, burned-in subtitles and
  dubbing in other languages) asks you first, and Make clips again and Storage clean-up leave it alone. No
  end card is added to what the editor exports. Without the editor installed, Clips Kitty
  looks and works as before.
- **Publish from the editor, and the editor opens straight on your clip.** "Edit"
  now goes straight to the clip with its name and progress at the top, instead of showing your
  projects first. A Publish button at the top of the Editor page opens the same publish window
  as the clip's Publish on the Clips page, once your export is saved as the clip's video.
  A whole video or a file now starts in its own shape ("Same as the video"), so a 9:16 video
  stays 9:16, and "Edit whole video" is no longer on the Clips page.
- **A built-in voice, and your own voice apps.** Clips Kitty now has its own voice for
  English, Spanish, French, Hindi, Italian and Portuguese. It runs on your PC with no
  account and no internet, and its voices may be used in videos that earn money. Dubbing
  uses it for those languages unless you pick another voice; the other dubbing languages
  keep the voices they had. In Settings → Voice you can instead use your own Voicebox,
  VoiceStudio or another voice app running on this PC, for more voices or a copy of your
  own voice. Clips Kitty doesn't install or start those apps, and only ever talks to
  this PC. If your voice app is closed, a dub stops and says so instead of using a voice
  you didn't pick. A voice that may not be used in videos that earn money carries a
  "not for monetised videos" tag.
- **A dub that wasn't made no longer says "Exported".** If the voice you picked can't speak,
  the dub ends as failed and tells you why. The same if it stops part-way or sends silence:
  you never get a dub that goes quiet after the first sentences.
- **Export in other sizes, qualities and formats** (#177, #203). Settings → Export sets
  what the Export button makes. Original, the default, still saves each clip exactly
  as Clips Kitty made it. Custom makes a new file from 720p to 2160p, in another shape
  (filled by cropping, a blurred background or colour bars), at Smallest file, Balanced,
  High or your own quality, as H.264, HEVC or (with a graphics card that makes it) AV1,
  with its frame rate and sound, and optionally kept under a size you set (a tick box,
  off by default). The card shows about how big a minute comes out, and warns when your
  choices would enlarge a tall clip's picture or your size limit is too small for long
  clips.
  Custom exports are made in the background, beside the processing queue rather than
  behind it, with a progress bar, Cancel, and the file's size and resolution when done.
- **Make clips again** (#190). Clips made with settings you didn't want, such as 60+
  second clips, can be made again from the Clips page with other settings, without
  adding the video again. Clips you edited, published, scheduled, exported or starred,
  translated or exported in other languages, or sent to a campaign are kept exactly as
  they were, video file included, as are clips still being published or exported, 16:9
  Longform clips and match reels; a new title, description or hashtags you gave a clip in
  another version of Clips Kitty counts too, an edit you applied counts even if making it
  failed, and an export counts even after you take the star off or wipe a creator's
  learned memory. Clips made before this update, or in another
  version, are kept too, unless the new settings find exactly the same moment again: then
  that clip is made again with them and keeps its title. The others are replaced only
  once every new clip is made, and one made again shows its new video straight away.
  If it fails, can't make one of the new clips, or you cancel it before it starts
  replacing, the clips from before stay exactly as they were. If Clips Kitty is closed
  while it works, every clip it was keeping has its own video back the next time it
  starts. It waits while one of the video's clips is being published or exported.
  When it's done, the Clips page and the queue say what changed, or that no new clips
  were found. A video made into one whole clip, like a watched channel's Twitch clips,
  shows that as a Whole video switch you can untick to let the AI pick moments instead.
- **WoopSocial: make a smaller copy when a clip is over 100 MB** (off unless you tick
  it). A clip WoopSocial would refuse is sent as a copy under about 95 MB, which is
  deleted once it's sent.
- **12 new caption fonts** (#174): Anton, Archivo Black, Bangers, Barlow ExtraBold, Bebas
  Neue, Bowlby One, Kanit ExtraBold, Lilita One, Passion One Black, Poppins ExtraBold,
  Russo One and Titan One, built into the app (SIL Open Font License), so clips look the
  same on any PC. A language whose letters a font doesn't all have still gets a Windows
  font that has them.
- **Animated captions** (#174): captions can pop, fade, bounce or slide in, or fill word
  by word like karaoke. None, the default, keeps captions as they were.
- **Caption safe zones** (#174): keep captions clear of TikTok's, Reels' or Shorts' own
  buttons and text. A caption with one word too long to fit between the buttons is made
  a little smaller, and so is a Chinese, Japanese or Thai caption (written without
  spaces) that is too long. Off by default.
- **Caption looks** (#174): Classic, Bold pop, Clean fade, Karaoke, Bounce and Slide up
  fill in every caption setting with one click. Classic is the look captions always had.
- **Caption previews show the new looks** (#174): the caption example plays the animation,
  shades what the chosen app covers and puts the caption where it will sit, and the Clip
  Editor's caption preview uses the new fonts.
- **Remote rendering: update both PCs** (#174). A render PC on an older Clips Kitty now
  says it needs an update and takes no clips, instead of making clips with the new caption
  looks in plain Arial.
- **About this creator** (#174). On the Creators page you can write up to 600 characters
  about a creator: who they are, what their videos are about, which moments matter. The
  AI reads it as background when it picks clips and writes titles, descriptions and
  hashtags, from the first video on. It adds no points by itself, wiping a creator's
  learned memory keeps it, and left empty nothing changes. With cloud AI on your own key
  it is sent to that provider with the rest of the request, like what was learned.
- **Free sound effects, ready for the new editor** (#155). 56 short sound effects
  (clicks, dings, hits, risers, zaps), public domain (CC0), now come with Clips
  Kitty. Placing them on a clip arrives with the new editor.
- **Ask Clips Kitty is a chat panel at the right of the window, on every page.** Like a
  chat extension in VS Code, it stays docked beside whatever page you are on, and the
  page makes room for it instead of being covered. Your conversation carries on as you
  change pages, and it still knows which page you are on and which clip you have open.
  Close it with its X and bring it back with the Ask Clips Kitty button in the
  sidebar or Ctrl+Alt+I. Drag its left edge to make it wider
  or narrower. It remembers whether it was open and how wide it was. It replaces the box
  at the bottom of the dashboard and the one on the Clips page. On the Editor page, Clips
  Kitty Editor makes room for it too: the editor's window follows the page as the panel
  opens, closes or is dragged, and the panel knows which clip is open in the
  editor (gaming clips included). While you are typing in the editor, Ctrl+Alt+I goes to
  the editor: click the sidebar's Ask Clips Kitty button, or press Ctrl+F6 first. A clip
  with animations added by Ask Clips Kitty says, when you open it in the editor, that
  they are not carried there and an export from the editor leaves them out.

- **Choose the model for Ask Clips Kitty in the panel itself.** Three dropdowns, in this
  order: Ollama (the models on your PC), OpenRouter, and Provider key (only the providers
  you added your own key for or signed in to; with none, it says "Add a provider key in
  Settings"). The one holding the model in use shows it, highlighted. Each model says
  whether it can use tools, which the panel needs. Choosing here only changes the panel:
  your clips are still picked by the model in the sidebar. The panel never moves to a
  paid cloud model on its own. On OpenRouter, it only goes to providers that support
  tools, and says so plainly when a model has none.

- **The box plans posts and you press the button.** Ask Clips Kitty no longer posts or
  schedules by itself: it shows the plan as a card, and nothing goes out until you press
  Upload these or Schedule these.

- **A new tool for AI agents (MCP): `set_clip_text`.** It changes a clip's title,
  description or hashtags, as editing them in the app does, and never posts anything.

- **Two new tools for AI agents (MCP).** `start_queue` presses the Queue page's Start
  queue button, so a video an agent queued starts processing, and `clip_posts` tells
  where each clip was posted and gives the link once a post is live. The MCP server
  also reads emoji in requests correctly on Windows now; before, they could come
  through garbled or stop the server.

- **Optional Clip updates.** App-wide Approve/Deny cards, private Discord
  updates and an Away from desk approval gate, with local-model wording and
  plain-text fallback. Includes a configurable attorney joke popup. Off by default.

- **Connect your Twitch account** (new).
  In Settings → Connected accounts you register a free Twitch application once (the card
  lists the steps), paste its Client ID, then sign in on Twitch's own page with a code.
  No Clips Kitty account is needed, and the sign-in is kept encrypted on this PC. Twitch is
  asked only for the permissions you tick, and none is ticked to start with. An account
  that needs signing in again shows Reconnect, which asks for the same permissions.
- **Watch my channel.** Adds your connected channel to Watched channels with the same
  choices as Add a channel (from Settings: your Generate settings, and clips wait for
  you). Its new videos are then found through your connection, and
  through the public video list, as before, whenever the connection needs reconnecting or
  Twitch doesn't answer, so the watch keeps going.
  If you disable or uninstall a Gaming detector while the Watch form is open, it
  returns to **All games (Clips Kitty)** so adding a channel still works.
- **Viewer nominations.** With the chat permission ticked you can start and stop
  collecting !clip, !chaos and !funny from your channel or a channel you watch, with command
  counts and a timeline for each stream. After a broadcast ends, Clips Kitty looks
  for its matching Twitch recording and keeps checking for up to six hours, including
  across restarts. In Connected accounts, use **Bind recording** to check the recording
  against your stream clock and confirm the offset. The complete downloaded recording
  can then use those mapped nominations. These workflows still need live-account verification.
- **For people who make pipelines:** a pipeline you allow can read your channel's Twitch
  details, link to a moment of the Twitch VOD it is clipping, and make a Twitch clip of
  that moment, all through Clips Kitty and never with your Twitch sign-in. Links and clips
  work when the video is the whole Twitch broadcast, as Watched channels downloads it. A
  pipeline can't clip your live stream.
- **For developers: a weekly check for new HyperFrames versions.** Every Monday a GitHub
  Actions run asks npm for HyperFrames' newest version, renders one animation with the
  pinned version and with any newer one, and turns red when an update is waiting, with the
  exact steps to take it. `python scripts/update_hyperframes.py` does the same on a PC
  (`--check`, `--try`, `--apply`). Nothing is updated without a pull request.

### Changed

- **Clips Kitty is now Apache-2.0.** It was AGPL-3.0-or-later. Fork it, change it and
  ship it, commercial use included; keep LICENSE and NOTICE with your copy.

- **The Clips Kitty end card is now off by default.** Clips no longer end with the
  2.9-second card unless you want it. If it was on, this update switches it off once.
  To add it again, tick **Add the Clips Kitty end card to every clip** in Settings ›
  Branding, and it stays on.
- Plugin local-model requests now share their requested timeout between checking
  model capabilities and generating an answer. A capability check that uses the
  budget no longer starts another full-length request.
- Plugins can reuse validated results in an app-managed cache without changing
  their installed files, and can see the runner's actual deadline to finish
  optional review before it expires. Unavailable cache storage does not stop a run.

Clips are framed and chosen in two new ways, on for everyone. Either can be turned off
with one line in your settings file: `%LOCALAPPDATA%\Clips Studio\settings.yaml` in the
installed app (`config/settings.yaml` if you run Clips Kitty from its code). Restart Clips
Kitty after you change it.

- **Framing follows the cut, and a clip opens on the person's face.** In an edited video,
  a new shot could open framed on where the last shot's person stood, and move to the new
  person only about a second later, and many cuts were missed or caught a few frames late.
  Now cuts are found to the frame, and the crop moves to the person in the new shot on the
  cut itself. A clip usually opens on the person's face, where it used to open on their
  body and slide over to the face during the first second. A shot with nobody in it opens
  on the centre (or keeps the last framing, with `shot_aware_no_subject: hold` under
  `tracking:`) until someone clearly visible appears. Framing takes about a third longer
  on a video with many cuts, and a little longer on handheld footage. Only the standard
  crop changes: Podcast (which has its own entry below), Gaming / Reaction layouts and Sports
  frame their own way. To frame as before, add the line `shot_aware: false` under `tracking:`.
- **Clip selection 2.** The moments found from the sound, the picture and chat are scored
  by your AI model eight at a time, so they no longer all fall back to a flat 50 when a
  local model runs out of room scoring them at once. A long video's later moments are no
  longer crowded out by its first half, and a transcript pick scored below your minimum
  score no longer hides a moment it overlaps. A clip's start no longer skips past the line
  it was picked for, and a clip that would start partway into a sentence goes back to where
  the sentence begins, up to 8 seconds earlier. Videos scored as gaming (Gaming / Reaction,
  or Vertical Live's Gaming / reaction choice) and Sports matches choose clips as before,
  and so does Longform unless you add `longform_selection: 2` under `scoring:`. To choose
  clips as before, add the line `selection: 1` under `scoring:`.
- Podcast mode now frames whoever is talking in each shot (not the person moving their
  mouth most), follows a new speaker in a long shot, and snaps on every camera cut.

### Fixed

- **Intel Arc graphics are used when Clips Kitty runs from source on Intel's PyTorch (XPU)
  build** (refs #227), instead of always falling back to the CPU and choosing the smallest AI
  model. Detection, pose tracking, reactions and game-sound tagging use the card, and VRAM-based
  model advice reads the Intel GPU's memory too. Whisper stays on the CPU because its engine has
  no Intel GPU path. The installed and Microsoft Store apps are unchanged: they ship CUDA or CPU
  PyTorch and still run on the CPU on Intel graphics, with the same message as before. Running
  from source on an Arc or Core Ultra GPU without the XPU build, preflight names the card and
  says how to install it. If the tracking model fails its first test on the GPU, only tracking
  moves to the CPU, unless the error says the card itself failed. Thanks to [@ZunulNoor](https://github.com/ZunulNoor) (#330).
- **"Add a lower third that says GG" works in AI Chat.** A lower third with two lines now
  takes just your words and leaves its other line blank, instead of refusing or showing the
  block's sample words.
- **Captions clear in the quiet parts of a clip** (#228). A caption used to stay on
  screen through a pause when the words either side of it were in the same caption. Now
  a pause of more than 0.8 seconds ends the caption and the next word starts a new one,
  and no single word keeps a caption up for more than 1.2 seconds. Captions you edited
  yourself keep their times.
- **A clip's cuts and mutes stay on the same moments when you change its start or
  end** in its details or with the AI chat. They used to move by as much as the start
  did, so a cut word could come back and a moment you kept could be cut. A clip you make
  longer now plays the part you added.
- **Deleting a clip no longer deletes another clip's video.** When Process again finds a
  moment that starts and ends in the same seconds as an older clip, the two share one
  file; deleting either one used to delete it, and the other clip had nothing to play.
- **A forced encoder setting now applies everywhere.** Setting `video.encoder` in
  settings.yaml (`cpu`, `nvenc`, `amf`, `qsv`) used to reach only two of the places that
  encode video, and the rest followed it only after one of those two had run. It now
  applies to every render from the start, and a forced encoder that doesn't work on this
  PC is tested once rather than before every encode. `auto`, the default, is unchanged.
- **Kick VODs download again** (#264, #325). Kick changed how it serves VOD details, so
  every Kick VOD failed with "Unable to download JSON metadata" before downloading.
  Clips Kitty now needs yt-dlp 2026.11.23 or newer, which reads the new API.
- **Clips are made again with FFmpeg 9, and a run whose clips all fail now says so** (#281).
  FFmpeg 9 dropped a setting Clips Kitty used on every clip, so on a PC running Clips Kitty
  from the source code with its own, newer FFmpeg, every clip failed, and the app said
  "No clips from this video, and nothing went wrong". The installed app was not affected:
  it brings its own FFmpeg. Clips Kitty now uses the setting's newer name, which works on
  old and new FFmpeg alike. When every clip of a video fails while being made, the job now
  fails with the reason in plain words, and the video says the clips failed and what to do,
  instead of suggesting a lower Minimum score. A job that also makes the 16:9 version still
  makes it, and then says the 9:16 Shorts failed. If the reason is an FFmpeg Clips Kitty does
  not support, it says so and points to the FFmpeg that comes with Clips Kitty
  (`python scripts/fetch_ffmpeg.py` when running from source), which is now fixed to one
  tested version and checked before use, so a build can't pick up a newer FFmpeg by surprise.
- **A video added with "Upload video file" now keeps every setting you chose for it.**
  The chosen Gaming detector or Marketplace pipeline, Sports, the clip direction, Gaming
  scoring and the Rate, Understand and Suggest edits plugins were left out for uploaded
  files, so they ran with Clips Kitty's own scoring instead. Pasted links were not affected.
- **Longform no longer fails with "concat join failed" when a video's title has an
  apostrophe** (#197), as in "I'll" or "Let's". Clips of such a video also keep their
  end card, which they had quietly been made without, and its story reels join again.
- **A clip no longer plays for a few seconds while its card says a minute** (#213). When
  the graphics card stopped decoding a clip partway, the rest was dropped and the clip
  was saved anyway. It now finishes on the processor, and a clip that still comes out
  much shorter than planned is reported as failed instead of saved.
- **"Use standard processing" on a gaming video that Vertical Live turned away now makes
  it with Gaming / Reaction,** the split-screen layout. It used to score the clips as a
  game but frame them with the plain crop, facecam and all.
- **A bug report sent from the app now describes the video you picked in it,** not
  whichever video was processed last.
- **Basketball clips that cut to a close-up no longer start the close-up off-centre and
  jump onto the player.** A close-up that moved fast from its first frame was taken for a
  fade, and the crop kept the wide shot's framing over it until the "fade" ended.
- A basketball close-up no longer slides off the player onto a fan or the empty seats at
  the side of the picture.
- **Clips no longer open with a black moment on Reels, TikTok, Shorts and other apps,**
  and story reels no longer flash a frame of the end card between moments.
- **In Soccer clips the crop now jumps to the new shot on the cut instead of sliding
  across it**, a cut straight out of a fast pan included, and on a fade into a replay it
  jumps as the fade completes. A fast pan is no longer taken for a cut, which made the
  crop jump and start looking for the ball again. Each shot also opens on the play,
  where it could open beside it and slide over during its first seconds.
- **Fixes from testing this release and from your bug reports:**
  - In the editor, a clip's **Export** button now says **Save**, because it saves your edits
    into the clip on the Clips page. A whole video or your own file keeps **Export**, which
    makes a new file in your export folder.
  - **Tab** works on the editor's **Animations** page.
  - AI Chat no longer says it made an edit it didn't make, and its error messages say more
    plainly what went wrong.
  - Animations no longer fail when the PC is busy.
  - The end card stays off unless you tick it.
  - Voices and dubbing no longer close Clips Kitty when your Windows user name (and so the
    install folder) has letters outside English, like José.
  - Kick channel watch finds new videos again. Kick changed its video links; a watch made
    before the change keeps what it already saw, so old videos aren't queued again.
  - The installer now carries Clips Kitty's licence and notice, and the licence texts of the
    open-source parts it ships. It is built only from library versions that meet
    requirements.txt, with newer certificates and HTTPS fixes.
  - Downloads no longer sit at 8% until half the video has arrived (#219, #285, #331, #333,
    #338).
  - Converting an AV1 video shows "Converting video to H.264 (one time)", and Cancel stops
    it (#309, #314, #332). With more than one video queued, Cancel stops the running one,
    not the next download (#315).
  - A damaged PyTorch install is named as such, with how to fix it, instead of "running on
    CPU, nothing to do" (#223, #244, #263).
  - An NVIDIA driver older than 580 is reported as "update your driver", not "no GPU"
    (#280, #311, #317).
  - Setup waits for the built-in AI runtime to finish starting instead of showing
    "not reachable", and one broken Windows certificate no longer stops online features
    (#280).
  - A model download that stops moving ends with an error after 10 minutes, and Try again
    works, instead of waiting at 99% forever (#229).
  - When the engine doesn't start, Clips Kitty keeps a `logs\engine.log` and says the
    engine is down, instead of blaming Ollama (#272, #341).
  - An export Windows refuses to write says why, instead of a bare error 500 (#255).
  - A file that isn't a video can no longer get into the video list (#266).
  - At 150% zoom the sidebar scrolls on its own, with no second scrollbar (#321).
  - Running from the source code: transcription works on Python 3.12 again (#299); an
    FFmpeg older than 5.1 is stopped with the command to get the tested one; an NVIDIA PC
    with a CPU-only PyTorch is told which command installs the GPU build (#281); and the
    README now asks for Python 3.11 and Node.js 22 LTS and explains the cu130 PyTorch,
    the NVIDIA driver and the Clips Kitty Editor download.
- **Fixes from contributors, thank you:**
  - German reads more naturally across the app, by [@nl-code-max](https://github.com/nl-code-max) (#339).
  - 173 more Bengali strings are translated, by [@khavjhav](https://github.com/khavjhav) (#260).
  - The setup window no longer cuts off its buttons on a short screen, by [@jjchann03](https://github.com/jjchann03) (#271).
  - The pass that looks at a video's frames now shows its progress instead of running
    silently, by [@Seyamalam](https://github.com/Seyamalam) (#268).
  - xAI transcription sends the language, so its requests are accepted, by [@thestoicsage](https://github.com/thestoicsage) (#282).
  - PyAV stays below 19, so transcription works from the source code on Python 3.12, by
    [@AhsAhyan](https://github.com/AhsAhyan) (#329).

---

## 2.1.0: Basketball, and a Marketplace for new pipelines

Basketball joins Soccer under Sports, and the new Marketplace installs pipelines and
plugins that other people build for Clips Kitty. This release also fixes model downloads
that stopped at 100%, new Kick VODs that read as deleted, and caption corrections in
other languages.

### Added

- **YouTube cookies, for when YouTube keeps saying "confirm you're not a bot".** Under
  **Settings → Advanced settings**, choose **From Firefox** (signed in to YouTube there)
  or a cookies.txt file exported from a browser signed in to YouTube. The file is copied
  into Clips Kitty's data folder, so moving the original doesn't break it, and turning the
  setting off deletes that copy. Clips Kitty uses it only when YouTube has refused a
  download both the ordinary way and over IPv4; every other download stays signed out. Signed in, YouTube's player needs its JavaScript run,
  so the app now carries QuickJS (2 MB) for that one request. Chrome and Edge lock their
  cookies on Windows, so they are not offered. (#136)

- **A Marketplace, and Awesome Clips Kitty.** Other developers can now write their own
  "find the best moments" step (a pipeline) and list it; you install one from the new
  **Marketplace** screen and switch it on for a video with the **Pipeline** option. Every
  listing says what it may do, where it runs, what it needs and its licence, and asks you
  to confirm before anything is installed. Nothing changes until you install something.
  The Marketplace also shows **Awesome Clips Kitty**, the list of integrations, apps and
  tools that other people have built with Clips Kitty. It lists only what runs in Clips
  Kitty or uses it: a link to another project is not an entry. The list is its own
  repository, github.com/ColinGPT9/awesome-clips-kitty, where a developer adds a pipeline
  with a pull request of one file. Labels: ✓ Official (made by this project), ✓ Compatible (passed
  automated checks; not a security review), ★ Featured and Community. Installs from the
  Marketplace can be counted anonymously, with a switch to turn it off; nothing is counted
  yet. The developer kit is now MIT-licensed; the app stays AGPL-3.0-or-later.
  (Experimental routes: `/plugins`, `/marketplace`, `/marketplace/catalog`,
  `/marketplace/counting`, `/plugin-models`; a plan from `POST /plugins/plan` carries
  the install screen as `text`.) (#129)

- **New pipelines without waiting for an update, and nothing else to install.** The
  Marketplace checks Clips Kitty's online list when it opens, at most once a day, so a
  newly listed pipeline or a new version shows up without a new version of the app;
  **Check for new pipelines** checks at once. With a pipeline installed, the app also
  checks when it starts, so a warning about a harmful version arrives without opening
  the Marketplace. Until a release includes it, what the list adds shows as Community. The check fetches one file from GitHub and sends nothing about you or what
  you browse; a switch at the bottom of Browse turns it off. Pipelines also run on the
  Python inside Clips Kitty now, so a creator never installs Python for one.
  (Experimental routes: `/marketplace/online`; `/marketplace/refresh` now needs the
  desktop app.)

- **The Marketplace in plain words.** Browse and Installed are the only tabs: installing
  a pipeline you're writing, from a folder or a link, is now **For developers**, a link
  at the bottom of Browse. The Marketplace and the install screen say what a pipeline is,
  where it comes from and what it may do in everyday words, and keep the exact details
  one click away under **Technical details**. What you tick before installing, the warning
  that a pipeline can do anything you can do on your PC, and what "Clips Kitty hands this
  over" and "the developer says so" mean are in all 18 of the app's other languages. A download
  that fails says why in one sentence (no connection, files no longer there, a full disk or
  a damaged download) and keeps the details in the log. Apps, tools
  and the other entries of Awesome Clips Kitty each get one button, to their download
  page or website where the list has one, which opens your browser after showing you
  the address; entries that need the command line or Python say so and come last.

- **Rate & understand: Marketplace plugins that look at your moments.** Once you have
  installed a Marketplace plugin that can rate or understand moments, adding a video shows
  a new switch, **Rate & understand**. Clips Kitty (or Sports, Gaming scoring or a
  pipeline) still finds the moments. Then up to three plugins can say what happens in
  each one, and up to three can give each one a new score, in the order you choose. What
  a plugin says happens in a moment goes to the AI that writes the clip's title,
  description and hashtags. A plugin's score decides which clips are made and their
  order: the last plugin's score counts, and a moment it scores under your minimum score
  is set aside (a must-have never is). Clips Kitty does any step you leave to it, and a
  video without the switch is made exactly as before. Not with Longform. The clip editor
  shows each plugin's score and notes, and the video page says what each plugin did, or
  why Clips Kitty made the clips without it. The Marketplace marks what each plugin does
  (Finds moments, Understands moments, Rates moments), how long Clips Kitty lets it work
  on your moments (10 minutes unless the plugin says otherwise), and when an update
  starts doing something new.

  **A rating plugin decides what gets posted.** Where a watched channel or the daily
  schedule posts only the best few clips, the scores decide which ones go out, so a
  rating plugin decides that; elsewhere it decides the order. The job form, the channel's
  settings and the Marketplace say so.

  **A channel that posts by itself waits for you when a chosen plugin didn't run.** If a
  plugin chosen for a video couldn't run, Clips Kitty still makes the clips, without it.
  A watched channel that posts automatically then holds that video's clips for you to
  check and publish, and a channel that asks first says why. A job told to publish its
  clips when it finishes waits too. The command-line daily upload isn't held. In a
  channel's settings you can keep its plugins or turn them off; choosing them for a
  channel is done through the API for now. For developers: the plugin kit (SDK 1.1.0)
  adds `job.rate()` and `job.understand()`, with an example plugin, and
  [docs/developers/steps.md](docs/developers/steps.md) explains them.
  (New job options: `rate`, `understand`.)

- **Suggest edits: Marketplace plugins that suggest edits for your clips.** Once you have
  installed a Marketplace plugin that can suggest edits, adding a video shows a new
  switch, **Suggest edits**. After the clips are chosen, up to three plugins, in the order
  you choose, can each suggest an edit for every clip: parts to cut, stretches to mute
  (their captions are hidden too), the volume, fades, the speed, a hook title or a layout,
  with a sentence saying why. The clips are made exactly as they would be without the
  switch. Open a clip in the editor to see each suggestion, with the plugin's name, and
  **Use** it, **Hide** it, or **Take it back** after using it; Take it back removes only
  what the suggestion added, never your own edits. Clips Kitty doesn’t put a suggestion into a clip until you use it in the editor and apply your edits (Apply edits, or Apply edits & upload).
  A plugin that couldn't suggest anything never holds a channel's automatic posting, and
  the video page says what each plugin suggested. Not with Longform. A suggestion you used
  is marked if its clip ever comes out without your edits, so you can apply them
  again. For developers: the plugin kit (SDK 1.3.0) adds `job.suggest_edit()`
  and an `editor` template, and [docs/developers/steps.md](docs/developers/steps.md)
  explains the edit step. Plugins don't post: Clips Kitty posts clips itself.
  (New job option: `edit`. New fields: `suggestions` on `render_first` when publishing,
  `suggestion` on `PATCH /clips/{id}`, and `plugin_edits` in a clip's `scores`.)

- **A second colour for the second speaker.** Tick **Second speaker in another colour**
  in the caption settings, for a whole run or for one clip in the editor, and pick the
  colour. When two people talk in a clip, the main speaker keeps the text colour and
  everyone else's captions take the second one, and a caption never mixes two people's
  words. The main speaker is the voice heard all through the video, so the same person
  keeps the same colour in every clip of it. It goes by the sound of the voice, so a
  caller or a friend on voice chat counts with nobody on screen, and so does a video
  being reacted to or a text-to-speech donation. A clip with one voice, or one where it
  isn't clear there are two, looks the same as always, and so does every clip with the
  option off. Works best with clear audio and voices that differ: two people who sound
  alike talking over each other outdoors are often left one colour. In a video where
  the streamer says less than what they are watching, the colours can be the other way
  round. Not for translated subtitles. Runs on this PC (two small voice models, about 20
  seconds once per video and a couple per clip). (#126)

  **Where it gets a caption wrong, fix it by hand.** In the clip editor's Captions tab,
  **Fix speakers** marks the other speaker's words. Click a word to switch who says it
  (the video jumps to it, so you can hear who it is), shift-click to switch every word
  up to it, **Swap speakers** to flip the whole clip, **Back to automatic** to drop your
  fixes. Undo (Ctrl+Z) takes a fix back like any other edit. The fix is saved with the
  clip and stays on later renders, whatever is heard there next time; captions you
  didn't touch go on following what is heard. It is offered once a clip has been
  rendered with the option on, so a clip you only just ticked it for needs one Apply
  first. On a clip whose caption text you already edited (a muted, censored or retyped
  word) a click switches the whole caption, and where two people talk over each other
  in such a clip a word said inside another may not switch on its own. Processing the
  video again leaves the fixes saved but not burned until you re-render the clip, as
  with every other edit.

- **Basketball, the second sport.** Tick **Sports** and choose 🏀 Basketball: dunks,
  threes, blocks, steals and game winners each become a clip with the possession before
  them and the reaction after. The score bug confirms every basket and its points, and
  the quarter and game clock make a game-winning three in overtime count for far more
  than a first-quarter one. The broadcast's cutaways to the crowd, the bench and
  courtside are found too: merged into the play's clip, or clipped on their own with
  **Fan reactions**, **Celebrity reactions**, **Crowd reactions** or **Bench reactions**.
  A person is named only when the broadcast captions them. The whole game is clipped, and
  each clip's vertical crop is planned around its play: the ball and whoever has it, the
  receiver of a pass before the catch, and the shot followed to the basket with the rim,
  the net and the backboard in the picture. The crop is one picture that pans with the
  play and never zooms in or out, like a House of Highlights clip, the TV scoreboard left
  out. It sits clear of the apps' text, between TikTok's, Reels' and Shorts' top bar and
  the caption at the bottom with a blurred band above and below it, so neither hides the
  basket or the floor (the buttons down the right still sit over its edge, and the crop
  keeps the rim left of them); **Crop** in the Sports row makes it full screen instead.
  When the shooter and the basket don't both fit, it stays on
  the ball's side and pans with it to the rim, and when the ball can't be seen it follows
  the player who last had it, or the play. A close-up stays on the person the camera is
  on, not a blurred shoulder in front. A clip starts
  on the court, not on a close-up, the crowd or an earlier play left over from a condensed
  broadcast, and ends when the play is over: before the broadcast cuts to the next
  possession, a replay (the network's replay logo included) or another quarter, or before
  the camera follows the other team up the court, with everything the announcer says about
  the play before then and no glimpse of the next shot as it ends. A trip to the free-throw
  line stays in one clip, every attempt of it. A clip can come out a little under your
  shortest length rather than show the next play. **Best moments** keeps plays and
  reactions, not the commentators talking between them, and two free throws are never
  called a basket. A whole game joined from two
  broadcasts, each with its score in its own place, is read in both, and a team's own
  network, whose camera shows the players closer, is told court from crowd as well as a
  national broadcast. A game filmed 9:16 keeps its picture. It runs on the same Whisper and AI
  model as everything else, and finds the ball, the hoop and the players with the [E-BARD](https://github.com/GabrieleGiudic/E-BARD)
  detection model (CC BY 4.0, credited in the README and NOTICE).
  Measured on 32 clips of an NBA Finals broadcast: the ball stayed in the crop in 94% of
  the frames checked (49% with the first crop), the rim in 98% of them as the ball reached
  it (43%) and the backboard in 96% (32%). See
  [docs/SPORTS.md](docs/SPORTS.md#basketball).

### Changed

- **The shape options say which shape they are about.** **Longform (16:9 clips)** makes
  16:9 clips; **Vertical Live (already-vertical video)** is only for a video that is
  already vertical. With both off, a normal 16:9 video makes 9:16 Shorts, as it always
  did. Ticking Vertical Live for a normal video now says to untick it. (#131)
- **The Microsoft Store version tells you when the Store has a newer one.** It used to
  say only that the Store keeps it up to date, even when the Store hadn't got to it yet.
  Now **Check for updates**, and a quiet check at start, ask the Store which version it
  offers. When that is newer than yours, a bar at the top and Settings say which version
  is there and which you have, with an **Open the Microsoft Store** button; press Update
  on that page. The app still downloads and installs nothing itself in a Store copy, and
  the request carries only the app's Store ID.

- **A watched channel's re-sends keep its first choice of clips.** Retry failed and the
  re-send of posts a platform rejected now send only clips the video's first publish
  chose, even if processing the video again changed the scores or made new clips in
  between. A clip you trimmed in the editor since is still one of them. Nothing already
  sent is ever sent twice, as before.

- **The box at the bottom offers to install Gemma 4.** Ask Clips Kitty only runs on a
  Gemma 4 model, and setup installs a different one on most PCs. The box used to say so
  in a line of small grey text. It now says "Install Gemma 4 to use this box" and has an
  **Install Gemma 4** button, with the build already chosen for your graphics card and
  the size of the download beside it. The percentage shows on the button, and the box
  starts working by itself when it finishes. The model that picks your clips stays as it
  was (#121).

### Fixed

- **Model downloads no longer reach 100% and then do nothing.** The bar stays below
  100% until the model is really installed, and while Ollama checks a big download,
  which can take minutes, it says **Checking the download… keep Clips Kitty open**.
  Quitting during a download asks first. A download that stopped short now says so, with
  **Try again**, which carries on where it stopped instead of starting over; before, it
  could be called done, and even chosen as your AI model, with nothing there. The Models
  page and setup also catch up on how a download ended if they missed it. A download
  nobody has carried on with for a week is cleared from disk when the app starts. Ollama's
  own log is kept in `%LOCALAPPDATA%\Clips Studio\data\logs\ollama.log`. (#148, #150)
- **A job on an AI model that isn't downloaded stops at once and says so.** It used to
  download and transcribe the video first and then fail with "404 Client Error: Not Found
  for url: http://127.0.0.1:11435/api/generate". It now ends before anything is
  downloaded with "The AI model … isn't downloaded. Download it on the Models page, or
  choose a model you have.", and the queue row has an **Open Models** button. A job queued
  while setup is still downloading the model carries on as before, and when another model
  is installed the job still uses that one. (#149)
- **A word you correct in the captions is burned into the clip.** A correction to a word
  with an accent ("perché", "città"), a hyphen or an apostrophe, or in a non-Latin script,
  was never found in the caption line, so the clip kept the old word. A correction is also
  kept when you click away from the word instead of pressing Enter, and after **Apply**
  the editor shows the re-rendered clip instead of the earlier preview, staying open on
  it. Escape in the word box now cancels that word only, not the whole editor. (#147)
- **New Kick VODs download again.** Kick has started giving new VODs ids that the
  downloader's Kick support doesn't know, so a public VOD that played fine on Kick was
  reported as "That Kick VOD no longer exists". Clips Kitty now looks the VOD up the way
  Kick's own site does and downloads its recording, at up to 1080p60. Paste the link from
  the channel's Videos tab (kick.com/channel/videos/…); that message now only shows for a
  VOD Kick has really deleted. (#161)
- **Cloud AI keys save again.** In 2.0.0, saving a key for OpenRouter, Gemini, OpenAI or
  Anthropic failed with an error, because part of the cloud AI support was left out of
  the installed app. (#135)
- **Adding a watermark to a clip that is open in the editor works.** It failed with
  "Access is denied", and **Update preview** with "file in use", because the clip or its
  last preview was still playing. (#137)
- **A clip made with captions off stays without them when you edit it.** Its first edit
  used to burn the captions back in. The editor's **Captions** tab also has a
  **Captions** on/off switch for each clip now. (#128)
- **The Generate row remembers the rest of its settings.** The caption style, the
  **Longform output** you picked from the list, the **Pipeline** and the **Rate &
  understand** plugins now carry over to the next video and survive a restart, like the
  other switches already did. (#138)

- **Processing a video again keeps your edits.** **Process again** made every clip it
  found again from the start: cuts, mutes, a layout, captions you fixed, colours and
  branding you had applied in the editor stayed in the editor but were missing from the
  clip's file, and a channel that posts automatically could post that file. A clip you
  edited is now made again with your edits, on this computer or a render PC, and goes
  into a match's story reels with them. Clips you never edited, and new ones, are made
  with the settings you chose, as before, even when you set up a Gaming / Reaction split
  before processing. A clip you edited keeps its own look. In a Gaming / Reaction job it
  keeps its own split, and a split that was found automatically or remembered for the
  creator takes a webcam you set up or remembered for this run. A split you set up
  before an earlier run or drew for that clip stays as it is, even with Gaming /
  Reaction off (not in a match): change it in the clip editor. A split you turned off
  for a clip stays off. In a match, your cuts, layout, caption fixes and colour
  adjustments are kept, and the caption style, colours and branding are the job's;
  **Re-render** a clip to make it with its own. 16:9 Longform clips too. A clip with
  music you added renders on this computer even when a render PC is chosen.
- **A model download that failed no longer says it finished.** When Ollama could not
  fetch a model (no connection, a name that does not exist, a full disk), the Models
  page, setup and the box above all showed the download as done, with nothing installed.
  They now say "Download failed" and why.

- **H.265 files no longer fail at transcription.** Adding a file that was not H.264 (an
  H.265 export from DaVinci Resolve, a phone or GoPro recording) converted it on the spot,
  which takes minutes for a long recording while the button only said "Starting…". If
  that was stopped part-way, by closing the app or pressing Generate again, a half-written
  copy was left behind and used anyway, and the job failed with "Invalid data found when
  processing input". The file itself was never the problem. Now:
  - adding an H.265, AV1 or VP9 file takes seconds, and the conversion happens when the
    video is processed, where you can see it, for 16:9 clips as well as Shorts;
  - a copy is only ever used once it is complete, and one left half-written by an earlier
    version is redone when you add the file again (#122).
- **Captions on the seconds you add to a clip.** A clip made longer, in AI Edit or the
  editor, came back with no captions on the added seconds, and neither re-rendering nor
  changing the font brought them. It happened to a clip whose captions had been saved
  before, and opening the Captions panel and pressing Apply was enough to save them.
  Saved captions now follow the clip: the added seconds are captioned, your corrected
  text stays, and a clip already stuck this way is put right the next time it is
  re-rendered (#120).
- **"Sign in to confirm you're not a bot" on a YouTube link.** YouTube decides that by
  the address a request comes from, and a PC on both IPv4 and IPv6 has two: refused over
  one, the same video is served over the other. Clips Kitty asked only the first way, so
  the video failed with advice about cookies. It now asks once more over IPv4, and goes
  on that way for the rest of the session. If both are refused, it says so in plain
  words: wait an hour, switch off a VPN, or try another network. Nothing signs in and no
  cookies are read.

---

## 2.0.0: Soccer, and NVIDIA PCs transcribe again

If videos stopped at "Transcribing" on your NVIDIA PC, this release fixes it. It also
brings Sports (Soccer first), Gaming / Reaction layouts, watched channels that clip and
post on their own, and the option to use your own AI key.

### Added

- **Sports, starting with Soccer.** Tick **Sports** for a match, and choose which moments
  to keep (Best moments, All goals, Goals + celebrations, Best saves, Best chances,
  Attacking plays, Cards or Penalties, each explained in the list), and optionally the
  teams or players to favour. The whole match is always clipped. Each moment becomes one clip with its
  build-up and its reaction, and the 9:16 crop follows the ball instead of the biggest face.
  Also in a queued video's settings, a watched channel's settings, the API and MCP. It uses
  the models you already have: no new download.
  - The score box is read through the whole match, so a goal is certain, with the side
    that scored and the minute. The crowd's roar dates it, since the score changes after
    the ball goes in. On a World Cup final all six goals were found at the right minutes.
  - Other moments are named only when the commentary names them and the crowd, the
    whistle or the screen agrees; otherwise they're big moments. Replays and celebrations
    are grouped with their goal, never clipped twice.
  - The clip card names the moment ("Goal · 65'", and the side that scored), and the clip page says what the
    match gave and the score read. See docs/SPORTS.md, which also shows how to add a sport.
  - Vertical videos too: a match filmed or streamed 9:16 is kept as filmed, with nothing to switch on, and its
    goals are found the same way. With Longform, the 16:9 clips and the Highlights reel are the match's
    moments as well.
  - Club and phone footage, recognised by itself when no score box shows. Club footage is
    framed on the ball like a broadcast, but with no score box or commentary nothing marks its goals, so none
    are claimed: a choice like All goals keeps the best moments instead, and the clip page says so.
  - **Match events**: tell Ask Clips Kitty the match's goals as you have them (from your club app, the match
    report or the video's description: "18:16 Goal Player A", "45+2' yellow card") and each becomes a clip,
    with the player or team on it. Match minutes are placed by the clock on screen or the list's kick-off
    times; a club app's tag gets a clip long enough to hold the attack, the goal and the celebration.
  - The Sport menu shows ⚽ Soccer / Football, with Basketball and Cricket listed as coming soon.
    Hover a Highlights choice to see what it keeps. For a match streamed 9:16, Soccer is a Vertical Live
    content choice.
  - **Story reels**: **Also make** a Match recap (every goal, card and save, in match order), a reel per team,
    and a reel per player named in two moments or more, by your match events or by the commentary for a name in
    Teams or players. Joined from the clips already made, so they take seconds, with one end card at the end and
    the moments listed in the description. With Longform, in 16:9 too.

- **Remote rendering (experimental).** Another computer of yours can render the clips,
  so the one you use stays free while a long stream is processed. Settings → Advanced
  settings (off by default, and invisible until you switch it on): pair a render PC with
  a one-time code, then render on this computer, automatically on a render PC when one
  is free, or only on a chosen one. Only the rendering moves; the clips it sends back
  are identical to local ones. Transfers resume, results are checked, a render PC that
  drops out gives its clips back, and nothing needs your router opened (Tailscale for
  PCs in different places). See docs/REMOTE-RENDERING.md.

- **The Clip Editor groups your videos by creator.** Pick a creator, then a video from its list, so a
  big library stays tidy.

- **Gaming / Reaction, for game streams and reaction videos.** The streamer's webcam and
  the game (or the video they're reacting to) laid out together, in one of eleven layouts
  like StreamLadder's: Split, Basecam (game on top), Half, Fullscreen, Blurred, Small or
  Circle facecam, Game UI, Mosaic, Dual facecam and Duo split. With no webcam, the game on
  its own. Tick **Gaming / Reaction** and **Choose a layout** opens on the video's own
  frames before anything is processed: pick a layout from cards that show this video in
  each, drag and resize the webcam and game boxes, choose Camera or Game on top, drag the
  line between them, and see the 9:16 result live. Remembered per creator if you want.
  - Faces stay clear of TikTok's, Reels' and Shorts' buttons and captions. The webcam is
    placed from where the streamer's head is, and the preview shows the chosen platform's
    UI with "✓ Face clear", or what to change. A webcam at the top with no room above the
    head is moved down on a blur, never cut off at the top; one under the game stays
    right against it, with no blur between the game and the streamer's head.
  - A whole game sits right against the webcam: never a band of blur between the
    streamer and the game. The blur goes above the two (clear of the platform's top bar)
    and below them. No black bars.
  - A stream's solid panels (a black chat bar under the game, a speedrun's splits) are
    found and kept out of the game, so the Short never ends in a useless bar. Chat drawn
    see-through over the gameplay stays: it's part of the stream.
  - The editor opens with the webcam and game boxes already on the frame to drag, as in
    StreamLadder: **Draw it** is the default, and the webcam box moves onto the webcam
    when Clips Kitty finds one.
  - On the preview, as in StreamLadder: drag the small or round facecam to move it and any
    of its eight handles to resize it, and the same for the Game UI layer. Dual facecam is
    two round webcams, always the same size. The Game UI is cut to its space, with no blur
    round it.
  - Parts snap into line like a design editor: to the middle of the Short, its edges, the
    platform's safe lines and each other, with a guide line showing it (Alt to place freely).
    **Grid** shows thirds, the middle and the safe box. The boxes on the video frame snap
    the same way, to each other and to the chat bar's edge, and show the grid while dragged.
  - The game box on the video frame stops at the webcam: its edges show as dashed lines
    while you drag, and the game snaps to them instead of going over it, so the streamer
    isn't shown in the game too (Alt places it anyway, with a note saying so). The
    automatic game area keeps the same distance, so the webcam's border no longer shows
    as a line down the game.
  - Zoomed to fill, the game box has the shape of the game's space on the Short and follows
    it as the webcam's share or the layout changes, so what's inside the box is what renders.
  - The layout editor has fullscreen (like a video player, Esc to leave, remembered) and
    minimise to a bar in the corner.
  - The preview draws TikTok's, Instagram Reels' or YouTube Shorts' own layout over the
    Short, measured from each app's feed, with icons in each app's style. The safe areas
    the face check uses come from the same measurements.
  - When the editor opens, a webcam is suggested: the same person in the same framed spot
    across the video. Found automatically when processing, the streamer is whoever TalkNet
    says is talking in sync with the audio, across several clips of the video: never the
    biggest face, so game characters, portraits and the people in a watched video aren't
    taken for the streamer. Tested on 13 streams including World of Warcraft, Zelda, GTA V
    and League of Legends (docs/GAMING.md has each result).
  - The webcam box stops just inside the webcam's own border: no chat or panel beside it.
  - A stream that changes partway is handled clip by clip. An hour of Just Chatting before
    the game, or a reaction streamer going full screen on their camera between videos: those
    clips are framed like a talking-head clip, even with the webcam drawn or remembered for
    the creator, and the rest keep the split. A webcam that moves when the streamer changes
    scene is followed to where it is in each clip. The automatic webcam search looks past
    full-screen clips, so a long chatting opening no longer leaves the game clips without
    the streamer.
  - The clip editor's Effects tab has the same editor (Layout → **Gaming / Reaction** →
    **Change layout…**) to change one clip.
  - In gaming mode the "person on screen" part of the score is left neutral, so top-down
    games like League and Dota are no longer scored as having nobody in them.
  - For streamers on a real camera; VTubers aren't supported.
- **Gaming streams are scored as gaming streams.** A kill streak, a boss going down or
  a goal counts, even from a streamer who says little. Gaming / Reaction scores this
  way, and so does a live that was already vertical with **Vertical Live content** set to
  **Gaming / reaction** (a row under Vertical Live, like Longform's output), the same scoring
  in full (game characters and the people in a watched
  video aren't taken for the streamer there either). What is said still counts exactly as on any stream (a reaction is mostly
  talk); the game adds to a clip on top of that, up to +12, like creator context does,
  and carries the quiet stretches. The AI is told which game it is (Twitch says per part of the stream; Kick
  and YouTube give the category, title or tags) and what a highlight is in that kind
  of game; chat's reactions mark moments and what kind (hype, laughing, surprised,
  scared, a fail, "clip it", in any language and with a channel's own emotes); a
  sudden shout or laugh from the streamer marks them too, and so does the game's own
  sound (gunfire and explosions in a fight, a crowd or a goal explosion in a sports
  game, a crash in a race, a scream in a horror game), heard by a small bundled sound
  model even when chat and the streamer are quiet. The screen is read too: a banner
  (ELIMINATED, VICTORY ROYALE, "X A MARQUÉ", YOU DIED) names the moment, and a menu,
  queue or settings page that chat reacted to is marked down. Last, a local AI model that
  takes images (Gemma 3 or 4) looks at a few frames of the best clips: a clear moment
  moves up, a menu or a black screen moves down. The picture never goes to a cloud AI.
  A menu or no gameplay only costs a quiet clip: a Just Chatting clip full of talk
  loses nothing for it.
  Each moment becomes a
  15-35 s candidate starting just before it, and the clip's score breakdown shows what
  marked it. Standard scoring is unchanged.
- **Vertical Live, for streams that were vertical all along.** A YouTube vertical live,
  the vertical feed of a Twitch Dual Format or Streamlabs Dual Output stream, or a
  downloaded Instagram or TikTok live is already a finished 9:16 video. Tick **Vertical
  Live** and Clips Kitty keeps its layout: no face tracking or reframing, one encode of
  the whole frame at 1080x1920. The moments are found exactly as before, with your chosen
  AI, and clips caption, brand, publish and schedule as usual.
  - YouTube vertical lives now download at 1080x1920 in this mode (standard processing
    picks a smaller size for vertical video). A video with no vertical version is refused
    with what to do instead, never swapped for the horizontal one.
  - A file that isn't 9:16 is refused before any work, with **Use standard processing**.
    A 9:16 file you add gets "Is it a vertical live?", and can carry its original link.
  - Watched channels have the same switch. Videos with no vertical version are skipped,
    so a Streamlabs dual-output channel isn't clipped twice.
  - In Clips Kitty Web too: a Twitch or Kick VOD is cut from its vertical version.
  - Twitch's vertical VODs couldn't be downloaded by link when this was built: download
    the vertical recording and add it as a file.

- **Watch a channel and let Clips Kitty do the rest.** Add a YouTube, Twitch or Kick
  channel on the new **Watched channels** page. When it posts, the new video joins the
  queue by itself, and once the clips are made they are published through WoopSocial,
  either straight away or after you press Publish, which is the default. Set it up
  once per channel: the clip settings, where the clips go, how many posts a day, and a
  line under every caption that can link back to the full video.
  - Adding a channel never clips what is already on it. Those videos are listed, one
    click from being clipped if you want them.
  - A video is only ever clipped once, and a clip is only ever posted to a platform
    once, even after a crash or a restart.
  - Live streams, premieres and Shorts are waited for or skipped rather than grabbed
    half-finished.
  - Videos posted while Clips Kitty was closed are found when it opens. You choose
    whether to clip only the newest, all of them, the last day's, or none.
  - To keep watching on a spare PC, turn on **Keep watching when the window is
    closed**. Clips Kitty then stays in the system tray until you quit it from there.
    It is off unless you turn it on.
  - **See it working.** A live panel at the top of Watched channels shows that
    Clips Kitty is watching and what it is doing right now: checking a channel,
    a new video found, clips being made with a progress bar, clips scheduled, a
    post going live. A green dot beside Watched channels in the sidebar shows it
    from every page, and each channel carries a Watching badge.
  - Kick has no official way to list a channel's videos, so Kick watching uses the
    same unofficial one Kick downloads already rely on, and says so if it stops
    working.
  - Opening Clips Kitty a second time now brings the running window forward instead
    of starting a second copy that cannot work.
  - **Hands-off, for an always-on PC.** Choose "Clip and publish automatically" when
    you add a channel, tick where the clips go, and leave Clips Kitty running. Every
    new video is then queued, clipped and published with nobody at the PC. It keeps
    going through the usual hiccups: a failed download is tried again, a publish that
    cannot reach WoopSocial waits and tries again, and posts a platform turned down
    are sent again later, only those ones. Turn on **Delete each watched video's
    download once its clips are published** so the disk does not fill up.
  - **Set everything up once.** Before you even press Add, choose how many of each
    video's clips to post (the best ones first, or all), whether to post right away
    or space them out, posts per day, hours apart
    and the time the first post of each day goes out, with a preview of the next
    posting times, just like the Publish dialog. The channel then opens its whole
    setup for the rest. Add your
    own hashtags, like `#creatorname #twitch`; they lead every caption so they are
    always kept, and you can leave out the AI's hashtags entirely. Each platform
    has its own settings: YouTube visibility, who can watch on TikTok and whether
    comments, duets and stitches are allowed, Reel or Story on Instagram and
    Facebook, and your Pinterest board.
  - **It learns about the creator you watch.** Adding a channel gives it a
    profile in Creators straight away, marked Watched, and every video it clips
    is learned into that profile. The channel's card shows how much it knows so
    far, with a button that opens the profile, and the live panel says what each
    new video taught it.

- **PC too old to run the AI? Bring your own API key.** Clips Kitty still runs
  everything on your PC by default, free and private. For a laptop with a small
  graphics card, or a low-spec mini PC watching channels, **Settings → AI** can
  now hand the work to a cloud provider on your own account instead. Ollama stays
  first; **OpenRouter** is the recommended cloud option, one key for many models
  you can switch between, shown with each model's price; OpenAI, Google Gemini,
  Anthropic Claude, xAI Grok, Meta's Muse Spark, DeepSeek and Qwen are there
  too, as direct providers under Advanced (a Qwen key's Alibaba Cloud region is
  found for you). The provider bills you directly; Clips Kitty has no key, credits or
  server of its own. Where local AI struggles (setup on a PC with no graphics
  card or a small one, a model too big for the card, a job that failed in the
  local AI, Watched channels on a small PC) the app points to OpenRouter. With a cloud model chosen, everything the local model did uses it: clip
  picking, titles, creator learning, clip edits, translation and the assistant.
  - Transcription is its own choice: Whisper on your PC, or online with your key
    through OpenAI, OpenRouter or xAI, with the word timings captions need.
  - With OpenRouter, pick the text model and the voice model from its live
    catalogue, each showing OpenRouter's current prices (and when they were
    fetched), with a refresh. A voice model not yet known to give word timings
    is checked with a three-second test clip before it is used.
  - **Sign in with OpenRouter**: approve Clips Kitty in your browser and it gets a key of
    your own, on your OpenRouter credits, with nothing to copy or paste (OAuth with PKCE).
    Pasting your own key is still there, under Advanced. **Copy sign-in link** connects a
    different OpenRouter account from a private window.
  - The Gemma models come first in the text model list, under the preferred one.
  - **★ Preferred** models head each list, one click away: Gemma 4 26B-A4B for text
    (about a cent for a two-hour stream) and Whisper large-v3 turbo for voice (about
    $0.01 an hour, with word timings). A free (`:free`) model's note offers its paid
    version, and a job it stops says it was the free version's limit.
  - Online transcription no longer stops at a stretch where nothing is said: a
    stream's ten-minute music intro used to fail it as "no word timings". And the
    voice detector local Whisper uses now runs on each part first, so the "Thank
    you." Whisper makes up in quiet stretches (640 in one stream) is dropped, and a
    part where nobody speaks isn't sent or paid for.
  - Your key is checked before it is saved, stored encrypted, and never shown
    again apart from its last four characters. **Test connection** checks the
    key and model without spending anything.
  - **Experimental: use a ChatGPT plan you already pay for** instead of an API
    key, through OpenAI's own Codex (OpenAI / ChatGPT plan, under Advanced). Sign
    in with ChatGPT in your browser; pick a model your plan offers; the card shows
    how much of the plan's limit is used. It stops at the limit rather than spend
    ChatGPT credits, and Watched channels only use it if you allow them. It needs
    a paid plan (OpenAI refuses free accounts outside its own app), and for now
    only runs from source. Claude and Google plans can't be used by other apps;
    their entries say so, and why.
  - If the provider fails (a bad key, no credit left, rate limits) the job says
    so plainly. Nothing ever switches to another provider, or back to the local
    model, without you choosing it.
  - How it works, what it sends and what it costs: `docs/AI-BACKENDS.md`.

- **Ask an AI assistant to do it.** Clips Kitty now speaks MCP, so Claude, Cursor
  or any MCP client can queue a stream, follow the job, read back the clips it
  chose and export one, in plain language. It needs no API key of any kind,
  because the model doing the work is the one already on your PC.

- **Integrations can be told when a job finishes.** Send a webhook address with a
  video and Clips Kitty posts to it once, the moment that video is done, so a
  dock or an automation can sit quiet instead of asking every few seconds. Add a
  secret and the message is signed, so your listener knows it is really us.

- **Thumbnails made from the clip, on your PC.** Press **Make thumbnails** in the
  YouTube panel and Clips Kitty looks through the clip for frames where someone
  is facing the camera, crops each to 16:9 around them and puts the clip's hook
  across the bottom. Pick one like any other thumbnail. It costs nothing and
  sends nothing anywhere: the faces, the frames and the type all come from what
  is already on your machine. The three fixed suggestions are still there, and a
  clip with no usable frame simply offers none.

- **Highlight videos get chapter timestamps.** The description now lists each
  moment with the time it starts, so viewers can skip straight to the bit they
  want. They are added only when YouTube's own rules allow it: a chapter list
  that breaks them is ignored completely, and a list that silently does nothing
  is worse than none.

- **Tell Clips Kitty what to do, in a sentence.** There is a box on the dashboard
  now. Write something like "clip the newest stream and schedule the clips an
  hour apart from tomorrow morning" and a Gemma model running on your PC works
  out which steps to take and takes them, showing you each one as it goes.
  Uploading is the exception: it can plan a batch of uploads, but the plan comes
  back for you to read, and nothing goes to YouTube until you press the button.
  The box needs a model that can call tools, which means Gemma 4 or newer; if the
  model you have cannot, it says so rather than guessing.

- **Plan a batch of uploads before any of it happens.** Assistants and MCP
  clients can ask for a publishing plan: which clips, what each one's title and
  description will be, and when each goes out. Nothing is created until the plan
  is sent back for execution, so a batch with the wrong description is something
  you catch while reading rather than something you undo thirty times.

- **Put the same links under every video.** The YouTube panel has an "Add to
  every description" box for your Twitch, your Discord, whatever you always
  paste. It goes under each description as the clip is published, once, without
  repeating itself when you publish a clip again.

- **Say how you want the clips made, in the same sentence.** The box and any
  MCP client can now set what the panel's tick boxes and menus set: captions on
  or off, the caption font, size, colour, position and word count, a watermark
  by the name you saved it under, podcast footage, longer clips, and the
  horizontal longform modes. "Clip this with big yellow captions at the top and
  my Main channel watermark" now does all three. A font or colour it does not
  have is refused with the list of real ones, rather than quietly rendering
  every clip of the stream in the wrong one.

- **Drag the assistant to the height you want it.** There is a grip on its top
  edge, and the size is remembered. It never grows past the space there is, so
  the box you type into stays on screen.

- **16:9 and 9:16 clips of the same video in one go.** With Longform on, tick
  **Also make 9:16 Shorts** beside *Longform output*: the video's vertical Shorts
  are made first, then the 16:9 output, in one run. Each clip is its own card, and
  the horizontal ones are marked 16:9.

- **Tell it what the clips should be about.** Say it in the box at the bottom when
  you ask for a video: "clip this stream, make sure you include when I died to the
  boss, prioritize funny moments, and more from the WoW part around 1:35". The clips
  are still picked the usual way; the direction only adds to it:
  - points for clips about the topic or moment you named (the AI adds the words it
    comes up with, so "WoW" also finds "Azeroth"), inside a time you gave ("1:35-1:55",
    "around 45 minutes", "near the end"), or with the funny, laughing, hype or
    reaction moments you asked for;
  - a look at moments there the first pass skipped, across the whole stream;
  - a must-have ("make sure", "at least two clips of") that was actually said is kept,
    even under the quality bar or a clip cap.

  It never lowers a score or removes a clip, so "avoid the intro" is noted rather than
  applied. A must-have that was never said is reported ("Couldn't find: ...") and no
  clip is made up for it. The video's clip page shows what was understood, and each
  clip says what it got extra points for. A video asked for without a direction is
  processed exactly as before. Works with every AI setup; on the API and MCP it's `focus`.

### Fixed

- **16:9 clips no longer fail with "error 404".** Longform asked for the AI model named in
  settings even when setup had downloaded a different one for your graphics card, so every
  run stopped with a 404. It now uses the model you have, as 9:16 clips already did.
  Translating clips and the clip editor's chat did the same, and are fixed too (#118).
- **Cancel stops a long video while it's being analysed.** On a long VOD, pressing Cancel
  during "Finding the best moments" did nothing until a whole-video pass (its sound and
  picture, the chat replay) had finished, which on a 4-hour stream looked like loading
  forever. Cancel now stops it within a couple of seconds, decoding and all.

- **One odd answer from the AI model no longer fails a whole video.** When the model
  put a line of text where a clip belonged, the video stopped with "'str' object has
  no attribute 'get'", ten minutes into a long match. That entry is now skipped and
  the rest of the answer kept, like any other entry it can't read.

- **Videos no longer fail at "Transcribing" on NVIDIA PCs** with "Library
  cublas64_12.dll is not found". Whisper's engine needs NVIDIA's cuBLAS 12, which
  the app stopped carrying when it moved to CUDA 13 for the RTX 50-series; it now
  ships with the app, so GPU transcription works with nothing else to install. And
  if the GPU's libraries can't be loaded for any reason, the video is transcribed on
  the CPU (slower) with a note in the log saying why, instead of failing.

- **Minimum score can be changed in Settings** (Advanced settings). When a video
  gives no clips, the app suggests lowering it, but until now it could only be
  changed in the settings file.

- **Closing the window closes the app when nothing is being watched.** With "Keep
  watching when the window is closed" ticked, Clips Kitty went to the system tray
  even with watching switched off or no channels on. It now stays in the tray only
  while it's actually watching a channel.

- **Adding a video again for the other format makes its clips.** After 16:9
  (Longform) clips of a video, adding it again for 9:16 Shorts finished in two
  seconds with nothing made. It now makes the Shorts, and Longform after Shorts no
  longer asks "already processed". A file you've really made Shorts of before
  now offers **Process again**, as a pasted link does, instead of a silent run.

- **Gemma 4 on your own PC reads the stream again.** With gemma4:e2b or gemma4:e4b
  (what setup installs for graphics cards of 6 GB and under) as the AI, the part that
  reads what was said came back empty for most of a video, so clips were picked
  almost only from sound and movement, with titles like "High-energy moment", and it
  took ten minutes to find one. Gemma 4 now answers without its thinking step and
  without Ollama's JSON mode, which made it repeat itself until Ollama gave up: on a
  13 minute stream, 16-17 moments found in under a minute instead of one.

- **The box at the bottom answers every time on Gemma 4.** About one request in
  three came back blank, with nothing done: the app's instructions and tool list
  filled Ollama's default 4K context, and Gemma 4 ran out of room while thinking. It
  now gets 16K, and a model that still says nothing is reported instead of an empty box.

- **Esc in the Gaming / Reaction layout editor no longer closes the clip editor
  behind it.** Opened from the clip editor, Esc closed both; it now leaves
  fullscreen first and then closes only the layout editor.

- **Editing a clip can no longer lose it.** Applying edits deleted the clip
  before rendering the new version and put it back afterwards, so a render
  that failed, or closing the app halfway through one, lost the clip and its
  translations for good. The clip is now only replaced once the new version
  has rendered.

- **The Dashboard's Donate button lines up with Start posting everywhere
  again.** The posting card's text grew, and the Donate button beside it
  stayed high; both buttons now sit on one line however long either card is.

- **A watched channel uses your clip settings.** Its clips came out with the
  app's defaults, captions included, even with captions unticked: the choice
  lived in the Generate bar and never reached the channel, and the channel's
  own Clip settings needed a separate Save that was easy to miss. Adding a
  channel now starts from your Generate settings, shown in the form, and a
  channel's Clip settings and Publishing save themselves as you change them.

- **Watched channels skip YouTube Shorts.** There is nothing to clip from a
  Short, so they are no longer listed or queued; only full videos and
  finished streams are.

- **Hashtags come out as separate hashtags.** The AI sometimes wrote several
  hashtags run together, like `#creatorname#drama#apology`, and they were
  posted that way, as one long unreadable tag. They are now split into
  `#creatorname #drama #apology`, for new clips and for clips you already have.

- **No more "Clip from:" captions.** When the AI could not write a clip's caption,
  the clip was given "Clip from: <the video's title>" and a #clips hashtag. Every
  clip of that video then went out with the same caption announcing it was a
  repost, and TikTok flagged them as unoriginal content. A clip like that now
  gets no caption text beyond its title and your hashtags, and clips that already
  had it are published without it.

- **Publishing from the chat box no longer sends everything at once.** "Process
  this and publish them all" and "publish all my clips" used to post every clip
  in one go, and WoopSocial allows about five YouTube posts a day, so most were
  rejected. Unless you say how fast, clips now go out five a day, an hour
  apart, after anything already scheduled, and the plan you are shown before
  saying yes lists those exact times. Hashtags you asked for in the chat now
  reach the posts too; the confirm button used to drop them.

- **WoopSocial posts now show what really happened to them.** Every post sent
  through WoopSocial stayed at "processing" for good, because Clips Kitty was
  reading the wrong field of WoopSocial's reply. Posts that went out now show as
  published with their link, and ones that did not show as failed with the
  reason in plain words, such as WoopSocial's five-a-day YouTube allowance or
  TikTok's posting limit. Posts you already sent correct themselves the next
  time Clips Kitty checks, within a few minutes of opening it.

- **Hashtags now actually appear under your videos.** Clips Kitty has always
  chosen hashtags for a clip, but they were being sent to YouTube's keyword
  field, which nobody sees, and the description went up without them. They are
  now written into the description, where they show above the title and are
  searchable. This reaches clips you made months ago, because it happens when
  the clip is published rather than when it was created.

- **Your channel name is always the first hashtag.** Descriptions were missing
  the one hashtag that matters most for finding your other videos. Each clip now
  carries at most five, and the creator's name leads them, so the cap can never
  cut it off.

- **An age-restricted video says so.** YouTube will not hand these over to
  anyone who is not signed in, and Clips Kitty downloads without an account. It
  used to fail with a wall of yt-dlp text about exporting cookies, which read
  like a crash. It now says what happened and what will work instead. The same
  plain wording now covers failures during the first check of a link, which is
  the likeliest moment to fail and the one place it was missing.

- **The activity list follows what is happening.** New lines were being added
  at the top, so the newest event was never where you were looking. It now
  reads downwards with the newest at the bottom and scrolls to keep up, unless
  you have scrolled up to read something, in which case it leaves you alone.

---

## 1.2.0: every clip now ends with a Clips Kitty end card

### Added

- **Every clip ends with a short Clips Kitty end card.** A 2.9-second card with
  the Clips Kitty mascot is added to the end of each clip you make, so people
  who watch your clips can find the app that made them. It is joined on without
  re-encoding, so the clip itself is untouched.

- **Korean is now fully translated**, thanks to
  [@doeil1614-ops](https://github.com/doeil1614-ops). Korean was listed as a
  finished language and was not: 68 of the app's phrases were falling back to
  English. All of them are translated now, and the existing wording was reviewed
  by a native speaker, so clips are called "하이라이트 영상" (highlight videos)
  where that is what Korean creators say. If something still reads oddly,
  [#45](https://github.com/ColinGPT9/clips-studio/issues/45) is the place to say
  so.

- **Publish to YouTube from the editor.** Finish a clip, press **YouTube**, fill
  in the title, description, tags, thumbnail, playlist, audience and visibility,
  and press Upload. Clips Kitty renders your unsaved edits and uploads straight
  to your channel. No exporting the file first, no hunting for it on disk, no
  separate publishing screen. You never leave the editor.

  **Scheduling uploads the video now** and asks YouTube to publish it later, so
  you can close Clips Kitty and switch your computer off. There is no timer in
  this app and nothing to leave running.

  It is **off until you turn it on** in Settings, and it uses your own free
  Google API key rather than a shared one, which is what stops every user in the
  world drawing from the same daily upload allowance. If you never enable it, the
  editor looks exactly as it did.

  One thing worth knowing before you rely on it: until your Google Cloud project
  passes YouTube's free audit, **YouTube locks every video uploaded through an
  API to private, permanently**, and it cannot be undone in Studio. That is
  YouTube's policy, not a bug, and no software can work around it. Clips Kitty
  checks after every upload and tells you if it happened instead of claiming
  success. Uploading as unlisted or private is unaffected. See
  [README "Posting publicly"](README.md#posting-publicly).

  This is new, and few people have tried it yet. If you set it up, tell us how it
  went through the Feedback Hub, whether it worked or not.

- **Star the clips you have exported, and export a whole video at once.** Each
  clip in the Clip Editor has a star next to its delete button. Exporting a clip
  stars it, and you can star or unstar any clip by hand. **Export all** saves
  every clip from a video or stream that is not starred yet, so nothing gets
  exported twice. Clips you exported before this update start out starred, from
  the app's export history.

- **"No clips" explains itself.** When a video produces nothing, the app now
  says so where the clips would have been, with the numbers behind it: how many
  moments were considered, the best score any of them reached, and the
  threshold they were measured against.

  When the reason is that nobody was on screen: gameplay, top-down games,
  anything without a person in frame. It says that too. Part of a clip's score
  is whether someone is visible, so that footage scores zero on it rather than
  merely low, lands under the threshold, and comes back empty. That is working
  as designed, and until now the app gave no hint of it: the screen just said
  "No clips for this video yet", which reads like a fault.

  It only names that cause when the detector actually looked and found nobody.
  A quiet talking-head video that simply did not score well is told apart from
  gameplay and gets the plain numbers instead: being confidently wrong about
  someone's footage would be worse than saying nothing.

- **Reasoning models find clips.** DeepSeek-R1, OpenAI's gpt-oss and NVIDIA's
  Nemotron 3 Nano could finish a video with no clips and no error: Ollama either
  spent their answer on thinking or blanked it while they reasoned. Each is now
  sent what it needs, and all three are listed on the Models page. The models
  setup installs are sent exactly what they were before.

- **Streamer tools can hand a finished stream to Clips Kitty.** A new supported
  API, `/integrations/streams`, takes a stream's platform, channel and start and
  end times.
  - **Finds the VOD:** looks up the one Twitch or YouTube publishes afterwards,
    and queues it once.
  - **Asks when it can't look:** Kick, or no channel name, gets a request for the
    link.
  - **Never starts other waiting videos** along with it.
  - **Reports progress and time left** in the same terms the app shows.

  The OBS plugin is the first thing built on it. `/health` now also reports
  `app_version` and `api_version`, so a tool can tell when Clips Kitty needs
  updating.

### Fixed

- **The local API only answers requests addressed to this computer.** A web page
  could previously reach it by pointing its own domain at 127.0.0.1 (DNS
  rebinding). Requests carrying any other host name are now refused.
- **Bug reports lost the one field that mattered.** The reporter is required to
  say which video they were processing, and the answer was then dropped before
  the report was built. It now appears, and the question is a list of your
  recent videos rather than a text box.
- Reports also carry the video and the run summary automatically, so they are
  useful even when the description is three words. Previously the video was
  guessed from "most recently updated", which found nothing at all if the
  reporter had deleted the video first, as they usually have.
- **Editing a clip you had translated no longer fails the render.** Translating a
  clip in the Subtitles tab and then pressing "Apply edits" failed the job with a
  database error, mentioning nothing you had actually done. Re-rendering replaces
  the clip's row, and the translation still pointed at the old one. Translations
  now follow the clip across a re-render, and so do publishing records.

- **Your YouTube sign-in is no longer stored in readable form.** The saved token
  used to sit in plain JSON in the data folder. It is now encrypted against your
  Windows account, so copying the folder to another PC or user does not carry it
  over. Existing sign-ins are moved across automatically the first time.

- **`python main.py auth` works in the installed app.** It looked for your
  credentials file relative to whatever folder it happened to be started from,
  which for an installed copy is not where the file is.

- **A blocked YouTube sign-in now says how to fix it.** If your Google Cloud
  project is still set to Testing, Google refuses the sign-in, and the app used
  to tell you that you had declined the permission request. It now says to open
  Google Auth Platform, then Audience, and press Publish app.

- **Updates no longer offer an older version.** An installed copy could offer to
  "update" itself to a version older than the one it was running whenever the
  update feed was behind it.

- **Downloading an update shows real progress.** After a small first step, the
  bar used to sit at 100% for the whole multi-gigabyte download, which looked
  frozen. From this version on it counts through the app files as they arrive.

- **AI models from older versions are found again.** Since 1.1.3 the app kept its
  models in a different folder from the rest of its data, so people coming from
  0.1.x downloaded their model a second time. It now keeps using whichever folder
  already has your models.

---

## 1.1.4: setup stops asking for a model you never chose

### Fixed

- **Setup no longer asks for a model you were never meant to install.** On a PC
  without a graphics card, setup downloads the smaller AI model that suits it,
  and then told you a *different* model was missing, with a red error, directly
  under a line confirming a model was installed. The download had worked. The
  check was asking the wrong question: it wanted one specific model rather than
  any model that runs.

  It now checks whether an AI model is available at all, and names the one it
  will actually use. Downloading a model from setup also selects it, unless you
  already have a working one chosen, so picking a bigger model to try later
  will not switch you over without asking.

  **This affected every PC whose recommended model was not the shipped
  default**, which is any machine without an 8 GB graphics card. If setup told
  you `gemma:7b` was not installed straight after a download finished, this was
  why, and there was no way past it.

- **A failed YouTube download now says what went wrong.** Pasting a YouTube
  link could fail with a wall of technical text ending in `HTTP Error 403:
  Forbidden`. That looks like a broken app and reads like a broken link, and it
  is neither. YouTube hands over the video's details and then refuses to send
  the actual data to your network, which is Google rate-limiting the connection
  itself. It usually clears on its own within an hour, and Twitch, Kick and
  local files keep working while it does. The app now explains that in plain
  English instead of printing the error.

  **What the app cannot do is prevent it.** Nothing in Clips Kitty can persuade
  Google to serve a connection it has decided to throttle. If it keeps
  happening, switching off a VPN or moving to a different network is what
  actually fixes it. Reported by a user through the in-app feedback hub
  ([#81](https://github.com/ColinGPT9/clips-studio/issues/81)).

- **RTX 50-series cards no longer crash every job.** On a GeForce RTX 50 card
  processing failed part-way through with `CUDA error: no kernel image is
  available for execution on the device`, every single time. Clips Kitty was
  built against a version of CUDA that predates those cards, so it could see
  the GPU, report it as working, and then have no code it could actually run on
  it. It now ships CUDA 13, which supports them properly. Reported by a user
  through the in-app feedback hub
  ([#83](https://github.com/ColinGPT9/clips-studio/issues/83)).

- **A GPU that cannot be used falls back to the CPU instead of failing.**
  Whichever version of CUDA the app ships, some graphics card sits outside it.
  Until now that meant a job died in the middle; it now finishes on the CPU and
  says which card it could not use and why. The startup check reports this too,
  rather than calling the GPU fine right up until the crash.

### Security

- **Voice files are now found by listing the folder rather than by building a
  path from the requested name.** No release was vulnerable. The name was
  already checked against a strict pattern that rejects anything resembling a
  path, but the check was a rule about the text, and this is a property of
  where the value comes from, which is the stronger of the two. A related
  pattern that only rejected a name ending in a newline was tightened at the
  same time.

### Changed

- **GTX 10-series and older cards now run on the CPU.** Supporting the RTX
  50-series meant moving to a newer CUDA, and that does not reach back to cards
  that old. **GTX 16-series and every RTX card are unaffected**. An RTX 2060 is
  the oldest card that still uses its GPU. On the machines this does affect,
  everything still works and produces identical clips, just more slowly, and
  video encoding uses the GPU exactly as before. No version of CUDA supports
  both those cards and current ones, so it was a choice between the two.

- **The YouTube downloader is six weeks newer** (yt-dlp 2026.8.19). YouTube
  changes how it serves video often enough that this is the one component worth
  keeping current, and the shipped copy had fallen behind. Older copies
  gradually lose access to formats as YouTube moves on.

---

## 1.1.3: the app is now called Clips Kitty

> **Same app, same data, nothing to do.** Your clips, settings and creator
> profiles stay exactly where they are and open as normal. Only the name
> changed.

**Why:** the old name was too close to existing software to be listed on the
Microsoft Store. The clip editor page had the same problem and is now called
**Clip Editor**.

Everything that is a link stayed a link: the GitHub repository, this website
and the download addresses are all unchanged, so nothing anyone has bookmarked
or shared has broken.

**The version jumped from 0.1.2 to 1.1.3**, which looks odd and is deliberate.
The Store will not accept a version starting with 0, so every release used to
carry two numbers (0.1.2 in the app and 1.1.2.0 on the Store) and somebody
had to remember the mapping. 1.1.3 is above the 1.1.2.0 already published, so
from here the app version and the Store version are the same number. This is
still alpha software; the leading 1 is a Store requirement, not a claim.

### Fixed

- **Processing no longer needs to reach GitHub.** Every video tried to download
  a 7 MB detection model, even though that file was already inside the
  installer. If the download failed, so did the job: "Download failure … Retry
  limit reached". It now uses the copy it shipped with.

  **This affected 0.1.2**, so if a video failed with a download error, this was
  why. It was unpredictable rather than universal: the app looked for the file
  in whatever folder Windows happened to start it from, so it worked or failed
  depending on where the shortcut pointed, and it always worked when run from a
  developer's own copy of the source. That is why it survived to a release.
- **A video whose details were lost keeps its name.** Reprocessing a video
  after the database had been reset or moved showed the raw ID instead of the
  title, and no channel at all. The empty channel was the worse half: creator
  profiles are matched on it, so catchphrase learning and preference history
  quietly did not run for that video. It now re-fetches the title and channel
  without re-downloading the video, and still works offline.
- **The Models page headings no longer run together.** "Recommended" was wider
  than its column and collided with the next heading, reading as
  "RECOMMENDEDWHY". The column is now labelled "Model", which is what it holds.

### Added

- **Russian is now fully translated**, thanks to [@4nmus](https://github.com/4nmus),
  the first contribution to Clips Studio from outside. Russian was listed as a
  finished language and was not: 92 of the app's 208 phrases were quietly
  falling back to English. All 92 are translated now, and 56 of the existing
  ones were rewritten by someone who actually speaks Russian rather than by a
  machine. If you use the app in Russian and something still reads oddly,
  [#60](https://github.com/ColinGPT9/clips-studio/issues/60) is the place to say so.
- **Brazilian Portuguese is now fully translated**, thanks to
  [@espinafr](https://github.com/espinafr), the second contribution from
  outside. Portuguese was listed as finished and was not: 133 of the app's 208
  phrases were falling back to English. All of them are translated now, and 30
  of the existing ones were rewritten by someone who speaks the language. The
  most visible change is that clips are "cortes" rather than "clipes", which is
  what Brazilian editors actually call them. If something still reads oddly,
  [#59](https://github.com/ColinGPT9/clips-studio/issues/59) is the place to
  say so: two phrases are already known to need a second opinion.
- **Clips Studio is coming to the Microsoft Store.** Same application, same
  local processing; the Store version is updated by the Store rather than by
  the in-app updater, and its donate button opens your browser. The standalone
  installer is unchanged and stays the main way to get it.

---

## 0.1.2 (2026-08-10)

### Fixed

- **Your clip settings are remembered again.** Turning captions off, closing
  the app and reopening it brought captions back on. Five settings behaved this
  way: captions, 60s+ clips, podcast mode, longform and its mode. They were
  read from storage on startup but never actually saved.
- **The Watermark tickbox works.** It silently refused to stay ticked when no
  branding profile existed yet. It now explains that a profile has to be
  created first, rather than looking broken.
- **A failed render says what went wrong.** A memory failure used to print
  pages of encoder output for every affected clip. It now says so in one
  sentence, once, however many clips were hit.

### Changed

- **The Models page makes sense.** It had one heading, "Your hardware", over
  rows like "Multilingual" and "Newer Gemma", which are not hardware, and a
  "Why" column carrying licences and warnings at the same time. There are now
  two tables: what your machine can run, and what to pick for a particular job.
  `gemma3:4b` also appeared twice; it is one row now.
- **More models to choose from**, all free to run locally and all usable on
  clips you earn from. `gemma4:e2b` and `gemma4:e4b` are built for ordinary
  local machines and are recommended alongside the Gemma 3 line. `e2b` suits a
  low-power or older PC, `e4b` anywhere `gemma3:4b` fits. Qwen3 for translation
  and multilingual work, and Mistral Nemo or Phi-4 for anyone who wants a
  plainly permissive licence.

---

## 0.1.1 (2026-08-09)

The release that made 0.1.0 usable. Both bugs were packaging mistakes, and both
were invisible on a development machine, which is exactly how they reached a
release.

### Fixed

- **No clip could be produced, from any source.** Every job died partway with
  `No module named matplotlib`. The bundle excluded a library that the tracking
  model needs in order to load at all.
- **YouTube downloads failed** with `ffmpeg is not installed`. FFmpeg ships
  inside the app, but the downloader looked for it on the system instead of
  being told where it lived, so it could not join YouTube's separate video and
  audio streams. Twitch and Kick were unaffected, because their recordings
  arrive as a single stream, which is what made it look like a YouTube
  problem rather than a packaging one.

---

## 0.1.0 (2026-08-08)

First public alpha.

- Paste a Twitch VOD, Kick VOD or YouTube link and get vertical clips with
  word-synced captions and written titles.
- Everything runs on your own computer. No uploads, no subscription, no cap on
  how many clips you make.
- One installer. It carries the app, the engine, FFmpeg, the AI runtime and the
  tracking and transcription models. The only thing fetched afterwards is the
  language model, sized to your graphics card on first launch.
- Editor for fixing anything the AI got wrong, multilingual captions, creator
  profiles that learn from your corrections, and a queue that runs unattended.
