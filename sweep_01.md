# Sweep 01 — From "YT Grabber" (Tkinter) to **Get That Vid** v1.0 (PySide6, public release)

> Status: **planning** · Created 2026-12-06 · Owner: you · Executor: Claude, one task at a time
> How to use: say **"do M1.4"** (or "next task"). Each task lists its files, steps, how we check it's done, and what it depends on. Tick the box on the status board once it passes.

---

## 0. How this document is organised

| Section | What it's for |
|---|---|
| **1. Product brief** | What I think you're building, and the decisions you made in the Q&A |
| **2. Audit findings** | Every problem in the current code, with an ID (F01…) and severity |
| **3. Target architecture** | The shape of the new codebase, so tasks fit together |
| **4. Milestones** | M0–M8. Each has a **Goal**, **Exit criteria** and **Tasks** |
| **5. Status board** | One line per task, used to track progress |
| **6. Open questions** | Things still to decide; each is linked to the task that's blocked by it |
| **7. Risks** | What could derail v1, and how to soften it |

Task format: **`Mx.y` Title** · size **S** (<1h) / **M** (half a day) / **L** (1–2 days) · *Depends on* · *Fixes* (audit IDs)
→ **Files** · **Do** · **Done when** (a check that passes or fails, not "looks good")

---

## 1. Product brief

### 1.1 What I think you want

A **free, open-source Windows app that anyone can install** to download YouTube videos, Shorts, playlists and audio. It should take one paste and one click for normal people, while power users still get full control: codec, fps, audio language, subtitles and clips. It should "just work" on a fresh PC, with no Python, ffmpeg or command line, and keep working when YouTube changes things, because it updates itself.

### 1.2 Decisions made (from the Q&A on 2026-12-06)

| # | Decision | Choice |
|---|---|---|
| D1 | Sites | **YouTube only** (videos, Shorts, playlists, channels). Other URLs are rejected politely |
| D2 | Audience | **Public release** |
| D3 | Playlists / channels | **Expand into separate queue jobs** through a picker with checkboxes |
| D4 | UI toolkit | **PySide6 (Qt 6)**, a full rewrite |
| D5 | ffmpeg + Deno | **Bundled in the installer** |
| D6 | Updates | **Both:** yt-dlp updates itself in the app, **and** the app updates itself from GitHub Releases |
| D7 | Default output | **"Best quality, plays everywhere"** (rules in M1.6) |
| D8 | Main screen | **Simple mode with presets, plus an Advanced panel** |
| D9 | Queue | **Cancel the running download, retry, parallel downloads, pause/resume (survives restarts), saved queue and history** |
| D10 | Extras | **Thumbnail, metadata and chapters**, **clipboard watcher and drag-drop**, **browser cookies** (not SponsorBlock) |
| D11 | Filenames | **Template with presets.** Default `Title [id]`; clips get a time-range suffix |
| D12 | Name | **Get That Vid** |
| D13 | Hosting | **GitHub Releases** (also used as the update source) |
| D14 | Code signing | **Not in v1** (SmartScreen warning is documented; how to add signing later is written down) |
| D15 | Platform | **Windows 10/11, x64**, Python 3.14 (PySide6 6.12 abi3 wheels confirmed for cp314) |
| D16 | Engineering | **Git + GitHub Actions CI**, **pytest unit and integration tests**, **opt-in crash reporting** |
| D17 | License | **GPL-3.0** (so the full GPL ffmpeg with x264/x265 can be bundled) |
| D18 | Migration | **Replace directly.** The Tkinter app is not patched; its logic is ported without its bugs |
| D19 | Feedback | **Windows notifications**, **system tray**, **plain-language error messages**, **free disk space check** |
| D20 | Repo (Q1) | **`muizzusman/get-that-vid`**, **public from day one** (unlimited free Windows CI minutes; auto-updater works immediately) |
| D21 | Above 1080p container (Q2) | **MP4** (AV1/VP9 video, AAC audio). MKV available in Advanced |
| D22 | Crash backend (Q3) | **Sentry free tier**. DSN stored as the CI secret `SENTRY_DSN` and baked in at build time; an empty DSN turns reporting off (dev builds) |
| D23 | Playlist pacing (Q4) | **Random 2–5 s delay between videos** in playlist/channel jobs, on by default and adjustable or switchable off in Settings. Single videos have no delay |
| D24 | Icon (Q5) | **Claude drafts an original SVG**, then a multi-size `.ico`. Replaceable later |
| D25 | Telemetry (Q6) | **None** apart from opt-in crash reports. Adoption is measured by GitHub release download counts |
| D26 | Default folder (Q7) | **`Downloads`** directly (the user's Known Folder, resolved through the Windows shell API, not by assuming `~\Downloads`) |
| D27 | Build types (Q8) | **Installer only**, no portable zip in v1 |

---

## 2. Audit findings (current `app.py`)

Severity: 🔴 broken / data loss · 🟠 wrong behaviour · 🟡 UX or robustness · ⚪ hygiene.
Since we're rewriting (D18), each finding is either **fixed by design** in the new code or turned into a **test that guards against it coming back**. The *→* column says where.

| ID | Sev | Finding | → |
|---|---|---|---|
| F01 | 🔴 | yt-dlp 2026.08 uses **Deno** to solve YouTube's JavaScript challenges, but the **`yt-dlp-ejs`** package (the solver scripts) isn't installed and `remote_components` isn't set. YouTube then gives fewer formats, or fails outright. Deno is on *your* PATH only; a frozen exe on another PC has neither. | M0.3, M1.2, M6.2 |
| F02 | 🔴 | **The video is matched to the URL box, not to the fetch.** If you fetch video A, then edit the URL to video B and click *Add to Queue*, the job downloads B using A's title and A's format IDs. | M1.4, M3.3 |
| F03 | 🔴 | **Clips of the same video overwrite or skip each other.** The `%(title)s.%(ext)s` template has no time range, so the second clip is seen as "already downloaded". | M1.7 |
| F04 | 🔴 | **Different videos with the same title clash** for the same reason (no `[id]` in the filename). | M1.7 |
| F05 | 🟠 | **Duration display crashes** with `ValueError` when duration is a decimal (`:02d` on a float). Over 1 hour it shows `75:00`. | M1.9 |
| F06 | 🟠 | **"Clear Finished" never clears failures.** Failed jobs are labelled `"Error: …"` but the code checks for exactly `"Error"`. Cancelled jobs can never be cleared or restarted. | M2.2, M3.5 |
| F07 | 🟠 | **Playlists:** the full playlist is extracted when you fetch (slow, no `extract_flat`). Dropdowns come from the first video, and the first video's format IDs are applied to every video. | M1.3, M3.4 |
| F08 | 🟠 | **The H.264 default silently caps quality at about 1080p** (YouTube offers no H.264 above that), and picking 4K with H.264 does a very slow full re-encode with no warning. | M1.6 |
| F09 | 🟠 | **No way to cancel a running download.** "Stop" only stops after the current job, and the ffmpeg step can't be interrupted. | M1.8 |
| F10 | 🟠 | **Tk widgets are touched from background threads** through `after()`. This usually works but isn't guaranteed safe; it's a source of occasional freezes. | M3 (Qt signals) |
| F11 | 🟠 | **Audio language labels can collide**: one label is stored per language code, so the last format overwrites the others. Picking a label then maps back to the wrong code. | M1.4 |
| F12 | 🟠 | **The format conversion step keeps only the first video and first audio stream** (`-map 0:v:0 -map 0:a:0?`). Extra audio tracks are dropped, and embedded thumbnails/attachments are lost if it runs after them. | M1.6 |
| F13 | 🟡 | **The Audio Format dropdown is enabled but ignored** for video downloads, which is confusing. | M3.3 |
| F14 | 🟡 | **Weak timestamp checks**: `00:75` is accepted, and an end time past the video's length isn't caught. | M1.9 |
| F15 | 🟡 | **The subtitle list is unusable**: auto captions list 100+ machine-translated languages, with no search or "original language" shortcut. Embedding into an audio-only file fails. | M1.4, M3.3 |
| F16 | 🟡 | **Live streams, premieres, members-only and age-restricted videos** aren't detected, and the errors are raw yt-dlp text. | M1.10, M4.3 |
| F17 | 🟡 | **Settings are saved next to the exe**, which isn't writable under `Program Files`, and save errors are silently ignored. | M1.1 |
| F18 | 🟡 | **No log file or diagnostics.** User bug reports would have nothing to go on. | M3.9, M5.1 |
| F19 | 🟡 | **No disk space check, no notifications, and the queue is lost on restart.** | M2, M3.8, M4.5 |
| F20 | ⚪ | **`requirements.txt` is UTF-16** (pip freeze piped through PowerShell) and mixes build tools with app dependencies. | M0.3 |
| F21 | ⚪ | **One-file PyInstaller build**: slow start, more antivirus false positives, and yt-dlp can't update itself. | M6.1 |
| F22 | ⚪ | **README is out of date** (missing video format presets, video-only mode and Stop). No license, no git, a stray `files.zip` backup, and `__pycache__` committed. | M0.1, M8.1 |

---

## 3. Target architecture

```
get-that-vid/
├─ pyproject.toml            # deps, ruff, pytest, version
├─ src/getthatvid/
│  ├─ __main__.py            # entry: GUI by default; `--worker` runs a download worker
│  ├─ app.py                 # QApplication bootstrap, single-instance lock, crash handler
│  ├─ paths.py               # %LOCALAPPDATA%\GetThatVid\{config,db,logs,runtime}
│  ├─ config.py              # typed settings (dataclass) + atomic JSON save
│  ├─ core/                  # *** no Qt imports in here; unit-testable ***
│  │  ├─ binaries.py         # locate bundled ffmpeg / ffprobe / deno; versions
│  │  ├─ urls.py             # YouTube URL classify + normalize (video/short/playlist/channel)
│  │  ├─ probe.py            # metadata fetch (single + flat playlist), → VideoInfo models
│  │  ├─ models.py           # VideoInfo, FormatOption, AudioTrack, SubTrack, JobSpec, JobState
│  │  ├─ presets.py          # Simple-mode presets → JobSpec
│  │  ├─ selector.py         # JobSpec + VideoInfo → yt-dlp format string (ported+fixed)
│  │  ├─ postprocess.py      # EnsureFormat PP (ported+fixed), PP ordering
│  │  ├─ naming.py           # filename templates, clip suffix, sanitising, collisions
│  │  ├─ errors.py           # yt-dlp exception/text → friendly ErrorInfo(code, msg, fix)
│  │  ├─ worker.py           # child-process entry: runs yt-dlp, emits JSON-lines events
│  │  └─ ytdlp_runtime.py    # updatable yt-dlp + yt-dlp-ejs in runtime dir; import shim
│  ├─ services/
│  │  ├─ store.py            # SQLite: jobs, history, schema migrations
│  │  ├─ scheduler.py        # N parallel workers, pause/resume/cancel/retry (named so it doesn't shadow stdlib queue)
│  │  ├─ updater.py          # app update (GitHub Releases) + yt-dlp update
│  │  ├─ cookies.py          # browser cookie source / cookies.txt
│  │  └─ telemetry.py        # opt-in Sentry init + scrubbing
│  └─ ui/
│     ├─ main_window.py, simple_panel.py, advanced_panel.py
│     ├─ playlist_dialog.py, queue_view.py (model+delegate), history_view.py
│     ├─ settings_dialog.py, first_run.py, about.py, log_view.py
│     ├─ tray.py, notifications.py, clipboard_watch.py, theme.py
│     └─ resources/ (icons, qss)
├─ tests/ (unit/, ui/, integration/, fixtures/ with recorded info.json)
├─ packaging/ (getthatvid.spec, installer.iss, third_party/ licenses, fetch_binaries.py)
└─ .github/workflows/ (ci.yml, release.yml)
```

**Key design choices (and why)**

1. **Each download runs in its own child process** (`GetThatVid.exe --worker <job.json>`), sending progress as JSON lines on stdout.
   - Cancel or pause kills that process and its children (ffmpeg included), so it stops instantly (fixes F09).
   - Parallel downloads are just N processes.
   - A crash in yt-dlp or ffmpeg can't take down the UI.
   - Resume works through yt-dlp's `continuedl` and the `.part` files it leaves.
2. **yt-dlp lives outside the frozen exe.** It goes in `runtime/yt-dlp/<version>/`, which is put first on `sys.path` by `ytdlp_runtime.py`, with the bundled copy as the fallback. The app can then update yt-dlp in seconds without a reinstall (D6).
3. **`core/` has no Qt imports.** Format selection, naming, presets and error mapping are pure functions with fixture tests, which is where the old bugs lived.
4. **SQLite is the source of truth** for the queue and history (D9). The UI is a view of it, so a crash or restart loses nothing.

---

## 4. Milestones

### M0 — Foundation
**Goal:** a clean repo the rest of the plan builds on. **Exit:** `git log` has an initial commit, CI is green on an empty test, `python -m getthatvid` opens a blank window.

- **M0.1 Initialise the repo and clean up** · S · *Fixes F22*
  - Files: `.gitignore`, `LICENSE` (GPL-3.0), move `app.py` to `legacy/app_tk.py` (reference only), delete `files.zip` and `__pycache__/`.
  - Do: `git init`, set `main` as the default branch, make the first commit, then create the **public** repo `muizzusman/get-that-vid` with `gh repo create` and push (D20). Add a `protect-main` ruleset that blocks force-pushes and deletion of `main`. The "CI must pass" rule is added in M0.4, once a CI check exists.
  - Done when: `git status` is clean and the repo is pushed.
- **M0.2 Project skeleton** · S · *Depends M0.1*
  - Files: `pyproject.toml`, the `src/getthatvid/` package, `__main__.py`.
  - Do: src layout, version `0.1.0.dev0` in one place, ruff config (lint and format), pytest config.
  - Done when: `python -m getthatvid` shows an empty "Get That Vid" Qt window, and `ruff check` and `pytest` both pass.
- **M0.3 Dependencies and environment** · S · *Fixes F01 (dev side), F20*
  - Do: rebuild `.venv` on 3.14. Runtime deps: `PySide6-Essentials`, `yt-dlp[default]` (includes `yt-dlp-ejs`), `sentry-sdk`, `platformdirs`. Dev deps: `pytest`, `pytest-qt`, `ruff`, `uv`; PyInstaller goes in a separate `build` extra so CI test runs stay lean. Hashed UTF-8 locks in `requirements/{runtime,dev,build}.txt`, generated by `scripts/lock.ps1` (uv). Delete the old `requirements.txt`; the legacy build script moves to `legacy/build_tk.bat`.
  - Result (2026-12-06): yt-dlp 2026.12.6 + yt-dlp-ejs 0.9.0 + Deno found 2160p (61 formats) on a 4K test video with no JS-challenge warnings.
  - Done when: `python -c "import yt_dlp_ejs, PySide6"` works, and a probe of a known video lists formats above 1080p with no "JS challenge" warning.
- **M0.4 CI** · S · *Depends M0.2*
  - Files: `.github/workflows/ci.yml`.
  - Do: on `windows-latest` with Python 3.14, run ruff and then pytest (unit tests only), with pip caching.
  - Done when: the CI badge is green on a PR, and the `protect-main` ruleset requires the CI check to pass.
  - Result (2026-12-06): "Lint and test" passed on PR #1. `protect-main` now requires that check, so **every change to `main` goes through a branch and a PR** from here on (one branch and PR per task, e.g. `m1.1-paths-settings`).

### M1 — Core engine (no UI)
**Goal:** everything that decides *what* to download and *how* is correct, tested and has no Qt. **Exit:** ≥90% line coverage on `core/` (excluding the worker); every audit finding marked → M1 has a test that would catch it coming back.

- **M1.1 Paths and settings** · S · *Fixes F17*
  - Do: use `platformdirs` for `%LOCALAPPDATA%\GetThatVid`. A typed `Settings` dataclass: download folder (default: the Windows Downloads Known Folder, D26), playlist delay (2–5 s random, on, D23), theme (system/dark/light), filename template, parallel count (2), clipboard watch, tray behaviour, cookies source, telemetry consent, update channel. Save atomically (temp file, then `os.replace`), log errors instead of swallowing them, and move settings forward between versions.
  - Done when: tests show that a corrupt file falls back to defaults with a warning, that unknown keys are kept, and that a save interrupted halfway leaves the old file intact.
  - Result (2026-12-06): `paths.py` + `config.py`, 34 new tests. Layout: `settings.json`, `getthatvid.db`, `logs\`, `runtime\` under `%LOCALAPPDATA%\GetThatVid` (override with `GETTHATVID_HOME`; tests always use a temp folder). An empty `download_folder` means "follow the Windows Downloads folder", so a moved Downloads folder is picked up later too. A corrupt file is kept as `settings.json.corrupt-<timestamp>`.
- **M1.2 Locating binaries** · S · *Fixes F01*
  - Do: find `ffmpeg.exe`, `ffprobe.exe` and `deno.exe` in this order: the bundled `bin/` folder, then a dev override setting, then PATH. Read their versions. Always pass `ffmpeg_location` and `js_runtimes={"deno": {"path": …}}` to yt-dlp.
  - Done when: a unit test with fake folders checks the lookup order, and `getthatvid --diagnose` prints all three versions.
  - Result (2026-12-06): `core/binaries.py`, `diagnose.py`, new `binaries_dir` setting, 29 new tests. **Order changed to: override setting → bundled `bin\` → PATH**, because an override is an explicit choice and should win. ffprobe is taken from ffmpeg's folder when present (yt-dlp looks there). Deno older than 2.3.0 is reported as a problem and not given to yt-dlp (yt-dlp's minimum). `--diagnose` exits 1 when something is missing.
- **M1.3 URL handling and metadata fetch** · M · *Fixes F07, D1, D3*
  - Do: `urls.py` recognises watch, youtu.be, Shorts, live, embed, playlist and channel/@handle URLs. It removes tracking parameters, and for a `watch?v=…&list=…` link asks the UI "this video or the whole playlist?". `probe.py` does a single-video fetch, or a playlist/channel fetch with `extract_flat="in_playlist"` (fast) that pages through results lazily. It returns typed models and runs in a worker thread with a timeout.
  - Done when: a URL table test with about 25 cases passes; a 500-video playlist lists in under 5 seconds (integration test, marked `network`).
  - Result (2026-12-06): `core/urls.py`, `core/probe.py`, and the first part of `core/models.py` (`VideoInfo`, `PlaylistHeader`, `PlaylistEntry`). 33-case URL table plus 13 rejection cases; 77 new tests. Real runs: a 4K video probe returns 2160p formats, and 500 entries of a playlist list in **~3.8 s** (first entry after ~1.6 s).
    - Network tests are skipped unless you run `pytest --network`.
    - Channel tabs (`@handle/videos`) page 30 at a time, so 500 entries take ~8 s; the picker (M3.4) shows entries as they arrive. Possible later speed-up: list the channel's `UULF…` (videos), `UUSH…` (Shorts) or `UULV…` (live) playlist instead, which pages 100 at a time.
    - Mixes (`list=RD…`) and private lists (`WL`, `LL`) are flagged for the UI (`is_mix`, `needs_sign_in`); `list_playlist(limit=…)` caps endless Mixes.
- **M1.4 Models and building the option lists** · M · *Fixes F02, F11, F15*
  - Do: `VideoInfo` keeps its `id` and the URL it came from. A `JobSpec` stores the **video ID** (not the URL box text), so a stale fetch can't happen.
  - Audio tracks are keyed by `(language, format_note/is_original)`, with labels like "English (original)" and "Hindi (dubbed)".
  - Subtitles: manual ones first, then automatic captions in the original language, then a "translated (N)" group that can be searched.
  - YouTube now serves **IAMF immersive-audio** formats (`acodec` like `iamf.001.001.Opus`) that yt-dlp reports as an unknown codec. Exclude them from automatic picks (most players and ffmpeg muxers can't handle them yet) and don't let them create odd audio-quality entries.
  - Result (2026-12-06): `core/options.py` (`build_options` → `VideoOptions`), `core/languages.py` (names for all ~160 caption codes), `core/jobspec.py` (`JobSpec`, own module rather than `models.py`), four recorded fixtures plus `scripts/record_fixture.py`; 59 new tests.
    - yt-dlp 2026.12 already drops IAMF formats after its "unknown codec" warning; `build_options` filters them anyway as a guard. The Big Buck Bunny fixture is kept for its 5.1 audio (AC-3, E-AC-3, AAC 6ch).
    - Audio tracks come from audio-only formats; muxed formats (like `18`, note "360p") join the matching track. A single-language video is one track labelled with the language ("English"); no language info gives "Default".
    - **Resolution means the short side** (`VideoFormat.resolution`, `VideoOptions.resolutions`, `JobSpec.max_resolution`), so a 1080×1920 Short is 1080p like YouTube labels it.
    - Fixed an M1.3 bug: a `/shorts/` link lost its Short flag because the probe fetches the plain watch URL. Now the link's flag is passed through, and vertical videos up to 3 minutes count as Shorts too.
  - Done when: fixture tests using recorded `info.json` files (a multi-audio video, a video with 150 caption languages, a Short, a 4K60 HDR video) produce the expected option lists.
- **M1.5 Building the format selector** · M · *Depends M1.4*
  - Do: port `_build_format_selector`, keeping both earlier fixes: audio attached to every video option, and the audio selector wrapped in brackets when it contains alternatives. Pure function: `(JobSpec, VideoInfo) → str`. Playlist jobs **never use format IDs** (they differ per video); they use field filters only (`height<=`, `fps<=`, `vcodec^=`).
  - `JobSpec.max_resolution` is the **short side** (M1.4): filter `height<=N` for landscape videos but `width<=N` for vertical ones. For playlist jobs, where orientation isn't known up front, use one alternative per orientation via yt-dlp's numeric `aspect_ratio` field, e.g. `bv[height<=N][aspect_ratio>=1]/bv[width<=N][aspect_ratio<1]` (verify against yt-dlp's selector parser in M1.5's tests).
  - Result (2026-12-06): `core/selector.py`: `build_selection(spec) -> Selection(format, format_sort)`, a pure function of the `JobSpec` alone. It never uses format IDs, for single videos or playlists. 217 new tests run yt-dlp's real selection on the four fixtures, including every mode × codec × resolution combination.
    - Resolution, fps, HDR and bitrate limits are `format_sort` preferences (`res:N`, `fps:N`, `hdr:sdr`, `abr:N`). yt-dlp's `res` is already the short side, so vertical videos need no per-orientation alternatives. Audio track, codec and aspect ratio are filters, each with looser fallbacks, so a playlist entry without that choice still downloads.
    - Plays everywhere: the `+vcodec:avc` tiebreak makes 1080p and below H.264 and higher resolutions VP9. AAC audio is preferred whenever the output is MP4.
    - YouTube lists HLS copies (e.g. 312, 628) with higher bitrates than the direct HTTPS formats, and yt-dlp picked those by default. `proto` in the sort now prefers HTTPS: one file that resumes cleanly (D9).
  - Done when: a table-driven test covers each combination of mode (audio-only, video-only, both) × language × resolution × codec; the playlist case contains no `format_id`; and the result parses with yt-dlp's own `build_format_selector` against the fixtures and picks the expected IDs.
- **M1.6 "Plays everywhere" output rules and the conversion step** · M · *Fixes F08, F12, D7*
  - Rules (shown to the user as one line, e.g. "1080p · H.264 · MP4 · no re-encode"):
    - **1080p or below:** prefer native H.264 + AAC, then MP4. No re-encode.
    - **Above 1080p:** keep the native codec (AV1 or VP9) in **MP4**, and convert Opus audio to AAC (cheap). Never re-encode the video unless the user explicitly picks a codec in Advanced.
    - **Explicit codec in Advanced:** re-encode only if needed, using a hardware encoder when available (`h264_nvenc`, `h264_qsv` or `h264_amf`; all three are in your ffmpeg build), otherwise a software encoder. Before starting, show an estimate ("re-encode required, slow").
  - Port `EnsureVideoFormatPP` with `-map 0` (all streams), keeping attachments and chapters, checking codec by prefix, and swapping in a temp file at the end.
  - Result (2026-12-06): `core/output.py` holds the rules as pure functions: target container, `plan_conversion(streams, ...)` giving the ffmpeg arguments, the encoder table with `pick_encoder`, and `describe()` for the one-line summary, e.g. "2160p · VP9 · MP4 · no re-encode". `core/postprocess.py` has `EnsureOutputPP`, the hardware-encoder probe and `ytdlp_output_options`. `selector.choose_formats` predicts yt-dlp's pick for the summary. 48 new tests, 25 of them run real ffmpeg on generated 1-second clips; CI now installs ffmpeg (choco) so they run there too.
    - The PP reads the real streams with ffprobe and converts per stream (`-c:N`). It uses `-map 0`, so all audio tracks (with their language tags), subtitles (converted to mov_text/webvtt), chapters, metadata and cover art are kept. Streams the container can't hold (bitmap subtitles or fonts in MP4) are dropped, not failed on.
    - Hardware encoders are tried in order NVENC → QSV → AMF → software. Each is test-encoded once on a blank clip, because ffmpeg lists `h264_nvenc` even on PCs without an NVIDIA GPU. On this PC NVENC (H.264/HEVC/AV1) and QSV (H.264/HEVC/VP9) work and AMF doesn't.
    - Bugs found by the integration tests: generic encoder options like `-global_quality` also reached the Opus encoder and broke it, so options are now scoped to the video stream (`-cq:0`). libopus rejects 44.1 kHz, so AAC to Opus now resamples to 48 kHz.
    - WebM output merges into MKV first: yt-dlp's merger fails on a stream WebM can't hold, and the PP then converts. H.264/HEVC with WebM is reported by `JobSpec.problems`.
    - Follow-up: re-encoding an HDR source to H.264 gives 8-bit 4:2:0 without tone mapping, so colours look washed out. Either warn in M3's Advanced panel or add a `zscale`/`tonemap` filter.
  - Done when: integration tests on short real files confirm codec and container with `ffprobe` for each rule, and a file with two audio tracks keeps both.
- **M1.7 Filenames** · S · *Fixes F03, F04, D11*
  - Do: presets are `Title [id]` (default), `Title`, `Channel - Title [id]`, `Date - Title`, `Playlist/NN - Title`, or a custom template with a live preview. Clips add ` [01m23s-02m10s]`. Names are made Windows-safe (reserved names like CON/PRN, trailing dots, path length; opt in to long paths). A collision policy decides whether to skip, overwrite, or add ` (2)`.
  - Result (2026-12-06): `core/filenames.py`. `build_name(spec, folder, template=, info=)` returns an `OutputName` holding the exact path plus `ytdlp_options()` (a literal `outtmpl` with `%` escaped, and `paths`). Also `resolve_collision(name, policy, taken)`, `preview()` for the settings dialog and `validate_template()`. 41 new tests.
    - yt-dlp renders the template with `sanitize=True`, which turns forbidden characters into look-alikes (`A/B: C?` becomes `A⧸B： C？`). The app then fixes reserved names (`CON` becomes `_CON`), trailing dots and spaces, and junk left by empty fields (`" - Title"`, `"[]"`).
    - Length: each path part stays at most 255 characters and the whole path at most 260 (32k when Windows long paths are on, read from the registry), with 24 characters kept free for `.part`/`.temp`/` (2)`. To fit, the longest text field (title, playlist, channel) is shortened with `…`, so the ID and clip suffix survive. A folder too deep for any name gives a clear error.
    - `taken` holds paths reserved by queued or running jobs, so parallel downloads can't pick the same name (M1.8/M2 must pass it). The Original audio format checks .m4a/.opus/.webm/.ogg/.mp3, since the extension isn't known in advance.
    - A playlist template on a single video falls back to `Title [id]`. A job's own `filename` template beats the settings one.
  - Done when: tests show two clips of one video produce two files, two videos with the same title produce two files, and a 300-character title is truncated safely.
- **M1.8 The download worker process** · L · *Fixes F09*
  - Do: the `--worker` entry reads a job spec, runs yt-dlp with progress hooks and postprocessor hooks, and emits JSON-lines events: `progress{phase, pct, speed, eta, bytes}`, `log`, `done{files}`, `error{ErrorInfo}`. Phases are probing, downloading video, downloading audio, merging, converting, embedding, done. Handles exit cleanly when terminated.
  - Result (2026-12-06): `core/worker.py` (`--worker <job.json>`, `WorkerJob`, `EventWriter`, the hook-to-phase mapping, `run_job`) and `core/worker_client.py` (`WorkerProcess`, `JobObject`). 17 new tests. The network test runs a real worker on "Me at the zoo" (19 s, the shortest stable video) and gets probing → downloading_video → downloading_audio → merging → converting → done in about 6 s.
    - Kill-and-resume is tested offline, so it also runs in CI. A local HTTP server with Range support and throttling serves generated media, and the job carries a pre-probed `info`. The test kills at 300 KB, finds the `.part`, and checks that the rerun's first progress event counts from the part size, that it sent a `Range: bytes=N-` request, and that the final file matches byte for byte.
    - Each worker sits in a Windows Job Object with KILL_ON_JOB_CLOSE. `kill()` ends ffmpeg too (tested with a parent-and-child tree), and if the app crashes Windows kills its workers. The worker also exits when its stdin closes or receives "cancel" (exit code 3, `cancelled` event).
    - Exit codes: 0 done, 1 error, 2 unreadable job, 3 cancelled. Only the event writer uses the real stdout; `sys.stdout` points at stderr, and the client drains stderr on a thread so the pipe can never block.
    - yt-dlp quirk: constructing a PP with the YoutubeDL and then `add_post_processor` registers the hooks twice, so the worker clears them before adding.
    - Clip ranges are passed as `download_ranges`. Subtitles and thumbnails stay with M4.1/M4.2, and the `embedding` phase is already mapped. Error events carry `code: "UNKNOWN"` until M1.10 maps them.
  - Done when: a test runs a real worker on a 10-second video and gets ordered events; killing it during download leaves a `.part` file that a rerun resumes from (bytes don't start again from 0).
- **M1.9 Times and display helpers** · S · *Fixes F05, F14*
  - Do: parse `SS`, `MM:SS` and `HH:MM:SS` with fractions, check ranges, and limit to the video's duration. Display `h:mm:ss`, sizes, speed and ETA.
  - Result (2026-12-06): `core/times.py` provides `parse_time`, `parse_clip(start, end, duration)`, `format_time` (exact, for clip boxes), `format_duration`, `format_size`, `format_speed`, `format_eta`, `format_views` and `format_date`. 68 new tests. `hypothesis` was added to the dev extra and the dev lock regenerated; the runtime lock is unchanged.
    - Property tests: `parse_time(format_time(x)) == round(x, 3)` for any float from 0 to 100 h, exactly for whole seconds; and no display helper crashes on any float (NaN and inf included) or None.
    - F14: `00:75` and `1:60:00` are rejected with a plain sentence. A clip end past the video is refused, except within 0.5 s of YouTube's rounded duration, where it is pulled back to the end. An empty start means 0 and an empty end means the end of the video.
    - F05: `4500` shows as `1:15:00` (it used to be `75:00`), and `212.48` as `3:32` (it used to crash).
    - Sizes are 1024-based with KB/MB/GB, like Explorer.
  - Done when: a property test (hypothesis) shows parse(format(x)) == x, and float durations don't crash.
- **M1.10 Plain-language errors** · M · *Fixes F16, D19*
  - Do: map yt-dlp exceptions and messages to error codes: `PRIVATE`, `AGE_RESTRICTED` (suggest cookies), `MEMBERS_ONLY`, `GEO_BLOCKED`, `SIGN_IN_BOT_CHECK` (suggest cookies or updating yt-dlp), `RATE_LIMITED`, `LIVE_NOT_STARTED`, `UNAVAILABLE`, `FFMPEG_FAILED`, `DISK_FULL`, `NETWORK`, `UNKNOWN`. Each has a title, a plain explanation and an action button.
  - Result (2026-12-06): `core/errors.py`. `classify(exc_or_message)` returns an `ErrorInfo` with code, title, explanation, action, retryable, the cleaned message and the original detail. The worker's `error` events now carry it. `tests/fixtures/errors.json` holds 35 real messages: private, age-restricted and unavailable were captured live today with yt-dlp 2026.12.6; the rest are YouTube's reason texts as yt-dlp passes them through, plus ffmpeg and OS errors. 61 new tests.
    - Three codes beyond the plan's list: `PERMISSION_DENIED` (file open in a player, or a protected folder; very common on Windows), `DRM` and `FORMAT_UNAVAILABLE`.
    - The exception type wins over the wording: `OSError` ENOSPC is DISK_FULL, `PermissionError` is PERMISSION_DENIED and `GeoRestrictedError` is GEO_BLOCKED, and `DownloadError` is unwrapped to its cause. Disk and permission rules are checked first, since those words can appear inside any other message.
    - Only `NETWORK` (including HTTP 403, an expired stream URL that a retry re-probes) and `RATE_LIMITED` are `retryable`, for M2.2's automatic backoff. Cookie problems (private, age, members, bot check) all offer the Use cookies action, ready for M4.3.
    - `clean()` strips yt-dlp's `ERROR: [youtube] <id>:` prefix and its command-line advice (`Use --cookies…`, `See https://…`). A test checks that no title or explanation contains jargon (`yt-dlp`, `--`, `errno`, `http`…).
    - `ErrorInfo.from_dict` maps unknown codes to UNKNOWN, so a newer or older worker can't crash the UI.
  - Done when: a fixture test using real error strings collected from yt-dlp maps each one to the expected code.

### M2 — Persistence and the queue engine
**Goal:** the queue survives anything. **Exit:** you can kill the app mid-download, reopen it, press Resume, and get the correct finished file.

- **M2.1 SQLite store** · M
  - Do: tables `jobs` (spec JSON, state, progress, output paths, error, timestamps, position) and `history`. Uses WAL mode, a schema version number and a migration runner. All writes go through a single writer thread.
  - Result (2026-12-06): `services/store.py` (where the layout in §3 puts it) holds `Store`, `JobState`, `JobRecord`, `HistoryEntry`, `migrate()` and `MIGRATIONS`. 22 new tests. Timings: 1,000 jobs in one `add_jobs` take **0.016 s**; 1,000 separate `add_job` calls take 0.14 s; reading 2,000 jobs takes 0.05 s.
    - WAL with `synchronous=NORMAL`, which is safe against an app crash or kill. One writer thread: each write is a function run in its own `BEGIN IMMEDIATE` transaction, the caller gets a `Future`, and exceptions reach the caller after a rollback. Reads use one connection per thread. A test runs 8 writer threads and 4 reader threads together.
    - `report_progress()` is fire-and-forget and coalesced: 500 updates while the writer is busy become a single write of the newest values. Progress for a job deleted in the meantime is ignored.
    - Schema version lives in `PRAGMA user_version`, and `MIGRATIONS[n]` upgrades n to n+1, each step in its own transaction. A failed step leaves the last good version, and a database from a newer app is refused without being modified. A file that isn't a database is kept as `getthatvid.db.corrupt-<timestamp>` and a fresh one is created. Note: migrations must not use `executescript()`, which commits the open transaction.
    - The `jobs` table includes the speed/eta/attempts/playlist_id columns M2.2 needs. `position` is a float, so moving a job is one row update (the midpoint). `reorder()` renumbers for multi-row drags, and `reset_interrupted()` turns "running" into "paused" at startup. History already has add, search (title/channel/ID), paging and delete; M2.3 adds the file actions.
  - Done when: migration tests pass, and 1,000 jobs insert in under 1 second.
- **M2.2 Scheduler** · L · *Fixes F06, D9*
  - Do: job states are queued, running, paused, done, failed and cancelled, with defined transitions. N worker slots (from settings), and you can drag to reorder priority. Cancel kills the worker and optionally deletes partial files. Pause kills the worker and keeps `.part` files. Resume, and retry with backoff for network errors. On startup, jobs left "running" are reset to paused. Between videos from the same playlist or channel, wait a random time within the configured delay range (D23). Single-video jobs are never delayed.
  - Done when: unit tests of the state machine cover every transition (with a fake worker); an integration test runs 3 parallel jobs, pauses and resumes one, and cancels one.
  - Result (2026-12-06): `services/scheduler.py` holds `Scheduler`, the `TRANSITIONS` table, `InvalidTransition`, `backoff_delay()` and `partial_files()`. 30 new test functions, 63 test cases once parametrised. The local media server moved from `test_worker.py` to `tests/localyt.py` and `conftest.py`, so both test files share it.
    - Transitions: queued → running/paused/cancelled, plus done (collision policy "skip") and failed (no usable name, or the worker can't start). running → done/failed/paused/cancelled, or queued for an automatic retry. paused → queued/cancelled. failed → queued/cancelled. cancelled → queued (F06). done is final; re-downloading makes a new job (M2.3). A test checks that the scenario list matches the table edge for edge, and another tries pause/resume/retry/cancel from every state.
    - A job keeps its output name across pause, resume and network retries, so `.part` files continue. Retry after cancel picks the name again. New names are checked with `resolve_collision(..., taken=)` against every unfinished job (the follow-up from M1.7): the same video queued twice gets " (2)".
    - Automatic retry covers only `retryable` errors (network, rate limit): up to 3 times, after 5/10/20 s (network) or 60/120/240 s (rate limit), capped, ±20% jitter. A manual retry resets the count. A worker that dies without an error event fails as UNKNOWN, with its stderr tail in `detail`.
    - If the worker sends "done" just before a pause or cancel, done wins. Cancel overrides a pause that hasn't finished yet. `delete_files=True` removes only yt-dlp/postprocessor leftovers (`.fNNN.ext`, `.part`, fragments, `.ytdl`, `.temp.*`, `.__conv__.*`, thumbnails and subtitles waiting to be embedded), never a finished file. Deletion retries for 2 s while Windows still holds the killed worker's handles.
    - D23: jobs from the same playlist start at least a random min..max delay apart. Single videos never wait, and a waiting playlist job doesn't block the jobs behind it. `parallel_downloads` is read again on every scheduling pass, so changing it takes effect at once. Other features: `pause_all()`/`resume_all()`, `remove()` (cancels running jobs first), `shutdown()` (saves running jobs as paused) and `wait_idle()`.
    - Qt-free. The UI subscribes with `listener(job_id, kind, data)` (state/progress/log) and turns calls into signals (M3.5). Channels count as playlists for the delay, because a channel's uploads arrive as a playlist (`JobSpec.playlist_id`).
    - Integration tests use real worker processes. One runs 3 in parallel, pauses and resumes one (it continues from its `.part`), cancels one (partials deleted) and finishes one, checking the files byte for byte. The other is the M2 exit check: the app dies mid-download, a new scheduler resets the job to paused, Resume continues from the `.part` (the server sees a Range request starting at the kept size), and the file comes out complete.
- **M2.3 History** · S
  - Do: finished jobs move to history (title, channel, ID, files, size, date). Supports opening the file, showing it in the folder, re-downloading, deleting the history entry, and an optional "delete file too".
  - Done when: tests pass.
  - Result (2026-12-06): `services/history.py` (`History`, `HistoryError`, `send_to_recycle_bin`, `reveal_in_explorer`), plus `Store.complete_job()` and `Store.get_history()`. 18 new tests in `test_history.py`, and history checks added to the scheduler and worker tests.
    - When a job finishes, the scheduler calls `complete_job()`, which sets the job to done and adds the history entry in **one transaction**, so a crash can't leave one without the other. The entry stores title, channel, video ID, files, total size, date, and the full JobSpec. The worker's `done` event now carries `channel` (falling back to `uploader`). History stays when the queue is cleared. Jobs skipped by the collision policy aren't added, because nothing was downloaded.
    - Open uses the default app. If the file was moved or deleted, it says so in plain words. Show in folder selects the file through the shell API (`SHOpenFolderAndSelectItems`, because `explorer /select,` breaks on names with commas), or opens the folder if only the file is gone.
    - Re-download returns the entry's JobSpec, with the same options, for `Scheduler.add()`. The collision policy decides what happens to the existing file: by default it gets " (2)".
    - "Delete file too" sends files to the **Recycle Bin**, never a permanent delete. On a drive without a Recycle Bin, Windows asks first (`FOF_WANTNUKEWARNING`). If a file can't be recycled (for example, it's open in a player), its entry is kept and the reason returned, so nothing is lost track of.
    - Shell calls are injectable, so tests open no windows. The real Recycle Bin test runs only in CI (`CI` set), so local runs don't fill the developer's Recycle Bin.

### M3 — PySide6 interface
**Goal:** a polished app that's pleasant to use. **Exit:** every flow in the manual test script (M5.4) passes in both light and dark themes at 100% and 150% display scaling.

- **M3.1 Main window and theme** · M
  - Do: layout is a header with the URL bar, a preview card, Simple/Advanced options, a tabbed Queue/History area and a status bar. Theme follows the system with a dark/light override (Qt 6 Fusion style plus QSS tokens). High-DPI scaling, keyboard shortcuts (Ctrl+V adds a link, Del removes, Space pauses) and a single-instance lock (a second launch passes its URL to the first).
  - Result (2026-12-07): `ui/main_window.py`, `ui/theme.py` and `instance.py`, with `app.py` wiring them together. 26 new tests in `test_ui_main_window.py`.
    - Layout: header (name, URL bar, Paste, Get video), a line for link errors, a splitter with the preview card beside the Simple/Advanced card, the Queue/History tabs, and a status bar ("2 downloading · 3 queued" / "Idle"). Each area shows an empty state until M3.2/M3.3/M3.5/M3.6 put their widgets in with `set_preview_widget`, `set_options_widgets`, `set_queue_widget` and `set_history_widget`. The window only parses links (`url_submitted(YouTubeUrl)`, or the plain-language `UrlError` under the bar) and emits signals; controllers do the work.
    - Theme: one set of 13 colour tokens per theme drives the QPalette and a single QSS file. System follows Windows live (`colorSchemeChanged`); Light/Dark also call `setColorScheme`, so the Windows 11 title bar matches. Tests check WCAG AA contrast (4.5:1 for text, 3:1 for the accent on surfaces) in both themes. Widgets choose looks with properties (`role="primary"`, `muted`, `invalid`), never hard-coded colours.
    - Shortcuts: Ctrl+V outside a text box adds the copied link, Ctrl+L jumps to the URL bar. **Del and Space work only while the Queue/History area has focus**, so Space still presses a focused button and both keys still edit text in the URL bar.
    - High DPI: Qt 6 scales by itself; `PassThrough` rounding keeps 125%/150% exact. The minimum size is 760×480, so the window fits a 1366×768 laptop at 150%. Checked by eye at 100% and 150% in light and dark.
    - Single instance: a named Windows mutex (`Local\GetThatVid-<hash of the app folder>`) is the lock, because two QLocalServers can listen on the same pipe name on Windows. The pipe only carries the URL. A second `getthatvid <url>` hands the URL over and exits, and the first copy comes to the front (`AllowSetForegroundWindow`) and opens it. Windows frees the mutex if the app crashes. A pipe write completes only when the reader reads it, so the sender waits until nothing is left to write rather than trusting `waitForBytesWritten`.
    - Not done here: window size/splitter position aren't remembered yet (M3.7 settings).
- **M3.2 Preview card** · S
  - Do: thumbnail, title, channel, duration, view and date info, and badges (Short, Live, 4K, HDR, multi-audio, CC).
  - Result (2026-12-07): `core/preview.py` (no Qt), `ui/preview_card.py`, `ui/fetch.py` and `ui/controller.py`. 30 new tests in `test_preview.py` and `test_ui_preview.py`.
    - Badges come from the yt-dlp info alone: LIVE / Upcoming / Was live, Short, 4K or 8K (largest video height), HDR, "N audio tracks", CC (uploaded subtitles only; auto-captions don't count) and 18+. Each has a tooltip in plain words.
    - The card shows a 16:9 thumbnail with the duration on it, the title (cut to 3 lines, full text in a tooltip), channel and "views · date". States: empty, loading, video, notice (playlist/channel links until M3.4) and error (the M1.10 plain-language text).
    - Thumbnails load with QNetworkAccessManager: the best few candidates are tried in turn (YouTube's 120 px grey placeholder counts as missing), the last 32 are cached, and a thumbnail that arrives after the user moved on to another link is dropped.
    - `VideoFetcher` runs the yt-dlp probe on a worker thread so the window never freezes; only the newest request is answered.
    - Checked by eye with real videos in light and dark.
- **M3.3 Simple and Advanced options** · L · *Fixes F02, F13, F15*
  - Simple presets: **Best (plays everywhere)**, **1080p**, **720p**, **480p**, **Audio · MP3**, **Audio · M4A (original quality)**, then **Download**.
  - Advanced: resolution, fps, codec (Auto / H.264 / HEVC / VP9 / AV1), container, audio quality, audio language, subtitles (search box, embed or separate file, format), clip range with a seek preview of the thumbnail, thumbnail/metadata/chapter checkboxes, and a filename override.
  - Controls that don't apply are hidden, not just greyed out. A one-line summary shows exactly what will happen.
  - Options are tied to the fetched video; editing the URL clears them.
  - Result (2026-12-07): `core/choices.py` (no Qt) and `ui/options_panel.py`, wired up in `ui/controller.py` and `app.py`. 50 new tests in `test_choices.py` and `test_ui_options.py`.
    - Simple: the six presets, minus any that would repeat "Best" for this video (a 1080p Short offers Best, 720p, 480p and the two audio presets).
    - Advanced: every control in the plan. What doesn't apply is hidden: the audio-format box appears only for audio-only downloads (F13), and fps, audio language, HDR and chapters appear only when the video has a choice. Codecs the video lacks say "(converted, slow)". Advanced starts from the Simple preset and follows it until the user edits it.
    - Subtitles (F15): manual and own-language captions are listed; the machine translations (155 on Big Buck Bunny) appear only when searching. Embed or separate file; separate files pick SRT or VTT. Audio-only jobs always save them as files. The new `JobSpec.subtitle_format` is stored now; M4.2 makes the worker honour it.
    - Clip: From/To accept 1:23, 1:02:03 or seconds, with plain-language errors. The seek preview shows YouTube's storyboard frame at the time being typed (the thumbnail when there's no storyboard).
    - The plan line under both modes says exactly what will happen, e.g. "1080p · H.264 · MP4 · no re-encode · about 163 MB", plus lines for the clip, a non-default audio track, subtitles and a custom name. Anything that won't work (bad clip, bad file name, H.264 in WebM) is listed in red and disables Download.
    - F02: specs are built from the fetched video's ID, and editing the link to a different video clears the options. Download hands the spec to the scheduler (`app.py` now starts M2.2's scheduler and shuts it down on exit); the queue view is M3.5.
    - Found and fixed: the format sort ranked frame rate above SDR, so on some videos 480p came out as HDR10 VP9 at 60 fps. SDR now wins (D7); a selector test covers it.
    - Checked by eye in light and dark with fixtures and real videos, and end to end in the real app: Download on "Me at the zoo" saved the MP4 (plan said about 725 KB; the file is 744 KB).
- **M3.4 Playlist and channel picker** · M · *Fixes F07, D3*
  - Do: a dialog with checkboxes, select all/none, filters (Shorts, longer than N minutes, title contains), shared download options, and a "put in a subfolder named after the playlist" option. Each selected video becomes its own job.
  - Result (2026-12-07): `core/picker.py` (no Qt), `ui/playlist_picker.py` and `PlaylistFetcher` in `ui/fetch.py`, wired up in `ui/controller.py` and `app.py`. 33 new tests in `test_picker.py` and `test_ui_picker.py`.
    - A playlist or channel link opens the picker straight away. It fills in while the flat listing arrives (batches of 25 or every 0.25 s, "Loading… 120 found so far"), and closing it stops the listing. Channel links list the Videos tab; listings stop at 5000 entries, and YouTube Mixes (endless) at 100.
    - Every downloadable video starts ticked. Private, deleted, members-only and not-yet-started videos are listed greyed out with the reason, and never queued.
    - Filters hide rows, and hidden rows aren't downloaded: longer than N minutes (unknown lengths don't pass), title contains, and Hide Shorts. Flat playlist listings don't say which entries are Shorts (only channel Shorts tabs do), so Hide Shorts appears only when the listing marks some. Select all/none act on the rows shown. The count line gives the total length and how many rows the filters hide.
    - Shared options are the Simple presets (`choices.preset_choices`, now shared with M3.3). They name no format, track or subtitle IDs, so each video picks its own formats at download time (F07). Each picked video becomes its own job with the playlist ID, title and index (D3, and the D23 delay applies).
    - "Put them in a folder named …" (on by default) puts `%(playlist_title)s/` in front of the user's usual file-name template.
    - Also fixed: combo-box arrows and spin-box buttons rendered as odd brackets (M3.1's stylesheet); combos now draw a themed chevron SVG and the minutes box has no spin buttons. Tree and list checkboxes use the themed indicator.
    - Checked by eye in light and dark on a real 14-video playlist and a 96-entry channel Shorts tab, and end to end in the real app: one Short picked from the Shorts tab at 480p was saved as `Blender Studio - Shorts\Clay Pencil Showcase： Bowie Unleashed [21VNDhYRoIs].mp4`.
    - Not done here: a video link that also names a playlist (`watch?v=…&list=…`) shows the video only; there's no "choose from its playlist" button yet.
- **M3.5 Queue view** · M · *Fixes F06*
  - Do: a model/view table with a progress delegate (phase, percent, speed, ETA), per-row action buttons (pause/resume/cancel/retry/open), multi-select, a right-click menu, drag to reorder, "clear finished" (done, failed and cancelled), and overall progress shown in the taskbar.
  - Result (2026-12-07): `ui/queue_model.py` (the table model, plus Qt-free helpers for what a row says), `ui/queue_view.py` (view, delegates, controller) and `ui/taskbar.py`, wired up in `app.py`. 30 new tests in `test_queue_model.py` and `test_ui_queue.py`; they drive a real Scheduler and Store with M2.2's fake workers.
    - The scheduler's listener goes through `QueueBridge`, which moves its calls onto the UI thread. The model keeps one row per job in queue order, adds new jobs where the store puts them, and redraws only the row that changed.
    - Each row shows the title, a muted line with the choice ("720p", "Audio · MP3", clip, playlist), and a status line such as "Downloading video · 63% · 610 MB of 973 MB · 8.0 MB/s · 0:45 left", with a thin progress bar. The bar runs across the whole job: video 0–85%, audio 85–95%, then merging and converting. Failures show their plain-language title in the danger colour, with the explanation in a tooltip; automatic retries say "Will try again soon".
    - Row buttons follow the state: Pause/Cancel, Resume/Cancel, Retry/Remove, or Open/Show in folder. Double-clicking a finished row opens the file. Multi-select works with the right-click menu (pause, resume, retry, cancel, remove, open, show in folder, copy links, move to top/bottom), with Del (remove) and Space (pause or resume) on the Queue tab only.
    - Removing or cancelling a download that isn't finished asks first and deletes its partial files. `Scheduler.remove` waits for the worker to stop, so it runs off the UI thread.
    - Drag rows to reorder; the new order goes to the scheduler and the store. "Clear finished" removes done, failed and cancelled jobs (F06). "Pause all" holds new starts until "Resume all", which stays available while held (new `Scheduler.held`).
    - The toolbar line says "1 downloading · 2 waiting · 1 paused · 1 failed · 49% overall". The status bar keeps its "N downloading · M queued". The taskbar button shows overall progress (green while downloading, yellow when only paused jobs are left, red when something failed), through `ITaskbarList3` with ctypes. Anything that goes wrong there just turns it off.
    - Also fixed: putting a widget into the Queue tab switched the window to the History tab (`MainWindow._set_tab` now keeps the current tab).
    - Checked by eye in light and dark with a job in every state, and end to end: "Me at the zoo" downloaded through the real worker, with every phase reaching the row; it ended as "Done · 727 KB" and the taskbar cleared.
- **M3.6 History view** · S · *Depends M2.3*
  - Result (2026-12-07): `ui/history_view.py` (model, view, remove dialog, controller) on M2.3's `History` service, wired up in `app.py`. 15 new tests in `test_ui_history.py`, with the shell calls (open, Explorer, Recycle Bin) faked.
    - Finished downloads are listed newest first. Each row shows the title, a muted line with channel and size, the save time ("Today 18:55", "Yesterday 17:01", "Thu 19:01", "2 Nov 2025"; full date in the tooltip) and Open / Show in folder buttons. The file path is in the title's tooltip. Rows load 200 at a time as you scroll.
    - The search box (title, channel or video ID) filters after a 0.2 s pause and shows "Nothing matches “…”" when nothing does.
    - A download appears at the top as it finishes (the scheduler's "history" event, through the same `QueueBridge` as the queue), if it fits the current search.
    - A file that was moved or deleted is marked "File moved or deleted"; its row offers Download again and Remove instead. Opening such a file explains what happened, and Show in folder opens the folder it was in.
    - Right-click menu: Open, Show in folder, Download again (same options; queued straight away), Copy link(s), Remove from history…. Double-click opens the file; Del removes, on the History tab only.
    - Remove asks first. "Also move the files to the Recycle Bin" is off by default, and files are never deleted permanently. An entry whose files Windows won't recycle (open in a player, say) stays in the history, and the status bar says why.
    - The queue's two-line title, row-button and hover-table pieces in `queue_view.py` now take what to show as a parameter, so both tabs share them.
    - Checked by eye in light and dark (including a moved file and a search with no results), and end to end: "Me at the zoo" downloaded through the real worker appeared at the top of the history with its channel and size.
- **M3.7 Settings and first-run** · M
  - Do: settings tabs are General, Downloads, Network/Cookies, Updates, Privacy and Advanced (binary paths, log level). The first-run wizard covers the download folder, theme, crash-report consent and clipboard watch.
  - Result (2026-12-07): `ui/settings_dialog.py` (dialog and `SettingsController`) and `ui/first_run.py`, wired up in `app.py`; a Settings button in the header and Ctrl+, open it. 16 new tests in `test_ui_settings.py`.
    - Tabs: **General** (look, clipboard watch, close to tray, notifications), **Downloads** (folder with Browse/"Use Downloads", file-name presets or a custom template with a live example and plain-language errors, "if the file exists", downloads at once, the playlist pause range), **Cookies** (a browser or a cookies.txt file, with why you'd want it), **Updates** (yt-dlp auto-update, app updates, stable or pre-release), **Privacy** (crash reports, with exactly what's sent) and **Advanced** (programs folder, log detail).
    - The dialog edits a copy. Save is disabled while something is wrong (bad template, pause range reversed, cookies file not chosen), with the reason in its tooltip. Restore Defaults resets everything except the crash-report answer.
    - Save applies in place (`apply_to`), so the scheduler sees the new values on its next pass. The theme switches at once, and the new `Scheduler.settings_changed()` wakes the scheduler, so raising "downloads at once" starts waiting jobs straight away. The status bar confirms, says when a restart is needed (programs folder), and says so if the file couldn't be written.
    - Saved now but used later: cookies (M4.3), log detail (M5.1), crash reports (M5.2), updates (M6), and tray, notifications and clipboard watch (M3.8).
    - First run is a single welcome screen rather than a multi-step wizard; four questions fit on one page. It covers the download folder, look (previewed as you pick), clipboard watch and crash reports. It shows while `crash_reports` is still unanswered. Crash reports stay off unless ticked, and closing the window counts as "Get started" with what's shown, so it never asks twice.
    - Also fixed: combo boxes hand StrEnum values back as plain strings, so the dialog converts them (`chosen()`).
    - Checked by eye in light and dark (every tab, the welcome screen, the header), and by launching the real app with an empty `GETTHATVID_HOME`: the welcome appeared and the choices were saved.
- **M3.8 Clipboard, drag-drop, tray and notifications** · M · *D10, D19*
  - Do: watch the clipboard for YouTube links and show a non-intrusive "Add?" toast. Accept links or `.txt` URL lists dropped on the window. Tray icon with a menu, "close to tray" setting, and an "N downloading" tooltip. Windows notifications on finish or fail, with an Open button (QSystemTrayIcon messages; switch to WinRT toasts if needed).
  - Result (2026-12-07): `ui/clipboard.py` (watcher and toast), `ui/tray.py` (tray and notifications), `core.urls.find_youtube_urls`, drop handling in `ui/main_window.py`, and a links mode for the playlist picker (`ui/fetch.LinkListing`). Wired up in `app.py`. 17 new tests in `test_ui_tray_clipboard.py`.
    - **Clipboard** (when "Offer to add YouTube links I copy" is on): a copied YouTube link shows a toast in the window's corner ("You copied a YouTube video link", the link, Add, ✕). It hides after 10 s, but not while the pointer is on it. While the window is hidden or in the background, a tray notification offers it instead, and clicking it adds the link. The same link isn't offered twice in a row, nor one already in the URL bar, nor links the app copied itself (Copy link in the queue or history).
    - **Drag and drop:** drop links, text with links in it, or `.txt` files (up to 1 MB) anywhere on the window, the URL bar included. One link opens as if pasted. Several video links open in the playlist picker ("Choose videos from these links"), where each is looked up in the background so jobs get real titles. A link that can't be looked up is greyed out with the reason. Playlist or channel links among several are skipped with a status note. Nothing usable gives a plain-language error under the URL bar.
    - **Tray:** icon with Open, Paste link, Pause all, Resume all and Quit. The tooltip reads "Get That Vid · 2 downloading · 3 queued", and clicking the icon brings the window back. With "Keep running in the tray" on, closing the window hides it; the first time, a notification says the app is still running. Quit from the tray really quits (running downloads are saved as paused, as before).
    - **Notifications** (when on, and the window isn't the active one): "Download finished" with the title; clicking it opens the file. Also "Download failed" with the reason, and grouped ones ("3 downloads finished", "1 finished, 1 failed") for downloads ending within 1.5 s of each other. Qt's tray messages can't have buttons, so clicking the notification is the Open action; WinRT toasts would be the way to add real buttons later.
    - A placeholder app icon (`ui/assets/app-icon.svg`, an arrow into a tray) is used for the window and tray until M8.2's real icon.
    - Checked by eye in light and dark (toast, links picker), and in the real app with a temporary `GETTHATVID_HOME`. A link copied from another program showed the toast. Two dropped links were looked up with their real titles. Closing hid the window to the tray with the notice, and Quit from the tray exited cleanly.
- **M3.9 Log viewer and diagnostics** · S · *Fixes F18*
  - Do: a log viewer per job and for the whole app. "Copy diagnostics" collects versions, settings with private data scrubbed, and the last 200 log lines.
  - **Result (2026-12-07):**
    - **App log** (`services/applog.py`): the "getthatvid" logger writes `logs\app.log` (rotating, 5 files of 2 MB) and keeps the last 5,000 lines in memory. "Log detail" in Settings now takes effect at once. M5.1 still owns crash logging and anything more around log files.
    - **Job logs:** each download keeps its own short log, built from the scheduler's events: started, paused, finished, yt-dlp's warnings and errors, and the full error text when it fails or waits to retry. Every line also goes to the app log as "job N: …". For a job that failed before a restart, the saved error is shown instead.
    - **Viewer** (`ui/log_viewer.py`): one dialog for the app log (Ctrl+Shift+L, or Settings > Advanced > View log) and one per job ("Show log" in a queue row's menu). It has a "warnings and errors" filter, a find box, Copy, and Open log folder, and it refreshes while open. Opened from Settings, it sits above that dialog, so the modal dialog doesn't block it.
    - **Copy diagnostics** (in the viewer and in Settings > Advanced): versions and programs from `diagnose.collect()`, the settings, and the last 200 log lines. Private data is hidden: the home folder becomes `%USERPROFILE%`, the user name becomes `<user>`, the cookies file shows only whether it's set, and settings this version doesn't know show as `<hidden>`.
    - Checked by eye in light and dark, and in the real app with a temporary `GETTHATVID_HOME`: `app.log` was written, the viewer opened, and the copied diagnostics had no user name or home path in them.

### M4 — Feature completeness
**Goal:** every v1 feature you asked for works end to end. **Exit:** feature checklist (5.x) all ✅.

- **M4.1 Thumbnail, metadata and chapters** · S · uses yt-dlp's `EmbedThumbnail`, `FFmpegMetadata` (chapters) and `FFmpegThumbnailsConvertor` (WebP to JPG), with the order checked against M1.6.
  - **Result (2026-12-08):**
    - `output.embed_plan(spec)` decides what goes in the file: the job's three Extras choices, minus a cover for files that can't hold one (WebM, WAV). The Advanced panel hides "Thumbnail as cover art" for those two.
    - `postprocess.postprocessors()` now returns `(pp, when)` pairs in a fixed order: `CoverToJpgPP` (WebP to JPG, before the download), `EnsureOutputPP`, `FileTagsPP` (title, channel, date, description and chapters), then `CoverArtPP`. Audio-only jobs skip `EnsureOutputPP`; yt-dlp's `FFmpegExtractAudio` runs first. Tags and cover come after the conversion step, because it can change the container. This is the same order as yt-dlp's own command line.
    - The three steps are optional: if one fails (for example a broken thumbnail), the job still finishes, with a "… was skipped" warning in the job log, and the image and temp files are cleaned up.
    - Clips get the right chapters, because yt-dlp shifts and trims them to the clip range.
    - The local test server now serves a WebP thumbnail and chapters. `tests/test_embed.py` (20 tests, plus one UI test) checks MP4, MKV and MP3 with ffprobe (cover, tags, chapters, no leftover files), all extras off, WebM, and a broken thumbnail. Byte-comparing resume tests turn tags off.
    - Checked on "Me at the zoo": the MP4 and MP3 each got a JPG cover, title, channel and date, and the video's three chapters.
    - Known gap: if a file called `Title [id].jpg` is already in the folder, yt-dlp uses it as the cover and then deletes it. This is rare, and left as is.
- **M4.2 Subtitles end to end** · S · embed for MP4 (mov_text) and MKV, save as separate SRT/VTT, and automatically switch off embedding for audio-only jobs.
  - **Result (2026-12-08):** `core/subtitles.py` adds one `SubtitlesPP`. It runs after the conversion step and before tags and cover. It doesn't use yt-dlp's subtitle options, because:
    - yt-dlp fails the whole job when a subtitle can't be downloaded, and YouTube often answers caption requests with HTTP 429. Here each track is tried 3 times (with 2 s and 5 s pauses). A track that still fails, or one the video doesn't have, is a warning in the job log, and the video is kept.
    - yt-dlp cuts clips but leaves subtitles full length. `clip_vtt` keeps the cues inside the clip, cuts them to it and shifts them to start at 0. (ffmpeg's input seek on a subtitle file only moves the first cue to 0, which is wrong.)
    - Language tags: codes like `en-orig` and `pt-BR` become ISO 639-2 (`eng`, `por`), and each track is named from its label, e.g. "English (auto-generated)".
    - Tracks are always fetched as WebVTT, then embedded as mov_text (MP4), SubRip (MKV) or WebVTT (WebM), or saved as `Title [id].<lang>.srt|vtt`. An auto-generated or translated track in the same language as a creator track gets `-auto` in its file name (`en-auto`).
    - Audio-only jobs save separate files even with embed on, so the old "can't embed in an audio-only file" problem is gone. If embedding fails, the subtitles are saved as files instead.
    - `tests/test_subtitles.py`: 22 tests. Rules, plus end to end on the local server: each container, SRT and VTT files, audio-only, a clip, and a missing or unknown track.
    - Checked on "Me at the zoo": English and German embedded in the MP4 (`eng` and `deu`, named English and German), and a 5–12 s clip saved a .srt starting at 0:00.3 with the right lines.
- **M4.3 Browser cookies** · M · *Fixes F16*
  - Do: sources are none, Firefox, Chrome, Edge, Brave, or a `cookies.txt` file. Detect when Chromium's cookie database is locked or protected by app-bound encryption, and give guidance (close the browser, use Firefox, or export cookies.txt). Cookies are never stored by the app.
  - **Result (2026-12-08):**
    - `core/cookies.py`: `cookie_options()` turns the setting into yt-dlp options. They're read fresh for every download and link lookup, so a change in Settings applies at once. `youtube_dl()` builds the YoutubeDL for both the worker and the probe.
    - A cookies.txt file is read into memory, not passed as yt-dlp's `cookiefile`, because yt-dlp writes its whole cookie jar back to that file when it closes. A test checks that the file's bytes don't change after a download.
    - Three new error codes, using messages captured live on this PC:
      - `COOKIES_LOCKED`: Chrome is open ("Could not copy Chrome cookie database").
      - `COOKIES_ENCRYPTED`: app-bound encryption; Edge gives "Failed to decrypt with DPAPI".
      - `COOKIES_UNREADABLE`: the browser isn't installed, or the cookies.txt file is missing or invalid.

      Each one tells the user what to do (close the browser, use Firefox, or export a cookies.txt file) and has the Use cookies action. `clean()` now also strips yt-dlp's doubled `ERROR: ERROR:` prefix.
    - **Settings > Cookies:** a Check button reads the chosen source on a background thread, the way a download would. It says whether you're signed in to YouTube (by the SID or LOGIN_INFO cookie), or shows the plain-language error. Under Chrome, Edge and Brave, a note says Firefox or a cookies.txt file works most reliably.
    - `tests/test_cookies.py` has 16 tests: options, the file never being rewritten, bad files, the check (signed in, signed out, locked, encrypted, missing browser), the probe and the worker reporting a missing file, a real worker run whose requests carry the file's cookies, and the Settings UI. The local test server now records Cookie headers.
    - Checked on this PC: Chrome (open) showed the "close the browser" message, Edge showed the "locked cookies" message, and Firefox and Brave (not installed) showed "couldn't read the cookies".
    - Not done here: the Use cookies action on failed jobs and fetch errors isn't a button yet. The error text gives the advice.
- **M4.4 Live streams and premieres** · S · detect `is_live` and `was_live`. Options: "record from now" or "from the start" (`live_from_start`), or "wait for the premiere". Progress shows elapsed time instead of a percentage.
  - **Result (2026-12-09):**
    - **Upcoming streams and premieres can be queued.** YouTube returns "This live event will begin in …" with no formats. On that error only, the link lookup asks again with yt-dlp's `ignore_no_formats_error`; that switch also hides real errors, so it is never on by default. The preview shows the Upcoming badge. Every preset is offered, the plan line says "Not started: waits for it (in 25 min), then records it", and the missing formats don't block Download.
    - **Waiting** happens in the worker (`extract_waiting`). It re-checks at the scheduled start time, at least every 15 s and at most every 5 min (every minute when YouTube gives no time), and only for the "not started" error. The queue shows "Waiting for the stream to start · starts in 24:10". The repeated "will begin in …" lines go into the job log as info, not errors. A waiting job holds one of the parallel download slots.
    - **Record from now or from the start:** Advanced has a Live stream section with a Record choice (`live_from_start`). Upcoming streams default to from the start, so the minute between checks isn't lost. Clips stay hidden for live streams.
    - **Recording:** the queue shows "Recording · 3:25 · 48.0 MB" (time recorded and file size) instead of a percentage. YouTube live goes through yt-dlp's ffmpeg downloader, which reports no progress, so a `LiveTicker` thread reports elapsed time and the growing `.part` size once a second.
    - **Stop (keep it):** recording rows have Stop and Cancel buttons, and the right-click menu has "Stop recording (keep it)". The worker gets `stop` on stdin: it interrupts yt-dlp the way Ctrl+C does and sends ffmpeg its quit key, because on Windows Ctrl+C can't reach a thread blocked on ffmpeg. The job then merges, adds extras and finishes as Done. Pause on a recording does the same, since a live stream can't resume where it stopped.
    - `tests/test_live.py` has 24 tests: wait timing, waiting with a fake clock and fake yt-dlp, no waiting on other errors or when waiting is off, live progress, the ticker, stop, the probe fallback, presets and problems, the plan line and the queue text. There are also 3 scheduler tests, 1 queue UI test and 3 options UI tests.
    - Checked live on a 24/7 CBS News stream:
      - From now: Stop after 15 s gave a 25 s MP4 (H.264 + AAC) that ffmpeg decodes with no errors.
      - From the start: it merged and finished as Done.
    - Checked on an upcoming Reuters stream: the lookup showed it as upcoming, and the worker sat in the waiting phase.
    - Not covered: a recording interrupted by quitting the app starts a fresh recording when resumed. "Was live" videos are ordinary downloads; they keep their existing badge.
- **M4.5 Free disk space check** · S · estimate size from `filesize` or `filesize_approx` (with a 1.1× margin for merging). Warn before starting if the destination doesn't have enough free space.
  - **Result (2026-12-09):**
    - `core/diskspace.py`: the needed space is the estimated size × 1.1, minus any `.part` files a resumed download already has. It is compared with the free space on the download folder's drive (the nearest existing parent when the folder doesn't exist yet). When the size or the free space isn't known, the check says nothing rather than block on a guess.
    - **Options panel:** when the plan's size estimate won't fit, a warning appears above Download, e.g. "Not enough free space on D:: this needs about 3.0 GB and 1.0 GB is free." It is a warning, not a block, because the size is YouTube's estimate. Download then asks "Download anyway?". Yes queues the job with `skip_space_check`.
    - **Worker:** a yt-dlp postprocessor checks again after the formats are chosen and before anything downloads. This covers playlist videos (sizes aren't known when they're queued) and jobs that waited in the queue while the drive filled. A job that won't fit fails at once with "Not enough disk space" (`DISK_FULL`, now worded for both cases) instead of filling the drive. Clips count only their share of the size. Live streams are skipped because they have no size.
    - `tests/test_diskspace.py` has 13 tests: the margin, resumed parts, clips, unknown sizes, the postprocessor, a real worker failing early with nothing downloaded, Download anyway going through, and the panel's warning and question.
    - Checked on this PC: "Me at the zoo" needs about 800 KB against 27.3 GB free on C:, so there is no warning. The real YouTube worker test passes with the check in place. That test still expected the phases from before M4.1 (no "embedding") and is fixed here; it only runs with `--network`.
    - Not covered: downloads running in parallel are each checked on their own, so two that each fit alone can still run out together. The one that runs out then fails with the same "Not enough disk space" error and can be retried once there is room.

### M5 — Reliability and quality
**Goal:** problems are seen, reported and reproducible. **Exit:** test suite green in CI; a crash in a test build shows up in Sentry with no personal data.

- **M5.1 Logging** · S · rotating file logs in `logs/` (5 × 2MB), with structured fields per job.
  - **Result (2026-12-09):** the rotating `logs\app.log` (5 × 2 MB) came with M3.9; this adds the structured fields and crash logging.
    - **Structured fields:** a line can carry `extra={"fields": {...}}`, written after the message (and before any traceback) as `[job=12 video=dQw4w9WgXcQ state=failed code=NETWORK]`. Values with spaces or quotes are quoted. `format_fields` and `FieldsFormatter` in `services/applog.py`.
    - **Per job:** every app log line about a job carries `job`, `video` and `playlist` (looked up once per job from the store), plus the event's own fields: `state`, `code`, `retry_in`, or `event=ytdlp` for yt-dlp's warnings. Phase changes (download, merge, convert…) go to the app log at debug level only, so the per-job viewer stays short. Searching app.log for `job=12` gives one job's whole story.
    - **Startup line:** each session starts with version, Python, Qt, Windows version, source or frozen build, and process ID.
    - **Crash logging** (`services/crashlog.py`): unhandled errors on the main thread (including in Qt slots) and on other threads are logged as CRITICAL with their traceback, and the earlier hooks still run. Hard crashes that Python can't catch go to `logs\crash.log` through `faulthandler`; at the next start that file is copied into the app log ("The last session crashed:") and emptied, so "Copy diagnostics" carries it.
    - **Qt's own messages** (`ui/qt_log.py`) go to the "getthatvid.qt" logger, since a windowed exe has no console for them.
    - **Workers** turn on `faulthandler` on their stderr, whose last lines already become the error detail of a failed job.
    - 14 new tests in `test_applog.py`, `test_crashlog.py` (including a real access violation in a child process) and `test_ui_qt_log.py`.
    - Checked in the real app with a temporary `GETTHATVID_HOME`: the startup line had its fields, and a planted crash.log was copied into app.log and emptied.
- **M5.2 Crash reporting (opt-in)** · M · Sentry SDK, initialised only after consent. Strips usernames from paths, URLs and video IDs. Covers unhandled exceptions in Qt and in workers, and errors classed as `UNKNOWN`. Uses the Sentry free tier (D22): the DSN comes from the `SENTRY_DSN` CI secret at build time, and an empty DSN means off. No other telemetry (D25). **You need to:** create the Sentry project and add the secret before M6.4.
  - **Result (2026-12-26):** `services/telemetry.py` (`CrashReporter`), wired up in `app.py`.
    - **Off unless both are true:** the user ticked "Send crash reports", and the build has a DSN. Until then `sentry_sdk` isn't even imported. Changing the setting applies at once, and switching it off drops reports that haven't been sent.
    - **What is reported:** unhandled errors on any thread (through M5.1's crash hooks), a hard crash from the previous session (`crash.log`), and downloads and link lookups that fail as `UNKNOWN`. Known errors (private video, no connection…) are never sent. Workers don't use Sentry: the app reports for them, from the error detail they already send. Links in a multi-link drop that fail aren't reported.
    - **Built from an allowlist:** error type, scrubbed message, and file, function and line for each step, plus app, Windows, Python, Qt and yt-dlp versions. Only the traceback's text is read, so variables and source lines can't get in. SDK 3.0's defaults collect more than 2.x did, so its integrations are off and `before_send` drops whatever it adds, such as the computer name. It also asks Sentry not to store the IP address.
    - **Scrubbed from messages:** links, video, playlist and channel IDs, paths, file names, emails, IP addresses, long tokens, the user name, and the job's own title. Text after a path is dropped as well, because a path can contain anything.
    - **Limits:** the same error is sent once per session, with at most 10 reports per session. COM errors that Qt survives (codes `0x8…`) don't count as crashes.
    - **DSN:** `scripts/write_build_info.py` writes the git-ignored `_build_info.py` from `SENTRY_DSN`; M6.4 must run it before PyInstaller. To try it from source, set `GETTHATVID_SENTRY_DSN`.
    - 34 new tests in `test_telemetry.py`. One sends a report with the real SDK to a local server and checks the bytes for personal data.
    - Checked in the real app with a planted crash and a local server: one clean report with consent on, none with it off. **Not checked yet:** a real Sentry project (needs the DSN), which M5's exit condition asks for.
- **M5.3 Tests** · M · `tests/unit` (core, store, scheduler with a fake worker), `tests/ui` with pytest-qt smoke tests, and `tests/integration` (marked `network`, run in nightly CI against a short list of stable public test videos).
  - **Result (2026-12-26):** most tests already existed in one folder, so this sorts them, fills two gaps and adds the nightly run.
    - **Three suites:** `tests/unit` (869 tests), `tests/ui` (185) and `tests/integration` (94: real worker processes, ffmpeg, YouTube). Five files that mixed these were split. No test was dropped.
    - **The whole app** (`tests/ui/test_ui_app.py`): `run_gui`, which connects every part, had no test. It now starts in its own process, on a first run and on a later one, and must quit cleanly with no errors in `app.log` and without loading Sentry.
    - **YouTube** (`tests/integration/test_youtube.py`, 7 tests): 4K formats, a missing video, a channel, a 500-video playlist, a video download, MP3, and a clip with a subtitle file. They use "Me at the zoo" and the Blender channel.
    - **Nightly** (`.github/workflows/nightly.yml`): runs the YouTube tests at 03:17 UTC, or by hand. YouTube often asks CI machines to sign in; those tests are skipped instead of failing, and the run then shows a warning with the count.
    - **Not checked yet:** the nightly run on GitHub itself, which can only start once the workflow is on `main`.
    - **Found on the way, now fixed:** separate subtitle files weren't in a finished download's file list, so "delete file too" in History left them behind. The worker now lists them after the video. Open and Show in folder use only the video, so a moved video never opens its subtitles instead.
- **M5.4 Manual QA script** · S · `docs/QA.md`, a checklist of about 40 flows run before every release (fresh Windows VM, no Python).
  - **Result (2026-12-26):** `docs/QA.md` has 47 steps in nine groups, a look-and-feel pass (light and dark, at 100% and 150%, for M3's exit condition) and a sign-off list. Each step says what must be true to pass, and uses fixed test links that were checked to work.
    - Every on-screen label in it was checked against the code. The crash step (H1, H2) plants a `crash.log`, so crash reports can be tested in a finished build; its lines were run as written.
    - **Not run yet:** the checklist needs the installer (M6) and the updaters (M7), so its first full run is M8.3.
    - F3 fails until "delete file too" also covers separate subtitle files (found in M5.3).

### M6 — Packaging
**Goal:** one installer that works on a clean Windows 10/11 PC. **Exit:** on a fresh VM, install, download a 4K video with audio and subtitles, uninstall, and nothing is left behind except user data if the user chose to keep it.

- **M6.1 PyInstaller one-folder build** · M · *Fixes F21* · a `.spec` file, Qt plugins trimmed to only what's used, version info resource, icon, and the `--worker` mode tested from the frozen exe.
  - A windowed (no-console) exe has `sys.stdout = None`, so `--diagnose` must attach to the parent console (`AttachConsole(ATTACH_PARENT_PROCESS)`) or fall back to writing `logs\diagnose.txt`. The GUI's "Copy diagnostics" (M3.9) reuses `diagnose.collect()`.
  - **Result (2026-12-26):** `python -m PyInstaller --noconfirm packaging\getthatvid.spec` makes `dist\GetThatVid\`, 81 MB before ffmpeg and Deno.
    - **Tested from the exe:** `pytest tests/integration --frozen-exe <exe>` runs every worker test from the built app, and `test_frozen.py` checks the window, version details, console output and that nothing needed was trimmed (it asks the exe with the hidden `--check-build`). The YouTube tests pass from the exe too. CI builds the app and runs the offline ones on every PR, in its own job.
    - **Qt:** only five Qt libraries and six plugins ship. The lists are at the top of the spec; a new Qt feature may need a line there.
    - **Found on the way:** PyInstaller also collects DLLs from other programs on the build PC's `PATH` (here Git's OpenSSL and Java's C runtime). The spec now ships only Python's and its packages' own.
    - **Printing:** `--diagnose`, `--version` and `--help` use the console the exe was started from (`console.py`), and `--diagnose` writes `logs\diagnose.txt` when there is none. The GUI never attaches to a console.
    - The icon and version details are made during the build from `app-icon.svg` and `_version.py`, so M8.2 only has to replace the SVG.
    - **Not checked yet:** a PC without Python (the M6 exit check, once there is an installer). For M7.1: a newer yt-dlp may import standard library modules this build left out.
- **M6.2 Bundle ffmpeg and Deno** · M · *Fixes F01*
  - Do: `packaging/fetch_binaries.py` downloads pinned **GPL** ffmpeg (BtbN or gyan build) and Deno releases, checks their SHA-256 and puts them in `bin/`. Ship `third_party/` licence texts and a written offer for the ffmpeg source (a GPL requirement).
  - **Result (2026-12-26):** the build has `bin\` (ffmpeg 9.1, ffprobe, Deno 2.9.10) and `licenses\` beside the exe. It is 412 MB unpacked, of which ffmpeg is about 235 MB and Deno 97 MB.
    - **ffmpeg build:** Gyan's "full shared" release. ffmpeg and ffprobe share their DLLs (two separate full programs would be about 450 MB), it has every encoder in `core/output.py`, and versioned releases stay online, unlike BtbN's daily ones.
    - **`fetch_binaries.py`** checks the SHA-256 before unpacking, does nothing when `packaging\bin` is current, and removes only files it put there. The spec refuses to build without them. Source checkouts use that folder too.
    - **Tested from the exe:** with only Windows on `PATH`, `--diagnose` finds all three as `[bundled]`. The worker, conversion and YouTube tests pass with the bundled programs. CI's build job uses them instead of Chocolatey's ffmpeg.
    - **Licences:** `third_party/NOTICE.md` lists what is included and has the written source offer. The texts of the Python packages are copied during the build, which stops if one is missing.
    - **The offer is a promise:** for three years after each release, anyone may ask for the source of that ffmpeg build and its libraries through GitHub issues. Saving those sources with each release (M6.4) makes it easy to keep.
- **M6.3 Installer (Inno Setup)** · M
  - Do: per-user install by default (no admin), Start-menu entry, optional desktop shortcut, optional `getthatvid://` link handler, an uninstaller that asks whether to keep user data, and a silent-install switch (used by the auto-updater).
  - **Result (2026-12-26):** `python packaging\build_installer.py` makes `GetThatVid-Setup-<version>.exe`, 132 MB. It installs to `%LOCALAPPDATA%\Programs\Get That Vid` without an administrator. Inno Setup 6.7.4 is pinned by SHA-256 and unpacked in `build\tools`, not installed on the build PC.
    - **Closing the app:** `GetThatVid.exe --quit` asks the running copy to close, pauses its downloads and returns when the process is gone. Setup and the uninstaller use it, because the app normally hides in the tray when closed. M7.2 can use it too.
    - **Silent install (M7.2):** `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /RELAUNCH=1`.
    - **Uninstall** asks whether to delete settings, queue and history (No by default; silently: `/DELETEDATA=1`). It deletes only files the app writes, never anything else in that folder.
    - **`getthatvid://` links** are optional and off by default. Only YouTube links get through, they are only put in the link box, and `--open-link` treats the rest of the command line as the link, so a web page can't pass options.
    - **Tested** by `test_installer.py`, also on every PR: install, upgrade over a running copy and relaunch, uninstall with and without the data.
    - **Found on the way (from M6.2):** clips and live recordings ignored the bundled ffmpeg, so they failed on PCs without their own. Fixed in its own PR.
    - **Not checked yet:** a clean Windows 10/11 VM (the M6 exit check).
- **M6.4 Release build workflow** · M · pushing a `v*` tag builds, tests, packages, uploads `GetThatVid-Setup-x.y.z.exe` and `SHA256SUMS`, and drafts release notes from conventional commits.
  - **Result (2026-12-26):** `.github/workflows/release.yml`, `scripts/release.py` and the steps in `docs/RELEASING.md`. A `v*` tag runs the usual tests, builds with the Sentry address, tests the exe and the installer, and saves a **draft** release. You check and publish it.
    - **It stops** if the tag doesn't match `_version.py`, the commit isn't on `main`, or `SENTRY_DSN` is missing or isn't a DSN (`--check-build` now reports `crash_reports`).
    - **Trial runs:** pull requests that touch packaging, and "Run workflow" by hand, do everything except the draft.
    - **Permissions:** only the last job, which runs no code from the build, can write to the repo.
    - **Notes** start from the commit titles since the last tag. Conventional commits are grouped and internal ones hidden, but this repo's titles are plain, so rewrite the draft for users.
    - **FFmpeg's source** is saved with each release. The sources of the ~80 libraries inside that build are **not**, although the written offer covers them.
    - **Not checked yet:** the draft step, which needs a real tag, and whether a crash report arrives in Sentry (QA H1 and H2).

### M7 — Updates
**Goal:** users stay working without thinking about it. **Exit:** a test release v0.9.1 → v0.9.2 updates itself on a VM, and a deliberately old yt-dlp is updated by the app.

- **M7.1 yt-dlp updater** · M
  - Do: on launch (at most once a day) and on demand, check PyPI for `yt-dlp` and `yt-dlp-ejs`. Download the wheels, check their SHA-256 against PyPI, extract to `runtime/yt-dlp/<ver>/`, and switch only after a health check passes (import and run a version probe in a worker). Keep the previous version for rollback. Settings for stable or nightly channel.
  - **Result (2026-12-26):** `core/ytdlp_runtime.py` chooses the copy, `services/ytdlp_updater.py` downloads it, `core/ytdlp_check.py` is the health check and `ui/engine_updates.py` runs it all in the background.
    - **Proven with an old engine:** an exe built with yt-dlp 2026.8.19, with only Windows on `PATH`, updated itself from PyPI to 2026.12.12 about 15 seconds after launch, and the running app then looked up videos with it.
    - **Which yt-dlp-ejs:** the exact version the new yt-dlp asks for, not the newest, because yt-dlp refuses any other.
    - **Health check:** a separate process (`--check-ytdlp`) loads the new copy and sets up a download with the app's own code: the private ffmpeg value, our postprocessors, format choice, the solver scripts and whether our Deno is new enough. A version that fails is set aside until "Check now", a newer yt-dlp or a newer app.
    - **Every start** compares the files' sizes with a list (about 10 ms). A damaged copy is passed over for the previous one, then for the one in the app. After an app update, the copy is checked again before it's used.
    - **No restart needed:** new downloads use the new version at once, and the app itself switches when no lookup is running. App modules must therefore import yt-dlp inside functions, within `ytdlp_runtime.in_use()`.
    - **The exe** now has the whole standard library (except tkinter, tests and developer tools) and all of yt-dlp's helper packages, so a newer yt-dlp finds what it imports.
    - **Settings > Updates** has the channel, "Check now" and "Go back to …". Nightly builds are pre-releases on PyPI. The nightly CI run also tries the newest one with the app.
    - **Found on the way:** yt-dlp patches urllib3 when it loads, and a second copy in the same process broke that client. Each copy now gets its own.
    - **Left for M7.3:** telling the user about updates outside Settings, and a button for errors that suggest updating the engine.
- **M7.2 App updater** · M
  - Do: query the GitHub Releases API (latest; prereleases opt-in). Show "What's new" from the release notes. Download the setup file, check it against the release's `SHA256SUMS`, then on confirmation close the app (pausing downloads first) and run the setup silently, which relaunches the app.
  - Without code signing, the checksum plus HTTPS from GitHub is the trust anchor. This is documented in [risks](#7-risks).
- **M7.3 Update settings and messages** · S · options for automatic, notify only, or off. Update failures never block the app.

### M8 — Public release
**Goal:** v1.0.0 published. **Exit:** GitHub release live, README complete, first-install experience smooth.

- **M8.1 Docs** · M · README (screenshots, features, install, FAQ including the SmartScreen "More info → Run anyway" step), `CONTRIBUTING.md`, `CHANGELOG.md`, `PRIVACY.md` (what crash reports contain), and a legal disclaimer (personal use; respect copyright and YouTube's Terms; not affiliated with YouTube or Google).
- **M8.2 Branding** · S · name "Get That Vid", an original icon drafted by Claude as SVG and exported at all ICO sizes (16–256, D24) (no YouTube logo, red play-button lookalike or "YT" mark), and a short "About" dialog with credits (yt-dlp, ffmpeg, Deno, Qt).
- **M8.3 Release candidate** · S · tag `v1.0.0-rc1`, run M5.4 QA on Windows 10 and 11 VMs, fix, then tag `v1.0.0`.
- **M8.4 Signing roadmap (doc only)** · S · options and costs (Azure Trusted Signing, OV certificate, SignPath free OSS signing), and where signing fits in `release.yml`.

---

## 5. Status board

| ID | Task | Size | Status |
|---|---|---|---|
| M0.1 | Repo init and cleanup | S | ☑ 2026-12-06 |
| M0.2 | Project skeleton | S | ☑ 2026-12-06 |
| M0.3 | Dependencies and environment | S | ☑ 2026-12-06 |
| M0.4 | CI | S | ☑ 2026-12-06 |
| M1.1 | Paths and settings | S | ☑ 2026-12-06 |
| M1.2 | Locating binaries | S | ☑ 2026-12-06 |
| M1.3 | URL handling and metadata fetch | M | ☑ 2026-12-06 |
| M1.4 | Models and option lists | M | ☑ 2026-12-06 |
| M1.5 | Format selector | M | ☑ 2026-12-06 |
| M1.6 | Output rules and conversion step | M | ☑ 2026-12-06 |
| M1.7 | Filenames | S | ☑ 2026-12-06 |
| M1.8 | Download worker process | L | ☑ 2026-12-06 |
| M1.9 | Time and display helpers | S | ☑ 2026-12-06 |
| M1.10 | Plain-language errors | M | ☑ 2026-12-06 |
| M2.1 | SQLite store | M | ☑ 2026-12-06 |
| M2.2 | Scheduler | L | ☑ 2026-12-06 |
| M2.3 | History | S | ☑ 2026-12-06 |
| M3.1 | Main window and theme | M | ☑ 2026-12-07 |
| M3.2 | Preview card | S | ☑ 2026-12-07 |
| M3.3 | Simple and Advanced options | L | ☑ 2026-12-07 |
| M3.4 | Playlist picker | M | ☑ 2026-12-07 |
| M3.5 | Queue view | M | ☑ 2026-12-07 |
| M3.6 | History view | S | ☑ 2026-12-07 |
| M3.7 | Settings and first-run | M | ☑ 2026-12-07 |
| M3.8 | Clipboard, drag-drop, tray, notifications | M | ☑ 2026-12-07 |
| M3.9 | Log viewer and diagnostics | S | ☑ 2026-12-07 |
| M4.1 | Thumbnail, metadata, chapters | S | ☑ 2026-12-08 |
| M4.2 | Subtitles end to end | S | ☑ 2026-12-08 |
| M4.3 | Browser cookies | M | ☑ 2026-12-08 |
| M4.4 | Live and premieres | S | ☑ 2026-12-09 |
| M4.5 | Disk space check | S | ☑ 2026-12-09 |
| M5.1 | Logging | S | ☑ 2026-12-09 |
| M5.2 | Crash reporting | M | ☑ 2026-12-26 |
| M5.3 | Test suites | M | ☑ 2026-12-26 |
| M5.4 | Manual QA script | S | ☑ 2026-12-26 |
| M6.1 | PyInstaller one-folder build | M | ☑ 2026-12-26 |
| M6.2 | Bundle ffmpeg and Deno | M | ☑ 2026-12-26 |
| M6.3 | Inno Setup installer | M | ☑ 2026-12-26 |
| M6.4 | Release workflow | M | ☑ 2026-12-26 |
| M7.1 | yt-dlp updater | M | ☑ 2026-12-26 |
| M7.2 | App updater | M | ☐ |
| M7.3 | Update settings and messages | S | ☐ |
| M8.1 | Docs and legal | M | ☐ |
| M8.2 | Branding | S | ☐ |
| M8.3 | Release candidate and QA | S | ☐ |
| M8.4 | Signing roadmap | S | ☐ |

**Suggested order:** M0 → M1 (M1.8 can start after M1.5) → M2 → M3 → M4 → M5 alongside M3/M4 → M6 → M7 → M8.
**Rough total:** about 46 tasks; about 15–20 focused working days.

---

## 6. Open questions

All of Q1–Q8 were answered on 2026-12-06; the answers are recorded as **D20–D27** in [§1.2](#12-decisions-made-from-the-qa-on-2026-12-06).

**Things only you can do** (each is needed before the task shown):

| What | Needed by |
|---|---|
| Create a Sentry project (free tier) and add its DSN as the repo secret `SENTRY_DSN` | M6.4 |
| Approve creating the public GitHub repo when M0.1 runs | M0.1 |

---

## 7. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| YouTube changes break downloads (frequent) | Users see failures | yt-dlp self-update (M7.1), errors that suggest "update yt-dlp", nightly integration test as an early warning |
| "Sign in to confirm you're not a bot" / IP throttling | Downloads fail, especially playlists | Cookies (M4.3), polite delays (Q4), a clear error (M1.10) |
| Unsigned exe → SmartScreen and antivirus false positives | Users drop off at install | One-folder build (fewer heuristic flags), README guidance, submit builds to Microsoft for analysis, signing roadmap (M8.4) |
| Unsigned auto-updates could be hijacked | Security | HTTPS from GitHub only, SHA-256 check against `SHA256SUMS` from the same release, never run code from anywhere else; signing is the long-term fix |
| Chromium cookie encryption on Windows | Cookie import fails for Chrome/Edge | Recommend Firefox or cookies.txt, detect and explain (M4.3) |
| GPL obligations when bundling ffmpeg | Legal | GPL-3.0 app licence (D17), licences shipped, source offer, pinned build provenance (M6.2) |
| Trademark ("YouTube"/"YT" naming or logo) | Takedown or store rejection | Name "Get That Vid" (D12), original icon, disclaimer (M8.1/M8.2) |
| PySide6 / PyInstaller on Python 3.14 is newer | Build quirks | Confirmed PySide6 6.12.1 abi3 wheel works on cp314; fall back to 3.13 if PyInstaller hooks misbehave |
