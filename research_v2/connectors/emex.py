"""Emex part-number lookup and bounded manufacturer disambiguation."""

import asyncio
from time import monotonic
from urllib.parse import quote, unquote, urlsplit

from .base import ConnectorCardResult
from .dns import _Listing, _price, _rub, _text
from .groceries import first
from .retail import RetailStorefront, cheapest_by_url
from .wildberries import fetch_json, mapping, rows


def _is_rub_currency(value):
    text = _text(value)
    if not text:
        return True
    cleaned = text.strip().casefold().rstrip(".")
    return cleaned in {"rub", "rur", "₽", "руб"} or _rub(text)


def _price_rub(item):
    if not _is_rub_currency(first(item, "currency", "currencyCode", "priceCurrency")):
        return None
    for key in ("price", "bestPrice", "displayPrice"):
        raw = item.get(key)
        if isinstance(raw, dict):
            if not _is_rub_currency(first(raw, "currency", "currencyCode", "symbol", "symbolText")):
                continue
            raw = first(raw, "value", "amount", "price")
        if price := _price(raw):
            return price
    return None


def _delivery_days(fields):
    raw = first(fields, "deliveryDays", "deliveryTime", "days", "delivery")
    if isinstance(raw, dict):
        raw = first(raw, "value", "days", "min")
    return _text(raw)


def _details(group):
    for entry in rows(group):
        if isinstance(entry.get("list"), list):
            yield from rows(entry["list"])
        else:
            yield entry


class EmexConnector(RetailStorefront):
    name, domain = "emex", "emex.ru"
    origin = "https://emex.ru"
    default_location_id = "40809"
    product_path = r"/products/[^/]+(?:/[^/]+)?/?"

    def _listings(self, result, defaults):
        if result.get("noResults") is True:
            return
        for key in ("originals", "analogs", "replacements", "details"):
            for detail in _details(result.get(key)):
                item = defaults | detail
                offers = list(_details(detail.get("offers")))
                for offer in offers or [detail]:
                    fields = item | offer
                    num = _text(offer.get("num") or offer.get("detailNum") or detail.get("num") or detail.get("detailNum"))
                    if not num and key in {"originals", "details"}:
                        num = _text(defaults.get("num"))
                    make = _text(fields.get("make"))
                    title = _text(fields.get("name") or fields.get("detailName"))
                    price = _price_rub(offer)
                    if not (num and make and title and price):
                        continue
                    if not _is_rub_currency(first(item, "currency", "currencyCode", "priceCurrency")):
                        continue
                    quantity = first(fields, "quantity", "count", "availableQuantity")
                    if quantity is not None and not _price(_text(quantity)):
                        continue
                    specs = {}
                    if quantity is not None:
                        specs["quantity"] = _text(quantity)
                    if days := _delivery_days(fields):
                        specs["deliveryDays"] = days
                    url = f"{self.origin}/products/{quote(num, safe='')}/{quote(make, safe='')}"
                    yield _Listing(url, title, sku=num, brand=make, price=price, availability="in_stock",
                                   specifications=specs)

    async def _request(self, num, make=None, location_id=None):
        loc = str(location_id or self.default_location_id)
        params = {"detailNum": num, "locationId": loc, "showAll": "true"}
        if make:
            params["make"] = make
        else:
            params.update(isHeaderSearch="true", searchSource="direct", searchString=num)
        endpoint = "search" if make else "search2"
        data, status, error = await fetch_json(
            self.transport, f"{self.origin}/api/search/{endpoint}", params=params, timeout=8,
        )
        result = mapping(mapping(data).get("searchResult"))
        if not error and make and not any(result.get(k) for k in ("originals", "analogs", "replacements", "details")):
            pts = rows(mapping(result.get("points")).get("list"))
            alt_loc = next((_text(p.get("locationId")) for p in pts if _text(p.get("locationId")) and _text(p.get("locationId")) != loc), None)
            if alt_loc:
                params["locationId"] = alt_loc
                data, status, error = await fetch_json(
                    self.transport, f"{self.origin}/api/search/{endpoint}", params=params, timeout=8,
                )
                result = mapping(mapping(data).get("searchResult"))
        return result, status, error

    async def _lookup(self, num, make=None):
        result, status, error = await self._request(num, make)
        listings = list(self._listings(result, {"num": num if make else None, "make": make}))
        failures = []
        if not (listings or error or make or result.get("noResults")):
            makes = {}
            for item in rows(mapping(result.get("makes")).get("list")):
                if brand := _text(item.get("make")):
                    makes.setdefault(brand.casefold(), {**item, "make": brand, "num": _text(item.get("num")) or num})
                if len(makes) == 3:
                    break
            batches = await asyncio.gather(*(self._request(m["num"], m["make"]) for m in makes.values()))
            for item, (payload, _, failure) in zip(makes.values(), batches):
                if failure:
                    failures.append(failure)
                else:
                    listings.extend(self._listings(payload, item))
            if failures and len(failures) == len(batches):
                error = failures[0]
        listings = cheapest_by_url(listings)
        listings.sort(key=lambda row: (row.sku.casefold() != num.casefold(), row.price))
        return listings, status, error, failures

    async def search(self, query, *, model=None, limit=12, city=None):
        started = monotonic()
        listings, status, error, warnings = await self._lookup(query)
        return self._search_result(
            started, model=model, limit=limit, listings=listings, status=status, error=error, warnings=warnings,
        )

    async def get_card(self, url_or_sku, *, model=None):
        url = self._card_url(url_or_sku)
        if not url:
            return ConnectorCardResult(error="invalid_product_url")
        parts = urlsplit(url).path.rstrip("/").split("/")
        num = unquote(parts[2])
        make = unquote(parts[3]) if len(parts) == 4 else None
        listings, status, error, _ = await self._lookup(num, make)
        matching = [row for row in listings if row.sku.casefold() == num.casefold()
                    and (not make or row.brand.casefold() == make.casefold())]
        return self._card_result(matching[:1], model, status, error)
