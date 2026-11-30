"""Anonymous product search and details over the official VkusVill MCP server."""

import re
from time import monotonic
from urllib.parse import urlsplit

from ..network import AccessError
from .base import ConnectorCardResult
from .dns import _ListingConnector
from .groceries import priced_listing
from .mcp import McpHttpClient, tool_payloads


class VkusVillConnector(_ListingConnector):
    name, domain = "vkusvill", "vkusvill.ru"
    origin = "https://vkusvill.ru"

    def __init__(self, transport):
        super().__init__(transport)
        self.mcp = McpHttpClient(transport, "https://mcp.vkusvill.ru/mcp")

    async def _listings(self, tool, arguments, *, card=False):
        result = await self.mcp.call(tool, arguments)
        for payload in tool_payloads(result):
            if not isinstance(payload, dict):
                continue
            if payload.get("ok") is False:
                raise AccessError("vkusvill_tool_error")
            data = payload.get("data")
            rows = [data] if card else data.get("items") if isinstance(data, dict) else None
            if isinstance(rows, list):
                return [
                    row for item in rows if isinstance(item, dict)
                    and (row := priced_listing(item, origin=self.origin, path="/goods/"))
                ]
        raise AccessError("mcp_invalid_payload")

    async def search(self, query, *, model=None, limit=12, city=None):
        started = monotonic()
        try:
            rows = await self._listings("vkusvill_products_search", {"q": query, "limit": 10})
        except AccessError as error:
            return self._search_result(started, model=model, limit=limit, error=str(error))
        return self._search_result(started, model=model, limit=limit, listings=rows, status=200)

    async def get_card(self, url_or_sku, *, model=None):
        value = url_or_sku.strip()
        sku = re.fullmatch(r"[0-9]{1,20}", value)
        if sku is None and self.matches_url(value):
            sku = re.fullmatch(r"/goods/(?:[^/]*-)?([0-9]{1,20})/?", urlsplit(value).path)
        if sku is None:
            return ConnectorCardResult(error="invalid_product_url")
        try:
            rows = await self._listings("vkusvill_product_details", {"id": int(sku[sku.lastindex or 0])}, card=True)
        except AccessError as error:
            return ConnectorCardResult(error=str(error))
        return self._card_result(rows, model, 200)
