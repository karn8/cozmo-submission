import asyncio
import base64
import json
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID

import cv2
import numpy as np

import app as cozmo


class IdleGuide:
    send_client_content = AsyncMock()
    send_realtime_input = AsyncMock()

    async def receive(self):
        await asyncio.Event().wait()
        yield  # This connection stays open without replying.


@asynccontextmanager
async def connect(*args, **kwargs):
    yield IdleGuide()


@asynccontextmanager
async def fake_client():
    yield SimpleNamespace(live=SimpleNamespace(connect=connect))


class CaptureSocket:
    url = SimpleNamespace(scheme="ws")
    headers = {"host": "testserver", "origin": "http://testserver"}
    accept = AsyncMock()
    close = AsyncMock()

    def __init__(self, *messages):
        self.incoming = asyncio.Queue()
        for message in messages:
            self.incoming.put_nowait(message)
        self.sent = []

    async def receive_json(self):
        return await self.incoming.get()

    async def send_json(self, message):
        self.sent.append(message)


class CaptureTimeoutTest(unittest.IsolatedAsyncioTestCase):
    async def test_time_limit_saves_the_last_frame_and_opens_a_draft(self):
        _, jpeg = cv2.imencode(".jpg", np.zeros((80, 100, 3), dtype=np.uint8))
        socket = CaptureSocket(
            {"type": "start", "country": "IN", "currency": "INR"},
            {"type": "frame", "data": base64.b64encode(jpeg).decode()},
        )

        async def empty_detection(client, jpeg, ref, context, *, model):
            return {"frame_ref": ref, "books": [], "items": [], "capture_issue": "none"}

        with (
            TemporaryDirectory() as root,
            patch.dict("os.environ", {"GOOGLE_API_KEY": "test-key"}),
            patch.object(cozmo, "EVIDENCE", Path(root)),
            patch.object(cozmo, "CAPTURE_SECONDS", 0.5),
            patch.object(cozmo.genai, "Client", return_value=SimpleNamespace(aio=fake_client())),
            patch("capture_analysis.detect_books", empty_detection),
        ):
            await asyncio.wait_for(cozmo.live_sweep(socket), 4)
            self.assertEqual([message["type"] for message in socket.sent],
                             ["ready", "frame_saved", "capture_ended", "book_detection", "finished"])
            self.assertFalse(socket.sent[-1]["completed"])
            sweep_id = UUID(socket.sent[0]["sweep_id"])
            manifest = json.loads((cozmo.saved_sweep(sweep_id) / "manifest.json").read_text())
            self.assertFalse(manifest["completed"])
            self.assertTrue(any(event["type"] == "walkthrough_time_limit" for event in manifest["events"]))
            self.assertEqual(socket.sent[-1]["count"], 1)
            packet = cozmo.claim_packet(sweep_id)
            self.assertEqual(packet["review_queue"][0]["ref_id"], "walkthrough")
