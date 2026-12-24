"""Ютека regional pharmacy aggregation, availability and minimum retail price."""

import re
from time import monotonic
from urllib.parse import urlencode, urlsplit

from ..shopping import has_type
from .dns import _Listing, _dom_price, _json_script, _objects, _price, _rating, _rub, _text, _value
from .retail import RetailStorefront, labeled_value, minimum_price, review_count, visible_text
from .wildberries import rows


_CITIES = {
    "омск": "omsk", "omsk": "omsk", "москва": "", "moscow": "",
    "санкт-петербург": "spb", "спб": "spb", "spb": "spb",
    "новосибирск": "nsk", "novosibirsk": "nsk", "екатеринбург": "ekb", "ekaterinburg": "ekb",
    "казань": "kazan", "kazan": "kazan", "краснодар": "krasnodar", "krasnodar": "krasnodar",
    "нижний новгород": "nn", "самара": "samara", "samara": "samara",
    "челябинск": "chelyabinsk", "chelyabinsk": "chelyabinsk",
    "красноярск": "krasnoyarsk", "krasnoyarsk": "krasnoyarsk",
    "уфа": "ufa", "ufa": "ufa", "тюмень": "tyumen", "tyumen": "tyumen",
}


class UtekaConnector(RetailStorefront):
    name, domain = "uteka", "uteka.ru"
    origin = "https://uteka.ru"
    tile_selector = ".product-preview-detailed"
    rating_selectors = RetailStorefront.rating_selectors + ('[class*="rating"]',)
    brand_selectors = RetailStorefront.brand_selectors + ('[class*="manufacturer"]', '[class*="brand"]')

    def _search_url(self, query, city=None):
        prefix = _CITIES.get((city or "").strip().casefold())
        host = f"{prefix}.{self.domain}" if prefix else self.domain
        return f"https://{host}/search/?" + urlencode({"query": query})

    async def search(self, query, *, model=None, limit=12, city=None):
        started = monotonic()
        url = self._search_url(query, city)
        listings, status, error = await self._http_capture(url)
        # Connector instances are shared by concurrent requests for different cities.
        host = urlsplit(url).netloc
        for row in listings:
            row.url = urlsplit(row.url)._replace(netloc=host).geturl()
        return self._search_result(started, model=model, limit=limit, listings=listings, status=status, error=error)

    def _tile_nodes(self, soup):
        yield from super()._tile_nodes(soup)
        yield from self._single_product_tiles(soup, exclude="product-preview-detailed")

    def _tile_title(self, card, anchor):
        return _value(card, (self.link_selector,)) or super()._tile_title(card, anchor)

    def _current_dom_price(self, node):
        return minimum_price(node) or _dom_price(node, self.price_selectors)

    def _dom_details(self, node, listing, *, is_card):
        super()._dom_details(node, listing, is_card=is_card)
        text = visible_text(node)
        if match := re.search(r"\bВ наличии в \d[\d ]* аптек(?:ах|е|и)?\b", text, re.I):
            listing.specifications["availability_note"] = match[0]
            listing.availability = "in_stock" if re.search(r"[1-9]", match[0]) else "out_of_stock"
        if listing.rating is None and (match := re.search(r"(?<!\S)[0-5][.,]\d(?!\S)", text)):
            listing.rating = _rating(match[0])
        listing.reviews_count = review_count(text) or listing.reviews_count
        listing.brand = labeled_value(node, "Производитель") or labeled_value(node, "Бренд") or listing.brand

    def _structured(self, soup, capture, card_url):
        if card_url:
            for script in soup.select('script[type="application/ld+json"]'):
                for product in _objects(_json_script(script)):
                    if not has_type(product, "Product") or not (name := _text(product.get("name"))):
                        continue
                    for offer in rows(product.get("offers")):
                        if has_type(offer, "AggregateOffer") and _rub(_text(offer.get("priceCurrency"))):
                            if price := _price(offer.get("lowPrice")):
                                yield _Listing(_text(product.get("url")) or card_url, name, price=price)
        yield from super()._structured(soup, capture, card_url)
