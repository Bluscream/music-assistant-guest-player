"""Tests for the provider lifecycle and the 'All Library Tracks' playlist sync."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiohttp.test_utils import make_mocked_request
from music_assistant_models.background_task import BackgroundTask
from music_assistant_models.enums import EventType, TaskStatus
from music_assistant_models.errors import MediaNotFoundError

import guest_player
from guest_player import GuestPlayerPlugin
from tests.conftest import mapping, playlist, track

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Callable


def gen_of(*items: object) -> Callable[..., AsyncIterator[object]]:
    """Return a callable producing an async generator over items, like iter_library_items."""

    async def gen(*_args: object, **_kwargs: object) -> AsyncIterator[object]:
        for item in items:
            yield item

    return gen


def task(status: TaskStatus, last_error: str | None = None) -> BackgroundTask:
    """Build a background task in the given state."""
    return BackgroundTask(id="t", name="add", status=status, last_error=last_error)


class EventBus:
    """Collects mass.subscribe callbacks so a test can fire events."""

    def __init__(self, mass: MagicMock) -> None:
        """Hook into the mocked server."""
        self.callbacks: list[Callable[[object], None]] = []
        self.unsubscribed = 0
        mass.subscribe.side_effect = self.subscribe

    def subscribe(self, cb: Callable[[object], None], event_filter: object) -> Callable[[], None]:
        """Record a subscription."""
        assert event_filter == EventType.TASKS_UPDATED
        self.callbacks.append(cb)

        def unsubscribe() -> None:
            self.unsubscribed += 1
            self.callbacks.remove(cb)

        return unsubscribe

    def fire(self) -> None:
        """Signal a TASKS_UPDATED event."""
        for cb in list(self.callbacks):
            cb(object())


@pytest.fixture
def bus(mass: MagicMock) -> EventBus:
    """Event bus on the mocked server."""
    return EventBus(mass)


async def test_setup_returns_plugin(mass: MagicMock) -> None:
    manifest = MagicMock()
    manifest.domain = "guest_player"
    config = MagicMock()
    config.get_value.return_value = None
    prov = await guest_player.setup(mass, manifest, config)
    assert isinstance(prov, GuestPlayerPlugin)


async def test_get_config_entries(plugin: GuestPlayerPlugin) -> None:
    entries = await plugin.get_config_entries()
    assert entries[0].key == "public_base_url"


async def test_routes_registered_and_unregistered(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    unregisters = [MagicMock() for _ in guest_player.GUEST_ROUTES]
    mass.webserver.register_dynamic_route.side_effect = unregisters
    created: list[asyncio.Task[None]] = []

    def create_task(coro: object) -> asyncio.Task[None]:
        t: asyncio.Task[None] = asyncio.get_running_loop().create_task(asyncio.sleep(3600))
        coro.close()  # type: ignore[attr-defined]  # the playlist sync coroutine is not under test here
        created.append(t)
        return t

    mass.loop.create_task.side_effect = create_task
    await plugin.loaded_in_mass()
    paths = [c.args[0] for c in mass.webserver.register_dynamic_route.call_args_list]
    assert paths == ["/s/*", "/s", "/s/", "/stream_guest/*", "/api_guest/*", "/image_guest/*"]

    await plugin.unload()
    for unregister in unregisters:
        unregister.assert_called_once_with()
    await asyncio.sleep(0)
    assert created[0].cancelled()
    await plugin.unload()  # a second unload is harmless


async def test_unload_before_load(plugin: GuestPlayerPlugin) -> None:
    await plugin.unload(is_removed=True)


@pytest.mark.parametrize(
    ("path", "handler"),
    [
        ("/stream_guest/track/a/b", "handle_stream_audio"),
        ("/api_guest/track/a/b", "handle_api_info"),
        ("/image_guest/a/b", "handle_image_guest"),
        ("/s", "handle_share_view"),
        ("/s/track/a/b", "handle_share_view"),
    ],
)
async def test_dispatch(plugin: GuestPlayerPlugin, monkeypatch: pytest.MonkeyPatch, path: str, handler: str) -> None:
    sentinel = object()
    mock = AsyncMock(return_value=sentinel)
    monkeypatch.setattr(guest_player, handler, mock)
    request = make_mocked_request("GET", path)
    assert await plugin._dispatch(request) is sentinel
    mock.assert_awaited_once_with(plugin, request)


async def test_dispatch_unknown(plugin: GuestPlayerPlugin) -> None:
    response = await plugin._dispatch(make_mocked_request("GET", "/sx"))
    assert response.status == 404


async def test_wait_for_task_none_is_done(plugin: GuestPlayerPlugin) -> None:
    assert await plugin._wait_for_task(None) is True


async def test_wait_for_task_old_version_object(plugin: GuestPlayerPlugin) -> None:
    assert await plugin._wait_for_task(object()) is True  # type: ignore[arg-type]  # pre-2.10 servers return other objects


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (TaskStatus.SUCCESS, True),
        (TaskStatus.PARTIAL_SUCCESS, True),
        (TaskStatus.FAILED, False),
        (TaskStatus.CANCELLED, False),
    ],
)
async def test_wait_for_task_finished(
    plugin: GuestPlayerPlugin,
    bus: EventBus,
    status: TaskStatus,
    expected: bool,  # noqa: FBT001  pytest parameter
) -> None:
    assert await plugin._wait_for_task(task(status)) is expected
    assert bus.unsubscribed == 1


async def test_wait_for_task_completes_on_event(plugin: GuestPlayerPlugin, bus: EventBus) -> None:
    t = task(TaskStatus.PENDING)
    waiter = asyncio.create_task(plugin._wait_for_task(t))
    await asyncio.sleep(0)
    t.status = TaskStatus.RUNNING
    bus.fire()
    await asyncio.sleep(0)
    assert not waiter.done()
    t.status = TaskStatus.SUCCESS
    bus.fire()
    assert await waiter is True
    assert bus.callbacks == []


async def test_wait_for_task_timeout(plugin: GuestPlayerPlugin, bus: EventBus) -> None:
    assert await plugin._wait_for_task(task(TaskStatus.RUNNING), max_wait=0.01) is False
    assert bus.unsubscribed == 1


def _finishing(statuses: list[TaskStatus]) -> AsyncMock:
    """add_playlist_tracks mock returning tasks that are already finished with the given states."""
    return AsyncMock(side_effect=[task(s, "boom" if s == TaskStatus.FAILED else None) for s in statuses])


async def test_playlist_created_and_populated_in_batches(
    plugin: GuestPlayerPlugin, mass: MagicMock, bus: EventBus, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    tracks = [track(str(i), mappings=(mapping(str(i)),)) for i in range(450)]
    mass.music.playlists.iter_library_items = gen_of(playlist("Other"))
    mass.music.playlists.create_playlist.return_value = playlist(guest_player.ALL_TRACKS_PLAYLIST, "77")
    mass.music.tracks.iter_library_items = gen_of(*tracks)
    mass.music.playlists.add_playlist_tracks = _finishing([TaskStatus.SUCCESS] * 3)

    await plugin._ensure_all_tracks_playlist()

    mass.music.playlists.create_playlist.assert_awaited_once_with(
        name="All Library Tracks", provider_instance_or_domain="builtin"
    )
    calls = mass.music.playlists.add_playlist_tracks.await_args_list
    assert [len(c.args[1]) for c in calls] == [200, 200, 50]
    assert all(c.args[0] == "77" for c in calls)
    assert calls[0].args[1][0] == "library://track/0"
    assert bus.unsubscribed == 3
    assert "Successfully populated 'All Library Tracks' playlist with 450 tracks." in caplog.text


async def test_failed_batches_are_counted(
    plugin: GuestPlayerPlugin, mass: MagicMock, bus: EventBus, caplog: pytest.LogCaptureFixture
) -> None:
    mass.music.playlists.iter_library_items = gen_of(playlist(guest_player.ALL_TRACKS_PLAYLIST, "5"))
    mass.music.playlists.tracks = gen_of()
    mass.music.tracks.iter_library_items = gen_of(*[track(str(i)) for i in range(401)])
    mass.music.playlists.add_playlist_tracks = _finishing([TaskStatus.FAILED, TaskStatus.SUCCESS, TaskStatus.CANCELLED])

    await plugin._ensure_all_tracks_playlist()

    mass.music.playlists.create_playlist.assert_not_awaited()
    assert "Adding tracks 1-200 to 'All Library Tracks' failed: boom" in caplog.text
    assert "Adding tracks 401-401 to 'All Library Tracks' failed: None" in caplog.text
    assert "'All Library Tracks' populated with 2 failed batch(es)." in caplog.text
    assert bus.unsubscribed == 3


async def test_skips_unreadable_tracks(
    plugin: GuestPlayerPlugin, mass: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    mass.music.playlists.iter_library_items = gen_of()
    mass.music.playlists.create_playlist.return_value = playlist(guest_player.ALL_TRACKS_PLAYLIST, "1")
    mass.music.tracks.iter_library_items = gen_of(
        track("1", name="Good", mappings=(mapping("a"),)),
        track("2", name="Broken", mappings=(mapping("b"), mapping("c", "fs", channels=0))),
    )
    await plugin._ensure_all_tracks_playlist()
    mass.music.playlists.add_playlist_tracks.assert_awaited_once_with("1", ["library://track/1"])
    assert "Skipping 1 library tracks with unreadable audio (0 channels), e.g. Broken" in caplog.text


async def test_already_populated_is_left_alone(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.playlists.iter_library_items = gen_of(playlist(guest_player.ALL_TRACKS_PLAYLIST, "5"))
    mass.music.playlists.tracks = AsyncMock(return_value=[track()])
    tracks_iter = MagicMock()
    mass.music.tracks.iter_library_items = tracks_iter
    await plugin._ensure_all_tracks_playlist()
    tracks_iter.assert_not_called()
    mass.music.playlists.add_playlist_tracks.assert_not_awaited()


async def test_failure_is_logged_not_raised(
    plugin: GuestPlayerPlugin, mass: MagicMock, caplog: pytest.LogCaptureFixture
) -> None:
    mass.music.playlists.iter_library_items = gen_of()
    mass.music.playlists.create_playlist.side_effect = MediaNotFoundError("no builtin")
    await plugin._ensure_all_tracks_playlist()
    assert "Failed to create/populate 'All Library Tracks': no builtin" in caplog.text


async def test_empty_library(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.playlists.iter_library_items = gen_of()
    mass.music.playlists.create_playlist.return_value = playlist(guest_player.ALL_TRACKS_PLAYLIST, "1")
    mass.music.tracks.iter_library_items = gen_of()
    await plugin._ensure_all_tracks_playlist()
    mass.music.playlists.add_playlist_tracks.assert_not_awaited()
