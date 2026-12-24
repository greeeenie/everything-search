"""ЕАПТЕКА catalog attributes and public product pages."""

from .dns import _price, _text, _value
from .retail import RetailStorefront, labeled_value, review_count, visible_text


class EaptekaConnector(RetailStorefront):
    name, domain = "eapteka", "eapteka.ru"
    origin = "https://www.eapteka.ru"
    search_path = "/search/"
    product_path = r"/goods/.+"
    link_selector = 'a[href*="/goods/"]'
    tile_selector = 'article.listing-card[data-role="offer-item"]'
    title_selectors = (".listing-card__title", ".listing-card__name") + RetailStorefront.title_selectors
    price_selectors = (".listing-card__price-new",) + RetailStorefront.price_selectors
    old_price_selectors = (".listing-card__price-old",) + RetailStorefront.old_price_selectors

    def _tile_title(self, card, anchor):
        return (_text(card.get("data-oldma-item-serp-name")) or _value(card, self.title_selectors)
                or _value(card, (self.link_selector,)) or super()._tile_title(card, anchor))

    def _current_dom_price(self, node):
        return _price(node.get("data-oldma-item-serp-price")) or super()._current_dom_price(node)

    def _dom_details(self, node, listing, *, is_card):
        super()._dom_details(node, listing, is_card=is_card)
        listing.sku = _text(node.get("data-xml-id") or node.get("data-id")) or listing.sku
        flag = node.get("data-oldma-item-serp-is-in-stock")
        if flag in ("0", "1"):
            listing.availability = "in_stock" if flag == "1" else "out_of_stock"
        listing.reviews_count = review_count(visible_text(node)) or listing.reviews_count
        manufacturer = labeled_value(node, "Производитель")
        if manufacturer:
            listing.specifications["manufacturer"] = manufacturer
        listing.brand = labeled_value(node, "Бренд") or listing.brand or manufacturer
