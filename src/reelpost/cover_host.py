"""Serve the Instagram cover, and the video when needed, through a Cloudflare tunnel that runs only while posting.

Instagram downloads cover_url from its own servers, so a file on this machine
is not enough. The video is uploaded straight to Meta. It only goes through the
tunnel when Meta rejects that upload.
"""

from __future__ import annotations

import io
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from typing import NamedTuple
from urllib.parse import urlparse

import requests

from reelpost.errors import ReelpostError

_TUNNEL_URL = re.compile(r"https://[A-Za-z0-9-]+\.trycloudflare\.com")
_READY = b"reelpost"


def find_trycloudflare_url(text: str) -> str | None:
    match = _TUNNEL_URL.search(text)
    return match.group(0) if match else None


class PublicFiles(NamedTuple):
    cover_url: str | None = None
    video_url: str | None = None


def make_file_handler(files: dict[str, tuple[Path, str]]):
    """Serve each path in `files`, and /ready to tell whether the tunnel works."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            self._serve(write_body=True)

        def do_HEAD(self):  # noqa: N802
            self._serve(write_body=False)

        def _serve(self, write_body: bool) -> None:
            name = urlparse(self.path).path
            if name == "/ready":
                self._send(io.BytesIO(_READY), len(_READY), "text/plain", write_body)
            elif name in files:
                path, content_type = files[name]
                with path.open("rb") as handle:
                    self._send(handle, path.stat().st_size, content_type, write_body)
            else:
                self.send_error(404)

        def _send(self, handle, size: int, content_type: str, write_body: bool) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if write_body:
                try:
                    shutil.copyfileobj(handle, self.wfile, 1024 * 1024)
                except ConnectionError:
                    pass  # The other side stopped downloading.

        def log_message(self, fmt: str, *args) -> None:
            return

    return Handler


def start_file_server(files: dict[str, tuple[Path, str]]) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_file_handler(files))
    thread = threading.Thread(target=server.serve_forever, name="reelpost-files", daemon=True)
    thread.start()
    return server


@contextmanager
def public_files(
    *,
    cover: Path | None = None,
    video: Path | None = None,
    hostname: str | None = None,
    token: str | None = None,
    timeout: float = 45,
):
    """Yield public URLs for the files: on hostname through your own tunnel, or on a random trycloudflare.com name."""
    if bool(hostname) != bool(token):
        raise ReelpostError("Set both REELPOST_TUNNEL_HOSTNAME and REELPOST_TUNNEL_TOKEN, or neither.")
    files = {}
    if cover is not None:
        files["/cover.jpg"] = (cover, "image/jpeg")
    # Random, because your own hostname is not: nobody can guess the address of a video that is not public yet.
    video_name = f"/{secrets.token_hex(16)}{'' if video is None else video.suffix.lower()}"
    if video is not None:
        files[video_name] = (video, "video/quicktime" if video.suffix.lower() == ".mov" else "video/mp4")
    server = start_file_server(files)
    process = None
    try:
        local = f"http://127.0.0.1:{server.server_address[1]}"
        if hostname and token:
            process, base = start_named_tunnel(local, token), f"https://{hostname}"
        else:
            process, base = start_quick_tunnel(local, timeout=timeout)
        base = base.rstrip("/")
        urls = PublicFiles(
            cover_url=None if cover is None else base + "/cover.jpg",
            video_url=None if video is None else base + video_name,
        )
        if cover is not None:
            wait_until_reachable(urls.cover_url, cover.read_bytes(), process)
        else:
            wait_until_reachable(base + "/ready", _READY, process)
        yield urls
    finally:
        if process is not None:
            stop_process(process)
        server.shutdown()
        server.server_close()


def _find_cloudflared() -> str:
    binary = shutil.which("cloudflared")
    if not binary:
        raise ReelpostError(
            "Instagram has to download the file from a public URL, and cloudflared was not found. "
            "Install cloudflared, or pass --thumbnail-url with a public JPEG."
        )
    return binary


def start_named_tunnel(local_url: str, token: str) -> subprocess.Popen:
    return subprocess.Popen(
        [_find_cloudflared(), "tunnel", "--no-autoupdate", "run", "--url", local_url],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        # In the environment, not in the arguments, which other programs can read.
        env={**os.environ, "TUNNEL_TOKEN": token},
        start_new_session=True,
    )


def start_quick_tunnel(local_url: str, *, timeout: float = 45):
    binary = _find_cloudflared()
    process = subprocess.Popen(
        [binary, "tunnel", "--url", local_url, "--no-autoupdate"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        start_new_session=True,
    )
    try:
        url = read_tunnel_url(process, timeout)
    except Exception:
        stop_process(process)
        raise
    return process, url


def read_tunnel_url(process: subprocess.Popen, timeout: float) -> str:
    lines: Queue[str | None] = Queue()

    def reader() -> None:
        assert process.stdout is not None
        for line in process.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=reader, name="reelpost-cloudflared", daemon=True).start()
    collected: list[str] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        try:
            line = lines.get(timeout=max(0.1, min(0.5, remaining)))
        except Empty:
            if process.poll() is not None and lines.empty():
                break
            continue
        if line is None:
            break
        collected.append(line)
        found = find_trycloudflare_url(line)
        if found:
            return found
    text = "".join(collected)
    found = find_trycloudflare_url(text)
    if found:
        return found
    tail = text[-1000:].strip() or "no output"
    raise ReelpostError(
        "Could not open a temporary public URL for Instagram. "
        "Pass --thumbnail-url with a JPEG Meta can download. "
        f"cloudflared said: {tail}"
    )


def wait_until_reachable(
    url: str,
    expected: bytes,
    process: subprocess.Popen,
    *,
    timeout: float = 90,
    get=requests.get,
    sleep=time.sleep,
    now=time.monotonic,
) -> None:
    """Return once the file downloads from its public URL. cloudflared prints that URL before it works."""
    deadline = now() + timeout
    problem = "no answer"
    # A lookup made before the name exists is cached as missing for up to a minute, so do not ask at once.
    sleep(5)
    while process.poll() is None:
        try:
            response = get(url, timeout=10)
            if response.status_code == 200 and response.content == expected:
                return
            problem = f"HTTP {response.status_code}"
        except requests.RequestException as exc:
            problem = type(exc).__name__
        if now() >= deadline:
            break
        sleep(3)
    else:
        problem = "cloudflared stopped"
    raise ReelpostError(
        f"The temporary public URL for Instagram does not work ({problem}). "
        "Try again later, pass --thumbnail-url with a public JPEG, or publish without a thumbnail."
    )


def stop_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        # Windows has no process groups to signal, and terminate() is already a hard kill.
        process.terminate()
        process.wait(timeout=5)
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        process.wait(timeout=5)
