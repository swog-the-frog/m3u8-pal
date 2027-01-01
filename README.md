# M3U8 Pal

A small Manifest V3 browser extension + local companion server. The
extension collects playlist resource URLs on a page, keeps those matching
a per-site regex (default for `x.com`: the master-playlist pattern
`/pl/[^/]+\.m3u8`), and lets you pick which ones to send to the
companion. Popup rows show a lazily started native looping video preview
where the browser supports HLS playback (e.g. Edge/Chromium 142+). For
master playlists the companion selects the highest-bandwidth variant
and its highest-bitrate audio rendition and muxes them with
`ffmpeg -c copy`; other playlists are copied directly. It stages the
MP4 on disk, and —
when you download the finished file back through the extension — deletes
its staged copy.

Personal weekend project; local sandbox use only. See
`x-video-downloader-extension-plan.md` for the original plan.

## Requirements

- Python 3 (companion uses only the standard library)
- `ffmpeg` on the server's `PATH`
- Chromium-based browser (Chrome/Edge/Brave), developer mode for unpacked load

## Run the companion

```bash
uv sync
uv run python companion/server.py
# listening on http://127.0.0.1:8765, staging finished MP4s in ~/Videos/X
# optional: --host, --port, --output-dir
```

## Run the companion in Docker

```bash
docker compose up -d --build
# publishes 0.0.0.0:8765 (LAN-reachable; no auth, trusted networks only)
# and stages files in ~/m3u8-pal-stage. From another machine, set the
# extension's companion URL to http://<this-host>:8765
docker compose down   # stop
```

## Load the extension

1. Start the companion above.
2. Open `chrome://extensions`, enable **Developer mode**.
3. **Load unpacked** and select the `extension/` directory.
4. (Optional) open the extension's **Options** to edit per-site regex
   rules or the companion URL (default `http://127.0.0.1:8765`).

## Use

1. Play a video on X (or any HTTPS site with a rule configured).
2. Open the extension popup. Rows for matched playlists appear with a
   looping video preview (started only when the popup opens and the row
   is visible; browsers without native HLS just show a placeholder),
   the URL, and the time it was first seen.
3. Tick the playlist(s) you want and click **Fetch selected**.
4. When a job shows `done`, click **Save file…**. The browser asks where
   to save the MP4; once the transfer completes, the server deletes its
   staged copy.

If X changes its playlist URL shapes, update the `x.com` regex in
Options — no code change needed.

## Tests

```bash
uv sync
uv run pytest
```

The suite in `tests/` exercises the companion with a stub `ffmpeg`
(fast, hermetic), plus one real-`ffmpeg` end-to-end test that skips
automatically when `ffmpeg`/`ffprobe` are not on `PATH`. For a manual
interactive test against a real playlist URL, use
`scripts/test-server.sh`.
