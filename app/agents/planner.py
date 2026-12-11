"""Planner: requirement model, use cases (with business role), gaps and questions. One LLM call."""
from app import store
from app.agents.common import Ctx, JSON_ONLY, build_sources, dumps, header, load_docs, ticket_pack
from app.schemas.llm import PlannerOut
from app.store import fp

VERSION = "planner-v1"

SHAPE = ('{"summary":"", "requirements":[{"key":"r1","statement":"","clarity":"clear|partial|unknown",'
         '"sources":["JIRA:KEY","CONF:123","REQ:folder/file.md"],"notes":""}], "use_cases":[{"key":"u1","name":"","covers":["r1"],'
         '"actor":"","business_role":"","business_value":"","preconditions":[],"main_flow":[],"alternate_flows":[],'
         '"exception_flows":[],"postconditions":[]}], "assumptions":[{"key":"a1","text":""}],'
         '"questions":[{"question":"","why":"","options":[],"default":"","role":"BA|Dev|QA|PO|Any","blocks":["r1"]}],'
         '"needs_exploration":false,"exploration_targets":[]}')

RULES = """You are the Planner. Understand the requirement before any test is written.
- Extract atomic requirements. LINKED STORIES are the primary source. Then the ticket itself, comments, attachments and the REQUIREMENT DOCUMENTS.
- The parent epic is context only. It may list many other tickets: ignore those, they are not part of this work.
- clarity: clear = stated with an observable outcome; partial = something is missing; unknown = cannot be derived.
- Cite sources with the IDs in SOURCES. Use ASSUMED only when no source supports it.
- Write use cases (main, alternate, exception flows). For each, state the business role (who in the business) and the business value.
- The feature may not be built yet. Do not guess behaviour. Ask a question when a requirement is partial or unknown and
  the answer changes the tests. Each question needs a sensible default and the role that should answer.
- Never ask something already in HUMAN DECISIONS.
- exploration_targets: list EVERY application screen, popup or menu the requirement touches, in the order a user visits
  them, as short names that say where each is opened from (for example "Detailed Inventory on Hand screen",
  "Transaction History popup from Detailed Inventory on Hand"). Leave it empty only if the work has no user screen.
  The application is explored before any scenario is designed. Set needs_exploration to true when you list targets."""


def _context(ctx: Ctx):
    fetch = store.get_output(ctx.cid, ctx.rev, "fetch") or {}
    bundle = ctx.svc.jira.cached_bundle(ctx.cycle["ticket_id"]) or {}
    docs = load_docs(ctx, fetch)
    decisions = store.decisions_for(ctx.cycle["ticket_id"])
    return fetch, bundle, docs, decisions


def build_prompt(ctx: Ctx) -> str:
    fetch, bundle, docs, decisions = _context(ctx)
    sources = build_sources(bundle, docs, decisions, [])
    parts = [header("planner", VERSION), RULES, "\n", JSON_ONLY, "\nSHAPE: ", SHAPE, "\n",
             "\n## SOURCES\n" + "\n".join(f"- {k}: {v}" for k, v in sources.items()), "\n",
             ticket_pack(bundle, docs, fetch.get("missing_pages", []), decisions)]
    if ctx.revise:
        prev = store.get_output(ctx.cid, ctx.rev, "understand")
        if prev:
            parts.append("\n## PREVIOUS MODEL (update it using the HUMAN DECISIONS; keep ids' meaning; return the full model)\n"
                         + dumps({"requirements": prev["requirements"], "use_cases": prev["use_cases"]}))
    return "".join(parts)


def run(ctx: Ctx) -> dict:
    prompt = build_prompt(ctx)
    out: PlannerOut = ctx.gw.json(prompt, PlannerOut, agent="planner", stage="understand", cycle_id=ctx.cid,
                                  prompt_version=VERSION)
    fetch, bundle, docs, decisions = _context(ctx)
    known = set(build_sources(bundle, docs, decisions, []))
    prior = (store.get_output(ctx.cid, ctx.rev, "understand")
             or store.get_output(ctx.cid, ctx.rev - 1, "understand") or {})
    req_ids = {fp(r["statement"]): r["id"] for r in prior.get("requirements", [])}
    uc_ids = {fp(u["name"]): u["id"] for u in prior.get("use_cases", [])}

    def assign(prefix: str, taken: dict, text: str, used: set) -> str:
        if taken.get(fp(text)) and taken[fp(text)] not in used:
            return taken[fp(text)]
        n = 1
        while f"{prefix}-{n:03d}" in used or f"{prefix}-{n:03d}" in taken.values():
            n += 1
        return f"{prefix}-{n:03d}"

    key_map: dict[str, str] = {}
    reqs, used = [], set()
    for r in out.requirements:
        rid = assign("REQ", req_ids, r.statement, used)
        used.add(rid)
        key_map[r.key] = rid
        srcs = [s for s in r.sources if s in known] or ["ASSUMED"]
        reqs.append({"id": rid, "fp": fp(r.statement), "statement": r.statement, "clarity": r.clarity,
                     "sources": srcs, "notes": r.notes})
    ucs, used_u = [], set()
    for u in out.use_cases:
        uid = assign("UC", uc_ids, u.name, used_u)
        used_u.add(uid)
        key_map[u.key] = uid
        d = u.model_dump()
        d.update({"id": uid, "covers": [key_map.get(c, c) for c in u.covers]})
        d.pop("key", None)
        ucs.append(d)
    assumptions = [{"id": f"AS-{i:03d}", "text": a.text} for i, a in enumerate(out.assumptions, 1)]

    asked = []
    for q in out.questions:
        created = store.add_question(ctx.cycle, "understand", "planner", text=q.question, why=q.why,
                                     options=q.options, default=q.default, role=q.role,
                                     blocks=[key_map.get(b, b) for b in q.blocks])
        if created:
            asked.append(created["key"])

    targets = [t for t in out.exploration_targets if t.strip()]
    explore = bool(targets and ctx.s.app_url)
    if explore and not store.get_setting_all()["explore_auto"] and not ctx.revise:
        store.add_question(
            ctx.cycle, "understand", "planner", kind="approval", role="QA",
            text=f"Allow the App Explorer to browse the test application read-only (login and search only) "
                 f"to observe: {', '.join(targets)}?",
            why="Seeing the running screens gives more accurate scenarios.", options=["Approve", "Skip"],
            default="Approve")
    return {"summary": out.summary, "requirements": reqs, "use_cases": ucs, "assumptions": assumptions,
            "asked": asked, "needs_exploration": explore, "exploration_targets": targets,
            "sources": sorted(known)}
