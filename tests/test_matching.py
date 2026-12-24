"""Metadata-only matches using synthetic tracks, without fetching any media."""

from types import SimpleNamespace

import pytest

from qqmusic_musicbuddy.matching import TrackIdentity, choose_match


def track(
    name="Synthetic Song",
    artist="Example Artist",
    album="Example Album",
    duration=180,
    version="",
    isrc="",
    account="qq-test",
    available=True,
):
    return SimpleNamespace(
        name=name,
        artists=[SimpleNamespace(name=artist)] if artist else [],
        album=SimpleNamespace(name=album) if album else None,
        duration=duration,
        version=version,
        external_ids={("isrc", isrc)} if isrc else set(),
        provider_mappings=[
            SimpleNamespace(provider_instance=account, available=available, item_id="qq-mid")
        ],
    )


@pytest.mark.parametrize(
    "changes",
    [
        {"name": "Another Song"},
        {"artist": "Cover Artist"},
        {"version": "Live"},
        {"name": "Synthetic Song (Live)"},
        {"version": "Instrumental"},
        {"duration": 200},
        {"available": False},
        {"account": "another-account"},
    ],
)
def test_wrong_recordings_and_accounts_are_not_selected(changes):
    assert choose_match(TrackIdentity.read(track()), [track(**changes)], "qq-test") is None


def test_normalized_metadata_and_album_tie_break_preserve_source():
    source = track(
        name="\uff33\uff59\uff4e\uff54\uff48\uff45\uff54\uff49\uff43 Song", artist="EXAMPLE ARTIST"
    )
    other_album, right_album = track(album="Compilation"), track()
    right_album.provider_mappings[0].item_id = "right-mid"
    assert (
        choose_match(TrackIdentity.read(source), [other_album, right_album], "qq-test")
        == "right-mid"
    )
    assert source.name == "\uff33\uff59\uff4e\uff54\uff48\uff45\uff54\uff49\uff43 Song"


def test_matching_isrc_can_resolve_localized_metadata_but_conflicts_are_rejected():
    identity = TrackIdentity.read(track(isrc="AB-123-45-67890"))
    candidate = track(name="Localized Name", artist="Localized Artist", isrc="AB1234567890")
    assert choose_match(identity, [candidate], "qq-test") == "qq-mid"
    candidate = track(isrc="ZZ9999999999")
    assert choose_match(identity, [candidate], "qq-test") is None


def test_missing_duration_needs_matching_album_and_unknown_artists_are_not_guessed():
    identity = TrackIdentity.read(track(duration=0))
    assert choose_match(identity, [track(album="Compilation")], "qq-test") is None
    assert choose_match(identity, [track()], "qq-test") == "qq-mid"
    assert not TrackIdentity.read(track(artist="")).searchable


def test_live_suffix_matches_the_same_explicit_recording_version():
    source = TrackIdentity.read(track(name="Synthetic Song (Live)"))
    assert choose_match(source, [track(version="Live")], "qq-test") == "qq-mid"
