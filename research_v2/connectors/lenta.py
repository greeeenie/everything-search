"""Lenta catalog offers with separate public and loyalty-card prices."""

import re
from urllib.parse import quote, urlsplit

from .dns import _captured, _price
from .groceries import GroceryStorefront, RUB_AMOUNT, catalog_objects, clean_text, first, priced_listing, stock


CARD_LABEL = re.compile(r"(?:с\s+картой(?:\s*№\s*1)?|по\s+карте)", re.I)
SPLIT_RUB = r"(\d+(?: \d{3})*)\s+(\d{2})"
DISPLAY_PRICE = re.compile(rf"(?<![\d.,-])(?:{SPLIT_RUB}|({RUB_AMOUNT}))\s*₽")
REGULAR_PRICE = re.compile(rf"^\s*(?:{SPLIT_RUB}(?!\d)|({RUB_AMOUNT}))(?![\d.,%])")


def _display_price(match):
    if not match:
        return None
    return _price(f"{match[1]}.{match[2]}" if match[1] else match[3])


def _loyalty_prices(node):
    text = (clean_text(node.get_text(" ", strip=True)) or "").replace("|", " ")
    if not (marker := CARD_LABEL.search(text)):
        return None
    after = text[marker.end():]
    if not (match := DISPLAY_PRICE.search(after)):
        return None
    card = _display_price(match)
    if card is None:
        return None
    remainder = after[match.end():]
    regular = _display_price(REGULAR_PRICE.match(remainder))
    if regular is None:
        regular = _display_price(DISPLAY_PRICE.search(remainder))
    return (regular if regular is not None and regular > card else None), card


class LentaConnector(GroceryStorefront):
    name, domain = "lenta", "lenta.com"
    origin = "https://lenta.com"
    product_path = r"/product/[^/]+/?"
    link_selector = 'a[href*="/product/"]'
    tile_selector = 'article, .product-card, [class*="product-card_middle-content"]'
    title_selectors = (
        '[class*="product-card_title"]', '[class*="product-card_name"]',
    ) + GroceryStorefront.title_selectors
    search_options = {
        "wait_selector": link_selector, "wait_for_challenge": False,
        "capture_json_patterns": ["api-gateway/v1/catalog/items", "api-gateway/v1/catalog/search"],
    }
    card_options = {**search_options, "wait_selector": "h1"}

    def _search_url(self, query):
        # Lenta's path router returns 404 when % or / appears encoded in /search/<query>/.
        cleaned = re.sub(r"\s+", " ", re.sub(r"[%/\\]+", " ", query)).strip() or query.strip()
        return self.origin + "/search/" + quote(cleaned, safe="") + "/"

    def _current_dom_price(self, node):
        if prices := _loyalty_prices(node):
            return prices[0] or prices[1]
        amounts = {_display_price(match) for match in DISPLAY_PRICE.finditer(
            clean_text(node.get_text(" ", strip=True)) or "",
        )}
        if len(amounts) == 1:
            return amounts.pop()
        return super()._current_dom_price(node)

    def _dom_details(self, node, listing, *, is_card):
        super()._dom_details(node, listing, is_card=is_card)
        if prices := _loyalty_prices(node):
            listing.price, listing.conditional_price = prices
            listing.price_conditions = ["lenta_card"]
            listing.original_price = None
        if match := re.search(r"-(\d+)/?$", urlsplit(listing.url).path):
            listing.sku = match[1]

    def _structured(self, soup, capture, card_url):
        for data in _captured(capture, "api-gateway/v1/catalog/"):
            for item in catalog_objects(data):
                if listing := priced_listing(item, origin=self.origin, path="/product/"):
                    regular = _price(first(item, "regularPrice", "priceWithoutCard"))
                    card = _price(first(item, "cardPrice", "loyaltyPrice", "priceWithCard"))
                    if card is not None:
                        if regular is None and listing.price is not None and listing.price > card:
                            regular = listing.price
                        listing.price = regular if regular is not None and regular > card else None
                        listing.conditional_price = card
                        listing.price_conditions = ["lenta_card"]
                        listing.availability = stock(item, card)
                    yield listing
        yield from super()._structured(soup, capture, card_url)

    def _merge_listing(self, current, observed):
        super()._merge_listing(current, observed)
        if observed.conditional_price is not None:
            current.conditional_price = observed.conditional_price
            current.price_conditions = observed.price_conditions
            current.price = observed.price or current.price
        # A second representation of the card price cannot serve as the regular price.
        if current.conditional_price is not None:
            if current.price is not None and current.price <= current.conditional_price:
                current.price = None
            current.original_price = None
