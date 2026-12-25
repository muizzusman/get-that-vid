# Software included in Get That Vid

Get That Vid is free software under the GNU General Public License, version 3 or later (`GetThatVid-LICENSE.txt`). Its source code is at <https://github.com/muizzusman/get-that-vid>.

The installed app also contains the programs and libraries below, each under its own licence. The full texts are in this folder.

| Software | Licence | Text | Source code |
|---|---|---|---|
| FFmpeg 9.1 (`bin\ffmpeg.exe`, `bin\ffprobe.exe` and the DLLs beside them), built by gyan.dev | GPL 3 | `ffmpeg-LICENSE.txt` | see below |
| Deno 2.9.10 (`bin\deno.exe`) | MIT | `deno-LICENSE.txt` | <https://github.com/denoland/deno/tree/v2.9.10> |
| Qt 6 and PySide6 | LGPL 3 | `LGPL-3.0.txt`, which adds to the GPL 3 in `GetThatVid-LICENSE.txt` | <https://download.qt.io/official_releases/> |
| Python | PSF License | `Python-LICENSE.txt` | <https://www.python.org/downloads/source/> |
| yt-dlp and the other Python packages | see each text | `<package>-LICENSE…` | <https://pypi.org/> |

Qt is in separate DLLs in `_internal\PySide6`, so you can replace it with your own build.

## FFmpeg source code

FFmpeg is used unchanged, as the build "9.1-full_build-shared" from <https://github.com/GyanD/codexffmpeg/releases/tag/9.1>.

- FFmpeg's source: <https://github.com/FFmpeg/FFmpeg/commit/74e4393595>
- `ffmpeg-README.txt` lists how it was configured and the exact version of every library in it, such as x264 and x265.

**Written offer.** For at least three years after you receive this copy of Get That Vid, anyone can ask for the complete corresponding source code of the FFmpeg build in it, including those libraries. You will get it for no more than the cost of sending it. Ask by opening an issue at <https://github.com/muizzusman/get-that-vid/issues>.
