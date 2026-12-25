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

The view uses classic mode, without companion role switching.

## Settings and playback

| Setting | Effect |
| --- | --- |
| MusicBuddy | Off initially. Enables the companion for the active queue. Turning it off keeps the queue. |
| Player | Select the MA player next to the original playback controls. Each user’s selection is remembered; unavailable outputs are disabled. Selecting a player changes the controlled queue and does not transfer an existing queue. |
| Spoken introductions | Mixes commentary into the music stream on the server. |
| Weather city | Enter a fixed city to use its weather without browser location permission. Leave blank to use browser location or the page’s city picker. |
| Voice | Choose a voice here or in the original view’s 设置 panel. |
| Message to MusicBuddy | Enter text and save to send it. Success clears the field; failure keeps the form draft for retry. Empty input sends nothing. This works with the standard MA frontend without rebuilding the image. |
| Web console | On by default. Disabling it rejects page requests. Background commentary can continue. |
| Narration domains | Advanced allowlist of QQ narration hosts. |

Scene selection is remembered per MA user. Choosing a different scene uses the original new-conversation recommendation flow with that scene; restoring a saved selection does not send an extra chat turn.

Try asking for a recommendation. A returned playlist replaces the queue and immediately starts its first track, preserving recommendation order. Tap a song in chat or the diary to play it directly. Each message retains its own song ID and type, including restored history. MA plays an existing queue item or inserts the selection and starts it immediately. A title without an ID first matches the current queue; ambiguous catalog matches require a more specific request.

Chat displays QQ's public progress stages while the reply is pending. Reply polling waits for changes and does not create additional chat messages. The original view controls the thinking indicator and elapsed time.

Hearts read the selected QQ account's existing “My Likes” and write changes through that account's SDK. Other-source queue tracks use the calling user's MA favorites. Failed writes restore the previous state. Editing favorites requires library-write permission; another user's shared QQ source cannot be edited. Click the album cover to open MA's fullscreen player for the selected playback device, on desktop or phone.

On phones, swipe left for chat, swipe right to return and tap the list icon for the queue sheet. Use the weather panel to select a city manually when the MA sandbox blocks device location.

With spoken introductions enabled, tracks from other sources also try QQ narration. The plugin searches the selected QQ source by title and artist, then checks recording version, artists, album and duration (or a matching ISRC). Confident matches are passed to QQ's native `UpdateSongText` preparation operation before requesting the selected voice. Playback stays on the original source with its artwork and lyrics. Missing or conflicting metadata, unmatched tracks and unavailable QQ speech are skipped. Matches are cached for six hours, misses for five minutes; no QQ music stream is fetched for matching. Cross-source narration does not enable QQ queue continuation for that source.

Rapid skips cancel obsolete narration and attach the latest introduction only to the current track and MA playback session. If QQ has not finished preparing its speech, the current task retries at one-second intervals within its 25-second preparation deadline without waiting for another queue event.

When the remaining queue, including the current track, reaches four songs, background continuation uses the native QQ `continue` intent and appends recommendations without interrupting playback. The open view also refreshes conversation history and follow-up suggestions. It works with the page closed and speech disabled. Failed attempts retry on playback events after at least 60 seconds; disabling MusicBuddy, stopping playback or changing sessions discards obsolete results.

Replacing the queue after a chat recommendation retries transient failures up to three attempts, with a 15-second timeout per attempt. It reuses resolved metadata and checks whether MA already applied the playlist before retrying playback. Changing the player, conversation, switch or queue cancels obsolete retries.

Browser location requires HTTPS and permission. A sandboxed provider page first opens a local top-level permission helper and returns to the original view after consent; the QQ view remains sandboxed. Denied permission leaves manual city selection available. The in-app bridge can request location from its trusted outer page.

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

MA keeps QQ credentials on the server. Chat text, song identifiers and enabled narration requests go to QQ. With spoken introductions enabled, titles and artist names from other sources also go to the selected QQ source to find matching tracks. Keep temporary provider page URLs private. QQ receives city queries. When needed, [Open-Meteo](https://open-meteo.com/) handles city searches and forecasts. If you grant device location access in a supported browser context, coordinates rounded to two decimal places go to [Nominatim](https://nominatim.openstreetmap.org/) for city lookup and Open-Meteo for weather. Map data © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright).

The plugin integrates QQ Music’s original MusicBuddy view with MA. It uses internal MA QQ Music interfaces and private PCM stream entry points, verified against MA 2.11.2 and the tested development build. Existing queue metadata, album artwork and lyrics remain attached to the original track. Audio already buffered by the player can delay narration; a stream started before the plugin was loaded is reopened at its current position to attach the mixer. Changes to these interfaces or QQ’s web build may require a plugin update.

## License

The original plugin and bridge code use [Apache-2.0](LICENSE). [Zod](qqmusic_musicbuddy/web/ZOD-LICENSE) retains its own license. QQ’s interface files remain subject to their owners’ terms. Keep the archive out of Git and release packages.
