Clips Kitty 3.0 puts a full video editor inside the app. Click Edit on any clip and it opens in Clips Kitty Editor (built on the open-source Concat editor) with its cuts, captions and framing ready to change. Nothing else to download: it works straight after installing.

New in 3.0:
- Animations: ask AI Chat for one ("add a subscribe button", "a lower third that says GG"), or pick one by hand in the editor's Animations tab. Each animation is its own layer you can move, trim or delete, and gaming clips get a GG pop. They work straight after installing too.
- AI Chat: the chat panel (it was called Ask Clips Kitty) stays beside every page. Attach a video with the paperclip, or drag one in, and it clips it for you. The AI Chat button at the top right brings it back, and Ctrl+L starts a new chat.
- Save, not Export: in the editor, a clip's button now says Save, because it saves your changes into that clip. A whole video or your own file still says Export.
- Subtitles and dubbing in other languages are now in the editor, and a built-in voice dubs English, Spanish, French, Hindi, Italian and Portuguese on your PC.
- Intel graphics are used when you run Clips Kitty from the source code with Intel's PyTorch build. Thanks to @ZunulNoor (#330).
- Clips Kitty is now under the Apache-2.0 licence: free to use, change and share, commercial use included.

Fixed, from your GitHub reports:
- Downloads no longer sit at 8% (#219, #285, #331, #333, #338).
- AV1 videos show "Converting video to H.264", and Cancel stops it and the right download (#309, #314, #315, #332).
- A damaged PyTorch install is named, with how to fix it (#223, #244, #263).
- An old NVIDIA driver is reported as "update your driver", not "no GPU" (#311).
- Setup waits for the built-in AI to finish starting instead of saying "not reachable" (#280).
- A model download that stops moving ends with an error instead of waiting at 99% forever (#229).
- When the engine doesn't start, Clips Kitty says so and keeps a log (#272, #341).
- An export Windows refuses to write says why (#255).
- A file that isn't a video can't get into the video list (#266).
- At 150% zoom the sidebar no longer shows two scrollbars (#321).
- Kick VODs download again (#264, #325).
- Running from the source code: transcription works on Python 3.12 again (#299).

Thanks to our contributors:
- @nl-code-max: better German (#339)
- @khavjhav: 173 more Bengali strings (#260)
- @jjchann03: the setup window's buttons fit on short screens (#271)
- @Seyamalam: progress for the pass that looks at a video's frames (#268)
- @thestoicsage: xAI transcription sends the language, so its requests are accepted (#282)
- @AhsAhyan: PyAV kept below 19 for Python 3.12 (#329)

Also updated: yt-dlp, security certificates, urllib3, Pillow and CTranslate2.

Everything that changed: https://github.com/ColinGPT9/clips-studio/blob/main/CHANGELOG.md
