"""Hermetic companion tests using the stub ffmpeg in tests/fakes."""

import time

import pytest

GOOD_URL = "https://example.test/pl/variant.m3u8?x=1"
BAD_URL = "https://example.test/bad/variant.m3u8"
SEEKFAIL_URL = "https://example.test/seekfail/variant.m3u8"
SLOW_URL = "https://example.test/slow/variant.m3u8"


def _download(server, url):
    resp = server.client.post("/download", {"url": url})
    assert resp.status == 202, (resp.status, resp.body)
    return resp.json()["id"]


def _ffmpeg_calls(server):
    if not server.log_file.exists():
        return ""
    return server.log_file.read_text(encoding="utf-8")


# --- health / routing / CORS -------------------------------------------------


def test_health_reports_ffmpeg_available(server):
    resp = server.client.get("/health")
    assert resp.status == 200
    assert resp.json() == {"ok": True, "ffmpeg": True}


def test_health_reports_missing_ffmpeg(server, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "no-bin"))
    resp = server.client.get("/health")
    assert resp.status == 200
    assert resp.json()["ffmpeg"] is False


def test_unknown_routes_404(server):
    resp = server.client.get("/nope")
    assert resp.status == 404
    assert "error" in resp.json()

    resp = server.client.post("/nope", {"url": GOOD_URL})
    assert resp.status == 404


def test_options_preflight_cors(server):
    resp = server.client.request("OPTIONS", "/download")
    assert resp.status == 204
    assert resp.headers.get("access-control-allow-origin") == "*"
    assert "POST" in resp.headers.get("access-control-allow-methods", "")


# --- request validation -------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [{}, {"url": ""}, {"url": 123}],
)
def test_download_requires_url(server, body):
    resp = server.client.post("/download", body)
    assert resp.status == 400
    assert "error" in resp.json()


def test_download_rejects_malformed_json(server):
    resp = server.client.post("/download", raw_body=b"not json")
    assert resp.status == 400


def test_thumbnail_requires_url(server):
    resp = server.client.post("/thumbnail", {})
    assert resp.status == 400


def test_unknown_job_404(server):
    assert server.client.get("/jobs/nope").status == 404
    assert server.client.get("/jobs/nope/file").status == 404


# --- download flow --------------------------------------------------------------


def test_download_then_file_back_deletes_staged_copy(server):
    resp = server.client.post("/download", {"url": GOOD_URL})
    assert resp.status == 202
    assert resp.headers.get("access-control-allow-origin") == "*"
    job_id = resp.json()["id"]

    job = server.client.wait_for_job(job_id)
    assert job["status"] == "done"
    assert job["downloaded"] is False
    assert job["file"].endswith(".mp4")

    staged = server.staging_dir / job["file"]
    assert staged.read_bytes() == b"fake-mp4-data"
    # Regression guard: the temp output must keep its .mp4 extension so
    # ffmpeg can infer the muxer (the stub refuses non-.mp4 outputs).
    assert ".part.mp4" in _ffmpeg_calls(server)
    assert not list(server.staging_dir.glob("*.part.mp4"))

    resp = server.client.get(f"/jobs/{job_id}/file")
    assert resp.status == 200
    assert resp.headers.get("content-type") == "video/mp4"
    assert job["file"] in resp.headers.get("content-disposition", "")
    assert resp.body == b"fake-mp4-data"

    # The handler unlinks after flushing; the client can observe the full
    # body just before that happens, so poll for the downloaded flag.
    deadline = time.time() + 5
    while time.time() < deadline:
        if server.client.get(f"/jobs/{job_id}").json()["downloaded"]:
            break
        time.sleep(0.05)
    job = server.client.get(f"/jobs/{job_id}").json()
    assert job["downloaded"] is True
    assert not staged.exists()

    assert server.client.get(f"/jobs/{job_id}/file").status == 404


def test_download_failure_reports_error_and_cleans_up(server):
    job_id = _download(server, BAD_URL)
    job = server.client.wait_for_job(job_id)
    assert job["status"] == "failed"
    assert "stub ffmpeg failure" in job["error"]
    assert list(server.staging_dir.iterdir()) == []


def test_download_without_ffmpeg_fails_job(server, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path / "no-bin"))
    job_id = _download(server, GOOD_URL)
    job = server.client.wait_for_job(job_id)
    assert job["status"] == "failed"
    assert "ffmpeg not found" in job["error"]


def test_file_not_available_while_running(server):
    job_id = _download(server, SLOW_URL)
    job = server.client.get(f"/jobs/{job_id}").json()
    assert job["status"] == "running"
    assert server.client.get(f"/jobs/{job_id}/file").status == 404
    # Let the job finish so its thread is done before teardown.
    assert server.client.wait_for_job(job_id)["status"] == "done"


# --- thumbnails -------------------------------------------------------------------


def test_thumbnail_returns_jpeg_and_caches(server):
    resp = server.client.post("/thumbnail", {"url": GOOD_URL})
    assert resp.status == 200
    assert resp.headers.get("content-type") == "image/jpeg"
    assert resp.body.startswith(b"\xff\xd8")

    calls_after_first = _ffmpeg_calls(server).count(GOOD_URL)
    assert calls_after_first == 1

    resp = server.client.post("/thumbnail", {"url": GOOD_URL})
    assert resp.status == 200
    assert resp.body.startswith(b"\xff\xd8")
    # Cached: no second ffmpeg invocation for the same URL.
    assert _ffmpeg_calls(server).count(GOOD_URL) == calls_after_first


def test_thumbnail_seek_fallback(server):
    resp = server.client.post("/thumbnail", {"url": SEEKFAIL_URL})
    assert resp.status == 200
    assert resp.body.startswith(b"\xff\xd8")
    calls = _ffmpeg_calls(server)
    assert "-ss 5" in calls
    assert "-ss 0" in calls


def test_thumbnail_failure_502(server):
    resp = server.client.post("/thumbnail", {"url": BAD_URL})
    assert resp.status == 502
    assert "stub thumbnail failure" in resp.json()["error"]
