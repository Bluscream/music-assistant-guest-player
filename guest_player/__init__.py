"""Guest Player Plugin Provider for Music Assistant.

Allows sharing direct playback links for Tracks, Albums, and Playlists to guests (e.g. m.minopia.de/s/track/<provider>/<item_id>)
with rich Discord / OpenGraph embed cards and a modern web audio player with queue support.
"""

from __future__ import annotations

import asyncio
import urllib.parse
from functools import cached_property
from typing import TYPE_CHECKING

from aiohttp import web
from music_assistant.helpers.uri import parse_uri
from music_assistant.models.plugin import PluginProvider
from music_assistant_models.config_entries import ConfigActionResult
from music_assistant_models.enums import EventType, TaskStatus
from music_assistant_models.errors import MediaNotFoundError

from .config import get_config_entries as get_config_entries
from .lyrics import LyricsService
from .payload import collect_tracks
from .routes import (
    get_public_base_url,
    handle_api_info,
    handle_image_guest,
    handle_share_view,
    handle_stream_audio,
    resolve_media_item,
    share_path,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from music_assistant.mass import MusicAssistant
    from music_assistant.models import ProviderInstanceType
    from music_assistant_models.background_task import BackgroundTask
    from music_assistant_models.config_entries import ConfigEntry, ConfigValueType, ProviderConfig
    from music_assistant_models.enums import ProviderFeature
    from music_assistant_models.event import MassEvent
    from music_assistant_models.provider import ProviderManifest

SUPPORTED_FEATURES: set[ProviderFeature] = set()

ALL_TRACKS_PLAYLIST = "All Library Tracks"
PLAYLIST_BATCH_SIZE = 200
TASK_WAIT_TIMEOUT = 600.0

# Paths served by the plugin; "/s" and "/s/" need their own entries next to the "/s/*" wildcard.
GUEST_ROUTES = ("/s/*", "/s", "/s/", "/stream_guest/*", "/api_guest/*", "/image_guest/*")

# Declared in manifest.json, which is what puts the entry in the app's item menus.
ACTION_COPY_PUBLIC_LINK = "copy_public_link"

_UNFINISHED_TASK_STATES = frozenset({TaskStatus.IDLE, TaskStatus.PENDING, TaskStatus.RUNNING})
_FAILED_TASK_STATES = frozenset({TaskStatus.FAILED, TaskStatus.CANCELLED})


async def setup(mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig) -> ProviderInstanceType:
    """Initialize provider(instance) with given configuration."""
    return GuestPlayerPlugin(mass, manifest, config, SUPPORTED_FEATURES)


class GuestPlayerPlugin(PluginProvider):
    """Guest Player plugin provider."""

    _unregister_routes: list[Callable[[], None]]
    _populate_task: asyncio.Task[None] | None = None

    async def get_config_entries(
        self,
        action: str | None = None,
        values: dict[str, ConfigValueType] | None = None,
    ) -> tuple[ConfigEntry, ...]:
        """Return Config entries to configure this provider instance."""
        return await get_config_entries(self.mass, self.instance_id, action=action, values=values)

    @cached_property
    def lyrics(self) -> LyricsService:
        """The lyrics lookups shared by all visitors."""
        return LyricsService(self.mass)

    async def _dispatch(self, request: web.Request) -> web.Response | web.StreamResponse:
        """Route a guest request to its handler."""
        path = request.path
        if path.startswith("/stream_guest/"):
            return await handle_stream_audio(self, request)
        if path.startswith("/api_guest/"):
            return await handle_api_info(self, request)
        if path.startswith("/image_guest/"):
            return await handle_image_guest(self, request)
        if path == "/s" or path.startswith("/s/"):
            return await handle_share_view(self, request)
        return web.Response(status=404, text="Not Found")

    async def handle_menu_action(self, action_id: str, uri: str, player_id: str | None) -> ConfigActionResult | None:
        """Run the plugin's item menu entry: open the link generator with the item's public link.

        Music Assistant's action result can show a message or open a URL, but has no field for text
        to copy, so the copying is done by the button on the link generator page.
        """
        if action_id != ACTION_COPY_PUBLIC_LINK:
            return await super().handle_menu_action(action_id, uri, player_id)
        media_type, provider_id, item_id = await parse_uri(uri)
        item = await resolve_media_item(self, media_type.value, provider_id, item_id)
        if item is None:
            msg = f"There is no public page for {uri}."
            raise MediaNotFoundError(msg)
        base_url = get_public_base_url(self)
        link = f"{base_url}{share_path(media_type.value, provider_id, item_id, item)}"
        return ConfigActionResult(
            message=f"Public link: {link}",
            open_url=f"{base_url}/s#{urllib.parse.quote(link, safe='')}",
        )

    async def loaded_in_mass(self) -> None:
        """Call after the provider has been loaded."""
        self._unregister_routes = [
            self.mass.webserver.register_dynamic_route(route, self._dispatch, "*") for route in GUEST_ROUTES
        ]
        self.logger.info("Guest Player routes registered: %s", ", ".join(GUEST_ROUTES))
        self._populate_task = self.mass.loop.create_task(self._ensure_all_tracks_playlist())

    async def _ensure_all_tracks_playlist(self) -> None:
        """Create or update the 'All Library Tracks' playlist with all library tracks."""
        playlist_name = ALL_TRACKS_PLAYLIST
        try:
            target_pl = None
            async for pl in self.mass.music.playlists.iter_library_items():
                if pl.name == playlist_name:
                    target_pl = pl
                    break

            if not target_pl:
                self.logger.info("Creating '%s' playlist...", playlist_name)
                target_pl = await self.mass.music.playlists.create_playlist(
                    name=playlist_name,
                    provider_instance_or_domain="builtin",
                )
            else:
                # If playlist already contains tracks, skip re-populating on every restart
                existing = await collect_tracks(self.mass.music.playlists.tracks(target_pl.item_id, target_pl.provider))
                if existing:
                    self.logger.debug(
                        "Playlist '%s' already populated (%d tracks), skipping startup sync.",
                        playlist_name,
                        len(existing),
                    )
                    return

            uris = await self._collect_readable_track_uris()
            self.logger.info("Syncing %d library tracks into '%s' playlist...", len(uris), playlist_name)
            failed_batches = await self._add_in_batches(target_pl.item_id, uris, playlist_name)
            if failed_batches:
                self.logger.warning("'%s' populated with %d failed batch(es).", playlist_name, failed_batches)
            else:
                self.logger.info("Successfully populated '%s' playlist with %d tracks.", playlist_name, len(uris))
        except Exception as e:  # noqa: BLE001  startup helper: any failure is logged and must not break plugin load
            self.logger.warning("Failed to create/populate '%s': %s", playlist_name, e)

    async def _collect_readable_track_uris(self) -> list[str]:
        """Collect the URIs of all library tracks that have readable audio.

        Tracks whose scanned audio format has 0 channels (unreadable files) are skipped: Music
        Assistant's quality ranking divides by the channel count and fails the whole batch on them.
        """
        uris: list[str] = []
        unreadable: list[str] = []
        async for track in self.mass.music.tracks.iter_library_items():
            if any(getattr(m.audio_format, "channels", 1) == 0 for m in track.provider_mappings):
                unreadable.append(track.name)
                continue
            if track.uri:
                uris.append(track.uri)
        if unreadable:
            self.logger.warning(
                "Skipping %d library tracks with unreadable audio (0 channels), e.g. %s",
                len(unreadable),
                ", ".join(unreadable[:5]),
            )
        return uris

    async def _add_in_batches(self, playlist_id: str, uris: list[str], playlist_name: str) -> int:
        """Add URIs to a playlist batch by batch and return the number of failed batches.

        Since Music Assistant 2.10 adding tracks runs as a background task; run the batches one
        after another and wait for each, so failures are seen instead of logged as success.
        """
        failed_batches = 0
        for i in range(0, len(uris), PLAYLIST_BATCH_SIZE):
            task = await self.mass.music.playlists.add_playlist_tracks(playlist_id, uris[i : i + PLAYLIST_BATCH_SIZE])
            if not await self._wait_for_task(task):
                failed_batches += 1
                self.logger.warning(
                    "Adding tracks %d-%d to '%s' failed: %s",
                    i + 1,
                    min(i + PLAYLIST_BATCH_SIZE, len(uris)),
                    playlist_name,
                    getattr(task, "last_error", None),
                )
        return failed_batches

    async def _wait_for_task(self, task: BackgroundTask | None, max_wait: float = TASK_WAIT_TIMEOUT) -> bool:
        """Wait until a Music Assistant background task finishes; True unless it failed or timed out.

        Older Music Assistant versions return None (the work is already done when the call returns).
        The task object is updated in place, and every lifecycle change is announced by a
        TASKS_UPDATED event, so the wait is driven by that event rather than by polling.
        """
        if task is None or not hasattr(task, "status"):
            return True
        finished = asyncio.Event()

        def _check(_event: MassEvent | None = None) -> None:
            if task.status not in _UNFINISHED_TASK_STATES:
                finished.set()

        unsubscribe = self.mass.subscribe(_check, EventType.TASKS_UPDATED)
        try:
            _check()
            async with asyncio.timeout(max_wait):
                await finished.wait()
        except TimeoutError:
            return False
        finally:
            unsubscribe()
        return task.status not in _FAILED_TASK_STATES

    async def unload(self, is_removed: bool = False) -> None:  # noqa: FBT001, FBT002  signature fixed by the Provider base class
        """Handle unload/close of the provider."""
        for unregister in getattr(self, "_unregister_routes", []):
            unregister()
        self._unregister_routes = []
        if self._populate_task is not None and not self._populate_task.done():
            self._populate_task.cancel()
        self._populate_task = None
        self.lyrics.close()
        self.logger.info("Guest Player routes unregistered (removed=%s).", is_removed)
