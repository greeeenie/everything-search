"""AvtoALL server-rendered part and keyword search."""

import re
from urllib.parse import urlsplit

from .dns import _dom_price, _image, _price, _text, _value
from .retail import RetailStorefront, labeled_value, rub_prices, visible_text


class AvtoallConnector(RetailStorefront):
    name, domain = "avtoall", "avtoall.ru"
    origin = "https://www.avtoall.ru"
    search_path, search_parameter = "/search/", "GlobalFilterForm[namearticle]"
    product_path = r"/.+-\d+/?"
    tile_selector = "div.item.product-item"
    link_selector = ".image a[href], .item-name a[href], a.item-name[href], a.image[href]"
    title_selectors = (".item-name",)

    def _tile_title(self, card, anchor):
        return _value(card, self.title_selectors) or _value(card, ("img[alt]",), "alt")

    def _current_dom_price(self, node):
        for selector in (".price-internet", ".price"):
            for block in node.select(selector):
                if price := next(rub_prices(block), None):
                    return price
                if selector == ".price-internet" and (price := _price(visible_text(block))):
                    return price
        return _dom_price(node, self.price_selectors)

    def _dom_details(self, node, listing, *, is_card):
        super()._dom_details(node, listing, is_card=is_card)
        code = node.select_one("[data-good-code]")
        listing.sku = _text(node.get("data-good-code") or (code and code.get("data-good-code")))
        if not listing.sku:
            listing.sku = re.search(r"-(\d+)/?$", urlsplit(listing.url).path)[1]
        if article := labeled_value(node, "Артикул"):
            listing.specifications["article"] = article
        listing.brand = labeled_value(node, "Производитель") or listing.brand
        if listing.availability != "out_of_stock" and re.search(r"Наличие в|много|В корзину", visible_text(node), re.I):
            listing.availability = "in_stock"
        if not listing.image_url or "loader-vue.gif" in listing.image_url:
            listing.image_url = next((url for img in node.select("img") for key in ("data-src", "src")
                                      if (url := _image(img.get(key))) and "loader-vue.gif" not in url), None)
