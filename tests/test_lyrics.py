"""Tests for the lyrics lookup, its cache and limits, and the /api_guest/lyrics endpoint."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

import pytest
from aiohttp.test_utils import make_mocked_request

from guest_player import lyrics, routes
from guest_player.lyrics import LyricsService, TooManyLookupsError, parse_synced, plain_text
from tests.conftest import track

if TYPE_CHECKING:
    from unittest.mock import MagicMock

    from guest_player import GuestPlayerPlugin

LRC = "[00:01.00]One\n[00:03.50]Two"


@pytest.fixture(autouse=True)
def _lyrics_on(mass: MagicMock, config_values: dict[str, object]) -> None:
    config_values["show_lyrics"] = True
    mass.music.tracks.get.return_value = track()
    mass.metadata.get_track_lyrics = AsyncMock(return_value=(None, LRC))


async def call(plugin: GuestPlayerPlugin, query: str = "provider=ytm&id=vid") -> tuple[int, dict[str, Any]]:
    """Request lyrics through the API handler and decode the JSON body."""
    response = await routes.handle_api_info(plugin, make_mocked_request("GET", f"/api_guest/lyrics?{query}"))
    assert response.text is not None
    return response.status, json.loads(response.text)


@pytest.mark.parametrize(
    ("lrc", "expected"),
    [
        (LRC, [(1.0, "One"), (3.5, "Two")]),
        ("[01:02]No fraction\n[01:03:50]Colon", [(0.0, ""), (62.0, "No fraction"), (63.5, "Colon")]),
        ("[00:03.00]Two\n[00:01.00]One", [(1.0, "One"), (3.0, "Two")]),
        (None, None),
        ("", None),
        ("Just\nplain\ntext", None),
        ("[00:01.00]One\nplain\nplain", None),
        ("[00:00.00]All\n[00:00.00]at\n[00:00.00]zero", None),
        ("[00:01.00]\n[00:02.00]", None),
    ],
)
def test_parse_synced(lrc: str | None, expected: list[tuple[float, str]] | None) -> None:
    assert parse_synced(lrc) == expected


def test_pauses_are_kept_only_when_long() -> None:
    lrc = "[00:10.00]A\n[00:12.00]\n[00:13.00]B\n[00:15.00]\n[00:16.00]\n[00:30.00]C\n[00:40.00]"
    assert parse_synced(lrc) == [(0.0, ""), (10.0, "A"), (13.0, "B"), (15.0, ""), (30.0, "C"), (40.0, "")]


def test_size_limits() -> None:
    lrc = "\n".join(f"[{i // 60:02d}:{i % 60:02d}.00]{'x' * 900}" for i in range(lyrics.MAX_LINES + 50))
    parsed = parse_synced(lrc)
    assert parsed is not None
    assert len(parsed) == lyrics.MAX_LINES
    assert max(len(text) for _, text in parsed) == lyrics.MAX_LINE_LENGTH


def test_plain_text() -> None:
    assert plain_text(None, "", " \n", "a\n\nb ") == "a\n\nb"
    assert plain_text("[00:00.00]a\n[00:00.00]b") == "a\nb"
    assert plain_text(None) is None


async def test_synced(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    assert await call(plugin) == (200, {"synced": [[1.0, "One"], [3.5, "Two"]], "plain": None})
    mass.music.tracks.get.assert_awaited_once_with("vid", "ytm", allow_update_metadata=False)


async def test_id_can_be_a_uri_or_path(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    await call(plugin, "provider=fs--1&id=a%2F%2Fb%20%26c.mp3")
    assert mass.music.tracks.get.await_args.args == ("a//b &c.mp3", "fs--1")


async def test_plain_in_the_synced_field(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.metadata.get_track_lyrics.return_value = (None, "One\nTwo")
    assert await call(plugin) == (200, {"synced": None, "plain": "One\nTwo"})


async def test_none(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.metadata.get_track_lyrics.return_value = (None, None)
    assert await call(plugin) == (200, {"synced": None, "plain": None})


async def test_disabled(plugin: GuestPlayerPlugin, mass: MagicMock, config_values: dict[str, object]) -> None:
    del config_values["show_lyrics"]
    status, _ = await call(plugin)
    assert status == 404
    mass.music.tracks.get.assert_not_called()


@pytest.mark.parametrize("query", ["", "provider=ytm", "id=1", f"provider=ytm&id={'x' * 1025}"])
async def test_invalid_query(plugin: GuestPlayerPlugin, query: str) -> None:
    status, _ = await call(plugin, query)
    assert status == 400


async def test_error_is_not_leaked(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.metadata.get_track_lyrics.side_effect = RuntimeError("secret path")
    status, body = await call(plugin)
    assert status == 502
    assert "secret" not in json.dumps(body)


async def test_busy(plugin: GuestPlayerPlugin, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lyrics, "MAX_PENDING_LOOKUPS", 0)
    status, _ = await call(plugin)
    assert status == 503


async def test_cache_expiry(mass: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    now = 1000.0
    monkeypatch.setattr("guest_player.lyrics.time.monotonic", lambda: now)
    service = LyricsService(mass)
    lookup = mass.metadata.get_track_lyrics
    await service.get("p", "found")
    lookup.return_value = (None, None)
    await service.get("p", "missing")
    lookup.side_effect = RuntimeError
    assert await service.get("p", "failed") is None
    lookup.side_effect = None
    assert lookup.await_count == 3

    now += lyrics.FAILED_TTL + 1
    assert await service.get("p", "failed") == {"synced": None, "plain": None}
    await service.get("p", "missing")
    assert lookup.await_count == 4
    now += lyrics.MISSING_TTL
    await service.get("p", "missing")
    await service.get("p", "found")
    assert lookup.await_count == 5


async def test_cache_is_bounded(mass: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lyrics, "CACHE_LIMIT", 2)
    service = LyricsService(mass)
    for item_id in ("1", "2", "3"):
        await service.get("p", item_id)
    assert [item_id for _, item_id in service._cache] == ["2", "3"]


async def test_visitors_share_a_lookup_and_leaving_does_not_cancel_it(mass: MagicMock) -> None:
    release = asyncio.Event()

    async def slow(_track: object) -> tuple[None, str]:
        await release.wait()
        return None, LRC

    mass.metadata.get_track_lyrics.side_effect = slow
    service = LyricsService(mass)
    leaving = asyncio.create_task(service.get("p", "1"))
    staying = asyncio.create_task(service.get("p", "1"))
    await asyncio.sleep(0)
    leaving.cancel()
    release.set()
    result = await staying
    assert result is not None
    assert result["synced"]
    assert mass.metadata.get_track_lyrics.await_count == 1


async def test_timeout_limit_and_close(mass: MagicMock, monkeypatch: pytest.MonkeyPatch) -> None:
    async def forever(_track: object) -> None:
        await asyncio.Event().wait()

    mass.metadata.get_track_lyrics.side_effect = forever
    service = LyricsService(mass)
    monkeypatch.setattr(lyrics, "LOOKUP_TIMEOUT", 0.01)
    assert await service.get("p", "slow") is None

    monkeypatch.setattr(lyrics, "LOOKUP_TIMEOUT", 60)
    monkeypatch.setattr(lyrics, "MAX_PENDING_LOOKUPS", 1)
    waiting = asyncio.create_task(service.get("p", "1"))
    await asyncio.sleep(0)
    with pytest.raises(TooManyLookupsError):
        await service.get("p", "2")
    service.close()
    with pytest.raises(asyncio.CancelledError):
        await waiting
