from typing import get_args
from unittest.mock import AsyncMock

import httpx
import pytest
from starlette.applications import Starlette

import server
from research_v2 import api, tools
from research_v2.config import (
    AUTO_MARKETPLACES, BOOKS_MARKETPLACES, DIY_MARKETPLACES, GROCERY_MARKETPLACES, PHARMACY_MARKETPLACES,
    Settings,
)
from research_v2.engine import Engine
from research_v2.routing import Category, classify_query


CASES = {
    "pharmacy": [
        "где дешевле купить нурофен в Омске", "НУРОФЕН 400мг", "Смекта", "Ибупрофен 200 мг",
        "Но-шпа", "свечи ректальные", "назальный спрей", "спрей назальный", "капли в нос",
        "глазные капли", "капли глазные", "электронный тонометр", "аптеки в центре",
        "мазь от ушибов", "детская суспензия", "ампулы", "таблетки от кашля", "капсулы",
        "пластырь", "бинт", "сироп от кашля", "небулайзер", "глюкометр", "Магне B6",
        "магний В6", "витамин D3", "Омега-3", "Тантум Верде", "Аква Марис", "АЦЦ",
        "препарат 50 мкг", "цена Нурофена", "paracetamol", "ibuprofen 400 mg", "nasal spray", "vitamin C",
    ],
    "auto": [
        "моторное масло 5w30", "масло 5W-40", "0w20", "10W 40", "трансмиссионное масло",
        "масло моторное", "фильтр масляный OC196", "фильтр масляный", "масляный фильтр",
        "салонный фильтр", "свечи зажигания", "тормозные колодки", "колодки передние",
        "фильтр АКПП", "антифриз", "рулевой наконечник", "стойка амортизатора", "ремень ГРМ",
        "щётки стеклоочистителя", "шрус", "запчасти Mahle", "фильтр MANN-FILTER",
        "масло Shell Helix", "масло Mobil 1", "OC196", "MAHLE OC 196", "HU 719X", "LX1234",
        "oil filter", "brake pads", "engine oil", "spark plugs",
    ],
    "diy": [
        "шуруповёрт Makita 18В", "шуруповерт Makita", "Makita DDF484Z", "DeWalt DCD 791",
        "Metabo BS 18", "Интерскол ДА-18", "Зубр набор сверл", "Knauf смесь",
        "Перфоратор", "УШМ 125 мм", "торцовочная пила", "электроинструмент", "дрель",
        "гайковёрт", "лазерный уровень", "строительный фен", "клей Ceresit", "шпатлёвка",
        "шпаклевка", "гипсокартон", "цемент", "саморезы", "монтажная пена", "смеситель",
        "кабель ВВГнг", "автоматический выключатель", "отвёртка", "cordless drill", "angle grinder",
    ],
    "books": [
        "книга Дюна Фрэнк Герберт", "книги по истории", "учебник алгебры", "аудиокнига",
        "электронная книга", "комиксы", "манга Берсерк", "энциклопедия", "рабочая тетрадь",
        "словарь", "твёрдая обложка", "роман Мастер и Маргарита", "издательство АСТ",
        "ISBN 978-0-441-17271-9", "Dune paperback", "book Dune", "English dictionary",
    ],
    "groceries": [
        "молоко 3.2%", "масло сливочное", "сливочное масло", "оливковое масло", "яйца куриные",
        "десяток яиц", "кефир", "сметана", "творог", "йогурт", "сыр", "хлеб", "мука пшеничная",
        "гречка", "рис басмати", "макароны", "куриное филе", "говядина", "пельмени", "сёмга",
        "помидоры", "картошка", "бананы", "яблоки", "шоколад", "печенье", "кофе в зёрнах",
        "чай чёрный", "сок яблочный", "вода питьевая", "доставка продуктов", "milk", "olive oil",
    ],
    "general": [
        "Wanbo Cube 2 Pro", "Keenetic Hopper", "iPhone 16 Pro", "TP-Link TL-SG1016DE", "RTX 5070",
        "Sony WH-1000XM5", "Samsung Galaxy Tab S9", "MikroTik hEX S", "фильтр для воды",
        "свечи ароматические", "масло", "шампунь", "точные весы 500 мг", "200мкг", "PC OC196",
        "TP-Link MW300", "роутер MW 301", "RTX OC 12", "длинный запрос про OC196",
        "мангал", "манго", "молокоотсос", "таблетки для посудомоечной машины",
        "капсулы для стирки", "капсульная кофемашина", "Samsung tablet", "Metabo", "Mahle", "MANN-FILTER",
        "мягкий чехол", "GeForce OC 12", "Mercusys MW301R", "BenQ MW550", "", None,
    ],
}


@pytest.mark.parametrize(("query", "expected"), [
    (query, category) for category, queries in CASES.items() for query in queries
])
def test_classification(query, expected):
    assert classify_query(query) == expected


def test_combined_fields_and_priority():
    assert classify_query(None, model="OC 196") == "auto"
    assert classify_query("MAHLE OC 196", model="MAHLE OC 196") == "auto"
    assert classify_query("купить", model="Нурофен", specifications={"вкус": "апельсин"}) == "pharmacy"
    assert classify_query("масло", specifications={"вязкость": "5W-30"}) == "auto"
    assert classify_query("Дюна", specifications={"ISBN": "9780441172719"}) == "books"
    assert classify_query("Makita", specifications={"тип": "ШУРУПОВЁРТ"}) == "diy"
    assert classify_query("кабель", specifications={"тип": "USB", "мощность": "30W"}) == "general"


@pytest.fixture
def engine(store, monkeypatch):
    monkeypatch.delenv("RESEARCH_CONFIG", raising=False)
    settings = Settings.load()
    settings.native_search_marketplaces = []
    discovery = AsyncMock()
    discovery.search.return_value = ([], [])
    return Engine(settings, store, discovery=discovery)


ROUTES = [
    ("нурофен 400мг", "pharmacy", [*PHARMACY_MARKETPLACES]),
    ("шуруповерт Makita", "diy", [*DIY_MARKETPLACES, "ozon", "wildberries", "yandex_market"]),
    ("книга Дюна", "books", [*BOOKS_MARKETPLACES, "ozon", "wildberries"]),
    ("масло 5w30", "auto", [*AUTO_MARKETPLACES, "ozon", "wildberries"]),
    ("молоко 3.2%", "groceries", [*GROCERY_MARKETPLACES]),
    ("Wanbo Cube 2 Pro", "general", None),
]


@pytest.mark.parametrize("method", ["search_products", "compare_prices"])
@pytest.mark.parametrize(("query", "category", "markets"), ROUTES)
@pytest.mark.parametrize("explicit", [False, True])
async def test_routes(engine, method, query, category, markets, explicit):
    if markets is None:
        markets = engine.settings.enabled_marketplaces
        assert len(markets) == 10
    kwargs = {"category": category} if explicit else {}
    result = await getattr(engine, method)("Нурофен" if explicit else query, **kwargs)
    assert result["routing"] == {
        "mode": "explicit_category" if explicit else "auto_detected",
        "category": category, "marketplaces": markets,
    }
    assert engine.discovery.search.await_args.args[1] == [engine.settings.marketplaces[m] for m in markets]


@pytest.mark.parametrize("method", ["search_products", "compare_prices"])
async def test_explicit_and_invalid_categories(engine, method):
    search = getattr(engine, method)
    for category in ("all", " ВСЁ "):
        result = await search("Нурофен", marketplaces=[], category=category)
        assert result["routing"] == {
            "mode": "explicit_category", "category": "all", "marketplaces": list(engine.settings.marketplaces),
        }
        assert len(result["routing"]["marketplaces"]) == 33
    with pytest.raises(ValueError, match="Unknown category"):
        await search("Нурофен", category="unknown")


@pytest.mark.parametrize("method", ["search_products", "compare_prices"])
@pytest.mark.parametrize("markets", [["diy"], ["groceries"], ["all"], ["wb", "ozon", "wildberries"]])
async def test_explicit_marketplaces_keep_exact_expansion(engine, method, markets):
    expected = [name for name, _ in engine._shop_targets(markets)]
    for category in (None, "books", "unknown"):
        result = await getattr(engine, method)("Нурофен", marketplaces=markets, category=category)
        assert result["routing"] == {
            "mode": "explicit_marketplaces", "category": None, "marketplaces": expected,
        }


async def test_custom_groups_aliases_and_deduplication(engine):
    engine.settings.diy_marketplaces = ["maxidom", "wb", "ozon"]
    result = await engine.search_products("товар", category=" СТРОЙКА ")
    assert result["routing"] == {
        "mode": "explicit_category", "category": "diy",
        "marketplaces": ["maxidom", "wildberries", "ozon", "yandex_market"],
    }
    result = await engine.compare_prices("товар", category="аптеки")
    assert result["routing"]["marketplaces"] == list(PHARMACY_MARKETPLACES)


async def test_search_uses_all_fields_and_empty_marketplaces(engine):
    for query, model, specs, expected in [
        ("книга", "Дюна", None, "books"),
        ("товар", "Нурофен", None, "pharmacy"),
        ("товар", "неизвестно", {"тип": "молоко"}, "groceries"),
    ]:
        result = await engine.search_products(query, model, [], specifications=specs)
        assert result["routing"]["category"] == expected
        assert result["routing"]["mode"] == "auto_detected"


async def test_native_compare_receives_selected_stores_and_city(engine):
    hub = AsyncMock()
    hub.known_marketplaces = set(engine.settings.marketplaces)
    hub.compare.return_value = ([], [], [], [])
    engine.marketplace_hub = hub
    result = await engine.compare_prices("MAHLE OC 196", None, "Омск")
    expected = [*AUTO_MARKETPLACES, "ozon", "wildberries"]
    hub.compare.assert_awaited_once_with("MAHLE OC 196", expected, model="MAHLE OC 196", limit=12, city="Омск")
    assert result["routing"]["marketplaces"] == expected
    engine.discovery.search.assert_not_awaited()


@pytest.mark.parametrize(("endpoint", "field", "schema"), [
    ("search", "query", "ProductSearch"), ("compare", "model", "ProductCompare"),
])
async def test_rest_category_and_openapi(engine, monkeypatch, endpoint, field, schema):
    monkeypatch.setattr(api, "get_engine", lambda: engine)
    base = "https://search.example"
    app = Starlette(routes=api.api_routes(engine.settings, lambda scope: base))
    path = "/api/v1/products/" + endpoint
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base) as client:
        document = (await client.get("/openapi.json")).json()
        properties = document["components"]["schemas"][schema]["properties"]
        assert properties["category"]["anyOf"][0]["enum"] == list(get_args(Category))
        response = await client.post(path, json={field: "Нурофен", "category": "general"})
        assert response.status_code == 200
        assert response.json()["routing"]["category"] == "general"
        response = await client.post(path, json={field: "Нурофен"})
        assert response.json()["routing"]["category"] == "pharmacy"
        response = await client.post(path, json={field: "Нурофен", "category": "invalid"})
        assert response.status_code == 422
        assert response.json()["detail"][0]["loc"] == ["category"]


@pytest.mark.parametrize(("name", "field"), [("search_products", "query"), ("compare_prices", "model")])
async def test_mcp_schema_and_forwarding(engine, monkeypatch, name, field):
    monkeypatch.setattr(tools, "get_engine", lambda: engine)
    tool = next(item for item in await server.mcp.list_tools() if item.name == name)
    category = tool.inputSchema["properties"]["category"]
    assert category["anyOf"][0]["enum"] == list(get_args(Category))
    assert "auto-detection" in category["description"]
    _, result = await server.mcp.call_tool(name, {field: "Нурофен", "category": "books", "city": "Омск"})
    assert result["routing"]["category"] == "books"
    assert result["city"] == "Омск"
