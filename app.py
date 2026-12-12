"""Serve the capture page and relay one live sweep to Gemini."""

import asyncio
import base64
import io
import logging
import os
import sqlite3
import wave
from collections import OrderedDict
from html import escape
from pathlib import Path
from uuid import UUID

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from google import genai
from google.genai import types
import pycountry

from capture_analysis import BookAnalysis, CaptureGuide
from inventory import ItemDetails, delete_item, list_items, save_item
from measurements import Measurements, load_measurements, save_measurements
from packet import build_packet, lookup_prices, packet_archive, render_report
from sweep import CAPTURE_SECONDS, MAX_FRAME_BYTES, Sweep

ROOT = Path(__file__).resolve().parent
EVIDENCE = Path(os.environ.get("COZMO_EVIDENCE_DIR", ROOT / "data" / "sweeps"))
LIVE_MODEL = "gemini-3.8-live"
COZMO_VOICE = "Zephyr"
VOICE_DELIVERY = (
    "Speak conversational English at a natural pace. Keep the same voice throughout. "
)
GUIDE_INSTRUCTIONS = """You are helping a policyholder document the contents of a room for an insurance claim.
Let them start anywhere. Ask one short question at a time about what they are showing.
Explain why you need a closer view or a detail such as the model, edition, or condition.
Answer their questions and follow corrections without repeating your introduction.
Say what you can see and distinguish it from what the policyholder tells you.

For books, start with the whole shelf compartment, including every stack. Let the shelf map guide
close-ups and decide when to move on. Say each camera instruction once, then wait for the next one.
If the policyholder identifies video game cases, ask for a close-up of the titles.
Ask whether art is an original or a print only when the app prompts you or the policyholder identifies it as art.

Help cover the contents, walls, and floor in one pass. When the policyholder finishes, wait for the app
to confirm the save. Never guess counts, prices, measurements, or coverage. The insurer makes claim decisions."""
MAX_AUDIO_BYTES = 24_000
FINISH_ANALYSIS_SECONDS = 12
SUMMARY_CACHE_LIMIT = 16
summary_audio_cache: OrderedDict[tuple[str, str, str], asyncio.Task[bytes]] = OrderedDict()
logger = logging.getLogger(__name__)

load_dotenv(ROOT / ".env")
app = FastAPI()
app.mount("/web", StaticFiles(directory=ROOT / "web"), name="web")

LIVE_SPEECH = types.SpeechConfig(
    voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=COZMO_VOICE)),
)
LIVE_CONFIG = types.LiveConnectConfig(
    response_modalities=["AUDIO"],
    speech_config=LIVE_SPEECH,
    input_audio_transcription=types.AudioTranscriptionConfig(),
    output_audio_transcription=types.AudioTranscriptionConfig(),
    realtime_input_config=types.RealtimeInputConfig(
        activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
    ),
    system_instruction=VOICE_DELIVERY + GUIDE_INSTRUCTIONS,
)
SUMMARY_CONFIG = types.LiveConnectConfig(
    response_modalities=["AUDIO"],
    speech_config=LIVE_SPEECH,
    system_instruction=VOICE_DELIVERY + "Read the supplied claim summary using exactly those words.",
)


def market_options(records, code_field: str, default: str) -> str:
    choices = [(getattr(record, "common_name", record.name), getattr(record, code_field)) for record in records]
    options = []
    for name, code in sorted(choices, key=lambda choice: (choice[0].casefold(), choice[1])):
        selected = " selected" if code == default else ""
        options.append(f'<option value="{escape(code)}"{selected}>{escape(name)} ({escape(code)})</option>')
    return "\n".join(options)


COUNTRY_OPTIONS = market_options(pycountry.countries, "alpha_2", "IN")
CURRENCY_OPTIONS = market_options(pycountry.currencies, "alpha_3", "INR")


@app.get("/", response_class=HTMLResponse)
def home():
    page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    return page.replace("<!-- country options -->", COUNTRY_OPTIONS).replace(
        "<!-- currency options -->", CURRENCY_OPTIONS
    )


def evidence_file(path: Path, media_type: str) -> FileResponse:
    if not path.is_file():
        raise HTTPException(404, "Evidence file not found")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "no-store"})


@app.get("/evidence/{sweep_id}/manifest.json")
def manifest(sweep_id: UUID):
    return evidence_file(EVIDENCE / sweep_id.hex / "manifest.json", "application/json")


@app.get("/evidence/{sweep_id}/frames/{number}.jpg")
def frame(sweep_id: UUID, number: int):
    return evidence_file(EVIDENCE / sweep_id.hex / "frames" / f"{number:04d}.jpg", "image/jpeg")


@app.get("/evidence/{sweep_id}/book_detections.json")
def book_detections(sweep_id: UUID):
    return evidence_file(EVIDENCE / sweep_id.hex / "book_detections.json", "application/json")


def sweep_directory(sweep_id: UUID) -> Path:
    directory = EVIDENCE / sweep_id.hex
    if not directory.is_dir():
        raise HTTPException(404, "Walkthrough not found.")
    return directory


@app.get("/api/sweeps/{sweep_id}/inventory")
def inventory_items(sweep_id: UUID):
    return list_items(sweep_directory(sweep_id))


@app.get("/api/sweeps/{sweep_id}/measurements")
def read_marks(sweep_id: UUID):
    return load_measurements(sweep_directory(sweep_id))


@app.put("/api/sweeps/{sweep_id}/measurements")
def write_marks(sweep_id: UUID, details: Measurements):
    try:
        return save_measurements(sweep_directory(sweep_id), details)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None


def saved_sweep(sweep_id: UUID) -> Path:
    directory = sweep_directory(sweep_id)
    if not (directory / "manifest.json").exists():
        raise HTTPException(409, "Finish the walkthrough first.")
    return directory


@app.get("/evidence/{sweep_id}/claim_packet.json")
def claim_packet(sweep_id: UUID):
    return build_packet(saved_sweep(sweep_id))


@app.get("/evidence/{sweep_id}/report.html", response_class=HTMLResponse)
def report(sweep_id: UUID):
    return render_report(claim_packet(sweep_id))


@app.get("/evidence/{sweep_id}/packet.zip")
def download_packet(sweep_id: UUID):
    directory = saved_sweep(sweep_id)
    return StreamingResponse(packet_archive(directory, build_packet(directory)), media_type="application/zip",
                             headers={"Content-Disposition": 'attachment; filename="cozmo-claim.zip"'})


def pcm_chunks(content):
    if content and content.model_turn and not content.interrupted:
        for part in content.model_turn.parts or []:
            blob = part.inline_data
            if blob and blob.data and (blob.mime_type or "").startswith("audio/pcm"):
                yield blob.data


def summary_text(packet: dict, include_pricing: bool = True) -> str:
    books, items = packet["books"], packet["items"]
    priced = sum(bool(item["replacement_cost"]["url"]) for item in books + items)
    unread = sum(not book["title"] for book in books)
    book_count = f"{len(books)} {'book' if len(books) == 1 else 'books'}"
    item_count = f"{len(items)} other {'item' if len(items) == 1 else 'items'}"
    price_summary = (
        f"I found replacement prices for {priced} {'item' if priced == 1 else 'items'}."
        if priced else "Replacement prices are still pending or need review."
    )
    title_summary = "One unreadable book title needs review." if unread == 1 else (
        f"{unread} unreadable book titles need review." if unread else ""
    )
    captured = f"I recorded {book_count} and {item_count}."
    if any(entry["ref_id"] == "walkthrough" for entry in packet["review_queue"]):
        captured = "The walkthrough ended early. " + captured
    return " ".join(filter(None, (
        captured,
        title_summary, price_summary if include_pricing else "", "The photos and review notes are in your draft claim packet.",
    )))


async def render_summary_audio(script: str, key: str) -> bytes:
    audio = bytearray()
    async with asyncio.timeout(20), genai.Client(vertexai=False, api_key=key).aio as client:
        async with client.live.connect(model=LIVE_MODEL, config=SUMMARY_CONFIG) as live:
            await live.send_client_content(
                turns=types.Content(role="user", parts=[types.Part(text=script)]), turn_complete=True,
            )
            async for reply in live.receive():
                for chunk in pcm_chunks(reply.server_content):
                    audio.extend(chunk)
    if not audio:
        raise ValueError("Gemini returned an empty summary.")
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 24_000, 0, "NONE", "not compressed"))
        wav.writeframes(audio)
    return output.getvalue()


async def cached_summary_audio(script: str, key: str) -> bytes:
    cache_key = (LIVE_MODEL, COZMO_VOICE, script)
    task = summary_audio_cache.get(cache_key)
    if task is None:
        task = asyncio.create_task(render_summary_audio(script, key))
        summary_audio_cache[cache_key] = task

        def finish(task: asyncio.Task[bytes]) -> None:
            if task.cancelled() or task.exception() is not None:
                summary_audio_cache.pop(cache_key, None)
                return
            if len(summary_audio_cache) > SUMMARY_CACHE_LIMIT:
                oldest_finished = next((key for key, entry in summary_audio_cache.items() if entry.done()), None)
                if oldest_finished is not None:
                    del summary_audio_cache[oldest_finished]

        task.add_done_callback(finish)
    else:
        summary_audio_cache.move_to_end(cache_key)
    return await asyncio.shield(task)


@app.post("/api/sweeps/{sweep_id}/summary-audio")
async def summary_audio(sweep_id: UUID, request: Request, include_pricing: bool = True):
    origin = request.headers.get("origin")
    if origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
        raise HTTPException(403, "Open this claim to play its summary.")
    directory = saved_sweep(sweep_id)
    key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    if not key:
        raise HTTPException(503, "Gemini Live is unavailable.")
    script = summary_text(await asyncio.to_thread(build_packet, directory), include_pricing)
    try:
        audio = await cached_summary_audio(script, key)
    except Exception as exc:
        logger.warning("Claim summary audio failed (%s)", type(exc).__name__)
        raise HTTPException(502, "The voice guide could not read the summary. Try again.") from None
    return Response(audio, media_type="audio/wav", headers={"Cache-Control": "no-store"})


@app.post("/api/sweeps/{sweep_id}/prices")
async def prices(sweep_id: UUID, compare: bool = False):
    directory = saved_sweep(sweep_id)
    try:
        await lookup_prices(directory, compare)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return await asyncio.to_thread(build_packet, directory)


@app.post("/api/sweeps/{sweep_id}/inventory", status_code=201)
def add_inventory_item(sweep_id: UUID, details: ItemDetails):
    return write_inventory_item(sweep_id, details)


@app.put("/api/sweeps/{sweep_id}/inventory/{item_id}")
def update_inventory_item(sweep_id: UUID, item_id: UUID, details: ItemDetails):
    return write_inventory_item(sweep_id, details, item_id.hex)


def write_inventory_item(sweep_id: UUID, details: ItemDetails, item_id: str | None = None):
    try:
        return save_item(sweep_directory(sweep_id), details, item_id)
    except sqlite3.IntegrityError:
        raise HTTPException(409, "This observation is already linked to an inventory item.") from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    except KeyError:
        raise HTTPException(404, "Inventory item not found.") from None


@app.delete("/api/sweeps/{sweep_id}/inventory/{item_id}", status_code=204)
def remove_inventory_item(sweep_id: UUID, item_id: UUID):
    try:
        delete_item(sweep_directory(sweep_id), item_id.hex)
    except KeyError:
        raise HTTPException(404, "Inventory item not found.") from None


def market(message: dict) -> tuple[str, str, str]:
    country = str(message.get("country", "")).strip().upper()
    currency = str(message.get("currency", "")).strip().upper()
    if message.get("type") != "start":
        raise ValueError("Expected sweep settings.")
    if pycountry.countries.get(alpha_2=country) is None:
        raise ValueError("Enter a two-letter country code, such as GB for the United Kingdom or IN for India.")
    if pycountry.currencies.get(alpha_3=currency) is None:
        raise ValueError("Enter a three-letter currency code, such as GBP or INR.")
    return country, currency, str(message.get("device", ""))[:200]


def decode_media(message: dict, limit: int) -> bytes:
    encoded = message.get("data")
    if not isinstance(encoded, str) or not encoded or len(encoded) > 4 * ((limit + 2) // 3):
        raise ValueError("Missing media or media exceeds the size limit.")
    data = base64.b64decode(encoded, validate=True)
    if len(data) > limit:
        raise ValueError("Media exceeds the size limit.")
    return data


async def receive_capture(socket, live, sweep: Sweep, send, analysis: BookAnalysis, guide: CaptureGuide) -> None:
    while True:
        message = await socket.receive_json()
        if not isinstance(message, dict):
            raise ValueError("Expected a capture message.")
        match message.get("type"):
            case "finish":
                return
            case "audio":
                audio = decode_media(message, MAX_AUDIO_BYTES)
                if len(audio) % 2:
                    raise ValueError("Microphone audio must be PCM16.")
                guide.microphone(audio)
                await live.send_realtime_input(
                    audio=types.Blob(data=audio, mime_type="audio/pcm;rate=16000")
                )
            case "audio_end":
                await live.send_realtime_input(audio_stream_end=True)
            case "frame":
                jpeg = decode_media(message, MAX_FRAME_BYTES)
                observation = sweep.save_frame(jpeg)
                await send({"type": "frame_saved", "count": len(sweep.frames), **observation})
                await live.send_realtime_input(video=types.Blob(data=jpeg, mime_type="image/jpeg"))
                await analysis.add_frame(jpeg, observation)
            case _:
                raise ValueError("Unknown capture message.")


async def relay_replies(live, send, guide: CaptureGuide) -> None:
    # The SDK's receive iterator ends at each completed model turn.
    while True:
        received = False
        async for reply in live.receive():
            received = True
            content = reply.server_content
            if content is None:
                continue
            if content.interrupted:
                guide.complete(interrupted=True)
                await send({"type": "interrupted"})
            if content.input_transcription:
                guide.input_transcript(content.input_transcription.text or "", bool(content.input_transcription.finished))
                if content.input_transcription.finished:
                    guide.sweep.record_event("user_turn_transcribed")

            transcriptions = {
                "you": content.input_transcription,
                "guide": None if content.interrupted else content.output_transcription,
            }
            for speaker, transcript in transcriptions.items():
                if transcript:
                    if speaker == "guide":
                        guide.spoken_transcript += transcript.text or ""
                    await send({
                        "type": "transcript",
                        "speaker": speaker,
                        "text": transcript.text or "",
                        "finished": bool(transcript.finished),
                    })

            for chunk in pcm_chunks(content):
                guide.audio(len(chunk))
                guide.sweep.playback_bytes += len(chunk)
                await send({"type": "audio", "data": base64.b64encode(chunk).decode("ascii")})
            if content.turn_complete:
                guide.complete()
                await send({"type": "turn_complete"})
        if not received:
            raise ConnectionError("The Gemini session ended.")


@app.websocket("/live")
async def live_sweep(socket: WebSocket):
    scheme = "https" if socket.url.scheme == "wss" else "http"
    if socket.headers.get("origin") != f"{scheme}://{socket.headers.get('host')}":
        await socket.close(code=1008)
        return
    await socket.accept()
    send_lock = asyncio.Lock()

    async def send(payload: dict):
        async with send_lock:
            await socket.send_json(payload)

    sweep = None
    guide = None
    completed = False
    saved = False
    timed_out = False
    error = None
    key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    try:
        if not key:
            raise ValueError("Add GOOGLE_API_KEY to .env and restart the server.")
        async with asyncio.timeout(CAPTURE_SECONDS + 45):
            first_message = await asyncio.wait_for(socket.receive_json(), 10)
            if not isinstance(first_message, dict):
                raise ValueError("Expected sweep settings.")
            country, currency, device = market(first_message)
            async with genai.Client(vertexai=False, api_key=key).aio as client:
                async with client.live.connect(model=LIVE_MODEL, config=LIVE_CONFIG) as live:
                    sweep = Sweep(EVIDENCE, country, currency, device)
                    guide = CaptureGuide(sweep)
                    analysis = BookAnalysis(sweep, guide)
                    await send({"type": "ready", "sweep_id": sweep.id})
                    country_name = pycountry.countries.get(alpha_2=country).name
                    greeting = (
                        "Say this greeting now: Hi, I'm Cozmo. I'll document this room's contents for your "
                        f"claim in {country_name}, using {currency}. Start wherever is easiest and pan slowly."
                    )
                    await live.send_client_content(
                        turns=types.Content(role="user", parts=[types.Part(text=greeting)]),
                        turn_complete=True,
                    )
                    capture = asyncio.create_task(receive_capture(socket, live, sweep, send, analysis, guide))
                    replies = asyncio.create_task(relay_replies(live, send, guide))
                    books = asyncio.create_task(analysis.run(client, send))
                    hints = asyncio.create_task(guide.run(live, send))
                    voice_finish = asyncio.create_task(guide.finish_requested.wait())
                    try:
                        done, _ = await asyncio.wait(
                            (capture, replies, voice_finish), timeout=CAPTURE_SECONDS,
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        timed_out = not done
                        if timed_out or capture in done or voice_finish in done:
                            if capture in done:
                                capture.result()
                            else:
                                capture.cancel()
                                await asyncio.gather(capture, return_exceptions=True)
                            sweep.stop_capture()
                            completed = not timed_out
                            guide.closed = True
                            if timed_out:
                                sweep.record_event("walkthrough_time_limit")
                                await send({"type": "capture_ended", "message": "Capture time limit reached. Saving your draft…"})
                            elif voice_finish in done:
                                sweep.record_event("walkthrough_finished_by_voice")
                                await send({"type": "voice_finish"})
                            analysis.finish()
                            try:
                                await asyncio.wait_for(books, FINISH_ANALYSIS_SECONDS)
                            except TimeoutError:
                                sweep.record_event("finish_analysis_deadline")
                        else:
                            replies.result()
                    finally:
                        for task in (capture, replies, books, hints, voice_finish):
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(capture, replies, books, hints, voice_finish, return_exceptions=True)
    except WebSocketDisconnect:
        pass
    except TimeoutError:
        error = "The walkthrough connection timed out."
    except ValueError as exc:
        error = str(exc)
    except Exception as exc:
        logger.warning("Live sweep failed (%s)", type(exc).__name__)
        error = "Gemini Live disconnected. Check your API key, quota and network before retrying."

    finally:
        if sweep:
            sweep.stop_capture()
            try:
                if guide:
                    guide.closed = True
                    guide.flush_transcript()
                    guide.flush_guide_transcript()
                sweep.record_event("capture_summary", playback_s=round(sweep.playback_bytes / 48000, 2))
                sweep.save_manifest(completed)
                saved = True
            except OSError:
                logger.error("Could not write the sweep manifest")
                error = "The walkthrough ended before its evidence index could be saved."

    try:
        if saved and (completed or timed_out or sweep.frames):
            message = "Walkthrough saved"
            if timed_out:
                message = "Capture time limit reached. Draft saved."
            elif not completed:
                message = "The walkthrough ended early. Draft saved."
            await send({
                "type": "finished",
                "completed": completed,
                "message": message,
                "count": len(sweep.frames),
                "books_analyzed": len(sweep.book_detections),
            })
        elif error:
            await send({"type": "error", "message": error})
        await socket.close()
    except (WebSocketDisconnect, OSError, RuntimeError):
        pass
