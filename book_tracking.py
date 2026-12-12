"""Score camera frames and match physical objects across overlapping views."""

from collections import deque
from dataclasses import dataclass
import re
from statistics import median
from uuid import uuid4

import cv2
import numpy as np

from inventory import is_game_media
from shelf_map import ShelfMap

Box = tuple[float, float, float, float]
GAME_PLATFORM = re.compile(r"(?:play\s*station|ps|xbox|nintendo)\s*(?:[1-5]|one|360|switch)?", re.I)


@dataclass
class CameraFrame:
    ref: str
    jpeg: bytes
    elapsed_ms: int
    gray: np.ndarray
    sharpness: float
    motion: float | None = None

    @classmethod
    def decode(cls, ref: str, jpeg: bytes, elapsed_ms: int):
        gray = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
        if gray is None or min(gray.shape) < 16:
            raise ValueError("Could not decode the camera frame.")
        height, width = gray.shape
        ratio = min(1, 640 / max(height, width))
        gray = cv2.resize(gray, (round(width * ratio), round(height * ratio)), interpolation=cv2.INTER_AREA)
        laplacian = cv2.Laplacian(gray, cv2.CV_32F)
        # Score the sharpest parts of a frame so blank walls don't dominate.
        tiles = [part for row in np.array_split(laplacian, 3) for part in np.array_split(row, 3, axis=1)]
        sharpness = median(sorted(float(tile.var()) for tile in tiles)[-3:])
        return cls(ref, jpeg, elapsed_ms, gray, sharpness)

    def pixels(self, box) -> Box:
        height, width = self.gray.shape
        top, left, bottom, right = box
        return top * height / 1000, left * width / 1000, bottom * height / 1000, right * width / 1000

    def spine_sharpness(self, box) -> float:
        top, left, bottom, right = map(round, self.pixels(box))
        crop = self.gray[top:bottom, left:right]
        if min(crop.shape) < 4:
            return 0
        return float(cv2.Laplacian(crop, cv2.CV_32F).var())


def spine_size(box) -> float:
    top, left, bottom, right = box
    return max(bottom - top, right - left)


def has_visible_edges(book: dict, minimum=155) -> bool:
    top, left, bottom, right = book["box_2d"]
    height, width = bottom - top, right - left
    span = max(height, width)
    if span < minimum:
        return False
    short_start, short_end = (top, bottom) if width >= height else (left, right)
    if short_start > 5 and short_end < 995:
        return True
    # A tightly filled view can cut a spine's outer edge while still showing
    # its length and title. Short slivers stay in the observation list.
    return bool(book["title"]) and span >= 750


def intersection(a: Box, b: Box) -> Box:
    return max(a[0], b[0]), max(a[1], b[1]), min(a[2], b[2]), min(a[3], b[3])


def area(box: Box) -> float:
    return max(0, box[2] - box[0]) * max(0, box[3] - box[1])


def overlap(a: Box, b: Box) -> float:
    shared = area(intersection(a, b))
    return shared / (area(a) + area(b) - shared) if shared else 0


def neighbors(a: Box, b: Box) -> bool:
    a_height, a_width = a[2] - a[0], a[3] - a[1]
    b_height, b_width = b[2] - b[0], b[3] - b[1]
    common_x = min(a[3], b[3]) - max(a[1], b[1])
    common_y = min(a[2], b[2]) - max(a[0], b[0])
    if a_width >= a_height and b_width >= b_height:
        return common_x >= .45 * min(a_width, b_width) and common_y >= -18
    if a_height > a_width and b_height > b_width:
        return common_y >= .45 * min(a_height, b_height) and common_x >= -24
    return False


def book_groups(boxes: dict[int, Box]) -> list[tuple[int, list[int]]]:
    """Group nearby parallel spines and put them in camera order."""
    remaining = set(boxes)
    groups = []
    while remaining:
        first = min(remaining)
        remaining.remove(first)
        group = [first]
        for index in group:
            adjacent = sorted(other for other in remaining if neighbors(boxes[index], boxes[other]))
            group.extend(adjacent)
            remaining.difference_update(adjacent)
        height = median(boxes[i][2] - boxes[i][0] for i in group)
        width = median(boxes[i][3] - boxes[i][1] for i in group)
        axis = 1 if height >= width else 0
        groups.append((axis, sorted(group, key=lambda i: boxes[i][axis] + boxes[i][axis + 2])))
    return groups


@dataclass
class TrackedBox:
    category: str
    box: Box
    label: str
    model: str = ""


@dataclass
class View:
    points: tuple
    descriptors: np.ndarray | None
    preview: np.ndarray
    boxes: dict[str, TrackedBox]
    shelves: dict[int, Box]


def tracking_category(row: dict) -> str:
    if is_game_media(row):
        return "game"
    return row.get("category", "book")


def object_match(previous: TrackedBox, current: TrackedBox, projected: Box, bounds: Box) -> float:
    # Boxes can project outside the image when the camera moves closer.
    visible = intersection(projected, bounds)
    score = overlap(visible, current.box)
    if not score:
        return 0
    if {previous.category, current.category} == {"artwork", "game"} and score >= .60:
        return score
    same_category = previous.category == current.category
    same_label = previous.label == current.label and bool(current.label)
    same_model = previous.model == current.model and bool(current.model)
    if same_category and score >= .36:
        return score + (.18 if same_model else 0)
    if same_label and score >= .55:
        return score
    if not same_label or visible == projected:
        return 0
    # Some views show only part of a named object and classify it differently.
    old_model, new_model = set(previous.model.split()), set(current.model.split())
    if not (old_model <= new_model or new_model <= old_model):
        return 0
    containment = area(intersection(visible, current.box)) / min(area(visible), area(current.box))
    return max(score, .42) if score >= .22 and containment >= .78 else 0


def evidence_rank(row: dict, frame: CameraFrame) -> tuple:
    sharpness = frame.spine_sharpness(row["box_2d"])
    if "category" in row:
        complete = all(5 < edge < 995 for edge in row["box_2d"])
        game = is_game_media(row)
        title = game and bool(row["brand_model"]) and not GAME_PLATFORM.fullmatch(row["brand_model"])
        return game, title, complete, bool(row["brand_model"]), bool(row["material"]), sharpness
    return (
        bool(row.get("appraisal_evidence")), bool(row["title"]), bool(row["author"]),
        bool(row.get("edition")), bool(row["publisher"]), sharpness,
    )


def inventory_draft(row: dict, frame_ref: str, index: int) -> dict:
    marking = row.get("appraisal_evidence", "")
    return {
        "id": row["track_id"],
        "category": row.get("category", "book"),
        "name": row.get("name", row.get("title", "")),
        "author": row.get("author", ""),
        "publisher": row.get("publisher", ""),
        "edition": row.get("edition", ""),
        "brand_model": row.get("brand_model", ""),
        "material": row.get("material", ""),
        "notes": f"Needs appraisal. {marking}" if marking else "",
        "frame_ref": frame_ref,
        "detection_index": None if "category" in row else index,
        "box_2d": row["box_2d"],
        "provisional": True,
    }


class BookTracker:
    def __init__(self):
        self.features = cv2.SIFT_create(nfeatures=700)
        self.matcher = cv2.BFMatcher()
        self.anchors: deque[View] = deque(maxlen=10)
        self.overviews: deque[View] = deque(maxlen=8)
        self.object_anchors: deque[View] = deque(maxlen=16)
        self.shelf_map = ShelfMap()
        self.best: dict[str, tuple] = {}

    def alignment(self, previous: View, current: View):
        if cv2.absdiff(previous.preview, current.preview).mean() < 1.5:
            return np.eye(3)
        if previous.descriptors is None or current.descriptors is None or len(current.points) < 2:
            return None
        pairs = self.matcher.knnMatch(previous.descriptors, current.descriptors, k=2)
        good = [pair[0] for pair in pairs if len(pair) == 2 and pair[0].distance < .73 * pair[1].distance]
        if len(good) < 12:
            return None
        before = np.float32([previous.points[match.queryIdx].pt for match in good])
        after = np.float32([current.points[match.trainIdx].pt for match in good])
        matrix, inliers = cv2.findHomography(before, after, cv2.RANSAC, 3)
        if matrix is None or inliers is None or int(inliers.sum()) < max(12, len(good) * .5):
            return None
        return matrix

    @staticmethod
    def project(box: Box, matrix) -> Box | None:
        top, left, bottom, right = box
        corners = np.float32([[[left, top], [right, top], [right, bottom], [left, bottom]]])
        points = cv2.perspectiveTransform(corners, matrix)[0]
        if not np.isfinite(points).all() or not cv2.isContourConvex(points):
            return None
        x, y = points.min(axis=0)
        right, bottom = points.max(axis=0)
        if right - x < 3 or bottom - y < 3:
            return None
        return y, x, bottom, right

    def update(self, frame: CameraFrame, result: dict) -> list[dict]:
        books = result["books"]
        items = result.get("items", [])
        rows = books + items
        overview = result.get("shelf_view") == "overview"
        # Distant overviews are useful for counting even when print is tiny.
        minimum = 75 if overview else 155
        book_boxes = {}
        for index in sorted(range(len(books)), key=lambda i: bool(books[i]["title"]), reverse=True):
            book = books[index]
            box = frame.pixels(book["box_2d"])
            if has_visible_edges(book, minimum) and all(overlap(box, other) < .65 for other in book_boxes.values()):
                book_boxes[index] = box
        # Each physical compartment can contain several stacks in different directions.
        region_boxes = [frame.pixels(region["box_2d"]) for region in result.get("shelf_regions", [])]
        region_books: dict[int, dict[int, Box]] = {}
        for index, box in book_boxes.items():
            y, x = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            inside = next((i for i, (t, l, b, r) in enumerate(region_boxes) if t <= y <= b and l <= x <= r), -1)
            region_books.setdefault(inside, {})[index] = box
        regions = []
        close_indices = set()
        for key, spines in sorted(region_books.items(), key=lambda pair: min(box[0] for box in pair[1].values())):
            groups = book_groups(spines)
            # Keep the stack order stable within an overview. For a side-by-side
            # layout this starts on the left, with space for an upright group between piles.
            groups.sort(key=lambda group: min(spines[i][1] for i in group[1]))
            full = result["shelf_regions"][key]["full_view"] if key >= 0 else overview and "shelf_regions" not in result
            if full:
                full = all(10 < books[i]["box_2d"][axis] and books[i]["box_2d"][axis + 2] < 990
                           for axis, indices in groups for i in indices)
            regions.append((key, full, groups))
            if result.get("capture_issue", "none") == "none":
                for _, indices in groups:
                    if any(frame.spine_sharpness(books[i]["box_2d"]) >= 100 or books[i]["title"] for i in indices):
                        close_indices.update(i for i in indices if spine_size(books[i]["box_2d"]) >= 225)
        def normalized(value):
            return " ".join(re.findall(r"\w+", value.casefold()))

        titles = [normalized(row.get("title", "")) for row in rows]
        boxes = {i: TrackedBox("book", box, titles[i]) for i, box in book_boxes.items()}
        object_boxes = []
        for index in sorted(range(len(items)), key=lambda i: evidence_rank(items[i], frame), reverse=True):
            item = items[index]
            label, model = normalized(item["name"]), normalized(item["brand_model"])
            box = frame.pixels(item["box_2d"])
            if any(overlap(box, other.box) >= .65 and (label == other.label or (model and model == other.model))
                   for other in object_boxes):
                continue
            observation = TrackedBox(tracking_category(item), box, label, model)
            boxes[index + len(books)] = observation
            object_boxes.append(observation)
        if not boxes:
            self.shelf_map.views = []
            return []

        points, descriptors = self.features.detectAndCompute(frame.gray, None)
        preview = cv2.resize(frame.gray, (64, 36), interpolation=cv2.INTER_AREA)
        current = View(points, descriptors, preview, {}, {})
        candidates: dict[tuple[int, str], float] = {}
        shelf_matches: dict[int, tuple[float, int]] = {}
        anchors = {id(anchor): anchor for anchor in reversed(self.anchors)}
        for anchor in self.overviews:
            anchors.setdefault(id(anchor), anchor)
        if object_boxes:
            for anchor in self.object_anchors:
                anchors.setdefault(id(anchor), anchor)
        height, width = frame.gray.shape
        bounds = (0, 0, height, width)
        for anchor in anchors.values():
            matrix = self.alignment(anchor, current)
            if matrix is None:
                continue
            for number, shelf_box in anchor.shelves.items():
                projected = self.project(shelf_box, matrix)
                if projected is None:
                    continue
                for region, box in enumerate(region_boxes):
                    score = overlap(projected, box)
                    if score >= .45 and score > shelf_matches.get(region, (0, 0))[0]:
                        shelf_matches[region] = (score, number)
            for key, previous in anchor.boxes.items():
                projected = self.project(previous.box, matrix)
                if projected is None:
                    continue
                for index, observed in boxes.items():
                    if previous.category == observed.category == "book":
                        score = overlap(projected, observed.box)
                        if score < .36:
                            continue
                        if previous.label and previous.label == observed.label:
                            score += .22
                    elif "book" not in (previous.category, observed.category):
                        score = object_match(previous, observed, projected, bounds)
                        if not score:
                            continue
                    else:
                        continue
                    candidates[index, key] = max(score, candidates.get((index, key), 0))

        assigned: dict[int, str] = {}
        used = set()
        for (index, key), score in sorted(candidates.items(), key=lambda pair: pair[1], reverse=True):
            if index not in assigned and key not in used:
                alternatives = [value for (other_index, other_key), value in candidates.items()
                                if other_index == index and other_key != key and other_key not in used]
                if alternatives and score - max(alternatives) < .10:
                    continue
                assigned[index] = key
                used.add(key)

        self.shelf_map.observe(regions, assigned, books, titles, frame.ref,
                               [spine_size(book["box_2d"]) for book in books], close_indices,
                               {i: number for i, (_, number) in shelf_matches.items()}, elapsed_ms=frame.elapsed_ms)
        current.shelves = {number: region_boxes[region] for region, number in self.shelf_map.region_ids.items() if region >= 0}
        updates = []
        new_objects = False
        for index, observed in boxes.items():
            key = assigned.get(index)
            if key is None:
                # Unplaced books remain evidence until an overlapping view
                # can match them to a slot.
                if index < len(books):
                    continue
                if any(other_index == index for other_index, _ in candidates):
                    continue
                key = uuid4().hex
                new_objects = True
            row = rows[index]
            row["track_id"] = key
            current.boxes[key] = observed
            rank = evidence_rank(row, frame)
            if key not in self.best or rank > self.best[key]:
                self.best[key] = rank
                updates.append(inventory_draft(row, frame.ref, index))
        if current.boxes:
            self.anchors.append(current)
        if self.shelf_map.pin_frame:
            self.overviews.append(current)
        if new_objects:
            self.object_anchors.append(current)
        return updates
