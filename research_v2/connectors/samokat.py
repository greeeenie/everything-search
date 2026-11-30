"""Samokat read-only catalog connector backed by its OAuth-protected MCP server."""

import re
from time import monotonic
from urllib.parse import unquote, urlsplit

from ..network import AccessError, validate_url
from ..samokat_oauth import SamokatOAuthClient
from .base import ConnectorCardResult, ConnectorSearchResult, SourceOutcome
from .dns import _ListingConnector
from .groceries import catalog_objects, priced_listing
from .mcp import McpHttpClient, tool_payloads


AUTH_REQUIRED = "samokat_auth_required"
TOKEN_EXPIRED = "samokat_token_expired"
QUERY_PARAMS = ("query", "q", "text", "search", "searchquery", "term", "keyword", "name")
PRODUCT_PARAMS = ("id", "productid", "slug", "sku", "uuid")
LIMIT_PARAMS = ("limit", "pagesize")
CATALOG_TERMS = ("search", "find", "catalog", "showcase", "product", "good", "item")
DETAIL_TERMS = ("detail", "get", "info", "card", "lookup")
MUTATION_TERMS = {
    "add", "remove", "delete", "update", "change", "create", "checkout", "order",
    "purchase", "buy", "cart", "basket", "payment", "pay", "set", "clear", "write", "mutate",
}


def _parameters(tool):
    schema = tool.get("inputSchema")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    return properties if isinstance(properties, dict) else {}


def _key(name):
    return re.sub(r"[^a-z0-9]", "", name.casefold())


def _argument(schema, value):
    kind = schema.get("type") if isinstance(schema, dict) else None
    if kind in ("integer", "number"):
        return int(value) if re.fullmatch(r"[0-9]{1,20}", str(value)) else None
    if kind in (None, "string"):
        return str(value)
    return None


def _select_tool(tools, value, *, card=False, limit=12):
    compatible = []
    for tool in tools:
        name = tool["name"]
        annotation = tool.get("annotations")
        if isinstance(annotation, dict) and annotation.get("destructiveHint") is True:
            continue
        words = set(re.findall(r"[a-z]+", re.sub(r"([a-z])([A-Z])", r"\1_\2", name).casefold()))
        label = name.casefold()
        if words & MUTATION_TERMS or not any(term in label for term in (
            CATALOG_TERMS + ("detail", "card") if card else CATALOG_TERMS
        )):
            continue
        properties = _parameters(tool)
        keys = {_key(key): key for key in properties}
        preferences = PRODUCT_PARAMS if card else QUERY_PARAMS
        for index, alias in enumerate(preferences):
            key = keys.get(alias)
            if key is None:
                continue
            schema = properties[key]
            if not card and isinstance(schema, dict) and schema.get("type") not in (None, "string"):
                continue
            argument = _argument(schema, value)
            if argument is None:
                continue
            arguments = {key: argument}
            if not card:
                for size in LIMIT_PARAMS:
                    if size_key := keys.get(size):
                        if isinstance(size_schema := properties[size_key], dict) and size_schema.get("type") == "string":
                            arguments[size_key] = str(limit)
                        else:
                            arguments[size_key] = limit
                        break
            required = tool["inputSchema"].get("required") or []
            if isinstance(required, list) and any(k not in arguments for k in required):
                continue
            preferred = DETAIL_TERMS if card else CATALOG_TERMS[:2]
            score = (any(term in label for term in preferred), -index)
            compatible.append((score, name, arguments))
    if compatible:
        _, name, arguments = max(compatible, key=lambda item: item[0])
        return name, arguments
    return None


class SamokatConnector(_ListingConnector):
    name, domain = "samokat", "samokat.ru"
    origin = "https://samokat.ru"

    def __init__(self, transport, oauth=None):
        super().__init__(transport)
        self.oauth = oauth if oauth is not None else SamokatOAuthClient(transport.settings, transport)
        self.mcp = None
        self.tools = None

    async def _with_token(self, operation):
        token = await self.oauth.access_token()
        if token is None:
            raise AccessError(TOKEN_EXPIRED if self.oauth.current_token() else AUTH_REQUIRED)
        parsed, _ = validate_url(self.oauth.mcp_url)
        if parsed.scheme != "https":
            raise AccessError("invalid_samokat_mcp_url")
        try:
            return await self._perform(token, operation)
        except AccessError as error:
            if str(error) != "http_401":
                raise
        if refreshed := await self.oauth.access_token(rejected=token):
            try:
                return await self._perform(refreshed, operation)
            except AccessError as error:
                if str(error) != "http_401":
                    raise
        raise AccessError(TOKEN_EXPIRED)

    async def _perform(self, token, operation):
        if self.mcp is None or self.mcp.access_token != token:
            self.mcp = McpHttpClient(self.transport, self.oauth.mcp_url, token)
            self.tools = None
        try:
            return await operation(self.mcp)
        except AccessError:
            self.tools = None
            raise

    async def _discover(self, mcp):
        if self.tools is not None:
            return self.tools
        tools, cursor, visited = [], None, set()
        for _ in range(10):
            result = await mcp.request("tools/list", {"cursor": cursor} if cursor else None)
            if not isinstance(result.get("tools"), list):
                raise AccessError("mcp_invalid_payload")
            tools.extend(tool for tool in result["tools"] if isinstance(tool, dict) and isinstance(tool.get("name"), str))
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor or cursor in visited:
                break
            visited.add(cursor)
        if mcp is self.mcp:
            self.tools = tools
        return tools

    async def probe_tools(self):
        tools = await self._with_token(self._discover)
        return [{"name": tool["name"], "parameters": list(_parameters(tool))} for tool in tools]

    async def _catalog(self, value, *, card=False, limit=12):
        async def operation(mcp):
            tools = await self._discover(mcp)
            selected = _select_tool(tools, value, card=card, limit=limit)
            fallback = card and not selected
            if fallback:
                selected = _select_tool(tools, value, limit=limit)
            if not selected:
                raise AccessError("samokat_catalog_tool_unavailable")
            name, args = selected
            payloads = list(tool_payloads(await mcp.call(name, args)))
            if not payloads:
                raise AccessError("mcp_invalid_payload")
            rows = {}
            for payload in payloads:
                if isinstance(payload, dict) and payload.get("ok") is False:
                    raise AccessError("samokat_tool_error")
                for item in catalog_objects(payload):
                    if row := priced_listing(item, origin=self.origin, path="/product/"):
                        key = urlsplit(row.url).path.rstrip("/")
                        if not fallback or value in {row.sku, unquote(key.rsplit("/", 1)[-1])}:
                            if key not in rows:
                                rows[key] = row
                            else:
                                rows[key].fill_missing(row)
            return list(rows.values())

        return await self._with_token(operation)

    async def search(self, query, *, model=None, limit=12, city=None):
        started = monotonic()
        try:
            rows = await self._catalog(query, limit=limit)
        except AccessError as error:
            if str(error) == AUTH_REQUIRED:
                return ConnectorSearchResult(outcome=SourceOutcome(
                    self.name, "skipped", error_code=AUTH_REQUIRED,
                    detail="Connect Samokat via /integrations/samokat/connect or set RESEARCH_SAMOKAT_ACCESS_TOKEN",
                ).as_dict())
            return self._search_result(started, model=model, limit=limit, error=str(error))
        return self._search_result(started, model=model, limit=limit, listings=rows, status=200)

    async def get_card(self, url_or_sku, *, model=None):
        value = url_or_sku.strip()
        if self.matches_url(value):
            match = re.fullmatch(r"/product/([^/]+)/?", urlsplit(value).path)
            value = unquote(match[1]) if match else ""
        if not re.fullmatch(r"[\w.-]{1,200}", value) or value in {".", ".."}:
            return ConnectorCardResult(error="invalid_product_url")
        try:
            rows = await self._catalog(value, card=True)
        except AccessError as error:
            return ConnectorCardResult(error=str(error))
        return self._card_result(rows, model, 200)
