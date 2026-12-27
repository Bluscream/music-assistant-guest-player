"""Unit tests for the pure URL, mapping and config helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from aiohttp.test_utils import make_mocked_request
from music_assistant_models.media_items import ItemMapping

from guest_player import config, payload, routes, stream
from tests.conftest import album, image, mapping, track

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator
    from unittest.mock import MagicMock

    from guest_player import GuestPlayerPlugin


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("tracks", "track"),
        ("Albums", "album"),
        ("PLAYLISTS", "playlist"),
        ("artists", "artist"),
        ("radios", "radio"),
        ("track", "track"),
        ("podcast", "podcast"),
    ],
)
def test_normalize_media_type(raw: str, expected: str) -> None:
    assert routes.normalize_media_type(raw) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://music.example/#/tracks/2429", ("track", "library", "2429")),
        ("#/playlists/280", ("playlist", "library", "280")),
        ("https://music.example/#/albums/ytm/abc/def", ("album", "ytm", "abc/def")),
        ("https://m.example/#/tracks/ytm--kRsC/Q-2x9?album=", ("track", "ytm--kRsC", "Q-2x9")),
        ("https://m.example/#/tracks/ytm--kRsC/Q-2x9?album=library://album/7", ("track", "ytm--kRsC", "Q-2x9")),
        ("https://m.example/#/tracks/2429?album=", ("track", "library", "2429")),
        ("https://m.example/#/tracks/2429/?album=", ("track", "library", "2429")),
        ("https://m.example/#/tracks/fs--1/A%2Fwhat%3F.mp3?album=", ("track", "fs--1", "A/what?.mp3")),
        ("https://m.example/s/track/ytm--kRsC/Q-2x9?album=#3", ("track", "ytm--kRsC", "Q-2x9")),
        ("https://m.example/s/track/library/2429", ("track", "library", "2429")),
        ("/s/tracks/filesystem_local--x/Artist%2FSong.mp3", ("track", "filesystem_local--x", "Artist/Song.mp3")),
        ("library://track/2429", ("track", "library", "2429")),
        ("ytmusic_free://track/VkXMXcZu_UI", ("track", "ytmusic_free", "VkXMXcZu_UI")),
        ("filesystem_local--abc://radio/x", ("radio", "filesystem_local", "x")),
        ("  library://album/7  ", ("album", "library", "7")),
    ],
)
def test_parse_share_reference(raw: str, expected: tuple[str, str, str]) -> None:
    assert routes.parse_share_reference(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "https://example.com/nothing", "mailto:x@y"])
def test_parse_share_reference_rejects(raw: str) -> None:
    assert routes.parse_share_reference(raw) is None


def test_canonical_mapping_prefers_filesystem() -> None:
    item = track(
        mappings=(mapping("cloud", "ytm"), mapping("Artist/Song.mp3", "filesystem_local--1", "filesystem_local"))
    )
    pm = routes.get_canonical_provider_mapping(item)
    assert pm is not None
    assert pm.provider_instance == "filesystem_local--1"


def test_canonical_mapping_skips_unavailable_filesystem() -> None:
    item = track(
        mappings=(
            mapping("gone.mp3", "filesystem_local--1", "filesystem_local", available=False),
            mapping("cloud", "ytm"),
        )
    )
    pm = routes.get_canonical_provider_mapping(item)
    assert pm is not None
    assert pm.provider_instance == "ytm"


def test_canonical_mapping_falls_back_to_unavailable_non_library() -> None:
    item = track(mappings=(mapping("1", "library"), mapping("cloud", "ytm", available=False)))
    pm = routes.get_canonical_provider_mapping(item)
    assert pm is not None
    assert pm.item_id == "cloud"


def test_canonical_mapping_none_for_library_only() -> None:
    assert (
        routes.get_canonical_provider_mapping(track(mappings=(mapping("1", "library"), mapping("2", "builtin"))))
        is None
    )


def test_canonical_path_quotes_item_id() -> None:
    item = track(mappings=(mapping("Artist/Song #1.mp3", "filesystem_local--1", "filesystem_local"),))
    assert routes.canonical_path("track", item) == "/s/track/filesystem_local--1/Artist%2FSong%20%231.mp3"


def test_canonical_path_none_without_mapping() -> None:
    assert routes.canonical_path("track", track()) is None


def test_image_url_remote_path_passes_through() -> None:
    assert payload.image_url(track(images=(image("https://img.example/a.jpg"),))) == "https://img.example/a.jpg"


def test_image_url_local_path_goes_through_image_route() -> None:
    url = payload.image_url(track(images=(image("/music/a b.jpg", "filesystem_local--1"),)))
    assert url == "/image_guest/filesystem_local--1/%2Fmusic%2Fa%20b.jpg"


def test_image_url_uses_album_image() -> None:
    alb = ItemMapping(item_id="al", provider="ytm", name="Album", image=image("https://img.example/album.jpg"))
    assert payload.image_url(track(album=alb)) == "https://img.example/album.jpg"


def test_image_url_placeholder() -> None:
    assert payload.image_url(track()) == payload.PLACEHOLDER_IMAGE


def test_first_artist_name() -> None:
    assert payload.first_artist_name(album(artists=("A", "B")).artists) == "A"
    assert payload.first_artist_name([]) == ""


async def test_collect_tracks_from_coroutine() -> None:
    async def coro() -> list[int]:
        return [1, 2]

    assert await payload.collect_tracks(coro()) == [1, 2]


async def test_collect_tracks_from_async_generator() -> None:
    async def gen() -> AsyncIterator[int]:
        for i in (1, 2, 3):
            yield i

    assert await payload.collect_tracks(gen()) == [1, 2, 3]


async def test_collect_tracks_from_plain_iterables() -> None:
    def gen() -> Iterator[int]:
        yield 4

    assert await payload.collect_tracks((1, 2)) == [1, 2]
    assert await payload.collect_tracks(gen()) == [4]


def test_base_url_from_config(plugin: GuestPlayerPlugin, config_values: dict[str, object]) -> None:
    config_values["public_base_url"] = "  https://music.example/  "
    request = make_mocked_request("GET", "/s", headers={"Host": "internal:8095"})
    assert routes.get_request_base_url(plugin, request) == "https://music.example"


def test_base_url_from_forwarded_headers(plugin: GuestPlayerPlugin, config_values: dict[str, object]) -> None:
    config_values["public_base_url"] = ""
    request = make_mocked_request(
        "GET", "/s", headers={"Host": "internal:8095", "X-Forwarded-Proto": "https", "X-Forwarded-Host": "m.example"}
    )
    assert routes.get_request_base_url(plugin, request) == "https://m.example"


def test_base_url_from_host(plugin: GuestPlayerPlugin, config_values: dict[str, object]) -> None:
    config_values["public_base_url"] = None
    request = make_mocked_request("GET", "/s", headers={"Host": "internal:8095"})
    assert routes.get_request_base_url(plugin, request) == "http://internal:8095"


@pytest.mark.parametrize(("raw", "expected"), [(None, 0), ("12", 12), ("12.9", 12), ("abc", 0), ("", 0)])
def test_parse_offset(raw: str | None, expected: int) -> None:
    assert stream.parse_offset(raw) == expected


@pytest.mark.parametrize(
    ("uri", "expected"),
    [("ytm://track/abc", ("ytm", "abc")), ("ytm://abc", ("ytm", "abc")), ("fs://track/a/b.mp3", ("fs", "a/b.mp3"))],
)
def test_split_item_uri(uri: str, expected: tuple[str, str]) -> None:
    assert stream.split_item_uri(uri) == expected


def test_config_getters(plugin: GuestPlayerPlugin, config_values: dict[str, object]) -> None:
    config_values.update({"s": 5, "b": 0, "n": None})
    assert config.get_str(plugin.config, "s", "d") == "5"
    assert config.get_str(plugin.config, "missing", "d") == "d"
    assert config.get_str(plugin.config, "n", "d") == "d"
    assert config.get_bool(plugin.config, "b", default=True) is False
    assert config.get_bool(plugin.config, "n", default=True) is True


async def test_config_entries(mass: MagicMock) -> None:
    entries = await config.get_config_entries(mass)
    keys = [e.key for e in entries]
    assert keys == [
        config.CONF_PUBLIC_BASE_URL,
        config.CONF_SITE_NAME,
        config.CONF_THEME_COLOR,
        config.CONF_CACHE_BYPASS,
        config.CONF_AUTOPLAY,
        config.CONF_SHOW_LYRICS,
        config.CONF_EMBED_AUTHOR_TEMPLATE,
        config.CONF_EMBED_TITLE_TEMPLATE,
        config.CONF_EMBED_DESC_TEMPLATE,
        config.CONF_EMBED_FOOTER_TEMPLATE,
    ]
    assert all(not e.required for e in entries)
    assert entries[2].default_value == config.DEFAULT_THEME_COLOR
