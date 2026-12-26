"""HTTP handlers for the guest share pages, player API, images and audio streams."""

from __future__ import annotations

import logging
import re
import urllib.parse
from typing import TYPE_CHECKING

from aiohttp import web
from music_assistant_models.media_items import Album, Artist, Playlist, Radio, Track

from .config import (
    CONF_AUTOPLAY,
    CONF_CACHE_BYPASS,
    CONF_EMBED_AUTHOR_TEMPLATE,
    CONF_EMBED_DESC_TEMPLATE,
    CONF_EMBED_FOOTER_TEMPLATE,
    CONF_EMBED_TITLE_TEMPLATE,
    CONF_PUBLIC_BASE_URL,
    CONF_SITE_NAME,
    CONF_THEME_COLOR,
    DEFAULT_AUTOPLAY,
    DEFAULT_CACHE_BYPASS,
    DEFAULT_EMBED_AUTHOR_TEMPLATE,
    DEFAULT_EMBED_DESC_TEMPLATE,
    DEFAULT_EMBED_FOOTER_TEMPLATE,
    DEFAULT_EMBED_TITLE_TEMPLATE,
    DEFAULT_PUBLIC_BASE_URL,
    DEFAULT_SITE_NAME,
    DEFAULT_THEME_COLOR,
    get_bool,
    get_str,
)
from .payload import NON_STREAMING_PROVIDERS, PayloadContext, build_entries, first_artist_name, image_url, whole_seconds
from .stream import stream_track_audio
from .templates import (
    PlayerPage,
    render_copy_page,
    render_link_generator_page,
    render_not_found_page,
    render_player_page,
    render_svg_placeholder,
)

if TYPE_CHECKING:
    from music_assistant_models.media_items import ProviderMapping

    from . import GuestPlayerPlugin

LOGGER = logging.getLogger(__name__)

type SharedItem = Track | Album | Playlist | Artist | Radio

CORS_HEADERS = {"Access-Control-Allow-Origin": "*"}
IMAGE_CACHE_HEADERS = {"Cache-Control": "public, max-age=86400"}
IMAGE_CACHE_LIMIT = 500
IMAGE_CACHE_EVICT = 50
# /<prefix>/<media_type>/<provider>/<item id...>: anything shorter is not an item path.
MIN_ITEM_PATH_PARTS = 4
MIN_IMAGE_PATH_PARTS = 3

COPY_PAGE_PREFIX = "/s/copy/"
# Still percent-encoded, so an item id is always a single segment.
_COPY_PATH = re.compile(rf"{COPY_PAGE_PREFIX}((?:track|album|playlist|artist|radio)/[^/?#]+/[^/?#]+)")

_MEDIA_TYPES = "tracks|albums|playlists|artists|radios|track|album|playlist|artist|radio"
# Both stop at a query or fragment: the web UI appends e.g. "?album=" to its links.
_HASH_URL = re.compile(rf"#/?({_MEDIA_TYPES})/([^/?#]+)(?:/([^?#]+))?", re.IGNORECASE)
_SHARE_URL = re.compile(rf"/s/({_MEDIA_TYPES})/([^/?#]+)/([^?#]+)", re.IGNORECASE)
_MEDIA_URI = re.compile(r"(\w+)(?:--\w+)?://(track|album|playlist|artist|radio)/(.+)", re.IGNORECASE)

_IMAGE_CACHE: dict[tuple[str, str], bytes] = {}


def get_request_base_url(plugin: GuestPlayerPlugin, request: web.Request) -> str:
    """Resolve public base URL from config or incoming request headers dynamically."""
    configured = get_str(plugin.config, CONF_PUBLIC_BASE_URL, DEFAULT_PUBLIC_BASE_URL).strip()
    if configured:
        return configured.rstrip("/")

    # Dynamic auto-detection via standard reverse-proxy headers
    proto = request.headers.get("X-Forwarded-Proto", request.scheme or "http")
    host = request.headers.get("X-Forwarded-Host", request.host)
    return f"{proto}://{host}".rstrip("/")


def get_public_base_url(plugin: GuestPlayerPlugin) -> str:
    """Return the base URL of public links where there is no incoming request to derive it from."""
    configured = get_str(plugin.config, CONF_PUBLIC_BASE_URL, DEFAULT_PUBLIC_BASE_URL).strip()
    webserver = plugin.mass.webserver
    return (configured or webserver.external_url or webserver.base_url).rstrip("/")


def _item_path_parts(path: str) -> tuple[str, str, str] | None:
    """Split /<prefix>/<media_type>/<provider>/<item id...> into its parts; None when too short."""
    parts = [p for p in path.split("/") if p]
    if len(parts) < MIN_ITEM_PATH_PARTS:
        return None
    return normalize_media_type(parts[1]), parts[2], "/".join(parts[3:])


async def handle_image_guest(plugin: GuestPlayerPlugin, request: web.Request) -> web.Response:
    """Serve image for guest player with in-memory caching."""
    # Use the raw (still percent-encoded) path: image paths are encoded as a
    # single segment, so a leading "/" survives as "%2F" instead of being lost.
    raw_path = request.raw_path.split("?", 1)[0]
    parts = raw_path.lstrip("/").split("/", 2)
    if len(parts) < MIN_IMAGE_PATH_PARTS or not parts[1] or not parts[2]:
        return web.Response(status=400, text="Invalid image path")

    provider = urllib.parse.unquote(parts[1])
    path = urllib.parse.unquote(parts[2])
    cache_key = (provider, path)

    if cache_key in _IMAGE_CACHE:
        return web.Response(body=_IMAGE_CACHE[cache_key], content_type="image/jpeg", headers=IMAGE_CACHE_HEADERS)

    try:
        data = await plugin.mass.metadata.get_thumbnail(path=path, provider=provider)
    except Exception as e:  # noqa: BLE001  any lookup failure (missing file, provider gone, bad image) gets the placeholder
        LOGGER.debug("Serving placeholder for missing guest image %s: %s", path, e)
        theme_color = get_str(plugin.config, CONF_THEME_COLOR, DEFAULT_THEME_COLOR)
        return web.Response(
            text=render_svg_placeholder(theme_color), content_type="image/svg+xml", headers=IMAGE_CACHE_HEADERS
        )
    body = data.encode() if isinstance(data, str) else data
    if len(_IMAGE_CACHE) > IMAGE_CACHE_LIMIT:
        # Evict oldest entries
        for _ in range(IMAGE_CACHE_EVICT):
            _IMAGE_CACHE.pop(next(iter(_IMAGE_CACHE)), None)
    _IMAGE_CACHE[cache_key] = body
    return web.Response(body=body, content_type="image/jpeg", headers=IMAGE_CACHE_HEADERS)


def get_canonical_provider_mapping(item: SharedItem) -> ProviderMapping | None:
    """Find the most persistent provider mapping (e.g. filesystem_local or ytmusic_free) on a media item."""
    mappings = list(item.provider_mappings)
    # Priority 1: Local filesystem providers (permanent disk paths)
    for pm in mappings:
        if pm.available and pm.provider_domain.startswith("filesystem"):
            return pm

    # Priority 2: Streaming / cloud providers (non-library and non-builtin)
    for pm in mappings:
        if (
            pm.available
            and pm.provider_domain not in NON_STREAMING_PROVIDERS
            and pm.provider_instance not in NON_STREAMING_PROVIDERS
        ):
            return pm

    # Priority 3: Fallback to any non-library instance mapping
    return next((pm for pm in mappings if pm.provider_instance not in NON_STREAMING_PROVIDERS), None)


def canonical_path(media_type: str, item: SharedItem) -> str | None:
    """Return the permanent /s/ path for an item, or None when it has no canonical provider mapping."""
    pm = get_canonical_provider_mapping(item)
    if pm is None or not pm.item_id or pm.provider_instance == "library":
        return None
    return f"/s/{media_type}/{pm.provider_instance}/{urllib.parse.quote(pm.item_id, safe='')}"


def share_path(media_type: str, provider_id: str, item_id: str, item: SharedItem) -> str:
    """Return the /s/ path of an item: the permanent one, or that of its own reference without one."""
    return canonical_path(media_type, item) or f"/s/{media_type}/{provider_id}/{urllib.parse.quote(item_id, safe='')}"


def parse_share_reference(raw_url: str) -> tuple[str, str, str] | None:
    """Parse a Music Assistant web UI URL, guest URL or media URI into (media type, provider, item id)."""
    raw = raw_url.strip()
    if not raw:
        return None

    # Web UI hash route, e.g. https://music.minopia.de/#/tracks/2429 or #/playlists/280
    if match_hash := _HASH_URL.search(raw):
        p_id = urllib.parse.unquote(match_hash.group(2))
        i_id = urllib.parse.unquote(match_hash.group(3) or "")
        if not i_id:
            i_id, p_id = p_id, "library"
        return normalize_media_type(match_hash.group(1)), p_id, i_id
    # Guest player URL, e.g. /s/track/library/2429 or /s/track/filesystem_local--.../...
    if match_s := _SHARE_URL.search(raw):
        return normalize_media_type(match_s.group(1)), match_s.group(2), urllib.parse.unquote(match_s.group(3))
    # Media URI, e.g. library://track/2429 or ytmusic_free://track/VkXMXcZu_UI
    if match_uri := _MEDIA_URI.match(raw):
        return normalize_media_type(match_uri.group(2)), match_uri.group(1), match_uri.group(3)
    return None


async def resolve_canonical_url(plugin: GuestPlayerPlugin, raw_url: str, base_url: str) -> str | None:
    """Parse and resolve any raw URL or URI to its permanent guest player URL."""
    ref = parse_share_reference(raw_url)
    if ref is None:
        return None
    m_type, p_id, i_id = ref
    try:
        item = await resolve_media_item(plugin, m_type, p_id, i_id)
    except Exception as e:  # noqa: BLE001  providers raise arbitrary errors for unknown ids; the caller just gets no URL
        LOGGER.debug("Could not resolve canonical URL for %s: %s", raw_url, e)
        return None
    if not item:
        return None
    return f"{base_url}{share_path(m_type, p_id, i_id, item)}"


async def resolve_media_item(
    plugin: GuestPlayerPlugin, media_type: str, provider_id: str, item_id: str
) -> SharedItem | None:
    """Fetch media item from Music Assistant."""
    music = plugin.mass.music
    match normalize_media_type(media_type):
        case "track":
            return await music.tracks.get(item_id, provider_id)
        case "album":
            return await music.albums.get(item_id, provider_id)
        case "playlist":
            return await music.playlists.get(item_id, provider_id)
        case "artist":
            return await music.artists.get(item_id, provider_id)
        case "radio":
            return await music.radio.get(item_id, provider_id)
    return None


def normalize_media_type(media_type: str) -> str:
    """Normalize plural/singular media type string."""
    mt = media_type.lower()
    mapping = {
        "tracks": "track",
        "albums": "album",
        "playlists": "playlist",
        "artists": "artist",
        "radios": "radio",
    }
    return mapping.get(mt, mt)


def _player_page(plugin: GuestPlayerPlugin, request: web.Request, ref: tuple[str, str, str], item: SharedItem) -> str:
    """Render the player page for a resolved item."""
    media_type, provider_id, item_id = ref
    config = plugin.config
    base_url = get_request_base_url(plugin, request)
    artist_name = first_artist_name(item.artists) if isinstance(item, (Track, Album)) else ""
    album_name = item.album.name if isinstance(item, Track) and item.album else ""
    year = item.year if isinstance(item, Album) and item.year else ""
    duration = whole_seconds(item.duration) if isinstance(item, (Track, Radio)) else 0
    quoted_id = urllib.parse.quote(item_id)
    page = PlayerPage(
        media_type=media_type,
        title=item.name,
        artist_name=artist_name,
        image_url=image_url(item),
        stream_url=f"/stream_guest/{media_type}/{provider_id}/{quoted_id}",
        api_url=f"/api_guest/{media_type}/{provider_id}/{quoted_id}",
        page_url=f"{base_url}{request.path}",
        site_name=get_str(config, CONF_SITE_NAME, DEFAULT_SITE_NAME),
        theme_color=get_str(config, CONF_THEME_COLOR, DEFAULT_THEME_COLOR),
        duration=duration,
        autoplay=get_bool(config, CONF_AUTOPLAY, default=DEFAULT_AUTOPLAY),
        author_template=get_str(config, CONF_EMBED_AUTHOR_TEMPLATE, DEFAULT_EMBED_AUTHOR_TEMPLATE),
        title_template=get_str(config, CONF_EMBED_TITLE_TEMPLATE, DEFAULT_EMBED_TITLE_TEMPLATE),
        desc_template=get_str(config, CONF_EMBED_DESC_TEMPLATE, DEFAULT_EMBED_DESC_TEMPLATE),
        footer_template=get_str(config, CONF_EMBED_FOOTER_TEMPLATE, DEFAULT_EMBED_FOOTER_TEMPLATE),
        album_name=album_name,
        year=year,
        provider_name=provider_id,
        track_count=1 if media_type in {"track", "radio"} else None,
    )
    return render_player_page(page)


def handle_copy_page(plugin: GuestPlayerPlugin, request: web.Request) -> web.Response:
    """Serve the page that copies the public link named by its own path, then closes itself."""
    match = _COPY_PATH.fullmatch(request.raw_path.split("?", 1)[0])
    if match is None:
        return web.Response(status=404, text="Not Found")
    html_text = render_copy_page(
        site_name=get_str(plugin.config, CONF_SITE_NAME, DEFAULT_SITE_NAME),
        theme_color=get_str(plugin.config, CONF_THEME_COLOR, DEFAULT_THEME_COLOR),
        link=f"{get_request_base_url(plugin, request)}/s/{match[1]}",
    )
    return web.Response(text=html_text, content_type="text/html", headers={"Cache-Control": "no-store"})


async def handle_share_view(plugin: GuestPlayerPlugin, request: web.Request) -> web.Response:
    """Serve the modern guest player web application with Discord Embed tags, or link generator at /s."""
    base_url = get_request_base_url(plugin, request)
    site_name = get_str(plugin.config, CONF_SITE_NAME, DEFAULT_SITE_NAME)
    theme_color = get_str(plugin.config, CONF_THEME_COLOR, DEFAULT_THEME_COLOR)

    # If visiting /s or /s/, show the link generator tool
    if len([p for p in request.path.split("/") if p]) <= 1:
        html_text = render_link_generator_page(site_name=site_name, theme_color=theme_color, base_url=base_url)
        return web.Response(text=html_text, content_type="text/html")

    ref = _item_path_parts(request.path)
    if ref is None:
        raise web.HTTPFound("/")  # noqa: EM101  aiohttp redirect exceptions take the target location, not a message
    media_type, provider_id, item_id = ref

    try:
        item = await resolve_media_item(plugin, media_type, provider_id, item_id)
    except Exception as e:  # noqa: BLE001  providers raise arbitrary errors for unknown ids; render the 404 page instead
        LOGGER.warning("Error resolving media item %s/%s/%s: %s", media_type, provider_id, item_id, e)
        item = None

    if not item:
        html_404 = render_not_found_page(
            site_name=site_name,
            theme_color=theme_color,
            base_url=base_url,
            media_type=media_type,
        )
        return web.Response(text=html_404, status=404, content_type="text/html")

    # If accessed via transient library ID, redirect to canonical permanent URL
    if provider_id == "library" and (path := canonical_path(media_type, item)):
        query_str = f"?{request.query_string}" if request.query_string else ""
        raise web.HTTPMovedPermanently(f"{path}{query_str}")  # noqa: EM102  the argument is the redirect location, not a message

    return web.Response(text=_player_page(plugin, request, ref, item), content_type="text/html")


async def handle_api_info(plugin: GuestPlayerPlugin, request: web.Request) -> web.Response:
    """Return JSON payload of track(s) for the player."""
    if request.path.rstrip("/") == "/api_guest/resolve_url":
        raw_url = request.query.get("url", "").strip()
        if not raw_url:
            return web.json_response({"error": "Missing url parameter"}, status=400)
        base_url = get_request_base_url(plugin, request)
        canonical = await resolve_canonical_url(plugin, raw_url, base_url)
        return web.json_response({"canonical_url": canonical}, headers=CORS_HEADERS)

    ref = _item_path_parts(request.path)
    if ref is None:
        return web.json_response({"error": "Invalid path"}, status=400)
    media_type, provider_id, item_id = ref

    cache_bypass = get_bool(plugin.config, CONF_CACHE_BYPASS, default=DEFAULT_CACHE_BYPASS)
    ctx = PayloadContext.create(plugin, cache_bypass=cache_bypass)
    try:
        tracks_list = await build_entries(ctx, media_type, provider_id, item_id)
    except Exception as e:
        LOGGER.exception("Error preparing guest api payload")
        return web.json_response({"error": str(e)}, status=500, headers=CORS_HEADERS)

    return web.json_response({"tracks": tracks_list}, headers=CORS_HEADERS)


async def handle_stream_audio(plugin: GuestPlayerPlugin, request: web.Request) -> web.StreamResponse:
    """Stream real-time audio."""
    ref = _item_path_parts(request.path)
    if ref is None:
        return web.Response(text="Invalid stream URL", status=400)
    media_type, provider_id, item_id = ref
    cache_bypass = get_bool(plugin.config, CONF_CACHE_BYPASS, default=DEFAULT_CACHE_BYPASS)
    return await stream_track_audio(
        plugin.mass,
        request,
        provider_id,
        urllib.parse.unquote(item_id),
        media_type=media_type,
        cache_bypass=cache_bypass,
    )
