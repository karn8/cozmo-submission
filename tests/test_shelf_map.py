import unittest

import cv2
import numpy as np

from book_tracking import BookTracker, CameraFrame
from shelf_map import ShelfMap


class ShelfWalkthroughTest(unittest.TestCase):
    def setUp(self):
        self.tracker = BookTracker()
        self.spoken = set()
        self.frame_number = 0
        rng = np.random.default_rng(12)
        self.photo = np.full((460, 640), 130, dtype=np.uint8)
        for i in range(32):
            x = 32 + i * 18
            self.photo[170:270, x:x + 16] = rng.integers(40, 220)
            for _ in range(10):
                y = rng.integers(175, 259)
                cv2.rectangle(self.photo, (x + 2, y), (x + rng.integers(6, 14), y + 3),
                              int(rng.integers(25, 230)), -1)

    def observe(self, start=0, end=32, overview=False, unread=(), blurred=False):
        top, left, bottom, right = (0, 0, 460, 640) if overview else (158, 29 + start * 18, 285, 32 + end * 18)
        image = self.photo[top:bottom, left:right]
        if blurred:
            image = cv2.GaussianBlur(image, (15, 15), 0)
        if not overview:
            image = cv2.resize(image, (0, 0), fx=2.5, fy=2.5)
        self.frame_number += 1
        ref = f"frames/{self.frame_number:03d}.jpg"
        books = []
        for i in range(start, end):
            x = 32 + i * 18
            box = [round((170 - top) / (bottom - top) * 1000), round((x - left) / (right - left) * 1000),
                   round((270 - top) / (bottom - top) * 1000), round((x + 16 - left) / (right - left) * 1000)]
            title = "" if overview or blurred or i in unread else f"Book {min(i, 30)}"
            books.append({"title": title, "author": "", "publisher": "", "box_2d": box})
        result = {"books": books, "shelf_view": "overview" if overview else "closeup",
                  "capture_issue": "too_far" if overview else "blur" if blurred else "none"}
        _, jpeg = cv2.imencode(".jpg", image)
        self.tracker.update(CameraFrame.decode(ref, jpeg.tobytes(), self.frame_number * 2000), result)
        return books

    def hear(self):
        instruction = self.tracker.shelf_map.next_instruction(self.spoken, True)
        if instruction:
            self.spoken.add(instruction.step)
            self.tracker.shelf_map.request_retry(instruction.retry_ids, self.frame_number * 2000)
            return instruction.text
        return ""

    def test_32_slots_fill_through_overlapping_closeups(self):
        wide = self.observe(overview=True)
        self.assertIn("32 books", self.hear())
        self.assertEqual(self.hear(), "")
        expected_ids = [book["track_id"] for book in wide]
        for start in range(0, 28, 4):
            books = self.observe(start, start + 6)
            self.assertEqual([book["track_id"] for book in books], expected_ids[start:start + 6])
            self.assertIn("right", self.hear())
            self.assertEqual(self.hear(), "")
        self.observe(26, 32)
        self.assertIn("Shelf 1 is covered", self.hear())
        self.observe(26, 32, blurred=True)
        self.assertEqual(self.hear(), "")
        rows = self.tracker.shelf_map.snapshot()
        self.assertEqual(len(rows), 1)
        slots = rows[0]["positions"]
        self.assertEqual([slot["item_id"] for slot in slots], expected_ids)
        self.assertTrue(all(slot["status"] == "identified" for slot in slots))
        self.assertEqual(slots[-1]["title"], slots[-2]["title"])

    def test_checks_unreadable_spines_without_pestering(self):
        self.observe(overview=True)
        self.hear()
        self.observe(26, 32, unread=(28,))
        self.observe(26, 32, unread=(28,))
        slots = self.tracker.shelf_map.snapshot()[0]["positions"]
        self.assertEqual(slots[28]["status"], "needs_closeup")
        self.assertIn("show that spot again", self.hear())
        self.assertEqual(self.hear(), "")
        self.observe(26, 32, unread=(28,), blurred=True)
        self.assertEqual(self.tracker.shelf_map.snapshot()[0]["positions"][28]["status"], "needs_closeup")
        self.observe(26, 32, unread=(28,))
        self.assertIn("left", self.hear())
        self.assertEqual(self.tracker.shelf_map.snapshot()[0]["positions"][28]["status"], "needs_review")

    def test_targeted_retry_can_fill_an_unreadable_position(self):
        self.observe(overview=True)
        self.hear()
        first = self.observe(0, 6, unread=(0,))
        self.assertIn("book on the left", self.hear())
        self.observe(0, 6)
        slot = self.tracker.shelf_map.snapshot()[0]["positions"][0]
        self.assertEqual((slot["item_id"], slot["title"], slot["status"]),
                         (first[0]["track_id"], "Book 0", "identified"))
        self.assertIn("right", self.hear())

    def test_partial_view_does_not_claim_the_row_is_complete(self):
        self.observe(0, 6)
        self.assertIn("all of shelf 1", self.hear())
        self.assertFalse(self.tracker.shelf_map.snapshot()[0]["full_row_visible"])
        self.observe(overview=True)
        rows = self.tracker.shelf_map.snapshot()
        self.assertTrue(rows[0]["full_row_visible"])
        self.assertEqual(len(rows[0]["positions"]), 32)


class ShelfCompartmentTest(unittest.TestCase):
    def test_distant_untitled_spines_wait_for_a_clearer_shelf(self):
        shelf_map = ShelfMap()
        regions = [(0, True, [(1, [0, 1, 2])])]
        unreadable = [{"title": ""} for _ in range(3)]
        assigned = {}
        shelf_map.observe(regions, assigned, unreadable, [""] * 3, "distant", [105] * 3, set(), {})
        self.assertEqual(assigned, {})
        self.assertEqual(shelf_map.snapshot(), [])
        self.assertIsNone(shelf_map.next_instruction(set(), True))

        titles = ["First book", "", "Third book"]
        books = [{"title": title} for title in titles]
        shelf_map.observe(regions, assigned, books, titles, "clear", [240] * 3, set(), {})
        self.assertEqual(len(shelf_map.snapshot()[0]["positions"]), 3)
        self.assertIn("shelf 1", shelf_map.next_instruction(set(), True).text)

    def test_guidance_follows_a_clear_new_shelf_after_one_reminder(self):
        shelf_map = ShelfMap()
        first = [(0, True, [(1, [0, 1])])]
        second = [(1, True, [(1, [2, 3])])]
        titles = ["First", "Second", "Third", "Fourth"]
        books = [{"title": title} for title in titles]
        assigned = {}
        shelf_map.observe(first + second, assigned, books, titles, "wide", [250] * 4, set(), {})
        first_hint = shelf_map.next_instruction(set(), True)
        shelf_map.observe(second, assigned.copy(), books, titles, "second shelf", [250] * 4, set(), {})
        spoken = {first_hint.step}
        reminder = shelf_map.next_instruction(spoken, True)
        self.assertEqual(reminder.step, (1, "return_to_shelf"))
        spoken.add(reminder.step)
        self.assertIn("shelf 2", shelf_map.next_instruction(spoken, True).text)
        self.assertTrue(all(slot["status"] == "needs_closeup" for slot in shelf_map.snapshot()[0]["positions"]))

    def test_finish_all_stacks_before_advancing_to_next_shelf(self):
        shelf_map = ShelfMap()
        regions = [(0, True, [(0, [0, 1]), (1, [2, 3])]), (1, True, [(1, [4, 5])])]
        titles = [f"Book {index}" for index in range(6)]
        books = [{"title": title} for title in titles]
        ids = {}
        shelf_map.observe(regions, ids, books, titles, "wide", [250] * 6, set(), {})
        self.assertEqual([len(row["positions"]) for row in shelf_map.snapshot()], [4, 2])
        spoken = set()

        def hear():
            instruction = shelf_map.next_instruction(spoken, True)
            spoken.add(instruction.step)
            return instruction.text

        self.assertIn("shelf 1", hear())
        shelf_map.observe(regions[1:], ids.copy(), books, titles, "second shelf", [250] * 6, set(), {})
        self.assertIn("finish shelf 1 first", hear())
        shelf_map.observe([(0, False, regions[0][2][:1])], ids.copy(), books, titles, "first stack",
                          [500] * 6, {0, 1}, {})
        self.assertIn("Stay on shelf 1", hear())
        shelf_map.observe([(0, False, regions[0][2][1:])], ids.copy(), books, titles, "second stack",
                          [500] * 6, {2, 3}, {})
        self.assertIn("Shelf 1 is covered", hear())
        self.assertIsNone(shelf_map.next_instruction(spoken, True))
        shelf_map.observe(regions[1:], ids.copy(), books, titles, "second shelf again", [250] * 6, set(), {})
        self.assertIn("shelf 2", hear())


if __name__ == "__main__":
    unittest.main()
