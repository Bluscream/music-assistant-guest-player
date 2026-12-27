"""Build the JSON track list the guest web player loads for a shared item."""

from __future__ import annotations

import inspect
import logging
import time
import urllib.parse
from collections.abc import AsyncIterable, Awaitable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, NotRequired, TypedDict

from music_assistant_models.errors import MediaNotFoundError
from music_assistant_models.media_items import ItemMapping, MediaItem, Radio, Track

from .stream import split_item_uri

if TYPE_CHECKING:
    from collections.abc import Sequence

    from music_assistant.models import ProviderInstanceType
    from music_assistant_models.media_items import Artist, MediaItemImage, ProviderMapping

    from . import GuestPlayerPlugin

LOGGER = logging.getLogger(__name__)

PLACEHOLDER_IMAGE = "/image_guest/builtin/placeholder"
LIVE_RADIO_ARTIST = "Live Radio"
# Mappings to these are library bookkeeping, not a provider that can stream the item.
NON_STREAMING_PROVIDERS = frozenset({"library", "builtin"})


class TrackEntry(TypedDict):
    """One playable entry in the guest player's queue."""

    id: str
    provider: str
    name: str
    artist: str
    duration: int
    image: str
    stream_url: str
    media_type: NotRequired[str]


@dataclass(frozen=True, slots=True)
class PayloadContext:
    """What every payload builder needs: the plugin, URL options and the active providers."""

    plugin: GuestPlayerPlugin
    cache_bypass: bool
    active_instances: dict[str, ProviderInstanceType]
    active_domains: dict[str, list[ProviderInstanceType]]

    @classmethod
    def create(cls, plugin: GuestPlayerPlugin, *, cache_bypass: bool) -> PayloadContext:
        """Index the available providers by instance id and by domain."""
        active_instances: dict[str, ProviderInstanceType] = {}
        active_domains: dict[str, list[ProviderInstanceType]] = {}
        for p in plugin.mass.providers:
            if not p.available:
                continue
            active_instances[p.instance_id] = p
            active_domains.setdefault(p.domain, []).append(p)
        return cls(plugin, cache_bypass, active_instances, active_domains)

    def stream_url(self, prefix: str, provider: str, item_id: str) -> str:
        """Build the guest stream URL; a per-request version defeats CDN caching when enabled."""
        url = f"/stream_guest/{prefix}/{provider}/{urllib.parse.quote(item_id)}"
        if self.cache_bypass:
            url += f"?v={int(time.time())}"
        return url

    def is_active(self, provider: str) -> bool:
        """Return True when a provider instance or domain is loaded and available."""
        return provider in self.active_instances or provider in self.active_domains


def image_url(item: MediaItem | ItemMapping) -> str:
    """Get best cover image URL for item."""
    img: MediaItemImage | None = item.image
    if img is None and isinstance(item, MediaItem) and item.metadata.images:
        img = item.metadata.images[0]
    if img is None and isinstance(item, Track) and item.album is not None:
        img = item.album.image
    if img is None:
        return PLACEHOLDER_IMAGE
    if img.path.startswith("http"):
        return img.path
    provider = urllib.parse.quote(img.provider, safe="")
    return f"/image_guest/{provider}/{urllib.parse.quote(img.path, safe='')}"


def first_artist_name(artists: Sequence[Artist | ItemMapping]) -> str:
    """Return the name of the first artist, or an empty string."""
    return artists[0].name if artists else ""


async def collect_tracks[T](res: Awaitable[Iterable[T]] | AsyncIterable[T] | Iterable[T]) -> list[T]:
    """Collect tracks whether a controller returned a coroutine, an async generator or a plain iterable.

    Music Assistant changed several ``tracks()`` methods between these shapes across releases.
    Since 2.11 they return only the first 500 items unless called with ``limit=0``.
    """
    if inspect.isawaitable(res):
        res = await res
    if isinstance(res, AsyncIterable):
        return [t async for t in res]
    return list(res)


def pick_mapping(mappings: Iterable[ProviderMapping], ctx: PayloadContext) -> ProviderMapping | None:
    """Pick an available mapping on an active provider, else any mapping on an active provider."""
    candidates = [pm for pm in mappings if pm.provider_instance in ctx.active_instances]
    return next((pm for pm in candidates if pm.available), candidates[0] if candidates else None)


async def album_entries(ctx: PayloadContext, provider_id: str, item_id: str) -> list[TrackEntry]:
    """Build the queue for an album: its tracks that an active provider can stream."""
    music = ctx.plugin.mass.music
    album = await music.albums.get(item_id, provider_id)
    tracks = await collect_tracks(music.albums.tracks(item_id, provider_id, limit=0))
    album_img = image_url(album)
    entries: list[TrackEntry] = []
    for t in tracks:
        valid_pm = pick_mapping(t.provider_mappings, ctx)
        if valid_pm:
            t_prov, t_id = valid_pm.provider_instance, valid_pm.item_id
        elif t.provider in ctx.active_instances:
            t_prov, t_id = t.provider, t.item_id
        else:
            continue
        entries.append(
            {
                "id": t_id,
                "provider": t_prov,
                "name": t.name,
                "artist": first_artist_name(t.artists) or first_artist_name(album.artists),
                "duration": whole_seconds(t.duration),
                "image": image_url(t) if t.image else album_img,
                "stream_url": ctx.stream_url("track", t_prov, t_id),
            }
        )
    return entries


async def _lookup_mappings(ctx: PayloadContext, t: Track, uri: tuple[str, str] | None) -> list[ProviderMapping]:
    """Find provider mappings for a playlist track that came without any."""
    tracks = ctx.plugin.mass.music.tracks
    try:
        if t.provider == "library":
            return list((await tracks.get_library_item(t.item_id)).provider_mappings)
        if uri:
            uri_prov, uri_item_id = uri
            matches = ctx.active_domains.get(uri_prov) or (
                [ctx.active_instances[uri_prov]] if uri_prov in ctx.active_instances else []
            )
            if matches:
                lib_track = await tracks.get_library_item_by_prov_id(uri_item_id, matches[0].instance_id)
                if lib_track:
                    return list(lib_track.provider_mappings)
    except (MediaNotFoundError, ValueError) as e:
        LOGGER.debug("No library mappings for playlist track %s: %s", t.item_id, e)
    return []


async def _playlist_target(
    ctx: PayloadContext, t: Track | Radio, provider_id: str, uri: tuple[str, str] | None
) -> tuple[str, str] | None:
    """Resolve the (provider instance, item id) a playlist entry streams from; None when unplayable."""
    is_radio = isinstance(t, Radio)
    pms = list(t.provider_mappings)
    if not pms and isinstance(t, Track):
        pms = await _lookup_mappings(ctx, t, uri)

    valid_pm = pick_mapping(pms, ctx)
    if valid_pm:
        return valid_pm.provider_instance, valid_pm.item_id
    if uri:
        # Find an active provider instance matching the URI's domain (e.g. ytmusic_free, filesystem_local).
        uri_prov, uri_item_id = uri
        dom_provs = ctx.active_domains.get(uri_prov)
        if dom_provs:
            return dom_provs[0].instance_id, uri_item_id
        return (uri_prov, uri_item_id) if uri_prov in ctx.active_instances else None
    if is_radio:
        return t.provider or provider_id, t.item_id
    if t.provider not in NON_STREAMING_PROVIDERS and t.provider in ctx.active_instances:
        return t.provider, t.item_id
    return None


async def playlist_entries(ctx: PayloadContext, provider_id: str, item_id: str) -> list[TrackEntry]:
    """Build the queue for a playlist, which can hold tracks and radio stations; unplayable ones are skipped."""
    music = ctx.plugin.mass.music
    playlist = await music.playlists.get(item_id, provider_id)
    tracks = await collect_tracks(music.playlists.tracks(item_id, provider_id, limit=0))
    pl_img = image_url(playlist)
    entries: list[TrackEntry] = []
    for t in tracks:
        if not isinstance(t, (Track, Radio)):
            continue
        # A playlist entry's item id can itself be a URI (e.g. spotify://track/..., ytmusic_free://track/...).
        uri = split_item_uri(t.item_id) if "://" in t.item_id else None
        if uri and not ctx.is_active(uri[0]):
            continue
        target = await _playlist_target(ctx, t, provider_id, uri)
        if target is None:
            continue
        target_prov, target_id = target
        is_radio = isinstance(t, Radio)
        prefix = "radio" if is_radio else "track"
        entries.append(
            {
                "id": target_id,
                "provider": target_prov,
                "name": t.name,
                "artist": LIVE_RADIO_ARTIST if isinstance(t, Radio) else first_artist_name(t.artists),
                "duration": 0 if is_radio else whole_seconds(t.duration),
                "media_type": prefix,
                "image": image_url(t) if t.image else pl_img,
                "stream_url": ctx.stream_url(prefix, target_prov, target_id),
            }
        )
    return entries


def whole_seconds(duration: float | None) -> int:
    """Round a duration: Music Assistant declares whole seconds but also stores measured fractions."""
    return round(duration or 0)


def _first_mapping_target(item: MediaItem, provider_id: str) -> tuple[str, str]:
    """Return the first mapping's (provider instance, item id), or the item's own ids without mappings."""
    pm = next(iter(item.provider_mappings), None)
    return (pm.provider_instance, pm.item_id) if pm else (provider_id, item.item_id)


def _single_entry(ctx: PayloadContext, item: Track | Radio, provider_id: str) -> TrackEntry:
    """Build the entry for one track or radio station."""
    prov, item_ref = _first_mapping_target(item, provider_id)
    is_radio = isinstance(item, Radio)
    return {
        "id": item_ref,
        "provider": prov,
        "name": item.name,
        "artist": LIVE_RADIO_ARTIST if isinstance(item, Radio) else first_artist_name(item.artists),
        "duration": 0 if is_radio else whole_seconds(item.duration),
        "image": image_url(item),
        "stream_url": ctx.stream_url("radio" if is_radio else "track", prov, item_ref),
    }


async def artist_entries(ctx: PayloadContext, provider_id: str, item_id: str) -> list[TrackEntry]:
    """Build the queue for an artist: all of their tracks."""
    tracks = await collect_tracks(ctx.plugin.mass.music.artists.tracks(item_id, provider_id, limit=0))
    return [_single_entry(ctx, t, provider_id) for t in tracks]


async def radio_entries(ctx: PayloadContext, provider_id: str, item_id: str) -> list[TrackEntry]:
    """Build the queue for a single radio station."""
    radio = await ctx.plugin.mass.music.radio.get(item_id, provider_id)
    return [_single_entry(ctx, radio, provider_id)]


async def track_entries(ctx: PayloadContext, provider_id: str, item_id: str) -> list[TrackEntry]:
    """Build the queue for a single track."""
    track = await ctx.plugin.mass.music.tracks.get(item_id, provider_id)
    return [_single_entry(ctx, track, provider_id)]


async def build_entries(ctx: PayloadContext, media_type: str, provider_id: str, item_id: str) -> list[TrackEntry]:
    """Build the queue for any shared media type; anything unknown is treated as a track."""
    builder = _BUILDERS.get(media_type, track_entries)
    return await builder(ctx, provider_id, item_id)


_BUILDERS = {
    "album": album_entries,
    "playlist": playlist_entries,
    "artist": artist_entries,
    "radio": radio_entries,
}
