"""Create manual inventory worksheets and compare them with a claim packet."""

import argparse
import csv
import json
import math
import re
from datetime import date
from pathlib import Path


BOOKS = [
    "reference", "shelf", "position", "legible", "title", "height_cm", "thickness_cm",
    "price", "price_kind", "currency", "source_type", "source_url", "checked_on",
    "packet_id", "packet_source_type",
]
ITEMS = ["reference", "description", "category", "packet_id"]
ROOM = ["shape", "length_m", "width_m", "height_m", "floor_area_m2", "wall_area_m2", "notes"]


def write_csv(path: Path, columns: list[str], rows: list, mode: str = "w") -> None:
    with path.open(mode, encoding="utf-8-sig", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(columns)
        for row in rows:
            writer.writerow([
                "'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value
                for value in row
            ])


def initialize(directory: Path, books: int, items: int) -> None:
    if books < 1 or items < 1:
        raise ValueError("Enter a positive book count and item count.")
    directory.mkdir(parents=True, exist_ok=True)
    if any((directory / filename).exists() for filename in ("books.csv", "items.csv", "room.csv")):
        raise ValueError("Worksheets already exist. Choose a new directory.")
    for filename, prefix, count, columns in (("books.csv", "B", books, BOOKS), ("items.csv", "I", items, ITEMS)):
        rows = [[f"{prefix}{number:03d}"] + [""] * (len(columns) - 1) for number in range(1, count + 1)]
        write_csv(directory / filename, columns, rows, "x")
    write_csv(directory / "room.csv", ROOM, [["rectangle"] + [""] * (len(ROOM) - 1)], "x")


def read_csv(path: Path, columns: list[str]) -> list[dict]:
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source)
        if set(reader.fieldnames or []) != set(columns):
            raise ValueError(f"Check the column names in {path.name}.")
        rows = [{key: (row[key] or "").strip() for key in columns} for row in reader]
    if not rows:
        raise ValueError(f"{path.name} needs at least one row.")
    return rows


def match_rows(truth: list[dict], predictions: list[dict]) -> list[dict]:
    available = {record["id"]: record for record in predictions}
    for row in truth:
        packet_id = row["packet_id"]
        if packet_id and packet_id not in available:
            raise ValueError(f"{row['reference']} has an unknown or repeated packet_id.")
        row["prediction"] = available.pop(packet_id) if packet_id else {}
    return list(available.values())


def positive(row: dict, field: str) -> float:
    value = float(row[field] or 0)
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{row.get('reference', 'Room')} needs a positive {field}.")
    return value


def title_key(value: str) -> str:
    return " ".join(re.findall(r"\w+", value.casefold()))


def error_pct(actual: float, prediction: float | None) -> float | None:
    if prediction is None:
        return None
    return abs(prediction - actual) * 100 / actual


def error_result(label: str, errors: list, required: int, limit: int) -> tuple:
    count = len(errors)
    missing = errors.count(None)
    if count < required:
        return label, f"{count}/{required} sampled", f"<= {limit}%", "INCOMPLETE"
    if missing:
        return label, f"{missing}/{count} missing or incomparable", f"<= {limit}%", "FAIL"
    mean = sum(errors) / count
    return label, f"{mean:.2f}% across {count}", f"<= {limit}%", "PASS" if mean <= limit else "FAIL"


def checked_price(row: dict, currency: str) -> tuple:
    field = {"new": "replacement_cost", "used": "used_value"}.get(row["price_kind"].lower())
    if not field or row["currency"].upper() != currency:
        raise ValueError(f"{row['reference']} requires new or used and {currency}.")
    if not row["source_url"].startswith(("http://", "https://")) or not row["source_type"]:
        raise ValueError(f"{row['reference']} needs a price source URL and source type.")
    date.fromisoformat(row["checked_on"])
    quote = row["prediction"].get(field) or {}
    amount = quote.get("amount")
    comparable = row["source_type"].casefold() == row["packet_source_type"].casefold()
    if not comparable or not quote.get("url") or not quote.get("retrieved_at"):
        amount = None
    return amount, quote.get("url")


def score(directory: Path, packet: dict) -> list:
    books = read_csv(directory / "books.csv", BOOKS)
    items = read_csv(directory / "items.csv", ITEMS)
    rooms = read_csv(directory / "room.csv", ROOM)
    references = {row["reference"] for row in books + items}
    if "" in references or len(references) != len(books) + len(items):
        raise ValueError("Assign a unique reference to every physical object.")
    extras = match_rows(books, packet["books"]) + match_rows(items, packet["items"])
    results = []
    details = []
    shelves = {row["shelf"] for row in books}
    covered = len(books) >= 60 and len(shelves) >= 2 and len(items) >= 8
    results.append(("Scene", f"{len(books)} books, {len(shelves)} shelving units, {len(items)} items",
                    "60+ books, 2+ units, 8+ items", "PASS" if covered else "FAIL"))
    count = len(packet["books"])
    results.append(error_result("Book count error", [error_pct(len(books), count)], 1, 5))
    details.append(("Room", "", "books", len(books), count, error_pct(len(books), count), ""))
    for record in extras:
        observed = record.get("title") or record.get("description")
        details.append(("", record["id"], "extra detection", "", observed, "unmatched", ""))

    legible = correct = wrong = 0
    errors = {"height_cm": [], "thickness_cm": [], "price": []}
    for row in books:
        ref = row["reference"]
        predicted = row["prediction"]
        key = (ref, row["packet_id"])
        if not row["shelf"] or not row["position"] or row["legible"].lower() not in ("yes", "no"):
            raise ValueError(f"{ref} needs a shelving unit, position and yes/no legibility.")
        title = predicted.get("title") or ""
        if row["legible"].lower() == "yes":
            if not title_key(row["title"]):
                raise ValueError(f"{ref} needs the hand-read title.")
            legible += 1
            matches = title_key(row["title"]) == title_key(title)
            correct += matches
            wrong += bool(title) and not matches
            outcome = "wrong" if title else "miss"
            details.append((*key, "title", row["title"], title, "match" if matches else outcome, ""))
        else:
            details.append((*key, "title", "", title, "illegible", ""))
        if row["height_cm"] or row["thickness_cm"]:
            for field in ("height_cm", "thickness_cm"):
                actual = positive(row, field)
                estimate = predicted.get("spine_" + field)
                error = error_pct(actual, estimate)
                errors[field].append(error)
                details.append((*key, field, actual, estimate, error, ""))
        if row["price"]:
            actual = positive(row, "price")
            amount, url = checked_price(row, packet["sweep"]["currency"])
            error = error_pct(actual, amount)
            errors["price"].append(error)
            details.append((*key, row["price_kind"], actual, amount, error, url))

    if legible:
        hits = 100 * correct / legible
        misses = 100 * wrong / legible
        results.append(("Correct titles", f"{hits:.2f}% ({correct}/{legible})", ">= 70%", "PASS" if hits >= 70 else "FAIL"))
        results.append(("Wrong titles", f"{misses:.2f}% ({wrong}/{legible})", "<= 3%", "PASS" if misses <= 3 else "FAIL"))
    else:
        results.append(("Title identification", "No legible titles", ">= 70% correct, <= 3% wrong", "INCOMPLETE"))
    results.append(error_result("Spine height error", errors["height_cm"], 20, 15))
    results.append(error_result("Spine thickness error", errors["thickness_cm"], 20, 15))
    results.append(error_result("Price error", errors["price"], 15, 25))

    found = 0
    for row in items:
        if not row["category"] or not row["description"]:
            raise ValueError(f"{row['reference']} needs a category and a description.")
        category = row["prediction"].get("category", "")
        matches = row["category"].casefold() == category.casefold()
        found += matches
        details.append((row["reference"], row["packet_id"], "category", row["category"], category,
                        "match" if matches else "miss", ""))
    rate = 100 * found / len(items)
    results.append(("Non-books found", f"{rate:.2f}% ({found}/{len(items)})", ">= 80%", "PASS" if rate >= 80 else "FAIL"))

    if len(rooms) != 1 or rooms[0]["shape"] not in ("rectangle", "other"):
        raise ValueError("Enter one room with shape rectangle or other.")
    room = rooms[0]
    if room["shape"] == "rectangle":
        length, width, height = (positive(room, key) for key in ("length_m", "width_m", "height_m"))
        floor, walls = length * width, 2 * (length + width) * height
    else:
        floor, walls = positive(room, "floor_area_m2"), positive(room, "wall_area_m2")
    for field, actual, limit in (("floor_area_m2", floor, 10), ("wall_area_m2", walls, 15)):
        estimate = packet["room"].get(field)
        error = error_pct(actual, estimate)
        results.append(error_result(field + " error", [error], 1, limit))
        details.append(("Room", "", field, actual, estimate, error, ""))
    seconds = packet.get("metrics", {}).get("time_to_packet_s")
    status = "INCOMPLETE"
    if seconds is not None:
        status = "PASS" if 0 <= seconds < 300 else "FAIL"
    results.append(("Time to packet", seconds, "< 300 s", status))
    write_csv(directory / "comparisons.csv", ["reference", "packet_id", "metric", "truth", "system",
                                              "error_pct_or_result", "system_url"], details)
    write_csv(directory / "results.csv", ["metric", "observed", "target", "status"], results)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("init")
    create.add_argument("directory", type=Path)
    create.add_argument("--books", type=int, required=True)
    create.add_argument("--items", type=int, required=True)
    compare = commands.add_parser("score")
    compare.add_argument("directory", type=Path)
    compare.add_argument("packet", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "init":
            initialize(args.directory, args.books, args.items)
        else:
            packet = json.loads(args.packet.read_text(encoding="utf-8"))
            for result in score(args.directory, packet):
                print(*result, sep=" | ")
    except (ValueError, OSError, KeyError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
