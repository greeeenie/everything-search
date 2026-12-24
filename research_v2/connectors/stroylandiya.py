"""Stroylandiya embeds the product identity and price on catalog links."""

from itertools import islice

from .dns import _price, _text
from .groceries import clean_text
from .retail import RetailStorefront


class StroylandiyaConnector(RetailStorefront):
    name, domain = "stroylandiya", "stroylandiya.ru"
    origin = "https://stroylandiya.ru"
    search_path = "/search/"
    product_path = r"/products/.+"
    link_selector = 'a[href*="/products/"][data-price][data-name]'
    tile_selector = 'article, li, .product-card, .catalog-item, [class*="product-item"]'
    old_price_selectors = ('[class*="price-old"]',) + RetailStorefront.old_price_selectors

    def _tile_nodes(self, soup):
        # Index a bounded set of ancestors once, including cards with several links to the same SKU.
        candidates = []
        targets = {}
        for anchor in soup.select(self.link_selector):
            if not (url := self._product_url(anchor.get("href"))):
                continue
            key = self._listing_key(url)
            parents = []
            for parent in islice(anchor.parents, 6):
                if parent.name in {"main", "body", "html", "[document]"}:
                    break
                parents.append(parent)
                if targets.setdefault(id(parent), key) != key:
                    targets[id(parent)] = None
            candidates.append((anchor, parents))
        for anchor, parents in candidates:
            card = anchor
            for parent in parents:
                if targets[id(parent)] is None:
                    break
                card = parent
                if card.css.match(self.tile_selector):
                    break
            yield card, anchor

    def _search_dom(self, soup, capture):
        listings = {}
        for card, anchor in self._tile_nodes(soup):
            if not (title := clean_text(anchor["data-name"])):
                continue
            row = self._dom_listing(card, anchor["href"], title)
            row.price = _price(anchor["data-price"])
            row.brand = clean_text(anchor.get("data-brand"))
            row.sku = _text(anchor.get("data-id"))
            if row.price and row.availability == "unknown":
                row.availability = "in_stock"
            key = row.sku or self._listing_key(row.url)
            if key in listings:
                self._merge_listing(listings[key], row)
            else:
                listings[key] = row
        yield from listings.values()
