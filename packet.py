"""Build a claim from saved observations, scale marks and retailer offers."""

import asyncio
import json
import re
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import SpooledTemporaryFile
from time import monotonic
from uuid import uuid4
from zipfile import ZipFile

from jinja2 import Environment, FileSystemLoader

from inventory import list_items, mentions_game_media
from measurements import measure
from pricing import appraisal_reason, price_inventory


templates = Environment(loader=FileSystemLoader(Path(__file__).parent), autoescape=True)
running: dict[Path, asyncio.Task] = {}


def read_json(path, default=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default


def write_json(path, data):
    temporary = path.with_suffix(f".{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def voice_holds(events):
    return {key for event in events if event["type"] == "voice_note"
            and event.get("kind") != "game"
            for key in event.get("item_ids", [])}


def load_manifest(directory):
    manifest = read_json(directory / "manifest.json")
    market = manifest["sweep"]
    # Early sweeps allowed free text for England.
    if market["country"] == "EN" and market["currency"] == "GBP":
        market["country"] = "GB"
    # Earlier guides treated the words “original game” as a reply about artwork.
    for event in manifest.get("events", []):
        if event["type"] == "voice_note" and event.get("kind") == "artwork" and mentions_game_media(event["text"]):
            event["kind"] = "game"
            event["item_ids"] = []
    return manifest


def saved_prices(path, items):
    data = read_json(path, {})
    originals = data.pop("records", {})
    quotes = data.get("quotes", {})
    data["quotes"] = {}
    for item in items:
        key = item["id"]
        original = originals.get(key, {})
        if not item.get("provisional"):
            original.pop("provisional", None)
        if item == original and key in quotes:
            data["quotes"][key] = quotes[key]
    return data


async def lookup_prices(directory, compare=False):
    path = directory / ("comparison.json" if compare else "prices.json")
    task = running.get(path)
    if task is None:
        task = asyncio.create_task(save_market_prices(directory, path, compare))
        running[path] = task
    await asyncio.shield(task)


async def save_market_prices(directory, path, compare):
    try:
        manifest = load_manifest(directory)
        market = manifest["sweep"]
        country, currency = market["country"], market["currency"]
        held = voice_holds(manifest.get("events", []))
        records = [item for item in list_items(directory)
                   if not (item.get("provisional") and item["id"] in held)]
        if compare:
            home_country = country
            country, currency = ("IN", "INR") if country == "GB" else ("GB", "GBP")
            local = saved_prices(directory / "prices.json", records)["quotes"]
            records = [item for item in records if item["category"] == "book" and item["name"]
                       and not appraisal_reason(item) and not local.get(item["id"], {}).get("needs_appraisal")]

            def has_local_price(item):
                quote = local.get(item["id"], {})
                return any((quote.get(field) or {}).get("country") == home_country
                           for field in ("replacement_cost", "used_value"))

            records.sort(key=has_local_price, reverse=True)
            records = records[:10]
        result = await price_inventory(records, country, currency, allow_fallback=not compare)
        result.update(country=country, currency=currency, records={item["id"]: item for item in records})
        if not compare:
            result["time_to_packet_s"] = read_json(path, {}).get("time_to_packet_s")
            if result["time_to_packet_s"] is None and market.get("captured_at"):
                elapsed = datetime.now(UTC) - datetime.fromisoformat(market["captured_at"])
                result["time_to_packet_s"] = round(elapsed.total_seconds() - market["duration_s"], 2)
        write_json(path, result)
    finally:
        running.pop(path, None)


def total(lines, field, key="amount"):
    amounts = [Decimal(str(line[field][key])) for line in lines if line[field][key] is not None]
    return float(sum(amounts))


def totals(books, items):
    widths = [book["spine_thickness_cm"] for book in books if book["spine_thickness_cm"] is not None]
    identified = sum(bool(book["title"]) for book in books)
    return {
        "book_count": len(books), "books_identified": identified, "books_unidentified": len(books) - identified,
        "shelf_run_m": round(sum(widths) / 100, 4) if widths else None, "spines_measured": len(widths),
        "books_replacement_cost": total(books, "replacement_cost"), "books_used_value": total(books, "used_value"),
        "items_replacement_cost_low": total(items, "replacement_cost", "low"),
        "items_replacement_cost_high": total(items, "replacement_cost", "high"),
        "excluded_from_totals": sum(book["replacement_cost"]["amount"] is None and book["used_value"]["amount"] is None
                                    for book in books) + sum(item["replacement_cost"]["low"] is None for item in items),
    }


def metrics(manifest, prices, measurement_s):
    events = manifest.get("events", [])
    starts = {event["frame_ref"]: event["elapsed_ms"] for event in events if event["type"] == "analysis_started"}
    results = [event for event in events if event["type"] == "analysis_completed"]
    times = [(event["elapsed_ms"] - starts[event["frame_ref"]]) / 1000 for event in results if event["frame_ref"] in starts]
    playback = next((event["playback_s"] for event in events if event["type"] == "capture_summary"), None)
    info = manifest["sweep"]
    cost = None
    if playback is not None and all("input_tokens" in event and "output_tokens" in event for event in results):
        detector = sum(event["input_tokens"] * .30 + event["output_tokens"] * 2.50 for event in results) / 1_000_000
        cost = round(detector + (info["duration_s"] * .007 + playback * .018) / 60, 6)
    return {
        "estimated_cost_usd": cost, "cost_basis": "Standard Live media minutes and successful Flash-Lite tokens, excluding Live text and retries",
        "rates_url": "https://ai.google.dev/gemini-api/docs/pricing", "time_to_packet_s": prices.get("time_to_packet_s"),
        "detection_s": round(sum(times), 3) if times else None, "detection_requests_s": times,
        "measurement_s": round(measurement_s, 4), "pricing_s": prices.get("elapsed_s"),
        "retailer_searches": prices.get("searches", 0), "pricing_timed_out": prices.get("timed_out", False),
    }


def build_packet(directory):
    manifest = load_manifest(directory)
    events = manifest.get("events", [])
    shelf_map = manifest.get("shelf_map", [])
    positions = {slot["item_id"]: (shelf["shelf"], slot["position"])
                 for shelf in shelf_map for slot in shelf["positions"]}
    needs_closeup = {slot["item_id"] for shelf in shelf_map for slot in shelf["positions"]
                     if slot["status"] == "needs_closeup"}
    records = list_items(directory)
    prices = saved_prices(directory / "prices.json", records)
    comparison = saved_prices(directory / "comparison.json", records)
    start = monotonic()
    room, dimensions = measure(directory, records)
    stats = metrics(manifest, prices, monotonic() - start)
    books, items, review = [], [], []
    held = voice_holds(events)
    stats["pricing_pending"] = bool(records) and (
        prices.get("elapsed_s") is None or any(item["id"] not in prices["quotes"] for item in records
                                              if not (item.get("provisional") and item["id"] in held))
    )
    if not manifest.get("completed"):
        review.append({"ref_id": "walkthrough", "reason": "Capture ended early. Check coverage."})
    linked = {(item["frame_ref"], item.get("detection_index")) for item in records}
    for result in read_json(directory / "book_detections.json", []):
        ref = result["frame_ref"]
        if "items" not in result and not any("track_id" in book for book in result["books"]):
            continue  # Older captures predate tracking.
        missing = sum("track_id" not in book and (ref, index) not in linked
                      for index, book in enumerate(result["books"]))
        if missing:
            review.append({"ref_id": "frame", "frame_ref": ref,
                           "reason": f"Check {missing} unmatched spine observations for overlap with existing books."})
    if any(room[key] is None for key in ("floor_area_m2", "wall_area_m2", "shelved_wall_area_m2")):
        review.append({"ref_id": "room", "reason": "Mark room spans and shelf coverage on calibrated frames."})
    for event in events:
        if event["type"] in ("analysis_cancelled", "analysis_failed", "inventory_update_failed"):
            review.append({"ref_id": "frame", "frame_ref": event["frame_ref"],
                           "reason": "Processing stopped for this frame. Check for missed items."})
        if event["type"] == "voice_note":
            review.append({"ref_id": "voice", "reason": event["text"], "frame_ref": event.get("frame_ref"),
                           "item_ids": event["item_ids"]})
    for record in records:
        key = record["id"]
        provisional = bool(record.get("provisional"))
        quote = prices["quotes"].get(key, {})
        reasons = []
        if provisional:
            reasons.append("Confirm the detection and check for duplicates.")
            if key in needs_closeup:
                reasons.append("The title has not been verified in a close-up.")
        if provisional and key in held:
            reasons.append("Resolve the spoken correction before pricing.")
            quote = {}
        appraisal = appraisal_reason(record) or quote.get("needs_appraisal")
        if appraisal:
            reasons.append(quote.get("reason") or appraisal)
            quote = {}
        elif quote.get("reason"):
            reasons.append(quote["reason"])
        elif not quote:
            reasons.append("Price search pending.")
        if key not in dimensions:
            reasons.append("No calibrated size.")
        line = {"id": key, "frame_ref": record["frame_ref"], "provisional": provisional,
                "notes": record.get("notes", ""), "box_2d": record.get("box_2d"), **dimensions.get(key, {})}
        blank = {"source": "", "url": "", "retrieved_at": "", "converted": False, "condition_assumed": ""}
        replacement = quote.get("replacement_cost")
        if record["category"] == "book":
            shelf, position = positions.get(key, (None, None))
            status = "identified" if record["name"] else "unidentified"
            if not record["name"]:
                reasons.append("Unreadable title.")
            books.append({
                "shelf": f"Shelf {shelf}" if shelf else "", "position": position, "isbn": "", "id_confidence": None,
                "spine_height_cm": None, "spine_thickness_cm": None, **line,
                "title": record["name"], "author": record["author"], "publisher": record["publisher"],
                "edition": record["edition"], "status": "needs_appraisal" if appraisal else status,
                "replacement_cost": replacement or {**blank, "amount": None},
                "used_value": quote.get("used_value") or {**blank, "amount": None},
            })
        else:
            status = "needs_appraisal"
            if replacement:
                status = "priced" if replacement["low"] == replacement["high"] else "range"
            items.append({
                "dimensions_cm": {"w": None, "h": None, "d": None}, **line, "category": record["category"],
                "description": record["name"], "brand_model": record["brand_model"], "material": record.get("material", ""),
                "price_note": (quote.get("reason") or appraisal or "") if not replacement else "",
                "confidence": None, "status": status, "replacement_cost": replacement or {**blank, "low": None, "high": None},
            })
        if reasons:
            review.append({"ref_id": key, "reason": " ".join(reasons), "frame_ref": record["frame_ref"]})
    books.sort(key=lambda book: positions.get(book["id"], (float("inf"), 0)))
    return {"sweep": manifest["sweep"], "room": room, "books": books, "items": items, "totals": totals(books, items),
            "shelf_map": shelf_map, "review_queue": review, "metrics": stats,
            "comparison": comparison if comparison["quotes"] else None}


def render_report(packet):
    return templates.get_template("report.html").render(packet=packet)


def packet_archive(directory, packet):
    refs = set(packet["room"]["scales"])
    for section in ("books", "items", "review_queue"):
        refs.update(row["frame_ref"] for row in packet[section] if row.get("frame_ref"))
    for shelf in packet.get("shelf_map", []):
        refs.add(shelf["frame_ref"])
        refs.update(slot["frame_ref"] for slot in shelf["positions"])
    with SpooledTemporaryFile(max_size=8_000_000) as archive:
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("claim_packet.json", json.dumps(packet, indent=2))
            bundle.writestr("report.html", render_report(packet))
            for ref in sorted(refs):
                if re.fullmatch(r"frames/[0-9]{4}\.jpg", ref):
                    bundle.write(directory / ref, ref)
        archive.seek(0)
        while chunk := archive.read(65536):
            yield chunk
