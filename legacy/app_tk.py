"""
YT Grabber - A Windows desktop GUI for downloading YouTube videos.
Uses yt-dlp as a hidden backend (no command line exposed to the user).

Run with:  python app.py
Build with: build.bat  (see README.md)
"""

import json
import os
import re
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from datetime import datetime

try:
    import yt_dlp
except ImportError:
    yt_dlp = None


# --------------------------------------------------------------------------- #
#  Video format / codec presets
# --------------------------------------------------------------------------- #

# vcodec_prefixes match the prefixes yt-dlp reports in a format's "vcodec"
# field (e.g. "avc1.640028" for H.264, "vp09.00.40.08" for VP9). encoder is
# the ffmpeg encoder used to transcode when nothing native matches.
VIDEO_FORMAT_PRESETS = {
    "Any (fastest, no conversion)": None,
    "H.264 (MP4)": {
        "container": "mp4", "vcodec_prefixes": ("avc1", "h264"),
        "encoder": "libx264", "encoder_args": ["-crf", "20", "-preset", "medium"],
    },
    "HEVC / H.265 (MP4)": {
        "container": "mp4", "vcodec_prefixes": ("hev1", "hvc1", "hevc"),
        "encoder": "libx265", "encoder_args": ["-crf", "24", "-preset", "medium"],
    },
    "VP9 (WebM)": {
        "container": "webm", "vcodec_prefixes": ("vp9", "vp09"),
        "encoder": "libvpx-vp9", "encoder_args": ["-b:v", "0", "-crf", "32"],
    },
    "AV1 (MP4)": {
        "container": "mp4", "vcodec_prefixes": ("av01", "av1"),
        "encoder": "libsvtav1", "encoder_args": ["-crf", "30", "-preset", "6"],
    },
}

# Audio codecs each target container accepts natively (and what to re-encode
# to when the downloaded audio isn't one of them). Without this, a plain
# "-c copy" remux either hard-fails (AAC can't live in WebM: "Only VP8 or VP9
# or AV1 video and Vorbis or Opus audio ... supported") or produces files
# that technically mux but won't play in most Windows players (Opus-in-MP4,
# which yt-dlp's merger happily hands over whenever the source streams don't
# share a native container).
CONTAINER_AUDIO_RULES = {
    "mp4": {
        "codecs": ("aac", "mp3", "ac3", "alac"),
        "encoder": "aac",
        "encoder_args": ["-b:a", "192k"],
    },
    "webm": {
        "codecs": ("opus", "vorbis"),
        "encoder": "libopus",
        "encoder_args": ["-b:a", "160k"],
    },
}

EnsureVideoFormatPP = None
FFmpegExtractAudioPP = None
FFmpegEmbedSubtitlePP = None

if yt_dlp is not None:
    from yt_dlp.postprocessor.ffmpeg import FFmpegPostProcessor
    from yt_dlp.postprocessor import get_postprocessor
    from yt_dlp.utils import PostProcessingError

    FFmpegExtractAudioPP = get_postprocessor("FFmpegExtractAudio")
    FFmpegEmbedSubtitlePP = get_postprocessor("FFmpegEmbedSubtitle")

    class EnsureVideoFormatPP(FFmpegPostProcessor):
        """Guarantee the final file is in the requested container+codec.

        yt-dlp's built-in FFmpegVideoConvertorPP only looks at file
        extensions: if the source is already "mp4" and you ask for "mp4"
        it does nothing at all, even if the codec inside isn't what you
        wanted (e.g. downloaded as H.264 but you asked for HEVC). This PP
        checks the actual vcodec yt-dlp reports and only pays the cost of
        a real re-encode when the codec genuinely doesn't match; if only
        the container is wrong it does a fast copy-remux instead.

        Audio is handled separately from video: streams are only copied
        when the source audio codec is natively supported by the target
        container (see CONTAINER_AUDIO_RULES); otherwise it's re-encoded
        with a container-appropriate encoder. Copying blindly produced
        either an ffmpeg failure (AAC into WebM) or a mux most Windows
        players refuse to play (Opus in MP4).

        ffmpeg_path is passed explicitly because yt-dlp resolves ffmpeg
        from PATH only — it does NOT look next to the app, so relying on
        self.executable breaks whenever the user dropped ffmpeg.exe beside
        the exe without editing PATH.
        """

        def __init__(self, downloader, container, vcodec_prefixes, encoder, encoder_args,
                     ffmpeg_path=None):
            super().__init__(downloader)
            self.container = container
            self.vcodec_prefixes = vcodec_prefixes
            self.encoder = encoder
            self.encoder_args = list(encoder_args or [])
            self.ffmpeg_path = ffmpeg_path

        def run(self, info):
            filepath = info["filepath"]
            source_ext = (info.get("ext") or "").lower()
            vcodec = (info.get("vcodec") or "").lower()
            acodec = (info.get("acodec") or "").lower()
            has_audio = bool(acodec) and acodec != "none"
            codec_ok = any(vcodec.startswith(p) for p in self.vcodec_prefixes)
            container_ok = source_ext == self.container

            if codec_ok and container_ok:
                self.to_screen(f"Already {self.container}/{vcodec.split('.')[0]}, no conversion needed")
                return [], info

            audio_rule = CONTAINER_AUDIO_RULES.get(self.container)
            audio_ok = (
                not has_audio or audio_rule is None
                or any(acodec.startswith(p) for p in audio_rule["codecs"])
            )

            base, _ = os.path.splitext(filepath)
            final_path = f"{base}.{self.container}"
            # Convert to a temp name first and swap at the end, so a failed
            # run never leaves a half-written file masquerading as output,
            # and success keeps the clean original filename instead of a
            # ".converted." variant.
            tmp_path = f"{base}.__conv__.{self.container}"

            opts = ["-map", "0:v:0", "-map", "0:a:0?"]
            if codec_ok and audio_ok:
                self.to_screen(f"Remuxing to {self.container} (codecs already OK)")
                opts += ["-c", "copy"]
                step_desc = "remux"
            else:
                if not codec_ok:
                    self.to_screen(f"Transcoding video to {self.encoder} ({self.container})")
                    opts += ["-c:v", self.encoder, *self.encoder_args]
                    step_desc = f"transcode to {self.encoder}"
                else:
                    self.to_screen(f"Copying video stream while converting to {self.container}")
                    opts += ["-c:v", "copy"]
                    step_desc = "remux"
                if has_audio:
                    if audio_ok:
                        opts += ["-c:a", "copy"]
                    else:
                        self.to_screen(
                            f"Re-encoding {acodec.split('.')[0]} audio to "
                            f"{audio_rule['encoder']} for {self.container}")
                        opts += ["-c:a", audio_rule["encoder"], *audio_rule["encoder_args"]]
                        step_desc += f" + audio to {audio_rule['encoder']}"
            if self.container == "mp4":
                opts = ["-movflags", "+faststart", *opts]

            cmd = [self.ffmpeg_path or self.executable or "ffmpeg",
                   "-y", "-hide_banner", "-i", filepath, *opts, tmp_path]
            self.write_debug("EnsureVideoFormatPP command: " + " ".join(cmd))
            try:
                proc = subprocess.run(
                    cmd, capture_output=True, text=True,
                    encoding="utf-8", errors="replace",
                    creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
                )
            except FileNotFoundError:
                raise PostProcessingError(
                    f"Could not run ffmpeg ({cmd[0]!r} not found) to {step_desc}."
                )

            if proc.returncode != 0:
                # yt-dlp's own run_ffmpeg() only surfaces ffmpeg's LAST
                # stderr line — for a failed encode that's almost always a
                # generic "Conversion failed!", with the actual reason
                # (missing encoder, incompatible codec/container, bad
                # filter, disk/permission error, etc.) a few lines above it
                # and silently discarded. Surface a real tail instead so
                # failures are actually diagnosable.
                stderr_lines = [ln for ln in proc.stderr.strip().splitlines() if ln.strip()]
                detail = "\n".join(stderr_lines[-8:]) if stderr_lines else "(ffmpeg produced no output)"
                raise PostProcessingError(
                    f"ffmpeg failed to {step_desc} (exit code {proc.returncode}):\n{detail}"
                )

            if os.path.abspath(final_path) != os.path.abspath(filepath):
                try:
                    os.remove(filepath)
                except OSError as exc:
                    raise PostProcessingError(f"Could not replace old file: {exc}")
            os.replace(tmp_path, final_path)
            info["filepath"] = final_path
            info["format"] = info["ext"] = self.container
            return [], info


# --------------------------------------------------------------------------- #
#  Config handling
# --------------------------------------------------------------------------- #

def _get_app_dir():
    """Directory the app's config/ffmpeg live next to.

    In a PyInstaller onefile build, __file__ resolves to the temporary
    _MEIPASS extraction dir, which is wiped after the process exits — so
    config.json would "save" successfully but vanish on the next run.
    sys.executable (the actual .exe path) is the correct anchor when frozen.
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = _get_app_dir()
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

DEFAULT_CONFIG = {
    "default_folder": os.path.join(os.path.expanduser("~"), "Downloads"),
    "dark_mode": True,
}


def load_config():
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            cfg = DEFAULT_CONFIG.copy()
            cfg.update(data)
            return cfg
        except Exception:
            pass
    return DEFAULT_CONFIG.copy()


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception:
        pass


# --------------------------------------------------------------------------- #
#  Themes
# --------------------------------------------------------------------------- #

LIGHT = {
    "bg": "#f4f4f6",
    "panel": "#ffffff",
    "fg": "#1a1a1a",
    "muted": "#666666",
    "accent": "#d64545",
    "accent_fg": "#ffffff",
    "entry_bg": "#ffffff",
    "border": "#d9d9dc",
    "tree_bg": "#ffffff",
    "tree_alt": "#f0f0f2",
}

DARK = {
    "bg": "#15161a",
    "panel": "#1e1f24",
    "fg": "#eaeaea",
    "muted": "#9a9aa2",
    "accent": "#e0483e",
    "accent_fg": "#ffffff",
    "entry_bg": "#2a2b31",
    "border": "#33343b",
    "tree_bg": "#1e1f24",
    "tree_alt": "#25262c",
}


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #

TIMESTAMP_RE = re.compile(r"^(\d{1,2}:)?\d{1,2}:\d{2}$")


def timestamp_to_seconds(ts):
    """Convert HH:MM:SS or MM:SS to seconds. Raises ValueError if invalid."""
    ts = ts.strip()
    if not TIMESTAMP_RE.match(ts):
        raise ValueError(f"Invalid timestamp: {ts}")
    parts = [int(p) for p in ts.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts
    return h * 3600 + m * 60 + s


def guess_aspect_ratio(width, height):
    if not width or not height:
        return None
    ratio = width / height
    candidates = {
        "16:9": 16 / 9,
        "9:16": 9 / 16,
        "4:3": 4 / 3,
        "1:1": 1.0,
        "21:9": 21 / 9,
    }
    best, best_diff = None, 0.05
    for label, val in candidates.items():
        diff = abs(ratio - val)
        if diff < best_diff:
            best, best_diff = label, diff
    return best or f"{round(ratio, 2)}:1"


def _resolve_ffmpeg():
    """Absolute path of the ffmpeg the app will use, or None.

    Checks APP_DIR first, then PATH. This exact path is handed to BOTH
    yt-dlp (via ydl_opts["ffmpeg_location"]) and EnsureVideoFormatPP:
    yt-dlp's own resolution is PATH-only — it never looks next to the
    executable — so without this, a user who drops ffmpeg.exe beside the
    app (as the README instructs) gets an app that claims ffmpeg is fine
    while yt-dlp silently skips merging every download.
    """
    import shutil
    exe_name = "ffmpeg.exe" if sys.platform == "win32" else "ffmpeg"
    local = os.path.join(APP_DIR, exe_name)
    if os.path.isfile(local):
        return local
    return shutil.which("ffmpeg")


def ffmpeg_available():
    return _resolve_ffmpeg() is not None


ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")


def make_progress_bar(percent, width=12):
    """Render a filled/empty block bar + percentage, e.g. '████░░░░ 45.1%'."""
    percent = max(0.0, min(100.0, percent))
    filled = round(width * percent / 100)
    bar = "█" * filled + "░" * (width - filled)
    return f"{bar} {percent:5.1f}%"


def human_size(num_bytes):
    if not num_bytes:
        return "?"
    for unit in ("B", "KB", "MB", "GB"):
        if num_bytes < 1024:
            return f"{num_bytes:.1f}{unit}"
        num_bytes /= 1024
    return f"{num_bytes:.1f}TB"


# --------------------------------------------------------------------------- #
#  Main Application
# --------------------------------------------------------------------------- #

class YTGrabberApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("YT Grabber")
        self.geometry("980x760")
        self.minsize(900, 700)

        self.cfg = load_config()
        self.theme = DARK if self.cfg.get("dark_mode", True) else LIGHT

        # State populated after "Fetch Info"
        self.current_info = None
        self.video_formats = []      # formats with video
        self.audio_formats = []      # audio-only formats
        self.subtitle_langs = {}     # display label -> (lang_code, is_auto)
        self.audio_track_langs = {}  # lang_code -> label (multi-dub)

        # Download queue / worker
        self.jobs = {}               # iid -> job dict
        self.worker_thread = None
        self.stop_flag = threading.Event()  # set to stop the queue after the current job

        self._build_menu()
        self._build_layout()
        self._apply_theme()

        if yt_dlp is None:
            messagebox.showwarning(
                "yt-dlp not found",
                "The yt-dlp package isn't installed.\n\n"
                "Install it with:  pip install yt-dlp",
            )

        self.ffmpeg_ok = ffmpeg_available()
        self._ffmpeg_exe = _resolve_ffmpeg()
        if not self.ffmpeg_ok:
            messagebox.showwarning(
                "ffmpeg not found",
                "ffmpeg wasn't found on your PATH or next to the app.\n\n"
                "Merging separate video+audio streams, embedding subtitles, "
                "clipping, and converting audio formats all require it.\n"
                "Plain single-file downloads will still work.\n\n"
                "See README.md for how to install it.",
            )

    # ------------------------------------------------------------------ #
    #  UI construction
    # ------------------------------------------------------------------ #

    def _build_menu(self):
        menubar = tk.Menu(self)
        settings_menu = tk.Menu(menubar, tearoff=0)

        self.dark_mode_var = tk.BooleanVar(value=self.cfg.get("dark_mode", True))
        settings_menu.add_checkbutton(
            label="Dark Mode",
            variable=self.dark_mode_var,
            command=self._toggle_dark_mode,
        )
        settings_menu.add_separator()
        settings_menu.add_command(label="Set Default Folder...", command=self._choose_default_folder)
        menubar.add_cascade(label="Settings", menu=settings_menu)
        self.config(menu=menubar)

    def _build_layout(self):
        outer = ttk.Frame(self, padding=12)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)

        # --- URL row ---------------------------------------------------- #
        url_frame = ttk.LabelFrame(outer, text="Video URL", padding=10)
        url_frame.pack(fill="x", pady=(0, 8))
        url_frame.columnconfigure(0, weight=1)

        self.url_var = tk.StringVar()
        url_entry = ttk.Entry(url_frame, textvariable=self.url_var, font=("Segoe UI", 10))
        url_entry.grid(row=0, column=0, sticky="ew", padx=(0, 8))

        ttk.Button(url_frame, text="Paste", command=self._paste_clipboard).grid(row=0, column=1, padx=2)
        self.fetch_btn = ttk.Button(url_frame, text="Fetch Info", command=self._on_fetch_info)
        self.fetch_btn.grid(row=0, column=2, padx=2)

        self.info_label = ttk.Label(url_frame, text="No video loaded yet.", foreground=self.theme["muted"])
        self.info_label.grid(row=1, column=0, columnspan=3, sticky="w", pady=(6, 0))

        # --- Options notebook-like grid ---------------------------------- #
        opts = ttk.Frame(outer)
        opts.pack(fill="x", pady=(0, 8))
        opts.columnconfigure((0, 1, 2), weight=1)

        # Video options
        video_box = ttk.LabelFrame(opts, text="Video", padding=10)
        video_box.grid(row=0, column=0, sticky="nsew", padx=(0, 6))

        self.resolution_var = tk.StringVar(value="Best available")
        self.framerate_var = tk.StringVar(value="Any")
        self.aspect_var = tk.StringVar(value="Any")
        self.video_format_var = tk.StringVar(value="H.264 (MP4)")

        self._labeled_combo(video_box, "Resolution", self.resolution_var, ["Best available"], row=0)
        self._labeled_combo(video_box, "Frame Rate", self.framerate_var, ["Any"], row=1)
        self._labeled_combo(video_box, "Aspect Ratio", self.aspect_var, ["Any"], row=2)
        self._labeled_combo(
            video_box, "Format", self.video_format_var,
            list(VIDEO_FORMAT_PRESETS.keys()), row=3,
        )

        self.video_only_enabled_var = tk.BooleanVar(value=False)
        self.video_only_check = ttk.Checkbutton(
            video_box, text="Download video only (no audio)", variable=self.video_only_enabled_var,
            command=self._toggle_video_only,
        )
        self.video_only_check.grid(row=4, column=0, columnspan=2, sticky="w", pady=(6, 2))

        # Audio options
        audio_box = ttk.LabelFrame(opts, text="Audio", padding=10)
        audio_box.grid(row=0, column=1, sticky="nsew", padx=6)

        self.audio_quality_var = tk.StringVar(value="Best")
        self.audio_format_var = tk.StringVar(value="Original")

        self._labeled_combo(audio_box, "Audio Quality", self.audio_quality_var, ["Best"], row=0)
        self._labeled_combo(
            audio_box, "Audio Format", self.audio_format_var,
            ["Original", "MP3", "M4A", "OPUS", "WAV"], row=1,
        )

        self.audio_track_enabled_var = tk.BooleanVar(value=False)
        self.audio_track_var = tk.StringVar(value="Default")
        self.audio_track_check = ttk.Checkbutton(
            audio_box, text="Download audio track only", variable=self.audio_track_enabled_var,
            command=self._toggle_audio_track,
        )
        self.audio_track_check.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 2))
        self._labeled_combo(audio_box, "Track / Language", self.audio_track_var, ["Default"], row=3)

        # "Audio only" and "Video only" are mutually exclusive: checking one
        # locks and clears the other's entire options box, since those
        # settings become meaningless once you're only downloading one side.
        self._video_option_widgets = [
            self._combo_resolution, self._combo_frame_rate, self._combo_aspect_ratio, self._combo_format,
        ]
        self._audio_option_widgets = [self._combo_audio_quality, self._combo_audio_format]
        self._apply_download_mode_lock()

        # Subtitles + Clip options
        sub_clip_box = ttk.LabelFrame(opts, text="Subtitles & Clip", padding=10)
        sub_clip_box.grid(row=0, column=2, sticky="nsew", padx=(6, 0))

        self.show_subs_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            sub_clip_box, text="Show available subtitles", variable=self.show_subs_var,
            command=self._toggle_subtitles,
        ).grid(row=0, column=0, sticky="w")

        self.sub_listbox = tk.Listbox(sub_clip_box, selectmode="multiple", height=4, exportselection=False)
        self.sub_listbox.grid(row=1, column=0, sticky="ew", pady=(2, 6))
        sub_clip_box.columnconfigure(0, weight=1)

        self.embed_subs_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            sub_clip_box, text="Embed subtitles in video", variable=self.embed_subs_var,
        ).grid(row=2, column=0, sticky="w", pady=(0, 8))

        ttk.Separator(sub_clip_box).grid(row=3, column=0, sticky="ew", pady=4)

        self.clip_enabled_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            sub_clip_box, text="Clip It (download a section only)", variable=self.clip_enabled_var,
            command=self._toggle_clip,
        ).grid(row=4, column=0, sticky="w")

        clip_row = ttk.Frame(sub_clip_box)
        clip_row.grid(row=5, column=0, sticky="ew", pady=(4, 0))
        ttk.Label(clip_row, text="Start").grid(row=0, column=0)
        self.clip_start_var = tk.StringVar(value="00:00:00")
        self.clip_start_entry = ttk.Entry(clip_row, textvariable=self.clip_start_var, width=10, state="disabled")
        self.clip_start_entry.grid(row=0, column=1, padx=(4, 10))
        ttk.Label(clip_row, text="End").grid(row=0, column=2)
        self.clip_end_var = tk.StringVar(value="00:00:30")
        self.clip_end_entry = ttk.Entry(clip_row, textvariable=self.clip_end_var, width=10, state="disabled")
        self.clip_end_entry.grid(row=0, column=3, padx=(4, 0))

        # --- Destination row --------------------------------------------- #
        dest_frame = ttk.LabelFrame(outer, text="Save To", padding=10)
        dest_frame.pack(fill="x", pady=(0, 8))
        dest_frame.columnconfigure(0, weight=1)

        self.folder_var = tk.StringVar(value=self.cfg.get("default_folder", DEFAULT_CONFIG["default_folder"]))
        ttk.Entry(dest_frame, textvariable=self.folder_var).grid(row=0, column=0, sticky="ew", padx=(0, 8))
        ttk.Button(dest_frame, text="Browse...", command=self._browse_folder).grid(row=0, column=1, padx=2)
        ttk.Button(dest_frame, text="Set as Default", command=self._set_as_default_folder).grid(row=0, column=2, padx=2)

        # --- Queue controls ------------------------------------------------ #
        queue_btns = ttk.Frame(outer)
        queue_btns.pack(fill="x", pady=(0, 4))
        ttk.Button(queue_btns, text="+ Add to Queue", command=self._add_to_queue).pack(side="left")
        self.start_btn = ttk.Button(queue_btns, text="▶ Start Downloads", command=self._start_downloads)
        self.start_btn.pack(side="left", padx=6)
        self.stop_btn = ttk.Button(queue_btns, text="■ Stop", command=self._stop_downloads, state="disabled")
        self.stop_btn.pack(side="left", padx=(0, 6))
        ttk.Button(queue_btns, text="Clear Finished", command=self._clear_finished).pack(side="left")
        ttk.Button(queue_btns, text="Open Folder", command=self._open_folder).pack(side="right")

        # --- Queue table ----------------------------------------------- #
        table_frame = ttk.Frame(outer)
        table_frame.pack(fill="both", expand=True, pady=(0, 8))

        columns = ("title", "type", "progress", "status")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", height=8)
        for col, label, w in (
            ("title", "Video", 340), ("type", "Type", 110),
            ("progress", "Progress", 170), ("status", "Status", 200),
        ):
            self.tree.heading(col, text=label)
            self.tree.column(col, width=w, anchor="w")
        self.tree.pack(fill="both", expand=True, side="left")

        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")

        # --- Log panel ---------------------------------------------------- #
        log_frame = ttk.LabelFrame(outer, text="Log", padding=6)
        log_frame.pack(fill="both", pady=(0, 0))
        self.log_text = tk.Text(log_frame, height=6, wrap="word", state="disabled", font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True)

    def _labeled_combo(self, parent, label, var, values, row):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3)
        combo = ttk.Combobox(parent, textvariable=var, values=values, state="readonly", width=18)
        combo.grid(row=row, column=1, sticky="ew", pady=3, padx=(6, 0))
        parent.columnconfigure(1, weight=1)
        # Stash combo widgets so we can repopulate them later
        setattr(self, f"_combo_{label.lower().replace(' ', '_').replace('/', '_')}", combo)
        return combo

    # ------------------------------------------------------------------ #
    #  Theme
    # ------------------------------------------------------------------ #

    def _apply_theme(self):
        t = self.theme
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass

        self.configure(bg=t["bg"])
        style.configure(".", background=t["bg"], foreground=t["fg"], fieldbackground=t["entry_bg"])
        style.configure("TFrame", background=t["bg"])
        style.configure("TLabelframe", background=t["bg"], foreground=t["fg"])
        style.configure("TLabelframe.Label", background=t["bg"], foreground=t["fg"])
        style.configure("TLabel", background=t["bg"], foreground=t["fg"])
        style.configure("TCheckbutton", background=t["bg"], foreground=t["fg"])
        style.configure("TButton", background=t["panel"], foreground=t["fg"], padding=6)
        style.map("TButton", background=[("active", t["accent"])], foreground=[("active", t["accent_fg"])])
        style.configure("TEntry", fieldbackground=t["entry_bg"], foreground=t["fg"])
        style.configure("TCombobox", fieldbackground=t["entry_bg"], foreground=t["fg"])
        style.configure(
            "Treeview", background=t["tree_bg"], fieldbackground=t["tree_bg"],
            foreground=t["fg"], rowheight=24, font=("Consolas", 9),
        )
        style.configure("Treeview.Heading", background=t["panel"], foreground=t["fg"])
        style.map("Treeview", background=[("selected", t["accent"])], foreground=[("selected", t["accent_fg"])])

        self.log_text.configure(bg=t["panel"], fg=t["fg"], insertbackground=t["fg"])
        self.sub_listbox.configure(
            bg=t["entry_bg"], fg=t["fg"], selectbackground=t["accent"], selectforeground=t["accent_fg"],
        )
        self.info_label.configure(foreground=t["muted"])

    def _toggle_dark_mode(self):
        self.cfg["dark_mode"] = self.dark_mode_var.get()
        self.theme = DARK if self.cfg["dark_mode"] else LIGHT
        save_config(self.cfg)
        self._apply_theme()

    # ------------------------------------------------------------------ #
    #  Folder handling
    # ------------------------------------------------------------------ #

    def _browse_folder(self):
        folder = filedialog.askdirectory(initialdir=self.folder_var.get() or os.path.expanduser("~"))
        if folder:
            self.folder_var.set(folder)

    def _set_as_default_folder(self):
        self.cfg["default_folder"] = self.folder_var.get()
        save_config(self.cfg)
        self._log(f"Default folder set to: {self.folder_var.get()}")

    def _choose_default_folder(self):
        folder = filedialog.askdirectory(initialdir=self.cfg.get("default_folder", os.path.expanduser("~")))
        if folder:
            self.cfg["default_folder"] = folder
            self.folder_var.set(folder)
            save_config(self.cfg)

    def _open_folder(self):
        folder = self.folder_var.get()
        if not os.path.isdir(folder):
            messagebox.showerror("Folder not found", f"'{folder}' doesn't exist.")
            return
        if sys.platform == "win32":
            os.startfile(folder)  # noqa: this app targets Windows
        elif sys.platform == "darwin":
            os.system(f'open "{folder}"')
        else:
            os.system(f'xdg-open "{folder}"')

    def _paste_clipboard(self):
        try:
            text = self.clipboard_get()
            self.url_var.set(text.strip())
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ #
    #  Toggle helpers
    # ------------------------------------------------------------------ #

    def _toggle_subtitles(self):
        if self.show_subs_var.get() and self.current_info:
            self._populate_subtitle_list()

    def _apply_download_mode_lock(self):
        """Grey out the Video box while audio-only is checked, and the
        Audio box while video-only is checked, since those settings don't
        apply to that kind of download."""
        audio_only = self.audio_track_enabled_var.get()
        video_only = self.video_only_enabled_var.get()

        for w in self._video_option_widgets:
            w.configure(state="disabled" if audio_only else "readonly")
        self.video_only_check.configure(state="disabled" if audio_only else "normal")

        for w in self._audio_option_widgets:
            w.configure(state="disabled" if video_only else "readonly")
        self.audio_track_check.configure(state="disabled" if video_only else "normal")

        # Track/Language applies whenever the download includes any audio
        # at all — i.e. everywhere except video-only mode.
        combo = getattr(self, "_combo_track___language", None)
        if combo:
            combo.configure(state="disabled" if video_only else "readonly")

    def _toggle_audio_track(self):
        if self.audio_track_enabled_var.get():
            self.video_only_enabled_var.set(False)
        self._apply_download_mode_lock()

    def _toggle_video_only(self):
        if self.video_only_enabled_var.get():
            self.audio_track_enabled_var.set(False)
        self._apply_download_mode_lock()

    def _toggle_clip(self):
        state = "normal" if self.clip_enabled_var.get() else "disabled"
        self.clip_start_entry.configure(state=state)
        self.clip_end_entry.configure(state=state)

    # ------------------------------------------------------------------ #
    #  Fetch info
    # ------------------------------------------------------------------ #

    def _on_fetch_info(self):
        url = self.url_var.get().strip()
        if not url:
            messagebox.showinfo("No URL", "Paste a YouTube link first.")
            return
        if yt_dlp is None:
            messagebox.showerror("Missing dependency", "yt-dlp isn't installed.")
            return

        self.fetch_btn.configure(state="disabled")
        self.info_label.configure(text="Fetching info...")
        threading.Thread(target=self._fetch_info_worker, args=(url,), daemon=True).start()

    def _fetch_info_worker(self, url):
        try:
            opts = {"quiet": True, "skip_download": True, "noplaylist": False, "no_color": True}
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            if "entries" in info:
                # yt-dlp gives a generator/list here; materialize it once so we can
                # both check emptiness and reuse it (info.get("entries") re-reading
                # a generator later would come back empty).
                info["entries"] = list(info["entries"])
                if not info["entries"]:
                    raise ValueError("This playlist has no videos (it may be empty, private, or unavailable).")
                # Playlist: the first entry is used for format probing later,
                # the whole info dict is kept for download.
                info["_is_playlist"] = True
            else:
                info["_is_playlist"] = False
            self.after(0, self._on_info_fetched, info, None)
        except Exception as exc:
            self.after(0, self._on_info_fetched, None, ANSI_ESCAPE_RE.sub("", str(exc)))

    def _on_info_fetched(self, info, error):
        self.fetch_btn.configure(state="normal")
        if error:
            self.info_label.configure(text=f"Error: {error}")
            self._log(f"Fetch failed: {error}")
            return

        self.current_info = info
        title = info.get("title", "Unknown title")
        duration = info.get("duration")
        duration_str = f"{duration // 60}:{duration % 60:02d}" if duration else "?"
        self.info_label.configure(text=f"{title}  •  {duration_str}")
        self._log(f"Loaded: {title}")

        formats = info.get("formats") or (info.get("entries", [{}])[0].get("formats", []) if info.get("_is_playlist") else [])
        self.video_formats = [f for f in formats if f.get("vcodec") not in (None, "none")]
        self.audio_formats = [f for f in formats if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")]

        self._populate_video_options()
        self._populate_audio_options()
        self._populate_audio_tracks()
        if self.show_subs_var.get():
            self._populate_subtitle_list()

    # ------------------------------------------------------------------ #
    #  Populate dropdowns from fetched formats
    # ------------------------------------------------------------------ #

    def _populate_video_options(self):
        heights = sorted({f["height"] for f in self.video_formats if f.get("height")}, reverse=True)
        res_values = ["Best available"] + [f"{h}p" for h in heights]
        self._combo_resolution.configure(values=res_values)
        self.resolution_var.set(res_values[0])

        fps_values = sorted({int(f["fps"]) for f in self.video_formats if f.get("fps")}, reverse=True)
        fr_values = ["Any"] + [f"{fps}fps" for fps in fps_values]
        self._combo_frame_rate.configure(values=fr_values)
        self.framerate_var.set("Any")

        ratios = set()
        for f in self.video_formats:
            r = guess_aspect_ratio(f.get("width"), f.get("height"))
            if r:
                ratios.add(r)
        ar_values = ["Any"] + sorted(ratios)
        self._combo_aspect_ratio.configure(values=ar_values)
        self.aspect_var.set("Any")

    def _populate_audio_options(self):
        abrs = sorted({round(f["abr"]) for f in self.audio_formats if f.get("abr")}, reverse=True)
        aq_values = ["Best"] + [f"{a}kbps" for a in abrs]
        self._combo_audio_quality.configure(values=aq_values)
        self.audio_quality_var.set("Best")
        # Audio format dropdown stays fixed (Original/MP3/M4A/OPUS/WAV) — set at build time.

    def _populate_audio_tracks(self):
        self.audio_track_langs = {}
        all_formats = self.video_formats + self.audio_formats
        for f in all_formats:
            lang = f.get("language")
            note = f.get("format_note", "") or ""
            if lang and (f.get("acodec") not in (None, "none")):
                label = f"{lang}" + (f" ({note})" if note and note.lower() != lang.lower() else "")
                self.audio_track_langs[lang] = label
        values = ["Default"] + sorted(self.audio_track_langs.values())
        combo = getattr(self, "_combo_track___language", None)
        if combo:
            combo.configure(values=values)
        self.audio_track_var.set("Default")

    def _populate_subtitle_list(self):
        self.sub_listbox.delete(0, "end")
        # display label -> (real lang_code, is_auto). Storing the code
        # explicitly (rather than stripping " (auto)" off the label later)
        # matters because auto-caption lang codes don't always match the
        # manual-subtitle code for the "same" language (e.g. regional
        # variants/auto-translations yt-dlp exposes only on one side).
        self.subtitle_langs = {}
        entries = []  # (display_label, lang_code, is_auto)
        if self.current_info:
            manual = self.current_info.get("subtitles") or {}
            auto = self.current_info.get("automatic_captions") or {}
            for lang in manual:
                entries.append((lang, lang, False))
            for lang in auto:
                entries.append((f"{lang} (auto)", lang, True))
        if not entries:
            self.sub_listbox.insert("end", "No subtitles available")
            return
        for label, lang_code, is_auto in sorted(entries, key=lambda e: e[0]):
            self.subtitle_langs[label] = (lang_code, is_auto)
            self.sub_listbox.insert("end", label)

    # ------------------------------------------------------------------ #
    #  Build yt-dlp options from current UI state
    # ------------------------------------------------------------------ #

    def _selected_subtitle_langs(self):
        """Returns (manual_lang_codes, auto_lang_codes)."""
        manual, auto = [], []
        for i in self.sub_listbox.curselection():
            text = self.sub_listbox.get(i)
            entry = self.subtitle_langs.get(text)
            if not entry:
                continue
            lang_code, is_auto = entry
            (auto if is_auto else manual).append(lang_code)
        return manual, auto

    def _matching_format_ids(self, aspect_ratio=None, vcodec_prefixes=None):
        """format_ids matching the given filters, best quality first.

        yt-dlp's format-selector syntax only supports comparing a single
        numeric field against a literal (e.g. height<=1080); it has no way
        to express width/height as a ratio, or "starts with" matching on
        vcodec. So instead of a filter expression, we resolve the selection
        against the formats we already fetched for this exact video and
        hand yt-dlp explicit format_ids.
        """
        matches = []
        for f in self.video_formats:
            if aspect_ratio and guess_aspect_ratio(f.get("width"), f.get("height")) != aspect_ratio:
                continue
            if vcodec_prefixes:
                vcodec = (f.get("vcodec") or "").lower()
                if not any(vcodec.startswith(p) for p in vcodec_prefixes):
                    continue
            fid = f.get("format_id")
            if fid:
                matches.append((f.get("height") or 0, f.get("fps") or 0, fid))
        matches.sort(reverse=True)
        return [fid for _, _, fid in matches]

    def _build_video_selector_alternatives(self, filter_suffix):
        """Best-first list of bestvideo[...] alternatives honoring aspect
        ratio and video-format/codec preference, degrading gracefully when
        nothing natively matches (the codec then gets forced by
        EnsureVideoFormatPP after download instead). Returned as a LIST,
        not a joined selector string — see _build_format_selector for why
        that matters."""
        ar = self.aspect_var.get()
        ar = None if ar == "Any" else ar
        preset = VIDEO_FORMAT_PRESETS.get(self.video_format_var.get())
        vcodec_prefixes = preset["vcodec_prefixes"] if preset else None

        # Preference tiers, best first: both constraints, then codec alone,
        # then aspect ratio alone. Formats already seen in an earlier tier
        # aren't repeated in a later one.
        tiers = []
        if ar and vcodec_prefixes:
            tiers.append(self._matching_format_ids(ar, vcodec_prefixes))
        if vcodec_prefixes:
            tiers.append(self._matching_format_ids(None, vcodec_prefixes))
        if ar:
            tiers.append(self._matching_format_ids(ar, None))

        ordered_ids, seen = [], set()
        for ids in tiers:
            for fid in ids:
                if fid not in seen:
                    seen.add(fid)
                    ordered_ids.append(fid)

        alts = [f"bestvideo[format_id='{fid}']{filter_suffix}" for fid in ordered_ids]
        # Same ids again without the resolution/fps filters — aspect ratio
        # and codec preference win over resolution/fps if they conflict.
        alts += [f"bestvideo[format_id='{fid}']" for fid in ordered_ids]
        alts.append(f"bestvideo{filter_suffix}")
        alts.append("bestvideo")
        return alts

    def _audio_selector(self):
        """Build the bestaudio[...] selector honoring Audio Quality and the
        Track/Language pick. Shared by both the audio-only download path and
        the combined video+audio merge, so neither setting is silently
        ignored depending on which mode you're in."""
        filters = []
        aq = self.audio_quality_var.get()
        if aq != "Best":
            kbps = aq.replace("kbps", "")
            filters.append(f"abr<={kbps}")
        filter_suffix = ("[" + "][".join(filters) + "]") if filters else ""

        lang_code = None
        if self.audio_track_var.get() != "Default":
            lang_label = self.audio_track_var.get()
            lang_code = next((c for c, l in self.audio_track_langs.items() if l == lang_label), None)

        if lang_code:
            # Quoted for the same reason as format_id: yt-dlp parses a
            # purely-numeric filter value as a NUMBER, but language codes
            # (and format_ids) are stored as strings, so an unquoted
            # all-digit code would silently never match.
            return f"bestaudio[language='{lang_code}']{filter_suffix}/bestaudio{filter_suffix}/bestaudio"
        return f"bestaudio{filter_suffix}"

    def _build_format_selector(self):
        # Audio-only download (checkbox in the Audio box)
        if self.audio_track_enabled_var.get():
            return f"{self._audio_selector()}/bestaudio"

        # Video selector base (used for both "video only" and combined modes)
        filters = []
        res = self.resolution_var.get()
        if res != "Best available":
            filters.append(f"height<={res.rstrip('p')}")
        fr = self.framerate_var.get()
        if fr != "Any":
            filters.append(f"fps<={fr.rstrip('fps')}")
        filter_suffix = ("[" + "][".join(filters) + "]") if filters else ""

        video_alts = self._build_video_selector_alternatives(filter_suffix)

        # Video-only download (checkbox in the Video box) — no audio at all.
        if self.video_only_enabled_var.get():
            return "/".join(video_alts)

        # Combined video+audio: merge audio onto EVERY alternative
        # individually, not appended once at the end. yt-dlp's "+" binds
        # only to the single atom immediately before it, so a string like
        # "V1/V2/V3+bestaudio" merges audio with V3 alone — V1 and V2 stay
        # video-only selectors. Since yt-dlp's "/" picks the FIRST
        # alternative that resolves, and V1/V2 usually resolve fine on
        # their own, this used to silently produce video with no audio at
        # all whenever V1 or V2 succeeded before the merge was ever reached.
        #
        # The audio selector can itself contain a "/" fallback chain (e.g.
        # when a language track is picked, falling back to any language).
        # That has to be wrapped in parentheses before merging: without
        # parens, "+" only binds the FIRST atom after it, so everything past
        # that inner "/" would leak out as unmerged, audio-only alternatives
        # — and if an earlier video tier fails to resolve, yt-dlp would pick
        # one of those leaked audio-only alternatives before ever trying the
        # next video tier, producing an audio-only download.
        audio_sel = self._audio_selector()
        audio_atom = f"({audio_sel})" if "/" in audio_sel else audio_sel

        merged = [f"{v}+{audio_atom}" for v in video_alts]
        return "/".join(merged) + "/best"

    def _build_postprocessors(self, job, downloader):
        """Returns a list of PostProcessor INSTANCES, in the exact order
        they should run. We build these manually (via ydl.add_post_processor
        later) rather than the declarative ydl_opts['postprocessors'] list,
        because that list's ordering can't be trusted against a custom PP:
        subtitle embedding has to happen AFTER any video transcode, or the
        transcode step (which only copies video+audio streams) would drop
        the embedded subtitles again."""
        pps = []
        # Only strip to audio-only output for jobs that ARE audio-only
        # downloads. Previously this checked the live checkbox/dropdown
        # state instead of the job's own recorded type, so a video job
        # queued while "audio track only" was checked (or while the audio
        # format dropdown was left on MP3/etc from an earlier audio job)
        # would silently lose its video track at download time.
        if job["is_audio_only"] and job["audio_format"] != "Original":
            pps.append(FFmpegExtractAudioPP(
                downloader, preferredcodec=job["audio_format"].lower(), preferredquality="0",
            ))

        if not job["is_audio_only"]:
            preset = VIDEO_FORMAT_PRESETS.get(job["video_format"])
            if preset:
                pps.append(EnsureVideoFormatPP(
                    downloader, container=preset["container"], vcodec_prefixes=preset["vcodec_prefixes"],
                    encoder=preset["encoder"], encoder_args=preset["encoder_args"],
                    ffmpeg_path=self._ffmpeg_exe,
                ))

        if job["embed_subs"]:
            pps.append(FFmpegEmbedSubtitlePP(downloader))

        return pps

    # ------------------------------------------------------------------ #
    #  Queue management
    # ------------------------------------------------------------------ #

    def _add_to_queue(self):
        url = self.url_var.get().strip()
        if not url:
            messagebox.showinfo("No URL", "Paste a YouTube link first.")
            return

        title = self.current_info.get("title", url) if self.current_info else url
        is_audio_only = self.audio_track_enabled_var.get()
        is_video_only = self.video_only_enabled_var.get()
        is_clip = self.clip_enabled_var.get()
        if is_clip:
            job_type = "Clip"
        elif is_audio_only:
            job_type = "Audio"
        elif is_video_only:
            job_type = "Video only"
        else:
            job_type = "Video"

        clip_range = None
        if is_clip:
            try:
                start_s = timestamp_to_seconds(self.clip_start_var.get())
                end_s = timestamp_to_seconds(self.clip_end_var.get())
                if end_s <= start_s:
                    raise ValueError("End must be after start")
                clip_range = (start_s, end_s)
            except ValueError as exc:
                messagebox.showerror("Invalid timestamps", str(exc))
                return

        job = {
            "url": url,
            "title": title,
            "type": job_type,
            "is_audio_only": is_audio_only,
            "is_video_only": is_video_only,
            "video_format": self.video_format_var.get(),
            "folder": self.folder_var.get(),
            "format_selector": self._build_format_selector(),
            "audio_format": self.audio_format_var.get(),
            # (manual_lang_codes, auto_lang_codes)
            "subtitle_langs": self._selected_subtitle_langs() if self.show_subs_var.get() else ([], []),
            "embed_subs": self.embed_subs_var.get(),
            "clip_range": clip_range,
            "status": "Queued",
        }

        iid = self.tree.insert("", "end", values=(title, job_type, make_progress_bar(0), "Queued"))
        self.jobs[iid] = job
        self._log(f"Added to queue: {title} [{job_type}]")

    def _clear_finished(self):
        for iid in list(self.jobs.keys()):
            if self.jobs[iid]["status"] in ("Done", "Error"):
                self.tree.delete(iid)
                del self.jobs[iid]

    # ------------------------------------------------------------------ #
    #  Downloading
    # ------------------------------------------------------------------ #

    def _start_downloads(self):
        if yt_dlp is None:
            messagebox.showerror("Missing dependency", "yt-dlp isn't installed.")
            return
        if self.worker_thread and self.worker_thread.is_alive():
            messagebox.showinfo("Already running", "Downloads are already in progress.")
            return
        pending = [iid for iid, job in self.jobs.items() if job["status"] == "Queued"]
        if not pending:
            messagebox.showinfo("Queue empty", "Add something to the queue first.")
            return

        self.stop_flag.clear()
        self.start_btn.configure(state="disabled")
        self.stop_btn.configure(state="normal")
        self.worker_thread = threading.Thread(target=self._download_worker, args=(pending,), daemon=True)
        self.worker_thread.start()

    def _stop_downloads(self):
        self.stop_flag.set()
        self.stop_btn.configure(state="disabled")
        self._log("Stopping after the current download finishes...")

    def _download_worker(self, iids):
        for iid in iids:
            if self.stop_flag.is_set():
                self.after(0, lambda iid=iid: self._set_job_status(iid, status="Cancelled"))
                continue
            job = self.jobs.get(iid)
            if not job:
                continue
            self.after(0, lambda iid=iid: self._set_job_status(iid, status="Downloading..."))
            try:
                self._run_single_download(iid, job)
                self.after(0, lambda iid=iid: self._set_job_status(iid, status="Done", progress=make_progress_bar(100)))
            except Exception as exc:
                clean_msg = ANSI_ESCAPE_RE.sub("", str(exc)).strip()
                lines = clean_msg.splitlines() or ["Unknown error"]
                short_status = f"Error: {lines[0]}" + (" (see log for details)" if len(lines) > 1 else "")
                self.after(0, lambda iid=iid, s=short_status: self._set_job_status(iid, status=s))
                self.after(0, lambda job=job, clean_msg=clean_msg: self._log(
                    f"Download failed for {job['title']}:\n{clean_msg}",
                ))
        self.stop_flag.clear()
        self.after(0, lambda: self.start_btn.configure(state="normal"))
        self.after(0, lambda: self.stop_btn.configure(state="disabled"))

    def _job_needs_ffmpeg(self, job):
        manual_subs, auto_subs = job["subtitle_langs"]
        return (
            "+" in job["format_selector"]           # separate video+audio streams to merge
            or job["embed_subs"]
            or job["clip_range"] is not None
            or (job["is_audio_only"] and job["audio_format"] != "Original")
            or (not job["is_audio_only"] and VIDEO_FORMAT_PRESETS.get(job["video_format"]) is not None)
            or bool(manual_subs or auto_subs)
        )

    def _run_single_download(self, iid, job):
        if self._job_needs_ffmpeg(job) and not self.ffmpeg_ok:
            raise RuntimeError(
                "This download needs ffmpeg (merging/embedding/clipping/converting), "
                "but ffmpeg isn't installed or next to the app. See README.md."
            )
        os.makedirs(job["folder"], exist_ok=True)
        outtmpl = os.path.join(job["folder"], "%(title)s.%(ext)s")

        ydl_opts = {
            "format": job["format_selector"],
            "outtmpl": outtmpl,
            "quiet": True,
            "no_color": True,
            "noprogress": True,
            "progress_hooks": [lambda d, iid=iid: self._progress_hook(iid, d)],
        }
        # Pin yt-dlp (its merger, subtitle embedder, audio extractor and
        # fixups all resolve ffmpeg independently) to the exact binary the
        # app found. Only set it when it's a real file next to the app:
        # a bogus ffmpeg_location makes yt-dlp disable ffmpeg entirely.
        if self._ffmpeg_exe and os.path.isfile(self._ffmpeg_exe) \
                and os.path.dirname(os.path.abspath(self._ffmpeg_exe)) == APP_DIR:
            ydl_opts["ffmpeg_location"] = self._ffmpeg_exe

        manual_subs, auto_subs = job["subtitle_langs"]
        if manual_subs or auto_subs:
            # subtitleslangs filters candidates for BOTH writesubtitles and
            # writeautomaticsub, so the combined lang list is safe to share.
            ydl_opts["subtitleslangs"] = sorted(set(manual_subs) | set(auto_subs))
            if manual_subs:
                ydl_opts["writesubtitles"] = True
            if auto_subs:
                ydl_opts["writeautomaticsub"] = True

        if job["clip_range"]:
            start_s, end_s = job["clip_range"]
            ydl_opts["download_ranges"] = yt_dlp.utils.download_range_func(None, [(start_s, end_s)])
            ydl_opts["force_keyframes_at_cuts"] = True

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            # Added explicitly (not via ydl_opts["postprocessors"]) so the
            # order is guaranteed: extract-audio, then enforce video
            # codec/container, then embed subtitles last — embedding before
            # a video transcode would have the transcode step silently drop
            # the subtitle track again.
            for pp in self._build_postprocessors(job, ydl):
                ydl.add_post_processor(pp)
            ydl.download([job["url"]])

    def _progress_hook(self, iid, d):
        if d.get("status") == "downloading":
            bar = make_progress_bar(self._extract_percent(d))
            self.after(0, lambda: self._set_job_status(iid, progress=bar, status="Downloading..."))
        elif d.get("status") == "finished":
            self.after(0, lambda: self._set_job_status(iid, progress=make_progress_bar(100), status="Processing..."))

    @staticmethod
    def _extract_percent(d):
        downloaded = d.get("downloaded_bytes") or 0
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        if total:
            return downloaded / total * 100
        # Total size unknown (e.g. some live/DASH streams) — fall back to
        # yt-dlp's own percent string, stripped of its ANSI color codes
        # (those codes are meant for a terminal, not a GUI label, which is
        # why the progress column used to show garbled escape-sequence text).
        raw = ANSI_ESCAPE_RE.sub("", d.get("_percent_str", "0%")).strip().rstrip("%")
        try:
            return float(raw)
        except ValueError:
            return 0.0

    def _set_job_status(self, iid, status=None, progress=None):
        job = self.jobs.get(iid)
        if not job:
            return
        if status is not None:
            job["status"] = status
        try:
            current = self.tree.item(iid, "values")
            new_progress = progress if progress is not None else current[2]
            new_status = status if status is not None else current[3]
            self.tree.item(iid, values=(current[0], current[1], new_progress, new_status))
        except tk.TclError:
            pass

    # ------------------------------------------------------------------ #
    #  Logging
    # ------------------------------------------------------------------ #

    def _log(self, message):
        timestamp = datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{timestamp}] {message}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")


def main():
    app = YTGrabberApp()
    app.mainloop()


if __name__ == "__main__":
    main()
