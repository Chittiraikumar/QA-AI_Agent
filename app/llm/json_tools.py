"""The LLM returns JSON only. Code validates it. Code, not the LLM, formats documents."""
import re
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from app.errors import LlmInvalidOutput
from app.llm.base import LlmProvider, LlmResult

T = TypeVar("T", bound=BaseModel)
_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.S | re.I)


def extract_json_text(text: str) -> str:
    """Strip code fences and surrounding prose (models often add them despite instructions)."""
    m = _FENCE.search(text)
    body = m.group(1) if m else text
    starts = [i for i in (body.find("{"), body.find("[")) if i != -1]
    if not starts:
        return body.strip()
    start = min(starts)
    end = max(body.rfind("}"), body.rfind("]"))
    return body[start : end + 1] if end > start else body[start:]


def complete_json(
    provider: LlmProvider,
    prompt: str,
    model_cls: type[T],
    *,
    model: str | None = None,
    max_repairs: int = 1,
) -> tuple[T, list[LlmResult]]:
    """Call the LLM and validate. On invalid JSON, one repair call carries only the error and the bad reply."""
    results: list[LlmResult] = []
    current = prompt
    for attempt in range(max_repairs + 1):
        res = provider.complete(current, model=model)
        results.append(res)
        try:
            return model_cls.model_validate_json(extract_json_text(res.text)), results
        except (ValidationError, ValueError) as e:
            if attempt == max_repairs:
                raise LlmInvalidOutput() from e
            current = (
                "Your previous reply was not valid for the required JSON shape.\n"
                f"Error: {str(e)[:600]}\n"
                "Return ONLY the corrected JSON, same shape, no prose, no code fences.\n"
                f"Previous reply:\n{res.text[:4000]}"
            )
    raise LlmInvalidOutput()  # unreachable
