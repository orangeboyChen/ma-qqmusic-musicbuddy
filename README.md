# QQ Music · MusicBuddy for Music Assistant

[简体中文](./README.zh-CN.md)

MusicBuddy connects QQ Music’s original companion view to your Music Assistant (MA) queue. Chat about music, choose a voice, revisit the companion diary and play recommendations on the selected player. Spoken introductions continue after you close the page. The server mixes narration into MA’s music PCM stream, briefly lowering the music and restoring its volume afterward. Players receive one encoded stream; no announcement capability is required.

This alpha plugin requires a connected QQ Music provider and an account with access to MusicBuddy. It has yet to be listed in the MA community catalog. Use the source installation below to test it.

## Try it in an isolated server

Run these commands from the repository root with Python 3 and Docker. The preparation tool downloads the original QQ web interface for private use and verifies every file against [the pinned SHA-256 hashes](qqmusic_musicbuddy/web/assets.json). Use only assets you have permission to use. If you already have the files, replace the first command with `python3 tools/prepare_view.py --from-directory /path/to/files musicbuddy-view.zip`.

```sh
python3 tools/prepare_view.py --fetch-public-ui musicbuddy-view.zip
docker run --rm --name musicbuddy-ma-test \
  -p 127.0.0.1:18095:8095 \
  --mount "type=bind,source=$PWD/qqmusic_musicbuddy,target=/providers/qqmusic_musicbuddy,readonly" \
  --mount "type=bind,source=$PWD/musicbuddy-view.zip,target=/data/musicbuddy-view.zip,readonly" \
  -e PYTHONDEVMODE=1 \
  ghcr.io/music-assistant/server:2.11 --dev-providers-dir /providers
```

Open [Music Assistant](http://127.0.0.1:18095), sign in to **QQ Music** under music sources, then add **QQ音乐 · 音乐搭子** under **Settings → Plugins**. Select a player you can control. Open MusicBuddy under **Extras** and turn on the switch in the upper right. Stop the temporary server with Ctrl+C.

For an existing development server, point `--dev-providers-dir` at the repository root with `PYTHONDEVMODE=1`. Place `musicbuddy-view.zip` in the server’s data directory. The plugin verifies the local archive before loading it into memory. A missing archive or a changed file blocks the view. The compiled bridge ships in the provider folder.

## Settings and playback

| Setting | Effect |
| --- | --- |
| MusicBuddy | Off initially. Enables the companion for the active queue. Turning it off keeps the queue. |
| Spoken introductions | Mixes commentary into the music stream on the server. |
| Voice | Choose a voice here or in the original view’s 设置 panel. |
| Web console | On by default. Disabling it rejects page requests. Background commentary can continue. |
| Narration domains | Advanced allowlist of QQ narration hosts. |

Try asking for a recommendation. Check the upcoming items in MA after the reply. The plugin keeps the current track and items the player has already committed to. Tap a song in chat or the diary to play it directly. MA uses the existing queue item or inserts the selection and starts it immediately. When only a title is available, the first exact match may be a different recording.

On phones, swipe left for chat, swipe right to return and tap the list icon for the queue sheet. Use the weather panel to select a city manually when the MA sandbox blocks device location.

## Optional in-app sidebar

The standard MA client opens provider pages in a separate tab. The [optional frontend patch](integrations/ma-frontend.patch) targets [MA frontend 2.17.412](https://github.com/music-assistant/frontend/tree/2.17.412). It keeps the player and navigation visible at `/#/qqmusic-musicbuddy` on direct, same-origin connections. Remote and Ingress connections use the standard page. Build from the plugin repository in Bash or Zsh and serve the resulting `music_assistant_frontend` directory from your test MA server.

```sh
git clone --depth 1 --branch 2.17.412 https://github.com/music-assistant/frontend.git ../ma-frontend
git -C ../ma-frontend apply "$PWD/integrations/ma-frontend.patch"
mkdir -p ../ma-frontend/public/assets/musicbuddy
cp qqmusic_musicbuddy/web/{connected.html,bridge-host.js,ZOD-LICENSE} ../ma-frontend/public/assets/musicbuddy/
cd ../ma-frontend
pnpm install --frozen-lockfile
pnpm build
```

## Development checks

Install Bun 1.3.14, Node.js, Python 3.14 and uv. Run from the repository root.

```sh
bun install --frozen-lockfile
uv sync --locked
bun run playwright install chromium --only-shell
bun run verify
```

The browser test uses fixture responses and a silent queue. To preview the real interface with fixture data, prepare the archive above and run `MUSICBUDDY_VIEW_DIR="$PWD" bun run preview`. Open [the preview](http://127.0.0.1:8896). CI also checks the [MA community catalog](https://github.com/music-assistant/community-catalog) and boots an isolated server on the 2.11 and nightly channels.

## Privacy and compatibility

MA keeps QQ credentials on the server. Chat text, song identifiers and enabled narration requests go to QQ. Keep temporary provider page URLs private. QQ receives city queries. When needed, [Open-Meteo](https://open-meteo.com/) handles city searches and forecasts. If you grant device location access in a supported browser context, coordinates rounded to two decimal places go to [Nominatim](https://nominatim.openstreetmap.org/) for city lookup and Open-Meteo for weather. Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).

The bridge targets QQ Music for Mac 11.12.0 (73289) and QQ’s `ai_radio` web build with runtime `d6111369e38e3617f3fc`. It uses internal MA QQ Music interfaces and private PCM stream entry points, verified against MA 2.11.2 and the tested development build. Existing queue metadata, album artwork and lyrics remain attached to the original track. Audio already buffered by the player can delay narration; a stream started before the plugin was loaded is reopened at its current position to attach the mixer. Changes to these interfaces or QQ’s web build may require a plugin update.

## License

The original plugin and bridge code use [Apache-2.0](LICENSE). [Zod](qqmusic_musicbuddy/web/ZOD-LICENSE) retains its own license. QQ’s interface files remain subject to their owners’ terms. Keep the archive out of Git and release packages.
