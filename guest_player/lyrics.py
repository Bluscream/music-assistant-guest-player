"""Look up a track's lyrics through Music Assistant and serve them to the guest player.

The page is public and every lookup can query several outside services, so results are cached,
visitors asking for the same track share one lookup, and the number of lookups is capped.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypedDict

from aiohttp import web
from music_assistant.controllers.webserver.helpers.auth_middleware import system_auth_context

from .config import CONF_SHOW_LYRICS, DEFAULT_SHOW_LYRICS, get_bool

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant

    from . import GuestPlayerPlugin

LOGGER = logging.getLogger(__name__)

LYRICS_PATH = "/api_guest/lyrics"

# Music Assistant sends LRCLIB one request per 30 seconds, so a lookup can wait for two others.
# Cloudflare gives up after 100 seconds.
LOOKUP_TIMEOUT = 80.0
MAX_PARALLEL_LOOKUPS = 3
MAX_PENDING_LOOKUPS = 12
RETRY_AFTER_SECONDS = 10

FOUND_TTL = 24 * 3600.0
MISSING_TTL = 30 * 60.0
FAILED_TTL = 60.0
CACHE_LIMIT = 500

MAX_ID_LENGTH = 1024
MAX_LINES = 1000
MAX_LINE_LENGTH = 500

# A pause shorter than this keeps the previous line highlighted instead of flashing the pause marker.
MIN_PAUSE_SECONDS = 4.0

_TIMED_LINE = re.compile(r"^\[(\d{1,3}):(\d{1,2}(?:[.:]\d{1,3})?)\]\s*(.*)$")


class LyricsPayload(TypedDict):
    """What the page receives: timed lines, or plain text, or neither. An empty timed line is a pause."""

    synced: list[tuple[float, str]] | None
    plain: str | None


class TooManyLookupsError(Exception):
    """Too many lookups are waiting already."""


def parse_synced(lrc: str | None) -> list[tuple[float, str]] | None:
    """Parse LRC lines into (seconds, text); None when the text is not actually time-synced.

    Some lyrics providers put plain text in the synced field, so most lines need a timestamp.
    """
    if not lrc:
        return None
    lines = [line.strip() for line in lrc.splitlines()]
    timed: list[tuple[float, str]] = []
    untimed = 0
    for line in lines:
        if match := _TIMED_LINE.match(line):
            seconds = int(match[1]) * 60 + float(match[2].replace(":", "."))
            timed.append((round(seconds, 2), match[3].strip()[:MAX_LINE_LENGTH]))
        elif line:
            untimed += 1
    # Lyrics whose lines all share one timestamp cannot be followed either.
    if len(timed) <= untimed or len({seconds for seconds, _ in timed}) == 1 or not any(text for _, text in timed):
        return None
    timed.sort(key=lambda entry: entry[0])
    return _mark_pauses(timed[:MAX_LINES])


def _mark_pauses(timed: list[tuple[float, str]]) -> list[tuple[float, str]]:
    """Keep one empty line per long pause, drop the short ones, and mark a long intro as a pause."""
    result: list[tuple[float, str]] = []
    if timed[0][0] >= MIN_PAUSE_SECONDS:
        result.append((0.0, ""))
    for index, (seconds, text) in enumerate(timed):
        if not text:
            next_text = next((later for later, words in timed[index + 1 :] if words), None)
            is_short = next_text is not None and next_text - seconds < MIN_PAUSE_SECONDS
            if is_short or (result and not result[-1][1]):
                continue
        result.append((seconds, text))
    return result


def plain_text(*candidates: str | None) -> str | None:
    """Return the first usable text, without LRC timestamps and within the size limits."""
    for candidate in candidates:
        if not candidate:
            continue
        lines = []
        for raw_line in candidate.splitlines()[:MAX_LINES]:
            line = raw_line.strip()
            match = _TIMED_LINE.match(line)
            lines.append((match[3] if match else line)[:MAX_LINE_LENGTH])
        if text := "\n".join(lines).strip():
            return text
    return None


async def fetch_lyrics(mass: MusicAssistant, provider: str, item_id: str) -> LyricsPayload:
    """Ask Music Assistant for a track's lyrics."""
    # Visitors are anonymous: look up as the server, and without queueing a metadata refresh per visit.
    with system_auth_context():
        track = await mass.music.tracks.get(item_id, provider, allow_update_metadata=False)
        plain, lrc = await mass.metadata.get_track_lyrics(track)
    synced = parse_synced(lrc)
    return {"synced": synced, "plain": None if synced else plain_text(plain, lrc)}


@dataclass(slots=True)
class LyricsService:
    """Cached, shared and limited lyrics lookups."""

    mass: MusicAssistant
    _cache: dict[tuple[str, str], tuple[float, LyricsPayload | None]] = field(default_factory=dict)
    _pending: dict[tuple[str, str], asyncio.Task[LyricsPayload | None]] = field(default_factory=dict)
    _slots: asyncio.Semaphore = field(default_factory=lambda: asyncio.Semaphore(MAX_PARALLEL_LOOKUPS))

    async def get(self, provider: str, item_id: str) -> LyricsPayload | None:
        """Return a track's lyrics, or None when the lookup failed.

        Raises TooManyLookupsError when the lookup would have to wait behind too many others.
        """
        key = (provider, item_id)
        cached = self._cache.get(key)
        if cached and cached[0] > time.monotonic():
            return cached[1]
        task = self._pending.get(key)
        if task is None:
            if len(self._pending) >= MAX_PENDING_LOOKUPS:
                raise TooManyLookupsError
            task = asyncio.create_task(self._lookup(key))
            self._pending[key] = task
            task.add_done_callback(lambda _done: self._pending.pop(key, None))
        # A visitor leaving must not cancel the lookup for the others.
        return await asyncio.shield(task)

    async def _lookup(self, key: tuple[str, str]) -> LyricsPayload | None:
        payload: LyricsPayload | None = None
        ttl = FAILED_TTL
        try:
            async with self._slots, asyncio.timeout(LOOKUP_TIMEOUT):
                payload = await fetch_lyrics(self.mass, *key)
            ttl = FOUND_TTL if payload["synced"] or payload["plain"] else MISSING_TTL
        except Exception as err:  # noqa: BLE001  providers raise arbitrary errors; the page just shows no lyrics
            LOGGER.warning("Lyrics lookup failed for %s/%s: %s", *key, err or type(err).__name__)
        self._cache.pop(key, None)
        while len(self._cache) >= CACHE_LIMIT:
            self._cache.pop(next(iter(self._cache)))
        self._cache[key] = (time.monotonic() + ttl, payload)
        return payload

    def close(self) -> None:
        """Cancel the running lookups."""
        for task in list(self._pending.values()):
            task.cancel()


def lyrics_enabled(plugin: GuestPlayerPlugin) -> bool:
    """Return whether the owner turned lyrics on."""
    return get_bool(plugin.config, CONF_SHOW_LYRICS, default=DEFAULT_SHOW_LYRICS)


async def handle_lyrics(plugin: GuestPlayerPlugin, request: web.Request) -> web.Response:
    """Serve ``/api_guest/lyrics?provider=<instance>&id=<item id>``.

    The id is a query parameter because ids can be URIs or file paths, which a URL path would mangle.
    """
    headers = {"X-Content-Type-Options": "nosniff", "X-Robots-Tag": "noindex", "Cache-Control": "no-store"}
    if not lyrics_enabled(plugin):
        return web.json_response({"error": "Lyrics are disabled"}, status=404, headers=headers)
    provider, item_id = request.query.get("provider", ""), request.query.get("id", "")
    if not provider or not item_id or max(len(provider), len(item_id)) > MAX_ID_LENGTH:
        return web.json_response({"error": "Invalid provider or id"}, status=400, headers=headers)
    try:
        payload = await plugin.lyrics.get(provider, item_id)
    except TooManyLookupsError:
        headers["Retry-After"] = str(RETRY_AFTER_SECONDS)
        return web.json_response({"error": "Busy, try again later"}, status=503, headers=headers)
    if payload is None:
        return web.json_response({"error": "Lyrics lookup failed"}, status=502, headers=headers)
    return web.json_response(payload, headers=headers)
