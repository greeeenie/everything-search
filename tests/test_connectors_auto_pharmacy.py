"""Offline search, card and routing fixtures for auto parts and pharmacies."""

import asyncio
from decimal import Decimal
import json
from unittest.mock import AsyncMock, Mock
from urllib.parse import quote_plus

import httpx
import pytest

from research_v2.config import AUTO_MARKETPLACES, PHARMACY_MARKETPLACES, Settings
from research_v2.connectors import (
    AsnaConnector, AutopiterConnector, AvtoallConnector, BiBiConnector, ConnectorTransport,
    EaptekaConnector, EmexConnector, NativeMarketplaceHub, UtekaConnector, ZdravcityConnector,
)
from research_v2.engine import Engine, MAX_MARKETPLACES
from research_v2.fetching import Fetcher
from research_v2.network import AccessError
from research_v2.shopping import MARKETPLACE_DOMAINS, adapter_for


@pytest.fixture
def transport():
    mock = Mock(spec=ConnectorTransport)
    mock.http_get = AsyncMock(side_effect=AssertionError("Unexpected HTTP request"))
    mock.cdp_fetch = AsyncMock(side_effect=AssertionError("Unexpected browser request"))
    return mock


def html(transport, *pages):
    transport.http_get.side_effect = [httpx.Response(200, text=page) for page in pages]


def emex(result):
    return httpx.Response(200, json={"searchResult": result})


async def test_exact_article_survives_model_filter_without_matching_substitutes(settings, store, transport):
    item = {"num": "OC196", "make": "Mahle", "name": "Фильтр масляный", "price": 480}
    transport.http_get.side_effect = [emex({
        "originals": [item],
        "analogs": [{**item, "num": "OC1960", "price": 300}, {"make": "Other", "name": "Фильтр", "price": 5}],
    })]
    engine = Engine(settings, store, marketplace_hub=NativeMarketplaceHub(settings, store, transport))
    result = await engine.compare_prices("OC196", marketplaces=["эмекс"])
    offer, = result["offers"]
    assert offer["sku"] == "OC196" and Decimal(offer["price"]) == 480
    assert result["source_outcomes"][0]["offers_returned"] == 1


async def test_autopiter_bounded_concurrent_quotes_and_card(transport):
    catalog = {"id": 357398, "number": "OC196", "name": "Фильтр OC196", "catalogUrl": "mahle",
               "catalogName": "Mahle", "images": ["/P34/OC196.JPEG"]}
    quote = {"articleId": 61821, "price": 979, "quantity": 52, "deliveryDays": 17, "region": "Москва",
             "isSecondHand": True, "shortName": "OC196", "catalogName": "Mahle", "catalogUrl": "mahle",
             "name": "Фильтр OC196"}
    calls = []
    concurrent = asyncio.Event()

    async def request(url, *, params, timeout):
        if url.endswith("/searchdetails"):
            assert params == {"detailNumber": "OC196"}
            items = [catalog, catalog, *({**catalog, "id": i} for i in [2, 3, 4])]
            return httpx.Response(200, json={"data": {"catalogs": items}})
        assert url == "https://autopiter.ru/api/api/appraise" and params["searchType"] == "1"
        calls.append(params["id"])
        if len(calls) == 3:
            concurrent.set()
        await asyncio.wait_for(concurrent.wait(), 2)
        if params["id"] == "2":
            raise AccessError("timeout")
        if params["id"] == "3":
            return httpx.Response(200, json={"data": {"appriseInfo": []}})
        info = [{**quote, "price": 1200, "quantity": 1}, {**quote, "price": 0}, {**quote, "quantity": 0, "price": 1},
                {**quote, "articleId": 12, "shortName": "MW 68", "name": "Другой", "price": 125}, quote]
        return httpx.Response(200, json={"data": {"appriseInfo": info}})

    transport.http_get.side_effect = request
    connector = AutopiterConnector(transport)
    result = await connector.search("OC196")
    assert result.outcome["status"] == "ok" and result.outcome["warnings"] == ["timeout"]
    assert calls == ["357398", "2", "3"]
    offer, replacement = result.offers
    assert (offer.price, offer.sku, offer.condition) == (979, "OC196", "used")
    assert offer.url == "https://autopiter.ru/goods/OC196/mahle/id61821"
    assert offer.image_url == "https://autopiter.ru/images/P34/OC196.JPEG"
    assert replacement.url.endswith("/MW%2068/mahle/id12")
    assert result.products[0].brand == "Mahle"
    assert result.products[0].specifications == {
        "article": "OC196", "quantity": "52", "deliveryDays": "17", "region": "Москва",
    }
    card, = (await connector.get_card(offer.url)).offers
    assert card.price == 979 and calls[-1] == "61821"


async def test_autopiter_html_fallback_and_denied_access(transport):
    connector = AutopiterConnector(transport)
    url = connector.origin + "/goods/OC196/mahle/id61821"
    transport.http_get.side_effect = [httpx.Response(200, json={"data": {}}),
                                      httpx.Response(200, text='<h1>Фильтр</h1><b itemprop="price">580 ₽</b>'),
                                      AccessError("source_policy_denied")]
    assert (await connector.get_card(url)).offers[0].price == 580
    assert (await connector.get_card(url)).error == "source_policy_denied"
    assert transport.http_get.await_count == 3


@pytest.mark.parametrize(("connector_type", "path"), [
    (AutopiterConnector, "/goods/OC196/mahle/id61821"), (EmexConnector, "/products/OC196"),
])
async def test_json_connector_url_validation(transport, connector_type, path):
    connector = connector_type(transport)
    url = connector.origin + path
    assert adapter_for(url).name == connector.name and adapter_for(url).is_offer_url(url)
    assert (await connector.get_card("https://example.org" + path)).error == "invalid_product_url"
    assert (await connector.get_card(connector.origin + "/search/")).error == "invalid_product_url"


@pytest.mark.parametrize("query", ["OC196", "масло 5w30", "фильтр масляный"])
async def test_avtoall_split_prices_and_metadata(transport, query):
    tile = """
    <div class="item product-item">
      <div class="image"><a href="#"><img src="/loader-vue.gif"></a><a href="/marksmenu/">Марки</a>
      <a href="/maslo-673037/"><img src="/loader-vue.gif" data-src="/oil.jpg"></a></div>
      <div class="item-name"><a href="/maslo-673037/">Масло 5W30</a></div>
      <span>Артикул:</span> <b>OC196</b><span>Производитель: Hyundai</span>
      <div class="price"><span>1 450 ₽ х4 в сплит</span><span class="price-internet">5 800 ₽</span></div>
      <button data-good-code="1234">В корзину</button></div>"""
    sold = tile.replace("673037", "777").replace("В корзину", "Нет в наличии")
    split = tile.replace("673037", "888").replace('<span class="price-internet">5 800 ₽</span>', "")
    fallback = tile.replace("673037", "999").replace(' class="price-internet"', "").replace(' data-good-code="1234"', "")
    html(transport, tile + sold + split + fallback, '<h1>Масло</h1><span class="price-internet">5 710 ₽</span>')
    connector = AvtoallConnector(transport)
    result = await connector.search(query)
    assert transport.http_get.await_args.args == (
        connector.origin + "/search/?GlobalFilterForm%5Bnamearticle%5D=" + quote_plus(query),)
    offer, other = result.offers
    assert (offer.price, offer.sku, offer.title) == (5800, "1234", "Масло 5W30")
    assert other.price == 5800 and other.sku == "999"
    assert offer.image_url == connector.origin + "/oil.jpg"
    assert result.products[0].brand == "Hyundai" and result.products[0].specifications["article"] == "OC196"
    assert (await connector.get_card(offer.url)).offers[0].price == 5710


async def test_emex_follow_makes_and_card(transport):
    item = {"id": 893, "make": "Alco Filters", "num": "OC196", "name": "Фильтр"}
    makes = [item, item, *({**item, "make": name} for name in ("B", "C", "D"))]
    result = {"originals": [{"offers": [
        {"price": {"value": 492, "currency": "RUB"}, "quantity": 4, "deliveryDays": 1},
        {"price": {"value": 12, "currency": "EUR"}}, {"price": 40, "quantity": 0}, {"price": -3},
    ]}]}
    transport.http_get.side_effect = [
        emex({"makes": {"list": makes}}), emex(result), emex({}), emex({}),
        emex({"originals": [{**item, "price": 488}]}), emex({"details": [{**item, "bestPrice": 475}]}),
    ]
    connector = EmexConnector(transport)
    search = await connector.search("OC196")
    first, *followups = transport.http_get.await_args_list
    assert first.args == (connector.origin + "/api/search/search2",)
    assert first.kwargs["params"] == {"detailNum": "OC196", "isHeaderSearch": "true", "showAll": "true",
                                      "searchSource": "direct", "searchString": "OC196", "locationId": "40809"}
    assert [call.kwargs["params"]["make"] for call in followups] == ["Alco Filters", "B", "C"]
    assert followups[0].args == (connector.origin + "/api/search/search",)
    offer, = search.offers
    assert offer.url == connector.origin + "/products/OC196/Alco%20Filters"
    assert offer.price == 492 and offer.sku == "OC196" and search.products[0].brand == "Alco Filters"
    assert search.products[0].specifications == {"quantity": "4", "deliveryDays": "1"}
    assert (await connector.get_card(offer.url)).offers[0].price == 488
    assert transport.http_get.await_args.kwargs["params"]["make"] == "Alco Filters"
    assert (await connector.get_card(connector.origin + "/products/OC196")).offers[0].price == 475


async def test_emex_symbol_price_delivery_and_points_retry(transport):
    item = {"make": "Alco Filters", "num": "OC196", "name": "Фильтр"}
    analog = {
        "detailNum": "OE11891", "make": "OECHI", "name": "Фильтр OE11891",
        "offers": [{
            "quantity": 27,
            "delivery": {"value": 7, "units": "дней"},
            "price": {"value": 357.14, "symbol": "₽", "symbolText": "руб."},
        }],
    }
    transport.http_get.side_effect = [
        emex({"makes": {"list": [item]}}),
        emex({"points": {"list": [{"locationId": 37361}]}}),
        emex({"analogs": [analog]}),
    ]
    connector = EmexConnector(transport)
    result = await connector.search("OC196")
    offer, = result.offers
    assert offer.price == Decimal("357.14") and offer.sku == "OE11891"
    assert result.products[0].specifications == {"quantity": "27", "deliveryDays": "7"}
    assert transport.http_get.await_args.kwargs["params"]["locationId"] == "37361"


@pytest.mark.parametrize("group", ["originals", "analogs", "replacements", "details"])
async def test_emex_direct_and_empty_text(transport, group):
    item = {"make": "Mann", "name": "Фильтр", "num": "MW68"}
    transport.http_get.side_effect = [
        emex({group: [{"displayPrice": "979 ₽", **item}, {"bestPrice": 1, **item, "currency": "USD"}],
              "makes": {"list": [item]}}), emex({"noResults": True}), emex({group: [item]}),
    ]
    connector = EmexConnector(transport)
    offer, = (await connector.search("MW68")).offers
    assert offer.price == 979
    for query in ("масло", "фильтр масляный"):
        result = await connector.search(query)
        assert result.outcome["status"] == "ok" and not result.offers and not result.errors
    assert transport.http_get.await_count == 3


async def test_bi_bi_tightest_tile_ruble_and_old_price(transport):
    tile = """<div class="tile"><a href="/product/e0000757118"><img src="/oil.jpg"></a>
      <a href="/product/e0000757118">Масло 5W30</a><span>5,0</span>
      <s>3 699 руб.</s> <span>2 849 руб.</span> В наличии</div>"""
    html_page = ('<div class="catalog-page-wrapper"><div class="catalog-page-wrapper__content">'
                 '<a href="/product/other">Другое</a> 10 ₽' + tile
                 + tile.replace("e0000757118", "e2").replace("В наличии", "Нет в наличии") + "</div></div>")
    transport.cdp_fetch.side_effect = [{"html": html_page}, {"html": "<h1>Масло</h1>2 800 руб. В наличии"}]
    connector = BiBiConnector(transport)
    offer, = (await connector.search("масло")).offers
    assert transport.cdp_fetch.await_args.args == (connector.origin + "/search/?q=" + quote_plus("масло"),)
    assert transport.cdp_fetch.await_args.kwargs == {
        "wait_selector": 'a[href*="/product/"]', "wait_ms": 2500, "scroll_steps": 1, "wait_for_challenge": False,
    }
    assert (offer.title, offer.rating, offer.price, offer.original_price) == ("Масло 5W30", 5, 2849, 3699)
    assert offer.image_url == connector.origin + "/oil.jpg"
    assert (await connector.get_card(offer.url)).offers[0].price == 2800


@pytest.mark.parametrize(("city", "prefix"), [
    ("Омск", "omsk."), ("OMSK", "omsk."), ("Москва", ""), ("Moscow", ""), ("СПБ", "spb."),
    ("Санкт-Петербург", "spb."), ("Novosibirsk", "nsk."), ("Екатеринбург", "ekb."),
    ("Казань", "kazan."), ("Krasnodar", "krasnodar."), ("Нижний Новгород", "nn."), ("Самара", "samara."),
    ("Chelyabinsk", "chelyabinsk."), ("Красноярск", "krasnoyarsk."), ("Уфа", "ufa."),
    ("Tyumen", "tyumen."), (None, ""), ("Неизвестный", ""),
])
def test_uteka_city_urls(transport, city, prefix):
    assert UtekaConnector(transport)._search_url("витамин C", city) == (
        f"https://{prefix}uteka.ru/search/?query=" + quote_plus("витамин C"))


async def test_uteka_unicode_concurrent_cities_and_card(transport):
    tile = """<div class="product-preview-detailed"><a href="/product/test/"><img src="/a.png"></a>
      <a href="/product/test/">Ибупрофен</a><span>Производитель: Завод</span> 4.7 50 отзывов
      <div>Цена от 92\u2008\u2008₽</div> В наличии в 934 аптеках</div>"""
    fallback = '<div><a href="/product/other/">Другой</a><span>1\u2009234\u202f\u200b\xa0₽</span></div>'
    html(transport, tile + fallback, tile, "<h1>Ибупрофен</h1> Цена от 90\u2008₽ В наличии в 3 аптеках Доставка 20 ₽")
    connector = UtekaConnector(transport)
    omsk, moscow = await asyncio.gather(connector.search("таблетки", city="Омск"), connector.search("таблетки"))
    assert transport.http_get.await_args_list[0].args == ("https://omsk.uteka.ru/search/?query=" + quote_plus("таблетки"),)
    offer, second = omsk.offers
    assert (offer.price, offer.rating, offer.reviews_count, second.price) == (92, 4.7, 50, 1234)
    assert offer.url == "https://omsk.uteka.ru/product/test/" and moscow.offers[0].url == "https://uteka.ru/product/test/"
    assert omsk.products[0].specifications["availability_note"] == "В наличии в 934 аптеках"
    assert omsk.products[0].brand == "Завод"
    detail = await connector.get_card(offer.url)
    assert transport.http_get.await_args.args == (offer.url,) and detail.offers[0].price == 90
    assert detail.products[0].specifications["availability_note"] == "В наличии в 3 аптеках"


async def test_uteka_card_aggregate_offer(transport):
    product = {"@type": "Product", "name": "Товар", "offers": {
        "@type": "AggregateOffer", "lowPrice": 85, "highPrice": 120, "priceCurrency": "RUB",
    }}
    html(transport, f'<script type="application/ld+json">{json.dumps(product)}</script><h1>Товар</h1>'
         '<div>В наличии в 22 аптеках</div>')
    result = await UtekaConnector(transport).get_card("https://omsk.uteka.ru/product/test/")
    assert result.offers[0].price == 85 and result.offers[0].availability == "in_stock"
    assert result.products[0].specifications["availability_note"] == "В наличии в 22 аптеках"


async def test_zdravcity_next_data(transport):
    def page(props):
        return '<script id="__NEXT_DATA__">' + json.dumps({"props": {"pageProps": props}}) + "</script>"

    item = {"sku": "353875", "url": "/p_nurofen-0253768.html", "name": "Нурофен Форте", "price": 381,
            "priceOld": 405, "availableForOrder": False, "availableForBooking": True, "maxQuantity": 0,
            "rating": 5, "brand": {"name": "НУРОФЕН"}, "mnns": [{"title": "Ибупрофен"}], "image": "/n.jpg"}
    sold = {**item, "url": "/p_other.html", "availableForBooking": False}
    html(transport, page({"products": [item, sold]}), page({"product": {**sold, "maxQuantity": 5, "priceOld": 200}}),
         page({"product": sold}))
    connector = ZdravcityConnector(transport)
    result = await connector.search("Нурофен")
    assert transport.http_get.await_args.args == (connector.origin + "/search/?what=" + quote_plus("Нурофен"),)
    offer, = result.offers
    assert (offer.price, offer.original_price, offer.sku, offer.rating) == (381, 405, "353875", 5)
    assert offer.image_url == connector.origin + "/n.jpg" and result.products[0].brand == "НУРОФЕН"
    assert result.products[0].specifications["active_ingredient"] == "Ибупрофен"
    detail, = (await connector.get_card(connector.origin + sold["url"])).offers
    assert detail.availability == "in_stock" and detail.original_price is None
    assert (await connector.get_card(detail.url)).offers[0].availability == "out_of_stock"


async def test_eapteka_metadata_and_fallback_prices(transport):
    tile = """<article class="listing-card" data-role="offer-item" data-id="7" data-xml-id="230912"
        data-oldma-item-serp-name="Витамин C" data-oldma-item-serp-price="480" data-oldma-item-serp-is-in-stock="1">
        <a href="/goods/id230912/">Витамин</a><span class="listing-card__price-new">490 ₽</span>
        <span class="listing-card__price-old">520 ₽</span><div>76 отзывов</div>
        <div>Бренд: Вита</div><div>Производитель: Завод</div></article>"""
    sold = tile.replace("230912", "230913").replace('in-stock="1"', 'in-stock="0"')
    fallback = tile.replace("230912", "230914").replace('data-oldma-item-serp-price="480"', "")
    html(transport, tile + sold + fallback)
    result = await EaptekaConnector(transport).search("витамин")
    assert transport.http_get.await_args.args == ("https://www.eapteka.ru/search/?q=" + quote_plus("витамин"),)
    offer, other = result.offers
    assert (offer.title, offer.price, offer.original_price, offer.sku) == ("Витамин C", 480, 520, "230912")
    assert offer.reviews_count == 76 and other.price == 490
    assert result.products[0].brand == "Вита" and result.products[0].specifications["manufacturer"] == "Завод"


async def test_asna_tracking_and_ad_text(transport):
    tile = """<div class="product_product__a"><a href="/cards/vitamin.html?erid=abc"><img src="/v.jpg"></a>
       <div class="product_infoBlock__b"><a href="/cards/vitamin.html?erid=xyz">Реклама ООО erid: xyz Витамин</a></div>
       Цена от 408 ₽ <button>Купить</button></div>"""
    html(transport, tile + tile.replace("vitamin", "sold").replace("Купить", "Нет в наличии"))
    connector = AsnaConnector(transport)
    offer, = (await connector.search("витамин")).offers
    assert transport.http_get.await_args.args == (connector.origin + "/search/?query=" + quote_plus("витамин"),)
    assert (offer.title, offer.price, offer.url) == ("Витамин", 408, connector.origin + "/cards/vitamin.html")
    assert offer.image_url == connector.origin + "/v.jpg"


@pytest.mark.parametrize(("connector_type", "path"), [
    (AvtoallConnector, "/maslo-673037/"), (BiBiConnector, "/product/e0000757118"),
    (UtekaConnector, "/product/test/"), (ZdravcityConnector, "/p_test.html"),
    (EaptekaConnector, "/goods/id230912/"), (AsnaConnector, "/cards/vitamin.html"),
])
@pytest.mark.parametrize("structured", [False, True])
async def test_card_routing_and_html(transport, connector_type, path, structured):
    connector = connector_type(transport)
    url = connector.origin + path
    assert adapter_for(url).name == connector.name and adapter_for(url).is_offer_url(url)
    assert (await connector.get_card("https://example.org" + path)).error == "invalid_product_url"
    assert (await connector.get_card(connector.origin + "/search/")).error == "invalid_product_url"
    data = {"@type": "Product", "name": "Товар", "offers": {
        "price": "499.90", "priceCurrency": "RUB", "availability": "https://schema.org/InStock",
    }}
    page = (f'<script type="application/ld+json">{json.dumps(data)}</script>' if structured else
            '<main><h1>Товар</h1><span itemprop="price">499,90 ₽</span><button>Купить</button></main>')
    if connector_type is BiBiConnector:
        transport.cdp_fetch.side_effect = [{"html": page}]
    else:
        html(transport, page)
    detail, = (await connector.get_card(url)).offers
    assert (detail.url, detail.title, detail.price) == (url, "Товар", Decimal("499.90"))


@pytest.mark.parametrize(("aliases", "expected"), [
    (["auto", "auto_parts", "autoparts", "parts", "авто", "автозапчасти", "запчасти"], AUTO_MARKETPLACES),
    (["pharmacy", "pharmacies", "apteka", "medicine", "аптеки", "аптека", "лекарства"], PHARMACY_MARKETPLACES),
])
def test_groups_and_default_targets(store, monkeypatch, aliases, expected):
    monkeypatch.delenv("RESEARCH_CONFIG", raising=False)
    settings = Settings.load()
    engine = Engine(settings, store)
    assert len(engine._shop_targets(None)) == 10 and MAX_MARKETPLACES >= 40
    assert len(engine._shop_targets(["all"])) == len(MARKETPLACE_DOMAINS) == 33
    assert settings.domains["omsk.uteka.ru"] == "RU"
    assert getattr(settings, aliases[0] + "_marketplaces") == list(expected)
    for alias in aliases:
        assert engine._shop_targets([alias.upper()]) == [(name, MARKETPLACE_DOMAINS[name]) for name in expected]
    for name in expected:
        domain = MARKETPLACE_DOMAINS[name]
        assert settings.domains[domain] == "RU" and settings.marketplaces[name] == domain
        assert Fetcher(settings, store).marketplace_enabled("https://" + domain)
    setattr(settings, aliases[0] + "_marketplaces", [expected[-1]])
    assert engine._shop_targets([aliases[0]]) == [(expected[-1], MARKETPLACE_DOMAINS[expected[-1]])]


def test_marketplace_aliases(settings, store):
    aliases = ["Автопитер", "автоолл", "автоалл", "емекс", "эмекс", "bibi", "bi-bi", "биби", "би-би", "авто49",
               "Ютека", "Здравсити", "Еаптека", "Сбер Еаптека", "СберЕаптека", "Асна"]
    engine = Engine(settings, store)
    assert [name for name, _ in engine._shop_targets(aliases)] == [*AUTO_MARKETPLACES, *PHARMACY_MARKETPLACES]
