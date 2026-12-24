"""Baucenter exposes its catalog prices in kopecks in the Next.js state."""

from .dns import _Listing, _count, _json_script, _price, _rating, _rows, _stock, _text
from .groceries import clean_text, first
from .retail import RetailStorefront
from .wildberries import mapping


def _rubles(value):
    kopecks = _price(value)
    return kopecks / 100 if kopecks is not None else None


def _availability(item):
    raw = item.get("availability")
    entries = [mapping(entry) for entry in _rows(raw)] if isinstance(raw, list) else [mapping(raw)]
    amounts = []
    has_stores = False
    for entry in entries:
        amount = mapping(entry.get("availabilityCount")).get("amount")
        if isinstance(amount, (int, float)) and not isinstance(amount, bool):
            amounts.append(amount)
        elif (quantity := _count(amount)) is not None:
            amounts.append(quantity)
        if entry.get("stores"):
            has_stores = True
    top_amount = mapping(item.get("availabilityCount")).get("amount")
    if isinstance(top_amount, (int, float)) and not isinstance(top_amount, bool):
        amounts.append(top_amount)
    elif (quantity := _count(top_amount)) is not None:
        amounts.append(quantity)
    if any(value > 0 for value in amounts):
        return "in_stock"
    if amounts and all(value <= 0 for value in amounts):
        return "out_of_stock"
    explicit = _stock(raw) if not isinstance(raw, list) else "unknown"
    if explicit != "unknown":
        return explicit
    if item.get("stores") or has_stores:
        return "in_stock"
    return "unknown"


class BaucenterConnector(RetailStorefront):
    name, domain = "baucenter", "baucenter.ru"
    origin = "https://baucenter.ru"
    search_path, search_parameter = "/search/", "query"
    tile_selector = "article, .product-card"

    def _structured(self, soup, capture, card_url):
        script = soup.select_one("script#__NEXT_DATA__")
        state = mapping(_json_script(script)) if script else {}
        for key in ("props", "pageProps", "initialState"):
            state = mapping(state.get(key))
        if card_url:
            items = mapping(state.get("product")).get("currentProductData")
        else:
            items = mapping(state.get("search-page")).get("list")
        for item in _rows(items):
            if not isinstance(item, dict) or not (title := clean_text(item.get("title"))):
                continue
            url = _text(item.get("url")) or card_url
            if not url:
                continue
            prices = mapping(item.get("price"))
            main = mapping(prices.get("main"))
            price = _rubles(prices.get("main"))
            old = next((amount for group in (main, prices, item) for key in ("oldPrice", "basePrice")
                        if (amount := _rubles(group.get(key))) and (not price or amount > price)), None)
            images = _rows(item.get("images"))
            yield _Listing(
                url, title, price=price, original_price=old, sku=_text(first(item, "article", "id")),
                availability=_availability(item), rating=_rating(item.get("rating")),
                reviews_count=_count(item.get("allreviews")),
                image_url=_text(mapping(images[0]).get("path")) if images else None,
            )
        yield from super()._structured(soup, capture, card_url)
