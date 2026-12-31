#!/usr/bin/env python3
"""Tiny local companion: ffmpeg-downloads a playlist to a staged MP4,
serves thumbnails, and hands finished files back to the extension.

Local sandbox only: no auth, no URL allowlists (see plan assumptions).
"""

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import threading
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urljoin, urlparse, urlunsplit
from urllib.request import Request, urlopen

JOBS = {}            # id -> job dict (internal keys are prefixed with "_")
THUMB_CACHE = {}     # sha256(url) hex -> JPEG bytes
LOCK = threading.Lock()
OUTPUT_DIR = Path.home() / "Videos" / "X"


def _set_job(job_id, **fields):
    with LOCK:
        JOBS[job_id].update(fields)


def _public_job(job):
    return {
        "id": job["id"],
        "status": job["status"],
        "url": job["url"],
        "file": job["file"],
        "error": job["error"],
        "downloaded": job["downloaded"],
    }


_PLAYLIST_ATTRS_RE = re.compile(r'([A-Za-z0-9-]+)=("[^"]*"|[^,]*)')


def _parse_playlist_attrs(text):
    attrs = {}
    for key, value in _PLAYLIST_ATTRS_RE.findall(text):
        if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
            value = value[1:-1]
        attrs[key.upper()] = value.strip()
    return attrs


def _int_attr(attrs, *keys):
    for key in keys:
        try:
            return int(attrs[key])
        except (KeyError, TypeError, ValueError):
            continue
    return 0


def _rendition_score(attrs):
    """Rank audio renditions: explicit BANDWIDTH, else trailing number
    in GROUP-ID/NAME (X uses groups like "audio-128000")."""
    bandwidth = _int_attr(attrs, "BANDWIDTH")
    if bandwidth:
        return bandwidth
    best = 0
    for key in ("GROUP-ID", "NAME"):
        match = re.search(r"(\d+)$", attrs.get(key, ""))
        if match:
            best = max(best, int(match.group(1)))
    return best


def _resolve_url(base_url, uri):
    resolved = urljoin(base_url, uri)
    parsed = urlparse(resolved)
    base_query = urlparse(base_url).query
    if not parsed.query and base_query:
        # Rendition URIs are usually unsigned paths; carry over the
        # master's signed query (e.g. X's tag/tp parameters).
        resolved = urlunsplit(
            (parsed.scheme, parsed.netloc, parsed.path, base_query, parsed.fragment)
        )
    return resolved


def _fetch_playlist_text(url):
    request = Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=15) as resp:
        data = resp.read(2_000_001)
    if len(data) > 2_000_000:
        raise ValueError("playlist is larger than 2 MB")
    return data.decode("utf-8", "replace")


def _resolve_download_inputs(url):
    """Return ffmpeg input URLs for a download URL.

    Master playlists resolve to [best variant, best audio rendition]
    (audio as a separate input -- the variant playlist is video-only on
    X). Anything else (media playlists, direct files, fetch/parse
    failures) falls back to [url] unchanged.
    """
    if not urlparse(url).path.lower().endswith(".m3u8"):
        return [url]
    try:
        lines = _fetch_playlist_text(url).splitlines()
    except Exception:
        return [url]

    audio_by_group = {}
    variants = []
    for index, raw_line in enumerate(lines):
        line = raw_line.strip()
        if line.startswith("#EXT-X-MEDIA:"):
            attrs = _parse_playlist_attrs(line[len("#EXT-X-MEDIA:"):])
            if attrs.get("TYPE", "").upper() == "AUDIO" and attrs.get("URI"):
                group = attrs.get("GROUP-ID", "")
                audio_by_group.setdefault(group, []).append(attrs)
        elif line.startswith("#EXT-X-STREAM-INF:"):
            attrs = _parse_playlist_attrs(line[len("#EXT-X-STREAM-INF:"):])
            uri = ""
            for following in lines[index + 1:]:
                following = following.strip()
                if not following:
                    continue
                if following.startswith("#"):
                    break
                uri = following
                break
            if uri:
                bandwidth = _int_attr(attrs, "BANDWIDTH", "AVERAGE-BANDWIDTH")
                variants.append((bandwidth, uri, attrs))

    if not variants:
        return [url]

    _, variant_uri, variant_attrs = max(variants, key=lambda item: item[0])
    video_url = _resolve_url(url, variant_uri)

    candidates = audio_by_group.get(variant_attrs.get("AUDIO", ""), [])
    if not candidates:
        return [video_url]
    audio_attrs = max(candidates, key=_rendition_score)
    return [video_url, _resolve_url(url, audio_attrs["URI"])]


def _job_field(job_id, field, default=None):
    with LOCK:
        job = JOBS.get(job_id)
        return job.get(field, default) if job else default


def _discard_job_files(job):
    path = job.get("_path")
    if not path:
        return
    path.unlink(missing_ok=True)
    path.with_name(path.stem + ".part.mp4").unlink(missing_ok=True)


def _cancel_job(job_id):
    """Cancel a job so no video remains on the companion.

    Running jobs are terminated (their worker deletes partial files);
    finished-but-not-yet-retrieved jobs have their staged file deleted
    here. Already-failed/downloaded jobs just have any leftovers swept.
    Returns (http_status, response_dict).
    """
    proc = None
    with LOCK:
        job = JOBS.get(job_id)
        if job is None:
            return 404, {"error": "unknown job"}
        status = job["status"]
        proc = job.get("_proc")
        if status == "running":
            job["_cancel_requested"] = True
        elif status == "done" and not job["downloaded"]:
            job["_cancel_requested"] = True
            _discard_job_files(job)
            job["status"] = "cancelled"
            job["file"] = None
            job["error"] = "cancelled by user"
        else:
            _discard_job_files(job)
        view = _public_job(job)

    if proc is not None and status == "running":
        try:
            proc.terminate()
        except (ProcessLookupError, OSError):
            pass
    return (202 if status == "running" else 200), view


def _run_download(job_id, url, tmp_path, final_path):
    try:
        inputs = _resolve_download_inputs(url)
    except Exception:
        inputs = [url]

    if _job_field(job_id, "_cancel_requested", False):
        tmp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        _set_job(job_id, status="cancelled", error="cancelled by user", file=None)
        return

    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y"]
    for input_url in inputs:
        command.extend(["-i", input_url])
    if len(inputs) > 1:
        command.extend(["-map", "0:v:0", "-map", "1:a:0"])
    command.extend(["-c", "copy", "-f", "mp4", str(tmp_path)])

    try:
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except FileNotFoundError:
        _set_job(job_id, status="failed", error="ffmpeg not found on the server PATH")
        return
    except Exception as exc:  # keep the job from hanging in "running"
        _set_job(job_id, status="failed", error=str(exc))
        return

    _set_job(job_id, _proc=proc)
    if _job_field(job_id, "_cancel_requested", False):
        proc.terminate()
    try:
        _stdout, stderr = proc.communicate()
    except Exception as exc:
        if _job_field(job_id, "_cancel_requested", False):
            tmp_path.unlink(missing_ok=True)
            final_path.unlink(missing_ok=True)
            _set_job(job_id, status="cancelled", error="cancelled by user", file=None)
        else:
            _set_job(job_id, status="failed", error=str(exc))
        return
    finally:
        _set_job(job_id, _proc=None)

    if _job_field(job_id, "_cancel_requested", False):
        tmp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        _set_job(job_id, status="cancelled", error="cancelled by user", file=None)
        return

    if proc.returncode != 0:
        tmp_path.unlink(missing_ok=True)
        error = (stderr or "").strip()[-2000:] or f"ffmpeg exited {proc.returncode}"
        _set_job(job_id, status="failed", error=error)
        return

    tmp_path.replace(final_path)
    _set_job(job_id, status="done", file=final_path.name)


def _generate_thumbnail(url):
    """Return JPEG bytes for one frame of the playlist, or raise RuntimeError."""
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    with LOCK:
        cached = THUMB_CACHE.get(key)
    if cached:
        return cached

    last_error = "could not generate thumbnail"
    for seek in ("5", "0"):
        try:
            # -ss after -i (output seek): input-seeking a master playlist
            # with separate audio renditions can produce no video frames.
            proc = subprocess.run(
                ["ffmpeg", "-hide_banner", "-loglevel", "error",
                 "-i", url, "-ss", seek,
                 "-frames:v", "1", "-vf", "scale=320:-2",
                 "-q:v", "3", "-f", "image2", "pipe:1"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=30,
            )
        except FileNotFoundError:
            raise RuntimeError("ffmpeg not found on the server PATH") from None
        except subprocess.TimeoutExpired:
            last_error = "thumbnail generation timed out"
            continue
        if proc.returncode == 0 and proc.stdout.startswith(b"\xff\xd8"):
            with LOCK:
                THUMB_CACHE[key] = proc.stdout
            return proc.stdout
        if proc.stderr:
            last_error = proc.stderr.decode("utf-8", "replace").strip()[-2000:]

    raise RuntimeError(last_error)


class Handler(BaseHTTPRequestHandler):
    server_version = "XDownloadCompanion/0.1"

    # --- helpers ---------------------------------------------------------
    def _cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _json(self, status, obj):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_url(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 1_000_000:
            return None
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except Exception:
            return None
        url = data.get("url")
        return url if isinstance(url, str) and url else None

    # --- routes ----------------------------------------------------------
    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path

        if path == "/health":
            self._json(200, {"ok": True, "ffmpeg": shutil.which("ffmpeg") is not None})
            return

        parts = [p for p in path.split("/") if p]

        if len(parts) == 2 and parts[0] == "jobs":
            with LOCK:
                job = JOBS.get(parts[1])
                view = _public_job(job) if job else None
            if view is None:
                self._json(404, {"error": "unknown job"})
            else:
                self._json(200, view)
            return

        if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "file":
            self._serve_job_file(parts[1])
            return

        self._json(404, {"error": "not found"})

    def do_POST(self):
        path = urlparse(self.path).path

        if path == "/download":
            url = self._read_json_url()
            if not url:
                self._json(400, {"error": "JSON body with a non-empty {url} is required"})
                return

            job_id = uuid.uuid4().hex
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
            short_hash = hashlib.sha256(url.encode("utf-8")).hexdigest()[:8]
            final_path = OUTPUT_DIR / f"{stamp}-{short_hash}.mp4"
            # Keep the .mp4 extension on the temp file: ffmpeg infers the
            # muxer from the output filename ("....mp4.part" fails).
            tmp_path = final_path.with_name(final_path.stem + ".part.mp4")

            job = {
                "id": job_id,
                "status": "running",
                "url": url,
                "file": None,
                "error": None,
                "downloaded": False,
                "_path": final_path,
                "_proc": None,
                "_cancel_requested": False,
            }
            with LOCK:
                JOBS[job_id] = job

            threading.Thread(
                target=_run_download,
                args=(job_id, url, tmp_path, final_path),
                daemon=True,
            ).start()
            self._json(202, {"id": job_id})
            return

        parts = [p for p in path.split("/") if p]
        if len(parts) == 3 and parts[0] == "jobs" and parts[2] == "cancel":
            status, payload = _cancel_job(parts[1])
            self._json(status, payload)
            return

        if path == "/thumbnail":
            url = self._read_json_url()
            if not url:
                self._json(400, {"error": "JSON body with a non-empty {url} is required"})
                return
            try:
                jpeg = _generate_thumbnail(url)
            except RuntimeError as exc:
                self._json(502, {"error": str(exc)})
                return
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(jpeg)))
            self.end_headers()
            self.wfile.write(jpeg)
            return

        self._json(404, {"error": "not found"})

    def _serve_job_file(self, job_id):
        with LOCK:
            job = JOBS.get(job_id)
            path = job["_path"] if job else None
            unavailable = (
                job is None
                or job["status"] != "done"
                or job["downloaded"]
                or path is None
                or not path.exists()
            )
        if unavailable:
            self._json(404, {"error": "file not available"})
            return

        size = path.stat().st_size
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.send_header("Content-Length", str(size))
        self.end_headers()

        try:
            with path.open("rb") as fh:
                shutil.copyfileobj(fh, self.wfile, length=1024 * 1024)
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            # Interrupted transfer: keep the staged copy. Resume/retry
            # handling for these is deliberately out of scope.
            return

        # The browser download was fully served: delete the staged copy.
        path.unlink(missing_ok=True)
        _set_job(job_id, downloaded=True)


def main():
    global OUTPUT_DIR

    parser = argparse.ArgumentParser(description="M3U8 Pal companion server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument(
        "--output-dir",
        default=str(Path.home() / "Videos" / "X"),
        help="staging directory for finished MP4s (default: ~/Videos/X)",
    )
    args = parser.parse_args()

    OUTPUT_DIR = Path(args.output_dir).expanduser()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    if shutil.which("ffmpeg") is None:
        print("warning: ffmpeg not found on PATH; downloads/thumbnails will fail")

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"listening on http://{args.host}:{args.port} (staging: {OUTPUT_DIR})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
