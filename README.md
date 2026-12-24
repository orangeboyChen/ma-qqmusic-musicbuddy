# MA QQ Music MusicBuddy

Music Assistant plugin for the original QQ Music MusicBuddy. It has a chat page under **Extras**. Keep talking in the same MusicBuddy session, select a QQ narration voice and a player, then queue the current recommendations with their original narration.

The plugin sends `AiAssist`, `PollMessageChunk` and `GetSongTTS` through the account already connected to MA's QQ Music source. MA resolves recommended tracks by their QQ song IDs and handles playback. The first version queues each spoken segment directly before its song.

## Install in a test MA server

Use a Music Assistant server and frontend with provider pages and the local developer-provider loader. The plugin targets the server API at [9e71e65](https://github.com/music-assistant/server/tree/9e71e65427255e29f55e7e7affbda8f131ac37c6) and the QQ Music source using `qqmusic-api-python==0.9.1`.

1. Clone this repository where the MA server can read it. For a container install, mount the checkout in the server container.
2. Start your test MA server with `PYTHONDEVMODE=1` and add `--dev-providers-dir /absolute/path/to/ma-qqmusic-musicbuddy` to its existing `mass` arguments.
3. Connect **QQ Music** as a music source in MA, then add **QQ Music MusicBuddy** under **Settings → Plugins**.
4. In the plugin settings, set **MusicBuddy voices** to the QQ timbre IDs available to your account. The format is `Name=ID,Other name=Other ID`. The voice catalog and mappings from display names such as 鹿鸣 to native IDs have yet to be verified.
5. Open **Extras → QQ Music MusicBuddy**. Send a message and review the reply. Choose a configured voice and a MA player, then click **加入下一首** to enqueue the batch. **关闭语音播报** queues the songs without narration.

## Prototype status

The business request shapes were inspected in QQ Music for Mac 11.12.0 build 73289. CI uses synthetic responses and tests the MA plugin page, QQ SDK request construction, conversation continuity, and queue handoff without connecting to QQ Music or an audio player. Live MusicBuddy access through an MA-linked QQ account, voice IDs, and playback on a real MA server remain to be verified.

Conversational replies without songs still appear in chat. The page keeps the latest session separately for each logged-in MA user while the plugin runs. Unavailable or expired narration can be skipped so the associated songs remain playable. The plugin queues speech and music as consecutive items in this version. Overlapping a song with speech and automatic queue refill are future work.

## Development

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
node --check qqmusic_musicbuddy/web/app.js
uv run --locked python -m pytest --cov=qqmusic_musicbuddy --cov-report=term-missing
```
