"""Litres public Foundation search and art metadata, with HTML card fallback."""

import re
from time import monotonic
from urllib.parse import urljoin, urlsplit

from .base import ConnectorCardResult
from .dns import _Listing, _count, _price, _rating, _text
from .retail import RetailStorefront
from .wildberries import fetch_json, mapping, rows


_API = "https://api.litres.ru/foundation/api"


def _author(person):
    return _text(person.get("full_name") or person.get("name")) or " ".join(
        part for key in ("first_name", "middle_name", "last_name") if (part := _text(person.get(key)))
    )


class LitresConnector(RetailStorefront):
    name, domain = "litres", "litres.ru"
    origin = "https://www.litres.ru"
    product_path = r"/(?:book|audiobook)/.+"
    link_selector = 'a[href*="/book/"], a[href*="/audiobook/"]'
    tile_selector = "article, .book-card"
    author_selectors = ('[itemprop="author"]',)

    def _listing(self, item, card_url=None):
        title = _text(item.get("title"))
        url = card_url or self._product_url(_text(item.get("url")))
        prices = mapping(item.get("prices"))
        if not title or not url or (_text(prices.get("currency")) or "").upper() != "RUB":
            return None
        price = _price(prices.get("final_price"))
        old = _price(prices.get("full_price"))
        authors = ", ".join(dict.fromkeys(
            name for person in rows(item.get("persons")) if person.get("role") == "author"
            and (name := _author(person))
        ))
        rating = mapping(item.get("rating"))
        cover = _text(item.get("cover_url"))
        try:
            image = urljoin(self.origin, cover) if cover else None
        except ValueError:
            image = None
        available = item.get("available")
        if available is None:
            available = item.get("is_available_with_subscription") is True or price is not None
        return _Listing(
            url, title, price=price, original_price=old if old and price and old > price else None,
            sku=_text(item.get("id")), image_url=image, rating=_rating(rating.get("rated_avg")),
            reviews_count=_count(rating.get("rated_total_count")), brand=authors or None,
            specifications={"author": authors} if authors else {},
            availability="in_stock" if available is True else "out_of_stock",
        )

    async def search(self, query, *, model=None, limit=12, city=None):
        started = monotonic()
        data, status, error = await fetch_json(
            self.transport, f"{_API}/search", timeout=8,
            params={"q": query, "limit": min(20, max(limit, 10)), "types": ["text_book", "audiobook"]},
        )
        items = mapping(mapping(data).get("payload")).get("data")
        if not error and not isinstance(items, list):
            error = "invalid_search_payload"
        listings = [
            listing for entry in rows(items) if entry.get("type") in ("text_book", "audiobook")
            and (listing := self._listing(mapping(entry.get("instance"))))
        ]
        return self._search_result(started, model=model, limit=limit, listings=listings, status=status, error=error)

    async def get_card(self, url_or_sku, *, model=None):
        url = self._card_url(url_or_sku)
        if not url:
            return ConnectorCardResult(error="invalid_product_url")
        if match := re.search(r"(?:-|/)(\d+)/?$", urlsplit(url).path):
            data, status, error = await fetch_json(self.transport, f"{_API}/arts/{match[1]}", timeout=8)
            if error in {"source_policy_denied", "ssrf_blocked"}:
                return ConnectorCardResult(error=error)
            payload = mapping(mapping(data).get("payload"))
            item = mapping(payload.get("data")) or mapping(payload.get("art")) or payload
            item = mapping(item.get("instance")) or item
            if _text(item.get("id")) in (None, match[1]) and (listing := self._listing(item, url)):
                return self._card_result([listing], model, status)
        return await super().get_card(url, model=model)
