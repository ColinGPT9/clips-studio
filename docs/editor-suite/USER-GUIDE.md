# Clips Kitty editor: user guide

This guide explains Clips Kitty's new editing tools, for creators. Each tool has its own section below. A section fills in once its tool is ready to use; until then, it says which step of the work brings it.

None of this changes automatic clipping: Clips Kitty keeps making your clips the way it does today, unless you force an encoder in settings.yaml (see **Good to know** under Export settings). The new tools are there when you want them.

## Export settings and smaller files

Clips Kitty makes its clips at 1080p: tall 1080x1920 videos, or wide 1920x1080 ones in Longform. Export used to save an exact copy of the clip, and it still does unless you choose otherwise. Now you can also export smaller files, other sizes and shapes, or files kept under a size limit for sites that refuse big ones.

### Choose how clips export

Open **Settings → Export**. What you choose there is what the **Export** button uses from then on. Each choice is saved as soon as you make it. Hover over any choice to see what it does.

- **Export as: Original** is the default. Your clip is saved exactly as Clips Kitty made it, straight away. Nothing changes for you unless you pick something else.
- **Export as: Custom** shows the rest of the choices:
  - **Size:** from 720p up to 2160p (4K). The number is the short side of the picture, so 720p makes a tall clip 720x1280 and a wide one 1280x720. No side goes past 4096, so a long custom shape can come out smaller than the number says. **Custom size** lets you type your own width and height, each from 720 to 4096.
  - **Shape:** the clip's own shape (**Same as clip**), **Tall (9:16)**, **Wide (16:9)**, **Square (1:1)**, **4:5**, or a custom shape. When the shape changes, **Fill** says how the extra space is filled: **Crop to fit**, **Blurred background** (a blurred copy of the clip behind it), or **Colour bars**, in a colour you pick.
  - **Quality:** Smallest file, Balanced or High. **Custom** lets you set the quality number or the bitrate yourself.
  - **Format:** H.264 plays everywhere. HEVC makes smaller files at the same quality, but some older devices and sites can't play it. AV1 is offered only if your graphics card can make it. A format you chose before that this PC can't make now is marked **(not on this PC)**. For a format both your processor and your graphics card can make, **Made on** lets you choose Automatic, Processor or Graphics card.
  - **Frame rate:** the clip's own, or 24, 25, 30, 50 or 60. It never goes above the clip's, so a 30 fps clip stays at 30.
  - **Sound:** from 64 to 320 kbps. 128 is plenty for speech.
  - **Keep files under a size limit:** off unless you tick it, and while it's off there's no limit. Ticking it lets you type a limit of 5 to 4000 MB in the box under it. The box fills in the last limit you used, or 100 MB the first time. A clip that could fit under your limit is made just as it would be without one, so the limit never makes it bigger. So is a clip whose size Clips Kitty can't tell beforehand, unless you set its bitrate yourself (Custom): one made on an NVIDIA graphics card, or on an Intel one in H.264 or HEVC; or one made on the processor that has colour bars or a blurred background or is very still, such as a slideshow. Only a clip Clips Kitty is sure won't fit is made smaller straight away, just enough to fit its length as far as the picture allows, and that size is below the smallest it expects the clip to be without a limit. Clips Kitty checks every finished file. If one came out over your limit, it makes it again to fit, as far as the picture allows, and you get the smallest file it made. An export made again takes longer, often twice as long or more: that's what the **⚠ Slower** warning beside the ticked box means. A smaller file can also look less sharp.

The bottom of the card shows about how big a minute of a 60 fps clip comes out with your choices. Where the size depends on the footage, it's a range, because busy footage (gaming, fast motion) needs more space than someone talking. On an AMD graphics card, or for AV1 on an Intel one, it's one figure instead, for a typical clip. If your choices enlarge the picture of a tall 1080x1920 clip, as 1440p and 4K usually do, an **⚠ Enlarged** warning appears beside the figure: an enlarged picture looks no sharper. If your size limit is too small for a clip of up to 3 minutes, at up to 60 fps, to look good, the card shows **⚠ Limit too small for long clips**; hover over it to see how long a 60 fps clip can be under that limit. A smaller Size or frame rate fits longer clips.

Going back to **Original** keeps your Custom choices, so they're still there the next time you pick Custom.

### Exporting

Click **Export** as usual.

- With **Original**, the copy is saved straight away, as before.
- With **Custom**, the clip is made in the background. A progress bar under the buttons shows how far along it is (**Waiting to export…** while another export finishes first, and **Making it smaller…** if the file came out over your size limit and is being made again), and you can keep working or press **Cancel**. When it's done, you see the file's name, its size and its width and height, for example "Exported my-clip.mp4 · 23 MB · 720×1280". A cancelled export leaves no file behind.
- **Export all** works the same way: one bar for all of them, and **Cancel** stops the ones that aren't finished. When they're all done, it says how many were exported and how big they are together. Each clip gets its star as its file is made.

Exports have a lane of their own. They don't wait for videos being processed, and processing doesn't wait for them. Exports also run at a lower priority, so your PC stays usable. While the Dashboard is open, its **Activity** list notes when each export starts and how it ended.

If your graphics card fails while making an H.264 or HEVC export, Clips Kitty makes it on the processor instead. That takes longer, but you still get your file. AV1 can only be made on a graphics card, so if yours can't make an AV1 export, the export fails. If you chose **Graphics card** under **Made on** and it isn't working, the export doesn't start, and Clips Kitty says why.

### Clips over 100 MB on WoopSocial

WoopSocial accepts clips up to 100 MB. A 60 fps clip longer than about 2 minutes usually goes over that. In the WoopSocial card in Settings (switched on), tick **Make a smaller copy when a clip is over 100 MB**. Clips Kitty then sends a copy under about 95 MB: the same size picture if it still looks good, or 720p if not. The copy is deleted once it's sent, and your clip stays as it was. It's off until you tick it.

### Good to know

- Clips Kitty makes your clips exactly as before, unless you force an encoder in settings.yaml (the last point below).
- Some limits are too small for a long clip to look good. Clips Kitty won't squeeze a clip until the picture falls apart: it squeezes it no further than still looks all right, rough but watchable, so the file can come out bigger than your limit. The finished export then says **over the size limit**; hover over it to see why. Settings → Export warns you beforehand when your limit is too small for a clip of up to 3 minutes at up to 60 fps. For a longer clip, or one above 60 fps, you may only find out when its export is done.
- If you force a particular graphics card or the processor for rendering in settings.yaml (`video.encoder`), that choice now applies to everything Clips Kitty renders, not just some of it.

## Make clips again from a video you already added

Made a video's clips with a setting you didn't want, like 60+ second clips? You can make them again with other settings.

### Making clips again

The **Make clips again…** button is no longer on the **Clips** page. To make a video's clips again, paste its link or add its file again on the **Dashboard**: Clips Kitty says the video was already processed and offers **Process again** with the settings you chose. That keeps the existing clips and adds the new ones beside them.

### Your cuts stay where they were

When you change a clip's start or end in its details, or ask the AI chat to, your cuts and muted words stay on the same moments of the video:
- Made longer, the part you added plays.
- Made shorter, cuts and mutes outside the clip go.
- If none of the parts you kept are inside the new start and end, the whole clip plays.

Before, a new start moved every cut and mute to a different moment.

### Good to know

- The old clips stay. Delete the ones you don't want yourself.
- A match reel from before stays as it is, so no new reel of the same kind is made. For a new one, delete the old reel first, then make clips again.

## Caption fonts and animations

Your captions can now use 12 bold caption fonts that come with Clips Kitty, move when they appear, and keep out of the way of TikTok's, Reels' and Shorts' own buttons. Nothing changes until you pick something: Classic, the look your captions have always had, stays the default.

### Pick a look

The caption settings (when you add a video, and in a queued video's settings) start with **Presets**, a row of ready-made looks, each name written in its own font. Click one and every caption setting is filled in for you:

- **Classic:** white Arial, three words at a time, at the bottom. Your captions as they've always been.
- **Bold pop:** a heavy, round-lettered font, two words at a time, each word lighting up yellow as it's said, and every caption popping in.
- **Clean fade:** a clean font in ordinary capitals and small letters, four words at a time, fading in and out.
- **Karaoke:** each word fills with yellow as it's said, like a sing-along.
- **Bounce:** a fun rounded font in the middle of the screen, bouncing in, each word lighting up green.
- **Slide up:** a tall, narrow font that slides up into place.

Every look except Classic also turns on a **Safe zone** (TikTok for Bold pop, Karaoke and Bounce, Instagram Reels for Clean fade, YouTube Shorts for Slide up), which keeps the captions narrower so they stay clear of the app's buttons. Set **Safe zone** to Off if you want them wider.

After picking a look, change anything you like: the font, the size, the colours. Your change just edits the look, and the preset no longer shows as picked. Picking a look doesn't change **Second speaker in another colour**.

### Fonts

The font list has two groups: **Windows fonts**, the ones on every Windows PC (Arial, Impact and the rest), and **Fonts that come with Clips Kitty**, 12 of them: Anton, Archivo Black, Bangers, Barlow ExtraBold, Bebas Neue, Bowlby One, Kanit ExtraBold, Lilita One, Passion One Black, Poppins ExtraBold, Russo One and Titan One. Each name is shown in its own font, so you can see it before you pick it.

They're built into the app, so your clips look the same on any PC, even one that doesn't have them installed.

### Animations

**Animation** sets how each caption comes on screen. Hover over it for a short description.

- **None:** captions just appear, as before.
- **Pop:** each caption grows quickly into place.
- **Fade:** each caption fades in, and fades out just before the next one.
- **Bounce:** each caption grows a little past full size and settles back.
- **Slide up:** each caption rises a little into place.
- **Karaoke:** each word fills with your highlight colour while it's said. It does the same job as **Highlight each word as it's said**, so that switch shows as included while Karaoke is on. On a clip you've cut or sped up in the editor, the fill moves through each caption evenly by word length instead of following each word exactly. In Arabic, Hebrew and other right-to-left languages Karaoke isn't used, and the captions are shown without it.

The animations are quick (a fifth of a second or less), so captions still appear exactly when the words are said, and they never change the words. They play in full even when the first word is very short, and a caption that pops or bounces keeps the same lines from start to finish, also when it has a hyphen, a dollar sign or a percent sign in it (TWENTY-FIVE, $500, 50%). A very short caption (one quick word) fades in and out faster, so it still shows at full colour. A caption with an emoji, or in a language such as Thai, Hindi or Arabic, fades in at full size when you pick Pop or Bounce, because growing it could move its line breaks. If you edit caption times so two captions are on screen together, those two just appear (or fade), so they stay stacked and readable. The example below the settings plays the animation roughly; your finished clip shows exactly how it looks.

### Keep clear of the app's buttons

TikTok, Reels and Shorts put their own buttons down the right side of your video and your name and description at the bottom. **Safe zone** keeps your captions out from under them. Choose the app you post to most:

- **Off:** captions where they've always been.
- **TikTok**, **Instagram Reels** or **YouTube Shorts:** captions stay narrower so they keep away from the buttons on the right (and stay centred), and captions at the top move down below the app's top bar. Captions at the bottom already sit above all three apps' bottom text, so they stay at the same height. With **Slide up**, bottom captions sit a little higher on TikTok and Reels, so they don't slide in from under the app's text.

A word can't be split across two lines, so a caption with one very long word (like CONGRATULATIONS, or a long word at a big size) is made a little smaller, just that caption, so the whole word stays clear of the buttons. Chinese, Japanese and Thai are written without spaces, so a whole caption counts as one word there and is made smaller the same way; fewer **words per caption** keeps those captions big. Hindi and Arabic captions can't be measured this way yet: a single very long word in those languages can still reach under the buttons.

The example below the settings shades the area that app covers, and shows your caption where it will sit. The apps move their buttons a little from phone to phone, so treat it as a guide. Safe zones are for tall clips only; wide clips aren't changed.

### Other languages

The 12 new fonts are made for languages written in the English alphabet. Some cover more: Russo One has Russian, Ukrainian and other Cyrillic letters, Kanit ExtraBold has Thai and Vietnamese, and several have the accented letters of Polish, Czech, Romanian, Turkish and Vietnamese. Clips Kitty checks every letter your video's language uses. If your chosen font is missing even one (for example Romanian's Ț, or the extra letters of Kazakh), it uses a Windows font that has them all, the same way it always has for languages like Hindi, Japanese and Arabic: your captions never show empty boxes, or a letter in a different font in the middle of a word. Translated captions work the same way, language by language.

### Good to know

- If one of the new fonts is ever missing from your copy of Clips Kitty, that clip's captions are made in Arial instead, and the clip is still made. The video's progress notes say which font was missing, and say so too if all the new fonts are missing.
- If you render on a second PC (Settings → Advanced settings → Remote rendering), update Clips Kitty on that PC too. Until you do, that PC says it needs an update and takes no clips.
- Exports (Settings → Export) keep the captions exactly as they are in your clip.
- Captions clear in the quiet parts of a clip: a caption goes when its last word has been said, and after a pause of more than 0.8 seconds the next word starts a new caption, even if the one before had fewer words than you set. Captions you edited yourself keep their times.

## Creator notes for the AI, and free sound effects

You can now tell the AI who a creator is in your own words. Nothing changes until you write something.

### Tell the AI about a creator

1. Open **Creators** and click a creator.
2. Write in the **About this creator** box, at the top of their profile. You have 600 characters; a counter appears when you get close. It saves when you click away from the box.

Say who they are, what their videos are about, and which moments matter most. For example:

> Plays horror games with two friends. The best moments are the jump scares and the arguments afterwards.

**What it changes:** the AI reads your note as background when it picks clips from that creator's videos and when it writes their titles, descriptions and hashtags. It works from the first video, before Clips Kitty has learned anything about the creator, and whether **Learning enabled** is ticked or not.

**What it doesn't change:**

- It adds no points to a clip's score by itself. The AI simply knows more about what it's looking at.
- It isn't a list of orders. The AI treats it as background, so "only make clips about cooking" may not be followed to the letter.
- Leave the box empty and Clips Kitty works exactly as it did before.
- Other creators aren't affected. Each has their own box.

**Wipe learned memory for this creator** removes what Clips Kitty learned by itself and keeps your note, because you wrote it. Deleting the creator's profile removes the note with it. If you merge two creators, the one you keep holds on to its note; if it had none, it takes the other's.

Your note stays on this PC. The one exception: if you turned on cloud AI with your own key (Settings → AI), the note is sent to that provider with the rest of the request, the same way what Clips Kitty learned about the creator already is. It's sent nowhere else.

### Music

Clips Kitty doesn't come with music. To put music under a clip, import your own music file in the editor and place it there.

### Sound effects

56 short sound effects (clicks, dings, hits, risers, zaps, an error sound and a scratch), also free to use anywhere, now come with Clips Kitty. You'll be able to drop them onto a clip in the new editor, which arrives in a later update. There's nowhere to place them yet.

### Good to know

- A clip with your own music file is made on this PC, where the file is, even when a second PC renders clips (Settings → Advanced settings → Remote rendering).

## AI voices

Clips Kitty has a voice of its own. It speaks when you dub a clip into another language and when you make a voice-over in the editor. It runs on your PC and needs no account and no internet.

### The built-in voice

The built-in voice speaks English, Spanish, French, Hindi, Italian and Portuguese, with several voices for most of them. For the other dubbing languages (Arabic, Bengali, Chinese, German, Indonesian, Russian, Turkish, Urdu and Vietnamese), Clips Kitty uses the dubbing voices it has always had.

The built-in voices may be used in videos that earn money.

### Choosing a voice

In **Settings → Voice**:

1. Pick who speaks: **Built-in**, **Voicebox**, **VoiceStudio**, **Another local voice app**, **ElevenLabs** or **OpenRouter**. A click (or Space) saves your choice. With the arrow keys, the voice you stop on is saved after a moment, so moving through the list saves nothing on the way. A voice that can't work yet is not saved: **Another local voice app** is saved once you type its address and press **Save**, and ElevenLabs or OpenRouter once its key works.
2. Pick the voice you want as your usual one.
3. Click **Hear this voice** to listen to a short sample.

When you dub a clip, the editor offers the same voices, and you can pick a different one for each language. Dubbing is in the editor: open the clip in the editor, go to **Text & Captions** in the editor's Library, click **Other languages** under **Captions**, and switch on **Dub the voice**.

### Using Voicebox, VoiceStudio or another voice app

If you want more voices, or a copy of your own voice, you can use a voice app you installed yourself. Clips Kitty doesn't come with these apps and doesn't install or start them.

- **Voicebox** or **VoiceStudio:** open the app, then pick it in Settings → Voice. Clips Kitty lists the voices you already made there. It never adds, changes or deletes anything in the app.
- **Another local voice app:** pick it and type the app's address, for example `http://127.0.0.1:8880`. It has to be an app running on this PC.

The app has to be open while Clips Kitty speaks. If it's closed, the card says so (for example **Open Voicebox to use it**). A dub you start then stops straight away and tells you why, so you never get a different voice than the one you picked. If you'd rather carry on with the built-in voice while your app is closed, you can allow that in the card.

If your voice app has no voice for a language you dub into (for example only English voices, and a dub into Spanish), that language isn't dubbed and gets subtitles only. The editor's Other languages page says so under the voice before you start (for example **Voicebox has no voice for Spanish.**), and the job's log says it again.

### ElevenLabs on your own key

ElevenLabs is a paid service. It uses your own ElevenLabs account and credits. Clips Kitty has no ElevenLabs account of its own and never pays for it.

1. In **Settings → Voice**, pick **ElevenLabs**.
2. Paste your key (in your ElevenLabs account, under API keys) and click **Save**. Clips Kitty checks it with ElevenLabs first, which costs no credits. A key that doesn't work is never saved. Until a key is saved and works, your voice (and your dubs) stay as they were: ElevenLabs becomes your voice only once its key works.
3. The card then shows **Key ending ••••** and its last four characters. That is all it ever shows of it. **Remove** deletes it from this PC. If ElevenLabs is your voice then, your voice goes back to the one you used before it (or **Built-in**), and the card says so.

Your key stays on this PC, stored like your other keys, and is sent only to ElevenLabs. What you ask it to say (the script of a voice-over, or a dub's sentences) goes to ElevenLabs, under their own terms. The built-in voice never speaks in ElevenLabs' place: if the key is missing, refused or your account is out of credits, Clips Kitty says so and adds nothing.

On ElevenLabs' free plan, videos may not earn money and must credit ElevenLabs; a paid plan allows videos that earn money. ElevenLabs speaks between 0.7x and 1.2x, so a faster or slower speed uses the nearest one. A dubbed sentence that runs long is sped up a little instead of being spoken (and paid for) twice.

If you haven't picked an ElevenLabs voice, one of ElevenLabs' own ready-made voices speaks, never one of your cloned voices. To use one of your own voices, pick it.

A dub in an ElevenLabs voice starts only from the Clips Kitty app itself, not from a script or plugin, and the job's log says how many characters each language's dub sent to ElevenLabs. **Hear this voice** for an ElevenLabs voice works only in Settings, and uses a few of your ElevenLabs credits the first time you hear each voice.

### OpenRouter voices on your own key

With one OpenRouter key you can pick voices from several makers: Google (Gemini), ElevenLabs, Microsoft, Grok and HeyGen. You pay OpenRouter for what you use, from your own credits (**Add credits** in the card opens that page), and one voice maker is free. Clips Kitty has no OpenRouter account of its own and never pays for it.

1. In **Settings → Voice**, pick **OpenRouter**.
2. If you already use OpenRouter in Settings → AI, it's ready: it is the same key. If not, click **Sign in with OpenRouter** and approve Clips Kitty in your browser, or paste your key and click **Save**. Your voice changes once the key works. Your AI settings (clip picking, AI Chat, transcription) stay as they are.
3. Pick a **Voice maker**. Each shows about what a one-minute voice-over costs today, from OpenRouter's own price list, or **Free**. Languages with longer words can cost a little more.
4. Pick the voice you want as your usual one, and click **Hear this voice** for a short sample. The first sample of each voice uses a little of your credit.

Good to know:

- **The free one, HeyGen Voice Turbo (free),** is for trying things out. OpenRouter lets you send a small number of free requests a day, and each line of a voice-over or sentence of a dub uses one, so it's enough for a few short ones. It is not for videos that earn money.
- **Languages:** ElevenLabs v3 speaks all 19 languages Clips Kitty offers, the others a few less. If a voice maker doesn't speak a language, the card says so, and a dub into it is not made.
- **Speed:** Gemini and HeyGen have no speed setting, so they speak at 1x. The others each have a range, and a speed outside it uses the nearest one.
- **If OpenRouter stops offering a voice maker,** it leaves the list. If it was yours, Clips Kitty says so and speaks with nothing else until you pick another.
- The built-in voice never speaks in OpenRouter's place. If the key is refused, your credits run out or you're offline, Clips Kitty says so and adds nothing. Press **Make voice-over** to try again.
- **If OpenRouter refuses the key,** the card says so and **Ready** goes away. Click **Remove** and paste the key again, or sign in again.
- If OpenRouter takes too long to answer, Clips Kitty does not ask again by itself, because the first try may have been charged. Look at your activity on OpenRouter before you try again.
- After a voice-over, the pane says about how many cents it used, or **Free** and how many of the day's free requests it took.
- To remove the key, click **Remove** in the Voice card, or in Settings → AI. It is one key, so AI that runs on OpenRouter stops working too. If OpenRouter was your voice, your voice goes back to the one you used before it.

What you ask it to say goes to OpenRouter and on to the company behind the voice, under their terms. HeyGen's terms for its paid plans say it may use what it receives to train its AI.

A dub in an OpenRouter voice starts only from the Clips Kitty app itself, and the job's log says how many characters each language sent. If you close Clips Kitty while it makes such a dub, or one with ElevenLabs, it waits on the Queue page: **Retry** makes the whole dub again, on your account.

### Make a voice-over

The voice-over tool is in the editor: **Voice-over from text**, Concat's own text to speech pane (the speaker on the timeline's tray, or **File → Voice-over from text**). The microphone beside it, **Record Voiceover**, records your own voice instead.

1. Open the clip on the Editor page and open **Voice-over from text**. Under **Clips Kitty voices**, pick **Voice from**, the language and the voice. Your choice in Settings → Voice is picked to begin with.
2. Type or paste the script. Each line becomes its own piece, so you can redo one line later.
3. Leave **Captions** on to get captions timed to the spoken words, in your clip's own caption style.
4. Press **Make voice-over**. It starts at the playhead. Each line lands on a new voice track under the clip, with its captions on a lane at the top. One Ctrl+Z takes the whole voice-over back, and the pane then stops saying it was added. Each line is brought to the same loudness as Clips Kitty's clips, with its own peaks held, whichever voice speaks it, so the voice is about as loud as the clip's own speech. The clip's own sound is not turned down, so where the voice and the clip's sound play together the video is louder: lower the clip's volume on the timeline under the voice if you want the voice to stand out. When you save the clip back into Clips Kitty, any peak that goes over is held just under the top.

**Tab** goes through the pane in order: Script, Voice from, Language, Voice, Speed, Captions, then **Make voice-over**; **Shift+Tab** goes back the same way. A field out of sight scrolls into view. While the pane is open, **Voice from** says beside Voicebox or VoiceStudio when that app is closed (for example **Open Voicebox to use it.**).

To redo one line, select its piece (or one of its captions) on the timeline: the pane turns to that line with **Redo this line**. Change the words or the voice and press it. Only that line is spoken again; the later lines of that voice-over move to make room, and nothing else moves. If a later line would run into another piece, it stays where it is and the pane says so.

If your clip's own captions show at the same time as the voice-over's, the pane says so: turn one caption lane off on the timeline if you only want one.

With the built-in voice and ElevenLabs, each caption word starts within one video frame of the spoken word. Voicebox and VoiceStudio don't say when each word is spoken, so Clips Kitty times their words itself: in our tests about 87 in 100 words were within one frame and the rest were at most about 0.14 seconds off. If a caption looks early or late, drag it on the timeline. Voicebox has no speed setting, so a voice-over with Voicebox is always spoken at 1x, and the pane says so if you asked for another speed. Some OpenRouter voices (ElevenLabs, Grok and HeyGen) say when each word is spoken; Clips Kitty times the words of the others itself.

A voice-over works on gaming split clips too: the voice track goes under all of the clip's picture lanes, which stay as they were.

You can also ask AI Chat: "make a voice-over on this clip that says: ...". A voice-over from AI Chat or another app always goes on the clip's own tab, even while a language tab shows: the editor turns to the clip's own tab, and the answer says so. Or let it write the words: "draft a 20 second voice-over script for this clip and add it" reads what the clip says and writes the script itself. It uses your usual voice unless you name another, and it asks what to say if you give it neither words nor a clip to write about. AI Chat and other apps use ElevenLabs only when it is your voice in Settings → Voice, send at most 5,000 characters at a time, and say how many characters went to your ElevenLabs account. The pane says that too after each voice-over made with ElevenLabs. OpenRouter has the same limits, AI Chat can use only the voice maker you picked, and the answer says about how many cents it used, or that it was free.

If a voice-over stops part-way (a voice app closed, ElevenLabs ran out of credits), the lines already spoken are kept for an hour. Press **Make voice-over** again with the same script and voice and they are used again instead of being spoken (and paid for) twice.

### Voices and videos that earn money

Some voices may not be used in videos that earn money. Clips Kitty marks those with a small **not for monetised videos** tag. VoiceStudio's usual voice is one of them. For another local voice app, Clips Kitty can't tell, so check with the app the voice comes from. For OpenRouter, the line under **Voice maker** says whom to check with. With the free voices, the pane says under **Voice** that they are not for videos that earn money, and again after a voice-over.

### Good to know

- The first sentence takes a few seconds while the voice loads. After that it speaks faster than you can listen.
- The built-in voice doesn't speak Japanese. Chinese is spoken by the older dubbing voice.
- Voicebox has no speed setting, so a dubbed sentence that runs long isn't spoken again faster, as it is with the built-in voices. Clips Kitty speeds the finished sentence up a little instead (or slows a short one down), without changing how high or low the voice sounds.
- A voice you save as your usual one in Settings → Voice is the voice of your dubs in that language, unless you pick another on the editor's Other languages page.
- If the voice you picked can't speak when the dub is made, the dub ends as failed and tells you why. It never says it exported a dubbed video that wasn't made.
- A voice-over never switches to another voice: with Voicebox or VoiceStudio closed it says **Open Voicebox to use it** (or VoiceStudio) and adds nothing, even if you allowed the built-in voice to stand in for dubs.
- A voice-over's sound files are kept with the editor project, so they are still there when you open it again.
- A voice-over stays on the clip's own tab. The tabs made on the Other languages page don't copy it: they have their own dub, and the voice-over's words aren't translated.

## The editor

Clips Kitty has a full editor for when you want to do more than a quick fix: a timeline with tracks, cuts, captions, text, sound and export. It's called **Clips Kitty Editor** and it opens inside the Clips Kitty window, on the **Editor** page. It's based on Concat, an open-source video editor.

It is the one editor: the old small one (**Edit this clip**, called Quick edit in these notes) is gone. Its subtitles and dubbing are in the editor's **Text & Captions**, under **Other languages**, and its YouTube upload is in the **Publish** window. Some of its tools come back in later updates: see **Not in the editor yet** below.

If you don't see **Editor** in the menu on the left, your copy of Clips Kitty doesn't have the editor installed, so clips can't be edited: **Edit** is off, and pointing at it says the editor wasn't found. Subtitles and dubbing (**Other languages** in the editor's **Text & Captions**) are in the editor too, so they can't be reached either. Everything else works as before.

### Open a clip in the editor

1. Go to **Clips** and pick a video.
2. Point at a clip and click **Edit** (next to **Publish**). You can also click a clip and then the big **Edit** button in the clip's panel.
3. The **Editor** page opens straight on your clip: the bar at the top shows the clip's name and how far it is, and the page says **Opening the editor…** until the editor appears. The first time, Clips Kitty gets the clip ready, which takes a few seconds for most clips and up to a minute or two for some (gaming, sport or letterboxed clips). After that it opens straight away. Changed your mind? Click **← Projects**: it stops opening the clip. A clip that was being got ready for the first time is still made, and it stays in **Recent projects** for next time.
4. Opening another clip while one is open saves and closes the first one, the same as **← Projects**. Opening the clip that is already open just shows it again, as you left it. If the new clip can't be opened, the bar says why, and **← Projects** takes you back.

In the editor:

- The video is your clip with the AI's framing. The parts you cut are separate pieces on the timeline: drag a piece's edge to take a cut back.
- A tall clip from a wide video opens as the wide video. Click a shot and pause: the sides the crop cuts off show faded around the frame. Drag the picture left or right to move the whole shot. A shot is one camera shot of the video, from one camera cut to the next. The shot you move stays where you put it for all of its length and stops following the action; the shots you don't touch keep following it. If you cut a shot into pieces yourself, its pieces still move together. Right-click a shot and pick **Automatic framing** to put the whole shot, every piece of it, back where the AI framed it. One **Ctrl+Z** takes back a slide.
- The captions are text on their own track. Click one to change its words, colour or size.
- The hook, music and watermark are there as their own items when the clip has them.
- Each animation added with **AI Chat** (a lower third, a subscribe button, a title card) is a layer of its own on top, named **Animation:** and what it is. Drag it, trim it, make it smaller in a corner, fade it or delete it like any other layer. Your export shows it as the editor does.
- If something from the clip couldn't come along (for example the lit-up word in your captions), the bar at the top says **Some things from the clip are not carried over.** Point at it to read what.

The editor saves by itself as you work. **← Projects** at the top saves and closes the project.

### Save and Export

For a clip, the button in the editor (top right) is **Save**: click **Save**, then **Save**. For a whole video or a file it's **Export**: click **Export**, then **Export**.

- **A clip:** what you save becomes that clip's video in your Library. The bar says **Saved as this clip's video.** If you changed the words of your captions, they're saved with the clip too (**…with your caption words**), so subtitles in other languages use them. That works while each caption stays where it was. If you moved, cut or deleted captions, Clips Kitty can't match them to the clip's own caption lines, so the bar says **Other languages keep the old caption words.** and the clip keeps its words from before. A clip that was already cut or sped up before you opened it (by the AI or the old clip editor) has captions that can't be matched either: it keeps its words from before, and the bar says nothing about them.
- **A whole video or a file:** it's saved to your export folder (the one in Settings). If you haven't chosen one, it goes to your Downloads folder, the same place the app's other Export buttons use. The name box starts as "project name - date"; change it if you like, and that is the file's name. The bar says where, with **Show in folder**.

The Save or Export window says under the name where your video will go: **Replaces this clip in the Library**, or the export folder. If you deleted the clip from your Library meanwhile, it goes to the export folder, and the window says so.

No end card is added to what you save or export from the editor.

### Publish

When a clip is saved as the clip's video, click **Publish** at the top of the Editor page. It opens the same **Publish this clip** window as the clip's **Publish** on the Clips page, so you pick your platforms and send it the same way. The editor steps aside while the window is open.

The window has, besides the platforms:

- **YouTube (direct upload)**, when you turned on direct upload to YouTube in Settings: the title, description, playlist, thumbnail and schedule, then **Upload now**. For the thumbnail, slide **Frame at** to any moment of the clip, check the picture beside it, and click **Use this frame**; or pick one of the suggested frames, make some, or upload an image.
- **Published links**, once the clip is live somewhere and Discord is connected: open each post, or send its link to Discord.

With only YouTube's direct upload turned on, **Publish** works too and the window shows just that.

- **Publish** sends the clip in your Library, so it turns on after you **Save**. Before that, point at it to read **Save first: Publish sends the clip in your Library.**
- It sends the clip as you last saved it. Save again after more changes.
- If the clip was changed meanwhile (made again, for example), your save is kept next to the clip instead, and **Publish** stays off: point at it to read why.
- Publish is there for clips. It works the same as on the Clips page: the window opens even with nothing set up yet. To send the clip, set up WoopSocial, Upload-Post or YouTube's direct upload in Settings.
- In the window, **Esc** is **Cancel**, and **Tab** stays inside it.

### Other languages (subtitles and dubbing)

Subtitles and dubbing are made inside the editor, next to its captions. With a clip open, go to **Text & Captions** in the editor's Library and click **Other languages** under **Captions** (below **Auto captions**). There is nothing for them at the top of the Editor page any more.

- Tick the languages you want (19 of them, each in its own name, for example **Español**). A language that already has a tab is ticked and greyed out, with **Has a tab**.
- **Dub the voice** also speaks the translation with a voice, on a lane of its own, and turns the clip's own sound down. Pick a voice for each language on its row. A language's **Voice** list shows the voices of your voice in Settings → Voice for that language (the built-in voices, your Voicebox, VoiceStudio or other voice app's, or your ElevenLabs or OpenRouter voices). Change your voice in Settings → Voice and the lists follow when you come back to the Editor page, without reopening the clip. A language with no voice gets the translated captions only, and its row says so.
- **Words to keep as they are**: names, sponsors and in-jokes the translator should leave alone. Click a kept word to let it be translated normally again.
- The line under it says which model translates. If Qwen would translate better, it offers it (**Use it for translation**, or **Install and use**, about 4.7 GB, once).
- Above **Make language tabs**, **Makes:** names every ticked language that will get a tab, also one you ticked last time that is scrolled out of sight. With an ElevenLabs or paid OpenRouter dub it also says about how many characters the dub sends (the clip's captions, once for each language).
- Click **Make language tabs**. A bar and a line say how far it is, and you can keep editing meanwhile. When it's done, the editor closes and opens again by itself (a few seconds), with a new tab for each language in its tab bar, and the page says **Added:** and the languages.
- Each language's tab has the captions translated in the same look, and the editor's Captions panel lists them there (for a language written in another font, such as Japanese, the panel may still say **No captions yet**; the captions are on the timeline). Read and fix them there, and export each tab with the editor's own **Export**, like the rest of the editor.
- If something stops it (Ollama isn't running, no AI model is installed, Clips Kitty is still starting), the page says so in plain words, with **Try again**.
- Clips Kitty remembers the languages and voices you picked last time.
- **Other languages** is there for clips. A whole video or a file has no clip's captions to translate, so the row isn't there.

### Phone preview: check nothing is under the app's buttons

TikTok, Instagram Reels and YouTube Shorts draw their own buttons, top bar, username and caption over your video. To check your captions, titles and webcam aren't hidden under them, use **Phone preview** in the bar under the editor's preview (beside the shape and quality pickers).

1. Pick **TikTok**, **Instagram Reels** or **YouTube Shorts**. That app's buttons and text are drawn faintly over the picture. Pick **Phone preview off** to hide them.
2. A caption, title, webcam or Game UI layer that sits under the app's buttons, top bar or caption area gets an amber outline. Point at it to read where, for example **Under TikTok's buttons**. Nothing is moved for you: drag it clear yourself.
3. While you drag something, the edges of the app's safe area are snap lines too (with snapping on), so a caption or gaming layer lines up just clear of the app.

- It's only a preview: it's never in your export, and clicks go straight through it to your video.
- It's for tall 9:16 projects. On another shape it's off, and pointing at it says why.
- The editor remembers your pick. Until you pick, it starts on the app your clip's captions were made for (for example Reels when your caption style keeps clear of Reels).
- Gaming clips work the same way: the webcam, second webcam and Game UI layers are checked too. The gameplay layer and a layer filling the whole width at an edge are meant to run under the apps, so they aren't outlined.

### Change the layout without closing the editor

**Layout…** at the top of the Editor page changes a clip's layout (a gaming layout, **Auto**, **Letterbox**, **Center** or **Two boxes**). With this update the new layout goes straight into the editor while it shows your clip:

- The editor stays open and nothing blinks. Changes you haven't saved yet are kept.
- It is one step in the editor's undo: **Ctrl+Z** takes the new layout back, and **Ctrl+Y** brings it again. Pick **Layout…** again afterwards and it shows the layout you have now.
- On a gaming clip every section keeps its link to the main video, so cutting, trimming or speeding a piece still moves its webcam and game pieces with it.
- The editor says no, and changes nothing, while it is exporting, while one of its own windows is open (Export, Settings, the project window), while you are dragging something, or if you changed the clip while the layout was being made. The bar says which, in plain words. Nothing is put in later on its own: when it's done, pick the layout again in **Layout…**.
- The video of the old layout stays in the project until you close it, so an undo can still play it. It's tidied up when the project closes.
- If the editor can't take the layout this way (an older editor, for example), it closes and opens again with the new layout, as before. Never while it is exporting, though: then the bar says **The editor is exporting. Try again when it finishes.**, your export goes on, and the layout is not put in until you pick it again.
- **Layout…** works on the clip open in the editor. To change another clip's layout, open it in the editor first.
- The clip keeps its loudness. Some layouts (**Letterbox**, **Center**, **Two boxes**, the gaming layouts, and often **Auto**) show the clip straight from the original video, whose sound is usually quieter than the clip Clips Kitty made. Clips Kitty then puts the editor's **Even Loudness** effect on the clip's pieces, with one setting worked out once for the whole clip, so what you save sounds about as loud as the clip did (in our tests up to about 1 dB louder), every piece the same, also after a cut. Each piece's peaks are held under the top. Right at a cut the editor's save can let a very short peak go a little over it, so when the Save replaces the clip, Clips Kitty measures the sound and, only if a peak is over, holds it just under the top (the picture is not touched, and a Save with nothing over is left as it is). Whole videos, files and language tabs you save to your export folder are not changed. Your own volume changes still apply on top of it. If you don't want it, select a piece and remove the effect under **Audio effects**.

### Animations by hand

Pick a ready-made animation yourself, with no AI: in the editor's **Library**, open the **Animations** tab.

1. **Pick one.** The list starts with **Clips Kitty**, our own: **GG pop** first (a big "GG" that pops in over the game and out again, for a kill, a win or a clutch), then **Rain on the lens** and **Falling rain**. Then **Over the video** (snow, light leaks, flashes), **Text and cards**, and **Other blocks**. **Can't be added** lists the ones that would hide your video or have fixed words; hover one to see why. Type in the search box to look through all of them at once.
2. **See it move.** Picking one plays its preview at the top of the page. The previews are HyperFrames' own; the first time you pick a block its preview is fetched once, then kept. **Pause** stops it.
3. **Fill it in.** Its settings are below the preview: the words, the colours and the other choices it has (for GG pop: **Text**, **Letter colour**, **Outline colour**, **Glow colour**, **Size** and **Place**, so "GG WP" or "NICE" work too). **Reset** puts them back.
4. **Say when.** **Start** is where the playhead is (or click **Use playhead**). **Length** is the animation's own length, never past the end of the video; **Until the end** makes it last to the end.
5. **Add.** The bar shows how far it is and about how long is left. It lands as its own layer on top, at that time, and it is one step in the editor's undo: **Ctrl+Z** takes it away, **Ctrl+Y** brings it back.

To change one later, click its layer on the timeline: the tab shows **Selected layer** with its settings filled in. Change them and click **Update**: it's made again and swapped in on the same lane, as one undo step. **Delete** takes off only that layer. A layer AI Chat wrote from scratch can't have its settings changed here (you can still move, trim or delete it); one AI Chat picked from the list opens here like your own.

It works on gaming clips in every split layout and on talking clips: the animation goes over everything, and changing the layout keeps it. The export shows every animation at its time, as the editor does.

### Animations from AI Chat

With a clip open in the editor, ask **AI Chat** for an animation ("add a lower third that says GG", or "say gg after the kill" for the GG pop). It is made, then it appears in the editor as a new layer on top, as one undo step (**Ctrl+Z** takes it away). **Remove the animations** deletes those layers the same way. With an older editor, the editor closes and opens again by itself instead, and undo doesn't go back past that reopen: delete the layer instead.

- The clip's video gets the animation when you **Save** in the editor. Until then the clip on the Clips page is as it was.
- Asked from the Clips page instead, the clip is made again with the animation, as before. If the clip already has an editor project, that project then says the clip changed since, and an export from it is saved beside the clip, so the new animation is never lost. **Remove the animations** from the Clips page works the same way.
- A clip whose video came from an editor export always gets the animation as a layer in that project, whichever page you ask from.
- If an animation's file was deleted, the project still opens without it, and the bar says so.
- The words inside an animation aren't translated in other language tabs.

### Edits from AI Chat

With a project open on the Editor page, you can ask **AI Chat** for simple edits, and they show in the editor at once:

- **Cut:** "cut the first 3 seconds", "delete from 10 to 15 seconds", "cut everything after 20 seconds", "cut out 5 to 8 and 12 to 14", "keep only 4 to 9". "Cut 10 to 15" takes that stretch out and keeps the rest. The times always mean the video as it is when you ask, also for the second stretch. A cut is made whole or not at all.
- **Speed and sound:** "make it 1.5x faster", "turn the volume down to 50%", "mute it". These change the whole video or a whole piece of it, not a stretch like "the last 5 seconds": for that, split it in the editor first and change that piece there.
- **Titles:** "add a title that says LETS GO at the start". A title never makes the video longer: one that would run past the end is made shorter or moved back. You can change or remove a title by asking too: "make the title red and bigger", "move it to the top", "change the title to GG", "remove the title". With several titles, say the words of the one you mean.
- **Undo:** "undo that" takes back everything the last changing reply did. If you changed something yourself since, it does nothing and tells you to press **Ctrl+Z** in the editor.

The reply lists what really changed in the project ("Cut out 0-3 s. The video is now 18.9 s long."), so when you asked for two things and only one is listed, ask for the other again. Every reply that edited the project ends with how to take it back: **Ctrl+Z**, once or several times. It works right after the reply too, while the message box is empty. Captions and the game, webcam and overlay pieces of a gaming clip stay in step with a cut or a new speed.

- Say exactly what you want, with times. "Make it better" gets a question back, and so does "make it 5 seconds shorter", which doesn't say which part should go. When it isn't clear which part should go and which should stay, nothing is cut and the reply gives you both ways to say it. A small AI model still gets an ask wrong now and then, so look at the result.
- To split the video without cutting anything out, put the playhead there in the editor and press **Ctrl+B**: AI Chat doesn't do that one.
- Zoom, effects, music, the look of the captions and finding quiet parts are done by hand in the editor. The project saves itself; press **Save** to put your changes in the clip in your Library.
- It edits only the video open in the editor, on the language tab that shows. Name another clip by its number and it tells you to open that one first.
- **No cuts or speed changes when something would be left behind.** A title later in the video, an animation, a voice-over or a dub stays where it is when the picture under it is cut, also by hand. If the project has one, AI Chat says so instead of cutting. With only a title in the way, say "remove the title" first. You can still make the cut by hand in the editor. So ask for cuts first, and titles and animations after.
- If you change the project while it is working, it stops and asks you to try again. With the **Save** window open, during an export or while you drag something, it changes nothing and says why: close the window or let it finish, then ask again.
- Settings → **Connect AI apps** can stay off: that switch is only for other AI apps.

### Posting from AI Chat

Ask **AI Chat** to post or schedule clips ("post my best clip to YouTube and TikTok") and a card shows the plan: the clips, the times and where they go. Nothing is posted until you press **Schedule these**.

If several channels of one platform are connected to WoopSocial, the card lists them under **Post to**, each with a box. The ones you asked for are ticked when AI Chat understood which you meant. Otherwise none is, the card asks which channel, and the button waits until you tick one. Change the ticks as you like: the clips go exactly to the ticked channels. A new plan starts with its own ticks, so look at them again after you change something. With one channel connected there is nothing to pick.

If a ticked channel isn't connected any more when you press the button, nothing is posted and the card says why.

A post goes to the channels it was made for, and only those: the ones ticked, or with one channel connected, that one. A channel you connect later never gets a post made before, also when the post waits for room on WoopSocial or is tried again. If a post's channel isn't connected any more, it isn't sent, and its line in Schedule says so. Press **Try again**, pick the channel, and press **Send to this channel**. Posts made by Clips Kitty 3.0 or earlier that don't say which channel they are for work the same way when several channels are connected.

### Attach a video to AI Chat

You can give **AI Chat** a video from your PC and tell it what to do with it.

1. Click the paperclip (**Attach a video**) left of the message box and choose a video, or drag a video from File Explorer onto the AI Chat panel (a dashed box shows where it lands).
2. The video shows above the message box with its length. It stays on your PC: nothing is uploaded. Click **×** on it to take it off.
3. Write what you want done with it, or nothing at all, and press **Enter** or **Ask**. Nothing typed means "Clip this video": Clips Kitty starts the run straight away, with no AI model.

Anything you type goes to the AI model, as a message about a link does. Write a clear instruction, for example "clip this video about the car chases", "make shorts from this video", "open it in the editor", or "clip this video and publish it to my accounts using WoopSocial". A vague message such as "send" may get a question back. Posting always needs your click on the plan card: AI Chat never posts by itself.

- **Clip it:** the video goes into the Queue with your settings in **Make Shorts** (captions, longer clips, Gaming and the rest), as if you had added it there, and the queue starts. One line in the chat shows how far it is and ends with "Made 4 Shorts from a 12-minute video.", or says why the run failed or stopped. It keeps going if you close the panel or change page; the AI Chat button's dot pulses meanwhile.
- **Gaming:** with **Gaming** on in Make Shorts, an attached game stream gets the gaming split with the webcam found by itself, as for a file added there with no layout chosen.
- **Stop:** each run's line has a **Stop** button. It takes the video out of the Queue, or cancels it if it has started; once the run has really ended, the line says "The run stopped." Sending the same video again while its run waits or goes starts nothing new: the line says it is already in the queue.
- **Open it in the editor:** write "open it in the editor" (or "open it in the editor, vertical"). Clips Kitty Editor opens it on the Editor page, as **Edit a file from your PC** does. No clips are made.
- **Other requests** ("clip it with captions off") go the same way. AI Chat can only use the video you attached. If the AI only answered and started nothing, the line says "No run was started for" the video, whatever the AI wrote, and the video stays attached for your next message.
- **Animations on its clips:** once the Shorts are made, click the example under the line ("Add a HyperFrames animation to these clips"), change it if you like, and send it. "These clips" means the Shorts made from the video you attached.
- **Made before:** if Clips Kitty already made Shorts from that file, the line says so, with **Make clips again**.
- One video per message. Dropping several attaches the first. **+** (New chat) or **Ctrl+L** takes the video off and clears the lines; a video already in the Queue keeps going there.
- AI Chat only clips or opens a file you attached: typing a file's path in a message does nothing with it.

### Edit a whole video or a file from your PC

- **A whole video:** on the **Editor** page, under **Edit a whole video**, pick the video and click **Open**.
- **A file from your PC:** on the **Editor** page, under **Edit a file from your PC**, click **Choose a file…**. No AI runs and nothing is added to your Library.
- Both start in **Same as the video**: a tall 9:16 video stays tall, a wide one stays wide, with no bars. A 4K video starts at the same size as the other shapes (1080 pixels on its short side), its shape kept. To make it another shape, pick **16:9** (wide), **9:16** (tall), **1:1** (square) or **4:5** before you open it. Each shape is its own project.

Your projects are listed under **Recent projects** on the Editor page. Click one to open it again, or **✕** to delete it (videos you exported from it stay).

### Your editor changes are never lost without a word

Once you've exported a clip from the editor, anything that makes the clip again from its own settings would start again from the clip as the AI made it. So:

- **Re-render** in the clip's panel on the Clips page asks first. Choose **Open in editor**, **Apply anyway** or **Cancel**.
- **Make clips again** and Storage clean-up keep your editor version.
- If the clip was made again after its editor project was made, opening it in the editor asks whether to **Open the project** as you left it or **Start a new project from the clip**. An export from that older project is saved next to the clip instead of replacing it.

### Not in the editor yet

The old clip editor (Quick edit) had a few tools that Clips Kitty Editor doesn't have yet. They come back in later updates:

- **Remember for this creator** for a gaming or reaction layout. Next, in the gaming update. (Switching a clip's gaming layout is in **Layout…**, above.)
- The note on a **Vertical Live** clip's framing. In the editor's own panel. (**Letterbox** and **Center** are in **Layout…**, above.)
- **Word tools:** muting or cutting a single word by clicking it, censoring swear words, and tightening pauses and filler words. In the editor's own panel. Until then, split the video at the word with the split tool and mute or delete that piece by hand.
- **Swap speakers** for the second speaker's caption colour. In the same panel update. Until then, change a caption's colour in the editor by hand.
- **Plugin suggested edits** (Use, Take it back, Hide). In a later panel update. Plugins' notes and ratings still show on the Clips page.
- **Duck under voice** (music getting quieter while someone talks). In a later panel update. Until then, import your own music file and set its volume by hand.

- **The AI edit chat.** It comes back with typed edits in the editor.
- **The old Publish tab's extras:** a different title and description for each platform, a first comment, each platform's status with refresh and retry, and the **Through** switch for choosing Upload-Post when both WoopSocial and Upload-Post are on. The **Publish** window sends with the clip's own title and description (through WoopSocial when both are on), and **Schedule** shows each post.
- **Other languages burned onto your editor version.** The burned-in subtitles and the dub are made from the clip as the AI made it.

**Sharpen** is already in the editor: add the **Sharpen** effect to the clip and set its amount.

Music and sound, volume and fades, colour looks and effects, titles and text, and images over the video are in the editor already.

### Good to know

- The editor is drawn over the page. When Clips Kitty shows something of its own there (for example the Feedback window), the editor steps aside until you close it.
- Click in the editor to type in it; click anywhere else in Clips Kitty to type there. With the keyboard: **Tab** to the editor and press **Enter** to use it, **Ctrl+F6** to come back.
- **Shortcuts need Ctrl inside Clips Kitty**, so a stray letter never changes your timeline: **Ctrl+F** freeze, **Ctrl+Shift+Q** and **Ctrl+Shift+W** delete left and right of the playhead, **Ctrl+Shift+B** the split tool, **Ctrl+M** mute, **Ctrl+H** the pan tool, **Ctrl+N** snap to edges, **Ctrl+Shift+S** the preview axis. **Delete** deletes a clip and **Shift+Delete** deletes it and closes the gap; Backspace doesn't delete clips. **Space**, the arrow keys, **Home** and **End** and the usual Ctrl shortcuts (**Ctrl+Z** undo, **Ctrl+B** split, **Ctrl+S** save, …) work as always. To change any of them, open the editor's **Settings** (**Ctrl+,**) and go to **Shortcuts**. Clips Kitty keeps your changes.
- If your graphics card can't be used, or the editor can't start, the Editor page says so with **Try again**. Updating the graphics driver usually helps.
- The editor needs Windows.

## Connect AI apps

**Settings**, in the AI section, has a **Connect AI apps** card. It lets AI apps you already use on this PC, like Claude Code, Claude Desktop or Codex, work with Clips Kitty. They run on your own app and your own account: Clips Kitty doesn't install, sign in to or include any of them.

### Two things an AI app can use

- **Clips Kitty**: find videos, make clips and plan posts. Works whenever Clips Kitty is open.
- **Clips Kitty Editor**: edit the project open on the Editor page. Only while **Let AI apps edit the open project** is on.

### Set it up

1. Pick your app's tab: **Claude Code**, **Claude Desktop**, **Codex** or **Other apps**.
2. Press **Copy** and do what the tab says (run the lines in a terminal, or paste them into the app's settings file and restart the app). The lines already hold the right paths for your PC.
3. To let the app edit the open project, turn on **Let AI apps edit the open project**. It's off until you turn it on.

### While the switch is on

- The app can change only the project open on the Editor page. It can't open other projects, export, or reach files outside the project and your clips.
- Every change shows **An AI app changed this project. Ctrl+Z takes it back.** beside the project's name at the top of the editor for a few seconds, and one **Ctrl+Z** takes it back.
- A title an AI app adds goes on a lane above the picture, so you see it.
- On a gaming clip, a cut or a split from the app keeps every section together, as one by hand does.
- Turn the switch off, or close Clips Kitty, and the app can't reach the editor any more.

### Good to know

- ChatGPT and Claude on the web can't reach an app on your PC. Use an AI app that runs on your PC.
- If another Clips Kitty Editor window is already open to AI apps, the card says so: close it, then turn the switch off and on again.
- If the card says the editor could not open itself to AI apps, turn the switch off and on again.
- An app can't start an export, change the project's frame size, or make and open other projects. Export from the editor's **Export** button.
- Clips Kitty doesn't count or record what AI apps do.

## Captions and text in the editor

Coming in step 9

## Music, sound effects and voice in the editor

Coming in step 10

## Voice-over

Coming in step V2

## Choose how many clips a video gives

Each video on the **Dashboard** has **Max clips**. **Auto** makes every clip that passes the
quality bar, as before. Pick a number, for example 3, to get at most that many: the
highest-scoring clips are kept and the others are not made, so the video finishes sooner.

- The queue card shows the limit, for example "Max 3 clips".
- Your choice stays for the next videos until you set it back to **Auto**.
- A watched channel has its own **Max clips**, which starts from your Dashboard choice.
- Longform **Highlights** and **Edited Stream** make one long video, so they have no Max clips.
- AI Chat can set it too when you ask it for a number of clips.

## AI clips in other shapes: square, 4:5 and more

Coming in step 11

## Where Clips Kitty keeps its files

Everything Clips Kitty makes and downloads is in one folder: your clips, source videos, editor
projects, AI models and your library. If C: is running out of space, move it to another drive.

### Move it to another drive

1. Open **Settings**. The card **Where Clips Kitty keeps its files** shows the folder, how big it
   is and how much space its drive has. The Dashboard's **Storage** figure and the **Storage**
   clean-up card in Settings lead there too.
2. Press **Change folder...** and pick a folder, for example on D: or an external drive. If the
   folder you pick has other files in it, Clips Kitty makes a "Clips Kitty" folder inside it.
3. Clips Kitty says how much it will copy and about how long it takes. Press **Move**. The
   queue, scheduled posts and watched channels wait until the move is done.
4. Clips Kitty pauses and shows "Moving your files", with how many files are done and the time
   left, also while it checks the copy. Many small files take longer than their size says. Keep
   the PC on and the drive plugged in.
5. When it is done it says where your files are now and asks whether to remove the old copy.
   **Remove old copy** frees the space on C:. **Keep it for now** leaves it; Settings shows it
   with a **Remove** button (and **Open old copy**) until you remove it.

To go back, press **Use the default folder** in the same card. Files still in the default folder
from before are reused, not copied again.

### Your files are safe while it moves

- Nothing in the old folder is changed or deleted while it copies. Clips Kitty checks every copied
  file and only then switches to the new folder.
- Pressing **Stop**, a full drive or an unplugged drive leaves everything as it was, and Clips
  Kitty says which one it was. **Open Settings** goes to the card, which then shows **Carry on**
  (it picks up where it stopped) and **Remove the partial copy** (it deletes only what it copied
  there; a folder you picked that was already there stays). If the drive ran out of space, free
  up space on it before **Carry on**.
- Removing the old copy deletes only files that were copied and checked. A file that changed after
  the move stays, and Clips Kitty lists it.
- Clips Kitty can't be closed while it moves; press **Stop** first. Clips Kitty Editor's recent
  projects and the app's file pickers follow the files to the new folder.
- A folder linked into Clips Kitty's folder (a junction to your own videos) is never copied or
  emptied: the new folder links to the same place.

### Folders it won't use

Windows' own folders (also Windows.old and the $ folders at the top of a drive), the folder
Clips Kitty is installed in, anything in AppData, Downloads (Windows can clean it up by itself),
OneDrive and other synced folders, network drives, FAT32 drives (they can't hold files over 4 GB)
and drives without enough space. Clips Kitty says which one in a sentence and lets you pick
another. While a move that stopped part way still has its partial copy, finish it with **Carry on**
or remove it first.

### When the drive is missing

If the drive with your files is unplugged when Clips Kitty starts, it shows "Clips Kitty can't find
its files" instead of starting an empty library. Plug the drive in and press **Try again**. If the
drive came back as another letter, Clips Kitty finds it and offers **Use them**. **Find my
files...** lets you point at the folder yourself, also when you renamed it; your clips and editor
projects then open from there. If you kept the old copy, **Use the older copy
from (date)** starts from it; clips made after that date stay on the missing drive, untouched, and
**Change folder...** then **Use the files in this folder** switches back to them once the drive is
plugged in.

### After reinstalling

A folder you picked stays on the PC when Clips Kitty is uninstalled (also the Microsoft Store
version). After installing again, use **I already have a Clips Kitty folder...** on Setup's first
page, or **Change folder...** in Settings and then **Use the files in this folder**. Nothing is
copied. Your AI keys are not in that folder, so you enter them again.

### Good to know

- Exported clips keep going to your export folder (**Export location**, just below).
- Clips Kitty Editor's own downloads (its speech, voice and cut-out models) stay where they are for
  now.
- If `paths.data_dir` is set in settings.yaml, or the `CLIPS_STUDIO_DATA_DIR` setting is used, the
  card shows that folder and can't move it.

## Use an AI app you already run (LM Studio and others)

Clips Kitty runs its AI with Ollama, set up for you; you don't need anything here. This is for
people who already run another AI app on their PC or home network, such as LM Studio, Jan,
llama.cpp's llama-server or KoboldCpp, and want Clips Kitty to use it instead. Clips Kitty doesn't
install, download or start any of these: it only connects to one that is already running.

### Set it up

1. In your AI app, load a model and start its server. In LM Studio that is the Developer tab, then
   **Start Server**.
2. In Clips Kitty, open **Settings**, then **Advanced settings** near the bottom, then **Local
   server (LM Studio and others)**.
3. **Address** starts as `http://127.0.0.1:1234`, LM Studio's own. The line under the field lists
   the usual ports of other apps:

   | App | Address |
   |---|---|
   | LM Studio | `http://127.0.0.1:1234` |
   | Jan | `http://127.0.0.1:1337` |
   | KoboldCpp | `http://127.0.0.1:5001` |
   | llama-server | `http://127.0.0.1:8080` |
   | Ollama (raise its context length first, see below) | `http://127.0.0.1:11434` |

4. If your server asks for a key, tick **This server needs a key**, paste it and press Enter. Most
   don't.
5. Pick a model from the list (**Refresh** asks the server again), then press **Test**.
6. When the test is green, turn on **Use for clip picking and AI Chat**. Until a model is picked the
   switch is greyed out and says "Pick a model first, then press Test."

If you type an address that can't be used, the reason shows right under the field and what you
typed stays there, so you can fix it. While your server isn't answering, the section's title says
"in use, not answering" instead of a green "in use".

From then on clip picking, titles, translation and AI Chat use your server. The Dashboard and the
sidebar show "Local server" with the model's name, and the AI card says your local server is in
use. Choosing any AI in the AI card, or a model on the Models page, stops using it; turning the switch off goes back to the AI you
used before. AI Chat moves with it, also when you had picked a model in AI Chat yourself: that pick
is back once the server is off. You can still pick another model in AI Chat while the server is on.

### What Test checks

- **Your local server is answering:** something answers at the address.
- **Models found:** the server lists your model. If it says Clips Kitty can't use the model names,
  rename the model in your server app with only letters, numbers, dots, dashes and underscores: names
  with spaces, brackets or backslashes don't work. llama-server may use the model file's whole path as
  the name; start it with `--alias` and a short name, such as `--alias my-model`.
- **Clip picking will work:** the model answered in the form Clips Kitty needs to pick clips. If
  it says the model can't pick clips, try a bigger or newer model (instruct models of 7B or more
  usually manage it). If it says the context length is too short, see the next part.
- **AI Chat can use the model:** the model can use tools, which AI Chat needs. If not, clip
  picking still works; for AI Chat pick a model your server app marks for tool use.

The first answer can take a minute while your server loads the model.

### If it says the context length is too short

The context length is how much text the model can read at once. Many apps start at 4096, which is
less than one part of a video. Set it to **8192** for clip picking, or **16384** to use AI Chat too,
then press **Test** again. A longer one uses more graphics memory.

- **LM Studio:** the **Context Length** setting when you load the model.
- **llama-server:** start it with `-c 16384`.
- **KoboldCpp:** **Context Size** in its start window.
- **Ollama:** the **Context length** slider in the Ollama app's settings, or set
  `OLLAMA_CONTEXT_LENGTH` to `16384` before starting it. If you only want Ollama, you don't need a
  local server here: choose it in the AI card, and Clips Kitty sets the length for you.

### Good to know

- Only addresses on this PC or your home network are accepted (127.x, localhost, 10.x,
  172.16 to 172.31.x, 192.168.x, and names ending in .local). An internet address is refused: for
  cloud AI, use the AI card. A VPN address such as Tailscale's 100.x isn't accepted either; use the
  other PC's home-network address.
- The connection is plain http, so the key and your transcripts travel unencrypted on your
  network. Use it on a network you trust.
- If your server stops before the clips have their titles, the job stops and says the server isn't
  answering. After that it isn't needed: the clips are finished without it. Clips Kitty never switches to another AI by itself. Start the server and make clips
  again; a watched channel tries again later by itself.
- Translating and dubbing stop the same way when the server isn't running or refuses the key, and the
  original words are never saved as if they were a translation. Text you already have translated can
  still be exported with the server off.
- If the model keeps answering in a form Clips Kitty can't read, the job stops and says so instead
  of making clips at random.
- Two things keep their own AI, as they do when you use cloud AI: Marketplace pipelines (their
  titles fall back to plain ones) and the clip-update texts, which keep using a Gemma model in
  Ollama if one is installed.
- The key and the Test results belong to one server: enter another address or port and Clips Kitty
  forgets them, so the key never goes to a server it wasn't meant for. Enter the new one's key if it
  has one, and press **Test** again.
- If you change the address and the new server doesn't have the model you picked, the section says
  so. Pick one from the list; Clips Kitty doesn't choose another by itself.
- Settings like the model's context length or graphics card use are set in your server app, not in
  Clips Kitty.
