import asyncio
import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from packet import lookup_prices, read_json
import httpx

from pricing import price_inventory, price_market, stores_for, title_matches


class PriceLookupTest(unittest.IsolatedAsyncioTestCase):
    async def test_uk_comparison_can_price_a_book_when_world_of_books_is_rate_limited(self):
        item = {"id": "book", "category": "book", "name": "Wuthering Heights", "author": "Emily Brontë"}
        quote = {"replacement_cost": None, "used_value": None}
        book = {"@type": "Book", "name": item["name"], "author": {"name": "Emily Bronte"},
                "bookFormat": "Paperback", "offers": {"price": "7.25", "priceCurrency": "GBP",
                                                       "availability": "https://schema.org/InStock"}}

        def retailer(request):
            if request.url.path.endswith("cart.js"):
                return httpx.Response(200, json={"currency": "GBP"})
            if request.url.path.endswith("suggest.json"):
                return httpx.Response(429)
            if request.url.path == "/search":
                return httpx.Response(200, text='<a href="/book/9780000000000/isbn/Wuthering-Heights.html">Title</a>')
            return httpx.Response(200, text=f'<script type="application/ld+json">{json.dumps(book)}</script>')

        stats = {"searches": 0}
        async with httpx.AsyncClient(transport=httpx.MockTransport(retailer)) as client:
            await price_market(client, [(item, quote)], "GB", "GBP", stats)
            book["offers"]["priceCurrency"] = "USD"
            wrong_currency = {"replacement_cost": None, "used_value": None}
            await price_market(client, [(item, wrong_currency)], "GB", "GBP", {"searches": 0})
        self.assertEqual(quote["replacement_cost"]["amount"], 7.25)
        self.assertEqual(quote["replacement_cost"]["currency"], "GBP")
        self.assertIsNone(quote["used_value"])
        self.assertIsNone(wrong_currency["replacement_cost"])
        self.assertEqual(stats["unavailable_stores"], ["www.worldofbooks.com/en-gb"])

    async def test_room_lookup_uses_the_set_number_and_model_scale(self):
        lego = {"id": "set", "category": "other", "name": "LEGO Technic box", "brand_model": "12345 Sports Car"}
        model = {"id": "car", "category": "other", "name": "diecast model car", "brand_model": "Bburago W16 1:64 #12"}
        self.assertTrue(stores_for(lego, "IN"))
        self.assertTrue(stores_for(model, "IN"))
        self.assertTrue(title_matches(lego, "LEGO Technic 12345 Race Car"))
        self.assertFalse(title_matches(lego, "Light kit for LEGO 12345"))
        self.assertFalse(title_matches(lego, "LEGO Technic 12346 Sports Car"))
        self.assertTrue(title_matches(model, "Bburago W16 1:64 model No.12"))
        self.assertFalse(title_matches(model, "Bburago W16 1:43 model No.12"))
        self.assertFalse(title_matches(model, "Bburago W16 1:64 Twin Pack No.12"))
        incomplete = {**model, "brand_model": "Bburago W16"}
        result = await price_inventory([incomplete], "IN", "INR")
        self.assertIn("Confirm the model and scale", result["quotes"]["car"]["reason"])
        self.assertEqual(result["searches"], 0)

    async def test_concurrent_requests_share_the_market_lookup(self):
        manifest = {"sweep": {"country": "IN", "currency": "INR"}}
        started = asyncio.Event()
        finish = asyncio.Event()
        markets = []

        async def fake_prices(records, country, currency, *, allow_fallback):
            markets.append((country, currency, allow_fallback))
            started.set()
            await finish.wait()
            return {"quotes": {}, "elapsed_s": 1}

        with TemporaryDirectory() as root:
            directory = Path(root)
            with (patch("packet.load_manifest", return_value=manifest),
                  patch("packet.list_items", return_value=[]),
                  patch("packet.price_inventory", fake_prices)):
                first = asyncio.create_task(lookup_prices(directory))
                await started.wait()
                second = asyncio.create_task(lookup_prices(directory))
                await asyncio.sleep(0)
                finish.set()
                await asyncio.gather(first, second)
                await lookup_prices(directory, compare=True)
            self.assertEqual(markets, [("IN", "INR", True), ("GB", "GBP", False)])
            self.assertEqual(read_json(directory / "prices.json")["currency"], "INR")
            self.assertEqual(read_json(directory / "comparison.json")["currency"], "GBP")
