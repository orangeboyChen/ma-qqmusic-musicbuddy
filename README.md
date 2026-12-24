# MA QQ Music MusicBuddy

Experimental Music Assistant integration for QQ Music MusicBuddy. Open **Extras → QQ Music MusicBuddy → 打开 QQ 音乐原版** to load QQ's original interface inside an MA-hosted page. The official iframe runs on QQ's origin. QQ's original controls rely on the desktop app for native actions. The accompanying test interface exercises continued chat, timbre selection, and the MA playback queue using the QQ Music source connected to MA.

The plugin sends `AiAssist`, `PollMessageChunk` and `GetSongTTS` through the account already connected to MA's QQ Music source. MA resolves recommended tracks by their QQ song IDs and handles playback. The first version queues each spoken segment directly before its song.

## Verify locally without a QQ account

Install [Bun](https://bun.sh/docs/installation) and [uv](https://docs.astral.sh/uv/getting-started/installation/). The browser test also uses Node.js with Playwright.

```sh
cd ~/Project/ma-qqmusic-musicbuddy
bun install --frozen-lockfile
uv sync --locked
bun run playwright install chromium --only-shell
bun run verify
```

This runs ESLint and TypeScript checking, rebuilds the browser bundle, and then runs the Python provider and Chromium tests. The browser tests cover opening the official frame with a fixture at the QQ URL, a continuing conversation, selecting a voice, enqueuing the recommendations, and retaining the message on an API error.

To check the page yourself, run `bun run preview` and open [the local preview](http://127.0.0.1:8896). Say hello, then ask for a recommendation. Pick a fixture voice and click **加入下一首**. You should see two songs and two narration entries reported in the simulated queue. The preview uses the actual plugin page handlers, with fixture QQ replies and a fake MA player queue. It fetches no audio.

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
2. Open **Extras → QQ Music MusicBuddy**, then click **打开 QQ 音乐原版** to see QQ's interface. Return to the test page with the browser's Back button. Send a message, then ask a follow-up. The two messages should appear in one chat. Ask for songs and check that the response includes a recommendation list. If the QQ source works but MusicBuddy rejects the request, note which operation and upstream code the page reports. Passing the offline suite does not establish QQ account access to MusicBuddy.
3. Use **MusicBuddy voices** in the plugin settings to configure the original voice choices. The official QQ MusicBuddy WebView includes `鹿鸣=timbre_luming,晋一=timbre_jinyi` as fallback choices. Select **关闭语音播报** to check the song path without narration.
4. Choose an available MA player, pick the voice and click **加入下一首**. Inspect that player's queue. Each successful spoken clip should appear before its matching track. A Docker Desktop test instance may need a manually configured player or a supported browser player if LAN discovery does not reach it.

Stop the Docker test instance with `Ctrl-C`. A running MA installation and its settings are separate from this test container.

## Compatibility

The QQ business request shapes were inspected in QQ Music for Mac 11.12.0 build 73289. The plugin targets MA's provider-page and local developer-provider APIs and the QQ Music source using `qqmusic-api-python==0.9.1`. Live text chat was verified through the plugin on a dev MA instance. Live track recommendations, narration playback, and speaker playback are still unverified.

MusicBuddy keeps the latest conversation separately for each logged-in MA user while the plugin runs. If a narration segment is unavailable or expires, its song can still play. This version queues spoken clips before songs. Overlapping songs with narration and automatic refill are future work.
