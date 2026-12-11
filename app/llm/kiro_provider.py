import httpx

from app.config import Settings
from app.errors import AppError, LlmError
from app.llm.base import MODEL_MULTIPLIERS, LlmResult, est_tokens
from app.llm.cli_runner import kiro_whoami, run_kiro_cli


class KiroProvider:
    def __init__(self, settings: Settings):
        self.s = settings

    def complete(self, prompt: str, *, model: str | None = None, timeout_s: int | None = None) -> LlmResult:
        model = model or self.s.kiro_model_default or None
        timeout = timeout_s or self.s.kiro_timeout_s
        if self.s.kiro_mode == "host_bridge":
            text, duration = self._via_bridge(prompt, model, timeout)
        else:
            text, duration = run_kiro_cli(prompt, cli_path=self.s.kiro_cli_path, model=model, timeout_s=timeout)
        name = model or "auto"
        return LlmResult(
            text=text,
            model=name,
            mode=self.s.kiro_mode,
            duration_s=round(duration, 2),
            chars_in=len(prompt),
            chars_out=len(text),
            tokens_in_est=est_tokens(prompt),
            tokens_out_est=est_tokens(text),
            credit_multiplier=MODEL_MULTIPLIERS.get(name),
        )

    def status(self) -> dict:
        """Report login state. `state` separates a real logout from an unreachable or misconfigured bridge."""
        if self.s.kiro_mode == "host_bridge":
            base = {"mode": self.s.kiro_mode, "logged_in": False}
            try:
                r = httpx.get(f"{self.s.kiro_bridge_url}/health", timeout=5,
                              headers={"X-Bridge-Token": self.s.bridge_token})
            except httpx.HTTPError as e:
                return {**base, "reachable": False, "state": "bridge_down",
                        "detail": f"Kiro bridge not reachable at {self.s.kiro_bridge_url}: {str(e)[:120]}"}
            if r.status_code == 401:
                return {**base, "reachable": True, "state": "bridge_token",
                        "detail": "Bridge rejected BRIDGE_TOKEN. Restart the bridge with the token from .env"}
            if r.status_code != 200:
                return {**base, "reachable": True, "state": "bridge_error", "detail": f"Bridge returned HTTP {r.status_code}"}
            return {**base, "reachable": True, **r.json()}
        return {"mode": self.s.kiro_mode, "reachable": True, **kiro_whoami(self.s.kiro_cli_path)}
    def _via_bridge(self, prompt: str, model: str | None, timeout: int) -> tuple[str, float]:
        try:
            r = httpx.post(
                f"{self.s.kiro_bridge_url}/complete",
                json={"prompt": prompt, "model": model, "timeout_s": timeout},
                headers={"X-Bridge-Token": self.s.bridge_token},
                timeout=timeout + 15,
            )
        except httpx.HTTPError as e:
            raise LlmError("KIRO_BRIDGE_UNREACHABLE", f"Kiro bridge not reachable: {e}", retryable=True) from e
        data = r.json()
        if r.status_code != 200:
            raise AppError(
                data.get("code", "KIRO_BRIDGE_ERROR"),
                data.get("message", "bridge error"),
                retryable=data.get("retryable", False),
                status_code=r.status_code,
            )
        return data["text"], data["duration_s"]
