from dataclasses import dataclass
from typing import Protocol


def est_tokens(text: str) -> int:
    """Rough estimate (4 chars per token)."""
    return max(1, len(text) // 4)


@dataclass
class LlmResult:
    text: str
    model: str
    mode: str
    duration_s: float
    chars_in: int
    chars_out: int
    tokens_in_est: int
    tokens_out_est: int
    credit_multiplier: float | None
    tokens_estimated: bool = True


class LlmProvider(Protocol):
    def complete(self, prompt: str, *, model: str | None = None, timeout_s: int | None = None) -> LlmResult: ...

    def status(self) -> dict: ...
