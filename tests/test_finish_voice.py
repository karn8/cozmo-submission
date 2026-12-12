import unittest

from capture_analysis import asks_to_finish


class FinishVoiceTest(unittest.TestCase):
    def test_walkthrough_finish_phrases(self):
        for phrase in ("Okay. It’s done.", "I'm all done, thanks.", "Please finish the walkthrough.",
                       "Okay, that's all.", "End this recording now."):
            with self.subTest(phrase=phrase):
                self.assertTrue(asks_to_finish(phrase))

    def test_questions_and_single_shelf_comments_keep_recording(self):
        for phrase in ("Is it done?", "I'm done with this shelf", "That shelf is done", "It isn't done",
                       "I thought we were done", "I'm almost done"):
            with self.subTest(phrase=phrase):
                self.assertFalse(asks_to_finish(phrase))
