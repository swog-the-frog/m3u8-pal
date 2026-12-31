"""End-to-end smoke test with the real ffmpeg/ffprobe.

Skipped automatically when ffmpeg or ffprobe is not on PATH.
Generates a tiny HLS playlist locally (no network, no committed media),
then exercises download -> thumbnail -> file-back -> staged deletion.
"""

import json
import shutil
import subprocess
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe not on PATH",
)


class _QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):  # silence per-request logging
        pass


def _make_hls(directory):
    directory.mkdir(parents=True, exist_ok=True)
    playlist = directory / "index.m3u8"
    cmd = [
        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
        "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=3",
        "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
        "-shortest",
        "-f", "hls", "-hls_time", "1",
        "-hls_segment_filename", str(directory / "seg%03d.ts"),
        str(playlist),
    ]
    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    return playlist


def _probe(path):
    proc = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-show_entries", "stream=codec_name",
            "-of", "json", str(path),
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return json.loads(proc.stdout)


def test_real_hls_download_thumbnail_and_file_back(real_server, tmp_path):
    hls_dir = tmp_path / "hls"
    _make_hls(hls_dir)

    handler = partial(_QuietHandler, directory=str(hls_dir))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(
        target=lambda: httpd.serve_forever(poll_interval=0.05), daemon=True
    )
    thread.start()
    playlist_url = f"http://127.0.0.1:{httpd.server_address[1]}/index.m3u8"

    try:
        resp = real_server.client.post("/download", {"url": playlist_url})
        assert resp.status == 202, (resp.status, resp.body)
        job = real_server.client.wait_for_job(resp.json()["id"], timeout=60)
        assert job["status"] == "done", job

        staged = real_server.staging_dir / job["file"]
        assert staged.stat().st_size > 0

        probed = _probe(staged)
        duration = float(probed["format"]["duration"])
        assert 2.0 < duration < 5.0
        codecs = {s["codec_name"] for s in probed["streams"]}
        assert {"h264", "aac"} <= codecs

        resp = real_server.client.post("/thumbnail", {"url": playlist_url})
        assert resp.status == 200
        assert resp.headers.get("content-type") == "image/jpeg"
        assert resp.body.startswith(b"\xff\xd8")

        staged_bytes = staged.read_bytes()
        resp = real_server.client.get(f"/jobs/{job['id']}/file")
        assert resp.status == 200
        assert resp.body == staged_bytes
        # The handler unlinks after flushing; poll for the downloaded flag
        # rather than asserting deletion the instant the body arrives.
        deadline = time.time() + 5
        while time.time() < deadline:
            if real_server.client.get(f"/jobs/{job['id']}").json()["downloaded"]:
                break
            time.sleep(0.05)
        assert real_server.client.get(f"/jobs/{job['id']}").json()["downloaded"] is True
        assert not staged.exists()
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
