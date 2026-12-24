"""Boot an isolated MA server with the dev folder, without credentials or a player."""

import importlib
import os
from pathlib import Path

import pytest
from music_assistant_models.enums import ProviderTier


@pytest.mark.skipif(os.getenv("MA_TEST_BOOT") != "1", reason="Runs in the MA image job")
@pytest.mark.asyncio
async def test_community_provider_boot(tmp_path):
    testing = importlib.import_module("music_assistant.testing")
    root = Path(__file__).resolve().parents[2]
    async with testing.full_mass_context(tmp_path, dev_providers_paths=(root,)) as mass:
        manifest = mass.get_provider_manifest("qqmusic_musicbuddy")
        assert manifest.tier == ProviderTier.COMMUNITY
        assert manifest.depends_on == "qqmusic"
        assert manifest.page and manifest.page.scope.value == "queues.control"
        helper = importlib.import_module("music_assistant.helpers.util")
        plugin = await helper.load_provider_module(manifest)
        assert plugin.setup
        from music_assistant_models.config_entries import ProviderConfig

        config = ProviderConfig.parse(
            [],
            {
                "type": "plugin",
                "domain": manifest.domain,
                "instance_id": "musicbuddy-smoke",
                "values": {},
            },
        )
        buddy = await plugin.setup(mass, manifest, config)
        assert isinstance(
            buddy, importlib.import_module("music_assistant.models.plugin").PluginProvider
        )
        assert buddy.to_dict()["web_console"] is True
        entries = await buddy.get_config_entries()
        assert {o.key for o in entries} >= {
            "musicbuddy_enabled",
            "web_console",
            "timbre",
            "voice_enabled",
        }
        await buddy.handle_async_init()
        try:
            await buddy.loaded_in_mass()
        finally:
            await buddy.unload()
