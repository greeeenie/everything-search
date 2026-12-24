"""Здравсити server-rendered Next.js product data."""

from .dns import _Listing, _count, _image, _json_script, _named, _price, _rating, _text
from .retail import RetailStorefront
from .wildberries import mapping, rows


def _availability(item):
    order = item.get("availableForOrder")
    booking = item.get("availableForBooking")
    quantity = _count(item.get("maxQuantity"))
    if order is True or booking is True or quantity:
        return "in_stock"
    if order is False and booking is False and quantity == 0:
        return "out_of_stock"
    return "unknown"


class ZdravcityConnector(RetailStorefront):
    name, domain = "zdravcity", "zdravcity.ru"
    origin = "https://zdravcity.ru"
    search_path, search_parameter = "/search/", "what"
    product_path = r"/p_.+\.html/?"
    link_selector = 'a[href*="/p_"]'
    tile_selector = "article, .product-card"

    def _structured(self, soup, capture, card_url):
        script = soup.select_one("script#__NEXT_DATA__")
        state = mapping(_json_script(script)) if script else {}
        props = mapping(mapping(state.get("props")).get("pageProps"))
        for key in ("product", "products") if card_url else ("products",):
            for item in rows(props.get(key)):
                url = _text(item.get("url")) or (card_url if key == "product" else None)
                if not url or not (title := _text(item.get("name"))):
                    continue
                price, old = _price(item.get("price")), _price(item.get("priceOld"))
                ingredients = ", ".join(dict.fromkeys(
                    name for entry in rows(item.get("mnns")) if (name := _text(entry.get("title")))
                ))
                yield _Listing(
                    url, title, price=price, original_price=old if price and old and old > price else None,
                    availability=_availability(item), sku=_text(item.get("sku") or item.get("id")),
                    brand=_named(item.get("brand")), image_url=_image(item.get("image")),
                    rating=_rating(item.get("rating")),
                    specifications={"active_ingredient": ingredients} if ingredients else {},
                )
        yield from super()._structured(soup, capture, card_url)
