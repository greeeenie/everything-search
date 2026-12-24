from typing import Annotated, Literal
from typing import Any

from mcp.types import ToolAnnotations
from pydantic import Field

from .engine import get_engine
from .routing import Category as ProductCategory

Query = Annotated[str, Field(min_length=1, max_length=300)]
Category = ProductCategory | None
CATEGORY_DESCRIPTION = (
    "Infer from the request: pharmacy for medicines, auto for vehicle parts and oils, diy for tools "
    "and renovation, books for publications, groceries for food, general for electronics and other goods. "
    "Use all only when requested. Omit category and marketplaces for server auto-detection. "
    "A nonempty marketplaces list overrides category."
)
Region = Literal["RU", "EU"] | None
Limit = Annotated[int, Field(ge=1, le=20)]


def register_tools(mcp):
    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=True)

    @mcp.tool(annotations=read_only)
    async def search_products(
        query: Query,
        model: Query | None = None,
        marketplaces: list[str] | None = None,
        min_price: Annotated[float | None, Field(ge=0)] = None,
        max_price: Annotated[float | None, Field(ge=0)] = None,
        currency: Annotated[str | None, Field(pattern=r"^[A-Za-z]{3}$")] = None,
        condition: Literal["new", "used", "refurbished"] | None = None,
        city: str | None = None,
        max_results: Limit = 9,
        region: Region = None,
        specifications: dict[str, str] | None = None,
        category: Annotated[Category, Field(description=CATEGORY_DESCRIPTION)] = None,
    ) -> dict[str, Any]:
        """Find public product offers. Exact model prevents merging adjacent models.

        Infer category automatically from the request or omit both category and marketplaces
        for server auto-detection. Never ask the user to choose stores or categories.
        Pass city when known. Only restrict marketplaces when requested. Supported stores include
        wildberries, ozon, yandex_market, avito, aliexpress, dns, citilink,
        megamarket, lamoda, detsky_mir, samokat, vkusvill, yandex_lavka, lenta, magnit,
        metro, fix_price, baucenter, vseinstrumenti, maxidom, stroylandiya, chitai_gorod,
        bookvoed, labirint, litres, autopiter, avtoall, emex, bi_bi, uteka, zdravcity,
        eapteka, asna or explicit shop domains. Use category="all" for all 33.
        Use a part number for auto and a city for Uteka. VkusVill is anonymous. Connect Samokat
        at /integrations/samokat/connect to include its catalog.
        Offers require verified in-stock availability, a positive price and currency.
        Discovery candidates are diagnostic sources.
        """
        return await get_engine().search_products(
            query,
            model,
            marketplaces,
            min_price,
            max_price,
            currency,
            condition,
            city,
            max_results,
            region,
            specifications=specifications,
            category=category,
        )

    @mcp.tool(annotations=read_only)
    async def compare_prices(
        model: Query,
        marketplaces: list[str] | None = None,
        city: str | None = None,
        condition: Literal["new", "used", "refurbished"] | None = None,
        max_results: Limit = 12,
        region: Region = None,
        category: Annotated[Category, Field(description=CATEGORY_DESCRIPTION)] = None,
    ) -> dict[str, Any]:
        """Compare exact-model offers by currency, condition and variants.

        Infer category automatically from the request or omit both category and marketplaces
        for server auto-detection. Never ask the user to choose stores or categories.
        Pass city when known. Only restrict marketplaces when requested.
        Auto includes autopiter, avtoall, emex and bi_bi. Pharmacy includes uteka,
        zdravcity, eapteka and asna. Pass a city for regional Uteka prices.
        Offers require verified in-stock availability, a positive price and currency.
        best_offer ranks public totals with confirmed city delivery.
        best_price_offer and best_conditional_offer compare listed prices.
        recommendations includes the best new public, new conditional and used
        offers, plus the five lowest public prices.
        """
        return await get_engine().compare_prices(
            model, marketplaces, city, condition, max_results, region, category=category,
        )

    @mcp.tool(annotations=read_only)
    async def get_product_details(
        url: str | None = None, model: Query | None = None, region: Region = None
    ) -> dict[str, Any]:
        """Read public product specifications, variants and evidence from URL or exact model.

        Offers require verified in-stock availability, a positive price and currency.
        """
        return await get_engine().get_product_details(url, model, region)

    @mcp.tool(annotations=read_only)
    async def get_product_reviews(
        model: Query,
        domains: list[str] | None = None,
        max_results: Limit = 8,
        region: Region = None,
    ) -> dict[str, Any]:
        """Find buyer reviews from Wildberries, Ozon and Yandex Market and excerpts from forums and the web.

        Results include source attribution for the exact model and dates where available.
        """
        return await get_engine().get_product_reviews(model, domains, max_results, region)

    @mcp.tool(annotations=read_only)
    async def read_page(
        url: str,
        region: Region = None,
        dynamic: bool = False,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Read an allowed public HTTP(S) page. Dynamic rendering is opt-in for thin JS shells.

        Access challenges, authorization requirements and robots denials are returned as errors.
        """
        return await get_engine().read_page(url, region, dynamic, refresh)

    @mcp.tool(annotations=read_only)
    async def diagnose_egress() -> dict[str, Any]:
        """Check RU and EU egress and the native marketplace hub's CDP and circuit breaker health."""
        return await get_engine().diagnose_egress()
