"""Public retail catalogs using server-rendered HTML or a source-specific CDP capture."""

import re
from urllib.parse import urlsplit

from .dns import _count, _price, _text, _value
from .groceries import GroceryStorefront, RUB_AMOUNT, clean_text


_PRICE = re.compile(rf"(?<![\w.,])({RUB_AMOUNT})\s*(?:₽|руб\.?)", re.I)
_FROM_PRICE = re.compile(rf"\bцена\s+от\s+({RUB_AMOUNT})\s*₽", re.I)


def visible_text(node):
    return re.sub(r"[\s\u00a0\u2000-\u200b\u202f]+", " ", node.get_text(" ", strip=True)).strip()


def rub_prices(node):
    text = visible_text(node)
    for match in _PRICE.finditer(text):
        if re.match(r"\s*(?:[xх×]\s*\d+|в сплит|/\s*мес)", text[match.end():], re.I):
            continue
        if price := _price(match[1]):
            yield price


def minimum_price(node):
    # Prefer the labeled product minimum over other amounts such as delivery fees.
    labeled = [_price(match[1]) for match in _FROM_PRICE.finditer(visible_text(node))]
    return min(filter(None, labeled), default=None) or min(rub_prices(node), default=None)


def cheapest_by_url(listings):
    """Keep the selected supplier's stock and delivery terms with its price."""
    best = {}
    for row in listings:
        if row.url not in best or row.price < best[row.url].price:
            best[row.url] = row
    return list(best.values())


def review_count(text):
    if match := re.search(r"\b(\d{1,3}(?: \d{3})+|\d+)\s+отзыв(?:а|ов)?\b", text, re.I):
        return _count(match[1])
    return None


def labeled_value(node, label):
    # Keep adjacent fields separate even when labels and values use different tags.
    parts = iter(node.stripped_strings)
    for part in parts:
        if match := re.search(rf"\b{label}\s*:\s*(.*)", part, re.I):
            value = match[1] or next(parts, "")
            return clean_text(re.split(
                r"\s+(?:Артикул\s*:|Производитель\s*:|Бренд\s*:|В корзину|В наличии|Нет в наличии|Купить)",
                value, maxsplit=1, flags=re.I,
            )[0])
    return None


class RetailStorefront(GroceryStorefront):
    fast_http = True
    browser_fallback = False
    product_path = r"/product/.+"
    link_selector = 'a[href*="/product/"]'
    sku_attribute = "data-product-id"
    author_selectors = ()

    def _listing_key(self, url):
        return urlsplit(url).path.rstrip("/")

    def _single_product_tiles(self, soup, *, exclude=None):
        """Find the smallest priced ancestor without crossing into another product."""
        seen = set()
        for anchor in soup.select(self.link_selector):
            if exclude and anchor.find_parent(class_=exclude):
                continue
            url = self._product_url(anchor.get("href"))
            if not url or (key := self._listing_key(url)) in seen:
                continue
            for parent in anchor.parents:
                if parent.name in {"main", "body", "html", "[document]"}:
                    break
                if any(c.startswith("catalog-page-wrapper") for c in parent.get("class", [])):
                    break
                if any(self._listing_key(other) != key for link in parent.select(self.link_selector)
                       if (other := self._product_url(link.get("href")))):
                    break
                if self._current_dom_price(parent) is not None:
                    seen.add(key)
                    yield parent, anchor
                    break

    def _tile_nodes(self, soup):
        # Stay inside known tiles so a neighboring card cannot supply a price or stock.
        for card in soup.select(self.tile_selector):
            for anchor in card.select(self.link_selector):
                if self._product_url(anchor.get("href")):
                    yield card, anchor
                    break

    def _merge_listing(self, current, observed):
        super()._merge_listing(current, observed)
        if observed.availability == "out_of_stock":
            current.availability = "out_of_stock"

    def _dom_details(self, node, listing, *, is_card):
        listing.sku = _text(node.get(self.sku_attribute)) or _value(node, ('[itemprop="sku"]',), "content")
        if author := clean_text(_value(node, self.author_selectors)):
            listing.brand = author
            listing.specifications["author"] = author
        text = node.get_text(" ", strip=True)
        if re.search(r"сообщить о поступлении|сообщить когда появится|закончился|нет в наличии", text, re.I):
            listing.availability = "out_of_stock"
        elif listing.availability == "unknown" and (
            listing.price is not None or re.search(r"\b(?:купить|в корзину)\b", text, re.I)
        ):
            listing.availability = "in_stock"
