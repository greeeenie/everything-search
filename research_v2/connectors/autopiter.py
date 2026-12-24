"""Autopiter article search and public stock quotations."""

import asyncio
import re
from time import monotonic
from urllib.parse import quote, unquote, urljoin, urlsplit

from .base import ConnectorCardResult
from .dns import _Listing, _image, _price, _text
from .retail import RetailStorefront, cheapest_by_url
from .wildberries import fetch_json, id_text, mapping, rows


def _part(value):
    return re.sub(r"[\s.-]", "", value).casefold()


class AutopiterConnector(RetailStorefront):
    name, domain = "autopiter", "autopiter.ru"
    origin = "https://autopiter.ru"
    product_path = r"/goods/[^/]+/[^/]+/id\d+/?"
    link_selector = 'a[href*="/goods/"]'
    tile_selector = "article, .product-card"

    async def _appraise(self, item_id, catalog):
        data, status, error = await fetch_json(
            self.transport, self.origin + "/api/api/appraise", timeout=8,
            params={"id": item_id, "searchType": "1"},
        )
        listings = []
        for offer in rows(mapping(mapping(data).get("data")).get("appriseInfo")):
            price = _price(offer.get("price"))
            quantity = _price(offer.get("quantity"))
            article = _text(offer.get("shortName") or offer.get("number") or catalog.get("number"))
            brand_path = _text(offer.get("catalogUrl") or catalog.get("catalogUrl"))
            article_id = id_text(offer.get("articleId")) or id_text(offer.get("id"))
            title = _text(offer.get("name") or catalog.get("name"))
            if not all((price, quantity, article, brand_path, article_id, title)):
                continue
            url = f"{self.origin}/goods/{quote(article, safe='')}/{quote(brand_path, safe='')}/id{article_id}"
            image = _image(offer.get("images") or catalog.get("images"))
            if image and image.startswith("/") and not image.startswith(("//", "/images/")):
                image = "/images" + image
            try:
                image = urljoin(self.origin, image) if image else None
            except ValueError:
                image = None
            specs = {"article": article, "quantity": str(quantity)}
            for key in ("deliveryDays", "region"):
                if value := _text(offer.get(key)):
                    specs[key] = value
            listings.append(_Listing(
                url, title, price=price, sku=article, image_url=image, availability="in_stock",
                brand=_text(offer.get("catalogName") or catalog.get("catalogName")),
                condition="used" if offer.get("isSecondHand") is True else "new", specifications=specs,
            ))
        return listings, status, error

    async def search(self, query, *, model=None, limit=12, city=None):
        started = monotonic()
        data, status, error = await fetch_json(
            self.transport, self.origin + "/api/api/searchdetails", timeout=8, params={"detailNumber": query},
        )
        catalogs = {}
        for item in rows(mapping(mapping(data).get("data")).get("catalogs")):
            if item_id := id_text(item.get("id")):
                catalogs.setdefault(item_id, item)
            if len(catalogs) == 3:
                break
        results = await asyncio.gather(*(self._appraise(key, item) for key, item in catalogs.items()))
        listings = cheapest_by_url(row for batch, _, _ in results for row in batch)
        listings.sort(key=lambda row: (_part(row.sku) != _part(query), row.price))
        failures = [code for _, _, code in results if code]
        if failures and len(failures) == len(results):
            error = failures[0]
        return self._search_result(
            started, model=model, limit=limit, listings=listings, status=status, error=error, warnings=failures,
        )

    async def get_card(self, url_or_sku, *, model=None):
        url = self._card_url(url_or_sku)
        if not url:
            return ConnectorCardResult(error="invalid_product_url")
        _, _, number, catalog, key = urlsplit(url).path.rstrip("/").split("/")
        item_id = key[2:]
        listings, status, error = await self._appraise(item_id, {
            "number": unquote(number), "catalogUrl": unquote(catalog),
        })
        if error in {"source_policy_denied", "ssrf_blocked"}:
            return ConnectorCardResult(error=error)
        matching = [row for row in listings if row.url.endswith("/id" + item_id)]
        if matching:
            return self._card_result([min(matching, key=lambda row: row.price)], model, status)
        return await super().get_card(url, model=model)
