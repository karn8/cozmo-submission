import unittest
from unittest.mock import patch

import cv2
import numpy as np

from book_tracking import BookTracker, CameraFrame


class ObjectTrackingTest(unittest.TestCase):
    def setUp(self):
        self.tracker = BookTracker()
        rng = np.random.default_rng(9)
        photo = rng.integers(0, 255, size=(480, 640), dtype=np.uint8)
        _, image = cv2.imencode(".jpg", photo)
        self.jpeg = image.tobytes()

    def observe(self, frame_number, items):
        frame = CameraFrame.decode(f"frames/{frame_number:04d}.jpg", self.jpeg, frame_number * 3000)
        return self.tracker.update(frame, {"books": [], "items": items})

    @staticmethod
    def item(box, name="computer mouse", model="", category="electronics"):
        return {"box_2d": box, "name": name, "brand_model": model, "category": category, "material": ""}

    def test_closer_crop_does_not_add_another_keyboard(self):
        wide = self.item([200, 200, 800, 800], "electronic keyboard", "Casio CTK-7300IN")
        self.assertEqual(len(self.observe(1, [wide])), 1)
        close = self.item([0, 0, 1000, 1000], "keyboard", "CASIO CTK-7300IN")
        zoom = np.array([[2, 0, -320], [0, 2, -240], [0, 0, 1]], dtype=float)
        with patch.object(self.tracker, "alignment", return_value=zoom):
            self.observe(2, [close])
        self.assertEqual(close["track_id"], wide["track_id"])

    def test_single_frame_copies_need_distinct_boxes(self):
        first = self.item([120, 150, 350, 400], model="Logi M220")
        second = self.item([570, 150, 800, 400], model="Logi M220")
        repeated_box = self.item(list(first["box_2d"]), model="Logi M220")
        self.assertEqual(len(self.observe(1, [first, second, repeated_box])), 2)
        self.assertNotEqual(first["track_id"], second["track_id"])
        self.assertNotIn("track_id", repeated_box)

    def test_same_item_can_change_category(self):
        box = [190, 230, 490, 650]
        first = self.item(box, "container", category="decor")
        self.observe(1, [first])
        second = self.item(box, "container", category="other")
        self.observe(2, [second])
        self.assertEqual(first["track_id"], second["track_id"])
