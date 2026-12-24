"""Match metadata to QQ references without modifying the source media item."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Any

_SUFFIX = re.compile(r"\s*[\uff08(\[【]([^\uff08\uff09()\[\]【】]+)[\uff09)\]】]\s*$")
_RECORDING = re.compile(
    r"live|remix|mix|acoustic|instrumental|karaoke|remaster|re-?record|sped|slowed|"
    r"现场|現場|伴奏|纯音乐|純音樂|翻唱|重制|重製",
    re.IGNORECASE,
)


def normalized(value: object) -> str:
    return "".join(
        c for c in unicodedata.normalize("NFKC", str(value or "")).casefold() if c.isalnum()
    )


@dataclass(frozen=True)
class TrackIdentity:
    title: str
    artists: tuple[str, ...]
    album: str
    version: str
    duration: float
    isrcs: tuple[str, ...]

    @classmethod
    def read(cls, track: Any, duration: float | None = None) -> TrackIdentity:
        title = str(getattr(track, "name", "") or "")
        version = str(getattr(track, "version", "") or "")
        if (suffix := _SUFFIX.search(title)) and _RECORDING.search(suffix[1]):
            title = title[: suffix.start()]
            if not version:
                version = suffix[1]
        version_key = normalized(version)
        if version_key in {"albumversion", "studioversion", "originalversion", "原版", "录音室版"}:
            version_key = ""
        identifiers = getattr(track, "external_ids", ()) or ()
        isrcs = tuple(
            sorted(
                {
                    normalized(value)
                    for kind, value in identifiers
                    if getattr(kind, "value", kind) == "isrc" and value
                }
            )
        )
        return cls(
            normalized(title),
            tuple(
                sorted(
                    {normalized(a.name) for a in (getattr(track, "artists", ()) or ()) if a.name}
                )
            ),
            normalized(getattr(getattr(track, "album", None), "name", "")),
            version_key,
            float(getattr(track, "duration", 0) or duration or 0),
            isrcs,
        )

    @property
    def searchable(self) -> bool:
        return bool(self.title and (self.artists or self.isrcs))


def match_score(source: TrackIdentity, candidate: TrackIdentity) -> float:
    if source.version != candidate.version:
        return 0
    if source.isrcs and candidate.isrcs:
        if set(source.isrcs).isdisjoint(candidate.isrcs):
            return 0
        return 200
    if not source.title or source.title != candidate.title:
        return 0
    if not source.artists or source.artists != candidate.artists:
        return 0
    album_matches = bool(source.album and source.album == candidate.album)
    if source.duration > 0 and candidate.duration > 0:
        delta = abs(source.duration - candidate.duration)
        if delta > 5:
            return 0
        return 50 + (30 if album_matches else 0) + 10 - delta
    return 80 if album_matches else 0


def choose_match(source: TrackIdentity, candidates: list[Any], account_id: str) -> str | None:
    best_id, best_score = None, 0.0
    for candidate in candidates:
        mid = next(
            (
                mapping.item_id
                for mapping in getattr(candidate, "provider_mappings", ())
                if mapping.provider_instance == account_id and mapping.available
            ),
            None,
        )
        if not mid:
            continue
        score = match_score(source, TrackIdentity.read(candidate))
        if score > best_score:
            best_id, best_score = mid, score
    return best_id
