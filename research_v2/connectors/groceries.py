"""Common normalization for grocery catalog payloads and public storefront pages."""

from html import unescape
import re
from time import monotonic
from urllib.parse import urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from ..network import AccessError, host_matches, validate_url
from .base import ConnectorCardResult
from .dns import (
    _CdpMarketplaceConnector, _Listing, _capture_error, _count, _dom_price, _image, _named, _objects,
    _price, _rating, _stock, _text, _value,
)


RUB_AMOUNT = r"\d+(?:[ \u00a0\u202f]\d{3})*(?:[.,]\d{1,2})?"
RUB_PRICE = re.compile(rf"(?<![\d.,])({RUB_AMOUNT})\s*₽")
WEIGHT = re.compile(r"\b\d+(?:[.,]\d+)?\s*(?:кг|г|мл|л)\b", re.I)


def clean_text(value):
    text = _text(value)
    if not text:
        return None
    return _text(unescape(text).replace("\u00ad", "").replace("\xa0", " ").replace("\u202f", " "))


def clean_markup(value):
    text = clean_text(value)
    return clean_text(BeautifulSoup(text, "html.parser").get_text(" ")) if text and "<" in text else text


def first(item, *keys):
    return next((item[key] for key in keys if item.get(key) is not None), None)


def catalog_price(value):
    return _price(clean_text(value) if isinstance(value, str) else value)


def stock(item, price=None):
    for key in ("inStock", "in_stock", "available", "isAvailable", "is_available", "stock", "availability"):
        if (observed := _stock(item.get(key))) != "unknown":
            return observed
    if (quantity := _quantity(first(item, "quantity", "stock"))) is not None:
        return "in_stock" if quantity > 0 else "out_of_stock"
    return "in_stock" if price is not None else "unknown"


def _quantity(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return value
    return _count(value)


def priced_listing(item, *, origin, path):
    """Parse explicit product identifiers and pricing fields from catalog state."""
    title = clean_markup(_named(first(item, "name", "title")))
    sku = _text(first(item, "id", "productId", "product_id", "slug", "uuid", "sku"))
    slug = _text(first(item, "slug", "id", "productId", "product_id", "uuid", "sku"))
    url = _text(first(item, "url", "link", "href")) or (path + slug if slug else None)
    if not title or not url:
        return None
    try:
        url = urljoin(origin, url)
        _, host = validate_url(url)
    except (AccessError, ValueError):
        return None
    if not host_matches(host, origin.split("//", 1)[1]):
        return None
    raw_price = first(item, "price", "currentPrice", "finalPrice", "priceRub")
    raw_old = first(item, "oldPrice", "originalPrice", "basePrice")
    if isinstance(raw_price, dict):
        currency = first(raw_price, "currency", "currencyCode")
        raw_old = raw_old if raw_old is not None else first(raw_price, "old", "oldPrice")
        current = first(raw_price, "current", "priceRub")
        if current is not None:
            raw_price = {"amount": catalog_price(current), "currency": currency}
        elif (minor := _price(first(raw_price, "kopecks", "minorUnits", "amountMinor"))) is not None:
            raw_price = {"amount": minor / 100, "currency": currency}
    price = catalog_price(raw_price)
    if raw_price is None and (minor := _price(first(item, "priceKopecks", "priceMinor", "priceInKopecks"))):
        price = minor / 100
    original_price = catalog_price(raw_old)
    if raw_old is None and (minor := _price(first(item, "oldPriceKopecks", "oldPriceMinor", "oldPriceInKopecks"))):
        original_price = minor / 100
    rating = first(item, "rating", "ratings", "aggregateRating")
    reviews = first(item, "reviewsCount", "reviewCount")
    if isinstance(rating, dict):
        reviews = reviews if reviews is not None else first(rating, "count", "commentsCount", "reviewCount")
        rating = first(rating, "average", "value", "rating", "ratingValue")
    specs = {}
    for key in ("description", "weight", "volume", "unit"):
        if value := clean_markup(_named(item.get(key))):
            specs[key] = value
    properties = item.get("properties")
    for prop in properties if isinstance(properties, list) else ():
        if isinstance(prop, dict) and (name := clean_markup(_named(prop))) and (
            value := clean_markup(_named(prop.get("value")))
        ):
            specs[name] = value
    image = _image(first(item, "image", "imageUrl", "images", "gallery"))
    if image:
        try:
            image = urljoin(url, image)
        except ValueError:
            image = None
    return _Listing(
        url, title, price=price, original_price=original_price, availability=stock(item, price),
        sku=sku, rating=_rating(rating), reviews_count=_count(reviews), image_url=image,
        brand=clean_markup(_named(item.get("brand"))), specifications=specs,
    )


def catalog_objects(data):
    for item in _objects(data):
        if first(item, "id", "productId", "product_id", "slug", "uuid", "sku", "url", "link", "href") is not None:
            yield item


class GroceryStorefront(_CdpMarketplaceConnector):
    """Parse public pages with the existing guarded browser as an optional fallback."""

    fast_http = False
    browser_fallback = True
    title_selectors = ('[class*="product"][class*="title"]', '[class*="product"][class*="name"]',
                       '[data-testid*="title"]', "h2", "h3") + _CdpMarketplaceConnector.title_selectors
    old_price_selectors = ('[class*="old-price"]', '[class*="oldPrice"]', 'strike', 'del', 's')
    price_selectors = (
        '[class*="current-price"]', '[class*="currentPrice"]',
    ) + _CdpMarketplaceConnector.price_selectors

    def _search_url(self, query):
        return self.origin + self.search_path + "?" + urlencode({self.search_parameter: query})

    def _product_url(self, value):
        url = super()._product_url(value)
        if url and not urlsplit(value).path.endswith("/"):
            parts = urlsplit(url)
            return parts._replace(path=parts.path.rstrip("/")).geturl()
        return url

    def _same_card(self, url, card_url):
        return urlsplit(url).path.rstrip("/") == urlsplit(card_url).path.rstrip("/")

    def _listing_key(self, url):
        parsed = urlsplit(url)
        return parsed._replace(path=parsed.path.rstrip("/")).geturl()

    def _tile_title(self, card, anchor):
        return clean_text(
            _value(card, self.title_selectors, "content")
            or anchor.get("title") or anchor.get("aria-label")
            or _value(anchor, ("img[alt]",), "alt")
            or anchor.get_text(" ", strip=True)
        )

    def _current_dom_price(self, node):
        if (price := _dom_price(node, self.price_selectors)) is not None:
            return price
        old_nodes = node.select(", ".join(self.old_price_selectors))
        old_ids = {id(el) for el in old_nodes}
        prices = set()
        for el in node.find_all(string=True):
            if any(id(parent) in old_ids for parent in el.parents):
                continue
            label = clean_text(el) or ""
            if re.search(r"вместо|обычн\w* цен|за (?:кг|литр)", label, re.I):
                continue
            if match := RUB_PRICE.fullmatch(label):
                prices.add(_price(match[1]))
        if not prices:
            label = clean_text(node.get_text(" ", strip=True)) or ""
            label = re.split(r"вместо\s+(?:обычн\w*\s+цен\w*\s+)?", label, maxsplit=1, flags=re.I)[0]
            prices = {_price(match[1]) for match in RUB_PRICE.finditer(label)}
            for old in old_nodes:
                match = RUB_PRICE.search(clean_text(old.get_text(" ", strip=True)) or "")
                if match:
                    prices.discard(_price(match[1]))
        prices.discard(None)
        return prices.pop() if len(prices) == 1 else None

    def _dom_details(self, node, listing, *, is_card):
        listing.title = clean_text(listing.title) or listing.title
        text = clean_text(node.get_text(" ", strip=True)) or ""
        if not listing.original_price and (
            match := re.search(rf"вместо\s+(?:обычн\w*\s+цен\w*\s+)?({RUB_AMOUNT})", text, re.I)
        ):
            listing.original_price = _price(match[1])
        if weight := _value(node, ('[data-testid*="weight"]', '[class*="weight"]', '[class*="volume"]')):
            listing.specifications["weight"] = clean_text(weight)
        elif match := WEIGHT.search(text):
            listing.specifications["weight"] = match[0]
        if listing.availability == "unknown" and listing.price is not None:
            listing.availability = "in_stock"

    def _parse(self, capture, soup, card_url):
        listings = super()._parse(capture, soup, card_url)
        for row in listings:
            row.title = clean_text(row.title) or row.title
        return listings

    async def _http_capture(self, url, card_url=None):
        current = url
        for _ in range(4):
            try:
                response = await self.transport.http_get(current, timeout=8)
            except AccessError as error:
                return [], None, str(error)
            if response.status_code in {301, 302, 303, 307, 308} and (location := response.headers.get("location")):
                target = urljoin(current, location)
                try:
                    _, host = validate_url(target)
                except AccessError as error:
                    return [], response.status_code, str(error)
                if host_matches(host, self.domain):
                    current = target
                    continue
            break
        if not response.is_success:
            return [], response.status_code, f"http_{response.status_code}"
        capture = {"http_status": response.status_code, "final_url": current}
        soup = BeautifulSoup(response.text, "html.parser")
        if error := _capture_error(capture, soup):
            return [], response.status_code, error
        return self._parse(capture, soup, card_url), response.status_code, None

    def _use_http_search(self, rows, result):
        return bool(result.offers)

    async def search(self, query, *, model=None, limit=12, city=None):
        started = monotonic()
        url = self._search_url(query)
        initial = None
        if self.fast_http:
            rows, status, error = await self._http_capture(url)
            initial = self._search_result(started, model=model, limit=limit, listings=rows, status=status, error=error)
            if not self.browser_fallback or self._use_http_search(rows, initial) or error in {
                "source_policy_denied", "ssrf_blocked",
            }:
                return initial
        rows, status, error = await self._capture(url)
        if initial and error in {"browser_worker_not_configured", "worker_auth_not_configured"}:
            return initial
        return self._search_result(
            started, model=model, limit=limit, listings=rows, status=status, error=error, fallback_used=self.fast_http,
        )

    async def get_card(self, url_or_sku, *, model=None):
        url = self._card_url(url_or_sku)
        if not url:
            return ConnectorCardResult(error="invalid_product_url")
        initial = None
        if self.fast_http:
            rows, status, error = await self._http_capture(url, url)
            initial = self._card_result(rows, model, status, error)
            if not self.browser_fallback or any(offer.price is not None for offer in initial.offers) or error in {
                "source_policy_denied", "ssrf_blocked",
            }:
                return initial
        rows, status, error = await self._capture(url, is_card=True)
        if initial and error and (initial.offers or error in {
            "browser_worker_not_configured", "worker_auth_not_configured",
        }):
            return initial
        return self._card_result(rows, model, status, error)
