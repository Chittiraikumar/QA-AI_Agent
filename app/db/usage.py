import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.db.models import UsageLog
from app.db.session import session_scope
from app.llm.base import LlmResult

log = logging.getLogger("app.usage")


def record_usage(result: LlmResult | None, *, agent: str = "", stage: str = "", purpose: str = "",
                 cycle_id: str | None = None, cache_hit: bool = False, ok: bool = True,
                 error_code: str | None = None, model: str = "", chars_in: int = 0, tokens_in_est: int = 0) -> None:
    """Never raises: tracking must not break a cycle."""
    try:
        with session_scope() as s:
            s.add(UsageLog(
                cycle_id=cycle_id, agent=agent, stage=stage, purpose=purpose,
                model=result.model if result else model, mode=result.mode if result else "",
                chars_in=result.chars_in if result else chars_in, chars_out=result.chars_out if result else 0,
                tokens_in_est=result.tokens_in_est if result else tokens_in_est,
                tokens_out_est=result.tokens_out_est if result else 0,
                credit_multiplier=result.credit_multiplier if result else None,
                duration_ms=int(result.duration_s * 1000) if result else 0,
                cache_hit=cache_hit, ok=ok, error_code=error_code))
    except Exception:  # noqa: BLE001
        log.warning("usage log insert failed", exc_info=True)


def _row(u: UsageLog) -> dict:
    return {c.name: (getattr(u, c.name).isoformat() if isinstance(getattr(u, c.name), datetime) else getattr(u, c.name))
            for c in UsageLog.__table__.columns}


def list_usage(limit: int = 100, cycle_id: str | None = None) -> list[dict]:
    with session_scope() as s:
        stmt = select(UsageLog).order_by(UsageLog.id.desc()).limit(limit)
        if cycle_id:
            stmt = stmt.where(UsageLog.cycle_id == cycle_id)
        return [_row(u) for u in s.scalars(stmt)]


def usage_summary(days: int = 30) -> dict:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with session_scope() as s:
        rows = s.scalars(select(UsageLog).where(UsageLog.ts >= since)).all()
    by_agent: dict[str, dict] = {}
    by_day: dict[str, dict] = {}
    for u in rows:
        w = (u.tokens_in_est + u.tokens_out_est) * (u.credit_multiplier or 1.0)
        for bucket, key in ((by_agent, u.agent or "-"), (by_day, u.ts.date().isoformat())):
            b = bucket.setdefault(key, {"calls": 0, "cache_hits": 0, "tokens_est": 0, "weighted_tokens_est": 0.0,
                                        "seconds": 0.0})
            b["calls"] += 1
            b["cache_hits"] += 1 if u.cache_hit else 0
            b["tokens_est"] += u.tokens_in_est + u.tokens_out_est
            b["weighted_tokens_est"] += w
            b["seconds"] += u.duration_ms / 1000
    total_calls = len(rows)
    hits = sum(1 for u in rows if u.cache_hit)
    return {"days": days, "calls": total_calls, "cache_hit_rate": (hits / total_calls) if total_calls else 0.0,
            "by_agent": by_agent, "by_day": by_day,
            "note": "Tokens are estimated (4 chars per token). weighted = tokens x model credit multiplier."}
