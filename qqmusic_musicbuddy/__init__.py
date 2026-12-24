"""QQ Music MusicBuddy plugin for Music Assistant."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from music_assistant.mass import MusicAssistant
    from music_assistant_models.config_entries import ProviderConfig
    from music_assistant_models.provider import ProviderManifest

    from .provider import MusicBuddyProvider


async def setup(
    mass: MusicAssistant, manifest: ProviderManifest, config: ProviderConfig
) -> MusicBuddyProvider:
    """Load the plugin inside a Music Assistant server."""
    from .provider import MusicBuddyProvider

    return MusicBuddyProvider(mass, manifest, config, set())
