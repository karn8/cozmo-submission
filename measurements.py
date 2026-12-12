"""Measure front-facing surfaces using a known distance in each saved frame."""

import json
import math
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

import cv2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field

from sweep import MAX_FRAMES

FrameRef = Annotated[str, Field(pattern=r"^frames/[0-9]{4}\.jpg$")]
Fraction = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Point = tuple[Fraction, Fraction]
RoomSpan = Literal["length", "width", "height", "cut_length", "cut_width"]


class Segment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: Point
    end: Point

    def pixels(self, width: int, height: int) -> tuple[float, float]:
        return abs(self.end[0] - self.start[0]) * width, abs(self.end[1] - self.start[1]) * height


class Scale(Segment):
    distance_cm: float = Field(gt=0, le=100_000, allow_inf_nan=False)
    apply_to_inventory: bool = True


class Mark(Segment):
    frame_ref: FrameRef


class Measurements(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scales: dict[FrameRef, Scale] = Field(default_factory=dict, max_length=MAX_FRAMES)
    spans: dict[RoomSpan, Mark] = Field(default_factory=dict)
    shelves: list[Mark] = Field(default_factory=list, max_length=MAX_FRAMES)


def load_measurements(directory: Path) -> Measurements:
    path = directory / "measurements.json"
    if not path.is_file():
        return Measurements()
    return Measurements.model_validate_json(path.read_text(encoding="utf-8"))


def save_measurements(directory: Path, details: Measurements) -> Measurements:
    scales = calibrate(directory, details)
    measure_room(details, scales)
    path = directory / "measurements.json"
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(details.model_dump_json(indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return details


def calibrate(directory: Path, details: Measurements) -> dict:
    scales = {}
    for ref, scale in details.scales.items():
        path = directory / ref
        if not path.is_file():
            raise ValueError("Choose a saved evidence frame.")
        image = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
        if image is None:
            raise ValueError("Could not read the evidence frame.")
        height, width = image.shape
        span = math.hypot(*scale.pixels(width, height))
        if span < 20:
            raise ValueError("Mark a longer reference of at least 20 pixels.")
        scales[ref] = {
            "frame_ref": ref, **scale.model_dump(), "size_px": [width, height],
            "cm_per_pixel": scale.distance_cm / span,
        }
    return scales


def measure_room(details: Measurements, scales: dict) -> dict:
    def sides(mark: Mark) -> tuple[float, float]:
        scale = scales.get(mark.frame_ref)
        if not scale:
            raise ValueError("Save a reference distance for this frame first.")
        horizontal, vertical = mark.pixels(*scale["size_px"])
        metres_per_pixel = scale["cm_per_pixel"] / 100
        return horizontal * metres_per_pixel, vertical * metres_per_pixel

    lengths = {}
    for name, mark in details.spans.items():
        length = round(math.hypot(*sides(mark)), 3)
        if length <= 0:
            raise ValueError("Choose two distinct endpoints for the room span.")
        lengths[name] = length

    length = lengths.get("length")
    width = lengths.get("width")
    height = lengths.get("height")
    cut_length = lengths.get("cut_length")
    cut_width = lengths.get("cut_width")
    if (cut_length and length and cut_length >= length) or (cut_width and width and cut_width >= width):
        raise ValueError("The corner cut-out must fit inside the room.")

    has_cut = bool(cut_length or cut_width)
    floor = walls = None
    if length and width and (not has_cut or (cut_length and cut_width)):
        floor = length * width - (cut_length or 0) * (cut_width or 0)
        if height:
            walls = 2 * (length + width) * height

    shelves = []
    for mark in details.shelves:
        across, up = sides(mark)
        if not across or not up:
            raise ValueError("Mark opposite corners of the shelving unit.")
        shelves.append({**mark.model_dump(), "width_m": round(across, 3), "height_m": round(up, 3)})
    coverage = sum(shelf["width_m"] * shelf["height_m"] for shelf in shelves) if shelves else None
    if coverage and walls and coverage > walls:
        raise ValueError("Shelf coverage exceeds the walls. Check the scales and marked units.")

    room = {
        "frame_ref": next((mark.frame_ref for mark in details.spans.values()), None),
        "length_m": length, "width_m": width, "height_m": height,
        "shape": ("L-shaped" if has_cut else "rectangle") if floor else None,
        "scale_method": (
            "Known distance per front-facing frame. Gross walls include openings. "
            "A rectangular corner cut-out reduces floor area and preserves perimeter."
            if details.spans or shelves else ""
        ),
        "confidence": None,
        "spans": {
            name: {**mark.model_dump(), "distance_m": lengths[name]}
            for name, mark in details.spans.items()
        },
        "shelves": shelves,
        "scales": scales,
    }
    for name, area in (("floor", floor), ("wall", walls), ("shelved_wall", coverage)):
        room[f"{name}_area_m2"] = round(area, 2) if area is not None else None
        room[f"{name}_area_ft2"] = round(area / 0.3048**2, 2) if area is not None else None
    return room


def split_spine_overlap(box: list, neighbors: list, size: list) -> list:
    width, height = size

    def upright(bounds):
        top, left, bottom, right = bounds
        return (bottom - top) * height >= (right - left) * width

    vertical = upright(box)
    top, left, bottom, right = (0, 1, 2, 3) if vertical else (1, 0, 3, 2)
    trimmed = list(box)
    for other in neighbors:
        if vertical != upright(other):
            continue
        common = min(box[bottom], other[bottom]) - max(box[top], other[top])
        if common < max(box[bottom] - box[top], other[bottom] - other[top]) / 2:
            continue
        overlap = min(box[right], other[right]) - max(box[left], other[left])
        if overlap > max(box[right] - box[left], other[right] - other[left]) / 2:
            continue
        if other[left] < box[left] < other[right] < box[right]:
            trimmed[left] = max(trimmed[left], (box[left] + other[right]) / 2)
        if box[left] < other[left] < box[right] < other[right]:
            trimmed[right] = min(trimmed[right], (box[right] + other[left]) / 2)
    return trimmed


def measure(directory: Path, items: list[dict]) -> tuple[dict, dict]:
    details = load_measurements(directory)
    scales = calibrate(directory, details)
    boxes = {}
    detections = directory / "book_detections.json"
    if scales and detections.is_file():
        for frame in json.loads(detections.read_text(encoding="utf-8")):
            boxes[frame["frame_ref"]] = [book["box_2d"] for book in frame["books"]]
    dimensions = {}
    for item in items:
        scale = scales.get(item["frame_ref"])
        box = item.get("box_2d")
        if not scale or not scale["apply_to_inventory"] or not box or min(box) <= 0 or max(box) >= 1000:
            continue
        measured = box
        if item["category"] == "book":
            measured = split_spine_overlap(box, boxes.get(item["frame_ref"], []), scale["size_px"])
        top, left, bottom, right = measured
        if not (0 < top < bottom < 1000 and 0 < left < right < 1000):
            continue
        width, height = scale["size_px"]
        across = (right - left) * width * scale["cm_per_pixel"] / 1000
        up = (bottom - top) * height * scale["cm_per_pixel"] / 1000
        if item["category"] == "book":
            dimensions[item["id"]] = {
                "spine_height_cm": round(max(across, up), 2),
                "spine_thickness_cm": round(min(across, up), 2),
                "scale": {**scale, "box_2d": box, "measured_box_2d": measured},
            }
        else:
            dimensions[item["id"]] = {
                "dimensions_cm": {"w": round(across, 2), "h": round(up, 2), "d": None},
                "scale": {**scale, "box_2d": box},
            }
    return measure_room(details, scales), dimensions
