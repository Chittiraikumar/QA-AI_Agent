"""Ollama smoke test. Sends a few small prompts.

Usage (from the project root):
    python -m scripts.spike --models llama3.2 --runs 3
Requires Ollama to be running and OLLAMA_BASE_URL / OLLAMA_MODEL_DEFAULT set in .env.
"""
import argparse
import statistics

from pydantic import BaseModel

from app.config import get_settings
from app.db.session import init_db
from app.db.usage import record_usage
from app.errors import AppError
from app.llm.json_tools import complete_json
from app.llm.ollama_provider import OllamaProvider


class Item(BaseModel):
    key: str
    statement: str


class Items(BaseModel):
    requirements: list[Item]


PROMPT = (
    'Return ONLY a JSON object, no prose, no code fences, in this shape: '
    '{"requirements":[{"key":"r1","statement":"text"}]}. '
    "Extract requirements from this text: User can search items by name and filter by category. "
    "Results show name, price and stock. An empty search shows all items."
)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", default="claude-haiku-4.5,auto")
    ap.add_argument("--runs", type=int, default=3)
    args = ap.parse_args()
    init_db()
    provider = OllamaProvider(get_settings())
    print("status:", provider.status())
    for model in args.models.split(","):
        ok = fenced = repaired = 0
        times: list[float] = []
        for _ in range(args.runs):
            try:
                _, results = complete_json(provider, PROMPT, Items, model=model)
            except AppError as e:
                print(f"  {model}: FAIL {e.code}: {e.message[:120]}")
                continue
            ok += 1
            fenced += "```" in results[0].text
            repaired += len(results) > 1
            times.append(sum(r.duration_s for r in results))
            for r in results:
                record_usage(r, agent="spike", stage="phase0", purpose="spike")
        if times:
            print(f"{model}: ok {ok}/{args.runs}, fenced {fenced}, repaired {repaired}, "
                  f"avg {statistics.mean(times):.1f}s, max {max(times):.1f}s")


if __name__ == "__main__":
    main()
