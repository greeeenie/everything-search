from base64 import urlsafe_b64encode
from dataclasses import replace
from decimal import Decimal
from hashlib import sha256
import json
import sqlite3
from time import time
from unittest.mock import AsyncMock
from urllib.parse import parse_qs, quote, urlsplit

import httpx
import pytest

import server
from research_v2 import api
from research_v2.auth import gateway_app
from research_v2.config import GROCERY_MARKETPLACES, Settings
from research_v2.connectors import ConnectorTransport, NativeMarketplaceHub
from research_v2.connectors import fix_price
from research_v2.connectors.fix_price import FixPriceConnector, _parse_nuxt_state
from research_v2.connectors.lenta import LentaConnector
from research_v2.connectors.magnit import MagnitConnector
from research_v2.connectors.metro import MetroConnector
from research_v2.connectors.samokat import SamokatConnector
from research_v2.connectors.vkusvill import VkusVillConnector
from research_v2.connectors.yandex_lavka import YandexLavkaConnector
from research_v2.engine import Engine
from research_v2.fetching import Fetcher
from research_v2.network import AccessError
from research_v2.samokat_oauth import CALLBACK_PATH, CIMD_PATH, CONNECT_PATH, DEFAULT_SCOPE
from research_v2.shopping import MARKETPLACE_DOMAINS, adapter_for
from research_v2.store import Store


BASE = "https://search.example.com"
MILK = "Молоко 3,2%"
PINNED_IP = "93.184.215.14"


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for key in (
        "RESEARCH_MCP_TOKEN", "RESEARCH_API_TOKENS", "RESEARCH_TRUSTED_TUNNEL",
        "RESEARCH_SAMOKAT_ACCESS_TOKEN", "RESEARCH_SAMOKAT_REFRESH_TOKEN", "RESEARCH_SAMOKAT_SCOPES",
        "RESEARCH_SAMOKAT_CLIENT_ID", "RESEARCH_SAMOKAT_MCP_URL",
    ):
        monkeypatch.delenv(key, raising=False)
    return Settings(database=str(tmp_path / "catalog.sqlite3"), public_base_url=BASE, verify_egress=False)


def transport_for(settings, handler):
    return ConnectorTransport(
        settings, transport=httpx.MockTransport(handler), resolver=AsyncMock(return_value=PINNED_IP),
    )


def rpc(message, result, *, sse=False, headers=None):
    payload = {"jsonrpc": "2.0", "id": message["id"], "result": result}
    if sse:
        return httpx.Response(
            200, content=f"event: message\ndata: {{\"id\":0}}\n\ndata: {json.dumps(payload)}\n\n",
            headers={**(headers or {}), "Content-Type": "text/event-stream; charset=utf-8"},
        )
    return httpx.Response(200, json=payload, headers=headers)


def text_result(data):
    return {"content": [{"type": "text", "text": json.dumps(data)}]}


async def test_transport_post_is_pinned_bounded_and_never_follows_redirects(settings):
    captured = []

    def handler(request):
        captured.append(request)
        return httpx.Response(302, headers={"Location": "https://other.example.com"}, content=b"too large")

    transport = transport_for(replace(settings, max_bytes=3), handler)
    with pytest.raises(AccessError, match="response_too_large"):
        await transport.http_post("https://mcp.vkusvill.ru/mcp", json={"query": MILK})
    assert len(captured) == 1
    request = captured[0]
    assert request.url.host == PINNED_IP
    assert request.headers["host"] == "mcp.vkusvill.ru"
    assert request.extensions["sni_hostname"] == "mcp.vkusvill.ru"
    assert json.loads(request.content) == {"query": MILK}
    transport.resolver.assert_awaited_once_with("mcp.vkusvill.ru", 443)
    with pytest.raises(AccessError, match="ssrf_blocked"):
        await transport.http_post("http://127.0.0.1/mcp", json={})
    transport.settings.blocked_domains.append("vkusvill.ru")
    with pytest.raises(AccessError, match="source_policy_denied"):
        await transport.http_post("https://mcp.vkusvill.ru/mcp", json={})


@pytest.mark.parametrize("sse", [False, True])
async def test_vkusvill_anonymous_search_and_product_details(settings, sse):
    product = {
        "id": 173, "name": MILK + ", 1&nbsp;л", "unit": "шт",
        "price": {"current": 94, "currency": "RUB", "old": 105},
        "rating": {"average": 4.9, "count": 169209}, "url": "https://vkusvill.ru/goods/moloko-3-173/",
        "properties": [{"name": "Состав", "value": "Молоко<br>питьевое"}],
        "images": ["https://vkusvill.ru/images/milk.png"], "weight": "1 л",
    }
    calls = []

    def handler(request):
        assert request.method == "POST" and request.url.path == "/mcp"
        assert request.headers["Host"] == "mcp.vkusvill.ru"
        assert request.headers["Accept"] == "application/json, text/event-stream"
        assert request.headers["Content-Type"] == "application/json"
        assert request.headers["MCP-Protocol-Version"] == "2025-03-26"
        assert "authorization" not in request.headers
        message = json.loads(request.content)
        calls.append(message)
        if message["method"] == "initialize":
            assert message["params"]["protocolVersion"] == "2025-03-26"
            return rpc(message, {}, sse=sse, headers={"Mcp-Session-Id": "example-session"})
        assert request.headers["Mcp-Session-Id"] == "example-session"
        if message["method"] == "notifications/initialized":
            assert "id" not in message
            return httpx.Response(202)
        args = message["params"]
        if args["name"] == "vkusvill_products_search":
            assert args["arguments"] == {"q": MILK, "limit": 10}
            data = {"items": [product, {**product, "id": 22, "available": False}]}
        else:
            assert args == {"name": "vkusvill_product_details", "arguments": {"id": 173}}
            data = {**product, "description": "Питьевое молоко<br>1 л"}
        return rpc(message, text_result({"ok": True, "data": data}), sse=sse)

    connector = VkusVillConnector(transport_for(settings, handler))
    result = await connector.search(MILK, limit=2)
    assert result.outcome["status"] == "ok"
    assert len(result.offers) == 1
    offer = result.offers[0]
    assert (offer.title, offer.price, offer.original_price, offer.rating, offer.reviews_count) == (
        MILK + ", 1 л", 94, 105, 4.9, 169209,
    )
    assert result.products[0].specifications["Состав"] == "Молоко питьевое"
    for value in (offer.url, "173"):
        card = await connector.get_card(value)
        assert card.error is None
        assert card.offers[0].image_url == product["images"][0]
        assert card.products[0].specifications["description"] == "Питьевое молоко 1 л"
    assert (await connector.get_card("https://other.example.com/goods/moloko-173/")).error == "invalid_product_url"
    assert [call["method"] for call in calls] == [
        "initialize", "notifications/initialized", "tools/call", "tools/call", "tools/call",
    ]


@pytest.mark.parametrize(("response", "status", "error"), [
    (httpx.Response(403), "blocked", "http_403"),
    (httpx.Response(200, content="invalid"), "error", "mcp_invalid_response"),
])
async def test_vkusvill_upstream_error(settings, response, status, error):
    connector = VkusVillConnector(transport_for(settings, lambda request: response))
    result = await connector.search(MILK)
    assert result.outcome["status"] == status
    assert result.outcome["error_code"] == error
    assert (await connector.get_card("173")).error == error


async def test_vkusvill_sse_does_not_wait_for_server_to_close(settings):
    class EventStream(httpx.AsyncByteStream):
        def __init__(self, payload):
            self.payload = payload

        async def __aiter__(self):
            yield b"event: message\r\ndata:"
            yield self.payload
            yield b"\r\n\r\n"
            pytest.fail("MCP client continued reading after its JSON-RPC response")

    def handler(request):
        message = json.loads(request.content)
        if message["method"] == "notifications/initialized":
            return httpx.Response(202)
        result = text_result({"ok": True, "data": {"items": []}}) if message["method"] == "tools/call" else {}
        payload = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode()
        return httpx.Response(200, stream=EventStream(payload), headers={"Content-Type": "text/event-stream"})

    result = await VkusVillConnector(transport_for(settings, handler)).search(MILK)
    assert result.outcome["status"] == "ok" and not result.offers


LAVKA_TILE = """
<article><a href="/good/moloko" title="Мо­локо 3,2%"><img src="/images/milk.png"></a>
<span data-testid="weight">1 л</span><span>1 105 ₽</span>
<span>вместо обычной цены 1 209 ₽</span><button>В корзину</button></article>
"""


async def test_lavka_http_search_and_card_clean_titles_and_prices(settings):
    def handler(request):
        assert request.headers["host"] == "lavka.yandex.ru"
        if request.url.path == "/search":
            assert request.url.params["text"] == MILK
            return httpx.Response(200, text=LAVKA_TILE)
        assert request.url.path == "/good/moloko"
        return httpx.Response(200, text=(
            "<main><h1>Мо­локо&nbsp;3,2%</h1><span>105 ₽</span><del>109 ₽</del>"
            '<img src="/images/milk.png"><div class="weight">1 л</div></main>'
        ))

    transport = transport_for(settings, handler)
    transport.cdp_fetch = AsyncMock(side_effect=AssertionError("the HTTP page has an offer"))
    connector = YandexLavkaConnector(transport)
    result = await connector.search(MILK)
    assert result.outcome["fallback_used"] is False
    offer = result.offers[0]
    assert (offer.title, offer.price, offer.original_price) == (MILK, 1105, 1209)
    assert offer.image_url == "https://lavka.yandex.ru/images/milk.png"
    assert result.products[0].specifications["weight"] == "1 л"
    card = await connector.get_card(offer.url)
    assert (card.offers[0].price, card.offers[0].original_price) == (105, 109)
    transport.cdp_fetch.assert_not_awaited()


@pytest.mark.parametrize("http_status", [200, 403])
async def test_lavka_falls_back_to_public_cdp(settings, http_status):
    transport = transport_for(settings, lambda request: httpx.Response(http_status, text="<main></main>"))
    payload = json.dumps({"results": [{
        "name": MILK, "slug": "moloko", "price": 105, "available": True,
    }]})
    transport.cdp_fetch = AsyncMock(return_value={
        "html": f'<script type="application/json">{payload}</script>', "http_status": 200,
    })
    connector = YandexLavkaConnector(transport)
    result = await connector.search(MILK)
    assert result.outcome["fallback_used"] is True
    assert result.offers[0].price == 105
    assert transport.cdp_fetch.call_args.kwargs["wait_for_challenge"] is False
    card = await connector.get_card(result.offers[0].url)
    assert card.offers[0].title == MILK


METRO_PRODUCT = {
    "id": 609518, "article": 118082, "name": MILK, "slug": "moloko",
    "url": "/products/moloko", "images": ["https://cdn.metro-cc.ru/milk.png"], "rating": 4.8,
    "stocks": [{"prices": {"price": 219, "old_price": 249, "discount": 12},
                "value": 1610, "eshop_availability": True}],
}


@pytest.mark.parametrize("source", ["ssr_html", "ssr_metro_dom", "nuxt", "graphql"])
async def test_metro_search_and_card(settings, source):
    graphql_url = "https://supergraph.metro-cc.ru/graphql"
    if source == "nuxt":
        data = [{"items": 1}, [2], {"id": 3, "name": 4, "slug": 5, "stocks": 6}, 609518, MILK, "moloko",
                [7], {"prices": 8, "eshop_availability": 9}, {"price": 10, "old_price": 11}, True, 219, 249]
        html = '<script id="__NUXT_DATA__" type="application/json">' + json.dumps(data) + "</script>"
    elif source == "ssr_metro_dom":
        html = (
            f'<div class="catalog-2-level-product-card" data-sku="142281">'
            f'<a class="product-card-name" href="/products/moloko">{MILK}</a>'
            f'<span class="product-unit-prices__actual"><span class="product-price__sum-rubles">219</span>'
            f'<span class="ruble-PT">д</span></span>'
            f'<span class="product-unit-prices__old"><span class="product-price__sum-rubles">249</span>'
            f'<span class="ruble-PT">д</span></span></div>'
        )
    else:
        html = f'<article><a href="/products/moloko">{MILK}</a><span>219 ₽</span><s>249 ₽</s></article>'

    def handler(request):
        if request.url.path == "/search":
            assert request.url.params["q"] == MILK
        assert request.headers["host"] == "online.metro-cc.ru"
        if source == "graphql":
            return httpx.Response(200, text="<main></main>")
        return httpx.Response(200, text=html if request.url.path == "/search" or source == "nuxt" else (
            f"<main><h1>{MILK}</h1><span>219 ₽</span><s>249 ₽</s></main>"
        ))

    transport = transport_for(settings, handler)
    transport.cdp_fetch = AsyncMock(return_value={
        "http_status": 200, "captured_json": [
            {"url": graphql_url, "data": {"data": {"search": {"products": {"products": [METRO_PRODUCT]}}}}},
        ],
    })
    connector = MetroConnector(transport)
    search = await connector.search(MILK)
    offer = search.offers[0]
    assert (offer.price, offer.original_price, offer.availability) == (219, 249, "in_stock")
    assert search.outcome["fallback_used"] == (source == "graphql")
    assert (await connector.get_card(offer.url)).offers[0].price == 219
    if source == "graphql":
        assert offer.sku == "118082" and offer.rating == 4.8
        assert transport.cdp_fetch.call_args.kwargs["capture_json_patterns"] == ["supergraph.metro-cc.ru/graphql"]
    else:
        transport.cdp_fetch.assert_not_awaited()


FIX_PRICE_CARD = "https://fix-price.com/catalog/krasota-i-zdorove/p-3220758-shampun"
FIX_PRICE_IMAGE = "https://img.fix-price.com/shampun.jpg"


def fix_price_page(state, parameters="", arguments=""):
    return f"<script>window.__NUXT__=(function({parameters}){{return {state}}}({arguments}));</script>"


def test_fix_price_nuxt_literal_types_and_variable_substitution():
    script = (
        r"""window.__NUXT__=(function(a,b,$c,d){return """
        r"""{state:[a,{price:-9.9e1,active:b,none:null,missing:void 0,other:undefined},$c,d],"""
        r"""'1':'single\'quote',2:"\\\/\u0410\ud83d\udecd"};})"""
        r"""("Шампунь \"HAIR+\"\nновинка",false,["99.00",true],{nested:{path:"catalog\u002Fp-1"}});"""
    )
    assert _parse_nuxt_state(script) == {
        "state": [
            'Шампунь "HAIR+"\nновинка',
            {"price": -99, "active": False, "none": None, "missing": None, "other": None},
            ["99.00", True], {"nested": {"path": "catalog/p-1"}},
        ],
        "1": "single'quote",
        "2": "\\/А🛍",
    }


@pytest.mark.parametrize("script", [
    "window.__NUXT__=(function(){return {data:alert(1)}}());",
    "window.__NUXT__=(function(a){globalThis.changed=true;return {data:a}}(1));",
    "window.__NUXT__=(function(a){return {data:a}}({x:globalThis}));",
    "window.__NUXT__=(function(a,a){return {data:a}}(1,2));",
    "window.__NUXT__=(function(a){return {data:a}}());",
    "window.__NUXT__=(function(){return {data:a}}());",
    "window.__NUXT__=(function(){return {data:1+2}}());",
    "window.__NUXT__=(function(){return {data:1}}());otherCode();",
    r'window.__NUXT__=(function(){return {data:"\u123X"}}());',
    "window.__NUXT__=(function(){return {data:" + "1" * 130 + "}}());",
])
def test_fix_price_nuxt_rejects_nonliteral_and_malformed_input(script):
    assert _parse_nuxt_state(script) is None


def test_fix_price_nuxt_bounds_script_depth_and_expanded_values(monkeypatch):
    script = "window.__NUXT__=(function(a){return [a,a,a,a]}([1,2,3]));"
    monkeypatch.setattr(fix_price, "_MAX_SCRIPT", len(script) - 1)
    assert _parse_nuxt_state(script) is None
    monkeypatch.setattr(fix_price, "_MAX_SCRIPT", 1000)
    monkeypatch.setattr(fix_price, "_MAX_DEPTH", 2)
    assert _parse_nuxt_state("window.__NUXT__=(function(){return [[[1]]]}());") is None
    monkeypatch.setattr(fix_price, "_MAX_VALUES", 16)
    assert _parse_nuxt_state(script) is None
    assert _parse_nuxt_state("window.__NUXT__=(function(a){return [a]}([1,2,3]));") == [[1, 2, 3]]


async def test_fix_price_search_and_card_over_http(settings):
    state = (
        r'''{state:{catalog:{products:[{id:3220758,title:"Шампунь \"HAIR+\"",sku:"3220758",'''
        r'''url:"krasota-i-zdorove\u002Fp-3220758-shampun",image:{src:img,title:empty},'''
        r'''price:regular,specialPrice:{price:"90",activeTo:"2999-12-31"},active:yes,'''
        r'''brand:{id:152,title:brand},feedback:{rating:4.8,ratings:{count:12},reviews:{count:3}}},'''
        r'''{id:3220403,title:"Шампунь 515 мл",url:"/catalog/krasota-i-zdorove/p-3220403-shampun",'''
        r'''price:regular,specialPrice:{price:empty},availabilityType:"primary"},'''
        r'''{id:3220404,title:"Шампунь 600 мл",url:"https://fix-price.com/catalog/a/b/p-3220404-shampun",'''
        r'''price:regular,specialPrice:{price:"100"},active:yes},'''
        r'''{id:3220405,title:"Шампунь 400 мл",url:"/catalog/a/p-3220405-shampun",'''
        r'''price:regular,active:no,availabilityType:"primary"},'''
        r'''{id:3220406,title:"Сторонний товар",url:"https://fix-price.com.example.com/catalog/a/p-3220406",'''
        r'''price:regular,active:yes}]}}}'''
    )
    parameters = "empty,regular,yes,no,img,brand"
    arguments = r'null,"99.00",true,false,"https:\u002F\u002Fimg.fix-price.com\u002Fshampun.jpg","Floresan"'
    card = (
        r'''{state:{catalog:{recommendation:{product:{id:1,title:"Другой товар",price:"1"}},'''
        r'''product:{id:3220758,sku:"3220758",title:"Шампунь \"HAIR+\"",price:regular,'''
        r'''specialPrice:{price:"90"},active:yes,description:"<p>Для волос.</p>\n<p>400 мл.</p>",'''
        r'''images:[{src:img}],properties:[{title:"Страна производства",value:"Россия"}],'''
        r'''extraDescriptions:[{alias:"composition",value:"<b>Вода,</b> ароматизатор"}]}}}}'''
    )

    def handler(request):
        assert request.headers["host"] == "fix-price.com"
        if request.url.path == "/search":
            assert request.url.params["q"] == 'шампунь + "HAIR"'
            return httpx.Response(200, text=fix_price_page(state, parameters, arguments))
        assert request.url.path == urlsplit(FIX_PRICE_CARD).path
        return httpx.Response(200, text=fix_price_page(card, parameters, arguments))

    transport = transport_for(settings, handler)
    transport.cdp_fetch = AsyncMock()
    connector = FixPriceConnector(transport)
    result = await connector.search('шампунь + "HAIR"')
    assert [offer.sku for offer in result.offers] == ["3220758", "3220403", "3220404"]
    offer, regular, above_regular = result.offers
    assert offer.url == FIX_PRICE_CARD and offer.image_url == FIX_PRICE_IMAGE
    assert offer.title == 'Шампунь "HAIR+"' and result.products[0].brand == "Floresan"
    assert (offer.rating, offer.reviews_count, offer.availability) == (4.8, 3, "in_stock")
    assert (offer.price, offer.conditional_price, offer.price_scope) == (Decimal("99.00"), Decimal("90"), "public")
    assert offer.price_conditions == ["fix_price_card"] and offer.original_price is None
    for public in (regular, above_regular):
        assert public.price == Decimal("99.00") and public.conditional_price is None and not public.price_conditions
    assert regular.url == "https://fix-price.com/catalog/krasota-i-zdorove/p-3220403-shampun"
    assert above_regular.url == "https://fix-price.com/catalog/a/b/p-3220404-shampun"
    assert result.outcome["fallback_used"] is False

    details = await connector.get_card(FIX_PRICE_CARD)
    assert details.error is None and len(details.products) == 1
    assert details.products[0].specifications == {
        "description": "Для волос. 400 мл.",
        "Страна производства": "Россия",
        "composition": "Вода, ароматизатор",
    }
    assert details.offers[0].image_url == FIX_PRICE_IMAGE
    assert details.offers[0].price == Decimal("99.00")
    assert details.offers[0].conditional_price == Decimal("90")
    transport.cdp_fetch.assert_not_awaited()


@pytest.mark.parametrize("stock", ["active:flag", "inStock:flag", "isAvailable:0", "stocks:0"])
async def test_fix_price_filters_explicit_stock_markers_without_browser(settings, stock):
    item = (
        '{id:3220758,title:"Шампунь",url:"/catalog/krasota-i-zdorove/p-3220758-shampun",'
        'price:"99.00",availabilityType:"primary",' + stock + "}"
    )
    transport = transport_for(settings, lambda request: httpx.Response(
        200, text=fix_price_page("{products:[" + item + "],product:" + item + "}", "flag", "false"),
    ))
    transport.cdp_fetch = AsyncMock()
    connector = FixPriceConnector(transport)
    search = await connector.search("шампунь")
    assert not search.offers and search.outcome["status"] == "ok" and search.outcome["fallback_used"] is False
    card = await connector.get_card(FIX_PRICE_CARD)
    assert card.offers[0].availability == "out_of_stock"
    transport.cdp_fetch.assert_not_awaited()


@pytest.mark.parametrize("special", ["0", "-1", "99", "100", "undefined"])
async def test_fix_price_requires_positive_card_discount(settings, special):
    html = fix_price_page(
        '{products:[{title:"Шампунь",url:"/catalog/a/p-1",price:"99",specialPrice:{price:' + special + "}}]}",
    )
    transport = transport_for(settings, lambda request: httpx.Response(200, text=html))
    result = await FixPriceConnector(transport).search("шампунь")
    assert result.offers[0].price == Decimal("99")
    assert result.offers[0].conditional_price is None and not result.offers[0].price_conditions


@pytest.mark.parametrize(("http_status", "browser"), [(200, False), (200, True), (503, True)])
async def test_fix_price_dom_search_and_card_fallback(settings, http_status, browser):
    path = urlsplit(FIX_PRICE_CARD).path
    price = '<meta itemprop="price" content="149.00">'
    search_html = f'<article><a class="product-link" href="{path}">Шампунь</a>{price}</article>'
    card_html = f"<main><h1>Шампунь</h1>{price}</main>"
    invalid_state = fix_price_page("{product:someFunction()}")

    def handler(request):
        html = search_html if request.url.path == "/search" else card_html
        return httpx.Response(http_status, text=invalid_state if browser else invalid_state + html)

    transport = transport_for(settings, handler)
    transport.cdp_fetch = AsyncMock(side_effect=[
        {"html": search_html, "http_status": 200}, {"html": card_html, "http_status": 200},
    ])
    connector = FixPriceConnector(transport)
    search = await connector.search("шампунь")
    assert search.outcome["fallback_used"] is browser
    assert search.offers[0].url == FIX_PRICE_CARD and search.offers[0].price == Decimal("149.00")
    card = await connector.get_card(FIX_PRICE_CARD)
    assert card.error is None and card.offers[0].sku == "3220758" and card.offers[0].price == Decimal("149.00")
    if browser:
        assert [call.kwargs["wait_selector"] for call in transport.cdp_fetch.await_args_list] == [
            connector.link_selector, "h1",
        ]
    else:
        transport.cdp_fetch.assert_not_awaited()


def test_fix_price_shopping_adapter_only_identifies_product_paths():
    adapter = adapter_for(FIX_PRICE_CARD)
    assert adapter.name == "fix_price" and adapter.is_offer_url(FIX_PRICE_CARD)
    assert adapter.is_offer_url("https://fix-price.com/catalog/one/two/p-123-anything")
    assert not adapter.is_offer_url("https://fix-price.com/search?q=шампунь")


async def test_fix_price_nuxt_devalue_mutations_and_leading_dot_float(settings):
    script = (
        '<script>window.__NUXT__=(function(a,b){'
        'a.city="Москва";a.sample=.5;'
        'return {data:[{products:[{id:3114045,title:"Мыло",sku:"3114045",'
        'url:"spets-tsena-po-karte\\u002Fp-3114045-mylo",price:"116.00",'
        'specialPrice:{price:"105"},active:b}]}],meta:a}}({},true));</script>'
    )
    transport = transport_for(settings, lambda request: httpx.Response(200, text=script))
    result = await FixPriceConnector(transport).search("мыло")
    assert len(result.offers) == 1
    assert result.offers[0].price == Decimal("116.00")
    assert result.offers[0].conditional_price == Decimal("105")
    assert result.offers[0].price_conditions == ["fix_price_card"]


async def test_fix_price_native_search_on_no_auth_gateway(settings, monkeypatch):
    for key in ("RESEARCH_NO_AUTH", "RESEARCH_CONFIG", "RESEARCH_PUBLIC_BASE_URL"):
        monkeypatch.delenv(key, raising=False)
    shipping = replace(Settings.load(), database=settings.database, public_base_url="", api_tokens=[])
    html = fix_price_page(
        '{products:[{title:"Шампунь",url:"/catalog/a/p-1",price:"99",specialPrice:{price:"90"}}]}',
    )
    store = Store(shipping.database)
    hub = NativeMarketplaceHub(
        shipping, store, transport=transport_for(settings, lambda request: httpx.Response(200, text=html)),
    )
    engine = Engine(shipping, store, marketplace_hub=hub)
    monkeypatch.setattr(api, "get_engine", lambda: engine)
    app = gateway_app(server.mcp, shipping, no_auth=True)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8765",
    ) as client:
        status = (await client.get("/api/v1/status?quick=1")).json()
        assert status["auth"] == "none" and "fix_price" in status["grocery_marketplaces"]
        assert status["diy_marketplaces"] == shipping.diy_marketplaces
        assert status["books_marketplaces"] == shipping.books_marketplaces
        assert status["auto_marketplaces"] == shipping.auto_marketplaces
        assert status["pharmacy_marketplaces"] == shipping.pharmacy_marketplaces
        response = await client.post("/api/v1/products/search", json={
            "query": "шампунь", "marketplaces": ["фикс-прайс"],
        })
    assert response.status_code == 200
    result = response.json()
    assert result["source_outcomes"][0]["source"] == "fix_price"
    offer, = result["offers"]
    assert offer["marketplace"] == "fix_price" and Decimal(offer["price"]) == Decimal("99")
    assert Decimal(offer["conditional_price"]) == Decimal("90")
    assert offer["price_conditions"] == ["fix_price_card"]


MAGNIT_ID = "1000014681"
MAGNIT = {
    "id": MAGNIT_ID, "productId": MAGNIT_ID, "name": MILK, "price": 12999, "quantity": 68,
    "promotion": {"discountPercent": 13, "isPromotion": True, "oldPrice": 14999},
    "ratings": {"commentsCount": 402, "rating": 5},
    "gallery": [{"type": "IMAGE", "url": "https://images-foodtech.magnit.ru/milk.png"}],
}


@pytest.mark.parametrize("structured", [True, False])
async def test_magnit_kopecks_json_and_rubles_dom(settings, structured):
    url = f"https://magnit.ru/product/{MAGNIT_ID}-moloko/"

    async def browser(request_url, **options):
        assert any("webgate/v2/goods/search" == pattern for pattern in options["capture_json_patterns"])
        if request_url == url:
            html = f"<main><h1>{MILK}</h1><span>129,99 ₽</span><del>149,99 ₽</del></main>"
        else:
            assert parse_qs(urlsplit(request_url).query)["term"] == [MILK]
            html = f'<article><a href="{url}">{MILK}</a><span>129,99 ₽</span><del>149,99 ₽</del></article>'
        return {
            "html": html, "http_status": 200, "captured_json": [{
                "url": "https://magnit.ru/webgate/v2/goods/search", "data": {"items": [MAGNIT]},
            }] if structured else [],
        }

    transport = transport_for(settings, lambda request: pytest.fail("unexpected raw HTTP"))
    transport.cdp_fetch = AsyncMock(side_effect=browser)
    connector = MagnitConnector(transport)
    result = await connector.search(MILK)
    offer = result.offers[0]
    assert (offer.url, offer.sku, offer.price, offer.original_price) == (
        url, MAGNIT_ID, Decimal("129.99"), Decimal("149.99"),
    )
    if structured:
        assert (offer.rating, offer.reviews_count) == (5, 402)
    assert (await connector.get_card(url)).offers[0].price == Decimal("129.99")


async def test_magnit_json_without_dom_and_capture_failure(settings):
    transport = transport_for(settings, lambda request: pytest.fail("unexpected raw HTTP"))
    transport.cdp_fetch = AsyncMock(side_effect=[
        {"captured_json": [{"url": "https://magnit.ru/webgate/v1/goods", "data": [
            MAGNIT, {**MAGNIT, "id": "55", "quantity": 0},
        ]}]},
        {"error": "browser_timeout", "http_status": 408},
    ])
    connector = MagnitConnector(transport)
    result = await connector.search(MILK)
    assert [offer.url for offer in result.offers] == [f"https://magnit.ru/product/{MAGNIT_ID}"]
    assert (await connector.search(MILK)).outcome["status"] == "timeout"
    assert (await connector.get_card("https://unrelated.example.com/product/100/")).error == "invalid_product_url"


@pytest.mark.parametrize(("label", "other", "expected", "conditional"), [
    ("С Картой №1", "<span>221</span><sup>09</sup><span>-14%</span>", "221.09", "189.99"),
    ("По карте", "<s>221,09 ₽</s>", "221.09", "189.99"),
    ("По карте", "", "189.99", "189.99"),
    ("", "", "189.99", None),
])
async def test_lenta_split_price_and_card_condition(settings, label, other, expected, conditional):
    url = "https://lenta.com/product/moloko-671969/"
    html = f'''
    <article><a href="{url}"><span class="product-card_title">{MILK}</span></a>
    <div class="product-card_middle-content"><span>950г</span><span>{label}</span>
    <div><span>189</span><sup>99</sup><span>₽</span></div>{other}</div></article>
    '''
    transport = transport_for(settings, lambda request: pytest.fail("unexpected raw HTTP"))
    transport.cdp_fetch = AsyncMock(return_value={"http_status": 200, "html": html})
    connector = LentaConnector(transport)
    result = await connector.search("молоко/сливки 2.5%")
    assert transport.cdp_fetch.call_args.args[0] == "https://lenta.com/search/" + quote("молоко сливки 2.5", safe="") + "/"
    offer = result.offers[0]
    assert offer.price == Decimal(expected)
    assert offer.conditional_price == (Decimal(conditional) if conditional else None)
    assert offer.price_conditions == (["lenta_card"] if conditional else [])
    assert offer.price_scope == ("conditional" if conditional == expected else "public")
    assert offer.sku == "671969"
    assert result.products[0].specifications["weight"] == "950г"


async def test_lenta_captured_catalog_and_ld_json_card_keep_loyalty_price_conditional(settings):
    url = "https://lenta.com/product/moloko-671969/"
    transport = transport_for(settings, lambda request: pytest.fail("unexpected raw HTTP"))
    ld_json = {
        "@type": "Product", "name": MILK, "url": url, "offers": {
            "@type": "Offer", "price": 189.99, "priceCurrency": "RUB", "availability": "https://schema.org/InStock",
        },
    }
    transport.cdp_fetch = AsyncMock(side_effect=[
        {"captured_json": [{"url": "https://lenta.com/api-gateway/v1/catalog/items", "data": {
            "items": [{"id": 671969, "url": url, "name": MILK, "price": 189.99, "regularPrice": 221.09,
                       "cardPrice": 189.99, "available": True}],
        }}]},
        {"html": f'<script type="application/ld+json">{json.dumps(ld_json)}</script>' +
                 f"<main><h1>{MILK}</h1><div>По карте <b>189</b><sup>99</sup> ₽</div></main>"},
    ])
    connector = LentaConnector(transport)
    offer = (await connector.search(MILK)).offers[0]
    assert offer.price == Decimal("221.09")
    card = await connector.get_card(url)
    assert card.offers[0].price_scope == "conditional"
    assert card.offers[0].conditional_price == Decimal("189.99")


async def test_samokat_unconfigured_is_skipped_and_breaker_stays_closed(settings):
    transport = transport_for(settings, lambda request: pytest.fail("unconfigured connector made a request"))
    hub = NativeMarketplaceHub(settings, Store(settings.database), transport)
    connector = hub.connectors["samokat"]
    for _ in range(4):
        _, _, outcomes, _ = await hub.compare(MILK, ["samokat"])
        assert outcomes[0]["status"] == "skipped"
        assert outcomes[0]["error_code"] == "samokat_auth_required"
        assert CONNECT_PATH in outcomes[0]["detail"]
    assert (await connector.get_card("milk")).error == "samokat_auth_required"
    assert not hub._is_open("samokat")


def tool(tool_name, **params):
    return {"name": tool_name, "inputSchema": {"type": "object", "properties": {
        key: {"type": value} for key, value in params.items()
    }}}


SAMOKAT_TOOLS = [
    tool("catalog_list", name="string"), tool("add_product_to_cart", query="string"),
    tool("search_showcase_items", searchQuery="string", page_size="integer"),
    tool("get_product_details", productId="integer"),
]


async def test_samokat_cimd_pkce_status_and_disconnect(settings):
    settings.api_tokens = ["test:example-gateway-key"]
    auth = {"X-API-Key": "example-gateway-key"}
    forms = []

    def handler(request):
        if request.headers["host"] == "auth.samokat.ru":
            forms.append((request.url.path, parse_qs(request.content.decode())))
            if request.url.path.endswith("/revoke"):
                return httpx.Response(200)
            return httpx.Response(200, json={
                "access_token": "example-upstream-access", "refresh_token": "example-upstream-refresh",
                "expires_in": 3600, "token_type": "Bearer",
            })
        assert request.headers["authorization"] == "Bearer example-upstream-access"
        body = json.loads(request.content)
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        return rpc(body, {"tools": SAMOKAT_TOOLS} if body["method"] == "tools/list" else {})

    connector = SamokatConnector(transport_for(settings, handler))
    app = gateway_app(server.mcp, settings, samokat=connector)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
        metadata = await client.get(CIMD_PATH)
        assert metadata.json() == {
            "client_id": BASE + CIMD_PATH, "client_name": "Everything Search", "redirect_uris": [BASE + CALLBACK_PATH],
            "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
            "token_endpoint_auth_method": "none", "scope": DEFAULT_SCOPE,
        }
        form = await client.get(CONNECT_PATH)
        assert form.status_code == 200 and 'type="password"' in form.text
        assert "form-action" not in form.headers["content-security-policy"]
        assert (await client.post(CONNECT_PATH, data={"api_token": "wrong"})).status_code == 401
        assert (await client.get("/integrations/samokat/status")).status_code == 401
        assert (await client.post("/integrations/samokat/disconnect")).status_code == 401
        initial = (await client.get("/api/v1/status?quick=1", headers=auth)).json()
        assert initial["samokat_oauth_connected"] is False
        assert initial["grocery_marketplaces"] == list(GROCERY_MARKETPLACES)
        begin = await client.post(CONNECT_PATH, data={"api_token": "example-gateway-key"})
        assert begin.status_code == 302
        cookie = begin.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=lax" in cookie and "secure" in cookie
        location = urlsplit(begin.headers["location"])
        assert (location.hostname, location.path) == ("auth.samokat.ru", "/oauth2/authorize")
        params = parse_qs(location.query)
        assert params["resource"] == ["https://ai.samokat.ru/mcp"]
        assert params["client_id"] == [BASE + CIMD_PATH]
        assert params["redirect_uri"] == [BASE + CALLBACK_PATH]
        assert params["scope"] == [DEFAULT_SCOPE]
        assert params["code_challenge_method"] == ["S256"] and params["response_type"] == ["code"]
        invalid = await client.get(CALLBACK_PATH, params={"state": "wrong", "code": "example-code"})
        assert invalid.status_code == 400
        callback_params = {"state": params["state"][0], "code": "example-code"}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as other_browser:
            assert (await other_browser.get(CALLBACK_PATH, params=callback_params)).status_code == 400
        assert forms == []
        completed = await client.get(CALLBACK_PATH, params=callback_params)
        assert completed.status_code == 200 and "Samokat is connected" in completed.text
        assert "example-upstream" not in completed.text
        assert completed.headers["cache-control"] == "no-store"
        path, token_form = forms[0]
        assert path == "/oauth2/token"
        verifier = token_form.pop("code_verifier")[0]
        challenge = urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
        assert params["code_challenge"] == [challenge]
        assert token_form == {
            "client_id": [BASE + CIMD_PATH], "code": ["example-code"],
            "grant_type": ["authorization_code"], "redirect_uri": [BASE + CALLBACK_PATH],
        }
        assert (await client.get(CALLBACK_PATH, params=callback_params)).status_code == 400
        status = (await client.get("/integrations/samokat/status?probe=1", headers=auth)).json()
        assert status["connected"] and status["expires_at"] > time()
        assert status["scope"] == DEFAULT_SCOPE and status["connect_url"] == BASE + CONNECT_PATH
        assert {"name": "get_product_details", "parameters": ["productId"]} in status["tools"]
        assert "example-upstream" not in json.dumps(status)
        with sqlite3.connect(settings.database) as db:
            assert db.execute("SELECT provider, scope FROM upstream_oauth_tokens").fetchall() == [
                ("samokat", DEFAULT_SCOPE),
            ]
        restarted = SamokatConnector(transport_for(settings, handler))
        assert (await restarted.oauth.access_token()) == "example-upstream-access"
        assert (await client.get("/api/v1/status?quick=1", headers=auth)).json()["samokat_oauth_connected"] is True
        assert (await client.post("/integrations/samokat/disconnect", headers=auth)).json() == {"connected": False}
        assert restarted.oauth.current_token() is None
        assert [form["token_type_hint"][0] for _, form in forms[1:]] == ["refresh_token", "access_token"]


async def test_samokat_no_auth_connect_redirect_and_public_status(settings):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=gateway_app(server.mcp, settings, no_auth=True)), base_url=BASE,
    ) as client:
        assert (await client.get(CONNECT_PATH)).status_code == 302
        assert (await client.get("/integrations/samokat/status")).json()["connected"] is False


async def test_samokat_invalid_token_exchange_does_not_store_or_leak_upstream_body(settings):
    connector = SamokatConnector(transport_for(
        settings, lambda request: httpx.Response(400, json={"error_description": "upstream-private-message"}),
    ))
    app = gateway_app(server.mcp, settings, no_auth=True, samokat=connector)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=BASE) as client:
        start = await client.get(CONNECT_PATH)
        state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
        callback = await client.get(CALLBACK_PATH, params={"state": state, "code": "example-code"})
        assert callback.status_code == 502
        assert "upstream-private-message" not in callback.text
        assert connector.oauth.current_token() is None


@pytest.mark.parametrize("mode", ["proactive", "401", "still_401"])
async def test_samokat_dynamic_catalog_and_refresh(settings, monkeypatch, mode):
    monkeypatch.setenv("RESEARCH_SAMOKAT_ACCESS_TOKEN", "example-expiring")
    monkeypatch.setenv("RESEARCH_SAMOKAT_REFRESH_TOKEN", "example-refresh")
    monkeypatch.setenv("RESEARCH_SAMOKAT_CLIENT_ID", BASE + "/client.json")
    monkeypatch.setenv("RESEARCH_SAMOKAT_MCP_URL", "https://ai.samokat.ru/mcp-catalog")
    calls = []
    search_row = {
        "productId": 77, "title": MILK, "currentPrice": 129.99, "oldPriceKopecks": 14999,
        "rating": {"value": 4.8}, "reviewsCount": 11, "quantity": 8,
        "brand": "Example", "imageUrl": "https://samokat.ru/images/milk.png", "weight": "1 л",
    }

    def handler(request):
        if request.headers["host"] == "auth.samokat.ru":
            assert request.url.path == "/oauth2/token"
            assert parse_qs(request.content.decode()) == {
                "grant_type": ["refresh_token"], "refresh_token": ["example-refresh"],
                "client_id": [BASE + "/client.json"],
            }
            calls.append("refresh")
            return httpx.Response(200, json={"access_token": "example-current", "expires_in": 3600})
        body = json.loads(request.content)
        calls.append(body["method"])
        assert request.url.path == "/mcp-catalog"
        assert request.headers["mcp-protocol-version"] == "2025-03-26"
        if request.headers["authorization"] == "Bearer example-expiring" or mode == "still_401":
            return httpx.Response(401)
        assert request.headers["authorization"] == "Bearer example-current"
        if body["method"] == "initialize":
            return rpc(body, {}, headers={"Mcp-Session-Id": "example-session"})
        assert request.headers["mcp-session-id"] == "example-session"
        if body["method"] == "notifications/initialized":
            return httpx.Response(202)
        if body["method"] == "tools/list":
            return rpc(body, {"tools": SAMOKAT_TOOLS})
        if body["params"]["name"] == "search_showcase_items":
            assert body["params"]["arguments"] == {"searchQuery": MILK, "page_size": 6}
            data = {"structuredContent": {"products": [search_row, {
                **search_row, "productId": 78, "available": False,
            }]}}
        else:
            assert body["params"] == {"name": "get_product_details", "arguments": {"productId": 77}}
            data = text_result({"data": {**search_row, "description": "Молоко<br>питьевое"}})
        return rpc(body, data, sse=True)

    connector = SamokatConnector(transport_for(settings, handler))
    if mode == "proactive":
        connector.oauth._save(replace(connector.oauth.current_token(), expires_at=time() + 30))
    result = await connector.search(MILK, limit=6)
    assert calls.count("refresh") == 1
    if mode == "still_401":
        assert result.outcome["status"] == "blocked"
        assert result.outcome["error_code"] == "samokat_token_expired"
        return
    assert result.outcome["status"] == "ok" and len(result.offers) == 1
    offer = result.offers[0]
    assert (offer.price, offer.original_price, offer.rating, offer.reviews_count) == (
        Decimal("129.99"), Decimal("149.99"), 4.8, 11,
    )
    assert offer.url == "https://samokat.ru/product/77"
    card = await connector.get_card(offer.url)
    assert card.products[0].specifications["description"] == "Молоко питьевое"
    assert calls.count("tools/list") == 1
    assert connector.oauth.current_token().refresh_token == "example-refresh"
    assert (await connector.get_card("https://example.com/product/77")).error == "invalid_product_url"


async def test_samokat_reloads_tools_on_error_and_card_search_fallback_matches_id(settings, monkeypatch):
    monkeypatch.setenv("RESEARCH_SAMOKAT_ACCESS_TOKEN", "example-upstream-access")
    calls = []

    def handler(request):
        message = json.loads(request.content)
        calls.append(message["method"])
        if message["method"] == "notifications/initialized":
            return httpx.Response(202)
        if message["method"] == "tools/list":
            name = "search_catalog" if calls.count("tools/list") == 1 else "find_showcase_products"
            return rpc(message, {"tools": [tool(name, query="string")]})
        if message["method"] == "tools/call":
            if message["params"]["name"] == "search_catalog":
                return rpc(message, {"isError": True})
            assert message["params"]["arguments"] == {"query": "milk"}
            return rpc(message, text_result({"items": [
                {"slug": "other", "name": "Сливки", "price": 99},
                {"slug": "milk", "name": MILK, "price": {"kopecks": 12999}},
            ]}))
        return rpc(message, {})

    connector = SamokatConnector(transport_for(settings, handler))
    assert (await connector.search(MILK)).outcome["error_code"] == "mcp_rpc_error"
    card = await connector.get_card("milk")
    assert len(card.offers) == 1
    assert card.offers[0].sku == "milk" and card.offers[0].price == Decimal("129.99")
    assert calls.count("tools/list") == 2


@pytest.mark.parametrize("group", ["groceries", "grocery", "food", "продукты"])
def test_marketplace_groups_aliases_and_default_settings(settings, group, monkeypatch):
    monkeypatch.delenv("RESEARCH_CONFIG", raising=False)
    shipping = Settings.load()
    assert len(shipping.enabled_marketplaces) == 10 and len(shipping.marketplaces) == 33
    assert shipping.grocery_marketplaces == list(GROCERY_MARKETPLACES)
    assert shipping.marketplaces["fix_price"] == "fix-price.com"
    assert shipping.domains["fix-price.com"] == shipping.domains["api.fix-price.com"] == "RU"
    engine = Engine(replace(settings, marketplaces=shipping.marketplaces, enabled_marketplaces=shipping.enabled_marketplaces))
    assert [source for source, _ in engine._shop_targets(None)] == shipping.enabled_marketplaces
    aliases = ["лавка", group, "самокат", "вкусвилл", "VV", "lavka", "лента", "магнит", "метро"]
    assert [source for source, _ in engine._shop_targets(aliases)] == [
        "yandex_lavka", "vkusvill", "lenta", "magnit", "metro", "fix_price", "samokat",
    ]
    assert [source for source, _ in engine._shop_targets(["all"])] == list(shipping.marketplaces)
    engine.settings.grocery_marketplaces = ["metro", "lenta"]
    assert engine._shop_targets([group]) == [("metro", "online.metro-cc.ru"), ("lenta", "lenta.com")]
    assert len(engine._shop_targets([f"s{i}.example.com" for i in range(40)])) == 40
    with pytest.raises(ValueError, match="At most 40 marketplaces"):
        engine._shop_targets([f"s{i}.example.com" for i in range(41)])
    for name in GROCERY_MARKETPLACES:
        assert adapter_for("https://" + MARKETPLACE_DOMAINS[name]).name == name
        assert Fetcher(shipping, engine.store).marketplace_enabled("https://" + MARKETPLACE_DOMAINS[name])
