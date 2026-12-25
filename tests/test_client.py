"""Use synthetic CGI replies to verify the native MusicBuddy protocol."""

import base64
import json
from time import monotonic
from unittest.mock import AsyncMock

import pytest

from qqmusic_musicbuddy import client
from qqmusic_musicbuddy.client import (
    ASSISTANT_MODULE,
    COMPANION_MODULE,
    NARRATION_MODULE,
    WEATHER_MODULE,
    MusicBuddy,
    MusicBuddyError,
)


def marker(*songs):
    items = [{"ID": song_id, "mainText": title, "ppurl": "unused"} for song_id, title in songs]
    encoded = base64.b64encode(json.dumps({"items": items}).encode()).decode()
    return f'<music-content data="{encoded}"/>'


def chunk(index, text, final=False):
    return {"chunkIdx": index, "text": text, "isLastChunk": final}


async def test_chat_resumes_native_session_and_parses_split_recommendations(monkeypatch):
    monkeypatch.setattr(client, "POLL_INTERVAL", 0)
    tag = marker((14, "First"), ("19", "Second"), (14, "Repeated"))
    call = AsyncMock(
        side_effect=[
            {"sessionID": "server-session", "respMsg": {"msgId": "reply"}},
            {"retCode": 1, "respMsg": [chunk(0, "可以试试" + tag[:30])]},
            {
                "retCode": 1,
                "respMsg": [
                    chunk(0, "duplicate"),
                    chunk(1, tag[30:] + "。", True),
                ],
            },
        ]
    )
    program = await MusicBuddy(call).chat("prior-session", "想听点安静的歌", current_song_id=13)
    assert program.session_id == "server-session"
    assert program.reply == "可以试试。"
    assert [(song.id, song.title) for song in program.songs] == [(14, "First"), (19, "Second")]
    module, method, params = call.await_args_list[0].args
    assert (module, method) == (ASSISTANT_MODULE, "AiAssist")
    assert params["sessionID"] == "prior-session"
    assert params["clientState"] == {
        "currentSongID": 13,
        "chatInterface": 4,
        "userInputType": 2,
        "enableListenPartner": 1,
    }
    assert params["ctrlParams"] == {"disableStream": 0}
    assert "currentSongID" not in params
    assert json.loads(params["hintPayload"])["userMsgClientKey"] == params["userMsgClientKey"]
    assert call.await_args.args[2]["lastChunkIdx"] == 0


async def test_new_conversation_can_chat_without_recommending_any_songs():
    call = AsyncMock(
        side_effect=[
            {"sessionID": "new", "respMsg": {"msgId": "message"}},
            {"retCode": 1, "respMsg": [chunk(1, "午安。", True)]},
        ]
    )
    program = await MusicBuddy(call).chat(None, "你好")
    assert "sessionID" not in call.await_args_list[0].args[2]
    assert program.session_id == "new"
    assert program.reply == "午安。"
    assert program.songs == ()


@pytest.mark.parametrize("msg_type", [1001, 1002])
async def test_final_replacement_supersedes_partial_content_and_progress(msg_type):
    partial = {**chunk(1, "请升级" + marker((1, "Old"))), "agentState": {"agentStateText": "Old"}}
    final = {**chunk(2, "请升级后再试", True), "msgType": msg_type}
    call = AsyncMock(
        side_effect=[
            {"sessionID": "s", "respMsg": {"msgId": "m"}},
            {"retCode": 1, "respMsg": [partial, final]},
        ]
    )
    result = await MusicBuddy(call).chat(None, "Test")
    assert result.reply == "请升级后再试"
    assert result.songs == result.progress == ()


async def test_initial_recommendation_and_follow_up_hints_use_qq_message_ids():
    call = AsyncMock(
        side_effect=[
            {
                "sessionID": "s",
                "userMsgID": "user",
                "respMsg": {**chunk(0, "Hi", True), "msgId": "ai"},
            },
            {"hintList": [{"text": "More"}, {"text": "Link", "schemaUrl": "skip"}]},
        ]
    )
    buddy = MusicBuddy(call)
    result = await buddy.chat(None, "推荐歌曲", intent="plan_today")
    params = call.await_args.args[2]
    assert params["clientState"]["chatInterface"] == 3
    assert "userInputType" not in params["clientState"]
    assert json.loads(params["hintPayload"])["intent"] == "plan_today"
    assert await buddy.hints(result) == [{"text": "More"}]
    assert call.await_args.args == (
        ASSISTANT_MODULE,
        "GetHint",
        {
            "scenario": 5,
            "sessionID": "s",
            "lastUserMsgID": "user",
            "lastAiMsgID": "ai",
            "enableListenPartner": 1,
        },
    )


async def test_complete_initial_reply_keeps_original_track_item_id():
    marker_data = {"type": 0, "items": [{"itemId": 31, "mainText": "轻音乐"}]}
    encoded = base64.urlsafe_b64encode(json.dumps(marker_data).encode()).decode().rstrip("=")
    reply = f'试试这首。<music-content data="{encoded}"/>'
    call = AsyncMock(return_value={"sessionID": "new", "respMsg": chunk(0, reply, True)})
    program = await MusicBuddy(call).chat(None, "来点轻音乐")
    assert program.reply == "试试这首。"
    assert [(song.id, song.title) for song in program.songs] == [(31, "轻音乐")]
    assert call.await_count == 1


async def test_chat_reads_structured_recommendations_from_poll():
    text = "为你找到两首歌"
    call = AsyncMock(
        side_effect=[
            {
                "sessionID": "new",
                "respMsg": {"msgId": "message", "musicContent": {"items": None}},
            },
            {
                "retCode": 1,
                "respMsg": [
                    {
                        **chunk(1, ""),
                        "agentState": {"agentStateText": "正在挑选歌曲"},
                    },
                    {
                        **chunk(2, text, True),
                        "agentState": {"agentStateText": "正在挑选歌曲"},
                        "musicContent": {
                            "items": [
                                {"itemId": 31, "ID": "", "mainText": "第一首"},
                                {"itemId": 48, "ID": "", "mainText": "第二首"},
                            ],
                            "typeStr": "",
                        },
                    },
                ],
            },
        ]
    )
    program = await MusicBuddy(call).chat(None, "来点轻音乐吧")
    assert program.reply == text
    assert program.progress == ("正在挑选歌曲",)
    assert [(song.id, song.title) for song in program.songs] == [
        (31, "第一首"),
        (48, "第二首"),
    ]


async def test_weather_uses_native_city_and_public_fields():
    weather = {"AreaName": "北京", "Phenomena": "晴", "Temperature": "18"}
    call = AsyncMock(return_value={"rsp": {**weather, "extra": {}}})
    assert await MusicBuddy(call).weather("北京") == weather
    call.assert_awaited_once_with(WEATHER_MODULE, "GetWeather", {"CityName": "北京"})


async def test_scene_hint_and_companion_data_use_the_native_business_fields():
    call = AsyncMock(return_value={"sessionID": "new", "respMsg": chunk(0, "你好。", True)})
    await MusicBuddy(call).chat(None, "你好", scene="relax")
    params = call.await_args.args[2]
    assert json.loads(params["hintPayload"]) == {
        "scene_mode": "relax",
        "userMsgClientKey": params["userMsgClientKey"],
    }
    call.reset_mock(return_value=True)
    call.return_value = {"rsp": {"stories": []}}
    assert await MusicBuddy(call).companion("story", "next") == {"stories": []}
    call.assert_awaited_once_with(
        COMPANION_MODULE, "GetCompanionStory", {"cursor": "next", "count": 10}
    )


async def test_poll_cursor_only_advances_after_new_data(monkeypatch):
    monkeypatch.setattr(client, "POLL_INTERVAL", 0)
    call = AsyncMock(
        side_effect=[
            {"sessionID": "session", "respMsg": {"msgId": "message"}},
            {"retCode": 0},
            {"retCode": 1, "respMsg": [chunk(1, "First")]},
            {"retCode": 1, "respMsg": [chunk(1, "Duplicate"), chunk(2, " second", True)]},
        ]
    )
    program = await MusicBuddy(call).chat("session", "Continue")
    assert program.reply == "First second"
    assert [entry.args[2]["lastChunkIdx"] for entry in call.await_args_list[1:]] == [0, 0, 1]


async def test_voice_request_uses_original_string_id_and_keeps_clip_order():
    call = AsyncMock(
        return_value={
            "code": 0,
            "data": {
                "voices": ["https://voice.example/s1", "https://voice.example/s2"],
                "text": "介绍",
                "url_ttl": 120,
            },
        }
    )
    before = monotonic()
    result = await MusicBuddy(call).narration("session", 123, "qq_voice_fixture")
    call.assert_awaited_once_with(
        NARRATION_MODULE,
        "GetSongTTS",
        {"session_id": "session", "songid": 123, "timbre_id": "qq_voice_fixture"},
    )
    assert result.text == "介绍"
    assert result.urls == ("https://voice.example/s1", "https://voice.example/s2")
    assert before + 120 <= result.expires_at <= monotonic() + 120


@pytest.mark.parametrize("ttl", [0, None])
async def test_no_playable_narration_without_positive_expiry(ttl):
    call = AsyncMock(
        return_value={
            "voices": ["https://voice.example/s1"],
            **({"url_ttl": ttl} if ttl is not None else {}),
        }
    )
    assert (await MusicBuddy(call).narration("session", 123, "voice")).urls == ()


async def test_business_error_is_not_retried_or_leaked():
    call = AsyncMock(return_value={"retCode": 403, "retMsg": "sensitive detail"})
    with pytest.raises(MusicBuddyError, match="code 403"):
        await MusicBuddy(call).chat("session", "Test")
    assert call.await_count == 1


async def test_bad_song_marker_fails_without_using_its_contents():
    call = AsyncMock(
        side_effect=[
            {"sessionID": "session", "respMsg": {"msgId": "message"}},
            {"retCode": 1, "respMsg": [chunk(1, '<music-content data="%%"/>', True)]},
        ]
    )
    with pytest.raises(MusicBuddyError, match="malformed song marker"):
        await MusicBuddy(call).chat("session", "Recommend")


async def test_poll_timeout(monkeypatch):
    monkeypatch.setattr(client, "MAX_POLL_SECONDS", 0.01)
    call = AsyncMock(
        side_effect=[
            {"sessionID": "session", "respMsg": {"msgId": "message"}},
            {"retCode": 0},
        ]
    )
    with pytest.raises(MusicBuddyError, match="in time"):
        await MusicBuddy(call).chat("session", "Test")


async def test_poll_stops_for_an_unexpected_business_error():
    call = AsyncMock(
        side_effect=[
            {"sessionID": "session", "respMsg": {"msgId": "message"}},
            {"retCode": -12},
        ]
    )
    with pytest.raises(MusicBuddyError, match=r"poll failed \(code -12\)"):
        await MusicBuddy(call).chat("session", "Test")
    assert call.await_count == 2


async def test_history_keeps_song_ids_and_removes_probes_and_private_fields():
    call = AsyncMock(
        return_value={
            "msgList": [
                {"msgType": 1, "text": "轮询请求"},
                {"msgType": 2, "text": "unrelated"},
                {"msgType": 1, "text": "Select", "hintPayload": '{"location":"private"}'},
                {"msgType": 2, "text": "《Song》" + marker((42, "Song"))},
            ]
        }
    )
    history = await MusicBuddy(call).history("session")
    assert len(history) == 2
    assert history[-1]["songs"] == [{"id": 42, "title": "Song"}]
    assert "private" not in str(history) and "unused" not in str(history)
    assert history[-1]["text"] == "《Song》"


async def test_diary_voices_and_intro():
    call = AsyncMock(
        side_effect=[
            {"rsp": {"recentSongs": [{"songId": 42}]}},
            {
                "timbres": [
                    {"id": "timbre_one", "name": "One", "image_url": "image", "description": "text"}
                ]
            },
            {"status": 1, "text": "pending"},
            {"status": 2, "text": " intro "},
        ]
    )
    buddy = MusicBuddy(call)
    assert (await buddy.companion("songs"))["recentSongs"] == [{"songId": 42}]
    assert (await buddy.timbres())[0]["name"] == "One"
    assert await buddy.song_text("session", 42) == ""
    assert await buddy.song_text("session", 42) == "intro"


async def test_continuation_matches_native_intent_and_resumes_only_its_reply():
    call = AsyncMock(
        side_effect=[
            {"sessionID": "same-session", "respMsg": {"msgId": "continuation"}},
            {"retCode": 1, "respMsg": [chunk(0, marker((42, "Next")), True)]},
        ]
    )
    program = await MusicBuddy(call).continue_program(
        "same-session",
        13,
        context={"scene_mode": "relax", "current_track": {"song_id": 13, "song_name": "Now"}},
    )
    module, method, params = call.await_args_list[0].args
    assert (module, method) == (ASSISTANT_MODULE, "AiAssist")
    assert params["sessionID"] == "same-session"
    assert params["userMsgText"] == "推荐歌曲"
    assert params["clientState"] == {"currentSongID": 13}
    assert json.loads(params["hintPayload"]) == {
        "intent": "continue",
        "scene_mode": "relax",
        "current_track": {"song_id": 13, "song_name": "Now"},
    }
    assert call.await_args_list[1].args[1] == "PollMessageChunk"
    assert call.await_args_list[1].args[2]["msgID"] == "continuation"
    assert [song.id for song in program.songs] == [42]


async def test_external_song_preparation_uses_the_native_business_operation():
    call = AsyncMock(return_value={"code": 0})
    await MusicBuddy(call).prepare_song("session", 42)
    call.assert_awaited_once_with(
        NARRATION_MODULE, "UpdateSongText", {"session_id": "session", "songids": [42]}
    )
    call.return_value = {"code": 9}
    with pytest.raises(MusicBuddyError, match="preparation failed"):
        await MusicBuddy(call).prepare_song("session", 42)


async def test_public_progress_callback_precedes_final_reply_and_marks_replacement():
    seen = []

    async def call(module, method, params):
        if method == "AiAssist":
            return {"sessionID": "s", "respMsg": {"msgId": "m"}}
        if params["lastChunkIdx"] == 0:
            return {
                "retCode": 1,
                "respMsg": [
                    {**chunk(1, ""), "agentState": {"agentStateText": "First public stage"}}
                ],
            }
        assert seen[-1][0] == ("First public stage",)
        return {
            "retCode": 1,
            "respMsg": [
                {
                    **chunk(
                        2,
                        '<agent-step step-name="Public label">Public status</agent-step>'
                        "<agent-text>Answer</agent-text>",
                        True,
                    ),
                    "msgType": 1001,
                }
            ],
        }

    result = await MusicBuddy(call).chat(
        None, "Test", on_progress=lambda *event: seen.append(event)
    )
    assert "Answer" in result.reply
    assert seen[-1][0] == ("Public label", "Public status") and seen[-1][2] is True
    assert all(event[1] > 0 for event in seen)


async def test_history_retains_song_type_and_stable_opaque_ids():
    content = {
        "type": 0,
        "items": [{"itemId": 42, "mainText": "Song", "songData": {"id": 42, "type": 1}}],
    }
    encoded = base64.b64encode(json.dumps(content).encode()).decode()
    call = AsyncMock(
        return_value={
            "msgList": [
                {
                    "msgType": 2,
                    "msgId": "private-message",
                    "msgTimestampMs": 123,
                    "text": '《Song》<music-content data="' + encoded + '"/>',
                }
            ]
        }
    )
    first = await MusicBuddy(call).history("private-session")
    second = await MusicBuddy(call).history("private-session")
    assert first == second
    assert first[0]["songs"] == [{"id": 42, "title": "Song", "type": 1}]
    assert first[0]["msgId"].startswith("mb-history-")
    assert "private" not in str(first)
