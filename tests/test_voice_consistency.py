import asyncio
import unittest
from collections import OrderedDict
from unittest.mock import AsyncMock, patch

import app


class VoiceConsistencyTest(unittest.IsolatedAsyncioTestCase):
    def test_capture_and_summary_share_voice_and_delivery(self):
        live_voice = app.LIVE_CONFIG.speech_config
        summary_voice = app.SUMMARY_CONFIG.speech_config
        self.assertEqual(live_voice, summary_voice)
        self.assertEqual(live_voice.voice_config.prebuilt_voice_config.voice_name, "Zephyr")
        self.assertIsNone(live_voice.language_code)
        self.assertTrue(app.LIVE_CONFIG.system_instruction.startswith(app.VOICE_DELIVERY))
        self.assertTrue(app.SUMMARY_CONFIG.system_instruction.startswith(app.VOICE_DELIVERY))

    async def test_summary_replays_reuse_the_take_for_the_spoken_text(self):
        book = {"title": "Test book", "replacement_cost": {"url": "https://example.com/book"}}
        packet = {"books": [book], "items": [], "review_queue": []}
        without_prices = app.summary_text(packet, include_pricing=False)
        with_prices = app.summary_text(packet, include_pricing=True)
        render = AsyncMock(side_effect=[b"welcome recap", b"priced recap", b"updated recap"])
        with (patch.object(app, "summary_audio_cache", OrderedDict()),
              patch.object(app, "render_summary_audio", render)):
            results = await asyncio.gather(app.cached_summary_audio(without_prices, "test"),
                                           app.cached_summary_audio(without_prices, "test"))
            self.assertEqual(results, [b"welcome recap", b"welcome recap"])
            self.assertEqual(await app.cached_summary_audio(with_prices, "test"), b"priced recap")
            packet["books"].append(book)
            updated = app.summary_text(packet)
            self.assertEqual(await app.cached_summary_audio(updated, "test"), b"updated recap")
            self.assertEqual(render.await_count, 3)

    async def test_a_failed_summary_can_be_retried(self):
        render = AsyncMock(side_effect=[ValueError("No audio"), b"recap"])
        with (patch.object(app, "summary_audio_cache", OrderedDict()),
              patch.object(app, "render_summary_audio", render)):
            with self.assertRaises(ValueError):
                await app.cached_summary_audio("Recap", "test")
            self.assertEqual(await app.cached_summary_audio("Recap", "test"), b"recap")
