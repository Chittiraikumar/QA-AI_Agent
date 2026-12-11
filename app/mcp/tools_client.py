"""Call the custom MCP server (mcp-tools) from the API. The UI routes use this, like the dashboard calls its MCP servers."""
import asyncio
import json

from app.errors import AppError
from app.mcp.client import mcp_session


def _unwrap(res) -> dict:
    if isinstance(res, dict) and isinstance(res.get("error"), dict):
        e = res["error"]
        raise AppError(e.get("code", "MCP_TOOL_ERROR"), e.get("message", "tool failed"), stage=e.get("stage"),
                       retryable=e.get("retryable", False), status_code=e.get("status", 500))
    return res


def call_tool(name: str, args: dict | None = None, timeout: float = 120.0) -> dict:
    from app.orchestrator import runner
    rt = runner.runtime()
    if rt.tools:                                   # tests call the tools in-process
        return _unwrap(rt.tools(name, args or {}))

    async def go() -> str:
        async with mcp_session(rt.s.tools_mcp_url) as m:
            return await m.call(name, args or {})
    try:
        text = asyncio.run(asyncio.wait_for(go(), timeout))
    except Exception as e:  # noqa: BLE001
        raise AppError("MCP_UNAVAILABLE", "The custom MCP (mcp-tools) is not reachable. Open MCP status and press Restart. "
                       f"({type(e).__name__})", retryable=True, status_code=503) from e
    try:
        return _unwrap(json.loads(text))
    except ValueError:
        raise AppError("MCP_BAD_REPLY", f"unexpected reply from {name}", status_code=502)
