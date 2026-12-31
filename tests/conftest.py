"""Shared fixtures: run the companion in-process on an ephemeral port.

Two variants are provided:
- ``server``      -- PATH prefixed with tests/fakes, so `ffmpeg` is a stub.
- ``real_server`` -- PATH untouched, so the real ffmpeg is used.
"""

import importlib.util
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SERVER_PATH = ROOT / "companion" / "server.py"
FAKE_BIN = Path(__file__).resolve().parent / "fakes"


def _load_companion():
    spec = importlib.util.spec_from_file_location("companion_server", SERVER_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


companion = _load_companion()


def _reset_state():
    with companion.LOCK:
        companion.JOBS.clear()
        companion.THUMB_CACHE.clear()


class Response:
    def __init__(self, status, headers, body):
        self.status = status
        self.headers = headers  # keys lowercased
        self.body = body

    def json(self):
        return json.loads(self.body.decode("utf-8"))


class Client:
    def __init__(self, base_url):
        self.base_url = base_url

    def request(self, method, path, json_body=None, raw_body=None):
        data = raw_body
        if data is None and json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
        req = urllib.request.Request(self.base_url + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return Response(
                    resp.status,
                    {k.lower(): v for k, v in resp.headers.items()},
                    resp.read(),
                )
        except urllib.error.HTTPError as exc:
            return Response(
                exc.code,
                {k.lower(): v for k, v in exc.headers.items()},
                exc.read(),
            )

    def get(self, path):
        return self.request("GET", path)

    def post(self, path, json_body=None, raw_body=None):
        return self.request("POST", path, json_body=json_body, raw_body=raw_body)

    def wait_for_job(self, job_id, timeout=15):
        deadline = time.time() + timeout
        while time.time() < deadline:
            resp = self.get(f"/jobs/{job_id}")
            assert resp.status == 200, (resp.status, resp.body)
            job = resp.json()
            if job["status"] in ("done", "failed", "cancelled"):
                return job
            time.sleep(0.05)
        raise AssertionError(f"job {job_id} did not finish within {timeout}s")


@contextmanager
def _running_server(staging_dir):
    _reset_state()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), companion.Handler)
    thread = threading.Thread(
        target=lambda: httpd.serve_forever(poll_interval=0.05), daemon=True
    )
    thread.start()
    info = SimpleNamespace(
        base_url=f"http://127.0.0.1:{httpd.server_address[1]}",
        staging_dir=staging_dir,
        client=Client(f"http://127.0.0.1:{httpd.server_address[1]}"),
        module=companion,
    )
    try:
        yield info
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)
        _reset_state()


@pytest.fixture
def server(tmp_path, monkeypatch):
    """Companion with the stub ffmpeg first on PATH."""
    staging = tmp_path / "stage"
    staging.mkdir()
    monkeypatch.setattr(companion, "OUTPUT_DIR", staging)
    monkeypatch.setenv("PATH", str(FAKE_BIN) + os.pathsep + os.environ.get("PATH", ""))
    log_file = tmp_path / "ffmpeg-calls.log"
    monkeypatch.setenv("XDL_FAKE_FFMPEG_LOG", str(log_file))
    with _running_server(staging) as info:
        info.log_file = log_file
        yield info


@pytest.fixture
def real_server(tmp_path, monkeypatch):
    """Companion with the developer's real PATH (real ffmpeg)."""
    staging = tmp_path / "stage"
    staging.mkdir()
    monkeypatch.setattr(companion, "OUTPUT_DIR", staging)
    with _running_server(staging) as info:
        yield info
