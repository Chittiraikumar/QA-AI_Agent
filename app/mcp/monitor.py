"""MCP / integration status for the UI page. Status only; Restart tries a reconnect and, if allowed, restarts the container."""
import time

from app.config import Settings
from app.errors import AppError
from app.mcp.client import list_tools_sync

COMPOSE_SERVICE = {"playwright-mcp": "mcp-playwright", "tools-mcp": "mcp-tools"}


def _result(name: str, kind: str, ok: bool, detail: str = "", tools: list[str] | None = None, readonly: bool = True,
            ms: int = 0) -> dict:
    return {"name": name, "kind": kind, "connected": ok, "detail": detail, "tools": tools or [], "read_only": readonly,
            "checked_ms": ms, "restartable": name in COMPOSE_SERVICE}


def check_one(name: str, s: Settings, rt) -> dict:
    t0 = time.perf_counter()
    try:
        if name == "jira":
            if not s.jira_url:
                return _result(name, "REST GET-only", False, "JIRA_URL not set")
            me = rt.svc.jira.http.get_json("/rest/api/3/myself")
            return _result(name, "REST GET-only", True, f"signed in as {me.get('displayName', '')}",
                           ms=int((time.perf_counter() - t0) * 1000))
        if name == "confluence":
            if not s.confluence_url:
                return _result(name, "REST GET-only", False, "CONFLUENCE_URL not set")
            rt.svc.sync.http.get_json("/rest/api/space", {"limit": 1})
            return _result(name, "REST GET-only", True, "reachable", ms=int((time.perf_counter() - t0) * 1000))
        if name == "playwright-mcp":
            tools = list_tools_sync(s.playwright_mcp_url)
            return _result(name, "MCP streamable-http", True, f"{len(tools)} tools", tools, readonly=False,
                           ms=int((time.perf_counter() - t0) * 1000))
        if name == "tools-mcp":
            tools = list_tools_sync(s.tools_mcp_url)
            return _result(name, "MCP streamable-http", True, f"{len(tools)} tools", tools,
                           ms=int((time.perf_counter() - t0) * 1000))
        if name == "ollama":
            st = rt.gw.provider.status()
            detail = st.get("detail") or (f"models: {', '.join(st['models'])}" if st.get("models") else "")
            return _result(name, "LLM (ollama)", bool(st.get("connected")), detail, readonly=True)
    except AppError as e:
        return _result(name, "-", False, f"{e.code}: {e.message}", ms=int((time.perf_counter() - t0) * 1000))
    except Exception as e:  # noqa: BLE001
        return _result(name, "-", False, f"{type(e).__name__}: {str(e)[:160]}", ms=int((time.perf_counter() - t0) * 1000))
    raise AppError("UNKNOWN_MCP", f"unknown integration {name}", status_code=404)


NAMES = ["ollama", "jira", "confluence", "playwright-mcp", "tools-mcp"]


def check_all(s: Settings, rt) -> list[dict]:
    return [check_one(n, s, rt) for n in NAMES]


def restart(name: str, s: Settings, rt) -> dict:
    """Reconnect check. A container restart only happens when ALLOW_DOCKER_RESTART=true and the Docker socket is mounted."""
    note = ""
    from app.services import cleanup, confluence_sync
    if name in COMPOSE_SERVICE and (cleanup.running_cycles() or confluence_sync.is_running(s)):
        raise AppError("BUSY", "A cycle or a Confluence sync is running. Restarting now could disturb it. Stop it first.", status_code=409)
    svc = COMPOSE_SERVICE.get(name)
    if svc and s.allow_docker_restart:
        try:
            import docker
            cli = docker.from_env()
            found = cli.containers.list(all=True, filters={"label": f"com.docker.compose.service={svc}"})
            if not found:
                note = f"no container found for service {svc}"
            else:
                found[0].restart(timeout=10)
                note = f"container {found[0].name} restarted"
                time.sleep(3)
        except Exception as e:  # noqa: BLE001
            note = f"restart failed: {str(e)[:160]}"
    elif svc:
        note = f"container restart is disabled. Run: docker compose restart {svc}"
    res = check_one(name, s, rt)
    res["note"] = note
    return res
