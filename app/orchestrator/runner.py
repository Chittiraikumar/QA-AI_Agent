"""Orchestrator. LangGraph routes the stages. State lives in the database, so a cycle can hold for human answers,
resume after a failure, be stopped, or be reopened as a new revision."""
import os
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable, TypedDict

import httpx
from langgraph.graph import END, START, StateGraph

from app import store
from app.agents import designer, explorer, fetch, planner, reviewer, validator
from app.agents.common import Ctx, Services
from app.atlassian.client import ReadOnlyHttp
from app.config import Settings, get_settings
from app.db.models import Cycle
from app.db.session import session_scope
from app.errors import AppError
from app.llm.gateway import LlmGateway
from app.llm.ollama_provider import OllamaProvider
from app.masking import Masker
from app.renderers import docs
from app.services import confluence_sync
from app.services.confluence_sync import ConfluenceSync
from app.services.jira_service import JiraService, validate_ticket_id
from app.services.kb import Kb

STAGES = ["fetch", "understand", "discover", "design", "validate", "review", "publish"]
MAX_REVISE_ROUNDS = 3
_STAGE_AGENT = {"fetch": "jira_analyst", "understand": "planner", "discover": "app_explorer", "design": "test_designer",
                "validate": "validator", "review": "reviewer", "publish": "orchestrator"}


@dataclass
class Runtime:
    s: Settings
    gw: LlmGateway
    svc: Services
    sync: bool = False                 # tests run jobs inline
    pool: ThreadPoolExecutor = field(default_factory=lambda: ThreadPoolExecutor(max_workers=4))
    deliver: Callable[[dict], None] | None = None
    tools: Callable[[str, dict], dict] | None = None    # test hook: call custom-MCP tools in-process


_RT: Runtime | None = None


def set_runtime(rt: Runtime | None) -> None:
    global _RT
    _RT = rt


def runtime() -> Runtime:
    global _RT
    if _RT is None:
        _RT = build_runtime(get_settings())
    return _RT


def confluence_base(s: Settings) -> str:
    """Scoped API tokens only work through the Atlassian gateway, which needs the cloud ID."""
    if s.confluence_cloud_id:
        return f"https://api.atlassian.com/ex/confluence/{s.confluence_cloud_id}/wiki"
    url = s.confluence_url.rstrip("/")
    if url and "atlassian.net" in url and not url.endswith("/wiki"):
        url += "/wiki"
    return url


def build_runtime(s: Settings) -> Runtime:
    masker = Masker(s.secret_values())
    jira = JiraService(ReadOnlyHttp(s.jira_url, s.jira_username, s.jira_api_token), s, masker)
    conf_http = ReadOnlyHttp(confluence_base(s), s.confluence_username, s.confluence_api_token)
    playwright = None
    if s.playwright_mcp_url:
        from app.mcp.client import mcp_session
        playwright = lambda: mcp_session(s.playwright_mcp_url)  # noqa: E731
    gw = LlmGateway(OllamaProvider(s), s, masker)
    svc = Services(jira=jira, kb=Kb(s), masker=masker, sync=ConfluenceSync(s, conf_http), playwright=playwright)
    return Runtime(s=s, gw=gw, svc=svc)


# ---------------------------------------------------------------------------------------------------------
class GState(TypedDict, total=False):
    cycle_id: str
    start: str
    revise: bool
    reopen_from: str | None
    force_refresh: bool
    pre_sync: bool
    gate_done: bool


def _ctx(rt: Runtime, cycle: dict, stage: str, state: GState) -> Ctx:
    return Ctx(cycle=cycle, s=rt.s, gw=rt.gw, svc=rt.svc, stage=stage,
               revise=bool(state.get("revise")) and stage == state.get("start"),
               reopen_from=state.get("reopen_from"),
               extra={"force_refresh": state.get("force_refresh", False), "gate_done": state.get("gate_done", False)})


def _fail(cycle_id: str, stage: str, err: dict) -> None:
    store.update_cycle(cycle_id, status="FAILED", stage=stage, error=err)
    store.emit(cycle_id, "error", stage=stage, message=err.get("message", ""), data=err)
    store.audit("cycle.failed", cycle_id, status="error", cycle_id=cycle_id, detail=err)


def _cancelled(cycle_id: str, stage: str) -> None:
    store.update_cycle(cycle_id, status="CANCELLED", stage=stage, error=None)
    store.emit(cycle_id, "cancelled", stage=stage, message="stopped by user")
    store.audit("cycle.cancelled", cycle_id, cycle_id=cycle_id)


def _list_files(root: str) -> list[str]:
    out = []
    for d, dirs, fs in os.walk(root):
        dirs[:] = [x for x in dirs if x != "_revisions"]
        for f in fs:
            if f != docs.MARKER:
                out.append(os.path.relpath(os.path.join(d, f), root).replace("\\", "/"))
    return out


def _publish(ctx: Ctx, rt: Runtime) -> dict:
    files = docs.render_stage(ctx.cycle, "publish", rt.s.output_dir, rt.svc)
    outdir = docs.base_dir(rt.s.output_dir, ctx.cycle["ticket_id"])
    names = sorted(_list_files(outdir))
    info = {"path": outdir, "files": names, "ticket": ctx.cycle["ticket_id"], "revision": ctx.rev,
            "cycle_id": ctx.cid, "rendered": files}
    if rt.deliver:
        rt.deliver(info)
    elif rt.s.n8n_webhook_url:
        try:
            r = httpx.post(rt.s.n8n_webhook_url, json=info, timeout=10)
            store.audit("n8n.deliver", rt.s.n8n_webhook_url, status="ok" if r.is_success else "error",
                        cycle_id=ctx.cid, detail={"http": r.status_code})
        except httpx.HTTPError as e:
            store.audit("n8n.deliver", rt.s.n8n_webhook_url, status="error", cycle_id=ctx.cid, detail={"error": str(e)[:200]})
    return info


def _should_discover(ctx: Ctx) -> tuple[bool, str]:
    """Exploring the real application is part of every cycle (scenarios are designed after seeing the flow).
    It is skipped only when a human chose to proceed without it, or when it is switched off."""
    asked = [q for q in store.list_questions(cycle_id=ctx.cid, revision=ctx.rev, stage="discover") if q["kind"] == "approval"]
    if any(q["status"] == "ANSWERED" and q["answer"].strip().lower().startswith("proceed") for q in asked):
        return False, "human chose to proceed without exploration"
    if not ctx.s.app_url or not ctx.svc.playwright:   # no application configured: nothing to explore
        return False, "APP_URL or Playwright MCP not configured"
    if not explorer.approved(ctx):
        return False, "exploration not approved"
    return True, ""

def make_node(rt: Runtime, stage: str):
    def node(state: GState) -> GState:
        cid = state["cycle_id"]
        cycle = store.get_cycle(cid)
        if store.is_cancelled(cid):
            _cancelled(cid, stage)
            return {"revise": False}
        ctx = _ctx(rt, cycle, stage, state)
        store.update_cycle(cid, status="RUNNING", stage=stage, error=None)
        agent = _STAGE_AGENT[stage]
        try:
            if stage == "discover":
                ok, why = _should_discover(ctx)
                if not ok:
                    store.save_output(cid, ctx.rev, "discover", agent, {"skipped": True, "reason": why})
                    store.emit(cid, "stage_skipped", stage=stage, agent=agent, message=why)
                    return {"revise": False}
            store.emit(cid, "stage_start", stage=stage, agent=agent, message=f"{stage} started")
            if stage == "fetch":
                data = fetch.run(ctx)
            elif stage == "understand":
                data = planner.run(ctx)
            elif stage == "design":
                data = designer.run(ctx)
            elif stage == "validate":
                data = validator.run(ctx)
            elif stage == "review":
                data = reviewer.run(ctx)
            elif stage == "discover":
                data = explorer.run(ctx)
            else:
                data = _publish(ctx, rt)
            store.save_output(cid, ctx.rev, stage, agent, data)
            if stage != "publish":
                docs.render_stage(cycle, stage, rt.s.output_dir, rt.svc)
            for q in store.list_questions(cycle_id=cid, revision=ctx.rev, stage=stage):
                docs.render_question_file(cycle, q, rt.s.output_dir)
            store.emit(cid, "stage_end", stage=stage, agent=agent, message=f"{stage} finished")
        except AppError as e:
            if e.code == "CANCELLED":
                _cancelled(cid, stage)
            else:
                _fail(cid, stage, e.to_dict() | {"stage": stage, "cycle_id": cid})
            return {"revise": False}
        except Exception as e:  # noqa: BLE001
            _fail(cid, stage, {"code": "INTERNAL_ERROR", "message": f"{type(e).__name__}: {str(e)[:300]}",
                               "stage": stage, "retryable": True, "cycle_id": cid})
            return {"revise": False}
        if store.is_cancelled(cid):
            _cancelled(cid, stage)
            return {"revise": False}
        open_q = store.list_questions(cycle_id=cid, revision=ctx.rev, status="OPEN")
        if open_q:
            store.update_cycle(cid, status="WAITING_HUMAN", stage=stage)
            store.emit(cid, "hold", stage=stage, agent=agent,
                       message=f"{len(open_q)} question(s) waiting for a human answer",
                       data={"questions": [q["key"] for q in open_q]})
        elif stage == "publish":
            store.update_cycle(cid, status="COMPLETED", stage=stage)
            store.emit(cid, "completed", stage=stage, message="cycle completed")
        return {"revise": False}
    return node


def _router(nxt: str):
    def route(state: GState) -> str:
        c = store.get_cycle(state["cycle_id"])
        return nxt if c and c["status"] == "RUNNING" else END
    return route


def build_graph(rt: Runtime):
    g = StateGraph(GState)
    for st in STAGES:
        g.add_node(st, make_node(rt, st))
    g.add_conditional_edges(START, lambda s: s["start"], {st: st for st in STAGES})
    for i, st in enumerate(STAGES):
        nxt = STAGES[i + 1] if i + 1 < len(STAGES) else END
        g.add_conditional_edges(st, _router(nxt), {nxt: nxt, END: END} if nxt != END else {END: END})
    return g.compile()


def _pre_sync(rt: Runtime, cid: str) -> None:
    """A human chose 'Sync from Confluence first'. Runs the manual sync inside this cycle, then fetch runs again."""
    store.emit(cid, "tool", stage="fetch", agent="confluence_reader", message="Confluence sync started (chosen by a human)")
    sync = rt.svc.sync
    if sync is None:
        raise AppError("SYNC_NOT_AVAILABLE", "Confluence sync is not configured", status_code=503)
    stop = threading.Event()
    result = sync.run(stop)
    store.emit(cid, "tool", stage="fetch", agent="confluence_reader",
               message=f"sync finished: NEW {result['new']} UPD {result['upd']} SKIP {result['skip']} ERR {result['err']}",
               data=result)


def _run_job(rt: Runtime, state: GState) -> None:
    cid = state["cycle_id"]
    try:
        if state.get("pre_sync"):
            _pre_sync(rt, cid)
        build_graph(rt).invoke(state)
    except AppError as e:
        _fail(cid, state.get("start", ""), e.to_dict() | {"cycle_id": cid})
    except Exception as e:  # noqa: BLE001
        _fail(cid, state.get("start", ""), {"code": "INTERNAL_ERROR", "message": str(e)[:300], "retryable": True})


def submit(state: GState) -> None:
    rt = runtime()
    if rt.sync:
        _run_job(rt, state)
    else:
        rt.pool.submit(_run_job, rt, state)


# ---- public operations -----------------------------------------------------------------------------------------------
def create_cycle(ticket_id: str) -> dict:
    ticket = validate_ticket_id(ticket_id)
    rt = runtime()
    if confluence_sync.is_running(rt.s):
        raise AppError("SYNC_RUNNING", "A Confluence sync is running. Wait for it to finish or stop it first.", status_code=409)
    cid = uuid.uuid4().hex[:12]
    with session_scope() as s:
        busy = s.query(Cycle).filter(Cycle.ticket_id == ticket, Cycle.status.in_(["RUNNING", "WAITING_HUMAN"])).first()
        if busy:
            raise AppError("TICKET_BUSY", f"{ticket} already has an open cycle ({busy.id}, {busy.status}). "
                           "Open it, or stop it first.", status_code=409)
        s.add(Cycle(id=cid, ticket_id=ticket, status="RUNNING", stage="fetch", revision=1, options={}))
    store.emit(cid, "cycle_created", stage="intake", message=f"cycle created for {ticket}")
    store.audit("cycle.create", ticket, cycle_id=cid)
    submit({"cycle_id": cid, "start": "fetch", "revise": False, "reopen_from": None})
    return store.get_cycle(cid)


def cancel_cycle(cycle_id: str) -> dict:
    c = store.get_cycle(cycle_id)
    if not c:
        raise AppError("NOT_FOUND", "cycle not found", status_code=404)
    if c["status"] == "RUNNING":
        store.set_cancel(cycle_id, True)
        store.emit(cycle_id, "cancel_requested", stage=c["stage"], message="stop requested, finishing the current step")
    elif c["status"] in ("WAITING_HUMAN", "FAILED"):
        store.set_cancel(cycle_id, False)
        _cancelled(cycle_id, c["stage"])
    return store.get_cycle(cycle_id)


def submit_answer(qid: int, answer: str, by: str = "user") -> dict:
    q = store.answer_question(qid, answer, by)
    cycle = store.get_cycle(q["cycle_id"])
    rt = runtime()
    docs.render_question_file(cycle, q, rt.s.output_dir)
    store.audit("question.answer", q["key"], cycle_id=cycle["id"], actor=by)
    if cycle["status"] == "WAITING_HUMAN" and not store.list_questions(
            cycle_id=cycle["id"], revision=cycle["revision"], status="OPEN"):
        resume(cycle["id"])
    return q


def resume(cycle_id: str) -> dict:
    """After answers: re-run the holding stage (revise) if a clarify question was answered, else continue."""
    c = store.get_cycle(cycle_id)
    if not c:
        raise AppError("NOT_FOUND", "cycle not found", status_code=404)
    if c["status"] == "RUNNING":
        raise AppError("CYCLE_RUNNING", "cycle is already running", status_code=409)
    if c["status"] == "COMPLETED":
        raise AppError("CYCLE_COMPLETED", "cycle is completed. Use reopen.", status_code=409)
    stage = c["stage"]
    extra: dict = {}
    if c["status"] in ("FAILED", "CANCELLED"):
        store.set_cancel(cycle_id, False)
        start, revise = stage, False
    else:
        qs = [q for q in store.list_questions(cycle_id=cycle_id, revision=c["revision"], stage=stage)
              if q["status"] == "ANSWERED"]
        counts = dict((c["options"] or {}).get("revise_counts", {}))
        key = f"{c['revision']}:{stage}"
        if any(q["kind"] == "approval" and q["answer"].lower().startswith("sync") for q in qs):
            start, revise = "fetch", False
            extra = {"pre_sync": True, "gate_done": True, "force_refresh": False}
        elif any(q["kind"] == "approval" and q["answer"].strip().lower().startswith("retry") for q in qs):
            start, revise = stage, False
        elif any(q["kind"] == "clarify" for q in qs) and counts.get(key, 0) < MAX_REVISE_ROUNDS:
            start, revise = stage, True
            counts[key] = counts.get(key, 0) + 1
            store.update_cycle(cycle_id, options={**(c["options"] or {}), "revise_counts": counts})
        else:
            i = STAGES.index(stage)
            start, revise = STAGES[min(i + 1, len(STAGES) - 1)], False
    store.update_cycle(cycle_id, status="RUNNING", error=None)
    store.emit(cycle_id, "resume", stage=start, message=f"resumed at {start}" + (" (revise)" if revise else ""))
    submit({"cycle_id": cycle_id, "start": start, "revise": revise,
            "reopen_from": (c["options"] or {}).get("reopen_from"), **extra})
    return store.get_cycle(cycle_id)


def reopen(cycle_id: str, stage: str, query: str) -> dict:
    if stage not in STAGES:
        raise AppError("INVALID_STAGE", f"stage must be one of {STAGES}", status_code=422)
    if not query.strip():
        raise AppError("EMPTY_QUERY", "Write what should change", status_code=422)
    c = store.get_cycle(cycle_id)
    if not c:
        raise AppError("NOT_FOUND", "cycle not found", status_code=404)
    if c["status"] == "RUNNING":
        raise AppError("CYCLE_RUNNING", "wait for the running cycle to stop", status_code=409)
    rt = runtime()
    new_rev = c["revision"] + 1
    docs.snapshot_revision(rt.s.output_dir, c["ticket_id"], c["revision"])
    docs.clear_stage_files(rt.s.output_dir, c["ticket_id"], STAGES[STAGES.index(stage):])
    store.copy_outputs(cycle_id, c["revision"], new_rev, STAGES[:STAGES.index(stage)])
    store.add_decision(c["ticket_id"], f"Reopen request at stage {stage}", query.strip(), "reopen")
    store.set_cancel(cycle_id, False)
    store.update_cycle(cycle_id, revision=new_rev, status="RUNNING", stage=stage, error=None,
                       options={**(c["options"] or {}), "reopen_from": stage})
    store.emit(cycle_id, "reopen", stage=stage, message=f"revision {new_rev} from {stage}: {query[:200]}")
    store.audit("cycle.reopen", c["ticket_id"], cycle_id=cycle_id, detail={"stage": stage, "revision": new_rev})
    submit({"cycle_id": cycle_id, "start": stage, "revise": False, "reopen_from": stage, "force_refresh": stage == "fetch"})
    return store.get_cycle(cycle_id)


def recover_interrupted() -> int:
    """On startup: cycles that were RUNNING when the server stopped become resumable FAILED cycles."""
    n = 0
    with session_scope() as s:
        for c in s.query(Cycle).filter(Cycle.status == "RUNNING"):
            c.status, c.error = "FAILED", {"code": "INTERRUPTED", "message": "Server restarted during the run. Resume to continue.",
                                           "retryable": True, "stage": c.stage, "cycle_id": c.id}
            n += 1
    return n
