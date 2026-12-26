"""Regression tests: one per bug that was fixed, named after what broke."""

from __future__ import annotations

import asyncio
import inspect
import json
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

from aiohttp.test_utils import make_mocked_request
from music_assistant.controllers.music.media.albums import AlbumsController
from music_assistant.controllers.music.media.artists import ArtistsController
from music_assistant.controllers.music.media.playlists import PlaylistController
from music_assistant.controllers.music.media.tracks import TracksController
from music_assistant_models.background_task import BackgroundTask
from music_assistant_models.enums import TaskStatus

import guest_player
from guest_player import routes
from tests.conftest import album, mapping, music_provider, playlist, track

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable

    import pytest

    from guest_player import GuestPlayerPlugin


async def _gen(*items: object) -> AsyncIterator[object]:
    for item in items:
        yield item


def test_ma_211_tracks_methods_have_the_shapes_collect_tracks_handles() -> None:
    """MA 2.10 turned albums/artists ``tracks()`` into coroutines, MA 2.11 the playlists' one too."""
    assert inspect.iscoroutinefunction(AlbumsController.tracks)
    assert inspect.iscoroutinefunction(ArtistsController.tracks)
    assert inspect.iscoroutinefunction(PlaylistController.tracks)


async def test_album_tracks_returned_as_coroutine(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    """Iterating the album coroutine with ``async for`` used to fail the whole album payload."""
    mass.providers = [music_provider("ytm")]
    mass.music.albums.get.return_value = album()
    mass.music.albums.tracks = AsyncMock(return_value=[track("1", mappings=(mapping("v", "ytm"),))])
    response = await routes.handle_api_info(plugin, make_mocked_request("GET", "/api_guest/album/library/al1"))
    assert response.status == 200
    assert response.text is not None
    assert [t["id"] for t in json.loads(response.text)["tracks"]] == ["v"]


async def test_track_without_duration_is_zero_not_null(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    """A null duration made the player treat album tracks as live streams."""
    mass.providers = [music_provider("ytm")]
    mass.music.albums.get.return_value = album()
    mass.music.albums.tracks = AsyncMock(return_value=[track("1", mappings=(mapping("v", "ytm"),), duration=0)])
    response = await routes.handle_api_info(plugin, make_mocked_request("GET", "/api_guest/album/library/al1"))
    assert response.text is not None
    assert json.loads(response.text)["tracks"][0]["duration"] == 0


async def test_zero_channel_tracks_do_not_fail_the_batch(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    """MA's quality ranking divides by the channel count, so one unreadable file failed a whole batch."""
    mass.music.playlists.iter_library_items = MagicMock(return_value=_gen())
    mass.music.playlists.create_playlist.return_value = playlist(guest_player.ALL_TRACKS_PLAYLIST, "1")
    mass.music.tracks.iter_library_items = MagicMock(
        return_value=_gen(track("1", mappings=(mapping("a"),)), track("2", mappings=(mapping("b", channels=0),)))
    )
    await plugin._ensure_all_tracks_playlist()
    mass.music.playlists.add_playlist_tracks.assert_awaited_once_with("1", ["library://track/1"])


async def test_failed_background_batch_is_not_reported_as_success(
    plugin: GuestPlayerPlugin, mass: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    """Since MA 2.10 ``add_playlist_tracks`` returns a background task; its failure used to go unnoticed."""
    mass.music.playlists.iter_library_items = MagicMock(return_value=_gen())
    mass.music.playlists.create_playlist.return_value = playlist(guest_player.ALL_TRACKS_PLAYLIST, "1")
    mass.music.tracks.iter_library_items = MagicMock(return_value=_gen(track("1")))
    mass.music.playlists.add_playlist_tracks.return_value = BackgroundTask(
        id="t", name="add", status=TaskStatus.FAILED, last_error="division by zero"
    )
    mass.subscribe.return_value = MagicMock()
    await plugin._ensure_all_tracks_playlist()
    assert "failed: division by zero" in caplog.text
    assert "Successfully populated" not in caplog.text


async def test_batches_wait_for_previous_task(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    """Batches were fired back to back; each must finish before the next is queued."""
    order: list[str] = []
    running = BackgroundTask(id="t1", name="add", status=TaskStatus.RUNNING)
    done = BackgroundTask(id="t2", name="add", status=TaskStatus.SUCCESS)
    callbacks: list[Callable[[object], None]] = []

    def subscribe(cb: Callable[[object], None], _filter: object) -> MagicMock:
        callbacks.append(cb)
        return MagicMock()

    async def add(_pid: str, uris: list[str]) -> BackgroundTask:
        order.append(f"add {len(uris)}")
        if len(order) == 1:
            plugin.mass.loop.call_soon(finish)
            return running
        return done

    def finish() -> None:
        order.append("finished")
        running.status = TaskStatus.SUCCESS
        for cb in callbacks:
            cb(None)

    mass.loop = asyncio.get_running_loop()
    mass.subscribe.side_effect = subscribe
    mass.music.playlists.iter_library_items = MagicMock(return_value=_gen())
    mass.music.playlists.create_playlist.return_value = playlist(guest_player.ALL_TRACKS_PLAYLIST, "1")
    mass.music.tracks.iter_library_items = MagicMock(return_value=_gen(*[track(str(i)) for i in range(201)]))
    mass.music.playlists.add_playlist_tracks = AsyncMock(side_effect=add)
    await plugin._ensure_all_tracks_playlist()
    assert order == ["add 200", "finished", "add 1"]


async def test_library_playlist_track_mappings_use_existing_controller_api(
    plugin: GuestPlayerPlugin, mass: MagicMock
) -> None:
    """``tracks.get_provider_mappings`` / ``get_by_provider_item_id`` do not exist in MA 2.10.

    The calls raised AttributeError, which was swallowed, so such playlist entries were always skipped.
    """
    assert not hasattr(TracksController, "get_provider_mappings")
    assert not hasattr(TracksController, "get_by_provider_item_id")
    assert hasattr(TracksController, "get_library_item")
    assert hasattr(TracksController, "get_library_item_by_prov_id")
    mass.providers = [music_provider("ytm")]
    mass.music.playlists.get.return_value = playlist()
    mass.music.playlists.tracks = MagicMock(return_value=_gen(track("5", "library")))
    mass.music.tracks.get_library_item.return_value = track("5", mappings=(mapping("v5", "ytm"),))
    response = await routes.handle_api_info(plugin, make_mocked_request("GET", "/api_guest/playlist/library/p1"))
    assert response.text is not None
    assert [t["id"] for t in json.loads(response.text)["tracks"]] == ["v5"]
