# Native continuation reference

Observed in the locally installed QQ Music for Mac 11.12.0 (73289), ARM64 slice. This records business protocol behavior only; no authentication or signing algorithm is implemented here.

- `QMRadioManager fectchRadioSongListWithRadioId:fetchRadioAction:requestCount:nextStep:finish:` at `0x100631450` dispatches AI radio requests to the current session. The append guard at `0x100631678` permits fetching when `songList.count - playIndex <= 4`.
- `aiRadioFetchSongListWithSessionId:finish:` at `0x1001b86bc` builds context including `current_track` and the selected scene, plus location/weather when available. At `0x1001b8ca8` it sets `hintPayload.intent` to `continue`.
- `aiRadioSongListStartWithSessionId:hintPayload:finish:` at `0x1001ba420` sends `推荐歌曲` with the current song ID through `AiAssist`.
- The native parameter builder at `0x100557c2c` puts the song ID in `clientState.currentSongID`. It does not mark continuation as typed chat.
- The continuation coordinator at `0x1001b938c` checks that the session is still current, then polls the issued reply message ID for song chunks. This is reply consumption, not repeated new chat turns.

The plugin adapts these operations to MA queue events and `QueueOption.ADD`. Explicit new playlists use `QueueOption.REPLACE` to start at the first recommendation. Tests use synthetic replies and numerical PCM; this is not evidence of physical speaker playback or a live continuation response.
