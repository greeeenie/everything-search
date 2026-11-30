"""Yandex Lavka product listings from search HTML and public catalog state."""

from .dns import _captured, _json_script
from .groceries import GroceryStorefront, catalog_objects, priced_listing


class YandexLavkaConnector(GroceryStorefront):
    name, domain = "yandex_lavka", "lavka.yandex.ru"
    origin = "https://lavka.yandex.ru"
    product_path = r"/good/[^/]+/?"
    search_path, search_parameter = "/search", "text"
    fast_http = True
    link_selector = 'a[href^="/good/"], a[href^="https://lavka.yandex.ru/good/"]'
    tile_selector = '[data-testid="product-card"], [class*="ProductSnippet"], article'
    price_selectors = ('[data-testid="price-text"]',) + GroceryStorefront.price_selectors
    old_price_selectors = ('[class*="CrossedWrapper"]',) + GroceryStorefront.old_price_selectors
    search_options = {
        "wait_selector": link_selector, "wait_for_challenge": False, "timeout_s": 30,
    }
    card_options = {"wait_selector": "h1", "wait_for_challenge": False, "timeout_s": 30}

    def _structured(self, soup, capture, card_url):
        for data in _captured(capture):
            yield from self._listings(data)
        for script in soup.select('script[type="application/json"], script[id="__NEXT_DATA__"]'):
            yield from self._listings(_json_script(script))
        yield from super()._structured(soup, capture, card_url)

    def _listings(self, data):
        for item in catalog_objects(data):
            if (listing := priced_listing(item, origin=self.origin, path="/good/")) and listing.price is not None:
                yield listing
