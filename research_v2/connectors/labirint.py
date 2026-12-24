"""Labirint book prices and explicit availability from catalog attributes."""

import re
from urllib.parse import quote

from .dns import _price, _text
from .groceries import clean_text
from .retail import RetailStorefront


class LabirintConnector(RetailStorefront):
    name, domain = "labirint", "labirint.ru"
    origin = "https://www.labirint.ru"
    product_path = r"/books/\d+/?"
    tile_selector = "div.product-card[data-product-id][data-name]"
    link_selector = 'a.product-card__name[href], a[href*="/books/"]'
    author_selectors = (".product-card__author", '[itemprop="author"]')

    def _search_url(self, query):
        return f"{self.origin}/search/{quote(query, safe='')}/"

    def _search_dom(self, soup, capture):
        for card in soup.select(self.tile_selector):
            sku = _text(card.get("data-product-id"))
            title = clean_text(card.get("data-name"))
            if not sku or not title:
                continue
            anchor = card.select_one(self.link_selector)
            url = anchor["href"] if anchor else f"/books/{sku}/"
            yield self._dom_listing(card, url, title)

    def _dom_details(self, node, listing, *, is_card):
        super()._dom_details(node, listing, is_card=is_card)
        if publisher := clean_text(node.get("data-pubhouse")):
            listing.specifications["publisher"] = publisher
        regular = _price(node.get("data-price"))
        listing.price = _price(node.get("data-discount-price")) or regular or listing.price
        if regular and regular > listing.price:
            listing.original_price = regular
        if not is_card or node.has_attr("data-available-status"):
            active = node.get("data-available-status") == "1" or re.search(
                r"\bв корзину\b", node.get_text(" ", strip=True), re.I,
            )
            if listing.availability != "out_of_stock":
                listing.availability = "in_stock" if active else "out_of_stock"
