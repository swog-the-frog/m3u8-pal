"""The shipped default x.com rule must match masters and GIF MP4s,
but not HLS variant/audio playlists or fMP4 init segments."""

import codecs
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _default_pattern(relative_path):
    text = (ROOT / relative_path).read_text(encoding="utf-8")
    match = re.search(r'pattern:\s*"([^"]+)"', text)
    assert match, f"no DEFAULT_RULES pattern found in {relative_path}"
    # The JS source escapes backslashes; decode to the real regex.
    return codecs.decode(match.group(1), "unicode_escape")


def test_default_rules_agree_between_content_and_options():
    assert _default_pattern("extension/content.js") == _default_pattern(
        "extension/options.js"
    )


def test_default_pattern_matches_masters_and_gif_mp4s():
    pattern = re.compile(_default_pattern("extension/content.js"))
    assert pattern.search(
        "https://video.twimg.com/amplify_video/123/pl/AbC123.m3u8?tag=29&tp=1"
    )
    assert pattern.search("https://video.twimg.com/tweet_video/HSbkx59W0AENuVq.mp4")
    assert pattern.search("https://video.twimg.com/tweet_video/abc123.mp4?tag=10")


def test_default_pattern_rejects_variants_audio_and_init_segments():
    pattern = re.compile(_default_pattern("extension/content.js"))
    # Video variant and audio rendition playlists (server selects these
    # from the master; they should not appear as popup rows).
    assert not pattern.search(
        "https://video.twimg.com/amplify_video/123/pl/avc1/1280x720/xyz.m3u8"
    )
    assert not pattern.search(
        "https://video.twimg.com/amplify_video/123/pl/mp4a/128000/xyz.m3u8"
    )
    # fMP4 init segment for an HLS variant: .mp4 extension, not standalone.
    assert not pattern.search(
        "https://video.twimg.com/amplify_video/123/vid/avc1/0/0/1280x720/hash.mp4"
    )
    # Media segment.
    assert not pattern.search(
        "https://video.twimg.com/amplify_video/123/vid/avc1/0/3000/1280x720/seg.m4s"
    )
