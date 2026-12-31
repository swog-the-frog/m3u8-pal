#!/usr/bin/env bash
# Interactive test the companion server end to end:
#   prompt for an m3u8 playlist URL -> POST /download -> poll the job ->
#   download the finished MP4 back through GET /jobs/<id>/file
#   (which also makes the server delete its staged copy) -> verify the file.
#
# Usage: scripts/test-server.sh [playlist-url] [output-file] [server-url]
# Arguments pre-fill the prompts. XDL_SERVER_URL sets the default server URL.

set -u
set -o pipefail

SERVER_PID=""
RESPONSE_FILE=""
SERVER_LOG=""

cleanup() {
  if [[ -n "$SERVER_PID" ]]; then
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  [[ -n "$RESPONSE_FILE" ]] && rm -f "$RESPONSE_FILE"
  [[ -n "$SERVER_LOG" ]] && rm -f "$SERVER_LOG"
  return 0
}
trap cleanup EXIT
trap 'exit 130' INT TERM

die() {
  printf 'ERROR: %s\n' "$*" >&2
  exit 1
}

usage() {
  cat <<EOF
Usage: $0 [playlist-url] [output-file] [server-url]

Interactive test of the companion server. With no arguments it prompts for:
  1. the m3u8 playlist URL to download
  2. the companion server URL (default: \${XDL_SERVER_URL:-http://127.0.0.1:8765})
  3. where to save the downloaded MP4 (default: test-output.mp4)

If the server is unreachable at a loopback URL, the script offers to start
it (and stops the instance it started when the test exits).
EOF
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

# --- small helpers ---------------------------------------------------------

json_field() {
  local field=$1
  python3 -c '
import json, sys
data = json.load(sys.stdin)
value = data.get(sys.argv[1], "")
print("" if value is None else value)
' "$field" 2>/dev/null || true
}

prompt_value() {
  # NB: internal names must not collide with caller locals (dynamic scoping).
  local prompt_text=$1 default_value=$2 var_name=$3 input_value=""
  local shown_prompt=$prompt_text
  [[ -n "$default_value" ]] && shown_prompt+=" [$default_value]"
  shown_prompt+=": "
  while true; do
    if ! read -r -p "$shown_prompt" input_value; then
      if [[ -z "$input_value" && -z "$default_value" ]]; then
        die "no value provided for: $prompt_text"
      fi
    fi
    input_value=${input_value:-$default_value}
    [[ -n "$input_value" ]] && break
    printf 'Please enter a value.\n' >&2
  done
  printf -v "$var_name" '%s' "$input_value"
}

check_health() {
  local code
  code=$(curl -sS -o "$RESPONSE_FILE" -w '%{http_code}' --max-time 5 \
    "$SERVER_URL/health" 2>/dev/null) || return 1
  [[ "$code" == "200" ]] || return 1
  [[ "$(json_field ok <"$RESPONSE_FILE")" == "True" ]]
}

start_server() {
  local parsed_host="" parsed_port="" parsed_scheme=""
  read -r parsed_host parsed_port parsed_scheme <<<"$(
    printf '%s' "$SERVER_URL" | python3 -c '
import sys, urllib.parse
u = urllib.parse.urlparse(sys.stdin.read().strip())
print(u.hostname or "", u.port or (443 if u.scheme == "https" else 80), u.scheme or "")
' 2>/dev/null || true
  )"

  if [[ "$parsed_scheme" != "http" ]] ||
     [[ "$parsed_host" != "127.0.0.1" && "$parsed_host" != "localhost" ]]; then
    return 1
  fi

  local start_answer=""
  prompt_value "Start the companion server now? (y/n)" "y" start_answer
  case "${start_answer,,}" in
    y|yes) ;;
    *) return 1 ;;
  esac

  [[ -f "$SERVER_FILE" ]] || die "companion server not found: $SERVER_FILE"

  SERVER_LOG=$(mktemp)
  printf 'Starting companion on %s (log: %s)\n' "$SERVER_URL" "$SERVER_LOG"
  python3 "$SERVER_FILE" --host 127.0.0.1 --port "$parsed_port" \
    >"$SERVER_LOG" 2>&1 &
  SERVER_PID=$!

  for _ in $(seq 1 50); do
    if ! kill -0 "$SERVER_PID" 2>/dev/null; then
      printf '%s\n' '--- server output ---' >&2
      cat "$SERVER_LOG" >&2
      die "companion server exited during startup"
    fi
    if check_health; then
      printf 'Companion is up.\n'
      return 0
    fi
    sleep 0.2
  done

  printf '%s\n' '--- server output ---' >&2
  cat "$SERVER_LOG" >&2
  die "companion server did not become reachable at $SERVER_URL"
}

# --- prerequisites ---------------------------------------------------------

for cmd in curl python3; do
  command -v "$cmd" >/dev/null 2>&1 || die "missing required command: $cmd"
done

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(dirname -- "$SCRIPT_DIR")"
SERVER_FILE="$REPO_ROOT/companion/server.py"
RESPONSE_FILE=$(mktemp)

# --- prompts ----------------------------------------------------------------

PLAYLIST_URL=${1:-}
OUTPUT_FILE=${2:-test-output.mp4}
SERVER_URL=${3:-${XDL_SERVER_URL:-http://127.0.0.1:8765}}

printf 'Interactive companion-server test\n'
prompt_value "m3u8 playlist URL" "$PLAYLIST_URL" PLAYLIST_URL
prompt_value "Companion server URL" "$SERVER_URL" SERVER_URL
prompt_value "Save downloaded file to" "$OUTPUT_FILE" OUTPUT_FILE

while [[ "$SERVER_URL" == */ ]]; do SERVER_URL=${SERVER_URL%/}; done

[[ "$PLAYLIST_URL" =~ ^https?://[^[:space:]]+$ ]] ||
  die "playlist URL must be an http(s) URL: $PLAYLIST_URL"
[[ "$SERVER_URL" =~ ^https?://[^[:space:]]+$ ]] ||
  die "server URL must be an http(s) URL: $SERVER_URL"
[[ ! -e "$OUTPUT_FILE" ]] ||
  die "output file already exists (remove it or choose another): $OUTPUT_FILE"

output_dir=$(dirname -- "$OUTPUT_FILE")
mkdir -p "$output_dir" || die "could not create output directory: $output_dir"

# --- make sure the server is reachable --------------------------------------

printf '\nChecking companion at %s ...\n' "$SERVER_URL"
if ! check_health; then
  printf 'Companion is not reachable there.\n'
  if ! start_server; then
    die "start it with: python3 $SERVER_FILE   (then re-run this script)"
  fi
fi

ffmpeg_available=$(json_field ffmpeg <"$RESPONSE_FILE")
case "$ffmpeg_available" in
  True) ;;
  False) die "server is reachable but reports ffmpeg is not on its PATH; install ffmpeg (see README) and retry" ;;
  *) printf 'warning: could not confirm ffmpeg on the server via /health; continuing\n' >&2 ;;
esac
printf 'Companion healthy.\n'

# --- submit the download job -------------------------------------------------

printf '\nSubmitting download job for:\n  %s\n' "$PLAYLIST_URL"

payload=$(printf '%s' "$PLAYLIST_URL" | python3 -c '
import json, sys
print(json.dumps({"url": sys.stdin.read()}))
') || die "failed to build the JSON request body"

http_code=$(curl -sS -o "$RESPONSE_FILE" -w '%{http_code}' \
  -H 'Content-Type: application/json' --data "$payload" \
  "$SERVER_URL/download") || die "curl failed while submitting the job"

if [[ "$http_code" != "202" && "$http_code" != "200" ]]; then
  cat "$RESPONSE_FILE" >&2
  die "server rejected the download (HTTP $http_code)"
fi

JOB_ID=$(json_field id <"$RESPONSE_FILE")
[[ -n "$JOB_ID" ]] || die "server response did not contain a job id"

printf 'Job id: %s\nPolling for completion (Ctrl-C to abort)...\n' "$JOB_ID"

# --- poll until done/failed ---------------------------------------------------

TIMEOUT_SECONDS=${XDL_TIMEOUT_SECONDS:-600}
START_SECONDS=$SECONDS
LAST_STATUS=""
FILE_NAME=""
JOB_ERROR=""

while true; do
  http_code=$(curl -sS -o "$RESPONSE_FILE" -w '%{http_code}' --max-time 10 \
    "$SERVER_URL/jobs/$JOB_ID" 2>/dev/null) || http_code="000"

  if [[ "$http_code" == "200" ]]; then
    job_status=$(json_field status <"$RESPONSE_FILE")
    FILE_NAME=$(json_field file <"$RESPONSE_FILE")

    if [[ "$job_status" != "$LAST_STATUS" ]]; then
      printf '  [%s] %s\n' "$(date +%H:%M:%S)" "${job_status:-<no status>}"
      LAST_STATUS=$job_status
    fi

    case "$job_status" in
      done)
        break
        ;;
      failed)
        JOB_ERROR=$(json_field error <"$RESPONSE_FILE")
        printf '%s\n' "${JOB_ERROR:-ffmpeg failed (no error text from server)}" >&2
        die "download job failed"
        ;;
      running|queued|"")
        ;;
      *)
        printf 'warning: unknown job status %q; continuing to poll\n' "$job_status" >&2
        ;;
    esac
  elif [[ "$http_code" == "404" ]]; then
    die "server lost track of job $JOB_ID (404) — did it restart?"
  fi

  elapsed=$((SECONDS - START_SECONDS))
  if [[ $elapsed -ge $TIMEOUT_SECONDS ]]; then
    die "timed out after ${TIMEOUT_SECONDS}s waiting for the job (last status: ${LAST_STATUS:-unknown})"
  fi
  sleep 2
done

printf '\nJob done; staged file on server: %s\n' "${FILE_NAME:-<unknown>}"

# --- download the finished file back -------------------------------------------

printf 'Downloading the finished file to %s ...\n' "$OUTPUT_FILE"
curl -fSL --progress-bar -o "$OUTPUT_FILE" "$SERVER_URL/jobs/$JOB_ID/file" ||
  die "failed to download the finished file from the server"
[[ -s "$OUTPUT_FILE" ]] || die "downloaded file is missing or empty: $OUTPUT_FILE"

# Serving the file should make the server delete its staged copy.
downloaded=false
for _ in $(seq 1 10); do
  if curl -sS --max-time 5 "$SERVER_URL/jobs/$JOB_ID" 2>/dev/null |
       python3 -c '
import json, sys
print(str(json.load(sys.stdin).get("downloaded", False)))
' 2>/dev/null | grep -qx True; then
    downloaded=true
    break
  fi
  sleep 0.25
done

# --- verify the downloaded file -------------------------------------------------

FILE_SIZE=$(wc -c <"$OUTPUT_FILE" | tr -d ' ')

if command -v ffprobe >/dev/null 2>&1; then
  if ! DURATION=$(ffprobe -v error -show_entries format=duration \
      -of default=noprint_wrappers=1:nokey=1 "$OUTPUT_FILE" 2>/dev/null); then
    die "downloaded file could not be probed by ffprobe: $OUTPUT_FILE"
  fi
  printf 'ffprobe duration: %s seconds\n' "$DURATION"
else
  printf 'warning: ffprobe not found; skipping media probe check\n' >&2
fi

printf '\nPASS: playlist downloaded successfully.\n'
printf '  saved to:          %s (%s bytes)\n' "$OUTPUT_FILE" "$FILE_SIZE"
printf '  server staged file: %s\n' "${FILE_NAME:-<unknown>}"
if [[ "$downloaded" == "true" ]]; then
  printf '  server copy:       deleted after download\n'
else
  printf '  server copy:       could not confirm deletion (check the staging dir)\n'
fi
