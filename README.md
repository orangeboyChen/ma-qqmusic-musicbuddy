# QQ音乐 · 音乐搭子 for Music Assistant

This experimental MA plugin uses the connected QQ Music source for chat, recommendations, the companion diary, voice selection and song introductions. The bundled TypeScript bridge loads the original QQ MusicBuddy web view. It requires an MA build with provider pages and QQ Music support.

## Playback and settings

Open **Settings → Plugins → QQ音乐 · 音乐搭子**. The plugin exposes four controls.

| Setting | Behavior |
| --- | --- |
| 音乐搭子 | Starts off on a fresh installation. Enable it for the current MA queue here or in the upper right of the web view. |
| 语音播报 | Allows spoken introductions on a playing Sendspin device with native announcement mixing. |
| 音色 | Picks a QQ voice by name. The web view also loads QQ’s current voice catalog. |
| 网页控制台 | On by default. Switch it off to deny page requests while leaving the queue listener and spoken introductions available. |

Opening a previous conversation restores QQ history. Chat probes do not send user messages. A new recommendation replaces upcoming items after the player’s committed position. MA retains the current track, its metadata and any audio the device has already committed to. Autoplay can add further tracks. Selecting a title in chat or the diary plays its existing queue entry or asks MA to insert and immediately start the selection. When a title has no ID, the first available exact title match from the source is used.

The phone view shows the introduction above the player. Swipe left for chat and right to return. Tap the list icon to open the queue sheet. Tap the date’s weather control to choose a city or grant device location permission.

## MA client integration

The stock MA frontend opens provider pages in a new tab under **Extras**. The optional [MA frontend change](integrations/ma-frontend.patch) adds a dedicated Plugins entry and route at `/#/qqmusic-musicbuddy` on a direct, same-origin connection. The integrated view keeps MA navigation and the player visible. It only loads the fixed local bridge. QQ runs in its own sandbox. The general provider-page sandbox and other plugins are unchanged. Remote and Ingress connections retain MA’s normal external-page behavior. A stock client may still list a disabled console, but the plugin rejects access.

The client change targets [music-assistant/frontend 2.17.412](https://github.com/music-assistant/frontend/tree/2.17.412). It is separate from plugin installation and has not been released by MA. To test it, run the following from this repository, then serve the resulting `music_assistant_frontend` build from your test MA server.

```sh
git clone --depth 1 --branch 2.17.412 https://github.com/music-assistant/frontend.git ../ma-frontend
git -C ../ma-frontend apply "$PWD/integrations/ma-frontend.patch"
cd ../ma-frontend
pnpm install --frozen-lockfile
pnpm build
```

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

1. In MA, connect the **QQ Music** music source using its normal sign-in and add **QQ音乐 · 音乐搭子** under **Settings → Plugins**.
2. Select a test player. Open **QQ音乐 · 音乐搭子** and switch it on. Try “我想找适合午休的安静纯音乐，能说说怎么挑吗？” in QQ's input. Expand the progress header when it appears and select a follow-up suggestion. The bridge collects the reply before showing it in QQ's chat panel.
3. In **设置**, switch to **晋一**, reload the page, and reopen **设置** to check the selection. If MA has an active queue, check that the current song and upcoming tracks match that queue.
4. Open the original weather panel. Choose your city, or click **使用当前位置** and grant location permission in your browser. Device location uses HTTPS or localhost. The plugin rounds device coordinates to two decimal places before looking up the city and temperature.
5. Test a song you have access to. Check the MA queue after selecting a title in chat or the diary. Switch off narration and confirm the current track remains selected.

Stop the Docker test instance with `Ctrl-C`. A running MA installation and its settings are separate from this test container.

## Compatibility

The QQ business request shapes were inspected in QQ Music for Mac 11.12.0 build 73289. The original UI bridge targets QQ's public `ai_radio` Webpack release identified by `runtime.d6111369e38e3617f3fc.bundle.js`. It runs QQ's UI in a sandboxed frame and relays chat and timbre requests to the authenticated provider page over a `MessageChannel`. MA keeps the QQ credentials server-side and uses `qqmusic-api-python==0.9.1` for the upstream chat.

The chat requests use the Mac WebView's common parameters (`ct=6`, `cv=111200`, `platform=wk_v17`) on the existing QQ SDK session. The version follows the Mac client's major × 10000 + minor × 100 + patch convention. In a live comparison, the SDK defaults produced an upgrade notice in a successful HTTP response. Changing only `ct` and `cv` restored progress and recommendations for the same prompt. The original UI rendered the reply and follow-up suggestions on a dev MA instance. The provider uses private MA QQ and Sendspin interfaces. Verify their compatibility on each server upgrade.

City weather uses QQ's `GetWeather` when available. Device location uses the browser, with city lookup by [OpenStreetMap contributors](https://www.openstreetmap.org/copyright) through [Nominatim](https://nominatim.org/). Current weather and the fallback for manual city lookup use [Open-Meteo](https://open-meteo.com/).

MA stores session references, per-user voice choices and per-queue settings locally. QQ credentials stay with the connected provider. Keep temporary page URLs private. The plugin sends prompts and song identifiers to QQ and requests QQ-provided speech when enabled. Speech is rendered to a temporary file for the native announcement mixer. Other devices skip narration to avoid interrupting playback. End-to-end audible mixing depends on the player and its active stream.
