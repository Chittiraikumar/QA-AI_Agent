"""Reviewer: assumes the implementation will be wrong and looks for how. One LLM call on compact input."""
from app import store
from app.agents.common import Ctx, JSON_ONLY, dumps, header, load_docs
from app.schemas.llm import ReviewerOut

VERSION = "reviewer-v1"

SHAPE = ('{"challenges":[{"challenge":"","why":""}],"failure_ideas":[{"idea":"","category":"abuse|race|permission|data|'
         'boundary|integration|migration","proposed_case":"","severity":"High|Medium|Low"}],'
         '"impact_map":[{"area":"","why":"","cases_at_risk":["TC-001"],"owner":"","confidence":"high|medium|low"}],'
         '"regression":[],"verdict":"APPROVE|APPROVE WITH CONDITIONS|REJECT","verdict_reason":"",'
         '"new_gaps":[{"question":"","why":"","options":[],"default":"","role":"Dev","blocks":[]}]}')

RULES = """You are the Reviewer. Think opposite to the implementation and to the Designer.
- Challenge the requirement: what is ambiguous, contradictory, or missing?
- List ways the implementation could fail that no current case covers (abuse, race, permission, data, boundary, integration, migration).
- Impact map: other screens, APIs, reports, jobs or data that the change can affect, with existing case IDs at risk.
- Suggest regression areas. Give a verdict with a reason.
- new_gaps only for facts a human must decide. Do not repeat HUMAN DECISIONS.
- Do not rewrite the test cases. Report only."""


def build_prompt(ctx: Ctx) -> str:
    model = store.get_output(ctx.cid, ctx.rev, "understand") or {"requirements": [], "use_cases": []}
    design = store.get_output(ctx.cid, ctx.rev, "design") or {"scenarios": [], "cases": []}
    val = store.get_output(ctx.cid, ctx.rev, "validate") or {}
    fetch = store.get_output(ctx.cid, ctx.rev, "fetch") or {}
    pages = load_docs(ctx, fetch, 800)
    decisions = store.decisions_for(ctx.cycle["ticket_id"])
    compact_cases = [{"id": c["id"], "title": c["title"], "type": c["type"], "status": c["status"],
                      "requirement": c["requirement"], "expected": c["final_expected"][:160]} for c in design["cases"]]
    return (header("reviewer", VERSION) + RULES + "\n" + JSON_ONLY + "\nSHAPE: " + SHAPE
            + "\n\n## REQUIREMENTS\n" + dumps([{"id": r["id"], "statement": r["statement"], "clarity": r["clarity"]}
                                              for r in model["requirements"]])
            + "\n\n## USE CASES\n" + dumps([{"id": u["id"], "name": u["name"], "business_role": u["business_role"]}
                                           for u in model["use_cases"]])
            + "\n\n## SCENARIOS\n" + dumps([{"id": s["id"], "title": s["title"], "type": s["type"]}
                                           for s in design["scenarios"]])
            + "\n\n## CASES\n" + dumps(compact_cases)
            + "\n\n## VALIDATION\n" + dumps(val.get("summary", {})) + dumps(val.get("gaps", []))
            + "\n\n## REQUIREMENT DOCUMENTS (titles and excerpts)\n"
            + "\n".join(f"- {p['title']}: {p['text'][:500]}" for p in pages[:8])
            + ("\n\n## HUMAN DECISIONS (final)\n" + "\n".join(f"- {d['topic'][:160]} -> {d['answer'][:240]}"
                                                           for d in decisions) if decisions else ""))


def run(ctx: Ctx) -> dict:
    out: ReviewerOut = ctx.gw.json(build_prompt(ctx), ReviewerOut, agent="reviewer", stage="review",
                                   cycle_id=ctx.cid, prompt_version=VERSION)
    asked = []
    for q in out.new_gaps:
        created = store.add_question(ctx.cycle, "review", "reviewer", kind="info", text=q.question, why=q.why,
                                     options=q.options, default=q.default, role=q.role, blocks=q.blocks)
        if created:
            asked.append(created["key"])
    d = out.model_dump()
    d.pop("new_gaps", None)
    d["asked"] = asked
    return d
