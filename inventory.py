"""Keep reviewed inventory items and their evidence together."""

import json
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator


RoomCategory = Literal[
    "shelving", "furniture", "electronics", "appliance",
    "lighting", "artwork", "decor", "other",
]

GAME_MEDIA = re.compile(r"\b(?:play\s*station|ps[1-5]|xbox|nintendo)\b.*\b(?:games?|cases?|discs?)\b|"
                        r"\b(?:video games?|game discs?|game cases?)\b", re.I)


def is_game_media(item: dict) -> bool:
    return bool(GAME_MEDIA.search(item.get("name", "")))


def mentions_game_media(text: str) -> bool:
    return bool(GAME_MEDIA.search(text)) or bool(
        re.search(r"\b(?:original game|it's (?:a|the) game)\b", text.replace("’", "'"), re.I)
    )


class ItemDetails(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    category: Literal["book"] | RoomCategory
    name: str = Field(default="", max_length=300)
    author: str = Field(default="", max_length=200)
    publisher: str = Field(default="", max_length=200)
    edition: str = Field(default="", max_length=200)
    brand_model: str = Field(default="", max_length=200)
    material: str = Field(default="", max_length=100)
    notes: str = Field(default="", max_length=1000)
    frame_ref: str = Field(pattern=r"^frames/[0-9]{4}\.jpg$")
    detection_index: int | None = Field(default=None, ge=0)

    @model_validator(mode="after")
    def require_item_name(self):
        if self.category != "book" and not self.name:
            raise ValueError("Enter a name for the item.")
        return self


@contextmanager
def inventory_db(directory: Path):
    db = sqlite3.connect(directory / "inventory.sqlite3")
    try:
        with db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS items (
                    id TEXT PRIMARY KEY,
                    frame_ref TEXT NOT NULL,
                    detection_index INTEGER,
                    data TEXT NOT NULL,
                    UNIQUE (frame_ref, detection_index)
                )"""
            )
            db.execute("CREATE TABLE IF NOT EXISTS dismissed (id TEXT PRIMARY KEY)")
            yield db
    finally:
        db.close()


def list_items(directory: Path) -> list[dict]:
    if not (directory / "inventory.sqlite3").is_file():
        return []
    with inventory_db(directory) as db:
        return [
            json.loads(data)
            for (data,) in db.execute("SELECT data FROM items ORDER BY rowid")
        ]


def save_candidates(directory: Path, candidates: list[dict]) -> bool:
    if not candidates:
        return False
    changed = False
    with inventory_db(directory) as db:
        db.execute("BEGIN IMMEDIATE")
        for item in candidates:
            item_id = item["id"]
            if db.execute("SELECT 1 FROM dismissed WHERE id = ?", (item_id,)).fetchone():
                continue
            if db.execute(
                "SELECT 1 FROM items WHERE frame_ref = ? AND detection_index = ? AND id != ?",
                (item["frame_ref"], item["detection_index"], item_id),
            ).fetchone():
                continue
            saved = db.execute(
                """INSERT INTO items (id, frame_ref, detection_index, data) VALUES (?, ?, ?, ?)
                   ON CONFLICT (id) DO UPDATE SET
                       frame_ref = excluded.frame_ref,
                       detection_index = excluded.detection_index,
                       data = excluded.data
                   WHERE json_extract(items.data, '$.provisional') = 1""",
                (item_id, item["frame_ref"], item["detection_index"], json.dumps(item)),
            )
            changed = changed or bool(saved.rowcount)
    return changed


def save_item(directory: Path, details: ItemDetails, item_id: str | None = None) -> dict:
    if not (directory / details.frame_ref).is_file():
        raise ValueError("Choose a saved evidence frame.")
    item = details.model_dump()
    item["id"] = item_id or uuid4().hex
    item["box_2d"] = None
    if details.category != "book" and details.detection_index is not None:
        raise ValueError("Choose a frame without a spine box for a non-book item.")
    if details.detection_index is not None or (item_id and details.category != "book"):
        detections = directory / "book_detections.json"
        frames = json.loads(detections.read_text(encoding="utf-8")) if detections.is_file() else []
        frame = next((row for row in frames if row["frame_ref"] == details.frame_ref), {})
        if details.detection_index is not None:
            if details.detection_index >= len(frame.get("books", [])):
                raise ValueError("This spine observation is no longer available.")
            item["box_2d"] = frame["books"][details.detection_index]["box_2d"]
        else:
            for observed in frame.get("items", []):
                if observed.get("track_id") == item_id:
                    item["box_2d"] = observed["box_2d"]
                    if "material" not in details.model_fields_set:
                        item["material"] = observed["material"]
                    break

    fields = (details.frame_ref, details.detection_index, json.dumps(item), item["id"])
    with inventory_db(directory) as db:
        db.execute("BEGIN IMMEDIATE")
        if item_id is None:
            db.execute("INSERT INTO items (frame_ref, detection_index, data, id) VALUES (?, ?, ?, ?)", fields)
        else:
            # Attaching an observation to a reviewed book also removes its automatic draft.
            occupied = db.execute(
                "SELECT id, data FROM items WHERE frame_ref = ? AND detection_index = ? AND id != ?",
                (details.frame_ref, details.detection_index, item_id),
            ).fetchone()
            if occupied and json.loads(occupied[1]).get("provisional"):
                dismiss(db, occupied[0])
            updated = db.execute(
                "UPDATE items SET frame_ref = ?, detection_index = ?, data = ? WHERE id = ?", fields
            )
            if not updated.rowcount:
                raise KeyError(item_id)
    return item


def dismiss(db, item_id: str) -> None:
    if not db.execute("DELETE FROM items WHERE id = ?", (item_id,)).rowcount:
        raise KeyError(item_id)
    db.execute("INSERT OR IGNORE INTO dismissed (id) VALUES (?)", (item_id,))


def delete_item(directory: Path, item_id: str) -> None:
    with inventory_db(directory) as db:
        dismiss(db, item_id)
