"""Bi-Bi (Авто49) rendered catalog and product cards."""

import re

from .dns import _dom_price, _rating, _value
from .retail import RetailStorefront, rub_prices, visible_text


class BiBiConnector(RetailStorefront):
    name, domain = "bi_bi", "bi-bi.ru"
    origin = "https://bi-bi.ru"
    search_path = "/search/"
    fast_http = False
    search_options = {
        "wait_selector": 'a[href*="/product/"]', "wait_ms": 2500, "scroll_steps": 1, "wait_for_challenge": False,
    }
    card_options = {**search_options, "wait_selector": "h1"}
    _tile_nodes = RetailStorefront._single_product_tiles
    title_selectors = ('[class*="__title"]', '[class*="__name"]', "h2", "h3") + RetailStorefront.title_selectors
    rating_selectors = RetailStorefront.rating_selectors + ('[class*="rating"]',)

    def _tile_title(self, card, anchor):
        return _value(card, self.title_selectors) or _value(card, (self.link_selector,)) or super()._tile_title(card, anchor)

    def _current_dom_price(self, node):
        return _dom_price(node, self.price_selectors) or min(rub_prices(node), default=None)

    def _dom_details(self, node, listing, *, is_card):
        super()._dom_details(node, listing, is_card=is_card)
        if listing.price:
            listing.original_price = max((p for p in rub_prices(node) if p > listing.price), default=listing.original_price)
        if listing.rating is None and (match := re.search(r"(?<!\S)[0-5][,.]\d(?!\S)", visible_text(node))):
            listing.rating = _rating(match[0])
