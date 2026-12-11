"""Custom MCP server. It owns the UI-facing logic: outputs, cleanup, Jira download, Requirement folder, Confluence sync.

The API's UI routes call these tools (like the test-dashboard calls its MCP servers), so the logic lives in one place and
can also be used from Kiro IDE. Confluence and Jira are read with GET only. Operations that could disturb a running cycle
(sync, delete, cleanup) refuse while one is running.

Run:  python -m mcp_servers.tools_server        (MCP_HOST / MCP_PORT, default 0.0.0.0:8100, path /mcp)
Tool results are always one JSON object. Errors come back as {"error": {code, message, ...}}.
"""
import functools
import os
from datetime import datetime, timezone

from mcp.server.fastmcp import FastMCP
from sqlalchemy import select

from app import store
from app.db.models import Cycle
from app.db.session import init_db, session_scope
from app.db.usage import usage_summary
from app.errors import AppError
from app.orchestrator import runner
from app.renderers import docs
from app.services import cleanup, confluence_sync

mcp = FastMCP("agent-tools", host=os.getenv("MCP_HOST", "0.0.0.0"), port=int(os.getenv("MCP_PORT", "8100")))
TOOLS: dict = {}


def tool(name: str, description: str):
    def deco(fn):
        @functools.wraps(fn)
        def safe(*a, **kw):
            try:
                return fn(*a, **kw)
            except AppError as e:
                return {"error": e.to_dict() | {"status": e.status_code}}
        TOOLS[name] = safe
        mcp.tool(name=name, description=description)(safe)
        return fn
    return deco


def _rt():
    return runner.runtime()


def _no_running_cycle() -> None:
    run = cleanup.running_cycles()
    if run:
        raise AppError("CYCLE_RUNNING", f"{run[0]['ticket_id']} is running. Press Stop on the cycle first.", status_code=409)


def _files(root: str) -> list[str]:
    out = []
    for d, dirs, fs in os.walk(root):
        dirs[:] = [x for x in dirs if x != "_revisions"]
        for f in fs:
            if f != docs.MARKER:
                out.append(os.path.relpath(os.path.join(d, f), root).replace("\\", "/"))
    return sorted(out)


def _revision_dir(ticket: str, revision: int) -> str:
    s = _rt().s
    with session_scope() as db:
        cur = db.scalar(select(Cycle.revision).where(Cycle.ticket_id == ticket).order_by(Cycle.created_at.desc()))
    return docs.out_dir(s.output_dir, ticket, revision or None, cur)


# ---- outputs ---------------------------------------------------------------------------------------------------------
@tool("listOutputs", "List ticket folders in the output directory (newest first) with file counts and whether this app created them.")
def list_outputs() -> dict:
    s = _rt().s
    items = []
    if os.path.isdir(s.output_dir):
        for n in os.listdir(s.output_dir):
            p = os.path.join(s.output_dir, n)
            if os.path.isdir(p):
                revs = os.path.join(p, "_revisions")
                items.append({"ticket": n, "mtime": datetime.fromtimestamp(os.path.getmtime(p), timezone.utc).isoformat(),
                              "managed": cleanup.is_managed(s, n), "files": len(_files(p)),
                              "revisions": sorted(int(r[4:]) for r in os.listdir(revs) if r.startswith("rev-")) if os.path.isdir(revs) else []})
    items.sort(key=lambda x: x["mtime"], reverse=True)
    return {"items": items}


@tool("listOutputFiles", "List files of one ticket folder. revision 0 = current.")
def list_output_files(ticket: str, revision: int = 0) -> dict:
    root = _revision_dir(ticket.upper(), revision)
    if not os.path.isdir(root):
        raise AppError("NOT_FOUND", "ticket folder not found", status_code=404)
    revs_dir = os.path.join(docs.base_dir(_rt().s.output_dir, ticket.upper()), "_revisions")
    older = sorted(int(r[4:]) for r in os.listdir(revs_dir) if r.startswith("rev-")) if os.path.isdir(revs_dir) else []
    return {"files": _files(root), "revisions": older, "viewing": revision or "current"}


@tool("readOutputFile", "Read one text file of a ticket folder.")
def read_output_file(ticket: str, file: str, revision: int = 0) -> dict:
    root = os.path.abspath(_revision_dir(ticket.upper(), revision))
    p = os.path.abspath(os.path.join(root, file))
    if not p.startswith(root + os.sep) or not os.path.isfile(p):
        raise AppError("NOT_FOUND", "file not found", status_code=404)
    if os.path.getsize(p) > 2_000_000:
        raise AppError("FILE_TOO_LARGE", "file is larger than 2 MB", status_code=413)
    with open(p, encoding="utf-8", errors="replace") as f:
        return {"file": file, "text": f.read()}


# ---- cleanup ---------------------------------------------------------------------------------------------------------
@tool("deleteTicketData", "Delete one ticket's cycles, details, Jira cache and output folder. Refuses while its cycle runs.")
def delete_ticket_data(ticket: str) -> dict:
    return cleanup.delete_ticket_data(_rt().s, ticket)


@tool("masterCleanup", "Delete stored data by option (runs, jira_cache, llm_cache, usage_audit, app_flows, settings, requirement_files). dryRun lists what would go.")
def master_cleanup(options: dict, dryRun: bool = True) -> dict:
    return cleanup.master_cleanup(_rt().s, options or {}, dry_run=dryRun)


@tool("listCycles", "List cycles, newest first.")
def list_cycles(limit: int = 100) -> dict:
    with session_scope() as db:
        rows = db.scalars(select(Cycle).order_by(Cycle.created_at.desc()).limit(limit)).all()
        return {"items": [store._cycle_dict(c) for c in rows]}


# ---- jira ------------------------------------------------------------------------------------------------------------
@tool("previewTicket", "One cheap Jira call: summary, type, status, parent and linked Story issues, to confirm the right ticket.")
def preview_ticket(ticket: str) -> dict:
    return _rt().svc.jira.preview(ticket)


@tool("downloadJiraTicket", "Download a ticket and its linked stories (descriptions, comments, attachments) to output/<TICKET>/<TICKET>.md.")
def download_jira_ticket(ticket: str, force: bool = True) -> dict:
    rt = _rt()
    b = rt.svc.jira.fetch_bundle(ticket, force=force)
    path = docs.write_ticket_md(rt.s.output_dir, b)
    return {"path": path, "cache": b["cache"], "stories": [s["key"] for s in b["stories"]],
            "attachments": len(b["ticket"]["attachments"]) + sum(len(s["attachments"]) for s in b["stories"])}


@tool("deleteJiraCache", "Delete the cached Jira bundle of one ticket.")
def delete_jira_cache(ticket: str) -> dict:
    return {"deleted": _rt().svc.jira.delete_cache(ticket)}


# ---- requirement folder and confluence sync ------------------------------------------------------------------------------
@tool("getRequirementsStatus", "Requirement folder: file count, age, last sync, folders, sync roots and whether a sync is running.")
def get_requirements_status() -> dict:
    rt = _rt()
    sync = rt.svc.sync
    roots = []
    try:
        roots = [{"id": r["id"], "folder": r["folder"], "skip": r.get("skip", [])} for r in sync.roots()]
    except AppError:
        pass
    return {"freshness": rt.svc.kb.freshness(), "folders": rt.svc.kb.tree_summary(), "roots": roots,
            "sync_configured": sync.configured(), "running": confluence_sync.is_running(rt.s),
            "requirement_dir": rt.s.requirement_dir}


@tool("startConfluenceSync", "Start the manual Confluence sync (all roots, or only the given folder names). Returns at once.")
def start_confluence_sync(only: list[str] | None = None) -> dict:
    rt = _rt()
    _no_running_cycle()
    return confluence_sync.start_background(rt.svc.sync, only or None)


@tool("stopConfluenceSync", "Ask the running sync to stop after the current page.")
def stop_confluence_sync() -> dict:
    return confluence_sync.request_stop(_rt().s)


@tool("getConfluenceSyncStatus", "Sync progress and new log lines since an index.")
def get_confluence_sync_status(since: int = 0) -> dict:
    return confluence_sync.status(_rt().s, since)


@tool("pruneConfluenceOrphans", "Delete synced files whose Confluence page no longer exists. confirm must be true. Hand-placed files are never touched.")
def prune_confluence_orphans(confirm: bool = False) -> dict:
    rt = _rt()
    if not confirm:
        raise AppError("CONFIRM_REQUIRED", "confirm must be true", status_code=422)
    _no_running_cycle()
    if confluence_sync.is_running(rt.s):
        raise AppError("SYNC_RUNNING", "A sync is running", status_code=409)
    orphans = confluence_sync.status(rt.s)["orphans"]
    return {"deleted_files": rt.svc.sync.prune(orphans), "orphans": len(orphans)}


@tool("searchRequirements", "Search the Requirement folder (text match, no LLM).")
def search_requirements(query: str, k: int = 5) -> dict:
    return {"items": [{k2: v for k2, v in d.items() if k2 not in ("tokens", "text", "sig")} | {"excerpt": d["text"][:300]}
                      for d in _rt().svc.kb.search(query, k)]}


@tool("readRequirement", "Read one file of the Requirement folder.")
def read_requirement(path: str) -> dict:
    return _rt().svc.kb.read(path)


# ---- misc ----------------------------------------------------------------------------------------------------------------
@tool("getUsageSummary", "Estimated tokens and calls per agent and day.")
def get_usage_summary(days: int = 30) -> dict:
    return usage_summary(days)


@tool("readConfig", "Non-secret configuration: paths, limits and sync roots.")
def read_config() -> dict:
    s = _rt().s
    return {"output_dir": s.output_dir, "requirement_dir": s.requirement_dir, "sync_output_dir": s.sync_output_dir,
            "req_max_age_hours": s.req_max_age_hours, "cache_ttl_days": s.cache_ttl_days,
            "max_attachment_mb": s.max_attachment_mb, "jira_url": s.jira_url, "app_url": s.app_url,
            "sync_skip_contains": s.sync_skip_contains, "download_images": s.download_images}


if __name__ == "__main__":
    init_db()
    mcp.run(transport="streamable-http")
