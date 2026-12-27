"""Tests for HTML rendering and escaping."""

from __future__ import annotations

import pytest

from guest_player import templates
from guest_player.lyrics_view import LYRICS_JS
from guest_player.templates import PlayerPage


def page(**overrides: object) -> str:
    """Render a player page with sensible defaults."""
    values: dict[str, object] = {
        "media_type": "track",
        "title": "Song",
        "artist_name": "Artist",
        "image_url": "/image_guest/ytm/x.jpg",
        "stream_url": "/stream_guest/track/ytm/x",
        "api_url": "/api_guest/track/ytm/x",
        "page_url": "https://m.example/s/track/ytm/x",
        "site_name": "Site",
        "theme_color": "#3080ff",
    }
    values.update(overrides)
    return templates.render_player_page(PlayerPage(**values))  # type: ignore[arg-type]  # test helper forwards typed fields


@pytest.mark.parametrize(
    ("tmpl", "expected"),
    [
        ("{title} by {artist}", "T by A"),
        ("", "fallback"),
        ("{missing}", "fallback"),
        ("{0}", "fallback"),
        ("{", "fallback"),
    ],
)
def test_format_embed_line(tmpl: str, expected: str) -> None:
    assert templates.format_embed_line(tmpl, {"title": "T", "artist": "A"}, "fallback") == expected


def test_player_page_escapes_metadata() -> None:
    html = page(title='<script>alert("x")</script>', artist_name="A & B", site_name="S<")
    assert '<script>alert("x")</script>' not in html.split("<script>", 1)[0]
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in html
    assert 'content="A &amp; B"' in html


def test_player_page_script_literals_cannot_close_the_script() -> None:
    html = page(title="</script><img src=x onerror=alert(1)>")
    script = html.split("<script>", 1)[1]
    assert "</script><img" not in script
    assert 'name:"<\\/script><img src=x onerror=alert(1)>"' in script


def test_player_page_api_url_is_a_js_literal() -> None:
    html = page(api_url="/api_guest/track/x'y/1")
    assert 'fetch("/api_guest/track/x\'y/1")' in html


def test_player_page_absolute_image_from_page_url() -> None:
    html = page()
    assert 'property="og:image" content="https://m.example/image_guest/ytm/x.jpg"' in html


def test_player_page_remote_image_kept() -> None:
    html = page(image_url="https://img.example/c.jpg")
    assert 'property="og:image" content="https://img.example/c.jpg"' in html


def test_player_page_duration_and_footer() -> None:
    html = page(duration=61, footer_template="Listen on {site_name}")
    assert "🎵 Track by Artist • 1:01\nListen on Site" in html


def test_player_page_template_context() -> None:
    html = page(
        title_template="{album} [{year}] {provider} {media_type_label} {duration}",
        album_name="LP",
        year=2001,
        provider_name="ytm",
        duration=5,
        media_type="podcast",
    )
    assert "<title>LP [2001] ytm Podcast 0:05 - Site</title>" in html


def test_player_page_fallback_title_and_artist() -> None:
    html = page(title="", artist_name="", title_template="")
    assert "<title>Track on Site - Site</title>" in html
    assert '<div class="now-artist" id="trackArtist">Site</div>' in html


@pytest.mark.parametrize(
    ("media_type", "track_count", "single", "label"),
    [
        ("track", None, True, "1"),
        ("album", None, False, "..."),
        ("playlist", 1, True, "1"),
        ("playlist", 7, False, "7"),
    ],
)
def test_player_page_layout(media_type: str, track_count: int | None, single: bool, label: str) -> None:  # noqa: FBT001  pytest parameter
    html = page(media_type=media_type, track_count=track_count)
    assert ('class="main-content single-item"' in html) is single
    assert f'<span id="trackCount">{label}</span>' in html


def test_page_url_is_escaped() -> None:
    html = page(page_url='https://m.example/s/track/ytm/"onload=x')
    assert 'content="https://m.example/s/track/ytm/&quot;onload=x"' in html


def test_not_found_page_escapes() -> None:
    html = templates.render_not_found_page("S<", "#fff", 'https://h"x', media_type="<b>")
    assert "Media Not Found - S&lt;" in html
    assert "requested &lt;b&gt; could" in html
    assert 'href="https://h&quot;x/s"' in html


def test_link_generator_base_url_literal() -> None:
    html = templates.render_link_generator_page("S", "#fff", "https://h'</script>")
    assert 'BASE_URL="https://h\'<\\/script>"' in html


def test_svg_placeholder_uses_theme_color() -> None:
    svg = templates.render_svg_placeholder("#abcdef")
    assert svg.startswith("<svg")
    assert svg.count("#abcdef") == 2


def test_tracklist_renders_names_as_text_not_html() -> None:
    """Regression: track/artist names were interpolated into innerHTML (XSS)."""
    html_out = page()
    assert "row.innerHTML" not in html_out
    assert "${t.name}" not in html_out
    assert "el('span','track-row-title',t.name)" in html_out


def test_site_name_is_a_js_string_not_html_in_script() -> None:
    html_out = page(site_name="</script><b>x")
    script = html_out.split("<script>", 1)[1]
    assert "</script><b>" not in script.split("</script>", 1)[0]
    assert "const siteName=" in script


def test_lyrics_are_only_in_the_page_when_enabled() -> None:
    off, on = page(), page(lyrics=True)
    for marker in ('id="lyrics"', 'id="lyricsBtn"', "lyricsView", ".lyric-line"):
        assert marker not in off
        assert marker in on
    assert on.index("const lyricsView=") < on.index("\nloadData();")


def test_lyrics_script_never_writes_html() -> None:
    assert "innerHTML" not in LYRICS_JS
    assert "insertAdjacentHTML" not in LYRICS_JS


def test_seek_offset_matches_the_whole_second_the_stream_starts_at() -> None:
    html = page()
    assert "offset=Math.floor(offset);" in html
    assert html.index("offset=Math.floor(offset);") < html.index("seekOffset=offset;")


def test_pages_can_be_zoomed() -> None:
    assert "user-scalable" not in page()
