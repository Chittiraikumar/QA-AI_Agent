"""Test Designer: scenarios and test cases as JSON. Code assigns IDs and renders Markdown.
Batched by use case (so flows are not designed twice), repeated scenarios and cases are merged by code, then role and API
coverage is completed. Incremental on reopen (unchanged requirements reuse earlier cases)."""
import re

from sqlalchemy import select

from app import store
from app.agents.common import Ctx, JSON_ONLY, build_sources, dumps, header
from app.db.models import AppFlow
from app.db.session import session_scope
from app.schemas.llm import DesignerOut, FixOut

VERSION = "designer-v2"
BATCH = 6
DUP_SCENARIO = 0.6   # word overlap (Jaccard) above which a new scenario repeats an earlier one
DUP_CASE = 0.7

SHAPE = ('{"scenarios":[{"key":"s1","title":"","use_case":"UC-001","requirement":"REQ-001","business_role":"","app_role":"asmadmin",'
         '"type":"positive|negative|boundary|security|regression|api","priority":"High|Medium|Low","objective":"",'
         '"preconditions":[],"status":"CONFIRMED|ASSUMED|BLOCKED","evidence":["JIRA:KEY"],"notes":""}],'
         '"cases":[{"key":"c1","scenario":"s1","title":"","requirement":"REQ-001","use_case":"UC-001","type":"positive",'
         '"priority":"High","status":"CONFIRMED","business_role":"","app_role":"asmadmin","evidence":["CONF:123"],'
         '"verification_path":"API contract|UI observable|DB/state|log/event|documented rule|human approver: name",'
         '"automation_candidate":false,"reusable_flows":["FLOW-login"],"preconditions":[],'
         '"test_data":[{"name":"","value":"","note":""}],"steps":[{"action":"","expected":""}],'
         '"final_expected":"","assumptions":[]}],'
         '"questions":[{"question":"","why":"","options":[],"default":"","role":"QA","blocks":[]}]}')

RULES = """You are the Test Designer. The application was explored before this step: use OBSERVED SCREENS for the real flow.
- Work on the USE CASES and REQUIREMENTS given. One scenario per distinct flow (main, alternate, exception). Add negative
  and boundary scenarios where input, limits or permissions matter. Do NOT repeat a scenario listed in ALREADY DESIGNED.
- Each requirement needs at least one positive case; add negative cases where they matter. A case's requirement must be one
  of the REQUIREMENT ids you were given, and its use_case one of the USE CASE ids.
- A case is atomic: one objective, explicit test data, numbered steps with an expected result per step, and a final expected
  result with concrete values, messages or states. Never write 'works correctly'.
- Steps must follow the real navigation: use the menu path, button names, field names and column headers from OBSERVED SCREENS
  (their 'path' lists the clicks that reached the screen). Do not invent labels. If a screen was not observed, say so in
  assumptions and set status ASSUMED.
- Test data: use values from OBSERVED SCREENS (sample_values) when they fit. Otherwise write 'FIND: ' followed by the exact way to
  find a suitable record in the application (screen, filter, what to look for). A bare placeholder such as <SKU> is not allowed,
  except for the login user and password.
- app_role is the application account the case runs as. ROLES lists them. Use the first role unless the case is about a role.
- status: CONFIRMED only if a source in SOURCES supports the expected result. ASSUMED if you had to assume (list the assumption).
  BLOCKED if the expected result cannot be derived at all.
- evidence: cite IDs from SOURCES only (OBS:<screen> is a source when you used an observed screen).
  verification_path: how someone can verify it (UI observable, contract, documented rule, named approver).
- Ask a question only when a missing fact blocks a concrete expected result. Never re-ask HUMAN DECISIONS.
- Do not write credentials, tokens or passwords."""

EXTRAS_RULES = """You are the Test Designer completing a test pack that already exists. Add ONLY what is missing.
- Do not repeat anything listed in ALREADY DESIGNED.
- MISSING ROLES: for each role listed, write one scenario and its cases that run the main flow of the feature as that role
  (app_role = that account) and check what that role can and cannot see or do. Use only what SOURCES and OBSERVED SCREENS say
  about access. If access for a role is not documented, mark the case ASSUMED and state the assumption.
- API: only when API_CASE is yes, add one scenario of type api with cases that check the data behind the screen (method,
  endpoint, request, response fields). If the endpoint is not in SOURCES, write 'FIND: ' how to read it from the browser network
  tab and mark the case ASSUMED.
- Same rules as before for steps, test data (FIND: ...), evidence and status. Use requirement and use_case ids from the model."""

def _flows(ctx: Ctx) -> list[dict]:
    with session_scope() as s:
        return [{"name": f"FLOW-{f.name}", "status": f.status, "steps": len(f.steps)}
                for f in s.scalars(select(AppFlow).where(AppFlow.app == (ctx.s.app_url or "")))]


def _compact_req(model: dict, req_ids: list[str], uc_ids: list[str] | None = None) -> dict:
    reqs = [{"id": r["id"], "statement": r["statement"], "clarity": r["clarity"], "sources": r["sources"]}
            for r in model["requirements"] if r["id"] in req_ids]
    keep = (lambda u: u["id"] in uc_ids) if uc_ids is not None else (lambda u: not u["covers"] or set(u["covers"]) & set(req_ids))
    ucs = [{k: u[k] for k in ("id", "name", "covers", "business_role", "main_flow", "alternate_flows", "exception_flows")}
           for u in model["use_cases"] if keep(u)]
    return {"requirements": reqs, "use_cases": ucs, "assumptions": model.get("assumptions", [])}


def _sources(ctx: Ctx) -> tuple[dict, list[dict]]:
    fetch = store.get_output(ctx.cid, ctx.rev, "fetch") or {}
    bundle = ctx.svc.jira.cached_bundle(ctx.cycle["ticket_id"]) or {}
    decisions = store.decisions_for(ctx.cycle["ticket_id"])
    flows = _flows(ctx)
    obs = store.get_output(ctx.cid, ctx.rev, "discover") or {}
    names = [{"name": f["name"].replace("FLOW-", "")} for f in flows] + [{"name": s["name"]} for s in obs.get("screens", [])]
    return build_sources(bundle, fetch.get("docs", []), decisions, names), decisions


def _observed(ctx: Ctx) -> list[dict]:
    obs = store.get_output(ctx.cid, ctx.rev, "discover") or {}
    return [{"name": s["name"], "opened_by_path": s.get("path", []), "elements": s.get("elements", [])[:40],
             "sample_values": s.get("sample_values", []), "notes": s.get("notes", "")} for s in obs.get("screens", [])][:12]


def _existing(scenarios: list[dict]) -> list[dict]:
    return [{"id": s["id"], "title": s["title"], "use_case": s.get("use_case", ""), "app_role": s.get("app_role", "")}
            for s in scenarios]


def build_prompt(ctx: Ctx, req_ids: list[str] | None = None, uc_ids: list[str] | None = None,
                 existing: list[dict] | None = None) -> str:
    model = store.get_output(ctx.cid, ctx.rev, "understand") or {"requirements": [], "use_cases": []}
    if req_ids is None:
        first = _batches(model, [r["id"] for r in model["requirements"]])
        req_ids, uc_ids = (first[0] if first else ([], []))
    sources, decisions = _sources(ctx)
    obs = store.get_output(ctx.cid, ctx.rev, "discover") or {}
    parts = [header("designer", VERSION), RULES, "\n", JSON_ONLY, "\nSHAPE: ", SHAPE,
             "\n\n## ROLES\n" + ", ".join(ctx.s.mandatory_roles()),
             "\n\n## SOURCES\n" + "\n".join(f"- {k}: {v}" for k, v in sources.items()),
             "\n\n## KNOWN FLOWS\n" + dumps(_flows(ctx)),
             "\n\n## USE CASES AND REQUIREMENTS TO DESIGN\n" + dumps(_compact_req(model, req_ids, uc_ids))]
    if existing:
        parts.append("\n\n## ALREADY DESIGNED (do not repeat)\n" + dumps(_existing(existing)))
    if obs.get("screens"):
        parts.append("\n\n## OBSERVED SCREENS (evidence OBS:<name>)\n" + dumps(_observed(ctx)))
    elif obs.get("proceeded_without_observation") or obs.get("status") == "failed":
        parts.append("\n\n## NOTE\nThe application could not be observed. Mark steps that depend on screen labels as ASSUMED.")
    if decisions:
        parts.append("\n\n## HUMAN DECISIONS (final)\n" + "\n".join(
            f"- {d['topic'][:200]} -> {d['answer'][:300]} [{d['source']}]" for d in decisions))
    if ctx.revise:
        prev = store.get_output(ctx.cid, ctx.rev, "design")
        if prev:
            parts.append("\n\n## PREVIOUS DESIGN (update using the decisions; return full JSON for these requirements)\n"
                         + dumps({"scenarios": [s for s in prev["scenarios"] if s["requirement"] in req_ids],
                                  "cases": [c for c in prev["cases"] if c["requirement"] in req_ids]}))
    return "".join(parts)


def _batches(model: dict, todo: list[str]) -> list[tuple[list[str], list[str]]]:
    """One batch per use case (its own requirements), so two batches never describe the same flow.
    Requirements that no use case covers go together in a last batch."""
    left = set(todo)
    out: list[tuple[list[str], list[str]]] = []
    for u in model["use_cases"]:
        reqs = [r for r in u["covers"] if r in left]
        if reqs:
            out.append((reqs, [u["id"]]))
            left -= set(reqs)
    rest = [r for r in todo if r in left]
    for i in range(0, len(rest), BATCH):
        out.append((rest[i:i + BATCH], []))
    return out


# ---- near-duplicate detection (code, no LLM) ---------------------------------------------
def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", (text or "").lower()))


def _sim(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 0.0


def _scen_words(s: dict) -> set[str]:
    return _words(f"{s.get('title', '')} {s.get('objective', '')}")


def _case_words(c: dict) -> set[str]:
    return _words(f"{c.get('title', '')} " + " ".join(st.get("action", "") for st in c.get("steps", [])))


def find_dup_scenario(sc: dict, existing: list[dict]) -> dict | None:
    w = _scen_words(sc)
    for e in existing:
        if e.get("app_role", "") == sc.get("app_role", "") and e.get("type") == sc.get("type") and _sim(w, _scen_words(e)) >= DUP_SCENARIO:
            return e
    return None


def find_dup_case(c: dict, existing: list[dict]) -> dict | None:
    w = _case_words(c)
    for e in existing:
        if e.get("app_role", "") == c.get("app_role", "") and _sim(w, _case_words(e)) >= DUP_CASE:
            return e
    return None

def _next_num(items: list[dict], prefix: str) -> int:
    nums = [int(m.group(1)) for i in items if (m := re.match(rf"{prefix}-(\d+)$", i["id"]))]
    return max(nums, default=0) + 1


def _reuse(ctx: Ctx, model: dict) -> tuple[list[dict], list[dict], list[str]]:
    """Incremental: reuse earlier scenarios/cases whose requirement text did not change."""
    if ctx.rev <= 1 or ctx.reopen_from in (None, "design", "validate", "review", "publish", "discover"):
        return [], [], [r["id"] for r in model["requirements"]]
    old_model = store.get_output(ctx.cid, ctx.rev - 1, "understand") or {}
    old_design = store.get_output(ctx.cid, ctx.rev - 1, "design") or {}
    old_fp = {r["id"]: r["fp"] for r in old_model.get("requirements", [])}
    same = {r["id"] for r in model["requirements"] if old_fp.get(r["id"]) == r["fp"]}
    scen = [s for s in old_design.get("scenarios", []) if s.get("requirement") in same]
    cases = [c for c in old_design.get("cases", []) if c.get("requirement") in same]
    done = {c["requirement"] for c in cases}
    return scen, cases, [r["id"] for r in model["requirements"] if r["id"] not in done]


def _add_out(ctx: Ctx, out: DesignerOut, scenarios: list[dict], cases: list[dict], sources: dict, asked: list[str],
             stats: dict) -> None:
    """Merge one LLM answer. A scenario or case that repeats an earlier one is merged into it, not added."""
    smap: dict[str, str] = {}
    for sc in out.scenarios:
        d = sc.model_dump()
        d.update({"evidence": _clean_evidence(sc.evidence, sources)})
        dup = find_dup_scenario(d, scenarios)
        if dup:
            smap[sc.key] = dup["id"]
            stats["dup_scenarios"] += 1
            continue
        sid = f"SC-{_next_num(scenarios, 'SC'):03d}"
        smap[sc.key] = sid
        d.update({"id": sid})
        d.pop("key")
        scenarios.append(d)
    for c in out.cases:
        d = c.model_dump()
        d.update({"scenario": smap.get(c.scenario, c.scenario), "evidence": _clean_evidence(c.evidence, sources)})
        if find_dup_case(d, cases):
            stats["dup_cases"] += 1
            continue
        d.update({"id": f"TC-{_next_num(cases, 'TC'):03d}"})
        d.pop("key")
        if d["status"] == "CONFIRMED" and d["evidence"] == ["ASSUMED"]:
            d["status"] = "ASSUMED"
        cases.append(d)
    for q in out.questions:
        created = store.add_question(ctx.cycle, "design", "designer", text=q.question, why=q.why,
                                     options=q.options, default=q.default, role=q.role, blocks=q.blocks)
        if created:
            asked.append(created["key"])


def _needs_api(ctx: Ctx, model: dict) -> bool:
    text = dumps(model) + " " + " ".join(f"{k} {v}" for k, v in _sources(ctx)[0].items())
    return bool(re.search(r"\b(api|endpoint|payload|json|rest|response)\b", text, re.I))


def _extras(ctx: Ctx, model: dict, scenarios: list[dict], cases: list[dict], sources: dict, asked: list[str],
            stats: dict) -> None:
    """Role coverage and API coverage, only for what the first pass did not cover."""
    roles = ctx.s.mandatory_roles()
    covered = {s.get("app_role", "") for s in scenarios if s.get("type") != "api"}
    missing = [r for r in roles if r not in covered]
    api = _needs_api(ctx, model) and not any(s.get("type") == "api" for s in scenarios)
    if not (missing or api) or not scenarios:
        return
    sources, decisions = _sources(ctx)
    parts = [header("designer-extras", VERSION), EXTRAS_RULES, "\n", JSON_ONLY, "\nSHAPE: ", SHAPE,
             "\n\n## MISSING ROLES\n" + (", ".join(missing) or "none"), f"\n\n## API_CASE\n{'yes' if api else 'no'}",
             "\n\n## SOURCES\n" + "\n".join(f"- {k}: {v}" for k, v in sources.items()),
             "\n\n## REQUIREMENT MODEL\n" + dumps(_compact_req(model, [r["id"] for r in model["requirements"]])),
             "\n\n## ALREADY DESIGNED (do not repeat)\n" + dumps(_existing(scenarios))]
    if _observed(ctx):
        parts.append("\n\n## OBSERVED SCREENS (evidence OBS:<name>)\n" + dumps(_observed(ctx)))
    if decisions:
        parts.append("\n\n## HUMAN DECISIONS (final)\n" + "\n".join(f"- {d['topic'][:200]} -> {d['answer'][:300]}" for d in decisions))
    out: DesignerOut = ctx.gw.json("".join(parts), DesignerOut, agent="designer", stage="design", cycle_id=ctx.cid,
                                   prompt_version=VERSION + "-extras", purpose="designer_extras")
    _add_out(ctx, out, scenarios, cases, sources, asked, stats)
    stats["extras"] = {"missing_roles": missing, "api": api}


def run(ctx: Ctx) -> dict:
    model = store.get_output(ctx.cid, ctx.rev, "understand")
    if not model:
        raise ValueError("understand output missing")
    scenarios, cases, todo = _reuse(ctx, model)
    if ctx.revise:  # regenerate everything, using the new decisions
        scenarios, cases, todo = [], [], [r["id"] for r in model["requirements"]]
    reused = len(cases)
    sources, _ = _sources(ctx)
    asked: list[str] = []
    stats = {"dup_scenarios": 0, "dup_cases": 0}
    for req_ids, uc_ids in _batches(model, todo):
        out: DesignerOut = ctx.gw.json(build_prompt(ctx, req_ids, uc_ids, scenarios), DesignerOut, agent="designer",
                                       stage="design", cycle_id=ctx.cid, prompt_version=VERSION)
        _add_out(ctx, out, scenarios, cases, sources, asked, stats)
    _extras(ctx, model, scenarios, cases, sources, asked, stats)
    obs = store.get_output(ctx.cid, ctx.rev, "discover") or {}
    return {"scenarios": scenarios, "cases": cases, "asked": asked, "reused_cases": reused,
            "merged_duplicates": stats["dup_scenarios"] + stats["dup_cases"], "extras": stats.get("extras", {}),
            "observed_screens": [s["name"] for s in obs.get("screens", [])]}

def _clean_evidence(ev: list[str], sources: dict) -> list[str]:
    good = [e for e in ev if e in sources]
    return good or ["ASSUMED"]


def fix_prompt(ctx: Ctx, failed: list[dict]) -> str:
    sources, decisions = _sources(ctx)
    return (header("designer-fix", VERSION) + "You are the Test Designer. Fix ONLY the cases below using the listed "
            "issues and HUMAN DECISIONS. Keep each case key unchanged. Keep the same JSON case shape. Replace bare placeholders in test data with an observed value or 'FIND: <exact way to find one in the app>'. "
            + JSON_ONLY + '\nSHAPE: {"cases":[<case objects with the same fields as before, key = the TC id>]}\n'
            + "\n## SOURCES\n" + "\n".join(f"- {k}" for k in sources)
            + "\n\n## HUMAN DECISIONS\n" + "\n".join(f"- {d['topic'][:160]} -> {d['answer'][:240]}" for d in decisions)
            + "\n\n## CASES TO FIX\n" + dumps(failed))


def fix(ctx: Ctx, failed: list[dict]) -> list[dict]:
    """failed items: {"case": <case dict>, "issues": [...]}. Returns corrected case dicts (same IDs)."""
    payload = [{**{k: v for k, v in f["case"].items() if k not in ("id",)}, "key": f["case"]["id"],
                "issues": f["issues"]} for f in failed]
    out: FixOut = ctx.gw.json(fix_prompt(ctx, payload), FixOut, agent="designer", stage="validate",
                              cycle_id=ctx.cid, prompt_version=VERSION + "-fix", purpose="designer_fix")
    sources, _ = _sources(ctx)
    by_id = {f["case"]["id"]: f["case"] for f in failed}
    fixed = []
    ids = [f["case"]["id"] for f in failed]
    returned = list(out.cases)
    for pos, c in enumerate(returned):
        old = by_id.get(c.key)
        if old is None and len(returned) == len(ids):  # the model changed the key: match by position
            old = by_id[ids[pos]]
        if old is None:
            continue
        d = c.model_dump()
        d.update({"id": old["id"], "scenario": old["scenario"], "requirement": old["requirement"] or c.requirement,
                  "evidence": _clean_evidence(c.evidence, sources)})
        d.pop("key", None)
        fixed.append(d)
    return fixed