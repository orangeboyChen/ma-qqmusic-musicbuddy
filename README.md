# MA QQ Music MusicBuddy

Experimental Music Assistant integration for QQ Music MusicBuddy. Open **Extras → QQ Music MusicBuddy** to use QQ's original interface with the QQ Music source connected to MA. The original chat displays MusicBuddy's replies and any track cards returned by QQ. Choose **鹿鸣** or **晋一** directly in QQ's **设置**. The selection persists across page reloads while the plugin is running. The player and upcoming tracks display metadata from the current MA queue, and the background follows the current cover.

The scene picker sends the original scene setting with chat requests. The original companion-role and diary panels read the connected QQ account's data and report service errors when the corresponding operations are unavailable. If QQ reports that the current recommendation feature is unavailable, MusicBuddy displays the service notice in chat and leaves the MA queue unchanged.

The original view uses the adapter's text chat and voice selection handlers. Playback controls delegate to MA when an available player has an existing queue of local-library tracks. The bridge reads queue items and progress without opening audio streams itself. Spoken output and adding QQ's recommendations to the queue from the original view are pending.

## Verify locally without a QQ account

Install [Bun](https://bun.sh/docs/installation) and [uv](https://docs.astral.sh/uv/getting-started/installation/). The browser test also uses Node.js with Playwright.

```sh
cd ~/Project/ma-qqmusic-musicbuddy
bun install --frozen-lockfile
uv sync --locked
bun run playwright install chromium --only-shell
bun run verify
```

This runs ESLint and TypeScript checking, rebuilds the browser bundles, and then runs the Python provider and Chromium tests. The browser test checks the direct entry, dark rendering, fixture queue, chat, and voice selection.

To check the page yourself, run `bun run preview` and open [the local preview](http://127.0.0.1:8896). The preview loads QQ's UI with fixture replies and a fixture MA queue. Check the track list, test the playback buttons, send a message, and choose another voice in **设置**. The fixture player updates its state without audio.

## Verify on a real MA test instance

For a separate test installation with Docker, run from the repository root:

```sh
docker run --rm --name musicbuddy-ma-test \
  -p 127.0.0.1:18095:8095 \
  --mount "type=bind,source=$PWD/qqmusic_musicbuddy,target=/providers/qqmusic_musicbuddy,readonly" \
  -e PYTHONDEVMODE=1 \
  ghcr.io/music-assistant/server:dev --dev-providers-dir /providers
```

Open [the test Music Assistant](http://127.0.0.1:18095). The container binds only to localhost and uses independent temporary server data. For a source install instead, start a current MA server in development mode with `PYTHONDEVMODE=1` and `--dev-providers-dir /absolute/path/to/ma-qqmusic-musicbuddy`. The MA frontend must support provider pages. The browser bundle is already in the checkout, so MA itself needs no Bun installation.

1. In MA, connect the **QQ Music** music source using its normal sign-in and add **QQ Music MusicBuddy** under **Settings → Plugins**.
2. Open **Extras → QQ Music MusicBuddy**. Send a message using QQ's input, then ask a follow-up. The real replies should appear in QQ's chat panel.
3. In **设置**, switch to **晋一**, reload the page, and reopen **设置** to check the selection. If MA has an active queue, check that the current song and upcoming tracks match that queue.
4. Open the original weather panel. Choose your city, or click **使用当前位置** and grant location permission in your browser. Device location uses HTTPS or localhost. The plugin rounds device coordinates to two decimal places before looking up the city and temperature.
5. To test playback, connect an MA player, enqueue tracks from the local library in MA, then use play, pause, or the queue rows in the original MusicBuddy view.

Stop the Docker test instance with `Ctrl-C`. A running MA installation and its settings are separate from this test container.

## Compatibility

The QQ business request shapes were inspected in QQ Music for Mac 11.12.0 build 73289. The original UI bridge targets QQ's public `ai_radio` Webpack release identified by `runtime.d6111369e38e3617f3fc.bundle.js`. It runs QQ's UI in a sandboxed frame and relays chat and timbre requests to the authenticated provider page over a `MessageChannel`. MA keeps the QQ credentials server-side and uses `qqmusic-api-python==0.9.1` for the upstream chat.

Live text chat from the original UI and saving a timbre choice in MA were verified on a dev MA instance. The dark theme and layout were checked in an isolated preview with fixture queue data. Live track recommendations, narration playback, and speaker playback are still unverified.

City weather uses QQ's `GetWeather` when available. Device location uses the browser, with city lookup by [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) through [Nominatim](https://nominatim.org/). Current weather and the fallback for manual city lookup use [Open-Meteo](https://open-meteo.com/).

MusicBuddy keeps the latest conversation separately for each logged-in MA user while the plugin runs. If a narration segment is unavailable or expires, its song can still play. This version queues spoken clips before songs. Overlapping songs with narration and automatic refill are future work.
