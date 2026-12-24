"""Offline fixtures for public DIY catalogs, bookstores, and marketplace routing."""

from decimal import Decimal
import json
from unittest.mock import AsyncMock, Mock
from urllib.parse import quote, quote_plus

import httpx
import pytest

from conftest import public_resolver
from research_v2.config import BOOKS_MARKETPLACES, DIY_MARKETPLACES, Settings
from research_v2.connectors import (
    BaucenterConnector, BookvoedConnector, ChitaiGorodConnector, ConnectorTransport, LabirintConnector,
    LitresConnector, MaxidomConnector, NativeMarketplaceHub, StroylandiyaConnector, VseInstrumentiConnector,
)
from research_v2.engine import Engine
from research_v2.fetching import Fetcher
from research_v2.network import AccessError
from research_v2.shopping import MARKETPLACE_DOMAINS, adapter_for


DRILL = "Дрель ДУ 500"
BOOK = "Война и мир"
AUTHOR = "Лев Толстой"
URLS = {
    BaucenterConnector: "/product/drill-123/",
    VseInstrumentiConnector: "/product/drill-123/",
    MaxidomConnector: "/catalog/drills/123/",
    StroylandiyaConnector: "/products/drill-123/",
    ChitaiGorodConnector: "/product/war-123",
    BookvoedConnector: "/product/war-123",
    LabirintConnector: "/books/123/",
    LitresConnector: "/book/author/war/",
}


@pytest.fixture
def transport():
    mock = Mock(spec=ConnectorTransport)
    for name in ("http_get", "cdp_fetch", "camoufox_fetch"):
        setattr(mock, name, AsyncMock(side_effect=AssertionError(f"Unexpected {name} call")))
    return mock


def html(transport, *pages):
    transport.http_get.side_effect = [httpx.Response(200, text=page) for page in pages]


def next_state(state):
    data = {"props": {"pageProps": {"initialState": state}}}
    return f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script>'


async def test_baucenter_search_and_card_prices_in_kopecks(transport):
    item = {
        "title": DRILL, "url": "/product/drill-123/", "article": "A123", "id": 321,
        "price": {"main": {"price": 659000, "currency": "RUB", "basePrice": 720050}},
        "rating": "4,7", "allreviews": 43, "images": [{"path": "/img/123.jpg"}],
        "availabilityCount": {"amount": 7},
    }
    sold = {**item, "url": "/product/sold/", "availabilityCount": {"amount": 0}, "stores": [1]}
    stores = {**item, "article": None, "url": "/product/second/", "availabilityCount": None, "stores": [1]}
    card = {**item, "price": {"main": {"price": 659099}, "oldPrice": {"price": 730000}}}
    html(transport, next_state({"search-page": {"list": [item, sold, stores, None]}}),
         next_state({"product": {"currentProductData": card}}))
    connector = BaucenterConnector(transport)
    result = await connector.search(DRILL)
    assert transport.http_get.await_args.args == ("https://baucenter.ru/search/?query=" + quote_plus(DRILL),)
    offer, second = result.offers
    assert (offer.title, offer.price, offer.original_price) == (DRILL, 6590, Decimal("7200.50"))
    assert (offer.sku, offer.rating, offer.reviews_count) == ("A123", 4.7, 43)
    assert offer.image_url == "https://baucenter.ru/img/123.jpg" and second.sku == "321"
    assert offer.url == "https://baucenter.ru/product/drill-123/"
    detail, = (await connector.get_card(offer.url)).offers
    assert (detail.price, detail.original_price) == (Decimal("6590.99"), 7300)


async def test_vseinstrumenti_category_redirect_and_card(transport):
    tile = f"""
      <div data-qa="products-tile">
        <a data-qa="product-photo-click" href="/product/drill-123/"><img alt="Фото" src="/img.jpg"></a>
        <a data-qa="product-name" href="/product/drill-123/">{DRILL}</a>
        <span data-qa="product-price-current">3 499 ₽</span><s data-qa="product-price-old">3 999 ₽</s>
        <span data-qa="product-rating">4,8</span><a data-qa="product-reviews">132 отзыва</a>
      </div>"""
    sold = tile.replace("drill-123", "sold-124").replace("</div>", "Нет в наличии</div>")
    transport.cdp_fetch.side_effect = [
        {"http_status": 200, "final_url": "https://www.vseinstrumenti.ru/category/drills/#searchQuery=drill",
         "html": tile + sold},
        {"http_status": 200, "html": f'<h1>{DRILL}</h1><span data-qa="product-price-current">3 459 ₽</span>'},
    ]
    connector = VseInstrumentiConnector(transport)
    offer, = (await connector.search(DRILL)).offers
    assert (offer.title, offer.price, offer.original_price, offer.rating, offer.reviews_count) == (
        DRILL, 3499, 3999, 4.8, 132,
    )
    call = transport.cdp_fetch.await_args
    assert call.args == (connector.origin + "/search/?what=" + quote_plus(DRILL),)
    assert call.kwargs == {"wait_selector": '[data-qa="products-tile"], a[href*="/product/"]',
                           "wait_ms": 2500, "scroll_steps": 1, "wait_for_challenge": False}
    detail, = (await connector.get_card(offer.url)).offers
    assert detail.price == 3459 and transport.cdp_fetch.await_args.kwargs["wait_selector"] == "h1"


async def test_maxidom_microdata(transport):
    tile = f"""
      <article class="l-product" itemtype="https://schema.org/Product">
        <a itemprop="url" href="/catalog/drills/123/"><span itemprop="name">{DRILL}</span></a>
        <img itemprop="image" src="/drill.png"><meta itemprop="price" content="2999.50">
        <span>Код: 123-456</span><span>В наличии</span>
      </article>"""
    html(transport, tile + tile.replace("/123/", "/456/").replace("В наличии", "Нет в наличии"))
    offer, = (await MaxidomConnector(transport).search(DRILL)).offers
    assert transport.http_get.await_args.args == ("https://www.maxidom.ru/search/catalog/?q=" + quote_plus(DRILL),)
    assert (offer.title, offer.sku, offer.price) == (DRILL, "123-456", Decimal("2999.50"))
    assert offer.image_url == "https://www.maxidom.ru/drill.png"


async def test_stroylandiya_data_attributes_deduplicate_and_filter(transport):
    link = f"""<a href="/products/drill-123/" data-id="123" data-brand="Мастер" data-name="{DRILL}"
        data-price="1234.99"><img src="/123.jpg"></a>"""
    tile = f'<div class="product-card">{link}{link}<del>1 890 ₽</del>В наличии</div>'
    duplicate = link.replace("drill-123", "another-slug")
    sold = tile.replace("123", "124").replace("В наличии", "Нет в наличии")
    html(transport, tile + sold + duplicate)
    result = await StroylandiyaConnector(transport).search(DRILL)
    assert transport.http_get.await_args.args == ("https://stroylandiya.ru/search/?q=" + quote_plus(DRILL),)
    offer, = result.offers
    assert (offer.sku, offer.price, offer.original_price) == ("123", Decimal("1234.99"), 1890)
    assert result.products[0].brand == "Мастер" and offer.image_url == "https://stroylandiya.ru/123.jpg"


async def test_sold_out_tile_overrides_stale_schema_stock(transport):
    schema = {"@type": "Product", "url": "/product/war-123", "name": BOOK,
              "offers": {"price": 490, "availability": "https://schema.org/InStock"}}
    html(transport, f"""
        <script type="application/ld+json">{json.dumps(schema)}</script>
        <article class="product-card-base" data-testid-product-item="123">
          <a class="product-card-base__title" href="/product/war-123">{BOOK}</a>
          <button>Сообщить о поступлении</button>
        </article>""")
    assert not (await ChitaiGorodConnector(transport).search(BOOK)).offers


@pytest.mark.parametrize(("connector_type", "path", "tile", "unavailable"), [
    (ChitaiGorodConnector, "/search?phrase=", f"""
        <article class="product-card-base" data-testid-product-item="123">
          <a class="product-card-base__title" href="/product/war-123">{BOOK}</a>
          <div class="product-card-base__subtitle">{AUTHOR}</div>
          <span class="product-card-base__price-value">599 ₽</span>
          <span class="product-card-base__old-price">780 ₽</span><button>Купить</button>
        </article>""", "Сообщить о поступлении"),
    (BookvoedConnector, "/search?q=", f"""
        <div class="product-card" data-product-id="123">
          <a class="product-description__link" href="/product/war-123">{BOOK}</a>
          <span class="product-description__author">{AUTHOR}</span>
          <span class="price-info__current-price">599 ₽</span>
          <span class="price-info__old-price">780 ₽</span><button>Купить</button>
        </div>""", "Нет в наличии"),
])
async def test_book_tiles(transport, connector_type, path, tile, unavailable):
    sold = tile.replace("123", "456").replace("Купить", unavailable)
    html(transport, tile + sold, sold)
    connector = connector_type(transport)
    result = await connector.search(BOOK)
    assert transport.http_get.await_args.args == (connector.origin + path + quote_plus(BOOK),)
    offer, = result.offers
    assert (offer.sku, offer.title, offer.price, offer.original_price) == ("123", BOOK, 599, 780)
    assert result.products[0].specifications["author"] == AUTHOR
    assert not (await connector.search(BOOK)).offers


async def test_labirint_status_discount_and_publisher(transport):
    tile = f"""<div class="product-card" data-product-id="123" data-name="{BOOK}" data-discount-price="590"
        data-price="750" data-available-status="1" data-pubhouse="Азбука">
        <span class="product-card__author">{AUTHOR}</span></div>"""
    sold = tile.replace('status="1"', 'status="0"').replace("123", "124")
    inactive = sold.replace('status="0"', 'status="2"').replace("124", "125")
    active = inactive.replace("125", "126").replace("</div>", "<button>В КОРЗИНУ</button></div>")
    query = "Толстой / роман"
    html(transport, tile + sold + inactive + active)
    result = await LabirintConnector(transport).search(query)
    assert transport.http_get.await_args.args == ("https://www.labirint.ru/search/" + quote(query, safe="") + "/",)
    assert [offer.sku for offer in result.offers] == ["123", "126"]
    assert result.offers[0].url == "https://www.labirint.ru/books/123/"
    assert (result.offers[0].price, result.offers[0].original_price) == (590, 750)
    assert result.products[0].specifications == {"author": AUTHOR, "publisher": "Азбука"}


def art(**kwargs):
    return {
        "id": 123, "url": "/book/tolstoy/war-123/", "title": BOOK, "cover_url": "/covers/123.jpg",
        "prices": {"final_price": 349.99, "full_price": 490, "currency": "RUB"},
        "rating": {"rated_avg": 4.85, "rated_total_count": 285},
        "persons": [{"name": "Редактор", "role": "editor"}, {"role": "author", "full_name": AUTHOR}],
        "is_available_with_subscription": True, **kwargs,
    }


@pytest.mark.parametrize(("limit", "requested"), [(2, 10), (15, 15), (50, 20)])
async def test_litres_api(transport, limit, requested):
    audio = art(id=789, url="/audiobook/tolstoy/war-789/", available=True,
                prices={"final_price": 499, "full_price": 499, "currency": "RUB"})
    data = [
        {"type": "text_book", "instance": art()},
        {"type": "text_book", "instance": art(url="/book/other-456/", available=False)},
        {"type": "text_book", "instance": art(url="/book/other-457/", prices={"currency": "USD", "final_price": 35})},
        {"type": "text_book", "instance": art(url="https://example.org/book/other-458/")},
        {"type": "author", "instance": art(url="/book/other-459/")},
        {"type": "audiobook", "instance": audio},
    ]
    transport.http_get.side_effect = [
        httpx.Response(200, json={"payload": {"data": data}}),
        httpx.Response(200, json={"payload": audio}),
    ]
    connector = LitresConnector(transport)
    result = await connector.search(BOOK, limit=limit)
    call = transport.http_get.await_args
    assert call.args == ("https://api.litres.ru/foundation/api/search",)
    assert call.kwargs["params"] == {"q": BOOK, "limit": requested, "types": ["text_book", "audiobook"]}
    first, second = result.offers
    assert (first.sku, first.price, first.original_price, first.rating, first.reviews_count) == (
        "123", Decimal("349.99"), 490, 4.85, 285,
    )
    assert result.products[0].brand == AUTHOR and first.image_url == "https://www.litres.ru/covers/123.jpg"
    assert second.original_price is None
    detail, = (await connector.get_card(second.url)).offers
    assert detail.price == 499 and detail.sku == "789"
    assert transport.http_get.await_args.args == ("https://api.litres.ru/foundation/api/arts/789",)


async def test_litres_card_api_fallback_and_search_error(transport):
    transport.http_get.side_effect = [
        httpx.Response(404), httpx.Response(200, text=f'<h1>{BOOK}</h1><span itemprop="price">200</span>'),
        AccessError("timeout"),
    ]
    connector = LitresConnector(transport)
    offer, = (await connector.get_card("https://www.litres.ru/book/tolstoy/war-123/")).offers
    assert offer.title == BOOK and offer.price == 200
    result = await connector.search(BOOK)
    assert result.outcome["status"] == "timeout" and not result.offers


async def test_books_group_uses_only_public_http_and_repeated_litres_types(settings, store):
    requests = {}

    def handler(request):
        host = request.headers["host"]
        requests[host] = request.url
        if host == "api.litres.ru":
            return httpx.Response(200, json={"payload": {"data": [{"type": "text_book", "instance": art()}]}})
        return httpx.Response(200, text="<main></main>")

    transport = ConnectorTransport(settings, resolver=public_resolver, transport=httpx.MockTransport(handler))
    engine = Engine(settings, store, marketplace_hub=NativeMarketplaceHub(settings, store, transport=transport))
    result = await engine.search_products(BOOK, marketplaces=["книги"])
    assert set(requests) == {"www.chitai-gorod.ru", "www.bookvoed.ru", "www.labirint.ru", "api.litres.ru"}
    assert requests["api.litres.ru"].params.get_list("types") == ["text_book", "audiobook"]
    assert requests["api.litres.ru"].params["q"] == BOOK
    assert {row["source"] for row in result["source_outcomes"] if row["status"] == "ok"} == set(BOOKS_MARKETPLACES)
    offer, = result["offers"]
    assert offer["marketplace"] == "litres" and Decimal(offer["price"]) == Decimal("349.99")


@pytest.mark.parametrize("connector_type", URLS)
@pytest.mark.parametrize("structured", [False, True])
async def test_cards_and_routing(transport, connector_type, structured):
    connector = connector_type(transport)
    url = connector.origin + URLS[connector_type]
    assert adapter_for(url).name == connector.name and adapter_for(url).is_offer_url(url)
    assert (await connector.get_card(connector.origin + "/search/")).error == "invalid_product_url"
    assert (await connector.get_card("https://example.org" + URLS[connector_type])).error == "invalid_product_url"
    title = DRILL if connector.name in DIY_MARKETPLACES else BOOK
    schema = {"@type": "Product", "name": title, "sku": "123", "offers": {
        "@type": "Offer", "price": "499.90", "priceCurrency": "RUB", "availability": "https://schema.org/InStock",
    }}
    page = (f'<script type="application/ld+json">{json.dumps(schema)}</script>' if structured else
            f'<main><h1>{title}</h1><span itemprop="price">499,90 ₽</span><button>Купить</button></main>')
    if connector_type is VseInstrumentiConnector:
        transport.cdp_fetch.side_effect = [{"http_status": 200, "html": page}]
    else:
        html(transport, page)
    result = await connector.get_card(url)
    assert result.error is None
    offer, = result.offers
    assert (offer.url, offer.title, offer.price, offer.availability) == (url, title, Decimal("499.90"), "in_stock")


@pytest.mark.parametrize(("aliases", "expected"), [
    (["diy", "construction", "tools", "стройка", "стройматериалы", "инструменты", "ремонт"], DIY_MARKETPLACES),
    (["books", "book", "книги", "книжные", "книжный"], BOOKS_MARKETPLACES),
])
def test_groups(settings, store, monkeypatch, aliases, expected):
    monkeypatch.delenv("RESEARCH_CONFIG", raising=False)
    shipping = Settings.load()
    settings.marketplaces = shipping.marketplaces
    settings.enabled_marketplaces = shipping.enabled_marketplaces
    engine = Engine(settings, store)
    assert [name for name, _ in engine._shop_targets(None)] == shipping.enabled_marketplaces
    assert len(shipping.enabled_marketplaces) == 10 and len(engine._shop_targets(["all"])) == 33
    assert getattr(shipping, f"{aliases[0]}_marketplaces") == list(expected)
    for alias in aliases:
        assert engine._shop_targets([alias.upper()]) == [(name, MARKETPLACE_DOMAINS[name]) for name in expected]
    for name in expected:
        domain = MARKETPLACE_DOMAINS[name]
        assert shipping.domains[domain] == "RU" and shipping.marketplaces[name] == domain
        assert Fetcher(shipping, store).marketplace_enabled("https://www." + domain)
    assert shipping.domains["bff.vseinstrumenti.ru"] == shipping.domains["api.litres.ru"] == "RU"
    setattr(settings, f"{aliases[0]}_marketplaces", [expected[-1]])
    assert engine._shop_targets([aliases[0]]) == [(expected[-1], MARKETPLACE_DOMAINS[expected[-1]])]


def test_russian_marketplace_aliases(settings, store):
    aliases = ["Бауцентр", "ВсеИнструменты", "все инструменты", "ВИ", "Максидом", "Стройландия",
               "Читай-город", "читай город", "читайгород", "Буквоед", "Лабиринт", "ЛитРес"]
    engine = Engine(settings, store)
    expected = (*DIY_MARKETPLACES, *BOOKS_MARKETPLACES)
    assert engine._shop_targets(aliases) == [(name, MARKETPLACE_DOMAINS[name]) for name in expected]


async def test_baucenter_list_availability_and_chitai_gorod_redirect(transport):
    state = {"props": {"pageProps": {"initialState": {"search-page": {"list": [{
        "title": DRILL, "url": "/product/drill-706000602/", "article": "706000602",
        "price": {"main": {"price": 659000, "currency": "RUB"}},
        "availability": [{"title": "Наличие", "availabilityCount": {"amount": 1}, "stores": [{"id": 1}]}],
    }]}}}}}
    html(transport, f'<script id="__NEXT_DATA__">{json.dumps(state)}</script>')
    offer, = (await BaucenterConnector(transport).search("шуруповерт")).offers
    assert offer.price == 6590 and offer.availability == "in_stock"

    book_page = (
        '<article class="product-card-base" data-testid-product-item="3010155">'
        '<a class="product-card-base__title" href="/product/dyuna-3010155">Дюна</a>'
        '<span class="product-card-base__price-value">1 799 ₽</span><button>Купить</button></article>'
    )
    transport.http_get.side_effect = [
        httpx.Response(301, headers={"location": "/search/dyuna"}),
        httpx.Response(200, text=book_page),
    ]
    book_offer, = (await ChitaiGorodConnector(transport).search("дюна")).offers
    assert book_offer.price == 1799 and book_offer.sku == "3010155"
    assert transport.http_get.await_args.args == ("https://www.chitai-gorod.ru/search/dyuna",)
