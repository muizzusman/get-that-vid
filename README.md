# YT Grabber

A Windows desktop app for downloading YouTube videos, with [yt-dlp](https://github.com/yt-dlp/yt-dlp) running quietly in the background — no command line involved.

## Features

- Paste a link, hit **Fetch Info** to load title, duration, and every available stream
- Separate dropdowns for **Resolution**, **Frame Rate**, **Aspect Ratio**, **Audio Quality**, and **Audio Format**
- **Audio track downloader** — pull a specific dubbed/alternate audio language on its own
- **Subtitles** — check a box to list available subtitle languages for the pasted link, select the ones you want, and optionally **embed** them directly into the video
- **Clip It** — enter start/end timestamps to download only that section instead of the full video
- Download **queue** — line up multiple jobs and run them one after another with live progress
- **Dark mode** toggle (Settings menu) and a **default download folder** you can set once and reuse
- Packages into a single standalone `.exe` — end users don't need Python installed

## Running it during development

1. Install Python 3.9+ on Windows.
2. Open a terminal in this folder and run:
   ```
   pip install -r requirements.txt
   ```
3. Install **ffmpeg** (required for merging video+audio, embedding subtitles, converting audio formats, and clipping):
   - Download a Windows build from https://www.gyan.dev/ffmpeg/builds/ (the "essentials" zip is enough)
   - Unzip it and add the `bin` folder to your system `PATH`, **or** just drop `ffmpeg.exe` into this same project folder — yt-dlp will find it automatically if it's next to the script/exe.
4. Run the app:
   ```
   python app.py
   ```

## Building the standalone .exe

1. Make sure `ffmpeg.exe` is available (see above).
2. Double-click `build.bat`, or run it from a terminal. It will:
   - Install dependencies (including PyInstaller)
   - Package `app.py` into `dist\YT Grabber.exe`
3. Copy `ffmpeg.exe` into the same folder as `YT Grabber.exe` before distributing, so it works on machines that don't have ffmpeg installed separately.

## Notes on how it works

- **Format selection**: the app builds a yt-dlp format-selector string behind the scenes from your dropdown choices (e.g. resolution + frame rate + audio quality), so nothing needs to be typed manually.
- **Subtitles**: uses yt-dlp's `writesubtitles` / `subtitleslangs`, and adds the `FFmpegEmbedSubtitle` postprocessor when "Embed subtitles" is checked.
- **Clipping**: uses yt-dlp's `download_ranges` + `force_keyframes_at_cuts`, which downloads (and keyframe-aligns) only the requested time range rather than the whole video.
- **Config**: dark mode and your default folder are saved to `config.json` next to the app, so they persist between runs.

## Known limitations / things worth adding later

- Playlist support currently loads the first video's formats for the dropdowns; per-video format variation across a playlist isn't handled yet.
- No pause/resume for in-progress downloads — cancel isn't wired up yet either.
- Audio track detection depends on YouTube exposing a `language` tag on the format (true for most official multi-dub uploads, not all).
