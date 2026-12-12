import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from google.genai import errors
import httpx

from packet import lookup_prices, read_json
from pricing import (bookswagon_product, find_missing_prices, price_inventory, price_market,
                     store_offers, stores_for, title_matches)
from retail_search import suggest_queries


BOOK_PAGE = "https://www.bookswagon.com/book/salt-sea-ruta-sepetys/9780141347400"


def bookswagon_page(currency="INR", binding="Paperback", stock=1):
    book = {"iSBN13": "9780141347400", "productTitle": "Salt to the Sea", "authorName1": "Ruta Sepetys",
            "binding": binding, "isInStock": stock}
    product = {"@type": "Product", "sku": book["iSBN13"],
               "offers": {"price": 354, "priceCurrency": currency, "itemCondition": "https://schema.org/NewCondition",
                          "availability": "https://schema.org/InStock"}}
    payload = json.dumps([1, json.dumps({"book": book})])
    return (f"<script>self.__next_f.push({payload})</script>"
            f'<script type="application/ld+json">{json.dumps(product)}</script>')


class PriceLookupTest(unittest.IsolatedAsyncioTestCase):
    async def test_query_suggestions_return_only_search_terms_for_known_rows(self):
        response = SimpleNamespace(text=json.dumps([
            {"index": 0, "query": "Salt to the Sea Ruta Sepetys"},
            {"index": 1, "query": "https://example.test/book"},
            {"index": 3, "query": "Another title"},
        ]), usage_metadata=None)
        gemini = SimpleNamespace(models=SimpleNamespace(generate_content=AsyncMock(return_value=response)))
        queries, _ = await suggest_queries(gemini, [{"name": "Salt to the Sea"}, {"name": "Test"}])
        self.assertEqual(queries, {0: "Salt to the Sea Ruta Sepetys"})

    async def test_suggested_search_for_an_instrument_uses_the_verified_seller_price(self):
        item = {"id": "keyboard", "category": "electronics", "name": "keyboard", "brand_model": "Casio CTK-7300IN"}
        quote = {"replacement_cost": None, "used_value": None, "needs_appraisal": False}

        def retailer(request):
            self.assertEqual(request.url.host, "www.bajaao.com")
            if request.url.path == "/cart.js":
                return httpx.Response(200, json={"currency": "INR"})
            if request.url.path == "/search/suggest.json":
                self.assertEqual(request.url.params["q"], "Casio CTK 7300IN musical keyboard")
                return httpx.Response(200, json={"resources": {"results": {"products": [
                    {"available": True, "title": "Casio CTK-7300IN Keyboard", "handle": "casio-ctk-7300in"}
                ]}}})
            return httpx.Response(200, json={"handle": "casio-ctk-7300in", "title": "Casio CTK-7300IN Keyboard",
                                             "variants": [{"id": 1, "title": "Default", "price": 2400000,
                                                           "available": True, "requires_shipping": True}]})

        stats = {"searches": 0}
        async with httpx.AsyncClient(transport=httpx.MockTransport(retailer)) as client:
            with patch("pricing.alternate_queries", return_value={item["id"]: "Casio CTK 7300IN musical keyboard"}):
                await find_missing_prices(client, [(item, quote)], "IN", "INR", stats)
        self.assertEqual(quote["replacement_cost"]["low"], 24000)
        self.assertEqual(quote["replacement_cost"]["source"], "www.bajaao.com")

    async def test_quota_failure_uses_the_verified_indian_catalogue(self):
        item = {"id": "book", "category": "book", "name": "Salt to the Sea", "author": "Ruta Sepetys"}
        quote = {"replacement_cost": None, "used_value": None, "needs_appraisal": False}

        def retailer(request):
            if request.url.host == "booksandyou.in":
                return httpx.Response(503)
            if request.url.path.startswith("/in/search-books/"):
                result = {"product_Title": item["name"], "product_TitleURl": "salt-sea-ruta-sepetys",
                          "iSBN13": "9780141347400", "binding": "Paperback", "availability": "Available",
                          "authorName1": item["author"]}
                payload = json.dumps([1, json.dumps({"initialBooks": [result]})])
                return httpx.Response(200, text=f"<script>self.__next_f.push({payload})</script>")
            self.assertEqual(str(request.url), BOOK_PAGE)
            return httpx.Response(200, text=bookswagon_page())

        @asynccontextmanager
        async def model():
            yield None

        stats = {"searches": 0, "input_tokens": 0, "output_tokens": 0}
        quota = errors.ClientError(429, {"error": {"message": "Quota exceeded"}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(retailer)) as client:
            with (patch.dict("os.environ", {"GOOGLE_API_KEY": "test"}),
                  patch("pricing.genai.Client", return_value=SimpleNamespace(aio=model())),
                  patch("pricing.suggest_queries", side_effect=quota)):
                await find_missing_prices(client, [(item, quote)], "IN", "INR", stats)
        self.assertEqual(stats["query_model_unavailable"], 429)
        self.assertEqual(quote["replacement_cost"]["found_via"], "retailer_catalogue")
        self.assertEqual(quote["replacement_cost"]["amount"], 354)
        self.assertIsNone(quote["used_value"])

    def test_catalogue_verification_requires_currency_stock_and_print_binding(self):
        for page in (bookswagon_page(currency="USD"), bookswagon_page(binding="eBook"), bookswagon_page(stock=0)):
            self.assertIsNone(bookswagon_product(page, BOOK_PAGE))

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

    async def test_lego_sku_resolves_a_listing_with_no_set_number_in_its_title(self):
        item = {"id": "lego", "category": "other", "name": "LEGO building set", "brand_model": "12345"}
        product = {"handle": "racing-car-lego®-set", "title": "Racing Car Collectible Display Model", "vendor": "LEGO",
                   "variants": [
                       {"id": 1, "title": "Default Title", "price": 499900, "sku": "12345", "available": True,
                        "requires_shipping": True},
                       {"id": 2, "title": "Alternate model", "price": 9900, "sku": "12346", "available": True,
                        "requires_shipping": True},
                       {"id": 3, "title": "Back-order", "price": 9900, "sku": "12345", "available": True,
                        "requires_shipping": True},
                   ]}

        def retailer(request):
            if request.url.path == "/search/suggest.json":
                self.assertEqual(request.url.params["q"], "12345")
                return httpx.Response(200, json={"resources": {"results": {"products": [
                    {"handle": "empty-box-12345", "title": "LEGO Racing Car Empty Box 12345", "available": True},
                    {"handle": product["handle"], "title": product["title"], "available": True},
                ]}}})
            self.assertEqual(request.url.path, "/products/racing-car-lego®-set.js")
            return httpx.Response(200, json=product)

        async with httpx.AsyncClient(transport=httpx.MockTransport(retailer)) as client:
            offers = await store_offers(client, "jaimantoys.com", item)
        self.assertEqual([offer["amount"] for offer in offers], [4999])
        self.assertTrue(offers[0]["url"].endswith("?variant=1"))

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
