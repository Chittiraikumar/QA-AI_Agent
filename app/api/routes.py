import asyncio
import difflib
import io
import json
import mimetypes
import os
import zipfile
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Header, Request
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, select

from app import store
from app.agents import chat as chat_agent
from app.agents import designer, planner, reviewer, validator
from app.agents.common import Ctx
from app.db.models import AppFlow, AuditLog, CaseRating, Cycle, LlmCache, TicketBundle
from app.db.session import db_ok, session_scope
from app.db.usage import list_usage, usage_summary
from app.errors import AppError
from app.llm.gateway import purge_llm_cache
from app.mcp import monitor
from app.mcp.client import list_tools_detail
from app.mcp.tools_client import call_tool
from app.orchestrator import runner
from app.renderers import docs

router = APIRouter()


def _cycle_or_404(cid: str) -> dict:
    c = store.get_cycle(cid)
    if not c:
        raise AppError("NOT_FOUND", "cycle not found", status_code=404)
    return c


def _ctx(c: dict, stage: str) -> Ctx:
    rt = runner.runtime()
    return Ctx(cycle=c, s=rt.s, gw=rt.gw, svc=rt.svc, stage=stage)


# ---- health -----------------------------------------------------------------------------------
@router.get("/health")
def health():
    rt = runner.runtime()
    return {"status": "ok", "db": db_ok(), "ollama": rt.gw.provider.status(),
            "jira_configured": bool(rt.s.jira_url), "confluence_configured": bool(rt.svc.sync and rt.svc.sync.configured()),
            "app_configured": bool(rt.s.app_url)}


# ---- cycles (status endpoints read the database directly so they keep working if the MCP is down) ---------
class NewCycle(BaseModel):
    ticket_id: str


@router.post("/cycles")
def new_cycle(body: NewCycle):
    return runner.create_cycle(body.ticket_id)


@router.get("/cycles")
def list_cycles(limit: int = 100):
    with session_scope() as s:
        rows = s.scalars(select(Cycle).order_by(Cycle.created_at.desc()).limit(limit)).all()
        return [store._cycle_dict(c) for c in rows]


@router.get("/cycles/{cid}")
def get_cycle(cid: str):
    c = _cycle_or_404(cid)
    outs = store.list_outputs(cid, c["revision"])
    stages = []
    for st in runner.STAGES:
        o = outs.get(st)
        state = "pending"
        if o is not None:
            state = "skipped" if o.get("skipped") else "done"
        if c["stage"] == st:
            state = {"RUNNING": "running", "WAITING_HUMAN": "waiting", "FAILED": "failed", "CANCELLED": "cancelled"}.get(c["status"], state)
        stages.append({"stage": st, "state": state})
    return {**c, "stages": stages, "open_questions": store.list_questions(cycle_id=cid, status="OPEN"),
            "stage_files": docs.stage_files(c["ticket_id"]), "cancel_requested": bool(c["options"].get("cancel_requested")),
            "summary": {k: v.get("summary") for k, v in outs.items() if isinstance(v, dict) and v.get("summary")}}


@router.get("/cycles/{cid}/events")
def events(cid: str, after: int = 0):
    return store.list_events(cid, after)


@router.get("/cycles/{cid}/events/stream")
async def events_stream(cid: str, request: Request, after: int = 0):
    async def gen():
        last = after
        while not await request.is_disconnected():
            for r in await asyncio.to_thread(store.list_events, cid, last):
                last = r["id"]
                yield f"id: {r['id']}\ndata: {json.dumps(r)}\n\n"
            yield ": keepalive\n\n"
            await asyncio.sleep(1)
    return StreamingResponse(gen(), media_type="text/event-stream")


@router.post("/cycles/{cid}/stop")
def stop(cid: str):
    return runner.cancel_cycle(cid)


@router.post("/cycles/{cid}/resume")
def resume(cid: str):
    return runner.resume(cid)


class Reopen(BaseModel):
    stage: str
    query: str


@router.post("/cycles/{cid}/reopen")
def reopen(cid: str, body: Reopen):
    return runner.reopen(cid, body.stage, body.query)


@router.get("/cycles/{cid}/outputs")
def outputs(cid: str, revision: int | None = None):
    c = _cycle_or_404(cid)
    return store.list_outputs(cid, revision or c["revision"])


@router.get("/cycles/{cid}/diff")
def diff(cid: str, name: str, a: int, b: int):
    c = _cycle_or_404(cid)
    s = runner.runtime().s
    texts = []
    for rev in (a, b):
        root = os.path.abspath(docs.out_dir(s.output_dir, c["ticket_id"], rev, c["revision"]))
        p = os.path.abspath(os.path.join(root, name))
        if not p.startswith(root + os.sep):
            raise AppError("BAD_PATH", "invalid file name", status_code=400)
        texts.append(open(p, encoding="utf-8").read().splitlines() if os.path.isfile(p) else [])
    d = difflib.unified_diff(texts[0], texts[1], f"rev-{a}/{name}", f"rev-{b}/{name}", lineterm="", n=2)
    return Response("\n".join(d) or "(no differences)", media_type="text/plain; charset=utf-8")


@router.get("/cycles/{cid}/export")
def export(cid: str, revision: int | None = None):
    c = _cycle_or_404(cid)
    root = docs.out_dir(runner.runtime().s.output_dir, c["ticket_id"], revision, c["revision"])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for d, dirs, fs in os.walk(root):
            dirs[:] = [x for x in dirs if x != "_revisions"]
            for f in fs:
                full = os.path.join(d, f)
                z.write(full, os.path.relpath(full, root))
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="{c["ticket_id"]}-rev{revision or c["revision"]}.zip"'})


# ---- output browser (files through the custom MCP; binary files such as images straight from disk) ------------------
@router.get("/output")
def output_list():
    return call_tool("listOutputs")["items"]


@router.get("/output/{ticket}/files")
def output_files(ticket: str, revision: int = 0):
    return call_tool("listOutputFiles", {"ticket": ticket, "revision": revision})


@router.get("/output/{ticket}/file")
def output_file(ticket: str, file: str, revision: int = 0):
    return Response(call_tool("readOutputFile", {"ticket": ticket, "file": file, "revision": revision})["text"],
                    media_type="text/plain; charset=utf-8")


@router.get("/output-file")
def output_binary(ticket: str, file: str, revision: int = 0):
    """Images and other binary files, like the dashboard's /api/output-file."""
    s = runner.runtime().s
    cur = None
    with session_scope() as db:
        cur = db.scalar(select(Cycle.revision).where(Cycle.ticket_id == ticket.upper()).order_by(Cycle.created_at.desc()))
    root = os.path.abspath(docs.out_dir(s.output_dir, ticket.upper(), revision or None, cur))
    p = os.path.abspath(os.path.join(root, file))
    if not p.startswith(root + os.sep) or not os.path.isfile(p):
        raise AppError("NOT_FOUND", "file not found", status_code=404)
    return FileResponse(p, media_type=mimetypes.guess_type(p)[0] or "application/octet-stream")


@router.delete("/output/{ticket}")
def output_delete(ticket: str):
    return call_tool("deleteTicketData", {"ticket": ticket})


@router.delete("/tickets/{ticket}")
def ticket_delete(ticket: str):
    """Ticket page delete: this ticket's cycles, details, Jira cache and output folder. Nothing global."""
    return call_tool("deleteTicketData", {"ticket": ticket})


@router.get("/jira/preview/{ticket}")
def jira_preview(ticket: str):
    return call_tool("previewTicket", {"ticket": ticket})


# ---- chat and prompt preview ------------------------------------------------------------------------------------
class ChatIn(BaseModel):
    stage: str
    message: str


@router.post("/cycles/{cid}/chat")
def chat(cid: str, body: ChatIn):
    if body.stage not in chat_agent.STAGES:
        raise AppError("INVALID_STAGE", "unknown stage", status_code=422)
    c = _cycle_or_404(cid)
    if not body.message.strip():
        raise AppError("EMPTY_MESSAGE", "Write a question", status_code=422)
    return chat_agent.ask(_ctx(c, body.stage), body.stage, body.message)


@router.get("/cycles/{cid}/chat")
def chat_history(cid: str, stage: str | None = None):
    return store.list_chat(cid, stage)


@router.post("/cycles/{cid}/preview")
def preview(cid: str, body: ChatIn):
    """Dry run: shows exactly what would be sent to the LLM (masked) and the estimate. Spends no credits."""
    c = _cycle_or_404(cid)
    ctx = _ctx(c, body.stage)
    rt = runner.runtime()
    st = body.stage
    if st in ("fetch", "publish", "discover"):
        raise AppError("NO_LLM_CALL", f"stage '{st}' makes no LLM call here (code only or Playwright steps)", status_code=422)
    if st == "understand":
        if not store.get_output(cid, c["revision"], "fetch"):
            raise AppError("STAGE_NOT_READY", "fetch has not finished", status_code=409)
        prompt, agent, ver = planner.build_prompt(ctx), "planner", planner.VERSION
    elif st == "design":
        if not store.get_output(cid, c["revision"], "understand"):
            raise AppError("STAGE_NOT_READY", "understand has not finished", status_code=409)
        prompt, agent, ver = designer.build_prompt(ctx), "designer", designer.VERSION
    elif st == "validate":
        d = store.get_output(cid, c["revision"], "design")
        if not d:
            raise AppError("STAGE_NOT_READY", "design has not finished", status_code=409)
        prompt, agent, ver = validator.judge_prompt(d["cases"][:validator.JUDGE_BATCH]), "validator", validator.VERSION
    elif st == "review":
        if not store.get_output(cid, c["revision"], "validate"):
            raise AppError("STAGE_NOT_READY", "validate has not finished", status_code=409)
        prompt, agent, ver = reviewer.build_prompt(ctx), "reviewer", reviewer.VERSION
    else:
        raise AppError("INVALID_STAGE", "unknown stage", status_code=422)
    return rt.gw.preview(prompt, agent, ver)


@router.post("/cycles/{cid}/chat/preview")
def chat_preview(cid: str, body: ChatIn):
    c = _cycle_or_404(cid)
    return runner.runtime().gw.preview(chat_agent.build_prompt(_ctx(c, body.stage), body.stage, body.message), "chat",
                                       chat_agent.VERSION)


# ---- questions ---------------------------------------------------------------------------------------------------
@router.get("/questions")
def questions(status: str | None = None, cycle_id: str | None = None):
    return store.list_questions(cycle_id=cycle_id, status=status)


class Answer(BaseModel):
    answer: str
    by: str = "user"


@router.post("/questions/{qid}/answer")
def answer(qid: int, body: Answer):
    if not body.answer.strip():
        raise AppError("EMPTY_ANSWER", "Write an answer or pick an option", status_code=422)
    try:
        return runner.submit_answer(qid, body.answer.strip(), body.by)
    except KeyError:
        raise AppError("NOT_FOUND", "question not found", status_code=404)


# ---- requirement folder and confluence sync (custom MCP) ----------------------------------------------------------------
@router.get("/requirements/status")
def req_status():
    return call_tool("getRequirementsStatus")


class SyncStart(BaseModel):
    only: list[str] = []


@router.post("/requirements/sync/start")
def sync_start(body: SyncStart):
    return call_tool("startConfluenceSync", {"only": body.only})


@router.post("/requirements/sync/stop")
def sync_stop():
    return call_tool("stopConfluenceSync")


@router.get("/requirements/sync/status")
def sync_status(since: int = 0):
    return call_tool("getConfluenceSyncStatus", {"since": since})


@router.post("/requirements/sync/prune")
def sync_prune():
    return call_tool("pruneConfluenceOrphans", {"confirm": True})


@router.get("/requirements/search")
def req_search(q: str, k: int = 5):
    return call_tool("searchRequirements", {"query": q, "k": k})


@router.get("/requirements/file")
def req_file(path: str):
    return call_tool("readRequirement", {"path": path})


# ---- jira bundles ------------------------------------------------------------------------------------------------------------
@router.get("/jira/bundles")
def jira_bundles():
    with session_scope() as s:
        return [{"ticket_id": b.ticket_id, "summary": b.data.get("ticket", {}).get("summary", ""),
                 "jira_updated": b.jira_updated, "fetched_at": b.fetched_at.isoformat(),
                 "comments": len(b.data.get("ticket", {}).get("comments", [])),
                 "stories": [x["key"] for x in b.data.get("stories", [])],
                 "attachments": len(b.data.get("ticket", {}).get("attachments", [])),
                 "pages": len(b.data.get("confluence_page_ids", []))}
                for b in s.scalars(select(TicketBundle).order_by(TicketBundle.fetched_at.desc()))]


@router.get("/jira/bundles/{ticket}")
def jira_bundle(ticket: str):
    b = runner.runtime().svc.jira.cached_bundle(ticket.upper())
    if not b:
        raise AppError("NOT_FOUND", "ticket not fetched yet", status_code=404)
    return b


@router.delete("/jira/bundles/{ticket}")
def jira_bundle_delete(ticket: str):
    from app.services import cleanup
    cleanup._guard(runner.runtime().s, ticket.upper())
    return call_tool("deleteJiraCache", {"ticket": ticket})


class Refresh(BaseModel):
    ticket_id: str


@router.post("/jira/refresh")
def jira_refresh(body: Refresh):
    from app.services import cleanup
    cleanup._guard(runner.runtime().s, body.ticket_id.upper())
    r = call_tool("downloadJiraTicket", {"ticket": body.ticket_id, "force": True})
    return {"ticket_id": body.ticket_id.upper(), **r}


# ---- memory, app knowledge ---------------------------------------------------------------------------------------------------
@router.get("/memory/decisions")
def decisions(ticket_id: str):
    return store.decisions_for(ticket_id.upper())


@router.get("/memory/versions")
def versions(ticket_id: str):
    out = []
    with session_scope() as s:
        cycles = s.scalars(select(Cycle).where(Cycle.ticket_id == ticket_id.upper()).order_by(Cycle.created_at)).all()
        ids = [(c.id, c.revision) for c in cycles]
    for cid, last in ids:
        for rev in range(1, last + 1):
            o = store.list_outputs(cid, rev)
            out.append({"cycle_id": cid, "revision": rev, "stages": sorted(o),
                        "requirements": len(o.get("understand", {}).get("requirements", [])),
                        "cases": len(o.get("design", {}).get("cases", [])),
                        "validation": o.get("validate", {}).get("summary")})
    return out


@router.get("/memory/cache")
def cache_info():
    with session_scope() as s:
        def info(model, col):
            n = s.scalar(select(func.count()).select_from(model))
            oldest = s.scalar(select(func.min(col)))
            return {"entries": n, "oldest": oldest.isoformat() if oldest else None}
        return {"ticket_bundles": info(TicketBundle, TicketBundle.fetched_at),
                "llm_results": info(LlmCache, LlmCache.created_at),
                "ttl_days": runner.runtime().s.cache_ttl_days}


@router.get("/app-knowledge")
def app_knowledge():
    with session_scope() as s:
        return [{"app": f.app, "name": f.name, "status": f.status, "revision": f.revision, "steps": len(f.steps),
                 "screens": f.screens if f.name == "_map" else [], "last_verified": f.last_verified.isoformat()}
                for f in s.scalars(select(AppFlow).order_by(AppFlow.name))]


# ---- mcp -------------------------------------------------------------------------------------------------------------------------
@router.get("/mcp/status")
def mcp_status():
    rt = runner.runtime()
    return monitor.check_all(rt.s, rt)


@router.post("/mcp/{name}/restart")
def mcp_restart(name: str):
    rt = runner.runtime()
    return monitor.restart(name, rt.s, rt)


@router.get("/mcp/tools")
def mcp_tools(server: str = "tools-mcp"):
    """Inspector: tools and input schemas of an MCP server."""
    s = runner.runtime().s
    url = {"tools-mcp": s.tools_mcp_url, "playwright-mcp": s.playwright_mcp_url}.get(server)
    if not url:
        raise AppError("UNKNOWN_MCP", "unknown MCP server", status_code=404)
    try:
        return {"server": server, "tools": list_tools_detail(url)}
    except Exception as e:  # noqa: BLE001
        raise AppError("MCP_UNAVAILABLE", f"{server} is not reachable ({type(e).__name__})", status_code=503, retryable=True)


class McpCall(BaseModel):
    tool: str
    args: dict = {}


@router.post("/mcp/call")
def mcp_call(body: McpCall):
    """Inspector: call a tool of the custom MCP. Playwright is list-only here."""
    store.audit("mcp.inspector", body.tool, detail={"args": list(body.args)})
    return call_tool(body.tool, body.args)


# ---- usage, audit, settings, ratings ------------------------------------------------------------------------------------------------
@router.get("/usage")
def usage(limit: int = 100, cycle_id: str | None = None):
    return list_usage(min(max(limit, 1), 500), cycle_id)


@router.get("/usage/summary")
def usage_sum(days: int = 30):
    return usage_summary(days)


@router.get("/audit")
def audit(limit: int = 200, cycle_id: str | None = None, status: str | None = None):
    with session_scope() as s:
        stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(min(limit, 1000))
        if cycle_id:
            stmt = stmt.where(AuditLog.cycle_id == cycle_id)
        if status:
            stmt = stmt.where(AuditLog.status == status)
        return [{"id": a.id, "ts": a.ts.isoformat(), "cycle_id": a.cycle_id, "actor": a.actor, "action": a.action,
                 "target": a.target, "status": a.status, "detail": a.detail, "duration_ms": a.duration_ms}
                for a in s.scalars(stmt)]


@router.get("/settings")
def get_settings_route():
    return store.get_setting_all()


class SettingIn(BaseModel):
    value: object


@router.put("/settings/{key}")
def put_setting(key: str, body: SettingIn):
    try:
        store.set_setting(key, body.value)
    except KeyError:
        raise AppError("UNKNOWN_SETTING", f"unknown setting {key}", status_code=404)
    store.audit("settings.update", key, detail={"value": str(body.value)[:200]})
    return store.get_setting_all()


class Cleanup(BaseModel):
    options: dict
    dry_run: bool = True
    confirm: str = ""


@router.post("/settings/master-cleanup")
def master_cleanup(body: Cleanup):
    """Settings page: clean everything the app stored, by option. Needs the typed word CLEAN to run for real."""
    if not body.dry_run and body.confirm != "CLEAN":
        raise AppError("CONFIRM_REQUIRED", "Type CLEAN to confirm", status_code=422)
    return call_tool("masterCleanup", {"options": {**body.options, "confirm_requirement": body.options.get("confirm_requirement", "")},
                                       "dryRun": body.dry_run})


class Rating(BaseModel):
    cycle_id: str
    revision: int
    case_id: str
    rating: int
    note: str = ""


@router.post("/ratings")
def rate(body: Rating):
    if body.rating not in (1, -1):
        raise AppError("INVALID_RATING", "rating must be 1 or -1", status_code=422)
    with session_scope() as s:
        s.add(CaseRating(**body.model_dump()))
    return {"ok": True}


@router.get("/ratings")
def ratings(cycle_id: str):
    with session_scope() as s:
        return [{"case_id": r.case_id, "revision": r.revision, "rating": r.rating, "note": r.note}
                for r in s.scalars(select(CaseRating).where(CaseRating.cycle_id == cycle_id))]


# ---- maintenance (called by n8n) ----------------------------------------------------------------------------------------------------
@router.post("/maintenance/cleanup-cache")
def cleanup_cache(older_than_days: int | None = None, x_maintenance_token: str | None = Header(default=None)):
    rt = runner.runtime()
    if not rt.s.maintenance_token or x_maintenance_token != rt.s.maintenance_token:
        raise AppError("FORBIDDEN", "bad or missing maintenance token", status_code=403)
    days = older_than_days or rt.s.cache_ttl_days
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    removed = {}
    with session_scope() as s:
        removed["ticket_bundles"] = s.execute(delete(TicketBundle).where(TicketBundle.fetched_at < cutoff)).rowcount
    removed["llm_results"] = purge_llm_cache(days)
    store.audit("maintenance.cleanup", f">{days}d", detail=removed)
    return {"older_than_days": days, "removed": removed, "kept": "artifacts, decisions, answers, app flows, Requirement files"}
