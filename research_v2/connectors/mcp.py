"""Small Streamable HTTP client for the grocery providers' MCP tools."""

import asyncio
from itertools import count
import json

from ..network import AccessError


class McpHttpClient:
    protocol = "2025-03-26"

    def __init__(self, transport, url, access_token=None):
        self.transport = transport
        self.url = url
        self.access_token = access_token
        self.session = None
        self.ready = False
        self.ids = count(1)
        self.lock = asyncio.Lock()

    async def _post(self, method, params=None, *, notification=False):
        headers = {
            "Accept": "application/json, text/event-stream", "Content-Type": "application/json",
            "MCP-Protocol-Version": self.protocol,
        }
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        if self.access_token:
            headers["Authorization"] = "Bearer " + self.access_token
        payload = {"jsonrpc": "2.0", "method": method}
        if not notification:
            payload["id"] = next(self.ids)
        if params is not None:
            payload["params"] = params
        response = await self.transport.http_post(self.url, headers=headers, json=payload)
        if not response.is_success:
            raise AccessError(f"http_{response.status_code}")
        if notification:
            return None
        candidates = [response.text]
        if response.headers.get("content-type", "").split(";", 1)[0].strip().lower() == "text/event-stream":
            candidates.extend(line[5:] for line in response.text.splitlines() if line.startswith("data:"))
        for text in candidates:
            try:
                message = json.loads(text)
            except (ValueError, RecursionError):
                continue
            if not isinstance(message, dict) or message.get("id") != payload["id"]:
                continue
            result = message.get("result")
            if "error" in message or not isinstance(result, dict) or result.get("isError") is True:
                raise AccessError("mcp_rpc_error")
            if method == "initialize":
                self.session = response.headers.get("Mcp-Session-Id")
            return result
        raise AccessError("mcp_invalid_response")

    async def request(self, method, params=None):
        async with self.lock:
            for attempt in range(2):
                try:
                    if not self.ready:
                        await self._post("initialize", {
                            "protocolVersion": self.protocol, "capabilities": {},
                            "clientInfo": {"name": "Everything Search", "version": "2.0"},
                        })
                        await self._post("notifications/initialized", notification=True)
                        self.ready = True
                    return await self._post(method, params)
                except AccessError as error:
                    retry = bool(self.session and str(error) == "http_404" and attempt == 0)
                    self.ready = False
                    self.session = None
                    if not retry:
                        raise

    async def call(self, name, arguments):
        return await self.request("tools/call", {"name": name, "arguments": arguments})


def tool_payloads(result):
    if isinstance(result.get("structuredContent"), (dict, list)):
        yield result["structuredContent"]
    content = result.get("content")
    for part in content if isinstance(content, list) else ():
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            try:
                yield json.loads(part["text"])
            except (ValueError, RecursionError):
                continue
