"""Database helpers shared by services, agents and routes. Agents never use sessions directly."""
import hashlib
import re
from datetime import datetime, timezone

from sqlalchemy import select

from app.db.models import (AuditLog, ChatMessage, Cycle, Decision, Event, Question, Setting, StageOutput)
from app.db.session import session_scope

DEFAULT_SETTINGS: dict = {
    "explore_auto": True,                  # exploration is part of every cycle; False = ask for approval each cycle
    "allowed_submits": ["login", "search"],
    "quality_judge": True,
    "models": {"planner": "", "designer": "", "validator": "light", "reviewer": "", "chat": "", "explorer": ""},
}


def fp(text: str) -> str:
    norm = re.sub(r"\W+", " ", (text or "").lower()).strip()
    return hashlib.sha1(norm.encode()).hexdigest()[:16]


def audit(action: str, target: str = "", *, status: str = "ok", cycle_id: str | None = None, actor: str = "system",
          detail: dict | None = None, duration_ms: int = 0) -> None:
    try:
        with session_scope() as s:
            s.add(AuditLog(action=action, target=target[:500], status=status, cycle_id=cycle_id, actor=actor,
                           detail=detail or {}, duration_ms=duration_ms))
    except Exception:  # noqa: BLE001  (audit must never break the flow)
        pass


def emit(cycle_id: str, type_: str, *, stage: str = "", agent: str = "", message: str = "", data: dict | None = None):
    with session_scope() as s:
        s.add(Event(cycle_id=cycle_id, type=type_, stage=stage, agent=agent, message=message[:2000], data=data or {}))


def get_setting_all() -> dict:
    with session_scope() as s:
        rows = {r.key: r.value for r in s.scalars(select(Setting))}
    out = {k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
           for k, v in DEFAULT_SETTINGS.items()}
    for k, v in rows.items():
        if k in out:
            out[k] = {**out[k], **v.get("v", {})} if isinstance(out[k], dict) else v.get("v", out[k])
    return out


def set_setting(key: str, value) -> None:
    if key not in DEFAULT_SETTINGS:
        raise KeyError(key)
    with session_scope() as s:
        row = s.get(Setting, key)
        if row:
            row.value = {"v": value}
        else:
            s.add(Setting(key=key, value={"v": value}))


# ---- cycles and outputs -------------------------------------------------
def get_cycle(cycle_id: str) -> dict | None:
    with session_scope() as s:
        c = s.get(Cycle, cycle_id)
        return _cycle_dict(c) if c else None


def _cycle_dict(c: Cycle) -> dict:
    return {"id": c.id, "ticket_id": c.ticket_id, "status": c.status, "stage": c.stage, "revision": c.revision,
            "error": c.error, "options": c.options or {}, "created_at": c.created_at.isoformat(),
            "updated_at": c.updated_at.isoformat()}


def update_cycle(cycle_id: str, **kw) -> None:
    with session_scope() as s:
        c = s.get(Cycle, cycle_id)
        for k, v in kw.items():
            setattr(c, k, v)
        c.updated_at = datetime.now(timezone.utc)


def get_output(cycle_id: str, revision: int, stage: str) -> dict | None:
    with session_scope() as s:
        r = s.scalar(select(StageOutput).where(StageOutput.cycle_id == cycle_id, StageOutput.revision == revision,
                                               StageOutput.stage == stage))
        return r.data if r else None


def save_output(cycle_id: str, revision: int, stage: str, agent: str, data: dict, prompt_version: str = "") -> None:
    with session_scope() as s:
        r = s.scalar(select(StageOutput).where(StageOutput.cycle_id == cycle_id, StageOutput.revision == revision,
                                               StageOutput.stage == stage))
        if r:
            r.data, r.agent, r.prompt_version = data, agent, prompt_version
        else:
            s.add(StageOutput(cycle_id=cycle_id, revision=revision, stage=stage, agent=agent, data=data,
                              prompt_version=prompt_version))


def list_outputs(cycle_id: str, revision: int) -> dict[str, dict]:
    with session_scope() as s:
        rows = s.scalars(select(StageOutput).where(StageOutput.cycle_id == cycle_id,
                                                   StageOutput.revision == revision)).all()
        return {r.stage: r.data for r in rows}


def copy_outputs(cycle_id: str, from_rev: int, to_rev: int, stages: list[str]) -> None:
    for st, data in list_outputs(cycle_id, from_rev).items():
        if st in stages:
            save_output(cycle_id, to_rev, st, data.get("_agent", ""), data)


# ---- decisions ------------------------------------------------------------
def add_decision(ticket_id: str, topic: str, answer: str, source: str) -> None:
    with session_scope() as s:
        s.add(Decision(ticket_id=ticket_id, topic=topic, answer=answer, source=source, fp=fp(topic)))


def decisions_for(ticket_id: str) -> list[dict]:
    with session_scope() as s:
        rows = s.scalars(select(Decision).where(Decision.ticket_id == ticket_id).order_by(Decision.id)).all()
        return [{"topic": r.topic, "answer": r.answer, "source": r.source, "fp": r.fp} for r in rows]


# ---- questions ------------------------------------------------------------
def add_question(cycle: dict, stage: str, raised_by: str, *, text: str, why: str = "", options: list | None = None,
                 default: str = "", role: str = "Any", kind: str = "clarify", blocks: list | None = None) -> dict | None:
    """Create a question unless the same ticket already answered it (no repeats)."""
    f = fp(text)
    with session_scope() as s:
        if kind != "approval" and any(
                d.fp == f for d in s.scalars(select(Decision).where(Decision.ticket_id == cycle["ticket_id"]))):
            return None
        dup = s.scalar(select(Question).where(Question.cycle_id == cycle["id"], Question.revision == cycle["revision"],
                                              Question.fp == f))
        if dup:
            return None
        n = len(s.scalars(select(Question).where(Question.cycle_id == cycle["id"],
                                                 Question.stage == stage)).all()) + 1
        key = f"Q-{stage}-{n:03d}"
        q = Question(key=key, cycle_id=cycle["id"], ticket_id=cycle["ticket_id"], revision=cycle["revision"],
                     stage=stage, kind=kind, raised_by=raised_by, role=role, text=text, why=why,
                     options=options or [], default=default, blocks=blocks or [], fp=f)
        s.add(q)
        s.flush()
        return question_dict(q)


def question_dict(q: Question) -> dict:
    return {"id": q.id, "key": q.key, "cycle_id": q.cycle_id, "ticket_id": q.ticket_id, "revision": q.revision,
            "stage": q.stage, "kind": q.kind, "raised_by": q.raised_by, "role": q.role, "text": q.text,
            "why": q.why, "options": q.options, "default": q.default, "blocks": q.blocks, "status": q.status,
            "answer": q.answer, "answered_by": q.answered_by,
            "answered_at": q.answered_at.isoformat() if q.answered_at else None}


def list_questions(*, cycle_id: str | None = None, status: str | None = None, revision: int | None = None,
                   stage: str | None = None) -> list[dict]:
    with session_scope() as s:
        stmt = select(Question).order_by(Question.id)
        if cycle_id:
            stmt = stmt.where(Question.cycle_id == cycle_id)
        if status:
            stmt = stmt.where(Question.status == status)
        if revision is not None:
            stmt = stmt.where(Question.revision == revision)
        if stage:
            stmt = stmt.where(Question.stage == stage)
        return [question_dict(q) for q in s.scalars(stmt)]


def answer_question(qid: int, answer: str, by: str = "user") -> dict:
    with session_scope() as s:
        q = s.get(Question, qid)
        if q is None:
            raise KeyError(qid)
        q.status, q.answer, q.answered_by = "ANSWERED", answer, by
        q.answered_at = datetime.now(timezone.utc)
        if q.kind != "approval":  # approvals are per cycle, not remembered as facts
            s.add(Decision(ticket_id=q.ticket_id, topic=q.text, answer=answer, source=q.key, fp=q.fp))
        return question_dict(q)


# ---- chat -------------------------------------------------------------------
def add_chat(cycle_id: str, stage: str, role: str, content: str, meta: dict | None = None) -> None:
    with session_scope() as s:
        s.add(ChatMessage(cycle_id=cycle_id, stage=stage, role=role, content=content, meta=meta or {}))


def list_chat(cycle_id: str, stage: str | None = None, limit: int = 100) -> list[dict]:
    with session_scope() as s:
        stmt = select(ChatMessage).where(ChatMessage.cycle_id == cycle_id).order_by(ChatMessage.id)
        if stage:
            stmt = stmt.where(ChatMessage.stage == stage)
        rows = s.scalars(stmt).all()[-limit:]
        return [{"role": r.role, "stage": r.stage, "content": r.content, "meta": r.meta,
                 "ts": r.ts.isoformat()} for r in rows]


# ---- events ---------------------------------------------------------------------
def list_events(cycle_id: str, after: int = 0, limit: int = 500) -> list[dict]:
    with session_scope() as s:
        rows = s.scalars(select(Event).where(Event.cycle_id == cycle_id, Event.id > after)
                         .order_by(Event.id).limit(limit)).all()
        return [{"id": r.id, "ts": r.ts.isoformat(), "type": r.type, "stage": r.stage, "agent": r.agent,
                 "message": r.message, "data": r.data} for r in rows]


# ---- cancel ---------------------------------------------------------------------
def is_cancelled(cycle_id: str | None) -> bool:
    if not cycle_id:
        return False
    with session_scope() as s:
        c = s.get(Cycle, cycle_id)
        return bool(c and (c.options or {}).get("cancel_requested"))


def set_cancel(cycle_id: str, on: bool = True) -> None:
    with session_scope() as s:
        c = s.get(Cycle, cycle_id)
        if c:
            c.options = {**(c.options or {}), "cancel_requested": on}
