"""Single entry point for LLM calls: mask, preview, result cache, usage log, JSON validation."""
import hashlib
import time
from datetime import datetime, timezone
from typing import TypeVar

from pydantic import BaseModel
from sqlalchemy import delete

from app.config import Settings
from app.db.models import LlmCache
from app.db.session import session_scope
from app.db.usage import record_usage
from app.errors import AppError
from app.llm.base import LlmProvider, LlmResult, est_tokens
from app.llm.json_tools import complete_json, extract_json_text
from app.masking import Masker
from app.store import audit, get_setting_all

T = TypeVar("T", bound=BaseModel)


class LlmGateway:
    def __init__(self, provider: LlmProvider, settings: Settings, masker: Masker):
        self.provider, self.s, self.masker = provider, settings, masker

    def model_for(self, agent: str) -> str | None:
        choice = get_setting_all()["models"].get(agent, "")
        if choice == "light":
            return self.s.ollama_model_light or None
        return choice or self.s.ollama_model_default or None

    def _key(self, prompt_version: str, model: str | None, prompt: str) -> str:
        return hashlib.sha256(f"{prompt_version}|{model or 'auto'}|{prompt}".encode()).hexdigest()

    def preview(self, prompt: str, agent: str, prompt_version: str = "") -> dict:
        masked, n = self.masker.mask(prompt)
        model = self.model_for(agent)
        with session_scope() as s:
            cached = s.get(LlmCache, self._key(prompt_version, model, masked)) is not None
        tokens = est_tokens(masked)
        return {"agent": agent, "model": model or self.s.ollama_model_default, "prompt": masked, "masked_count": n,
                "tokens_in_est": tokens, "cache_hit_expected": cached}

    def json(self, prompt: str, model_cls: type[T], *, agent: str, stage: str, cycle_id: str | None,
             prompt_version: str, purpose: str = "") -> T:
        from app.store import is_cancelled
        if is_cancelled(cycle_id):
            raise AppError("CANCELLED", "Cancelled by user", status_code=409)
        masked, _ = self.masker.mask(prompt)
        model = self.model_for(agent)
        key = self._key(prompt_version, model, masked)
        with session_scope() as s:
            hit = s.get(LlmCache, key)
            cached_text = hit.response if hit else None
        if cached_text is not None:
            try:
                parsed = model_cls.model_validate_json(extract_json_text(cached_text))
                record_usage(None, agent=agent, stage=stage, purpose=purpose or agent, cycle_id=cycle_id,
                             cache_hit=True, model=model or "auto", chars_in=len(masked),
                             tokens_in_est=est_tokens(masked))
                return parsed
            except ValueError:
                pass  # bad cache entry, call again
        started = time.perf_counter()
        try:
            parsed, results = complete_json(self.provider, masked, model_cls, model=model)
        except AppError as e:
            record_usage(None, agent=agent, stage=stage, purpose=purpose or agent, cycle_id=cycle_id, ok=False,
                         error_code=e.code, model=model or "auto", chars_in=len(masked),
                         tokens_in_est=est_tokens(masked))
            audit("llm.call", agent, status="error", cycle_id=cycle_id, detail={"code": e.code})
            raise
        for r in results:
            record_usage(r, agent=agent, stage=stage, purpose=purpose or agent, cycle_id=cycle_id)
        audit("llm.call", agent, cycle_id=cycle_id, duration_ms=int((time.perf_counter() - started) * 1000),
              detail={"calls": len(results), "model": results[-1].model})
        with session_scope() as s:
            s.merge(LlmCache(key=key, response=results[-1].text, model=results[-1].model,
                             created_at=datetime.now(timezone.utc)))
        return parsed


def purge_llm_cache(older_than_days: int) -> int:
    from datetime import timedelta
    cutoff = datetime.now(timezone.utc) - timedelta(days=older_than_days)
    with session_scope() as s:
        return s.execute(delete(LlmCache).where(LlmCache.created_at < cutoff)).rowcount or 0


__all__ = ["LlmGateway", "purge_llm_cache", "LlmResult"]
