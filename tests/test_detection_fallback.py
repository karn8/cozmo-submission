import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from google.genai import errors

from books import BOOK_MODEL, FALLBACK_BOOK_MODEL
from capture_analysis import BookAnalysis


class DetectionFallbackTest(unittest.IsolatedAsyncioTestCase):
    async def test_a_rate_limited_sweep_keeps_using_the_fallback(self):
        sweep = Mock()
        guide = Mock()
        guide.game_context.return_value = False
        worker = BookAnalysis(sweep, guide)
        frame = SimpleNamespace(jpeg=b"image", ref="frames/0001.jpg")
        quota = errors.ClientError(429, {"error": {"message": "Quota exceeded"}})
        result = {"books": [], "items": [{"name": "Table lamp"}]}
        detector = AsyncMock(side_effect=[quota, result, result])
        with patch("capture_analysis.detect_books", detector):
            self.assertEqual(await worker.detect_frame(None, frame), result)
            self.assertEqual(await worker.detect_frame(None, frame), result)
        self.assertEqual([call.kwargs["model"] for call in detector.await_args_list],
                         [BOOK_MODEL, FALLBACK_BOOK_MODEL, FALLBACK_BOOK_MODEL])
