"""Shared fixtures: a Guest Player plugin wired to a mocked Music Assistant, plus model builders."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest
from music_assistant.models.music_provider import MusicProvider
from music_assistant_models.enums import ImageType
from music_assistant_models.media_items import (
    Album,
    Artist,
    AudioFormat,
    ItemMapping,
    MediaItemImage,
    MediaItemMetadata,
    Playlist,
    ProviderMapping,
    Radio,
    Track,
)
from music_assistant_models.unique_list import UniqueList

from guest_player import GuestPlayerPlugin, routes

if TYPE_CHECKING:
    from collections.abc import Iterator


def mapping(
    item_id: str,
    instance: str = "ytm",
    domain: str | None = None,
    *,
    available: bool = True,
    channels: int = 2,
) -> ProviderMapping:
    """Build a provider mapping; the domain defaults to the instance id."""
    return ProviderMapping(
        item_id=item_id,
        provider_domain=domain or instance,
        provider_instance=instance,
        available=available,
        audio_format=AudioFormat(channels=channels),
    )


def image(path: str, provider: str = "ytm") -> MediaItemImage:
    """Build a thumbnail image."""
    return MediaItemImage(type=ImageType.THUMB, path=path, provider=provider)


def track(  # noqa: PLR0913  test builder: every field is an optional override
    item_id: str = "1",
    provider: str = "library",
    name: str = "Song",
    mappings: tuple[ProviderMapping, ...] = (),
    *,
    artists: tuple[str, ...] = ("Artist",),
    album: Album | ItemMapping | None = None,
    duration: int = 180,
    images: tuple[MediaItemImage, ...] = (),
) -> Track:
    """Build a track."""
    return Track(
        item_id=item_id,
        provider=provider,
        name=name,
        provider_mappings=set(mappings),
        artists=UniqueList([artist(a) for a in artists]),
        album=album,
        duration=duration,
        metadata=MediaItemMetadata(images=UniqueList(images) or None),
    )


def artist(name: str = "Artist", item_id: str = "a1") -> Artist:
    """Build an artist."""
    return Artist(item_id=item_id, provider="library", name=name, provider_mappings=set())


def album(
    name: str = "Album", item_id: str = "al1", *, artists: tuple[str, ...] = ("Artist",), year: int | None = None
) -> Album:
    """Build an album."""
    return Album(
        item_id=item_id,
        provider="library",
        name=name,
        provider_mappings={mapping(item_id)},
        artists=UniqueList([artist(a) for a in artists]),
        year=year,
    )


def playlist(name: str = "Mix", item_id: str = "p1") -> Playlist:
    """Build a playlist."""
    return Playlist(item_id=item_id, provider="library", name=name, provider_mappings={mapping(item_id, "builtin")})


def radio(item_id: str = "r1", provider: str = "tunein", mappings: tuple[ProviderMapping, ...] = ()) -> Radio:
    """Build a radio station."""
    return Radio(item_id=item_id, provider=provider, name="Station", provider_mappings=set(mappings))


def music_provider(instance_id: str, domain: str | None = None, *, available: bool = True) -> MagicMock:
    """Build a mocked music provider instance."""
    prov = MagicMock(spec=MusicProvider)
    prov.instance_id = instance_id
    prov.domain = domain or instance_id
    prov.available = available
    prov.get_stream_details = AsyncMock(return_value=None)
    return prov


class FakeConfig:
    """Provider config stand-in reading from a dict."""

    def __init__(self, values: dict[str, object]) -> None:
        """Store the values."""
        self.values = values
        self.instance_id = "guest_player"
        self.name = "Guest Player"

    def get_value(self, key: str, default: object = None) -> object:
        """Return a value or the default."""
        return self.values.get(key, default)


@pytest.fixture
def config_values() -> dict[str, object]:
    """Config values the plugin is created with; tests mutate it."""
    return {"public_base_url": "https://music.example"}


@pytest.fixture
def mass() -> MagicMock:
    """Mocked Music Assistant with async controllers."""
    m = MagicMock()
    m.providers = []
    m.get_provider = MagicMock(return_value=None)
    m.metadata.get_thumbnail = AsyncMock()
    for ctrl in ("tracks", "albums", "playlists", "artists", "radio"):
        getattr(m.music, ctrl).get = AsyncMock()
    m.music.tracks.get_library_item = AsyncMock()
    m.music.tracks.get_library_item_by_prov_id = AsyncMock(return_value=None)
    m.music.playlists.create_playlist = AsyncMock()
    m.music.playlists.add_playlist_tracks = AsyncMock(return_value=None)
    return m


@pytest.fixture
def plugin(mass: MagicMock, config_values: dict[str, object]) -> GuestPlayerPlugin:
    """A plugin instance on the mocked server."""
    manifest = MagicMock()
    manifest.domain = "guest_player"
    return GuestPlayerPlugin(mass, manifest, FakeConfig(config_values), set())  # type: ignore[arg-type]  # FakeConfig duck-types ProviderConfig


@pytest.fixture(autouse=True)
def _clear_image_cache() -> Iterator[None]:
    """Keep the module-level image cache from leaking between tests."""
    routes._IMAGE_CACHE.clear()
    yield
    routes._IMAGE_CACHE.clear()
