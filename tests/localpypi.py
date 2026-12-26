"""A local stand-in for PyPI, for the yt-dlp updater's tests (M7.1).

``repack()`` makes a wheel from the installed yt-dlp with another version
number, so a "new release" is a yt-dlp that really works.
"""

import hashlib
import io
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import metadata


def make_wheel(package: str, version: str, files: dict[str, bytes], requires: str = "") -> bytes:
    info = f"{package}-{version}.dist-info"
    meta = f"Metadata-Version: 2.4\nName: {package.replace('_', '-')}\nVersion: {version}\n"
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
        archive.writestr(f"{info}/METADATA", meta + requires)
        archive.writestr(f"{package}-{version}.data/data/share/man/x.1", "not needed")
    return data.getvalue()


def repack(package: str, version: str, changes: dict[str, bytes] | None = None) -> bytes:
    """The installed *package* as a wheel that says it is *version*."""
    dist = metadata.distribution(package.replace("_", "-"))
    files = {}
    for file in dist.files or []:
        if file.parts[0] == package and "__pycache__" not in file.parts:
            files[file.as_posix()] = file.locate().read_bytes()
    if package == "yt_dlp":
        old = f"__version__ = {dist.version!r}".encode()
        text = files["yt_dlp/version.py"]
        assert old in text
        files["yt_dlp/version.py"] = text.replace(old, f"__version__ = {version!r}".encode())
    ejs = metadata.version("yt-dlp-ejs")
    requires = f"Requires-Dist: yt-dlp-ejs=={ejs}; extra == 'default'\n"
    return make_wheel(package, version, files | (changes or {}),
                      requires if package == "yt_dlp" else "")  # fmt: skip


class LocalPyPI:
    def __init__(self):
        self.pages: dict[str, list[dict]] = {"yt-dlp": [], "yt-dlp-ejs": []}
        self.files: dict[str, bytes] = {}
        self.requests: list[str] = []
        pypi = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                pypi.requests.append(self.path)
                name = self.path.partition("?")[0].strip("/").rpartition("/")[2]
                if name in pypi.pages:
                    body = json.dumps({"files": pypi.pages[name]}).encode()
                elif name in pypi.files:
                    body = pypi.files[name]
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}/simple/"
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,), daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def add(self, package: str, version: str, wheel: bytes, **fields) -> None:
        filename = f"{package}-{version}-py3-none-any.whl"
        self.files[filename] = wheel
        self.pages[package.replace("_", "-")].append({
            "filename": filename,
            "url": f"{self.url}files/{filename}",
            "hashes": {"sha256": hashlib.sha256(wheel).hexdigest()},
            "requires-python": ">=3.10",
            "yanked": False,
            **fields,
        })  # fmt: skip

    def downloads(self) -> list[str]:
        return [r.rpartition("/")[2] for r in self.requests if r.endswith(".whl")]
