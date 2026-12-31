# X Video Downloader (Browser Extension + Local Companion) — Plan

## Goal

Automate a currently manual ritual for saving X videos you can already watch:

> Open DevTools → find the `.m3u8` playlist in the Network tab → copy it →
> run `ffmpeg -i <playlist> out.mp4` by hand — every time.

Replace that with: play a video on X, click the extension button once, and a
playable `.mp4` (best variant, stream-copied, no re-encode) lands in a local
archive folder with a `metadata.json` beside it. A paste-a-URL CLI remains as
a fallback and as a test oracle.

This is a personal weekend project (experienced SWE, learning-first): the
point is to learn HLS, ffmpeg remuxing, SPA network capture, and Manifest V3
extension anatomy — not to ship a product. Personal archiving only, of
content visible in your own logged-in browser.

Origin: Idea 7 in `ai-weekend-sampler-outside-agentic-coding.md`. This file is
self-contained so it can be moved to its own project directory.

## Your choices (basis for this plan)

| Decision | Choice |
|---|---|
| Primary input | **Browser extension** (not paste-a-URL, not a userscript) |
| Browser target | Chromium first (Chrome/Edge/Brave), Manifest V3, loaded unpacked in developer mode — no Web Store review |
| Download/remux engine | **Local companion server + ffmpeg** on `127.0.0.1` (see "Why not pure-extension") |
| Fallback / test oracle | `yt-dlp` paste-a-URL CLI (`xdl <status-url>`) |
| Cookies/auth | **None in v1** — the extension captures the signed playlist URL from your own session; download promptly before it expires |
| Scope | Personal archiving of watchable content; no paywall/private bypass, no redistribution |
| Out of scope | Safari port, Web Store publishing, accounts/cloud sync, queue UI (stretch), Firefox port (stretch) |

## How it works

```
x.com page ──► extension content script ──► service worker ──► POST http://127.0.0.1:<port>/download
                                                              │
yt-dlp CLI ───────────────────────────────────────────────────┘ (fallback entry, same handler)
                                                              ▼
                              companion: validate URL → parse playlist → pick best variant
                                         → ffprobe → ffmpeg (-c copy) → ~/Videos/X/<file>.mp4
                                                              + metadata.json beside it
```

### 1. Browser extension (capture + UI only)

- **Content script** on `https://x.com/*`: spots `.m3u8` requests via
  `PerformanceObserver` over resource-timing entries (X plays HLS via MSE, so
  the `<video>` element's `src` is a useless `blob:` URL — the playlist URL is
  in the network/resource entries). Also extracts what it can cheaply from
  the page: status-id (URL/DOM), page URL, author handle if present.
  - Fallback detection if resource timing misses streams (Saturday spike
    decides): observe with `webRequest` (observation only — MV3 removed
    blocking), or a main-world wrapper around `fetch`/`XHR` that reports
    `.m3u8` URLs back to the content script.
- **Popup / context menu:** "Download this video" button; badge/count when a
  video is detected on the page; optional auto-capture toggle (off by default
  in v1 — auto-downloading everything you scroll past is surprising).
- **Service worker (MV3, ephemeral):** POSTs
  `{playlistUrl, pageUrl, statusId, capturedAt}` to the companion. If the
  companion is asleep/down, queue the item in `chrome.storage.local`
  (outbox pattern) and retry on next wake/click. Dedupe in the extension by
  status-id/playlist-hash before sending.
- **Permissions (minimal):** `storage`, context menus as needed;
  `host_permissions` for `https://x.com/*`, `https://*.twimg.com/*`, and
  `http://127.0.0.1:<port>/*`. Options page: companion URL/port, auto-capture
  toggle. No cookie permission in v1.

### 2. Local companion server (all the real work)

- Binds **`127.0.0.1` only**. Small Python server (stdlib `http.server` is
  enough; FastAPI also fine) with roughly: `GET /health`,
  `POST /download {playlistUrl, pageUrl, statusId}` → job result.
- **Validate before fetching:** scheme `https`, host allowlist
  (`video.twimg.com`, `*.twimg.com`), playlist path ends `.m3u8`. This is a
  local server reachable by any local process/page, so treat input as hostile.
- **Pick a variant:** if the captured URL is a master playlist, parse it and
  select the highest-bitrate variant; if it's already a media playlist (the
  player may only fetch the variant it chose), download that — record which
  happened in the metadata. The Saturday spike verifies which form X serves.
  Use `ffprobe` on the chosen stream to record codecs/resolution/duration.
- **Download/remux:** `ffmpeg -i <variant.m3u8> -c copy out.mp4`
  (stream copy — no re-encode, so it's fast and lossless).
  **Spawn ffmpeg with an argv list, never a shell string.**
- **Output:** `~/Videos/X/<YYYY-MM-DD>-<author>-<status-id>.mp4` (author/
  status-id unknown ⇒ fall back to playlist-hash), plus `metadata.json`
  beside it: source page URL, playlist URL (see logging caveat below),
  chosen variant + bandwidth, codecs/resolution/duration from ffprobe,
  captured/downloaded timestamps, entry point (`extension` | `yt-dlp`).
- **Dedupe:** a small registry (JSONL log or SQLite — weekend cut: JSONL ok)
  keyed by status-id/playlist-hash; re-capturing a known id is a no-op that
  reports "already downloaded".

### 3. Paste-a-URL CLI (fallback + oracle)

- `xdl <x-status-url>` shells out to `yt-dlp` for resolution/extraction, then
  feeds the resulting stream into the same download/remux/metadata path.
- Uses: streams the extension missed; and, in the spike/eval, an independent
  baseline to compare the extension-captured playlist against.

## Why not pure-extension?

`chrome.downloads` can save a file the browser downloads, but it cannot parse
and remux an HLS playlist into one MP4, write to an arbitrary folder, or emit
metadata. ffmpeg.wasm in an offscreen document could in principle, but it's
heavy and fragile — wrong tool for a weekend. Hence: **extension = detector
+ UI, companion = downloader/remuxer.**

## Proposed structure

```
x-video-downloader/
  extension/
    manifest.json        # MV3; host_permissions: x.com, *.twimg.com, 127.0.0.1:<port>
    content.js           # PerformanceObserver (+ fallback), status-id extraction
    background.js        # service worker: queue in storage, POST to companion
    popup.html / popup.js
    options.html / options.js   # companion URL, auto-capture toggle
  companion/
    server.py            # 127.0.0.1 server: /health, /download
    playlist.py          # fetch + parse m3u8, variant selection
    download.py          # ffprobe + ffmpeg (-c copy), naming, metadata.json
    registry.py          # dedupe (JSONL/SQLite), download log
  cli/
    xdl.py               # yt-dlp fallback entry point
  tests/                 # fixture playlists (master + media), naming/validation tests
  README.md              # install (unpacked extension), run companion, daily use
```

Config: archive directory (`~/Videos/X` default) and port live in the
companion (env/file), not the extension — the browser can't choose arbitrary
paths anyway.

## Build phases (weekend)

1. **Saturday spike — riskiest unknowns first (timebox ~2h):**
   - Manually capture one `.m3u8` from DevTools; fetch it *without* cookies
     from a shell — does it work, and how long until it 403s (signed expiry)?
   - Is the captured URL a master or a media playlist? Run
     `ffmpeg -i <url> -c copy test.mp4` and `ffprobe` it.
   - Run `yt-dlp` on the same post URL; compare stream URLs/variants.
   - Decision gates: detection method (resource timing vs webRequest vs
     fetch wrapper) and variant policy follow from what is actually served.
2. **Saturday PM — ugly end-to-end:** companion `/download` with the manual
   playlist pasted in (still no extension) → correct `.mp4` + metadata.
   Then content-script detection → service worker POST → same result, one click.
3. **Sunday AM — eval, not polish:** run the test set below; fix the worst
   failure class; record baseline vs after numbers.
4. **Sunday PM — demo + retro:** 2-minute capture (play → click → file lands),
   half-page retro (HLS/variants, signed-URL expiry, MV3 lessons, what broke).

## Verification / eval test set

5–10 known posts covering: plain MP4/GIF-style video, HLS-only video,
multi-variant (check best variant was actually picked), one long video, and
one re-capture (must dedupe). For each: success? `ffprobe` duration/codecs/
resolution match the player? Metadata correct? Score the set Saturday vs
Sunday and keep the table — that's the learning artefact.

## Learn deeply (the point of the weekend)

- HLS master vs media playlists; variant/codec selection (AVC+AAC vs
  AV1/VP9) and bandwidth/resolution trade-offs.
- ffmpeg stream-copy vs re-encode — and why copy is correct here.
- Signed CDN URLs and expiry windows (download at capture time).
- SPA network interception without DevTools; MSE/blob video elements.
- MV3 anatomy: content script vs ephemeral service worker, minimal
  `host_permissions`, storage-backed retry queue.
- Safe localhost services: argv-list process spawning, host allowlists,
  filename sanitisation (author/post text can contain anything), and not
  logging secrets — **redact signed query strings from logs** (the full
  playlist URL in `metadata.json` is your own archive record; logs are not).

## Risks / open points

- **X fragility:** page/API/URL shapes change without notice. Mitigations:
  the `yt-dlp` fallback, keeping detection heuristics isolated in
  `content.js`, and treating the spike's findings (not assumptions) as truth.
- **Signed URL expiry:** if the companion is down and the queue retries late,
  playlists may 403. Mitigation: prompt the user on failure with the
  paste-a-URL fallback rather than silently retrying forever.
- **Extension–server trust:** any local page can POST to your companion.
  Weekend mitigations: bind loopback, allowlist hosts/schemes, and (cheap)
  require the companion port to be non-default + documented as local-only.
  A shared-secret token between extension options and companion is a
  possible stretch, not v1.
- **Legal/ToS:** personal archiving of content you can already watch in your
  own logged-in browser; no circumvention of paywalls/private accounts, no
  redistribution. No cookies/auth tokens are extracted or stored in v1.
- **Disk:** long/high-bitrate videos are big; check free space before a
  download and fail with a clear message.

## Next step

Move this file into the new project directory as its plan, then start with
Phase 1 (the spike). Suggested first commands once spiking:

```bash
# given a manually captured playlist URL from DevTools:
ffprobe "<captured.m3u8>"        # master? variants? codecs?
ffmpeg -i "<captured.m3u8>" -c copy spike-test.mp4
yt-dlp -F "<x-status-url>"       # compare against the captured stream
```
