# Watched folders

Do you record your own videos with OBS, Streamlabs or anything else that saves
to your PC? Tell Clips Kitty which folder the recordings go to. When a
recording is finished, it is clipped by itself.

## Set it up

1. Open **Watched channels** and scroll to **Watched folders**.
2. Press **Add a folder** and pick the folder your recordings are saved in.
   In OBS it is under Settings, Output, Recording.
3. Set how the clips are made and where they go. These are the same **Clip
   settings** and **Publishing** a watched channel has. A new folder asks you
   before it publishes anything. If you set it to **Automatic**, every new video in
   that folder is clipped and posted without asking you, even a private recording
   or an old video you move into it, and so is every recording you press
   **Clip this** on. Use a folder that holds nothing else.

Each folder has its own **On/Off**. It works with watching channels switched
off, too. Clips Kitty has to be running. With "Keep watching when the window is
closed" ticked, it can stay in the tray. While a folder is on, Clips Kitty keeps
the PC awake (the screen can still turn off). You can change that in
**Settings**, **Advanced settings**.

Under **Creator** you can say whose recordings they are. You can leave it empty.

## What happens to a recording

- Clips Kitty looks into the folder every 15 seconds for MKV, MP4 and MOV files.
- **Waiting for the recording to finish**: the file is still growing, or a
  program still has it open. A paused recording waits too, however long the
  pause is.
- **Finished**: it waits for its turn. Recordings are clipped one at a time, and
  none is started while another one is being recorded in a watched folder. A
  video that is already being clipped when you start to record goes on.
- **Clipping**, then **Clips made**: as with any other video. **No clips** means
  there are none, so there is nothing to publish.
- **Can't be read**: the file could not be used for ten minutes. Usually the
  recording was cut off by a crash, or a program that isn't recording keeps the
  file open. It is left alone, and looked at again if it changes. **Clip this**
  tries it anyway.

What is in the folder when you add it, or when you switch it on again, is listed
under **Already there** and not clipped. Press **Clip this** on the ones you want.
On **Automatic**, their clips are posted without asking you too.
Recordings made while Clips Kitty was closed are clipped the next time it runs.

## Good to know

- **Your recordings are never moved, renamed, changed or deleted.** Clips Kitty
  makes its own copy to work on, so it needs as much free space as the recording
  itself. While it copies, which takes seconds to a few minutes, Windows won't let
  you rename or move that one file. "Delete each watched video's download once its
  clips are published" deletes the copy, never your recording.
- **MKV and MP4 of the same recording** (OBS can save both) are clipped once. A copy
  saved later under another name counts as a new recording.
- **The same stream twice**: if you watch your own channel and also the folder you
  record it into, or have the same file in two watched folders, it is clipped, and
  on Automatic posted, twice. Watch only one of them.
- **A recording saved over an old one** under the same file name is not clipped again.
  Let your recorder give each one its own name, as OBS does unless told otherwise.
- **A file whose name is not proper text**, such as one cut off in the middle of an
  emoji, is left out of the list. Rename it and it is seen.
- **A copy ending in "-vert"**, which Streamlabs makes for vertical video, is
  listed and not clipped by itself. Press **Clip this** if you want it. With
  **Vertical Live** switched on for the folder it is the other way round: the
  vertical copy is clipped, and the wide one is only listed.
- **Only the folder itself** is looked at, not the folders inside it.
- **Not every folder can be watched**: not a whole drive, not the folder Clips
  Kitty keeps its own files in, and not the one your finished clips are exported
  to. A network folder needs a drive letter.
- **A folder that is gone for a while**, such as a drive that is unplugged, is
  picked up again when it is back. Nothing old is clipped because of it.

For programs: [Watched folders in the API](API.md#watched-folders).
