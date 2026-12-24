"""Chitai-Gorod book listings and product pages."""

from .retail import RetailStorefront


class ChitaiGorodConnector(RetailStorefront):
    name, domain = "chitai_gorod", "chitai-gorod.ru"
    origin = "https://www.chitai-gorod.ru"
    search_path, search_parameter = "/search", "phrase"
    tile_selector = "article.product-card-base"
    link_selector = 'a.product-card-base__title[href], a[href*="/product/"]'
    title_selectors = (".product-card-base__title",) + RetailStorefront.title_selectors
    author_selectors = (".product-card-base__subtitle", '[itemprop="author"]')
    price_selectors = (".product-card-base__price-value",) + RetailStorefront.price_selectors
    old_price_selectors = (".product-card-base__old-price",) + RetailStorefront.old_price_selectors
    sku_attribute = "data-testid-product-item"
