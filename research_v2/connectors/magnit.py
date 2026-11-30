"""Magnit catalog cards from webgate data and public storefront markup."""

import re
from urllib.parse import urlsplit

from .dns import _captured, _price, _text
from .groceries import GroceryStorefront, catalog_objects, first, priced_listing


class MagnitConnector(GroceryStorefront):
    name, domain = "magnit", "magnit.ru"
    origin = "https://magnit.ru"
    product_path = r"/product/\d+(?:-[^/]+)?/?"
    search_path, search_parameter = "/search", "term"
    link_selector = 'a[href*="/product/"]'
    tile_selector = 'article, [class*="product-card"], [data-testid*="product-card"]'
    search_options = {
        "wait_selector": link_selector, "wait_for_challenge": False,
        "capture_json_patterns": ["webgate/v2/goods/search", "webgate/v1/goods", "webgate/v2/goods"],
    }
    card_options = {**search_options, "wait_selector": "h1"}

    @staticmethod
    def _sku(url):
        match = re.match(r"/product/(\d+)", urlsplit(url).path)
        return match[1] if match else None

    def _same_card(self, url, card_url):
        return self._sku(url) == self._sku(card_url)

    def _listing_key(self, url):
        return self._sku(url)

    def _structured(self, soup, capture, card_url):
        urls = {}
        for anchor in soup.select(self.link_selector):
            if url := self._product_url(anchor.get("href")):
                urls.setdefault(self._sku(url), url)
        for pattern in ("webgate/v1/goods", "webgate/v2/goods"):
            for data in _captured(capture, pattern):
                yield from self._listings(data, urls)
        yield from super()._structured(soup, capture, card_url)

    def _listings(self, data, urls):
        for item in catalog_objects(data):
            sku = _text(first(item, "id", "productId"))
            price = _price(item.get("price"))
            if not (sku and sku.isdecimal() and price is not None):
                continue
            promotion = item.get("promotion")
            old = _price(promotion.get("oldPrice")) if isinstance(promotion, dict) else None
            listing = priced_listing({
                **item, "url": urls.get(sku) or "/product/" + sku,
                "price": price / 100, "oldPrice": old / 100 if old is not None else None,
            }, origin=self.origin, path="/product/")
            if listing:
                yield listing

    def _dom_details(self, node, listing, *, is_card):
        super()._dom_details(node, listing, is_card=is_card)
        listing.sku = self._sku(listing.url)
