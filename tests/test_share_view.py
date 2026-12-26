"""Tests for the /s share pages, the image route and the stream route entry point."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from music_assistant_models.errors import MediaNotFoundError

from guest_player import payload, routes
from tests.conftest import album, image, mapping, radio, track

if TYPE_CHECKING:
    from guest_player import GuestPlayerPlugin


async def share(plugin: GuestPlayerPlugin, path: str) -> web.Response:
    """Call the share view handler."""
    return await routes.handle_share_view(plugin, make_mocked_request("GET", path, headers={"Host": "h"}))


@pytest.mark.parametrize("path", ["/s", "/s/"])
async def test_link_generator(plugin: GuestPlayerPlugin, path: str) -> None:
    response = await share(plugin, path)
    assert response.status == 200
    assert response.text is not None
    assert "Link Generator - Music Assistant" in response.text
    assert 'BASE_URL="https://music.example"' in response.text


async def test_short_path_redirects_home(plugin: GuestPlayerPlugin) -> None:
    with pytest.raises(web.HTTPFound) as exc:
        await share(plugin, "/s/track/ytm")
    assert exc.value.location == "/"


async def test_missing_item_renders_404(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = None
    response = await share(plugin, "/s/track/ytm/nope")
    assert response.status == 404
    assert response.text is not None
    assert "Media Not Found" in response.text
    assert "The requested track could not be found" in response.text


async def test_lookup_error_renders_404(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.albums.get.side_effect = MediaNotFoundError("x")
    response = await share(plugin, "/s/albums/ytm/nope")
    assert response.status == 404


async def test_library_link_redirects_to_canonical(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = track("2429", mappings=(mapping("A/b.mp3", "fs--1", "filesystem_local"),))
    request = make_mocked_request("GET", "/s/track/library/2429?autoplay=1#3")
    with pytest.raises(web.HTTPMovedPermanently) as exc:
        await routes.handle_share_view(plugin, request)
    assert exc.value.location == "/s/track/fs--1/A%2Fb.mp3?autoplay=1"


async def test_library_link_without_canonical_renders(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = track("2429", mappings=(mapping("2429", "library"),))
    response = await share(plugin, "/s/track/library/2429")
    assert response.status == 200


async def test_track_page_embeds(plugin: GuestPlayerPlugin, mass: MagicMock, config_values: dict[str, object]) -> None:
    config_values.update({"site_name": "My <Music>", "autoplay": True})
    alb = album("The Album")
    mass.music.tracks.get.return_value = track(
        "vid", "ytm", "Title & Co", (mapping("vid", "ytm"),), album=alb, duration=125
    )
    response = await share(plugin, "/s/track/ytm/vid")
    assert response.status == 200
    text = response.text
    assert text is not None
    assert "<title>Title &amp; Co - My &lt;Music&gt;</title>" in text
    assert "Track by Artist • 2:05" in text
    assert '<meta property="og:url" content="https://music.example/s/track/ytm/vid">' in text
    assert "const AUTO_PLAY=true;" in text
    assert 'fetch("/api_guest/track/ytm/vid")' in text
    assert "main-content single-item" in text


async def test_fractional_duration_and_query(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    """Music Assistant stores measured lengths as floats, and its links carry a query."""
    item = track("vid", "ytm", "T", (mapping("vid", "ytm"),))
    item.duration = 125.6  # type: ignore[assignment]
    mass.music.tracks.get.return_value = item
    response = await share(plugin, "/s/track/ytm/vid?album=")
    assert response.status == 200
    assert response.text is not None
    assert "Track by Artist • 2:06" in response.text
    mass.music.tracks.get.assert_awaited_once_with("vid", "ytm")


async def test_album_page_uses_year_and_list_layout(
    plugin: GuestPlayerPlugin, mass: MagicMock, config_values: dict[str, object]
) -> None:
    config_values["embed_title_template"] = "{title} ({year})"
    mass.music.albums.get.return_value = album("Disc", year=1999)
    response = await share(plugin, "/s/album/ytm/al1")
    assert response.text is not None
    assert "<title>Disc (1999) - Music Assistant</title>" in response.text
    assert 'class="main-content" id="mainContent"' in response.text


async def test_radio_page(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.radio.get.return_value = radio()
    response = await share(plugin, "/s/radio/tunein/r1")
    assert response.status == 200


async def test_image_cached_after_first_fetch(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.metadata.get_thumbnail.return_value = b"jpeg"
    for _ in range(2):
        response = await routes.handle_image_guest(
            plugin, make_mocked_request("GET", "/image_guest/fs--1/covers/a%20b.jpg")
        )
        assert response.body == b"jpeg"
        assert response.content_type == "image/jpeg"
    mass.metadata.get_thumbnail.assert_awaited_once_with(path="covers/a b.jpg", provider="fs--1")


async def test_image_str_thumbnail_is_encoded(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.metadata.get_thumbnail.return_value = "data"
    response = await routes.handle_image_guest(plugin, make_mocked_request("GET", "/image_guest/ytm/x"))
    assert response.body == b"data"


async def test_image_leading_slash_round_trips(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    """Regression: absolute image paths used to lose their leading slash."""
    mass.metadata.get_thumbnail.return_value = b"jpeg"
    url = payload.image_url(track(images=(image("/music/x/cover.jpg", "fs--abs"),)))
    response = await routes.handle_image_guest(plugin, make_mocked_request("GET", url))
    assert response.body == b"jpeg"
    mass.metadata.get_thumbnail.assert_awaited_once_with(path="/music/x/cover.jpg", provider="fs--abs")


async def test_image_missing_path_is_rejected(plugin: GuestPlayerPlugin) -> None:
    response = await routes.handle_image_guest(plugin, make_mocked_request("GET", "/image_guest/ytm/"))
    assert response.status == 400


async def test_image_cache_evicts_oldest(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    routes._IMAGE_CACHE.update({("p", str(i)): b"" for i in range(routes.IMAGE_CACHE_LIMIT + 1)})
    mass.metadata.get_thumbnail.return_value = b"new"
    await routes.handle_image_guest(plugin, make_mocked_request("GET", "/image_guest/p/new"))
    assert ("p", "0") not in routes._IMAGE_CACHE
    assert ("p", str(routes.IMAGE_CACHE_EVICT)) in routes._IMAGE_CACHE
    assert routes._IMAGE_CACHE[("p", "new")] == b"new"


async def test_image_placeholder_on_error(
    plugin: GuestPlayerPlugin, mass: MagicMock, config_values: dict[str, object]
) -> None:
    config_values["theme_color"] = "#123456"
    mass.metadata.get_thumbnail.side_effect = FileNotFoundError("x")
    response = await routes.handle_image_guest(plugin, make_mocked_request("GET", "/image_guest/builtin/placeholder"))
    assert response.content_type == "image/svg+xml"
    assert response.text is not None
    assert 'stroke="#123456"' in response.text
    assert routes._IMAGE_CACHE == {}


async def test_image_invalid_path(plugin: GuestPlayerPlugin) -> None:
    response = await routes.handle_image_guest(plugin, make_mocked_request("GET", "/image_guest/x"))
    assert response.status == 400


async def test_stream_route_invalid(plugin: GuestPlayerPlugin) -> None:
    response = await routes.handle_stream_audio(plugin, make_mocked_request("GET", "/stream_guest/track/x"))
    assert response.status == 400


async def test_stream_route_passes_parts(
    plugin: GuestPlayerPlugin, mass: MagicMock, config_values: dict[str, object]
) -> None:
    config_values["cache_bypass"] = False
    sentinel = web.Response(text="ok")
    with patch.object(routes, "stream_track_audio", AsyncMock(return_value=sentinel)) as stream:
        request = make_mocked_request("GET", "/stream_guest/radios/fs--1/A%2520B/c.mp3")
        assert await routes.handle_stream_audio(plugin, request) is sentinel
    stream.assert_awaited_once_with(mass, request, "fs--1", "A B/c.mp3", media_type="radio", cache_bypass=False)
