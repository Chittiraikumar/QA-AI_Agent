"""One error model for API and UI: {code, message, stage, retryable, cycle_id}."""
import logging

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

log = logging.getLogger("app.errors")


class AppError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        stage: str | None = None,
        retryable: bool = False,
        cycle_id: str | None = None,
        status_code: int = 500,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.stage = stage
        self.retryable = retryable
        self.cycle_id = cycle_id
        self.status_code = status_code

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "message": self.message,
            "stage": self.stage,
            "retryable": self.retryable,
            "cycle_id": self.cycle_id,
        }


class LlmError(AppError):
    def __init__(self, code="LLM_ERROR", message="LLM call failed", **kw):
        super().__init__(code, message, status_code=kw.pop("status_code", 502), **kw)


class LlmAuthError(LlmError):
    def __init__(self, message="Ollama is not reachable. Check OLLAMA_BASE_URL in .env.", **kw):
        super().__init__("OLLAMA_UNREACHABLE", message, status_code=503, retryable=False, **kw)


class LlmTimeout(LlmError):
    def __init__(self, message="Ollama call timed out", **kw):
        super().__init__("OLLAMA_TIMEOUT", message, retryable=True, **kw)


class LlmInvalidOutput(LlmError):
    def __init__(self, message="LLM did not return valid JSON for the schema", **kw):
        super().__init__("LLM_INVALID_OUTPUT", message, retryable=False, **kw)


def install_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError):
        return JSONResponse(status_code=exc.status_code, content=exc.to_dict())

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception):
        log.exception("Unhandled error")
        body = AppError("INTERNAL_ERROR", "Unexpected server error", status_code=500).to_dict()
        return JSONResponse(status_code=500, content=body)
