"""Tests for the "Copy public link" menu entry and the page it opens."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from aiohttp.test_utils import make_mocked_request
from music_assistant.helpers.menu_actions import read_menu_actions
from music_assistant_models.errors import ActionUnavailable, MediaNotFoundError

import guest_player
from tests.conftest import mapping, track

if TYPE_CHECKING:
    from unittest.mock import MagicMock

    from aiohttp import web

    from guest_player import GuestPlayerPlugin

MANIFEST = Path(guest_player.__file__).parent / "manifest.json"


async def get_page(plugin: GuestPlayerPlugin, path: str) -> web.StreamResponse:
    """Request a path through the plugin's own dispatcher."""
    return await plugin._dispatch(make_mocked_request("GET", path, headers={"Host": "h"}))


def test_manifest_declares_the_action_by_the_servers_rules() -> None:
    actions, problems = read_menu_actions(json.loads(MANIFEST.read_text())["menu_actions"])
    assert problems == []
    assert [action.id for action in actions] == [guest_player.ACTION_COPY_PUBLIC_LINK]


async def test_action_opens_the_copy_page_of_the_permanent_link(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = track("7", mappings=(mapping("A/b c.mp3", "fs--1", "filesystem_local"),))
    result = await plugin.handle_menu_action("copy_public_link", "library://track/7", None)
    assert result is not None
    assert result.message == "Public link: https://music.example/s/track/fs--1/A%2Fb%20c.mp3"
    assert result.open_url == "https://music.example/s/copy/track/fs--1/A%2Fb%20c.mp3"
    mass.music.tracks.get.assert_awaited_once_with("7", "library")


async def test_item_without_permanent_link_keeps_its_own_reference(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = track("7")
    result = await plugin.handle_menu_action("copy_public_link", "library://track/7", None)
    assert result is not None
    assert result.open_url == "https://music.example/s/copy/track/library/7"


@pytest.mark.parametrize(
    ("external", "expected"), [("https://out.example/", "https://out.example"), (None, "http://lan")]
)
async def test_blank_base_url_falls_back_to_the_servers(
    plugin: GuestPlayerPlugin, mass: MagicMock, config_values: dict[str, object], external: str | None, expected: str
) -> None:
    config_values["public_base_url"] = ""
    mass.webserver.external_url = external
    mass.webserver.base_url = "http://lan"
    mass.music.tracks.get.return_value = track("7")
    result = await plugin.handle_menu_action("copy_public_link", "library://track/7", None)
    assert result is not None
    assert result.open_url == f"{expected}/s/copy/track/library/7"


async def test_missing_item_and_unknown_action_fail(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = None
    with pytest.raises(MediaNotFoundError):
        await plugin.handle_menu_action("copy_public_link", "library://track/7", None)
    with pytest.raises(ActionUnavailable):
        await plugin.handle_menu_action("other", "library://track/7", None)


async def test_copy_page_holds_the_link_with_its_id_still_encoded(plugin: GuestPlayerPlugin) -> None:
    response = await get_page(plugin, "/s/copy/track/fs--1/A%2Fb%20c.mp3?x=1")
    assert response.status == 200
    assert response.text is not None  # type: ignore[attr-defined]  # a web.Response, typed as its base by the dispatcher
    assert 'value="https://music.example/s/track/fs--1/A%2Fb%20c.mp3"' in response.text  # type: ignore[attr-defined]  # as above


@pytest.mark.parametrize("path", ["/s/copy/", "/s/copy/evil/a/b", "/s/copy/track/a", "/s/copy/track/a/b/c"])
async def test_copy_page_refuses_other_paths(plugin: GuestPlayerPlugin, path: str) -> None:
    assert (await get_page(plugin, path)).status == 404


async def test_copy_page_escapes_the_link(plugin: GuestPlayerPlugin) -> None:
    response = await get_page(plugin, '/s/copy/track/ytm/"><script>alert(1)<')
    assert "<script>alert" not in response.text  # type: ignore[attr-defined]  # a web.Response, typed as its base by the dispatcher
