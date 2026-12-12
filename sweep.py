"""Local camera evidence for one continuous sweep."""

import json
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from uuid import uuid4

from inventory import is_game_media

MAX_FRAME_BYTES = 512_000
CAPTURE_SECONDS = 7 * 60
MAX_FRAMES = CAPTURE_SECONDS + 1  # One frame per second, including the first frame.


class Sweep:
    def __init__(self, root: Path, country: str, currency: str, device: str):
        self.id = uuid4().hex
        self.directory = root / self.id
        (self.directory / "frames").mkdir(parents=True)
        self.country = country
        self.currency = currency
        self.device = device
        self.captured_at = datetime.now(timezone.utc).isoformat()
        self.started_at = monotonic()
        self.stopped_at: float | None = None
        self.frames: list[dict] = []
        self.book_detections: list[dict] = []
        self.shelf_map: list[dict] = []
        self.events: list[dict] = []
        self.playback_bytes = 0

    def record_event(self, event: str, frame_ref: str | None = None, **details) -> None:
        row = {"type": event, "elapsed_ms": round((monotonic() - self.started_at) * 1000), **details}
        if frame_ref is not None:
            row["frame_ref"] = frame_ref
        self.events.append(row)

    def stop_capture(self) -> None:
        self.stopped_at = self.stopped_at or monotonic()

    def save_frame(self, jpeg: bytes) -> dict:
        if len(self.frames) >= MAX_FRAMES:
            raise ValueError("Frame limit reached. Finish the walkthrough to save the evidence.")
        if not jpeg.startswith(b"\xff\xd8\xff") or len(jpeg) > MAX_FRAME_BYTES:
            raise ValueError("Expected a JPEG camera frame under 512 KB.")

        frame_ref = f"frames/{len(self.frames) + 1:04d}.jpg"
        frame = {
            "frame_ref": frame_ref,
            "elapsed_ms": round((monotonic() - self.started_at) * 1000),
        }
        (self.directory / frame_ref).write_bytes(jpeg)
        self.frames.append(frame)
        return frame

    def save_manifest(self, completed: bool) -> None:
        # A spoken correction can arrive before its frame finishes detection.
        times = {frame["frame_ref"]: frame["elapsed_ms"] for frame in self.frames}
        for event in self.events:
            if event["type"] != "voice_note" or not self.book_detections:
                continue
            when = times.get(event.get("frame_ref"), event["elapsed_ms"])
            if event["kind"] == "game":
                matches = {
                    item["track_id"]
                    for row in self.book_detections if abs(times[row["frame_ref"]] - when) <= 5_000
                    for item in row.get("items", []) if "track_id" in item and is_game_media(item)
                }
                event["item_ids"] = sorted(matches)
                continue
            if event["item_ids"]:
                continue
            nearest = min(self.book_detections, key=lambda row: abs(times[row["frame_ref"]] - when))
            if abs(times[nearest["frame_ref"]] - when) <= 2000:
                rows = nearest["books"] + nearest.get("items", [])
                event["item_ids"] = [row["track_id"] for row in rows if "track_id" in row]
        manifest = {
            "sweep": {
                "id": self.id,
                "captured_at": self.captured_at,
                "device": self.device,
                "duration_s": round((self.stopped_at or monotonic()) - self.started_at, 2),
                "country": self.country,
                "currency": self.currency,
            },
            "completed": completed,
            "frames": self.frames,
            "events": self.events,
            "shelf_map": self.shelf_map,
        }
        self.save_json("manifest.json", manifest)

    def save_book_detection(self, result: dict) -> None:
        detections = [*self.book_detections, result]
        self.save_json("book_detections.json", detections)
        self.book_detections = detections

    def save_json(self, filename: str, payload: dict | list) -> None:
        path = self.directory / filename
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
