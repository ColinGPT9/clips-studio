# Publishing to social media platforms

Clips Kitty can send a finished clip to YouTube, TikTok, Instagram, Facebook,
X, Threads, LinkedIn, Pinterest and Bluesky **in one upload**, through a
service called [Upload-Post](https://www.upload-post.com/).

It is off until you turn it on, and it needs an account with one of two
services — **[WoopSocial](https://woopsocial.com/?via=clipskitty)** (the one to
start with) or **Upload-Post**. Both are bring-your-own-key:
Clips Kitty does not resell, proxy or subsidise anything, and holds no shared
key for either. Your account, your connected socials, your allowance.

<sub>Affiliate link - Clips Kitty may earn a commission if you sign up through
it, at no extra cost to you.</sub>

## Which one

**Start with WoopSocial.** Its free plan covers most creators outright: two
connected accounts with API access, and roughly 5 YouTube posts a day.
Upload-Post is there for what WoopSocial does not do.

| | WoopSocial | Upload-Post |
|---|---|---|
| Free plan | **2 accounts**, API included, about 5 YouTube posts a day | 10 uploads a month, no TikTok |
| Paid from | $19/month, 20 accounts | $24/month ($16 annual) |
| Destinations | 8 | 9, including **Bluesky** |
| Thumbnails | not through their API | YouTube, LinkedIn, Facebook video |
| First comment | no | yes |
| Posting queue | scheduling only | yes |
| Retry failed platforms | re-publish instead | yes |
| Clip size | **100 MB** in one upload | per-platform limits |

**Reach for Upload-Post if** you need Bluesky, a custom thumbnail, a first
comment, or a posting queue. Otherwise WoopSocial is the simpler and cheaper
route.

With both switched on, the **Publish** window sends through WoopSocial. The
old clip editor's **Through** switch, which picked Upload-Post per clip, is not
in the Publish window yet.

---

## Contents

- [Three things, kept separate](#three-things-kept-separate)
- [What leaves your computer](#what-leaves-your-computer)
- [Setting it up](#setting-it-up)
- [Publishing one clip](#publishing-one-clip)
- [Publishing a batch](#publishing-a-batch)
- [Titles, descriptions and hashtags](#titles-descriptions-and-hashtags)
- [Per-platform wording](#per-platform-wording)
- [Thumbnails and covers](#thumbnails-and-covers)
- [First comments](#first-comments)
- [Scheduling and the queue](#scheduling-and-the-queue)
- [Watching what happened, and retrying](#watching-what-happened-and-retrying)
- [What each platform supports](#what-each-platform-supports)
- [Cost and limits](#cost-and-limits)
- [Where your API key is kept](#where-your-api-key-is-kept)
- [The assistant](#the-assistant)
- [When something goes wrong](#when-something-goes-wrong)

---

## Three things, kept separate

It is worth being clear about who does what, because three different accounts
are involved and only one of them is ours.

| | What it is | What it holds |
|---|---|---|
| **Clips Kitty** | This app, on your PC | Your videos, clips and settings |
| **Upload-Post** | A third-party service you sign up to | The connections to your social accounts |
| **Your social accounts** | YouTube, TikTok, Instagram… | Your actual posts |

Clips Kitty never sees a social media password. You link those accounts on
Upload-Post's own page, in your own browser.

## What leaves your computer

Everything else in Clips Kitty runs locally — transcription, moment detection,
tracking, captions, rendering. This feature does not, and cannot.

> When you publish this way, **the clip file and its title, description,
> hashtags and settings are sent to Upload-Post**, which delivers them to the
> platforms you picked.

That is the trade. Nothing is sent unless you press Publish, or a watched channel
or folder you set to post by itself has new clips, and the feature makes no
network calls at all while it is switched off.

## Setting it up

**Settings → Publish through WoopSocial → On.** (Or **Upload-Post** further down, if you are using that one.)

1. **Create your account** and connect your social accounts there, at
   [WoopSocial](https://woopsocial.com/?via=clipskitty) or
   [Upload-Post](https://www.upload-post.com/). The button in Settings opens
   the right site in your browser.
2. **Copy your API key** from their dashboard.
3. **Paste it into Clips Kitty** and press *Save and check*.

If you copied the key just before switching back, Clips Kitty notices and
offers it — one click instead of finding the box and pasting. It only ever
reads something that looks like a key, never other clipboard contents, and it
offers rather than applies.

The key is checked against Upload-Post before it is accepted. A key that does
not work is discarded rather than left looking connected.

Then connect your social accounts. With WoopSocial, click each platform under
**Connected accounts**. With Upload-Post, press **Connect your social
accounts**: its own page opens, where you link YouTube, TikTok and the rest, and
stays good for 48 hours. Come back to Clips Kitty and it updates on its own.
There is nothing to press.

### Why it opens a browser instead of a window inside the app

Google blocks OAuth sign-in inside embedded browser windows, and there is no
setting that turns that off. An in-app window would fail on YouTube, which is
usually the account people most want. Your real browser is also where you are
already signed in to these services.

### The profile name

Every upload names an Upload-Post "profile", which is the thing your social
accounts hang off. Clips Kitty fills in `clips-kitty` and you can ignore it.
It only matters if you keep separate sets of accounts, in which case change it
under *Profile name*.

## Publishing one clip

Click **Publish** on a clip: on the Clips page, or at the top of the Editor
page once you have saved the clip there. The **Publish this clip** window
opens.

1. Your connected platforms are picked already. Untick the ones you don't want.
2. The title, description and hashtags come from the clip.
3. Press **Publish**.

One upload happens, and Upload-Post distributes it. You do not upload the clip
once per platform.

Platforms you have not connected are shown dimmed with a `○`. If you pick one
anyway it comes back as *skipped*, not failed.

The clip in your Library is what gets uploaded: after changes in the editor,
press **Save** first.

**Not in the Publish window yet.** The old clip editor's Publish tab is gone,
and with it a few things this guide describes below: per-platform wording,
first comments, the thumbnail tick, **When** for one clip, and **Where it
went** with retry. Until they come back, every platform gets the clip's own
text, and **Schedule** on the Clips page shows how each post is going.

## Publishing a batch

**Clips → Publish all.** It asks before doing anything, and tells you
exactly how many posts that means — twelve clips across four platforms is
forty-eight posts.

Leave **Space them out** on. Posting a dozen clips at the same moment reads as
spam to every platform involved and spends the per-account daily limit at
once. The posts a day and the hours apart are kept around the posts already
scheduled, and a place freed by a deleted post is used again. The spacing uses
Upload-Post's scheduler, so it carries on after you close Clips Kitty.

*Publish all* is not the same button as *Export all* next to it. Export writes
files to a folder and you can delete them. This posts publicly and cannot be
undone.

## Titles, descriptions and hashtags

Used everywhere: each clip is sent with the title, description and hashtags
Clips Kitty generated for it.

Anything in **Settings → Added to every description** is appended to every
post — links to your Twitch, your Discord, whatever should always be there.

Hashtags are typed as one line (`#gaming #twitch #clips`) and sent per
platform.

## Per-platform wording

Under **Per-platform wording**, each selected platform folds open with its own
title, description and first comment. Fill one in and it overrides the common
text for that platform only — an Instagram caption cannot change your YouTube
title.

Leave them blank and every platform uses the common text.

## Thumbnails and covers

Tick **Use the thumbnail chosen for this clip** to send the thumbnail you
picked for it (not in the Publish window yet, see above).

Only **YouTube, LinkedIn and Facebook (video posts)** accept a custom
thumbnail through Upload-Post. The others use a frame from the video. Clips
Kitty says so under each platform rather than letting the option appear to
work and do nothing.

## First comments

Some platforms take a comment posted under the clip — useful for the links
that suppress reach in a caption.

Supported on YouTube, TikTok, Instagram, Facebook, X, Threads, LinkedIn and
Bluesky. **Not on Pinterest.**

## Scheduling and the queue

Three choices under **When**:

- **Publish now.**
- **Schedule** — pick a date and time. Your time zone goes with it, because
  Upload-Post assumes UTC otherwise and your 7pm would move. Up to a year ahead.
- **Add to queue** — the next free slot of the posting queue you set up on
  Upload-Post. They cannot be combined with a specific time.

## Watching what happened, and retrying

After publishing, **Where it went** lists each platform:

```
✓ YouTube     Published        [Open ↗]
✓ TikTok      Published        [Open ↗]
⏳ Instagram   Processing
✗ X           Expired token
○ Pinterest   Not connected
```

It updates on its own until everything settles. Links appear only where
Upload-Post actually returned one.

**Retry the ones that failed** re-runs only the failures, through
Upload-Post's own retry, which reuses the clip it already has. It does not
upload again, so the platforms that worked cannot end up posted twice.

### The posting schedule

**Clips → Schedule** lists every post still planned, through WoopSocial
and Upload-Post, soonest first, with where it goes ("YouTube · mychannel").
It keeps itself in step with the services: when it opens, and every minute
while it is open, it checks what is really there. A post you deleted on
WoopSocial's or Upload-Post's site leaves the list, and its place in your
posts-a-day plan is free for the next clip. A time you changed there shows
here. Checking never changes anything on the services. The app also checks
every 15 minutes in the background. Posts that went out stay in the list with
**Open**, also the ones sent right away and the earlier posts of a clip you
posted again.

A failed post shows its reason. When the reason is one that usually passes (the
service was busy, or the day's posts on that platform were used), Clips Kitty
tries again by itself: up to three times for a busy service, and once, in the
next free slot, for a full day. The line under the post says when. When only
you can fix it (a disconnected account, a missing field), press **Try again**
once it is fixed. Before sending again, Clips Kitty checks with the service, so a
post that went out after all is never posted twice. A retry is the same post:
the same words, title and settings (an unlisted video stays unlisted), to the
same account you chose in Post to. A failure Clips Kitty only learns about long
after the post was due (for example a weeks-old post the first time this version
checks) is not sent again by itself; press **Try again** if you still want it.

### Room on WoopSocial

Every clip posted through WoopSocial is first uploaded to its media library,
and that copy stays there after the post goes out. When the library has no room,
Clips Kitty frees space by itself: it removes the WoopSocial copies of clips that
are already posted, oldest first, only as many as the new clip needs, and carries
on scheduling. Posts still waiting are never touched, nor anything you put on
WoopSocial yourself. The one failed post whose copy can go is one Clips Kitty
already posted again for you and that went out. **Your clips stay in Clips
Kitty**, so you can post any of them again later; it is simply uploaded again.
When a post can't be made after its upload, that upload is used again on the
next try instead of a new one each time. Which clips' copies were freed shows in
Activity and in Settings → WoopSocial.

Settings → WoopSocial shows how many of Clips Kitty's uploads are on WoopSocial,
and has **Free up space**, which removes the copies of every posted clip after
asking. Recently freed lists them. If there is no room for a clip yet, it isn't
dropped: Schedule shows it as "waiting for room" and it goes out by itself as
your scheduled posts are published. After making room yourself, press **Refresh**
or **Try again** in Schedule to send it now.

### Choosing the account

With more than one account of a platform connected (two YouTube channels, say),
the Publish window shows **Post to** under the platforms: pick one, or all of
them. With Upload-Post and more than one profile, Post to picks the profile.
Watched channels have the same choice in their publishing settings. With one
account there is nothing to pick and nothing changes.

## What each platform supports

Not every platform takes every field. Clips Kitty hides controls a platform
does not support rather than letting them silently do nothing.

| Platform | Separate description | Thumbnail | First comment | AI disclosure | Needs |
|---|---|---|---|---|---|
| YouTube | yes | yes | yes | yes | — |
| TikTok | no (caption only) | no | yes | yes | paid Upload-Post plan |
| Instagram | no (caption only) | no (cover) | yes | yes | — |
| Facebook | yes | yes (video posts) | yes | yes | **page ID** |
| X | no | no | yes | yes | — |
| Threads | no | no | yes | no | — |
| LinkedIn | yes | yes | yes | no | — |
| Pinterest | yes | no (cover) | no | yes | **board ID** |
| Bluesky | no | no | yes | no | — |

**Facebook needs a page ID and Pinterest needs a board ID**, and the Publish
window has no place for them yet. Clips Kitty refuses to publish without them,
because Upload-Post only reports that failure after the video has been sent.
Untick Facebook and Pinterest when you send through Upload-Post, or use
WoopSocial for those two.

## Cost and limits

Upload-Post's plans are theirs, and change; check
[their pricing](https://www.upload-post.com/pricing-comparison/) rather than
trusting a number written here.

At the time of writing, the free plan is **10 uploads a month** and does
**not** include TikTok — that needs a paid plan. Clips Kitty charges nothing
for any of this and never pays for your usage.

Each social account also has its own daily limit at Upload-Post's end, which
is a large part of why spacing a batch out matters.

## Where your API key is kept

- Stored through the same encrypted store as your YouTube credentials. On
  Windows that is **DPAPI**, which ties it to your Windows account.
- It lives in `data/credentials/`, not in `settings.yaml`, so it cannot end up
  in a config file pasted into a bug report.
- **No route ever returns it.** The app is told whether a key exists and its
  last four characters, nothing more.
- It is never logged, never sent with a bug report, and never given to the
  local AI model.

Remove it any time with **Remove** next to the key in Settings.

## The assistant

The in-app assistant can tell you whether publishing is set up
(`uploadpost_status`) and report where a clip ended up
(`uploadpost_result`).

It **cannot publish.** Posting to several public platforms at once cannot be
taken back, so the model is never offered that tool — a person presses the
button. This is the same rule the YouTube batch upload follows.

## When something goes wrong

**"Upload-Post did not accept that API key."** The key is wrong or has been
rotated. Copy it again from their dashboard.

**A platform comes back "Not connected".** You picked a platform that is not
linked to your Upload-Post profile. Press *Connect your social accounts*.

**"TikTok uploads are not available on the Free plan."** Exactly what it says;
TikTok needs a paid Upload-Post plan.

**"Your Upload-Post upload allowance for this month is used up."** You have
hit the monthly cap on their plan.

**Nothing happens when a link is clicked.** Clips Kitty only opens
allow-listed addresses in your browser. If Upload-Post changes domain this has
to be updated in `ui/src/main/index.ts`.

**A publish sits on "Processing" for a long time.** Large videos take a while
at their end, and Clips Kitty stops watching after a few minutes. The upload
is not lost — check the platform, or **Schedule** on the Clips page.
