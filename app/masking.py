"""Masks credentials everywhere: before the LLM, before the cache, in logs and in outputs.
Ticket IDs are not masked."""
import re

_PATTERNS = [
    (re.compile(r"(?i)\b(password|passwd|pwd|secret|api[_ -]?key|token)\b(\s*(?:is|:|=)\s*)([^\s,;\"']{3,})"), r"\1\2***"),
    (re.compile(r"(?i)\b(Bearer|Basic)\s+[A-Za-z0-9._~+/=-]{12,}"), r"\1 ***"),
    (re.compile(r"\bATATT[A-Za-z0-9_\-=]{20,}"), "***"),
    (re.compile(r"\bksk_[A-Za-z0-9]{8,}"), "***"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "***"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "***"),
]


class Masker:
    def __init__(self, secrets: list[str] | None = None):
        self.secrets = sorted({s for s in (secrets or []) if s and len(s) >= 6}, key=len, reverse=True)

    def mask(self, text: str) -> tuple[str, int]:
        if not text:
            return text, 0
        count = 0
        for s in self.secrets:
            n = text.count(s)
            if n:
                text = text.replace(s, "***")
                count += n
        for pat, repl in _PATTERNS:
            text, n = pat.subn(repl, text)
            count += n
        return text, count

    def mask_obj(self, obj):
        """Mask every string inside nested dict/list data. Returns (obj, count)."""
        total = 0

        def walk(o):
            nonlocal total
            if isinstance(o, str):
                m, n = self.mask(o)
                total += n
                return m
            if isinstance(o, list):
                return [walk(x) for x in o]
            if isinstance(o, dict):
                return {k: walk(v) for k, v in o.items()}
            return o

        return walk(obj), total


def default_masker() -> Masker:
    from app.config import get_settings
    return Masker(get_settings().secret_values())
