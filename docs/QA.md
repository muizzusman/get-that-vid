# Manual QA checklist

Run this before every release, on the installer that will be published. It covers what the automated tests can't: a clean PC, real Windows features and how things look. Budget one full pass per Windows version, plus the short look-and-feel pass at the end.

## Setup

1. Use a fresh Windows 10 or Windows 11 virtual machine with **no Python, ffmpeg or Deno**. Take a snapshot, so each run starts clean.
2. Install VLC or another player besides the built-in one, and Firefox signed in to a **test** YouTube account.
3. Copy the table below into the release issue and fill it in.

| | |
|---|---|
| Version and installer file | |
| Windows version | |
| Tester and date | |
| Result | passed / failed: numbers of the failed steps |

A step passes only if everything after "→" is true. For a failure, note the step number and attach the text from **Copy diagnostics** (it hides your user name and folders).

**Test links**

| Name | Link | Good for |
|---|---|---|
| Zoo | `https://www.youtube.com/watch?v=jNQXAC9IVRw` | quick downloads (19 s), subtitles |
| Bunny | `https://www.youtube.com/watch?v=aqz-KE-bpKQ` | 4K, a download long enough to pause |
| HDR | `https://www.youtube.com/watch?v=LXb3EKWsInQ` | HDR |
| Languages | `https://www.youtube.com/watch?v=8bDRVP9xSfc` | several audio tracks, chapters |
| Short | `https://www.youtube.com/shorts/YsKxkP_kGbE` | Shorts |
| Channel | `https://www.youtube.com/@BlenderOfficial/videos` | the playlist window |
| Private | `https://www.youtube.com/watch?v=yZIXLfi8CZQ` | errors |
| Age | `https://www.youtube.com/watch?v=Tq92D6wQ1mg` | cookies |

If a link has gone, replace it here with one that does the same job.

## A. Install and first start

- [ ] **A1.** Compare the installer's SHA-256 with `SHA256SUMS` (`Get-FileHash`) → they match.
- [ ] **A2.** Run the installer → Windows may show a SmartScreen warning ("More info", then "Run anyway"); it installs without asking for an administrator.
- [ ] **A3.** Start the app from the Start menu → the welcome window opens, no console window flashes, and `Send crash reports to help fix bugs` is **not** ticked.
- [ ] **A4.** Pick each look → the window changes at once. Choose `Get started` → the main window shows `Paste a YouTube link above to see it here.`
- [ ] **A5.** Close the app completely and start it again → the welcome window doesn't come back, and your choices were kept.

## B. Links

- [ ] **B1.** Copy the Zoo link and press Ctrl+V → thumbnail, title, channel and length appear, and the window never freezes.
- [ ] **B2.** Try the Short link → it loads with a Short badge. Bunny shows a 4K badge, and HDR an HDR badge.
- [ ] **B3.** Enter `hello`, then `https://vimeo.com/1` → each gives a plain explanation under the link box; the second says the app only downloads from YouTube.
- [ ] **B4.** Try the Private link → `This video is private`, with advice and no technical text.
- [ ] **B5.** Turn the network off and look up Zoo → a plain message about the connection. Turn it on and try again → it works.
- [ ] **B6.** Load Bunny, then paste Zoo while it's still loading → only Zoo appears, with its own options.

## C. Downloading

- [ ] **C1.** Zoo with `Best (plays everywhere)` → the row goes through downloading, merging and converting to Done, and the MP4 is in Downloads, named `Me at the zoo [jNQXAC9IVRw].mp4`.
- [ ] **C2.** Open that file in the built-in Windows player and in VLC → picture and sound in both. In Explorer it has a cover image, title and channel.
- [ ] **C3.** Bunny with `Best (plays everywhere)` → a 4K MP4 whose sound stays in sync to the end.
- [ ] **C4.** Zoo with `Audio · MP3`, then `Audio · M4A (original quality)` → both play, and both have cover art.
- [ ] **C5.** Bunny at `720p` and `480p` → the files have those heights, and their sizes are close to what was announced.
- [ ] **C6.** Under `Advanced`, take only part of Bunny, from 1:00 to 1:20 → the preview picture follows the time you type, and the file is 20 seconds long and starts at the right place.
- [ ] **C7.** Zoo with English subtitles `In the video file` → VLC lists and shows them. Again as `Separate file` → an `.srt` sits next to the video.
- [ ] **C8.** Languages with another `Audio language` → the file speaks that language, and VLC lists its chapters.
- [ ] **C9.** HDR without `Keep HDR` → colours look normal on an ordinary screen.
- [ ] **C10.** Download Zoo twice the same way → the second file gets a number, and the first is untouched.
- [ ] **C11.** Choose a video that's live now and `Record` → `From now`. After 30 seconds press `Stop` → it finishes as Done and the file plays.

## D. Queue

- [ ] **D1.** Pause Bunny partway, then resume → it carries on from where it was, not from 0%.
- [ ] **D2.** Quit from the tray in the middle of Bunny, then start the app → the download is there as Paused, and `Resume` finishes it into a file that plays.
- [ ] **D3.** End the app in Task Manager in the middle of Bunny → no `ffmpeg` or second app process is left. Start it again → as in D2.
- [ ] **D4.** Cancel Bunny partway → it asks first, and no `.part` files stay in the folder.
- [ ] **D5.** Queue five videos → two run at once. Set `Downloads at once` to 3 → a third starts straight away.
- [ ] **D6.** Drag a waiting row to the top → it runs next. `Pause all`, `Resume all` and `Clear finished` do what they say.
- [ ] **D7.** While downloading, look at the taskbar button → it shows the progress.
- [ ] **D8.** Set the download folder to a nearly full drive (a small USB stick will do) and choose Bunny → it says there's not enough free space before anything is downloaded.

## E. Playlists and several links

- [ ] **E1.** Open the Channel link → a window fills with videos while it loads. `Select none`, tick three, and download them → three rows, and the files are in a folder named after the list.
- [ ] **E2.** Type in `Title contains…` and use `Longer than` → the list shrinks, and only ticked videos you can see are downloaded.
- [ ] **E3.** Drop a `.txt` file holding the Zoo, Bunny and Private links on the window → the first two can be ticked; the third is grey and says why.

## F. History

- [ ] **F1.** Finished downloads are listed newest first. Search for "zoo" → only those stay. `Open` and `Show in folder` work, the second with the file selected.
- [ ] **F2.** Move a downloaded file elsewhere → its entry says `File moved or deleted`, and `Download again` gets it back.
- [ ] **F3.** Remove an entry that has a separate subtitle file, with `Also move the files to the Recycle Bin` ticked → the video **and** the subtitles are in the Recycle Bin.

## G. Windows features and settings

- [ ] **G1.** Copy a YouTube link in a browser while the app is open → a small prompt offers to add it. Turn off `Offer to add YouTube links I copy` → no more prompts.
- [ ] **G2.** Close the window during a download → it moves to the tray and says so once. When the download ends, a notification appears, and clicking it opens the file.
- [ ] **G3.** Start the app a second time → the first window comes to the front, and there's no second copy in Task Manager.
- [ ] **G4.** In `Cookies`, choose Firefox and press `Check` → it finds your sign-in. The Age link now loads. Choose Chrome while it's open → a clear explanation of why that fails.
- [ ] **G5.** Set the download folder to one with spaces and non-English letters (`D:\Vidéos テスト`) and download Zoo → the file arrives there.
- [ ] **G6.** Press Ctrl+Shift+L → the log opens. `Copy diagnostics` and paste it into Notepad → your user name isn't in it.

## H. Crash reports

- [ ] **H1.** With crash reports off, quit the app and run the lines below, then start it → the log says the last session crashed, and **nothing** arrives in Sentry.
- [ ] **H2.** Turn on `Send crash reports`, quit, and do the same again → one `HardCrash` report arrives in Sentry within a minute. Open it: no user name, computer name, IP address or folder names.

  ```powershell
  $log = "$env:LOCALAPPDATA\GetThatVid\logs\crash.log"
  "Windows fatal exception: access violation`n`nCurrent thread 0x1 (most recent call first):`n  File `"C:\Users\$env:USERNAME\getthatvid\qa.py`", line 1 in qa_test" | Set-Content $log -Encoding utf8
  ```

## I. Updates and uninstall

- [ ] **I1.** From the previous release, update to this one → it shows what's new, pauses downloads, installs and restarts. Settings, queue and history are still there.
- [ ] **I2.** Start with the network off → the app opens normally, and the failed update check doesn't get in the way.
- [ ] **I2a.** `Settings` → `Updates` → choose `Nightly`, `Check now` → it names the version now in use. Look up a link and download it without restarting. `Go back to …` returns to the version before.
- [ ] **I3.** Uninstall and choose to keep your data, then reinstall → settings and history are back. Uninstall and choose to delete it → `%LOCALAPPDATA%\GetThatVid` is gone. Downloaded videos are never touched.

## Look and feel

Do this once in each of the four combinations, setting the scale in Windows' display settings and the look in the app:

| | 100% scale | 150% scale |
|---|---|---|
| Light | ☐ | ☐ |
| Dark | ☐ | ☐ |

Go through the main window (empty, and with a video in `Simple` and `Advanced`), the queue with a running, a paused, a failed and a finished row, the history, the playlist window, every settings tab, and the welcome window → all text is readable and not cut off, nothing overlaps, icons are sharp, and no part keeps the other look's colours. At 150%, repeat on a 1366×768 screen → every button can be reached.

## Before you sign off

- [ ] The latest [Nightly](../.github/workflows/nightly.yml) run passed, and its YouTube tests weren't all skipped.
- [ ] Every failed step has an issue, and none of them loses files, sends personal data or stops ordinary downloads.
