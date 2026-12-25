# Native chat interactions

The adapter uses the verified view recorded in `web/assets.json`. Binary inspection was limited to UI/business selectors and control flow; credentials, signatures and cryptographic implementations are outside this investigation.

## Song titles

The original view builds title bindings separately for each assistant message. A binding contains `songTitle` and optionally a `queueItem` with `songId` and `songType`. Mentions without a card still have a clickable button; their fallback can otherwise send the title as a new chat suggestion. A global cache of previously seen titles cannot distinguish those cases.

The bridge intercepts the existing `onPlayDialogSong` prop at the pinned view's React dependency. It forwards the bound ID/type or an unbound title through the trusted host. It does not change QQ's rendering or use DOM text to guess which message owns a card. Rebuilt cards contain only IDs, titles and song types, excluding upstream stream URLs and deep links.

Native `QMRadioManager aiRadioFetchSongInfoAndPlayWithRadioId:songId:` at `0x10062de34` resolves song information using `keyWithSongId:Type:`. Its completion checks the radio list by song ID: an existing song calls `playRadioWithRadioId:songId:needAdd:`; otherwise it inserts at the next play index and starts the selection. The MA counterpart resolves metadata and uses `play_index` or `QueueOption.PLAY`, retaining normal queue items and metadata.

## Progress and continuation

`AiAssist` returns a pending message ID. `PollMessageChunk` carries real public `agentState.agentStateText` stages and completion. The plugin starts one background task, buffers bounded sanitized chunks, and serves the view's polling protocol. Empty polls wait for new chunks for up to one second; the adapter also limits empty-poll cadence. Error, cancellation and replacement of a turn terminate its polling.

The native continuation completion at `0x1001ba0ac` calls `aiRadioNoticeWebWithRefreshConversation`; that method at `0x1001be404` pushes command 4. The original view then reloads history. The bridge mirrors this with a per-user/account dialog revision after accepted continuation results, rather than sending another ordinary prompt. Stable opaque history IDs and the user's client message key let the view merge history without duplicating the live reply. Upstream session/message identifiers remain server-side for follow-up suggestions.

## Favorites and cover

The original facade reads ordered states through `querySongsILikeState`, and command 5 carries `{songId, type, favorite}`. QQ tracks read the SDK's paginated favorites list and use `like_song`/`unlike_song`. Reads are coalesced and cached per provider/login for two minutes; successful edits update the snapshot. Failed/incomplete reads do not become an empty library. MA queue rows use their stable local row IDs and resolve QQ mids before mutations. Other-source favorites use the caller's MA library state; clearing uses `None`, since `False` means dislike in MA.

The existing `showSingleSongWindow` cover callback now asks the trusted host to open MA's own hash route with `player` and `showFullscreenPlayer` query fields. The host resolves the physical player ID from the selected queue, preserving the current app route. The QQ child has no parent-document access, provider-session URL or navigation permissions.

## Verification

Offline tests use synthetic QQ metadata and a fake MA queue, without fetching songs or calling a real speaker. Browser regression tests cover per-message duplicate titles, original song types, existing favorites, failed-write rollback and cover navigation at desktop/phone sizes. Local acceptance additionally exercises the actual pinned QQ view with delayed public progress, command-4 history refresh and suggestion buttons. Official MA 2.11.2 is used for the isolated boot/settings compatibility test.
