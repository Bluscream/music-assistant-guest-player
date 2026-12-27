"""Audio streaming and transcoding pipeline for Guest Player."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiohttp import web
from music_assistant.helpers.ffmpeg import get_ffmpeg_stream
from music_assistant.models.music_provider import MusicProvider
from music_assistant_models.enums import ContentType, MediaType
from music_assistant_models.media_items import AudioFormat

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant
    from music_assistant_models.media_items import Radio, Track
    from music_assistant_models.streamdetails import StreamDetails

LOGGER = logging.getLogger(__name__)

# Duration assumed for a stream with none, so the browser can still seek within it.
FALLBACK_DURATION = 300

PCM_FORMAT = AudioFormat(content_type=ContentType.PCM_S16LE, sample_rate=44100, bit_depth=16, channels=2)
MP3_FORMAT = AudioFormat(content_type=ContentType.MP3, sample_rate=44100, bit_depth=16, channels=2, bit_rate=192)
NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


def _music_provider(mass: MusicAssistant, instance_id: str) -> MusicProvider | None:
    """Return the loaded music provider for an instance id or domain, if there is one."""
    prov = mass.get_provider(instance_id)
    return prov if isinstance(prov, MusicProvider) else None


def _music_providers(mass: MusicAssistant) -> list[MusicProvider]:
    """Return all available music providers."""
    return [p for p in mass.providers if isinstance(p, MusicProvider) and p.available]


async def _try_stream_details(prov: MusicProvider, item_id: str, media_type: MediaType) -> StreamDetails | None:
    """Ask one provider for stream details; None when it cannot serve the item."""
    try:
        return await prov.get_stream_details(item_id, media_type)
    except Exception as e:  # noqa: BLE001  providers raise arbitrary errors for items they cannot serve; the caller tries the next one
        LOGGER.debug("Provider %s cannot stream %s: %s", prov.instance_id, item_id, e)
        return None


def split_item_uri(uri: str) -> tuple[str, str]:
    """Split a media URI like ``ytmusic_free://track/abc`` into (provider, item id)."""
    uri_prov, rest = uri.split("://", 1)
    uri_parts = rest.split("/", 1)
    return uri_prov, uri_parts[1] if len(uri_parts) > 1 else uri_parts[0]


async def _details_from_uri(mass: MusicAssistant, uri: str, media_type: MediaType) -> StreamDetails | None:
    """Resolve stream details for an item id that is itself a media URI."""
    uri_prov, uri_item_id = split_item_uri(uri)
    for p in _music_providers(mass):
        if uri_prov in {p.domain, p.instance_id} and (details := await _try_stream_details(p, uri_item_id, media_type)):
            return details
    return None


async def _details_from_provider(
    mass: MusicAssistant, provider_id: str, item_id: str, media_type: MediaType
) -> StreamDetails | None:
    """Resolve stream details on the given provider, then on other instances of its domain.

    Filesystem providers can have several instances, and a link may name one that no longer holds the file.
    """
    prov = _music_provider(mass, provider_id)
    if prov is None:
        return None
    if details := await _try_stream_details(prov, item_id, media_type):
        return details
    for p in _music_providers(mass):
        if (
            p.domain == prov.domain
            and p.instance_id != prov.instance_id
            and (details := await _try_stream_details(p, item_id, media_type))
        ):
            return details
    return None


async def _details_from_item_mappings(
    mass: MusicAssistant, provider_id: str, item_id: str, media_type: MediaType
) -> StreamDetails | str:
    """Resolve stream details through the media item's provider mappings; an error text when that fails."""
    item: Track | Radio
    if media_type == MediaType.RADIO:
        item = await mass.music.radio.get(item_id, provider_id)
    else:
        item = await mass.music.tracks.get(item_id, provider_id)
    if not item:
        return "Item not found"

    mappings = list(item.provider_mappings)
    valid_pm = next((pm for pm in mappings if pm.available and mass.get_provider(pm.provider_instance)), None)
    valid_pm = valid_pm or next((pm for pm in mappings if mass.get_provider(pm.provider_instance)), None)
    if not valid_pm:
        return "No playable streaming provider found for item"

    prov = _music_provider(mass, valid_pm.provider_instance)
    if not prov:
        return f"Provider {valid_pm.provider_instance} not found"
    return await prov.get_stream_details(valid_pm.item_id, media_type)


def parse_offset(raw: str | None) -> int:
    """Parse the ``offset`` query parameter (seconds, may be fractional); 0 when absent or invalid."""
    if raw is None:
        return 0
    try:
        return int(float(raw))
    except ValueError:
        return 0


async def stream_track_audio(  # noqa: PLR0913  mirrors the route's parsed path parts plus two options
    mass: MusicAssistant,
    request: web.Request,
    provider_id: str,
    item_id: str,
    media_type: str = "track",
    *,
    cache_bypass: bool = True,
) -> web.StreamResponse | web.Response:
    """Stream real-time transcoded MP3 (192k) directly to client browser."""
    try:
        m_type = MediaType.RADIO if media_type == "radio" else MediaType.TRACK
        stream_details: StreamDetails | str | None = None
        if "://" in item_id:
            stream_details = await _details_from_uri(mass, item_id, m_type)
        if stream_details is None:
            stream_details = await _details_from_provider(mass, provider_id, item_id, m_type)
        if stream_details is None:
            stream_details = await _details_from_item_mappings(mass, provider_id, item_id, m_type)
        if isinstance(stream_details, str):
            return web.Response(text=stream_details, status=404)

        offset = parse_offset(request.query.get("offset"))
        # Seeking is done by restarting the stream at an offset, so allow it even where the provider does not.
        # can_seek stays as the provider set it: when it is False, Music Assistant skips to the offset itself.
        stream_details.allow_seek = True
        if not stream_details.duration:
            stream_details.duration = max(offset + FALLBACK_DURATION, FALLBACK_DURATION)

        audio_stream = mass.streams.audio.get_media_stream(stream_details, PCM_FORMAT, seek_position=offset)

        headers = {
            "Content-Type": "audio/mpeg",
            "Accept-Ranges": "none",
            "Access-Control-Allow-Origin": "*",
        }
        if cache_bypass:
            headers.update(NO_CACHE_HEADERS)

        response = web.StreamResponse(status=200, headers=headers)
        await response.prepare(request)
        async for chunk in get_ffmpeg_stream(
            audio_input=audio_stream, input_format=PCM_FORMAT, output_format=MP3_FORMAT
        ):
            await response.write(chunk)
        await response.write_eof()
    except Exception as e:  # noqa: BLE001  any failure (incl. client disconnect) ends this one stream with a 500, never the server
        LOGGER.warning("Stream failed or client disconnected: %s", e)
        return web.Response(text=str(e), status=500)
    else:
        return response
