"""Tests for the "Copy public link" menu entry and the link generator it opens."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

import pytest
from aiohttp.test_utils import make_mocked_request
from music_assistant.helpers.menu_actions import read_menu_actions
from music_assistant_models.errors import ActionUnavailable, MediaNotFoundError

import guest_player
from guest_player import routes
from tests.conftest import mapping, track

if TYPE_CHECKING:
    from unittest.mock import MagicMock

    from guest_player import GuestPlayerPlugin

MANIFEST = Path(guest_player.__file__).parent / "manifest.json"


def test_manifest_declares_the_action_by_the_servers_rules() -> None:
    actions, problems = read_menu_actions(json.loads(MANIFEST.read_text())["menu_actions"])
    assert problems == []
    assert [action.id for action in actions] == [guest_player.ACTION_COPY_PUBLIC_LINK]


async def test_action_opens_the_generator_with_the_permanent_link(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = track("7", mappings=(mapping("A/b c.mp3", "fs--1", "filesystem_local"),))
    result = await plugin.handle_menu_action("copy_public_link", "library://track/7", None)
    assert result is not None
    assert result.message == "Public link: https://music.example/s/track/fs--1/A%2Fb%20c.mp3"
    assert (
        result.open_url == "https://music.example/s#https%3A%2F%2Fmusic.example%2Fs%2Ftrack%2Ffs--1%2FA%252Fb%2520c.mp3"
    )
    mass.music.tracks.get.assert_awaited_once_with("7", "library")


async def test_item_without_permanent_link_keeps_its_own_reference(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = track("7")
    result = await plugin.handle_menu_action("copy_public_link", "library://track/7", None)
    assert result is not None
    assert result.open_url == "https://music.example/s#https%3A%2F%2Fmusic.example%2Fs%2Ftrack%2Flibrary%2F7"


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
    assert result.open_url == f"{expected}/s#{quote(expected, safe='')}%2Fs%2Ftrack%2Flibrary%2F7"


async def test_missing_item_and_unknown_action_fail(plugin: GuestPlayerPlugin, mass: MagicMock) -> None:
    mass.music.tracks.get.return_value = None
    with pytest.raises(MediaNotFoundError):
        await plugin.handle_menu_action("copy_public_link", "library://track/7", None)
    with pytest.raises(ActionUnavailable):
        await plugin.handle_menu_action("other", "library://track/7", None)


async def test_link_generator_has_the_copy_button(plugin: GuestPlayerPlugin) -> None:
    response = await routes.handle_share_view(plugin, make_mocked_request("GET", "/s", headers={"Host": "h"}))
    assert response.text is not None
    assert 'id="copyBtn"' in response.text
    assert "linkFromFragment()" in response.text
