"""METRO search and cards from public HTML and the store's captured GraphQL."""

import re

from .dns import _Listing, _captured, _image, _json_script, _price, _rating, _text
from .groceries import GroceryStorefront, catalog_objects, clean_text, first


def _nuxt_data(data):
    """Resolve Nuxt's JSON references without executing serialized JavaScript."""
    if not isinstance(data, list) or not data or not isinstance(data[0], (dict, list)):
        return data
    cache = {}

    def resolve(index, depth=0):
        if type(index) is not int or not 0 <= index < len(data) or depth >= 80:
            return None
        if index in cache:
            return cache[index]
        value = data[index]
        # Break cycles while retaining shared values after their first expansion.
        cache[index] = None
        if isinstance(value, dict):
            value = {key: resolve(ref, depth + 1) for key, ref in value.items()}
        elif isinstance(value, list):
            if value and isinstance(value[0], str) and value[0] in {"Reactive", "ShallowReactive", "Ref", "ShallowRef"}:
                value = resolve(value[1], depth + 1) if len(value) > 1 else None
            else:
                value = [resolve(ref, depth + 1) for ref in value]
        cache[index] = value
        return value

    return resolve(0)


class MetroConnector(GroceryStorefront):
    name, domain = "metro", "online.metro-cc.ru"
    origin = "https://online.metro-cc.ru"
    product_path = r"/products/[^/]+/?"
    search_path = "/search"
    fast_http = True
    link_selector = 'a[href*="/products/"]'
    tile_selector = '.catalog-2-level-product-card, article'
    title_selectors = (
        '.product-card-name', '.product-card-photo__name', '.product-card__title',
    ) + GroceryStorefront.title_selectors
    price_selectors = (
        '.product-unit-prices__actual .product-price__sum-rubles',
        '[class*="actual-price"]', '[class*="price-current"]',
    ) + GroceryStorefront.price_selectors
    old_price_selectors = (
        '.product-unit-prices__old .product-price__sum-rubles',
        '[class*="price-old"]', '[class*="price__old"]',
    ) + GroceryStorefront.old_price_selectors
    search_options = {
        "wait_selector": link_selector, "wait_for_challenge": False, "timeout_s": 30,
        "capture_json_patterns": ["supergraph.metro-cc.ru/graphql"],
    }
    card_options = {**search_options, "wait_selector": "h1"}

    @staticmethod
    def _metro_unit_price(node, selector):
        container = node.select_one(selector)
        if not container:
            return None
        rubles = container.select_one(".product-price__sum-rubles")
        if not rubles:
            return None
        amount = clean_text(rubles.get_text(" ", strip=True))
        if not amount:
            return None
        penny = container.select_one(".product-price__sum-penny")
        if penny and (cents := re.sub(r"\D", "", penny.get_text("", strip=True))):
            amount = f"{amount}.{cents}"
        return _price(amount)

    def _current_dom_price(self, node):
        if (price := self._metro_unit_price(node, ".product-unit-prices__actual")) is not None:
            return price
        return super()._current_dom_price(node)

    def _dom_details(self, node, listing, *, is_card):
        super()._dom_details(node, listing, is_card=is_card)
        if not listing.original_price and (old := self._metro_unit_price(node, ".product-unit-prices__old")):
            listing.original_price = old
        if not listing.sku and (sku := _text(node.get("data-sku"))):
            listing.sku = sku

    def _structured(self, soup, capture, card_url):
        for data in _captured(capture, "supergraph.metro-cc.ru/graphql"):
            yield from self._listings(data)
        for script in soup.select('script[type="application/json"], script#__NUXT__, script#__NUXT_DATA__'):
            data = _json_script(script)
            if script.get("id") == "__NUXT_DATA__":
                data = _nuxt_data(data)
            yield from self._listings(data)
        yield from super()._structured(soup, capture, card_url)

    def _listings(self, data):
        for item in catalog_objects(data):
            title = clean_text(item.get("name"))
            sku = _text(first(item, "article", "id"))
            url = _text(item.get("url"))
            if not url and (slug := _text(item.get("slug"))):
                url = "/products/" + slug
            stocks = item.get("stocks")
            if not (title and url and isinstance(stocks, list) and stocks and isinstance(stocks[0], dict)):
                continue
            stock = stocks[0]
            prices = stock.get("prices")
            if not isinstance(prices, dict) or (price := _price(prices.get("price"))) is None:
                continue
            quantity = _text(stock.get("value")) or ""
            has_stock = bool(re.fullmatch(r"\d+(?:\.\d+)?", quantity) and float(quantity) > 0)
            available = stock.get("eshop_availability")
            availability = (
                "in_stock" if available is True or has_stock
                else "out_of_stock" if available is False or quantity in {"0", "0.0"}
                else "unknown"
            )
            yield _Listing(
                url, title, price=price, original_price=prices.get("old_price"),
                availability=availability, sku=sku, image_url=_image(item.get("images")),
                rating=_rating(item.get("rating")),
            )
