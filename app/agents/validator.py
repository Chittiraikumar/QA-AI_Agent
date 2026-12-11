"""Test Validator: 4 layers (see templates/10-validation-rules.md).
Layers 1, 2 and the checkable parts of 4 run as code. Layer 3 (quality) is an optional batched LLM judge."""
import re

from app import store
from app.agents import designer
from app.agents.common import Ctx, JSON_ONLY, dumps, header
from app.masking import default_masker
from app.schemas.llm import JudgeOut
from app.store import fp

VERSION = "validator-v1"
JUDGE_BATCH = 10
_VAGUE = re.compile(r"\b(works?\s+(properly|correctly|as expected)|as expected|successfully|correctly|properly)\b", re.I)
_TC = re.compile(r"^TC-\d{3,}$")

JUDGE_RULES = """You are the Quality Judge for test cases. Check each case against these rules and report only real problems.
QL-01 one objective (atomic). QL-02 expected result observable and measurable. QL-03 test data explicit, nothing left to guess.
QL-04 preconditions complete and reproducible. QL-05 steps can be followed in order without extra knowledge.
QL-06 case does not depend on another case's result. QL-07 case really tests the cited requirement.
VF-02 if the feature is not built, the verification path still works (contract, mock, document, observed screen, named approver).
severity High only when the case cannot be executed or verified as written. Give a short fix instruction for each case with issues."""


_PLACEHOLDER = re.compile(r"<[^<>]{1,80}>")
_CRED_NAME = re.compile(r"user|password|credential|login", re.I)


def code_checks(case: dict, ctx_data: dict) -> list[dict]:
    """Layers 1, 2 and VF-01. ctx_data: scenario_ids, req_ids, uc_ids, sources, flows, seen_fps, seen_ids"""
    issues: list[dict] = []

    def bad(rule: str, msg: str):
        issues.append({"rule": rule, "message": msg, "severity": "High"})

    if case["status"] == "BLOCKED":
        return issues
    for f in ("scenario", "requirement", "title"):
        if not case.get(f):
            bad("ST-01", f"missing {f}")
    if not case.get("evidence"):
        bad("ST-01", "missing evidence")
    if not case.get("verification_path", "").strip():
        bad("VF-01", "no verification path named")
    if not _TC.match(case["id"]):
        bad("ST-02", "ID does not match TC-###")
    if case["id"] in ctx_data["seen_ids"]:
        bad("ST-02", "duplicate ID")
    if not case["steps"]:
        bad("ST-03", "no steps")
    for i, st in enumerate(case["steps"], 1):
        if not st["action"].strip():
            bad("ST-04", f"step {i} has no action")
    if not case["final_expected"].strip():
        bad("ST-04", "final expected result is empty")
    if case["scenario"] not in ctx_data["scenario_ids"]:
        bad("ST-06", f"scenario {case['scenario']} does not exist")
    if case["requirement"] and case["requirement"] not in ctx_data["req_ids"]:
        bad("ST-06", f"requirement {case['requirement']} does not exist")
    if case.get("use_case") and case["use_case"] not in ctx_data["uc_ids"]:
        bad("ST-06", f"use case {case['use_case']} does not exist")
    for e in case.get("evidence", []):
        if e not in ctx_data["sources"]:
            bad("ST-07", f"unknown evidence {e}")
    if case["status"] == "ASSUMED" and not case.get("assumptions"):
        bad("ST-08", "ASSUMED case lists no assumption")
    for td in case.get("test_data", []):
        v = str(td.get("value", "")).strip()
        if _PLACEHOLDER.fullmatch(v) and not _CRED_NAME.search(str(td.get("name", ""))):
            bad("QL-03", f"test data '{td.get('name')}' is only the placeholder {v}. Use an observed value, or write "
                         "'FIND: <exact way to find one in the application>'")
    texts = [s.get("expected", "") for s in case["steps"]] + [case["final_expected"]]
    for t in texts:
        if t and _VAGUE.search(t) and len(t.split()) <= 6:
            bad("HY-01", f"vague expected result: '{t}'")
            break
    _, n = default_masker().mask_obj(case)
    if n:
        bad("HY-02", "credential-like text found in the case")
    sig = fp(dumps([s["action"] for s in case["steps"]]) + dumps(case["test_data"]))
    if sig in ctx_data["seen_fps"] and ctx_data["seen_fps"][sig] != case["id"]:
        bad("HY-03", f"duplicate of {ctx_data['seen_fps'][sig]}")
    for fl in case.get("reusable_flows", []):
        fm = ctx_data["flows"].get(fl)
        if fm is None or fm == "STALE":
            bad("HY-04", f"flow {fl} is unknown or STALE")
    return issues


def _ctx_data(ctx: Ctx, design: dict, model: dict) -> dict:
    sources, _ = designer._sources(ctx)
    flows = {f["name"]: f["status"] for f in designer._flows(ctx)}
    fps: dict[str, str] = {}
    for c in design["cases"]:
        fps.setdefault(fp(dumps([s["action"] for s in c["steps"]]) + dumps(c["test_data"])), c["id"])
    ids = [c["id"] for c in design["cases"]]
    return {"scenario_ids": {s["id"] for s in design["scenarios"]}, "req_ids": {r["id"] for r in model["requirements"]},
            "uc_ids": {u["id"] for u in model["use_cases"]}, "sources": sources, "flows": flows, "seen_fps": fps,
            "seen_ids": {i for i in ids if ids.count(i) > 1}}


def coverage(design: dict, model: dict) -> dict:
    cov = {}
    for r in model["requirements"]:
        cs = [c for c in design["cases"] if c["requirement"] == r["id"]]
        types = {c["type"] for c in cs}
        cov[r["id"]] = {"positive": "positive" in types, "negative": "negative" in types,
                        "boundary": "boundary" in types, "cases": [c["id"] for c in cs]}
    ucs = {}
    for u in model["use_cases"]:
        ucs[u["id"]] = [s["id"] for s in design["scenarios"] if s.get("use_case") == u["id"]]
    return {"requirements": cov, "use_cases": ucs}


def judge_prompt(cases: list[dict]) -> str:
    compact = [{"id": c["id"], "title": c["title"], "requirement": c["requirement"], "type": c["type"],
                "status": c["status"], "verification_path": c["verification_path"], "preconditions": c["preconditions"],
                "test_data": c["test_data"], "steps": c["steps"], "final_expected": c["final_expected"]} for c in cases]
    return (header("validator-judge", VERSION) + JUDGE_RULES + "\n" + JSON_ONLY
            + '\nSHAPE: {"results":[{"case":"TC-001","issues":[{"rule":"QL-02","message":"","severity":"High|Medium|Low"}],"fix":""}]}'
            + "\n\n## CASES\n" + dumps(compact))


def _judge(ctx: Ctx, cases: list[dict]) -> dict[str, dict]:
    res: dict[str, dict] = {}
    for i in range(0, len(cases), JUDGE_BATCH):
        batch = cases[i:i + JUDGE_BATCH]
        out: JudgeOut = ctx.gw.json(judge_prompt(batch), JudgeOut, agent="validator", stage="validate",
                                    cycle_id=ctx.cid, prompt_version=VERSION, purpose="quality_judge")
        for r in out.results:
            res[r.case] = {"issues": [x.model_dump() for x in r.issues], "fix": r.fix}
    return res


def run(ctx: Ctx) -> dict:
    model = store.get_output(ctx.cid, ctx.rev, "understand")
    design = store.get_output(ctx.cid, ctx.rev, "design")
    judge_on = store.get_setting_all()["quality_judge"]
    rounds, results = [], {}
    pending_ids = [c["id"] for c in design["cases"]]
    for rnd in range(1, ctx.s.max_validate_rounds + 1):
        cd = _ctx_data(ctx, design, model)
        by_id = {c["id"]: c for c in design["cases"]}
        failed: list[dict] = []
        to_judge = []
        for cid in pending_ids:
            c = by_id[cid]
            issues = code_checks(c, cd)
            results[cid] = {"issues": issues, "fix": ""}
            if issues:
                failed.append({"case": c, "issues": issues})
            elif c["status"] != "BLOCKED":
                to_judge.append(c)
        if judge_on and to_judge:
            for cid, r in _judge(ctx, to_judge).items():
                if cid in results:
                    results[cid] = {"issues": r["issues"], "fix": r["fix"]}
                    if any(i["severity"] == "High" for i in r["issues"]):
                        failed.append({"case": by_id[cid], "issues": r["issues"]})
        rounds.append({"round": rnd, "checked": len(pending_ids), "failed": len(failed)})
        store.emit(ctx.cid, "validation", stage="validate", agent="validator",
                   message=f"round {rnd}: {len(failed)} of {len(pending_ids)} failed")
        if not failed or rnd == ctx.s.max_validate_rounds:
            break
        fixed = {c["id"]: c for c in designer.fix(ctx, failed)}
        design["cases"] = [fixed.get(c["id"], c) for c in design["cases"]]
        pending_ids = list(fixed)
        if not pending_ids:
            rounds[-1]["note"] = "the designer returned no corrected cases"
            break
    store.save_output(ctx.cid, ctx.rev, "design", "designer", design, designer.VERSION)

    per_case = []
    for c in design["cases"]:
        r = results.get(c["id"], {"issues": [], "fix": ""})
        high = [i for i in r["issues"] if i["severity"] == "High"]
        outcome = "BLOCKED" if c["status"] == "BLOCKED" else ("FAIL" if high else "PASS")
        per_case.append({"case": c["id"], "result": outcome, "issues": r["issues"], "fix": r["fix"],
                         "verification_path": c.get("verification_path", "")})
    cov = coverage(design, model)
    gaps = []
    for rid, c in cov["requirements"].items():
        if not c["positive"]:
            gaps.append({"rule": "VF-03", "message": f"{rid} has no positive case"})
    for uid, scs in cov["use_cases"].items():
        if not scs:
            gaps.append({"rule": "VF-04", "message": f"{uid} has no scenario"})
    for role in ctx.s.mandatory_roles():
        if not any(s.get("app_role") == role for s in design["scenarios"]):
            gaps.append({"rule": "VF-05", "message": f"role {role} has no scenario"})
    asked = []
    for pc in per_case:
        if any(i["rule"] == "VF-01" for i in pc["issues"]):
            q = store.add_question(ctx.cycle, "validate", "validator", role="QA",
                                   text=f"How can {pc['case']} be verified before the feature exists (contract, mock, document, or an approver)?",
                                   why="Every case needs at least one way to verify it.",
                                   options=["API contract", "UI mock/design", "Documented rule", "Named approver"],
                                   default="Documented rule")
            if q:
                asked.append(q["key"])
    summary = {"total": len(per_case), "passed": sum(p["result"] == "PASS" for p in per_case),
               "failed": sum(p["result"] == "FAIL" for p in per_case),
               "blocked": sum(p["result"] == "BLOCKED" for p in per_case)}
    return {"summary": summary, "rounds": rounds, "per_case": per_case, "coverage": cov, "gaps": gaps,
            "judge_enabled": judge_on, "asked": asked}
