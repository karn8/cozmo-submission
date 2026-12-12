"""Select camera frames and speak the next step from the shelf map."""

import asyncio
import logging
import re
import sqlite3
from dataclasses import dataclass
from time import monotonic

import cv2
from google.genai import errors, types
from httpx import RequestError
import numpy as np
from websockets.exceptions import ConnectionClosed

from book_tracking import BookTracker, CameraFrame
from books import BOOK_MODEL, FALLBACK_BOOK_MODEL, detect_books
from inventory import is_game_media, mentions_game_media, save_candidates
from shelf_map import ShelfMap

logger = logging.getLogger(__name__)
FRAME_WINDOW = 2
HINT_COOLDOWN = 5
HINT_MAX_AGE = 10


@dataclass(frozen=True)
class CameraHint:
    frame: CameraFrame
    reason: str
    text: str
    item_ids: set[str]
    step: tuple | None = None
    retry_ids: tuple[str, ...] = ()


def voice_note_kind(text: str) -> str | None:
    words = text.lower().replace("’", "'")
    if re.search(r"\b(skip|ignore|exclude|remove|not mine|not ours|aren't mine|isn't mine|don't count)\b", words):
        return "ownership"
    if re.search(r"\b(signed|autographed|rare|antique|antiquarian|(?:first|1st|limited) edition)\b", words):
        return "appraisal"
    if mentions_game_media(words):
        return "game"
    if re.search(r"\b(originals?|prints?|artwork|portraits?|paintings?|reproductions?)\b", words):
        return "artwork"
    if re.search(r"\b(actually|correction|wrong|instead|change|i meant|replace|that's not|that is not)\b", words):
        return "correction"
    return None


def asks_to_finish(text: str) -> bool:
    words = " ".join(re.findall(r"[a-z]+(?:'[a-z]+)?", text.lower().replace("’", "'")))
    return bool(re.fullmatch(
        r"(?:(?:ok|okay|alright|all right|yes) )?(?:"
        r"(?:it(?:'s| is)|that(?:'s| is)|we(?:'re| are)|i(?:'m| am)) (?:all )?done"
        r"|(?:that(?:'s| is) all|all done|done|i(?:'m| am) finished)"
        r"|(?:please )?(?:finish|end|stop) (?:the |this )?(?:walkthrough|recording|capture)"
        r")(?: now)?(?: please)?(?: thanks| thank you)?", words,
    ))


class CaptureGuide:
    def __init__(self, sweep):
        self.sweep = sweep
        self.pending = None
        self.last_hint = float("-inf")
        self.spoken_steps: set[tuple] = set()
        self.latest_view = None
        self.shelf_map: ShelfMap | None = None
        self.game_cue_ms = None
        self.previous_art_ids = set()
        self.asked_art_ids = set()
        self.art_question = None
        self.preview = None
        self.preview_ms = 0
        self.transcript = ""
        self.spoken_transcript = ""
        self.finish_requested = asyncio.Event()
        self.last_user_audio = float("-inf")
        self.audio_until = float("-inf")
        self.turn_started = monotonic()  # The opening greeting is in flight.
        self.turn_hint = None
        self.heard_audio = False
        self.closed = False
        self.waiting_for = None

    def microphone(self, audio: bytes) -> None:
        samples = np.frombuffer(audio, dtype="<i2").astype(np.float32)
        # A constant signal from a biased microphone is not speech.
        if samples.size and samples.std() > 500:
            self.last_user_audio = monotonic()

    def view_is_current(self, frame: CameraFrame, now: float) -> bool:
        elapsed = now - self.sweep.started_at
        if elapsed - frame.elapsed_ms / 1000 <= HINT_MAX_AGE:
            return True
        # A slow detection can still guide someone holding the camera still.
        if self.preview is None or elapsed - self.preview_ms / 1000 > 2.5:
            return False
        previous = cv2.resize(frame.gray, (64, 36), interpolation=cv2.INTER_AREA)
        return cv2.absdiff(previous, self.preview).mean() < 8

    def input_transcript(self, text: str = "", finished: bool = False) -> None:
        if text.strip():
            self.last_user_audio = monotonic()
        if text.strip() and not self.transcript.strip():
            self.voice_ref = self.sweep.frames[-1]["frame_ref"] if self.sweep.frames else None
            self.voice_ids = []
            if self.latest_view:
                frame, item_ids = self.latest_view
                if self.view_is_current(frame, self.last_user_audio):
                    self.voice_ref = frame.ref
                    self.voice_ids = sorted(item_ids)
        self.transcript += text
        if self.sweep.frames and mentions_game_media(self.transcript):
            self.game_cue_ms = self.sweep.frames[-1]["elapsed_ms"]
            if self.pending and self.pending.reason == "artwork":
                self.pending = None
        if finished:
            self.flush_transcript()

    def flush_transcript(self) -> None:
        text = self.transcript.strip()
        self.transcript = ""
        if not text:
            return
        self.sweep.record_event("transcript", speaker="you", text=text)
        if not self.closed and asks_to_finish(text):
            self.finish_requested.set()
            return
        kind = voice_note_kind(text)
        if kind is None:
            return
        if kind == "artwork" and self.art_question:
            asked_at, frame, art_ids = self.art_question
            if monotonic() - asked_at < 15:
                self.voice_ref, self.voice_ids = frame.ref, sorted(art_ids)
            self.art_question = None
        self.sweep.record_event("voice_note", self.voice_ref, kind=kind, text=text, item_ids=self.voice_ids)

    def game_context(self, frame: CameraFrame) -> bool:
        return self.game_cue_ms is not None and -4000 <= frame.elapsed_ms - self.game_cue_ms <= 8000

    def audio(self, size: int) -> None:
        now = monotonic()
        self.audio_until = max(now, self.audio_until) + size / 48_000
        if self.turn_started is None:
            self.turn_started = now
        if not self.heard_audio:
            self.sweep.record_event("guide_audio_started", reason=self.turn_hint)
            self.heard_audio = True

    def complete(self, interrupted: bool = False) -> None:
        if not interrupted:
            self.flush_transcript()
        if self.turn_hint and not self.heard_audio and not interrupted:
            self.sweep.record_event("hint_no_audio", reason=self.turn_hint)
        self.flush_guide_transcript()
        self.turn_started = None
        self.turn_hint = None
        self.heard_audio = False
        if interrupted:
            self.audio_until = float("-inf")
            self.sweep.record_event("guide_interrupted")

    def flush_guide_transcript(self) -> None:
        text = self.spoken_transcript.strip()
        self.spoken_transcript = ""
        if text:
            self.sweep.record_event("transcript", speaker="guide", text=text)

    def consider(self, frame: CameraFrame, result: dict, shelf_map: ShelfMap) -> None:
        if self.closed:
            return
        items = result.get("items", [])
        books = result["books"]
        book_ids = {row["track_id"] for row in books if "track_id" in row}
        item_ids = {row["track_id"] for row in items if "track_id" in row}
        self.latest_view = (frame, book_ids | item_ids)
        self.shelf_map = shelf_map
        clear_books = bool(books) and result.get("capture_issue") not in ("blur", "glare", "obstructed")
        instruction = shelf_map.next_instruction(self.spoken_steps, clear_books)
        art_ids = {
            item["track_id"] for item in items
            if item["category"] == "artwork" and "track_id" in item
            and re.search(r"\b(?:painting|portrait)\b", item["name"], re.I)
        }
        new_art = (art_ids & self.previous_art_ids) - self.asked_art_ids
        self.previous_art_ids = art_ids
        if instruction:
            self.pending = CameraHint(frame, instruction.step[1], instruction.text, book_ids,
                                      instruction.step, instruction.retry_ids)
        elif new_art and not (self.game_context(frame) or any(map(is_game_media, items))):
            text = "For the inventory, can you confirm whether that piece is an original or a print?"
            self.pending = CameraHint(frame, "artwork", text, new_art)
        else:
            self.pending = None

    async def run(self, live, send):
        while not self.closed:
            await asyncio.sleep(.20)
            if not self.pending or self.closed:
                continue
            hint = self.pending
            frame, reason, item_ids = hint.frame, hint.reason, hint.item_ids
            now = monotonic()
            if not self.view_is_current(frame, now):
                self.pending = None
                self.sweep.record_event("hint_expired", frame.ref, reason=reason)
                continue
            if now - self.last_hint < HINT_COOLDOWN:
                continue
            if reason == "artwork" and self.art_question and now - self.art_question[0] < 15:
                continue
            if hint.step in self.spoken_steps:
                self.pending = None
                continue
            waiting_for = None
            if now - self.last_user_audio < .8:
                waiting_for = "claimant_audio"
            elif now < self.audio_until or (self.turn_started is not None and now - self.turn_started < 8):
                waiting_for = "guide_audio"
            if waiting_for and waiting_for != self.waiting_for:
                self.sweep.record_event("hint_waiting", frame.ref, reason=reason, waiting_for=waiting_for)
            self.waiting_for = waiting_for
            if waiting_for:
                continue
            self.pending = None
            self.last_hint = now
            if reason == "artwork":
                self.asked_art_ids.update(item_ids)
                self.art_question = (now, frame, item_ids)
            self.turn_started = now
            self.turn_hint = reason
            self.heard_audio = False
            text = hint.text
            await send({"type": "capture_hint", "frame_ref": frame.ref, "text": text})
            try:
                await live.send_client_content(
                    turns=types.Content(role="user", parts=[types.Part(text=(
                        "Internal capture guidance. Say only these words now: " + text
                    ))]),
                    turn_complete=True,
                )
            except (OSError, RuntimeError, errors.APIError, ConnectionClosed) as exc:
                self.sweep.record_event("hint_voice_failed", frame.ref, reason=reason, error=type(exc).__name__)
            else:
                if hint.step:
                    self.spoken_steps.add(hint.step)
                if hint.retry_ids and self.shelf_map is not None:
                    elapsed_ms = round((monotonic() - self.sweep.started_at) * 1000)
                    self.shelf_map.request_retry(hint.retry_ids, elapsed_ms)
                self.sweep.record_event("hint_requested", frame.ref, reason=reason, text=text)


class BookAnalysis:
    def __init__(self, sweep, guide):
        self.sweep = sweep
        self.guide = guide
        self.tracker = BookTracker()
        self.model = BOOK_MODEL
        self.queue: asyncio.Queue[CameraFrame | None] = asyncio.Queue(maxsize=1)
        self.window: list[CameraFrame] = []
        self.closed = False

    async def add_frame(self, jpeg: bytes, observation: dict) -> None:
        ref = observation["frame_ref"]
        try:
            frame = await asyncio.to_thread(CameraFrame.decode, ref, jpeg, observation["elapsed_ms"])
        except (ValueError, cv2.error):
            self.sweep.record_event("analysis_frame_unreadable", ref)
            return
        preview = cv2.resize(frame.gray, (64, 36), interpolation=cv2.INTER_AREA)
        if self.guide.preview is not None:
            frame.motion = float(cv2.absdiff(preview, self.guide.preview).mean())
        self.guide.preview = preview
        self.guide.preview_ms = frame.elapsed_ms
        self.window.append(frame)
        if len(self.window) == FRAME_WINDOW:
            self.submit_window()

    def submit_window(self) -> None:
        if not self.window:
            return
        steady = [frame for frame in self.window if frame.motion is not None and frame.motion <= 20]
        best = max(steady or self.window, key=lambda frame: (frame.sharpness, frame.elapsed_ms))
        for frame in self.window:
            if frame is not best:
                self.sweep.record_event("analysis_sharper_frame_selected", frame.ref, selected_ref=best.ref)
        self.window.clear()
        if self.queue.full():
            waiting = self.queue.get_nowait()
            self.sweep.record_event("analysis_replaced", waiting.ref, selected_ref=best.ref)
        self.queue.put_nowait(best)
        self.sweep.record_event("analysis_queued", best.ref, sharpness=round(best.sharpness, 1),
                                motion=None if best.motion is None else round(best.motion, 1))

    def finish(self) -> None:
        self.submit_window()
        self.closed = True
        if self.queue.empty():
            self.queue.put_nowait(None)

    async def detect_frame(self, client, frame: CameraFrame) -> dict:
        game_context = self.guide.game_context(frame)
        try:
            return await detect_books(client, frame.jpeg, frame.ref, game_context, model=self.model)
        except errors.APIError as exc:
            if exc.code != 429 or self.model == FALLBACK_BOOK_MODEL:
                raise
        self.model = FALLBACK_BOOK_MODEL
        self.sweep.record_event("analysis_model_fallback", frame.ref, model=self.model, provider_code=429)
        return await detect_books(client, frame.jpeg, frame.ref, game_context, model=self.model)

    async def run(self, client, send) -> None:
        try:
            while not (self.closed and self.queue.empty()):
                frame = await self.queue.get()
                if frame is None:
                    return
                try:
                    self.sweep.record_event("analysis_started", frame.ref)
                    result = await self.detect_frame(client, frame)
                    previous_ranks = self.tracker.best.copy()
                    candidates = await asyncio.to_thread(self.tracker.update, frame, result)
                    try:
                        self.sweep.save_book_detection(result)
                    except OSError:
                        self.tracker.best = previous_ranks
                        raise
                except asyncio.CancelledError:
                    self.sweep.record_event("analysis_cancelled", frame.ref)
                    raise
                except (errors.APIError, OSError, RequestError, TimeoutError, ValueError, cv2.error) as exc:
                    details = {"error": type(exc).__name__}
                    if isinstance(exc, errors.APIError):
                        details["provider_code"] = exc.code
                    self.sweep.record_event("analysis_failed", frame.ref, **details)
                    logger.warning("Book analysis failed for %s (%s)", frame.ref, type(exc).__name__)
                    await send({"type": "book_detection_failed", "frame_ref": frame.ref})
                else:
                    changed = False
                    try:
                        changed = await asyncio.to_thread(save_candidates, self.sweep.directory, candidates)
                    except sqlite3.Error as exc:
                        self.tracker.best = previous_ranks
                        self.sweep.record_event("inventory_update_failed", frame.ref, error=type(exc).__name__)
                        logger.warning("Provisional inventory update failed for %s (%s)", frame.ref, type(exc).__name__)
                    self.sweep.record_event(
                        "analysis_completed", frame.ref, spines=len(result["books"]),
                        items=len(result.get("items", [])), **result.get("usage", {}),
                    )
                    shelf_map = self.tracker.shelf_map
                    self.sweep.shelf_map = shelf_map.snapshot()
                    self.guide.consider(frame, result, shelf_map)
                    await send({"type": "book_detection", "inventory_changed": changed,
                                "shelf_map": self.sweep.shelf_map, **result})
        finally:
            for frame in self.window:
                self.sweep.record_event("analysis_cancelled", frame.ref)
            while not self.queue.empty():
                frame = self.queue.get_nowait()
                if frame is not None:
                    self.sweep.record_event("analysis_cancelled", frame.ref)
