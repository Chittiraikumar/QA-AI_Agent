"""Deleting data safely.

- delete_ticket_data: one ticket's cycles, details and cache. Nothing global, no Confluence/Requirement files.
- master_cleanup: everything the app stored, by option. The Requirement folder is only touched with a typed confirmation.
Both refuse while a cycle is running or a Confluence sync is running, so they cannot disturb a live agent flow.
"""
import os
import shutil

from sqlalchemy import delete, func, select

from app import store
from app.config import Settings
from app.db.models import (AppFlow, AuditLog, CaseRating, ChatMessage, Cycle, Decision, Event, LlmCache, Question, Setting,
                           StageOutput, TicketBundle, UsageLog)
from app.db.session import session_scope
from app.errors import AppError
from app.services import confluence_sync

MARKER = ".agent-run.json"


def running_cycles(ticket: str | None = None) -> list[dict]:
    with session_scope() as s:
        stmt = select(Cycle).where(Cycle.status == "RUNNING")
        if ticket:
            stmt = stmt.where(Cycle.ticket_id == ticket)
        return [{"id": c.id, "ticket_id": c.ticket_id, "stage": c.stage} for c in s.scalars(stmt)]


def _guard(settings: Settings, ticket: str | None = None, check_sync: bool = False) -> None:
    run = running_cycles(ticket)
    if run:
        c = run[0]
        raise AppError("CYCLE_RUNNING", f"{c['ticket_id']} is running (stage {c['stage']}). Press Stop on the cycle first.",
                       status_code=409)
    if check_sync and confluence_sync.is_running(settings):
        raise AppError("SYNC_RUNNING", "A Confluence sync is running. Stop it or wait for it to finish.", status_code=409)


def _inside(root: str, path: str) -> bool:
    root, path = os.path.abspath(root), os.path.abspath(path)
    return path.startswith(root + os.sep)


def _rm(root: str, path: str) -> bool:
    if _inside(root, path) and os.path.isdir(path):
        shutil.rmtree(path, ignore_errors=True)
        return True
    return False


def is_managed(settings: Settings, ticket: str) -> bool:
    """A folder in output/ is ours if it carries the marker or the ticket has a cycle in the database."""
    if os.path.isfile(os.path.join(settings.output_dir, ticket, MARKER)):
        return True
    with session_scope() as s:
        return s.scalar(select(func.count()).select_from(Cycle).where(Cycle.ticket_id == ticket)) > 0


def _delete_cycle_rows(s, cycle_ids: list[str]) -> dict:
    out = {}
    for name, model in (("stage_outputs", StageOutput), ("events", Event), ("questions", Question),
                        ("chat_messages", ChatMessage), ("ratings", CaseRating)):
        out[name] = s.execute(delete(model).where(model.cycle_id.in_(cycle_ids))).rowcount or 0
    out["cycles"] = s.execute(delete(Cycle).where(Cycle.id.in_(cycle_ids))).rowcount or 0
    return out


def delete_ticket_data(settings: Settings, ticket: str) -> dict:
    ticket = (ticket or "").strip().upper()
    _guard(settings, ticket)
    with session_scope() as s:
        ids = [c for c in s.scalars(select(Cycle.id).where(Cycle.ticket_id == ticket))]
        res = _delete_cycle_rows(s, ids) if ids else {"cycles": 0}
        res["decisions"] = s.execute(delete(Decision).where(Decision.ticket_id == ticket)).rowcount or 0
        res["jira_cache"] = s.execute(delete(TicketBundle).where(TicketBundle.ticket_id == ticket)).rowcount or 0
    folder = os.path.join(settings.output_dir, ticket)
    res["output_folder"] = False
    if os.path.isdir(folder):
        if res["cycles"] or os.path.isfile(os.path.join(folder, MARKER)):
            res["output_folder"] = _rm(settings.output_dir, folder)
        else:
            res["skipped"] = "output folder was not created by this app, left untouched"
    store.audit("cleanup.ticket", ticket, detail=res)
    return {"ticket": ticket, **res}


def managed_folders(settings: Settings) -> list[str]:
    names = set()
    with session_scope() as s:
        names.update(s.scalars(select(Cycle.ticket_id)))
    if os.path.isdir(settings.output_dir):
        for n in os.listdir(settings.output_dir):
            if os.path.isfile(os.path.join(settings.output_dir, n, MARKER)):
                names.add(n)
    return sorted(n for n in names if os.path.isdir(os.path.join(settings.output_dir, n)))


def master_cleanup(settings: Settings, opts: dict, dry_run: bool = True) -> dict:
    """opts: runs, jira_cache, llm_cache, usage_audit, app_flows, settings, requirement_files (+ confirm_requirement)."""
    _guard(settings, None, check_sync=True)
    plan: dict = {}
    with session_scope() as s:
        count = lambda m: s.scalar(select(func.count()).select_from(m)) or 0  # noqa: E731
        if opts.get("runs"):
            plan.update(cycles=count(Cycle), questions=count(Question), chat_messages=count(ChatMessage),
                        decisions=count(Decision), output_folders=len(managed_folders(settings)))
        if opts.get("jira_cache"):
            plan["jira_cache"] = count(TicketBundle)
        if opts.get("llm_cache"):
            plan["llm_cache"] = count(LlmCache)
        if opts.get("usage_audit"):
            plan.update(usage_log=count(UsageLog), audit_log=count(AuditLog))
        if opts.get("app_flows"):
            plan["app_flows"] = count(AppFlow)
        if opts.get("settings"):
            plan["settings"] = count(Setting)
    if opts.get("requirement_files"):
        if not dry_run and opts.get("confirm_requirement") != "DELETE REQUIREMENT":
            raise AppError("CONFIRM_REQUIRED", 'Type DELETE REQUIREMENT to delete the Requirement folder files', status_code=422)
        n = sum(len(f) for _, _, f in os.walk(settings.requirement_dir)) if os.path.isdir(settings.requirement_dir) else 0
        plan["requirement_files"] = n
    if dry_run:
        return {"dry_run": True, "would_delete": plan}

    folders = managed_folders(settings) if opts.get("runs") else []
    with session_scope() as s:
        if opts.get("runs"):
            for model in (StageOutput, Event, Question, ChatMessage, CaseRating, Cycle, Decision):
                s.execute(delete(model))
        if opts.get("jira_cache"):
            s.execute(delete(TicketBundle))
        if opts.get("llm_cache"):
            s.execute(delete(LlmCache))
        if opts.get("usage_audit"):
            s.execute(delete(UsageLog))
            s.execute(delete(AuditLog))
        if opts.get("app_flows"):
            s.execute(delete(AppFlow))
        if opts.get("settings"):
            s.execute(delete(Setting))
    for n in folders:
        _rm(settings.output_dir, os.path.join(settings.output_dir, n))
    if opts.get("requirement_files") and os.path.isdir(settings.requirement_dir):
        for n in os.listdir(settings.requirement_dir):
            p = os.path.join(settings.requirement_dir, n)
            shutil.rmtree(p, ignore_errors=True) if os.path.isdir(p) else os.remove(p)
    store.audit("cleanup.master", "all", detail=plan)
    return {"dry_run": False, "deleted": plan}
