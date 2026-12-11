"""Minimal MCP client over streamable HTTP (used for Playwright MCP, our tools MCP, and health checks)."""
import asyncio
from contextlib import asynccontextmanager

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client


class McpSession:
    def __init__(self, session: ClientSession):
        self._s = session

    async def tools(self) -> list[str]:
        return [t.name for t in (await self._s.list_tools()).tools]

    async def tools_detail(self) -> list[dict]:
        return [{"name": t.name, "description": t.description or "", "schema": t.inputSchema}
                for t in (await self._s.list_tools()).tools]

    async def call(self, name: str, args: dict | None = None) -> str:
        res = await self._s.call_tool(name, args or {})
        text = "\n".join(getattr(c, "text", "") for c in res.content if getattr(c, "type", "") == "text")
        if getattr(res, "isError", False):
            raise RuntimeError(text[:300] or "MCP tool error")
        return text


@asynccontextmanager
async def mcp_session(url: str):
    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield McpSession(session)


async def _tools(url: str) -> list[str]:
    async with mcp_session(url) as s:
        return await s.tools()


def list_tools_sync(url: str, timeout: float = 6.0) -> list[str]:
    async def go():
        return await asyncio.wait_for(_tools(url), timeout)
    return asyncio.run(go())


def list_tools_detail(url: str, timeout: float = 8.0) -> list[dict]:
    async def go():
        async with mcp_session(url) as s:
            return await asyncio.wait_for(s.tools_detail(), timeout)
    return asyncio.run(go())