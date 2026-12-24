"""Maxidom catalog microdata and product pages."""

import re

from .retail import RetailStorefront


class MaxidomConnector(RetailStorefront):
    name, domain = "maxidom", "maxidom.ru"
    origin = "https://www.maxidom.ru"
    search_path = "/search/catalog/"
    product_path = r"/catalog/.+/\d+/?"
    tile_selector = 'article.l-product[itemtype*="Product"]'
    link_selector = 'a[itemprop="url"][href], a[href*="/catalog/"]'
    title_selectors = ('span[itemprop="name"]',) + RetailStorefront.title_selectors
    price_selectors = (
        '[itemprop="price"]', ".l-product__price", ".product-price__current", ".price",
    ) + RetailStorefront.price_selectors

    def _dom_details(self, node, listing, *, is_card):
        super()._dom_details(node, listing, is_card=is_card)
        if match := re.search(r"\bКод(?: товара)?\s*:\s*([\w.-]+)", node.get_text(" ", strip=True), re.I):
            listing.sku = match[1]
