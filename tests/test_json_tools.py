import pytest
from pydantic import BaseModel

from app.errors import LlmInvalidOutput
from app.llm.base import LlmResult
from app.llm.json_tools import complete_json, extract_json_text


class M(BaseModel):
    a: int


def _res(text):
    return LlmResult(text=text, model="auto", mode="t", duration_s=0.1, chars_in=1, chars_out=len(text),
                     tokens_in_est=1, tokens_out_est=1, credit_multiplier=1.0)


class Fake:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def complete(self, prompt, *, model=None, timeout_s=None):
        self.prompts.append(prompt)
        return _res(self.replies.pop(0))

    def status(self):
        return {}


def test_extract_strips_fences_and_prose():
    assert extract_json_text('Here:\n```json\n{"a": 1}\n```\nDone') == '{"a": 1}'
    assert extract_json_text('{"a": 1}') == '{"a": 1}'


def test_valid_first_try():
    parsed, results = complete_json(Fake('```json\n{"a": 1}\n```'), "p", M)
    assert parsed.a == 1 and len(results) == 1


def test_repair_once_then_ok():
    fake = Fake("not json", '{"a": 2}')
    parsed, results = complete_json(fake, "p", M)
    assert parsed.a == 2 and len(results) == 2
    assert "not valid" in fake.prompts[1] and "not json" in fake.prompts[1]


def test_fails_after_repair():
    with pytest.raises(LlmInvalidOutput):
        complete_json(Fake("x", "y"), "p", M)
