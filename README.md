# Music Assistant — Guest Player Plugin

A modern, standalone web player for [Music Assistant](https://music-assistant.io).

Generate beautiful, embeddable guest player links for any track, album, or playlist with real-time MP3 transcoding, dynamic Discord/OpenGraph metadata cards, full dual-pane UI, queue track linking, and scrubber seeking.

---

## Features

- **Zero-Authentication Guest Playback**: Share direct playback links (`/s/<track|album|playlist>/<provider>/<id>`) with friends without exposing internal admin credentials.
- **Modern Full-Width Interface**: Dual-panel design with album artwork stage, dynamic blurred backdrop, scrollable queue/tracklist, volume controls, and transport controls.
- **Synced Lyrics (optional)**: Lyrics over the blurred cover art that follow the music; click a line to jump to it. Off by default.
- **Interactive Scrubber Seeking**: Seek to any timestamp across the entire track with real-time FFmpeg offset streaming.
- **Queue Track Linking & Autoplay**: Link directly to specific playlist tracks (e.g. `#24`) with live URL address bar synchronization and optional autoplay on page load.
- **Discord & Social Embeds**: Dynamic OpenGraph & Twitter card meta tags for rich playable embeds on Discord and social platforms.
- **"Copy public link" in the Music Assistant app**: Every track, album, artist, playlist and radio station gets a **Guest Player ➔ Copy public link** menu entry (Music Assistant 2.11 or newer).
- **Real-Time On-The-Fly Transcoding**: Direct MP3 (192kbps) stream pipeline powered by Music Assistant's audio engine.

---

## Screenshots

<details>
<summary>📸 Click to expand screenshots</summary>

<br>

| Desktop Guest Player (Now Playing & Queue) |
|:---:|
| [![Guest Player Interface](https://i.imgur.com/5QRK3ba.png)](https://i.imgur.com/5QRK3ba.png) |

</details>

---

## Installation

### Unraid / NAS (Docker)

```sh
sh -c "$(curl -fsSL https://raw.githubusercontent.com/Bluscream/music-assistant-guest-player/main/scripts/install_provider.sh)"
```

### Home Assistant Add-on

> **Requires the "Advanced SSH & Web Terminal" community add-on** (Protection mode OFF).

```sh
sh -c "$(curl -fsSL https://raw.githubusercontent.com/Bluscream/music-assistant-guest-player/main/scripts/install_provider.sh)"
```

---

## Usage

Once installed and enabled in **Settings ➔ Providers ➔ Guest Player**:

- **Track Links**: `https://<your-host>/s/track/<provider>/<id>` (e.g. `https://music.example.com/s/track/library/2424`)
- **Playlist Links**: `https://<your-host>/s/playlist/<provider>/<id>` (e.g. `https://music.example.com/s/playlist/library/278#5`)
- **Album Links**: `https://<your-host>/s/album/<provider>/<id>`

### Copy public link

The entry is declared in `guest_player/manifest.json` (`menu_actions`), so the app draws it itself and
it disappears when the plugin is disabled. Music Assistant's menu actions can open a page but not
write to the clipboard, so the entry opens the link generator (`/s`) with the link filled in: press
**Copy link** (or Enter) there and the page copies it and closes. In Chromium it does so by itself
once the site has the clipboard permission; other browsers always want the click.

Set `Public Base URL` to an `https://` address: browsers only offer the clipboard API there. Left
blank, the entry uses Music Assistant's external URL, or its base URL without one.

---

## Configuration

| Setting | Default | Description |
|---|---|---|
| `Public Base URL` | `https://m.minopia.de` | The public URL where your player is reached. Used for OpenGraph / Discord embed links. |
| `Site / Service Name` | `Music Assistant` | Brand name displayed in header, page titles, and embeds. |
| `Theme Accent Color` | `#FF3366` | Custom hex accent color for playback controls, active tracks, and progress bars. |
| `Show Lyrics` | off | Shows lyrics over the cover art. See below. |

### Lyrics

Lyrics come from the lyrics providers set up in Music Assistant (e.g. LRCLIB). Time-synced lyrics open
by themselves and follow the music; plain ones wait behind the lyrics button. Without any, the button
stays hidden. Results are cached (24 hours, or 30 minutes when nothing was found), and only a few
lookups run at a time, because the page is public.

Lyrics are usually copyrighted and the player page needs no login, so the setting is off by default.

---

## Development: tests and lint

The gate is `ruff format --check`, `ruff check` (all rules), `mypy` (strict) and `pytest` with
coverage, all configured in `pyproject.toml`. Tests run against Music Assistant **2.11.2**
(Python 3.14) with a mocked server: no network and no running Music Assistant instance.

Music Assistant is not published on PyPI, so install it from its git tag into a virtualenv. Its
WebRTC dependency `aiolibdatachannel` needs a native build and is not used here, so it is left out:

```bash
uv venv -p 3.14 ~/.cache/ma-providers-venv
git clone --depth 1 -b 2.11.2 https://github.com/music-assistant/server ~/.cache/ma-src
python3 -c "import tomllib; d=tomllib.load(open('$HOME/.cache/ma-src/pyproject.toml','rb')); print('\n'.join(x for x in d['project']['dependencies'] if 'aiolibdatachannel' not in x))" > /tmp/ma-deps.txt
uv pip install -p ~/.cache/ma-providers-venv/bin/python -r /tmp/ma-deps.txt -r requirements-dev.txt
uv pip install -p ~/.cache/ma-providers-venv/bin/python --no-deps ~/.cache/ma-src
```

Then, from the repository root:

```bash
source ~/.cache/ma-providers-venv/bin/activate
ruff format --check .
ruff check .
mypy
pytest
```

`pre-commit install` runs the same checks on every commit (`.pre-commit-config.yaml`). The GitHub
Actions workflow in `.github/workflows/test.yml` only runs on manual dispatch.

---

## Support Disclaimer

> [!NOTE]
> This provider is maintained solely for personal use and is actively supported only as long as I personally use [Music Assistant](https://music-assistant.io).
> 
> If you are unhappy with reaction times, issue resolution, or feature prioritization, you are welcome and encouraged to fork this repository and continue development.

---

## License

This project is released into the public domain under [The Unlicense](LICENSE). Powered by [Music Assistant](https://music-assistant.io).
