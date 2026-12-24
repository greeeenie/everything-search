"""АСНА public catalog with advertising parameters removed from product URLs."""

import re
from urllib.parse import urlsplit

from .dns import _dom_price, _value
from .retail import RetailStorefront, minimum_price, visible_text


class AsnaConnector(RetailStorefront):
    name, domain = "asna", "asna.ru"
    origin = "https://www.asna.ru"
    search_path, search_parameter = "/search/", "query"
    product_path = r"/cards/.+"
    link_selector = 'a[href*="/cards/"]'
    _tile_nodes = RetailStorefront._single_product_tiles
    title_selectors = ('[class*="product_infoBlock"] h2', '[class*="product_infoBlock"] h3',
                       '[class*="product_infoBlock"] [class*="title"]', "h2", "h3", "h4")

    def _product_url(self, value):
        url = super()._product_url(value)
        return urlsplit(url)._replace(query="").geturl() if url else None

    def _tile_title(self, card, anchor):
        for label in [_value(card, self.title_selectors), *(visible_text(a) for a in card.select(self.link_selector))]:
            if label:
                title = re.sub(r"^Реклама\b.*?\berid\s*:\s*\S+\s*", "", label, flags=re.I)
                if title and not re.match(r"^Реклама\b", title, re.I):
                    return title
        return _value(card, ("img[alt]",), "alt")

    def _current_dom_price(self, node):
        return _dom_price(node, self.price_selectors) or minimum_price(node)
