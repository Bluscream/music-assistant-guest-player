"""Tests for the /api_guest JSON payload the web player loads."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import make_mocked_request
from music_assistant_models.errors import MediaNotFoundError

from guest_player import routes
from tests.conftest import album, image, mapping, music_provider, playlist, radio, track

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from aiohttp import web

    from guest_player import GuestPlayerPlugin


async def call(plugin: GuestPlayerPlugin, path: str) -> tuple[int, dict[str, Any]]:
    """Call the API handler and decode its JSON body."""
    response: web.Response = await routes.handle_api_info(plugin, make_mocked_request("GET", path))
    assert response.text is not None
    return response.status, json.loads(response.text)


def gen_of(*items: object) -> AsyncIterator[object]:
    """Wrap items in an async generator, like PlaylistController.tracks."""

    async def gen() -> AsyncIterator[object]:
        for item in items:
            yield item

    return gen()


@pytest.fixture(autouse=True)
def _providers(mass: MagicMock, config_values: dict[str, object]) -> None:
    mass.providers = [
        music_provider("ytm"),
        music_provider("fs--1", "filesystem_local"),
        music_provider("off", available=False),
    ]
    config_values["cache_bypass"] = False


async def test_invalid_path(plugin: GuestPlayerPlugin) -> None:
    status, body = await call(plugin, "/api_guest/track/ytm")
    assert status == 400
    assert body == {"error": "Invalid path"}


async def test_track(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = track(
        "1", mappings=(mapping("vid", "ytm"),), images=(image("https://i/x.jpg"),)
    )
    status, body = await call(plugin, "/api_guest/tracks/library/1")
    assert status == 200
    assert body["tracks"] == [
        {
            "id": "vid",
            "provider": "ytm",
            "name": "Song",
            "artist": "Artist",
            "duration": 180,
            "image": "https://i/x.jpg",
            "stream_url": "/stream_guest/track/ytm/vid",
        }
    ]
    mass.music.tracks.get.assert_awaited_once_with("1", "library")


async def test_track_without_mappings_uses_own_ids(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = track("x y", "ytm", artists=())
    _, body = await call(plugin, "/api_guest/track/ytm/x y")
    assert body["tracks"][0]["stream_url"] == "/stream_guest/track/ytm/x%20y"
    assert body["tracks"][0]["artist"] == ""


async def test_cache_bypass_adds_version(
    plugin: GuestPlayerPlugin, mass: MagicMock, config_values: dict[str, object]
) -> None:
    config_values["cache_bypass"] = True
    mass.music.tracks.get.return_value = track("1", mappings=(mapping("vid", "ytm"),))
    _, body = await call(plugin, "/api_guest/track/library/1")
    assert body["tracks"][0]["stream_url"].startswith("/stream_guest/track/ytm/vid?v=")


async def test_album_skips_unplayable_and_falls_back(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.albums.get.return_value = album(artists=("Album Artist",))
    mass.music.albums.tracks = AsyncMock(
        return_value=[
            track("1", mappings=(mapping("a", "off"), mapping("b", "ytm", available=False))),
            track("2", "ytm", artists=()),
            track("3", "gone", mappings=(mapping("c", "off"),)),
        ]
    )
    _, body = await call(plugin, "/api_guest/album/library/al1")
    tracks = body["tracks"]
    assert [(t["provider"], t["id"]) for t in tracks] == [("ytm", "b"), ("ytm", "2")]
    assert tracks[1]["artist"] == "Album Artist"
    assert tracks[0]["image"] == "/image_guest/builtin/placeholder"


async def test_album_prefers_available_mapping(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.albums.get.return_value = album()
    mass.music.albums.tracks = AsyncMock(
        return_value=[
            track("1", mappings=(mapping("x", "ytm", available=False), mapping("y.mp3", "fs--1", "filesystem_local")))
        ]
    )
    _, body = await call(plugin, "/api_guest/album/library/al1")
    assert (body["tracks"][0]["provider"], body["tracks"][0]["id"]) == ("fs--1", "y.mp3")


async def test_playlist_tracks_and_radio(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.playlists.get.return_value = playlist()
    mass.music.playlists.tracks = MagicMock(
        return_value=gen_of(
            track("1", mappings=(mapping("v1", "ytm"),)),
            radio("r1", "tunein"),
            track("2", "builtin"),
        )
    )
    _, body = await call(plugin, "/api_guest/playlist/library/p1")
    tracks = body["tracks"]
    assert len(tracks) == 2
    assert tracks[0] | {"stream_url": ""} == {
        "id": "v1",
        "provider": "ytm",
        "name": "Song",
        "artist": "Artist",
        "duration": 180,
        "media_type": "track",
        "image": "/image_guest/builtin/placeholder",
        "stream_url": "",
    }
    assert tracks[1]["artist"] == "Live Radio"
    assert tracks[1]["duration"] == 0
    assert tracks[1]["stream_url"] == "/stream_guest/radio/tunein/r1"


async def test_playlist_uri_items(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.playlists.get.return_value = playlist()
    mass.music.playlists.tracks = MagicMock(
        return_value=gen_of(
            track("filesystem_local://track/A/b.mp3", "builtin"),
            track("ytm://track/abc", "builtin"),
            track("spotify://track/zzz", "builtin"),
        )
    )
    _, body = await call(plugin, "/api_guest/playlist/library/p1")
    assert [(t["provider"], t["id"]) for t in body["tracks"]] == [("fs--1", "A/b.mp3"), ("ytm", "abc")]


async def test_playlist_uri_item_uses_library_mappings(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.playlists.get.return_value = playlist()
    mass.music.playlists.tracks = MagicMock(return_value=gen_of(track("ytm://track/abc", "builtin")))
    mass.music.tracks.get_library_item_by_prov_id.return_value = track("9", mappings=(mapping("abc-hq", "ytm"),))
    _, body = await call(plugin, "/api_guest/playlist/library/p1")
    assert body["tracks"][0]["id"] == "abc-hq"
    mass.music.tracks.get_library_item_by_prov_id.assert_awaited_once_with("abc", "ytm")


async def test_playlist_library_track_without_mappings(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.playlists.get.return_value = playlist()
    mass.music.playlists.tracks = MagicMock(return_value=gen_of(track("5", "library"), track("6", "library")))
    mass.music.tracks.get_library_item.side_effect = [
        track("5", mappings=(mapping("v5", "ytm"),)),
        MediaNotFoundError("gone"),
    ]
    _, body = await call(plugin, "/api_guest/playlist/library/p1")
    assert [t["id"] for t in body["tracks"]] == ["v5"]


async def test_playlist_track_on_own_active_provider(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.playlists.get.return_value = playlist()
    mass.music.playlists.tracks = MagicMock(return_value=gen_of(track("vid", "ytm"), track("x", "off")))
    _, body = await call(plugin, "/api_guest/playlist/ytm/p1")
    assert [(t["provider"], t["id"]) for t in body["tracks"]] == [("ytm", "vid")]


async def test_playlist_uri_with_instance_id(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.providers.append(music_provider("solo", "domain_x"))
    mass.music.playlists.get.return_value = playlist()
    mass.music.playlists.tracks = MagicMock(return_value=gen_of(track("solo://track/q", "builtin")))
    _, body = await call(plugin, "/api_guest/playlist/library/p1")
    assert [(t["provider"], t["id"]) for t in body["tracks"]] == [("solo", "q")]


async def test_artist(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.artists.tracks = AsyncMock(return_value=[track("1", mappings=(mapping("v", "ytm"),)), track("2", "ytm")])
    _, body = await call(plugin, "/api_guest/artist/library/a1")
    # Without a mapping the track is streamed via the provider the link named.
    assert [(t["provider"], t["id"]) for t in body["tracks"]] == [("ytm", "v"), ("library", "2")]


async def test_radio(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.radio.get.return_value = radio("r1", "library", (mapping("st", "tunein"),))
    _, body = await call(plugin, "/api_guest/radio/library/r1")
    assert body["tracks"] == [
        {
            "id": "st",
            "provider": "tunein",
            "name": "Station",
            "artist": "Live Radio",
            "duration": 0,
            "image": "/image_guest/builtin/placeholder",
            "stream_url": "/stream_guest/radio/tunein/st",
        }
    ]


async def test_error_returns_500(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.side_effect = MediaNotFoundError("nope")
    status, body = await call(plugin, "/api_guest/track/ytm/1")
    assert status == 500
    assert body == {"error": "nope"}


async def test_resolve_url_missing(plugin: GuestPlayerPlugin) -> None:
    status, body = await call(plugin, "/api_guest/resolve_url")
    assert status == 400
    assert body == {"error": "Missing url parameter"}


async def test_resolve_url_to_canonical(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = track("2429", mappings=(mapping("A/b.mp3", "fs--1", "filesystem_local"),))
    status, body = await call(plugin, "/api_guest/resolve_url/?url=https://x/%23/tracks/2429")
    assert status == 200
    assert body == {"canonical_url": "https://music.example/s/track/fs--1/A%2Fb.mp3"}


async def test_resolve_url_keeps_reference_without_canonical(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.albums.get.return_value = album()
    mass.music.albums.get.return_value.provider_mappings = {mapping("1", "library")}
    _, body = await call(plugin, "/api_guest/resolve_url?url=library://album/7")
    assert body == {"canonical_url": "https://music.example/s/album/library/7"}


async def test_resolve_url_unknown_or_failing(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    _, body = await call(plugin, "/api_guest/resolve_url?url=nonsense")
    assert body == {"canonical_url": None}
    mass.music.playlists.get.return_value = None
    _, body = await call(plugin, "/api_guest/resolve_url?url=library://playlist/1")
    assert body == {"canonical_url": None}
    mass.music.artists.get.side_effect = MediaNotFoundError("x")
    _, body = await call(plugin, "/api_guest/resolve_url?url=library://artist/1")
    assert body == {"canonical_url": None}


async def test_resolve_media_item_unknown_type(plugin: GuestPlayerPlugin) -> None:
    assert await routes.resolve_media_item(plugin, "podcast", "x", "1") is None
