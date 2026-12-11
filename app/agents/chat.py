"""Ask-agent chat on any stage. Answers from that stage's data, sources and decisions. Read-only by default."""
from app import store
from app.agents.common import Ctx, JSON_ONLY, clip, dumps, header, load_docs, ticket_pack
from app.schemas.llm import ChatOut

VERSION = "chat-v1"
STAGES = ["fetch", "understand", "discover", "design", "validate", "review", "publish"]

RULES = ("You are the agent that owns this stage of a test-design cycle. Answer the user's question using ONLY the stage "
         "data, sources and decisions below. Cite source IDs when you use them. If the data does not contain the answer, "
         "say so. If the question shows a real gap or error in this stage's result, set suggests_change=true and say what "
         "should change in 'reason'. Do not change anything yourself.")


def _stage_data(ctx: Ctx, stage: str) -> str:
    cyc, rev = ctx.cid, ctx.rev
    if stage in ("fetch", "understand"):
        fetch = store.get_output(cyc, rev, "fetch") or {}
        bundle = ctx.svc.jira.cached_bundle(ctx.cycle["ticket_id"]) or {}
        docs = load_docs(ctx, fetch, 2500)
        data = clip(ticket_pack(bundle, docs, fetch.get("missing_pages", []), [], budget={"doc": 8000, "att": 3000}), 16000) if bundle else ""
        if stage == "understand":
            data += "\n\n## REQUIREMENT MODEL\n" + dumps(store.get_output(cyc, rev, "understand") or {})
        return data
    if stage == "design":
        d = store.get_output(cyc, rev, "design") or {}
        return clip(dumps(d), 20000)
    if stage == "publish":
        return dumps({k: (v.get("summary") if isinstance(v, dict) else None)
                      for k, v in store.list_outputs(cyc, rev).items()})
    return clip(dumps(store.get_output(cyc, rev, stage) or {}), 20000)


def build_prompt(ctx: Ctx, stage: str, message: str) -> str:
    history = store.list_chat(ctx.cid, stage, limit=6)
    decisions = store.decisions_for(ctx.cycle["ticket_id"])
    return (header("chat", VERSION) + RULES + "\n" + JSON_ONLY +
            '\nSHAPE: {"answer":"","suggests_change":false,"reason":""}\n\n## STAGE: ' + stage + "\n"
            + _stage_data(ctx, stage)
            + ("\n\n## HUMAN DECISIONS\n" + "\n".join(f"- {d['topic'][:160]} -> {d['answer'][:240]}" for d in decisions)
               if decisions else "")
            + ("\n\n## RECENT CHAT\n" + "\n".join(f"{m['role']}: {m['content'][:400]}" for m in history) if history else "")
            + "\n\n## QUESTION\n" + message)


def ask(ctx: Ctx, stage: str, message: str) -> dict:
    out: ChatOut = ctx.gw.json(build_prompt(ctx, stage, message), ChatOut, agent="chat", stage=stage,
                               cycle_id=ctx.cid, prompt_version=VERSION, purpose="chat")
    store.add_chat(ctx.cid, stage, "user", message)
    store.add_chat(ctx.cid, stage, "agent", out.answer, {"suggests_change": out.suggests_change, "reason": out.reason})
    return out.model_dump()
