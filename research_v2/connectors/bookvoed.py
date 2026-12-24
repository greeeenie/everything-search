"""Bookvoed book listings and product pages."""

from .retail import RetailStorefront


class BookvoedConnector(RetailStorefront):
    name, domain = "bookvoed", "bookvoed.ru"
    origin = "https://www.bookvoed.ru"
    search_path = "/search"
    tile_selector = "div.product-card[data-product-id]"
    link_selector = 'a.product-description__link[href], a[href*="/product/"]'
    title_selectors = (".product-description__link",) + RetailStorefront.title_selectors
    author_selectors = (".product-description__author", '[itemprop="author"]')
    price_selectors = (".price-info__current-price",) + RetailStorefront.price_selectors
    old_price_selectors = (".price-info__old-price",) + RetailStorefront.old_price_selectors
