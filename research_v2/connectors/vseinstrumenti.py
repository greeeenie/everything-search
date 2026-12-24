"""VseInstrumenti search can land on a rendered category page."""

from .dns import _value
from .retail import RetailStorefront


class VseInstrumentiConnector(RetailStorefront):
    name, domain = "vseinstrumenti", "vseinstrumenti.ru"
    origin = "https://www.vseinstrumenti.ru"
    search_path, search_parameter = "/search/", "what"
    fast_http = False
    tile_selector = 'div[data-qa="products-tile"]'
    title_selectors = ('[data-qa="product-name"]',)
    price_selectors = (
        '[data-qa="product-price-current"]', 'span[class*="current-price"]', 'span[class*="currentPrice"]',
    ) + RetailStorefront.price_selectors
    old_price_selectors = ('[data-qa="product-price-old"]',) + RetailStorefront.old_price_selectors
    rating_selectors = ('[data-qa="product-rating"]', '[data-qa="rating"]') + RetailStorefront.rating_selectors
    review_selectors = ('[data-qa="product-reviews"]', '[data-qa*="review-count"]') + RetailStorefront.review_selectors
    buy_selector = '[data-qa="product-buy"], [data-qa="add-to-cart"]'
    search_options = {
        "wait_selector": '[data-qa="products-tile"], a[href*="/product/"]',
        "wait_ms": 2500, "scroll_steps": 1, "wait_for_challenge": False,
    }
    card_options = {**search_options, "wait_selector": "h1"}

    def _tile_title(self, card, anchor):
        return (
            _value(card, self.title_selectors) or _value(card, ("img[alt]",), "alt")
            or super()._tile_title(card, anchor)
        )
