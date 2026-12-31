"""The usage log: one numbers-only line per OpenRouter call, and never a reason for a call to fail."""

import json
import os
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

import httpx

from reel_analyzer.acquire import Frame
from reel_analyzer.config import load_config
from reel_analyzer.transcribe import transcribe
from reel_analyzer.vision import describe


class UsageLogTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.log = self.dir / "not" / "made" / "yet" / "usage.jsonl"
        self.media = self.dir / "secret-holiday.bin"
        self.media.write_bytes(b"media")
        self.set_env(
            OPENROUTER_API_KEY="test-key",
            REEL_ANALYZER_CONFIG=str(self.dir / "no-settings.json"),
            REEL_ANALYZER_USAGE_LOG=str(self.log),
            VISION_MODEL="asked/vision",
            TRANSCRIPTION_MODEL="asked/whisper",
        )

    def set_env(self, **values):
        patch = mock.patch.dict(os.environ, values)
        patch.start()
        self.addCleanup(patch.stop)

    async def call(self, leg, media, body, headers=None):
        """Run one leg against a canned OpenRouter reply."""

        def reply(_request):
            return httpx.Response(200, headers=headers, stream=httpx.ByteStream(json.dumps(body).encode()))

        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            return await leg(media, client, load_config())

    async def see(self, **reply):
        choices = [{"message": {"content": "a secret recipe"}}]
        return await self.call(describe, [Frame(0.0, self.media)], {"choices": choices, **reply})

    def lines(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    async def test_each_vision_call_appends_its_numbers(self):
        usage = {
            "prompt_tokens": 100,
            "completion_tokens": 20,
            "prompt_tokens_details": {"cached_tokens": 30, "cache_write_tokens": 5},
            "cost": 0.0012,
        }
        before = time.time()
        await self.see(id="gen-1", model="served/vision", usage=usage)
        await self.see(id="gen-2", model="served/vision", usage=usage)

        first, second = self.lines()
        self.assertEqual(second["id"], "gen-2")
        self.assertTrue(before <= first.pop("ts") <= time.time())
        self.assertGreaterEqual(first.pop("duration_ms"), 0)
        self.assertEqual(
            first,
            {
                "source": "reel-analyzer",
                "id": "gen-1",
                "model": "served/vision",
                "input": 70,
                "output": 20,
                "cache_read": 30,
                "cache_write": 5,
                "cost": 0.0012,
            },
        )

    async def test_transcription_call_logs_its_own_field_names(self):
        # This endpoint says input/output tokens, names no model, and sends its id as a header.
        usage = {"seconds": 9.2, "input_tokens": 83, "output_tokens": 30, "cost": 0.000508}
        await self.call(
            transcribe, self.media, {"text": "hello", "usage": usage}, {"X-Generation-Id": "gen-3"}
        )

        [line] = self.lines()
        self.assertEqual(
            [line[key] for key in ("id", "model", "input", "output", "cost")],
            ["gen-3", "asked/whisper", 83, 30, 0.000508],
        )

    async def test_missing_numbers_are_zero_and_missing_cost_is_left_out(self):
        await self.see(usage={"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": 30}})
        await self.see(usage=None)

        for line, cached in zip(self.lines(), (30, 0), strict=True):
            uuid.UUID(line["id"])
            self.assertEqual(
                [line[key] for key in ("input", "output", "cache_read", "cache_write")],
                [0, 0, cached, 0],
            )
            self.assertNotIn("cost", line)

    async def test_unwritable_log_does_not_break_the_call(self):
        self.set_env(REEL_ANALYZER_USAGE_LOG=str(self.media / "usage.jsonl"))  # its folder is a file

        with self.assertLogs("reel_analyzer.openrouter", "WARNING"):
            self.assertEqual(await self.see(), "a secret recipe")

    async def test_no_text_reaches_the_log(self):
        await self.see(id="gen-4", model="served/vision", usage={"cost": 0.1})
        await self.call(transcribe, self.media, {"text": "a secret password"})

        raw = self.log.read_text()
        for text in ("secret", "short-form video", str(self.dir), "test-key"):
            self.assertNotIn(text, raw)
        for line in self.lines():
            strings = {key for key, value in line.items() if not isinstance(value, (int, float))}
            self.assertEqual(strings, {"source", "id", "model"})


if __name__ == "__main__":
    unittest.main()
