"""Read in-stock offers from local retailers' public storefronts."""

import asyncio
import html
import json
import math
import os
import re
import time
import unicodedata
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import quote as quote_url

from google import genai
from google.genai import errors
import httpx

from inventory import is_game_media
from retail_search import (BOOKSWAGON, BOOKSWAGON_PRODUCT, PRINT_BINDINGS, bookswagon_entries,
                           structured_products, suggest_queries)


LOVE_READING = "www.lovereading.co.uk"
MORE_BOOK_STORES = {"IN": ("booksandyou.in",)}
MARKETS = {
    "IN": {
        "currency": "INR", "book_limit": 10_000,
        "book": ["www.crossword.in", "kitabay.com"],
        "furniture": ["www.nilkamalfurniture.com"],
        "electronics": ["www.boat-lifestyle.com", "www.gonoise.com"],
        "appliance": ["agarolifestyle.com"],
        "decor": ["thedecorkart.com"],
        "instruments": ["www.bajaao.com"],
        "building_sets": ["lego.in", "toycra.com", "jaimantoys.com"],
        "model_cars": ["jaimantoys.com", "scalearts.in"],
    },
    "US": {
        "currency": "USD", "book_limit": 120,
        "book": ["www.worldofbooks.com", "bookoutlet.com"],
        "furniture": ["tribesigns.com"],
        "electronics": ["tribit.com"],
        "appliance": ["bydash.com", "www.dreo.com"],
        "decor": ["www.feit.com"],
        "building_sets": ["atlbrick.com"],
    },
    "GB": {
        "currency": "GBP", "book_limit": 100,
        "book": [LOVE_READING, "www.worldofbooks.com/en-gb"],
        "furniture": ["dusk.com"],
        "decor": ["dusk.com"],
        "building_sets": ["brickabrac.co.uk"],
    },
    "AU": {
        "currency": "AUD", "book_limit": 180,
        "book": ["www.worldofbooks.com/en-au"],
        "decor": ["thelightingoutlet.com.au"],
    },
}

SPECIAL_COPY = re.compile(
    r"\b(needs appraisal|signed|autographed|antiquarian|rare|collectible|collectable|"
    r"(?:first|1st|limited|numbered)[ -](?:edition|ed|printing|impression))\b", re.I
)
MODEL_SCALE = re.compile(r"\b1\s*[:/]\s*(\d{2,3})\b")
ACCESSORY_OR_PACK = re.compile(
    r"\b(?:empty box|display case for|display stand for|light(?:ing)? kit|instructions?|"
    r"stickers?|bundle|(?:twin|double|2)[ -](?:pack|cars))\b", re.I
)
SET_PART = re.compile(r"\b(?:box only|parts? only|empty packaging|replacement (?:part|piece|brick)|"
                      r"(?:from|for) (?:the )?set \d{5,7})\b|\bpart\s*#", re.I)
BACKORDER = re.compile(r"\b(?:pre[ -]?order|back[ -]?order|pre[ -]?sale)\b", re.I)
DEPARTMENTS = {"shelving": "furniture", "lighting": "decor", "artwork": "decor"}


def appraisal_reason(item: dict) -> str:
    text = " ".join(item.get(field) or "" for field in ("name", "edition", "notes", "spine_text"))
    if SPECIAL_COPY.search(text):
        return "Possible special or collectible copy. Request a human appraisal."
    if item["category"] == "book" or is_game_media(item):
        return ""
    if item["category"] == "artwork" or re.search(r"\b(portrait|painting|artwork|art)\b", text, re.I):
        if item.get("provisional") or item.get("notes", "").strip().casefold() != "confirmed print":
            return "Request an appraisal, or confirm a print in the inventory notes."
    return ""


def words(text: str) -> str:
    return " ".join(re.findall(r"[^\W_]+", html.unescape(text).casefold()))


def department_for(item: dict) -> str:
    if item["category"] == "book":
        return "book"
    label = words(f"{item['name']} {item.get('brand_model', '')}")
    if re.search(r"\blego\b", label):
        return "building_sets"
    if re.search(r"\b(die ?cast|scale model car|model car|bburago)\b", label):
        return "model_cars"
    if re.search(r"\b(guitar|piano|synthesizer|musical keyboard|digital keyboard|casio (?:ctk|ct|wk))\b", label):
        return "instruments"
    return DEPARTMENTS.get(item["category"], item["category"])


def set_number(item: dict) -> str:
    match = re.search(r"\b\d{5,7}\b", f"{item.get('brand_model', '')} {item['name']}")
    return match[0] if match else ""


def model_scale(item: dict) -> re.Match[str] | None:
    return MODEL_SCALE.search(f"{item['name']} {item.get('brand_model', '')}")


def required_details(item: dict, department: str) -> str:
    if department == "building_sets" and not set_number(item):
        return "Confirm the set number before pricing."
    if department == "model_cars" and (not item.get("brand_model") or not model_scale(item)):
        return "Confirm the model and scale before pricing."
    return ""


def search_terms(item: dict, department: str) -> str:
    model = item.get("brand_model", "")
    if department == "building_sets":
        return set_number(item)
    if department == "model_cars" or (department == "instruments" and model):
        return model
    return item["name"]


def whole_set_listing(title: str) -> bool:
    return not (ACCESSORY_OR_PACK.search(title) or SET_PART.search(title) or BACKORDER.search(title))


def title_matches(item: dict, title: str, *identifiers: str) -> bool:
    name = words(item["name"])
    department = department_for(item)
    checked_title = title
    if department in {"building_sets", "model_cars"}:
        checked_title = re.sub(r"\bcollect(?:ible|able)s?\b", "", title, flags=re.I)
    if not name or SPECIAL_COPY.search(checked_title):
        return False
    if item["category"] != "book":
        listing = set(words(title).split())
        if department in {"building_sets", "model_cars"} and ACCESSORY_OR_PACK.search(title):
            return False
        if department == "building_sets":
            identity = set(words(" ".join((title, *identifiers))).split())
            return whole_set_listing(title) and {"lego", set_number(item)}.issubset(identity)
        if department == "model_cars":
            expected = model_scale(item)
            return bool(expected and expected[1] in MODEL_SCALE.findall(title)
                        and set(words(item.get("brand_model", "")).split()).issubset(listing))
        return set(name.split()).issubset(listing)
    if re.search(r"\b(e-?book|kindle|audiobook|summary|abridged|box ?set|bundle|study guide|workbook)\b", title, re.I):
        return False
    work = re.split(r"\s+(?:by |\(|\[|\||[-–—] )", title, maxsplit=1, flags=re.I)[0]
    return name == words(title) or name == words(work)


def matches_details(item: dict, product: dict) -> bool:
    evidence = words(" ".join([
        product["title"], product["handle"], product.get("vendor") or "",
        product.get("description") or "", *product.get("tags", []),
    ])).split()
    fields = ("author", "edition", "brand_model")
    if department_for(item) in {"building_sets", "model_cars"}:
        fields = ("author", "edition")  # The title already matched the set or the model and scale.
    for field in fields:
        expected = words(item.get(field, "")).split()
        if field == "author":
            expected = [part for part in expected if len(part) > 1]
        if not set(expected).issubset(evidence):
            return False
    return True


def condition(store: str, product: dict, variant: dict) -> str:
    label = words(variant["title"])
    if store == "atlbrick.com":
        return "New" if label == "new sealed" else ""
    if store.startswith("www.worldofbooks.com"):
        if "new" in label.split():
            return "New"
        if "good" in label.split():
            return "Used, very good" if "very good" in label else "Used, good"
        return ""
    tags = {words(tag) for tag in product.get("tags", [])}
    if store == "booksandyou.in":
        label = words(product["title"])
        if label.endswith(" p") or {"preloved", "pre loved"} & tags:
            return "Used, preloved"
        return "New" if {"new", "brand new"} & tags else ""
    if "gently used" in tags:
        return "Used, gently used"
    if store == "kitabay.com" and "new" not in tags:
        return ""
    condition_text = " ".join([label, words(product["title"]), *tags])
    if re.search(r"\b(used|refurbished|damaged|pre ?owned|pre ?loved)\b", condition_text):
        return ""
    return "New"


async def fetch_json(client, url: str, params=None, *, report_http_error=False) -> dict:
    try:
        response = await client.get(url, params=params)
        response.raise_for_status()
        result = response.json()
        return result if isinstance(result, dict) else {}
    except httpx.HTTPError:
        if report_http_error:
            raise
        return {}
    except ValueError:
        return {}


def available_offers(store: str, page: str, product: dict, item: dict):
    building_set = department_for(item) == "building_sets"
    for variant in product["variants"]:
        if not variant.get("available") or not variant.get("requires_shipping"):
            continue
        if building_set:
            label = " ".join([product["title"], variant["title"], *product.get("tags", [])])
            sku = variant.get("sku") or ""
            identifiers = (product["handle"], product.get("vendor") or "", sku, "LEGO" if store == "lego.in" else "")
            if (BACKORDER.search(label) or variant.get("inventory_policy") == "continue"
                    or not title_matches(item, product["title"], *identifiers)):
                continue
        state = condition(store, product, variant)
        if not state or type(variant["price"]) is not int or variant["price"] <= 0:
            continue
        yield {
            "amount": variant["price"] / 100,
            "source": store.split("/")[0],
            "url": f"{page}?variant={variant['id']}",
            "listing": product["title"],
            "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "condition_assumed": state,
        }


async def store_offers(client, store: str, item: dict, query=None) -> list[dict]:
    base = f"https://{store}"
    results = await fetch_json(client, base + "/search/suggest.json", {
        "q": query or search_terms(item, department_for(item)), "resources[type]": "product", "resources[limit]": 10,
        "resources[options][unavailable_products]": "hide",
    }, report_http_error=True)
    offers = []
    handles = {}
    building_set = department_for(item) == "building_sets"
    for suggestion in results.get("resources", {}).get("results", {}).get("products", []):
        handle, title = suggestion["handle"], suggestion["title"]
        match = title_matches(item, title, handle, suggestion.get("vendor") or "")
        if not suggestion.get("available") or not (match or building_set and whole_set_listing(title)):
            continue
        if re.fullmatch(r"[\w®-]+", handle):
            handles.setdefault(handle, match)
    for handle in sorted(handles, key=handles.get, reverse=True)[:3]:
        page = f"{base}/products/{quote_url(handle)}"
        product = await fetch_json(client, page + ".js")
        if (product.get("handle") == handle and (building_set or title_matches(item, product["title"]))
                and matches_details(item, product)):
            offers.extend(available_offers(store, page, product, item))
    return offers


def plain_words(text: str) -> str:
    letters = unicodedata.normalize("NFKD", text)
    return words("".join(letter for letter in letters if not unicodedata.combining(letter)))


def offer_record(url, title, amount, state):
    return {"amount": amount, "source": url.split("/", 3)[2], "url": url, "listing": title,
            "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"), "condition_assumed": state}


def bookswagon_product(page, url):
    isbn = url.rstrip("/").rsplit("/", 1)[-1]
    details = next((book for book in bookswagon_entries(page, "book")
                    if book.get("iSBN13") == isbn), None)
    if not details or not details.get("isInStock") or details.get("binding", "").casefold() not in PRINT_BINDINGS:
        return None
    product = next((entry for entry in structured_products(page) if entry.get("sku") == isbn), {})
    offer = product.get("offers")
    if not isinstance(offer, dict) or not (
        offer.get("priceCurrency") == "INR" and offer.get("availability") == "https://schema.org/InStock"
        and offer.get("itemCondition") == "https://schema.org/NewCondition"
    ):
        return None
    try:
        amount = float(offer["price"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(amount) or amount <= 0:
        return None
    title = details["productTitle"].strip()
    names = " ".join(details.get(f"authorName{i}") or "" for i in range(1, 6))
    return details, names, offer_record(url, title, amount, "New")


async def bookswagon_catalogue(client, item, query=None):
    title = plain_words(query or item["name"]).split()
    if not title:
        return []
    if len(title) == 1 and not query:
        title.extend(plain_words(item.get("author", "")).split())
    search = quote_url("-".join(title))
    base = f"https://{BOOKSWAGON}"
    try:
        results = await client.get(f"{base}/in/search-books/{search}")
        results.raise_for_status()
    except httpx.HTTPError:
        return []
    pages = []
    for book in bookswagon_entries(results.text, "initialBooks"):
        if (title_matches(item, book.get("product_Title", "").strip())
                and book.get("availability", "").casefold() == "available"
                and book.get("binding", "").casefold() in PRINT_BINDINGS):
            path = f"/book/{book.get('product_TitleURl', '')}/{book.get('iSBN13', '')}"
            if BOOKSWAGON_PRODUCT.fullmatch(path):
                pages.append((bookswagon_author_matches(item, book.get("authorName1") or ""), base + path))
    pages.sort(key=lambda candidate: candidate[0], reverse=True)
    return list(dict.fromkeys(page for _, page in pages))[:3]


def bookswagon_author_matches(item, author):
    expected = plain_words(item.get("author", ""))
    if expected in {"unknown", "unreadable"}:
        return True
    return {part for part in expected.split() if len(part) > 1 and part != "and"}.issubset(plain_words(author).split())


def bookswagon_matches(item, details, author, offer):
    if item["category"] != "book" or not title_matches(item, offer["listing"]):
        return False
    edition = plain_words(item.get("edition", ""))
    print_details = plain_words(f"{offer['listing']} {details.get('binding', '')} {details.get('edition') or ''}")
    return bookswagon_author_matches(item, author) and (not edition or edition in print_details)


async def bookswagon_offers(client, item, query=None):
    offers = []
    for page in await bookswagon_catalogue(client, item, query):
        try:
            response = await client.get(page, follow_redirects=False)
            result = bookswagon_product(response.text, page) if response.is_success else None
        except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
            continue
        if result and bookswagon_matches(item, *result):
            offers.append(result[2])
    return offers


def missing_prices(pending):
    return [(item, quote) for item, quote in pending if not quote["needs_appraisal"]
            and (not quote["replacement_cost"] or (item["category"] == "book" and not quote["used_value"]))]


async def alternate_queries(items, stats):
    key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    if not key:
        return {}
    capacity = asyncio.Semaphore(3)
    queries = {}

    async def suggest(batch, gemini):
        async with capacity:
            if stats.get("query_model_unavailable"):
                return
            data = [{key: item[key] for key in ("category", "name", "author", "edition", "brand_model")
                     if item.get(key)} for item in batch]
            try:
                rows, usage = await suggest_queries(gemini, data)
            except (errors.APIError, httpx.HTTPError, TimeoutError) as exc:
                stats["query_model_unavailable"] = getattr(exc, "code", None) or type(exc).__name__
                return
            stats["query_model_requests"] = stats.get("query_model_requests", 0) + 1
            if usage:
                stats["input_tokens"] += usage.prompt_token_count or 0
                stats["output_tokens"] += (usage.candidates_token_count or 0) + (usage.thoughts_token_count or 0)
            for index, query in rows.items():
                item = batch[index]
                if words(query) != words(search_terms(item, department_for(item))):
                    queries[item["id"]] = query

    try:
        async with asyncio.timeout(35), genai.Client(vertexai=False, api_key=key).aio as gemini:
            await asyncio.gather(*(suggest(items[i:i + 6], gemini) for i in range(0, len(items), 6)))
    except TimeoutError:
        stats["query_model_unavailable"] = "TimeoutError"
    return queries


async def find_missing_prices(client, pending, country, currency, stats):
    source = MARKETS[country]["currency"]
    rate = await exchange_rate(client, source, currency)
    if rate is None:
        return
    queries = await alternate_queries([item for item, _ in pending], stats)
    extra_book_stores = MORE_BOOK_STORES.get(country, ())
    capacity = asyncio.Semaphore(6)
    carts = {}

    async def shopify_offers(store, item, query):
        if store == LOVE_READING:
            return await love_reading_offers(client, item, query)
        if store not in carts:
            carts[store] = asyncio.create_task(fetch_json(client, f"https://{store}/cart.js"))
        if (await carts[store]).get("currency") != source:
            return []
        stats["searches"] += 1
        return await store_offers(client, store, item, query)

    async def lookup(item, quote):
        query = queries.get(item["id"])
        stores = list(stores_for(item, country)) if query else []
        if item["category"] == "book":
            stores.extend(extra_book_stores)
        offers = []
        async with capacity:
            for store in dict.fromkeys(stores):
                try:
                    offers.extend(await shopify_offers(store, item, query))
                except (httpx.HTTPError, KeyError, TypeError, ValueError, AttributeError):
                    continue
            if country == "IN" and item["category"] == "book" and not quote["replacement_cost"]:
                stats["searches"] += 1
                listings = await bookswagon_offers(client, item)
                if not listings and query:
                    stats["searches"] += 1
                    listings = await bookswagon_offers(client, item, query)
                offers.extend(listings)
        select_offers(item, quote, [dict(offer, found_via="retailer_catalogue") for offer in offers],
                      country, currency, rate)

    await asyncio.gather(*(lookup(item, quote) for item, quote in pending))


def love_reading_offer(item: dict, url: str, page_html: str) -> dict | None:
    for script in re.findall(r'<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                             page_html, re.I | re.S):
        try:
            data = json.loads(script)
        except ValueError:
            continue
        if not isinstance(data, dict):
            continue
        for book in data.get("@graph", [data]):
            if not isinstance(book, dict) or book.get("@type") != "Book":
                continue
            title = book.get("name", "")
            binding = book.get("bookFormat", "")
            author = book.get("author")
            authors = author if isinstance(author, list) else [author]
            byline = " ".join(person.get("name", "") for person in authors if isinstance(person, dict))
            expected = set(plain_words(item.get("author", "")).split())
            offer = book.get("offers")
            if not (title_matches(item, title) and expected.issubset(plain_words(byline).split())
                    and binding.casefold().rsplit("/", 1)[-1] in {"paperback", "hardback", "hardcover"}
                    and isinstance(offer, dict) and offer.get("priceCurrency") == "GBP"
                    and offer.get("availability") == "https://schema.org/InStock"
                    and offer.get("itemCondition", "https://schema.org/NewCondition") == "https://schema.org/NewCondition"):
                continue
            edition = words(item.get("edition", ""))
            if edition and edition not in words(f"{title} {binding} {book.get('bookEdition', '')}"):
                continue
            try:
                amount = float(offer["price"])
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(amount) and amount > 0:
                return {"amount": amount, "source": LOVE_READING, "url": url, "listing": title,
                        "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"), "condition_assumed": "New"}
    return None


async def love_reading_offers(client, item: dict, query=None) -> list[dict]:
    base = f"https://{LOVE_READING}"
    query = query or " ".join(part for part in (item["name"], item.get("author")) if part)
    response = await client.get(base + "/search", params={"s": query})
    response.raise_for_status()
    paths = re.findall(r'href=["\'](?:https://www\.lovereading\.co\.uk)?(/book/\d{13}/isbn/[\w-]+\.html)["\']',
                       response.text, re.I)
    title = plain_words(item["name"]).replace(" ", "")
    candidates = [path for path in dict.fromkeys(paths)
                  if title in plain_words(path.rsplit("/", 1)[-1]).replace(" ", "")]
    for path in candidates[:4]:
        url = base + path
        page = await client.get(url)
        if page.is_success and (offer := love_reading_offer(item, url, page.text)):
            return [offer]
    return []


async def exchange_rate(client, source: str, currency: str) -> dict | None:
    if source == currency:
        return {}
    url = f"https://api.frankfurter.dev/v2/rate/{source}/{currency}"
    rate = await fetch_json(client, url)
    if rate.get("base") != source or rate.get("quote") != currency:
        return None
    value = rate.get("rate")
    day = rate.get("date", "")
    if not isinstance(value, (int, float)) or not 0 < value < 1e9 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
        return None
    return {"exchange_rate": value, "rate_date": day, "rate_url": f"{url}?date={day}"}


def convert(offer: dict, market: str, currency: str, rate: dict) -> dict:
    result = dict(offer, country=market, currency=currency, converted=bool(rate))
    if rate:
        amount = Decimal(str(offer["amount"])) * Decimal(str(rate["exchange_rate"]))
        result.update(rate, original_currency=MARKETS[market]["currency"],
                      original_amount=offer["amount"], amount=float(round(amount, 2)))
    return result


def select_offers(item: dict, quote: dict, offers: list[dict], market: str, currency: str, rate: dict):
    offers.sort(key=lambda offer: offer["amount"])
    new = [offer for offer in offers if offer["condition_assumed"] == "New"]
    used = [offer for offer in offers if offer["condition_assumed"].startswith("Used")]
    if item["category"] == "book":
        for field, choices in (("replacement_cost", new), ("used_value", used)):
            if quote[field] or not choices:
                continue
            if choices[0]["amount"] >= MARKETS[market]["book_limit"]:
                quote.update(replacement_cost=None, used_value=None, needs_appraisal=True,
                             reason="High-value book. Request a human appraisal.")
                return
            quote[field] = convert(choices[0], market, currency, rate)
        return
    if not new or (not item.get("brand_model") and len({offer["url"].split("?")[0] for offer in new}) < 2):
        return
    low = convert(new[0], market, currency, rate)
    high = convert(new[0] if item.get("brand_model") else new[-1], market, currency, rate)
    low.update(low=low.pop("amount"), high=high["amount"], high_url=high["url"],
               high_source=high["source"], high_listing=high["listing"], high_retrieved_at=high["retrieved_at"])
    if rate:
        low["high_original_amount"] = high["original_amount"]
    quote["replacement_cost"] = low


def stores_for(item: dict, market: str) -> list[str]:
    return MARKETS[market].get(department_for(item), [])


async def price_market(client, pending: list[tuple], market: str, currency: str, stats: dict):
    stores = sorted({store for item, quote in pending for store in stores_for(item, market)})
    if not stores:
        return
    source = MARKETS[market]["currency"]
    rate = await exchange_rate(client, source, currency)
    if rate is None:
        return
    shopify = [store for store in stores if store != LOVE_READING]
    carts = await asyncio.gather(*(fetch_json(client, f"https://{store}/cart.js") for store in shopify))
    verified = {store for store, cart in zip(shopify, carts) if cart.get("currency") == source}
    if LOVE_READING in stores:
        verified.add(LOVE_READING)  # Each offer includes its own currency.
    unavailable = set()
    capacity = asyncio.Semaphore(5)

    async def lookup(item, quote):
        async with capacity:
            offers = []
            for store in stores_for(item, market):
                if store in verified and store not in unavailable:
                    stats["searches"] += 1
                    try:
                        if store == LOVE_READING:
                            offers.extend(await love_reading_offers(client, item))
                        else:
                            offers.extend(await store_offers(client, store, item))
                    except httpx.HTTPError:
                        unavailable.add(store)
                    except (KeyError, TypeError, ValueError, AttributeError):
                        continue
            select_offers(item, quote, offers, market, currency, rate)

    await asyncio.gather(*(lookup(item, quote) for item, quote in pending))
    if unavailable:
        stats.setdefault("unavailable_stores", []).extend(sorted(unavailable))


async def price_inventory(items: list[dict], country: str, currency: str, *, timeout_s=180, allow_fallback=True) -> dict:
    started = time.monotonic()
    stats = {"quotes": {}, "searches": 0, "input_tokens": 0, "output_tokens": 0}
    pending = {}
    for item in items:
        appraisal = appraisal_reason(item)
        reason = appraisal or required_details(item, department_for(item))
        quote = {"replacement_cost": None, "used_value": None, "needs_appraisal": bool(appraisal), "reason": reason}
        if not reason and is_game_media(item):
            quote["reason"] = "Verify the game's title, platform and contents, then check a game retailer."
        elif not reason and not item["name"].strip():
            quote["reason"] = "Unidentified book."
        elif not reason:
            key = tuple(item.get(field) for field in ("category", "name", "author", "edition", "brand_model"))
            _, quote = pending.setdefault(key, (item, quote))
        stats["quotes"][item["id"]] = quote

    fallback = "GB" if country == "US" else "US"
    markets = (country, fallback) if allow_fallback else (country,)
    try:
        async with asyncio.timeout(timeout_s), httpx.AsyncClient(timeout=6) as client:
            for market in markets:
                if market not in MARKETS:
                    continue
                await price_market(client, missing_prices(pending.values()), market, currency, stats)
                missing = missing_prices(pending.values())
                if market == country and missing:
                    await find_missing_prices(client, missing, country, currency, stats)
    except TimeoutError:
        stats["timed_out"] = True

    for item, quote in pending.values():
        if quote["needs_appraisal"]:
            continue
        reasons = []
        if not quote["replacement_cost"]:
            reasons.append("No verified replacement price.")
        if item["category"] == "book" and not quote["used_value"]:
            reasons.append("No verified used price.")
        if quote["replacement_cost"] and quote["used_value"]:
            if quote["used_value"]["amount"] > quote["replacement_cost"]["amount"]:
                reasons.append("Used asking price exceeds replacement cost.")
        if any(price and price["country"] != country for price in (quote["replacement_cost"], quote["used_value"])):
            reasons.append("Check foreign-market comparison.")
        quote["reason"] = " ".join(reasons)
    stats["elapsed_s"] = round(time.monotonic() - started, 3)
    return stats
