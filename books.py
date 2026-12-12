"""Detect individual book spines and room contents in a saved JPEG."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Annotated, Literal

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from httpx import RequestError
from pydantic import BaseModel, ConfigDict, Field, field_validator

from inventory import RoomCategory, is_game_media

BOOK_MODEL = "gemini-3.5-flash-lite"
FALLBACK_BOOK_MODEL = "gemini-3.1-flash-lite"
PROMPT = """Inventory the visible possessions. Use tight boxes in [top, left, bottom, right] order,
with coordinates from 0 to 1000 relative to the whole image.

Books: Give each visible spine its own box, including thin or unreadable spines, duplicate copies,
tilted books and horizontal stacks. Separate touching spines. Ignore exposed covers and page edges.
Storage boxes and retail packaging belong in items. Record the box once and leave its contents unknown.
Read each spine independently. Enter title only for a legible work title. Put fragments and series-only
text in spine_text with title_status set to partial. Use unreadable and blank text if nothing is legible.
Transcribe author, publisher and edition only when visible. Copy legible signed, first edition, limited
edition or rarity markings into appraisal_evidence. Never complete missing words from memory.

Shelves: Set shelf_view to overview when both ends of a row or stack are in view, closeup when only
part of a row is visible, and unknown when its edges are unclear. In shelf_regions, box each compartment
between boards or dividers, grouping all its piles together. Mark full_view only when the interior and
all piles are visible. Mark partial regions for cropped compartments with visible edges, and omit
empty compartments and unbounded close-ups. Report the main capture_issue or none.

Other contents: Give each visible item one box. Treat an entire shelving unit as one item. Classify art
as artwork and console games as electronics, even when their cases are on a wall. Use searchable names
like table lamp or PlayStation 2 game. Put legible game titles and model names in brand_model. Leave
unknown material, model or title blank. Ignore people, documents, room surfaces, reflections and fragments.
Return empty lists when there are no matching detections."""


class DetectedBox(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    box_2d: list[Annotated[int, Field(ge=0, le=1000)]] = Field(min_length=4, max_length=4)

    @field_validator("box_2d")
    @classmethod
    def ordered_box(cls, box: list[int]) -> list[int]:
        top, left, bottom, right = box
        if top >= bottom or left >= right:
            raise ValueError("A detection box must have positive height and width.")
        return box


class Spine(DetectedBox):
    title: str
    author: str
    publisher: str
    title_status: Literal["work", "partial", "unreadable"]
    spine_text: str
    edition: str = Field(default_factory=str)
    appraisal_evidence: str = Field(default_factory=str)


class RoomItem(DetectedBox):
    category: RoomCategory
    name: str = Field(min_length=1, max_length=300)
    material: str = Field(max_length=100)
    brand_model: str = Field(max_length=200)


class ShelfRegion(DetectedBox):
    full_view: bool


class FrameBooks(BaseModel):
    books: list[Spine]
    items: list[RoomItem] = Field(default_factory=list)
    capture_issue: Literal["none", "too_far", "blur", "glare", "obstructed"]
    shelf_view: Literal["overview", "closeup", "unknown"] = "unknown"
    shelf_regions: list[ShelfRegion] = Field(default_factory=list)


async def detect_books(client, jpeg: bytes, frame_ref: str, game_context: bool = False, *, model=BOOK_MODEL) -> dict:
    if not jpeg.startswith(b"\xff\xd8\xff"):
        raise ValueError("Expected a JPEG image.")
    prompt = PROMPT
    if game_context:
        prompt += (" The claimant just mentioned video games. Check for cases or discs on display."
                   " Report only items you see; use packaging and logos to distinguish them from posters.")
    async with asyncio.timeout(20):
        response = await client.models.generate_content(
            model=model,
            contents=[prompt, types.Part.from_bytes(data=jpeg, mime_type="image/jpeg")],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_json_schema=FrameBooks.model_json_schema(),
                temperature=0,
                thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MINIMAL),
            ),
        )
    frame = FrameBooks.model_validate_json(response.text or "", strict=True)
    for spine in frame.books:
        if not spine.title or spine.title_status != "work" or spine.title.casefold() == spine.author.casefold():
            spine.spine_text = spine.spine_text or spine.title
            spine.title = ""
            spine.title_status = "partial" if spine.spine_text else "unreadable"
    result = {"frame_ref": frame_ref, **frame.model_dump()}
    for item in result["items"]:
        if is_game_media(item):
            item["category"] = "electronics"
    usage = getattr(response, "usage_metadata", None)
    if usage and usage.prompt_token_count is not None and usage.candidates_token_count is not None:
        result["usage"] = {
            "input_tokens": usage.prompt_token_count,
            "output_tokens": usage.candidates_token_count + (usage.thoughts_token_count or 0),
        }
    return result


async def analyze_files(paths: list[Path], key: str) -> None:
    async with genai.Client(vertexai=False, api_key=key).aio as client:
        results = [await detect_books(client, path.read_bytes(), path.as_posix()) for path in paths]
    print(json.dumps(results, indent=2))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("frames", nargs="+", type=Path, metavar="JPEG")
    args = parser.parse_args()
    load_dotenv(Path(__file__).resolve().with_name(".env"))
    key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    if not key:
        parser.exit(1, "Add GOOGLE_API_KEY to .env.\n")
    try:
        asyncio.run(analyze_files(args.frames, key))
    except errors.APIError as exc:
        parser.exit(1, f"Gemini book detection failed ({exc.code} {exc.status}).\n")
    except (OSError, RequestError, TimeoutError, ValueError) as exc:
        parser.exit(1, f"Could not analyze the frames ({type(exc).__name__}).\n")


if __name__ == "__main__":
    main()
