# Native continuation reference

Observed in the locally installed QQ Music for Mac 11.12.0 (73289), ARM64 slice. This records business protocol behavior only; no authentication or signing algorithm is implemented here.

- `QMRadioManager fectchRadioSongListWithRadioId:fetchRadioAction:requestCount:nextStep:finish:` at `0x100631450` dispatches AI radio requests to the current session. The append guard at `0x100631678` permits fetching when `songList.count - playIndex <= 4`.
- `aiRadioFetchSongListWithSessionId:finish:` at `0x1001b86bc` builds context including `current_track` and the selected scene, plus location/weather when available. At `0x1001b8ca8` it sets `hintPayload.intent` to `continue`.
- `aiRadioSongListStartWithSessionId:hintPayload:finish:` at `0x1001ba420` sends `推荐歌曲` with the current song ID through `AiAssist`.
- The native parameter builder at `0x100557c2c` puts the song ID in `clientState.currentSongID`. It does not mark continuation as typed chat.
- The continuation coordinator at `0x1001b938c` checks that the session is still current, then polls the issued reply message ID for song chunks. This is reply consumption, not repeated new chat turns.

The plugin adapts these operations to MA queue events and `QueueOption.ADD`. Explicit new playlists use `QueueOption.REPLACE` to start at the first recommendation. Tests use synthetic replies and numerical PCM; this is not evidence of physical speaker playback or a live continuation response.

## Introduction preparation for matched tracks

`QMAIRadioUpdateSongTextCgi` at `0x100401f8c` names `music.modio.ModioSong.UpdateSongText`. Its parameter builder at `0x100401fb0` sends `session_id` and `songids`. `QMRadioManager aiRadioUpdateSongTextWithSessionId:` at `0x1001bfd8c` collects numeric IDs from remaining tracks and sends this operation before consuming prepared introductions. Cross-source narration uses the same business operation for the metadata-matched QQ ID, without adding a QQ track to MA's queue or altering the original media item.

## New conversation

The pinned original view's `startNewDialog` shows its own QQ confirmation popup, then calls `AiAssist` with an empty `sessionID`, `userMsgText: "推荐歌曲"` and `hintPayload.intent: "plan_today"`. It replaces the visible messages only after a successful reply. Subsequent typed messages include the new session. This is not a periodic chat probe and does not require deleting the old conversation on the server.

The ARM64 business dispatcher `aiRadioDispatchWebCmd:` at `0x1001baeb0` reads `sessionId`, applies it through `setRadio:sessionId:` at `0x1001bb0b4`, and returns `currentAIRadioSessionId` in its state response (`0x1001bb574`, `0x1001bbb24`). `aiRadioNoticeWebWithRefreshConversation` at `0x1001be404` also pushes a refresh command to the view. The MA bridge therefore keeps a new opaque view session for each successful new dialog, instead of returning the same constant for every dialog. Real QQ session identifiers remain on the server.

Local browser verification uses the actual pinned view with synthetic responses, including confirming and cancelling its popup on desktop and mobile. It does not establish the behavior of a particular remote browser or QQ account.

## Scene selection

The original view persists `setting.currentSceneId`, sends `AIRadioUpdate` command 2 with `scene.scene_mode`, and calls `startNewDialog` with that context only when the selected scene differs. Native `aiRadioDispatchWebCmd:` forwards the `scene` dictionary to `setAiRadioScene:` at `0x1001bb2ac`; that setter is at `0x100639a04`, with its getter at `0x100639b98`. The MA adapter stores the user's selection and returns `currentSceneId` in subsequent native settings reads. It waits for the preference write before forwarding the original `plan_today` request and does not manufacture an additional recommendation on refresh.
