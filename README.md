# Jugaadu

**Any reel's cuts, your own clips.**

![Jugaadu in 15 seconds: paste a reel, pick your clips, strike the match, and get a timeline to edit](docs/media/demo.webp)

Give Jugaadu a reel and a folder of your own videos. It finds the reel's cuts, beat and style, puts
your clips in the same places, and gives you a timeline you can edit in DaVinci Resolve. It runs on
your own Windows PC, through a web page or the command line.

> **Status: work stopped on 2 January 2027.** It works, with the limits listed under
> [What it can't do](#what-it-cant-do). No further features are planned for now.

The command-line tool inside is called `vrec` (video recreator), its first name.

## What it does

1. **Gets the reel** from a link (Instagram, YouTube, X, Vimeo and other sites yt-dlp supports) or a
   video file.
2. **Finds the cuts**, the beat, the sections and the sung or spoken words.
3. **Fits your clips**: scores every moment for blur, shake, darkness and movement, and puts the
   cleanest matching moment in each shot. Every usable clip is used before any is repeated.
4. **Copies the style**, as an estimate: dissolves, flashes, fades, zooms, slow motion and colour.
5. **Makes the files**: a Resolve timeline with beat markers, captions, and a preview video.

Your clips are only read, never changed, and never uploaded.

| | |
|---|---|
| ![Strike a match, watch it cut: the burning match is the progress bar](docs/media/posters/02-strike-a-match.png) | ![It skips the blurry bits: blurry, shaky and dark moments are avoided](docs/media/posters/03-it-skips-the-blurry-bits.png) |
| ![Every clip gets a turn: all usable clips go in before any repeats](docs/media/posters/04-every-clip-gets-a-turn.png) | ![Then it's yours to edit: the result is a DaVinci Resolve timeline](docs/media/posters/06-yours-to-edit.png) |

## Set it up (Windows 11)

You need Python 3.11 or newer, and DaVinci Resolve (the free version is fine).

```powershell
winget install Gyan.FFmpeg
winget install astral-sh.uv
```

Open a new terminal, then:

```powershell
git clone https://github.com/AdityaThakur193/JUGAADU.git
cd JUGAADU\video-recreator
uv sync
```

YouTube links also need Node, Deno or Bun installed.

## Use it

1. Double-click `video-recreator\Start vrec.cmd`. Keep its window open. The page opens at
   <http://127.0.0.1:8765>.
2. Paste a reel link, or press **or choose a video file**.
3. Press **Choose a folder** and pick your clips. If you don't see the window, look on the taskbar.
   With no folder, Jugaadu cuts up the reel itself.
4. Press **Cut my clips**. The burning match is the progress bar.
5. When it says **Ready**, watch the preview or press **Open DaVinci Resolve** and open a project.
6. In Resolve choose **Workspace › Scripts › vrec_import_latest**. The timeline and clips appear.
   If the script isn't listed, restart Resolve once.

| Option on the page | What it does |
|---|---|
| Captions | Adds the words it hears in the reel's sound |
| Preview video | Makes a quick 540p video to watch |
| Keep the reel's black bars | Off means your clips fill the screen |
| Open Resolve when ready | Starts Resolve at the end |
| Caption language | Hindi, English, or found for you |
| Use my login from | For reels that need a login: pick the browser you're logged in with, then close it |
| Only this part | For long videos, for example `00:30-01:10` |

From the command line:

```powershell
uv run vrec run "https://www.instagram.com/reel/..." --clips "D:\my clips" --to resolve,preview
```

Every command, option, file and API call is explained in
[video-recreator/README.md](video-recreator/README.md).

## What it can't do

Jugaadu measures pixels and sound. It doesn't understand what it is looking at.

- **Text on screen** is not read or copied, such as typed titles or a line that stays on the video.
  Captions come from the sound, so they can show lyrics that the reel never shows.
- **Collages and layers** are not copied. It understands one full-screen clip at a time, so a stack of
  photos is treated as one long shot.
- **False cuts** happen. Fast camera movement, slow dissolves and a final fade to black can be taken
  for cuts, which gives very short clips.
- **Similar views** can follow each other, for example several roads filmed from a car. It can't tell
  a great moment from a dull one.
- **Shake effects, motion blur, overlays, light leaks and plugin effects** are not copied. Speed ramps
  are only mentioned as a hint.
- **Instagram** often needs a login. Private, deleted and copy-protected videos won't work.

Expect to swap a few clips and add titles yourself in Resolve.

## How well it was tested

| Checked | Result |
|---|---|
| Hard cuts, on reels not used for tuning | 205 of 206 found, 3 false |
| Dissolves, wipes and other transitions | 68 of 80 found, 8 false |
| A real 29 s Instagram reel with a collage opening | Middle mostly right; title, collage and on-screen text missed; 4 false cuts |
| Import into DaVinci Resolve 21 (free) | Confirmed for timelines, zooms, fades and colour in 2026 |
| Import after the changes of January 2027 | **Not confirmed yet**, including subtitles and black bars |
| The new web page | One full edit checked; not checked on a real phone or with a screen reader |
| Automatic tests | 196 passed; 2 that need the internet or a large model were not run |

The first two rows used edits built from known cuts. Real reels with layers and text do worse, as the
third row shows.

## What's in here

| Path | What |
|---|---|
| `video-recreator/src/vrec/ingest` | Downloads and cleans up the reel |
| `video-recreator/src/vrec/analyze` | Cuts, beat, words, sections, speed |
| `video-recreator/src/vrec/assemble` | Scores your clips and picks moments |
| `video-recreator/src/vrec/style` | Transitions, zooms, colour |
| `video-recreator/src/vrec/export` | Resolve timeline and preview |
| `video-recreator/src/vrec/resolve` | Scripts that run inside Resolve |
| `video-recreator/src/vrec/api` | Local server and the web page (`web/`) |
| `video-recreator/tests` | Automatic tests |
| `video-recreator/skill` | Instructions that let an AI assistant run the tool |
| `docs/media` | Demo video and posters |
| `video-recreator-build-prompt.md` | The original plan |

Downloads and finished edits are kept in `video-recreator/workdir`. That folder is not in git.

All pictures on the web page, in the demo video and on the posters are drawn demo scenes.

## Ideas that were not built

These came out of the last test, in the order they would help:

1. Remove the false cuts from camera movement and final fades.
2. Show lyrics only when the reel shows them.
3. Read on-screen text and add it as editable titles.
4. Rebuild photo collages.
5. Keep similar views apart.

An image-understanding AI model could help with 3 to 5. That was discussed and not pursued.

## Fair use

For studying an edit's structure and rebuilding it with your own footage. Don't re-upload other
people's videos or audio. Reusing original audio can get a video muted or claimed.

## Licence

The code is under the [MIT License](LICENSE). The bundled fonts, Rozha One and Hind, are by Indian Type
Foundry under the SIL Open Font License; their licence texts are in `video-recreator/src/vrec/api/web/fonts`.

Jugaadu is not connected to Blackmagic Design, Instagram or YouTube. DaVinci Resolve is a trademark of
Blackmagic Design.
