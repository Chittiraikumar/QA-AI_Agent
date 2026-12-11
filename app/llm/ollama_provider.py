import time

import httpx

from app.config import Settings
from app.errors import LlmError, LlmTimeout
from app.llm.base import LlmResult, est_tokens


class OllamaProvider:
    def __init__(self, settings: Settings):
        self.s = settings

    def complete(self, prompt: str, *, model: str | None = None, timeout_s: int | None = None) -> LlmResult:
        model = model or self.s.ollama_model_default
        if not model:
            raise LlmError("OLLAMA_NO_MODEL", "OLLAMA_MODEL_DEFAULT is not set in .env", retryable=False)
        timeout = timeout_s or self.s.ollama_timeout_s
        base_url = self.s.ollama_base_url.rstrip("/")
        if not base_url:
            raise LlmError("OLLAMA_NO_URL", "OLLAMA_BASE_URL is not set in .env", retryable=False)
        started = time.perf_counter()
        try:
            r = httpx.post(
                f"{base_url}/api/generate",
                json={"model": model, "prompt": prompt, "stream": False},
                timeout=timeout + 15,
            )
        except httpx.TimeoutException as e:
            raise LlmTimeout() from e
        except httpx.HTTPError as e:
            raise LlmError("OLLAMA_UNREACHABLE", f"Ollama not reachable at {base_url}: {e}", retryable=True) from e
        duration = time.perf_counter() - started
        if r.status_code != 200:
            raise LlmError("OLLAMA_ERROR", f"Ollama returned HTTP {r.status_code}: {r.text[:200]}", retryable=True)
        data = r.json()
        text = data.get("response", "")
        if not text:
            raise LlmError("OLLAMA_EMPTY", "Ollama returned an empty response", retryable=True)
        tokens_in = data.get("prompt_eval_count") or est_tokens(prompt)
        tokens_out = data.get("eval_count") or est_tokens(text)
        return LlmResult(
            text=text,
            model=model,
            mode="ollama",
            duration_s=round(duration, 2),
            chars_in=len(prompt),
            chars_out=len(text),
            tokens_in_est=tokens_in,
            tokens_out_est=tokens_out,
            credit_multiplier=None,
            tokens_estimated=not bool(data.get("prompt_eval_count")),
        )

    def status(self) -> dict:
        base_url = self.s.ollama_base_url.rstrip("/")
        if not base_url:
            return {"connected": False, "detail": "OLLAMA_BASE_URL is not set in .env"}
        try:
            r = httpx.get(f"{base_url}/api/tags", timeout=5)
        except httpx.HTTPError as e:
            return {"connected": False, "detail": f"Ollama not reachable at {base_url}: {str(e)[:120]}"}
        if r.status_code != 200:
            return {"connected": False, "detail": f"HTTP {r.status_code}"}
        models = [m["name"] for m in r.json().get("models", [])]
        return {"connected": True, "models": models, "base_url": base_url}
