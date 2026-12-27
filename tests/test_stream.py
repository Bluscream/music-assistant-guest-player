"""Tests for resolving stream details and streaming transcoded audio."""

from __future__ import annotations

from typing import TYPE_CHECKING
from unittest.mock import MagicMock, patch

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from music_assistant_models.enums import MediaType
from music_assistant_models.errors import MediaNotFoundError

from guest_player import stream
from tests.conftest import mapping, music_provider, radio, track

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Iterator


def details(duration: int | None = 200) -> MagicMock:
    """Build mocked stream details."""
    sd = MagicMock()
    sd.duration = duration
    return sd


@pytest.fixture
def ffmpeg() -> Iterator[MagicMock]:
    """Replace the ffmpeg transcoder with one yielding two chunks."""

    async def fake(**_kwargs: object) -> AsyncIterator[bytes]:
        yield b"ab"
        yield b"cd"

    mock = MagicMock(side_effect=fake)
    with patch.object(stream, "get_ffmpeg_stream", mock):
        yield mock


def registry(mass: MagicMock, *providers: MagicMock) -> None:
    """Register providers on the mocked server."""
    mass.providers = list(providers)
    by_id = {p.instance_id: p for p in providers}
    mass.get_provider.side_effect = by_id.get


async def run(  # noqa: PLR0913  mirrors the streamer's options
    mass: MagicMock,
    provider_id: str,
    item_id: str,
    path: str = "/x",
    media_type: str = "track",
    *,
    cache_bypass: bool = True,
) -> web.StreamResponse:
    """Call the streamer."""
    request = make_mocked_request("GET", path)
    return await stream.stream_track_audio(
        mass, request, provider_id, item_id, media_type=media_type, cache_bypass=cache_bypass
    )


def text_of(response: web.StreamResponse) -> str | None:
    """Return the body text of a plain (non-streamed) response."""
    assert isinstance(response, web.Response)
    return response.text


async def test_direct_provider_stream(mass: MagicMock, ffmpeg: MagicMock) -> None:
    prov = music_provider("ytm")
    sd = details()
    sd.allow_seek = sd.can_seek = False
    prov.get_stream_details.return_value = sd
    registry(mass, prov)
    response = await run(mass, "ytm", "vid", "/x?offset=12.5")
    assert response.status == 200
    assert response.headers["Content-Type"] == "audio/mpeg"
    assert response.headers["Cache-Control"].startswith("no-store")
    prov.get_stream_details.assert_awaited_once_with("vid", MediaType.TRACK)
    mass.streams.audio.get_media_stream.assert_called_once_with(sd, stream.PCM_FORMAT, seek_position=12)
    assert sd.allow_seek is True
    assert sd.can_seek is False, "claiming the provider seeks itself makes the stream start at 0"
    assert sd.duration == 200
    assert ffmpeg.call_args.kwargs["output_format"] == stream.MP3_FORMAT


async def test_no_cache_headers_when_disabled(mass: MagicMock, ffmpeg: MagicMock) -> None:
    prov = music_provider("ytm")
    prov.get_stream_details.return_value = details(None)
    registry(mass, prov)
    response = await run(mass, "ytm", "vid", "/x?offset=50", cache_bypass=False)
    assert "Cache-Control" not in response.headers
    assert prov.get_stream_details.return_value.duration == 350
    assert ffmpeg.called


async def test_radio_uses_radio_media_type(mass: MagicMock, ffmpeg: MagicMock) -> None:
    prov = music_provider("tunein")
    prov.get_stream_details.return_value = details()
    registry(mass, prov)
    await run(mass, "tunein", "st", media_type="radio")
    prov.get_stream_details.assert_awaited_once_with("st", MediaType.RADIO)
    assert ffmpeg.called


async def test_uri_item_resolved_by_domain(mass: MagicMock, ffmpeg: MagicMock) -> None:
    other = music_provider("other")
    fs = music_provider("fs--1", "filesystem_local")
    fs.get_stream_details.return_value = details()
    registry(mass, other, fs)
    response = await run(mass, "builtin", "filesystem_local://track/A/b.mp3")
    assert response.status == 200
    fs.get_stream_details.assert_awaited_once_with("A/b.mp3", MediaType.TRACK)
    other.get_stream_details.assert_not_awaited()
    assert ffmpeg.called


async def test_uri_item_falls_back_to_named_provider(mass: MagicMock, ffmpeg: MagicMock) -> None:
    fs = music_provider("fs--1", "filesystem_local")
    fs.get_stream_details.side_effect = MediaNotFoundError("x")
    ytm = music_provider("ytm")
    ytm.get_stream_details.side_effect = [details()]
    registry(mass, fs, ytm)
    response = await run(mass, "ytm", "filesystem_local://track/a.mp3")
    assert response.status == 200
    ytm.get_stream_details.assert_awaited_once_with("filesystem_local://track/a.mp3", MediaType.TRACK)
    assert ffmpeg.called


async def test_sibling_instance_of_same_domain(mass: MagicMock, ffmpeg: MagicMock) -> None:
    fs1 = music_provider("fs--1", "filesystem_local")
    fs1.get_stream_details.side_effect = MediaNotFoundError("not here")
    fs2 = music_provider("fs--2", "filesystem_local")
    fs2.get_stream_details.return_value = details()
    off = music_provider("fs--3", "filesystem_local", available=False)
    registry(mass, fs1, off, fs2)
    response = await run(mass, "fs--1", "a.mp3")
    assert response.status == 200
    fs2.get_stream_details.assert_awaited_once_with("a.mp3", MediaType.TRACK)
    off.get_stream_details.assert_not_awaited()
    assert ffmpeg.called


async def test_falls_back_to_item_mappings(mass: MagicMock, ffmpeg: MagicMock) -> None:
    ytm = music_provider("ytm")
    ytm.get_stream_details.return_value = details()
    registry(mass, ytm)
    mass.music.tracks.get.return_value = track(
        "1", mappings=(mapping("gone", "nope"), mapping("vid", "ytm", available=False))
    )
    response = await run(mass, "library", "1")
    assert response.status == 200
    ytm.get_stream_details.assert_awaited_once_with("vid", MediaType.TRACK)
    assert ffmpeg.called


async def test_radio_item_mapping_fallback(mass: MagicMock, ffmpeg: MagicMock) -> None:
    tunein = music_provider("tunein")
    tunein.get_stream_details.return_value = details()
    registry(mass, tunein)
    mass.music.radio.get.return_value = radio("r1", "library", (mapping("st", "tunein"),))
    response = await run(mass, "library", "r1", media_type="radio")
    assert response.status == 200
    mass.music.radio.get.assert_awaited_once_with("r1", "library")
    assert ffmpeg.called


@pytest.mark.parametrize(
    ("item", "text"),
    [
        (None, "Item not found"),
        (track("1", mappings=(mapping("x", "nope"),)), "No playable streaming provider found for item"),
    ],
)
async def test_unresolvable_returns_404(mass: MagicMock, item: object, text: str) -> None:
    registry(mass)
    mass.music.tracks.get.return_value = item
    response = await run(mass, "library", "1")
    assert response.status == 404
    assert text_of(response) == text


async def test_mapping_on_non_music_provider_returns_404(mass: MagicMock) -> None:
    registry(mass)
    mass.get_provider.side_effect = lambda pid: object() if pid == "plugin" else None
    mass.music.tracks.get.return_value = track("1", mappings=(mapping("x", "plugin"),))
    response = await run(mass, "library", "1")
    assert response.status == 404
    assert text_of(response) == "Provider plugin not found"


async def test_unexpected_error_returns_500(mass: MagicMock) -> None:
    registry(mass)
    mass.music.tracks.get.side_effect = RuntimeError("boom")
    response = await run(mass, "library", "1")
    assert response.status == 500
    assert text_of(response) == "boom"
