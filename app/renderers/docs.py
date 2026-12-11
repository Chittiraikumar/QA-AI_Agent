"""Doc Renderer. Code turns validated JSON into Markdown. The LLM never formats documents.

Layout (same idea as the test-dashboard output folder):
  output/<TICKET>/<TICKET>.md                      Jira download (ticket, parent context, linked stories)
  output/<TICKET>/<TICKET>-test-scenarios.md ...   current revision
  output/<TICKET>/attachments/<KEY>/...            downloaded attachments
  output/<TICKET>/_revisions/rev-N/...             earlier revisions (made when a cycle is reopened)
"""
import json
import os
import shutil
from datetime import datetime, timezone

import yaml
from jinja2 import DictLoader, Environment

from app import store

TEMPLATE_VERSION = "t2"
MARKER = ".agent-run.json"
GAPS_FILE = "data_gaps_and_clarifications.md"


def names(t: str) -> dict[str, str]:
    return {"jira": f"{t}.md", "01": f"{t}-requirement-model.md", "02": f"{t}-ticket-digest.md", "03": "app-knowledge.md",
            "04": f"{t}-test-scenarios.md", "05": f"{t}-test-cases.md", "06": f"{t}-validation-report.md",
            "07": f"{t}-review-report.md", "08": f"{t}-rtm.md"}


def stage_files(t: str) -> dict[str, list[str]]:
    n = names(t)
    return {"fetch": [n["jira"], n["02"]], "understand": [n["01"]], "discover": [n["03"]],
            "design": [n["04"], n["05"]], "validate": [n["06"], n["08"]], "review": [n["07"]], "publish": [n["08"]]}


_T = {
"jira": """<!-- MAIN TICKET -->

# {{ b.ticket.key }} — {{ b.ticket.summary }}

## Details
- **Type:** {{ b.ticket.type }}
- **Status:** {{ b.ticket.status }}
- **Priority:** {{ b.ticket.priority }}
- **Updated:** {{ b.ticket.updated[:10] }}
- **URL:** {{ b.ticket.url }}

## Description
{{ b.ticket.description or '_No description._' }}
{% if b.ticket.acceptance_criteria %}

## Acceptance criteria
{{ b.ticket.acceptance_criteria }}
{% endif %}
{% if b.ticket.comments %}

## Comments
{% for c in b.ticket.comments %}### {{ c.author }} — {{ c.created[:10] }}
{{ c.body }}

{% endfor %}{% endif %}
{% if b.ticket.attachments %}
## Attachments
{% for a in b.ticket.attachments %}- [{{ a.filename }}]({{ a.rel or a.filename }}) ({{ a.text_status }})
{% endfor %}{% endif %}
{% if b.parent %}

---

<!-- PARENT TICKET (context only) -->

# {{ b.parent.key }} — {{ b.parent.summary }}
- **Type:** {{ b.parent.type }}, **Status:** {{ b.parent.status }}

{{ b.parent.description }}
{% endif %}
{% if b.stories %}

---

# Linked Stories
{% for st in b.stories %}

<!-- STORY: {{ st.key }} -->

## {{ st.key }} — {{ st.summary }}
- **Link:** {{ st.link_type }}, **Status:** {{ st.status }}, **Updated:** {{ (st.updated or '')[:10] }}

### Description
{{ st.description or '_No description._' }}
{% if st.acceptance_criteria %}

### Acceptance criteria
{{ st.acceptance_criteria }}
{% endif %}{% if st.comments %}

### Comments
{% for c in st.comments %}#### {{ c.author }} — {{ c.created[:10] }}
{{ c.body }}

{% endfor %}{% endif %}{% if st.attachments %}### Attachments
{% for a in st.attachments %}- [{{ a.filename }}]({{ a.rel or a.filename }}) ({{ a.text_status }})
{% endfor %}{% endif %}{% endfor %}{% endif %}
{% if b.other_links %}

---

# Other linked issues (titles only)
{% for l in b.other_links %}- {{ l.key }} [{{ l.type }}] ({{ l.link_type }}) {{ l.summary }}
{% endfor %}{% endif %}
""",

"01": """# Requirement model: {{ ticket }}

## Summary
{{ m.summary }}

## Requirements
| ID | Statement | Clarity | Source | Notes |
|---|---|---|---|---|
{% for r in m.requirements %}| {{ r.id }} | {{ r.statement|cell }} | {{ r.clarity }} | {{ r.sources|join(', ') }} | {{ r.notes|cell }} |
{% endfor %}

## Use cases
{% for u in m.use_cases %}### {{ u.id }} {{ u.name }}  (covers: {{ u.covers|join(', ') }})
- Actor: {{ u.actor }}
- Business role: {{ u.business_role }}
- Business value / point: {{ u.business_value }}
- Preconditions: {{ u.preconditions|join('; ') }}
- Main flow:
{% for s in u.main_flow %}  {{ loop.index }}. {{ s }}
{% endfor %}- Alternate flows:
{% for s in u.alternate_flows %}  - {{ s }}
{% endfor %}- Exception flows:
{% for s in u.exception_flows %}  - {{ s }}
{% endfor %}- Postconditions: {{ u.postconditions|join('; ') }}

{% endfor %}## Assumptions
| ID | Assumption |
|---|---|
{% for a in m.assumptions %}| {{ a.id }} | {{ a.text|cell }} |
{% endfor %}
## Open questions
{% for q in questions %}- {{ q.key }} [{{ q.status }}] {{ q.text }}
{% endfor %}""",

"02": """# Ticket digest: {{ ticket }}

- Ticket: {{ b.ticket.key }} [{{ b.ticket.type }}, {{ b.ticket.status }}] {{ b.ticket.summary }}
- Updated: {{ b.ticket.updated }} (cache: {{ f.cache }})
- Acceptance criteria: {{ 'found' if b.ticket.acceptance_criteria else 'none found on the ticket' }}
- Comments: {{ b.ticket.comments|length }}, attachments: {{ b.ticket.attachments|length }}

## Linked stories (primary requirement sources)
| Key | Link | Status | Acceptance criteria | Comments | Attachments |
|---|---|---|---|---|---|
{% for s in b.stories %}| {{ s.key }} {{ s.summary|cell }} | {{ s.link_type }} | {{ s.status }} | {{ 'yes' if s.acceptance_criteria else 'no' }} | {{ s.comments|length }} | {{ s.attachments|length }} |
{% endfor %}
## Parent (context only)
{% if b.parent %}{{ b.parent.key }} [{{ b.parent.type }}] {{ b.parent.summary }}{% else %}none{% endif %}

## Other linked issues
{% for l in b.other_links %}- {{ l.key }} [{{ l.type }}] {{ l.summary }}
{% endfor %}
## Requirement documents used
| Source | Title | File | Version | Why |
|---|---|---|---|---|
{% for d in f.docs %}| {{ d.src }} | {{ d.title|cell }} | {{ d.path }} | {{ d.version }} | {{ d.origin }} |
{% endfor %}
## Requirement folder freshness
{% if f.freshness %}Files: {{ f.freshness.file_count }}, age: {{ f.freshness.age_hours }} h (limit {{ f.freshness.max_age_hours }} h), stale: {{ f.freshness.stale }}{% endif %}

## Gaps
{% for g in f.gaps %}- [{{ g.type }}] {{ g.text }}
{% endfor %}
Values masked: {{ f.masked_count }}
""",

"03": """# App knowledge: {{ d.base_url }}

Credentials are never stored here. The login flow uses the secret names APP_USERNAME and APP_PASSWORD.

## Reusable flows
{% for f in d.flows %}### FLOW-{{ f.name }}
- Status: {{ f.status }}
{% endfor %}
## Screens observed in this run
{% for s in d.screens %}### {{ s.name }}  (target: {{ s.target }})
{% if s.path %}How to get there (from the landing page):
{% for p in s.path %}{{ loop.index }}. {{ p }}
{% endfor %}{% endif %}{% if s.url %}Address: {{ s.url }}
{% endif %}Elements seen:
{% for e in s.elements %}- {{ e }}
{% endfor %}{% if s.sample_values %}Example values seen: {{ s.sample_values|join("; ") }}
{% endif %}{% if s.notes %}Notes: {{ s.notes }}
{% endif %}
{% endfor %}{% if d.status %}Result: {{ d.status }} ({{ d.screens|length }} of {{ d.targets|length }} screens reached)
{% endif %}
## Problems during exploration
{% for e in d.errors %}- {{ e }}
{% endfor %}""",

"04": """# Test scenarios: {{ ticket }}

## Document information
| Field | Value |
|---|---|
| Ticket | {{ ticket }}{% if info.summary %} - {{ info.summary|cell }}{% endif %} |
| Type / priority / status | {{ info.issue_type }} / {{ info.priority }} / {{ info.status }} |
| Parent | {{ info.parent or '-' }} |
| Linked stories | {{ info.stories|join(', ') or '-' }} |
| Requirement documents | {{ info.docs|join('; ') or '-' }} |
| Application explored | {{ 'yes: ' ~ info.screens|join(', ') if info.screens else 'no (steps are written from documents only)' }} |
| Generated | {{ info.generated }} |

## Requirement summary
{{ m.summary if m else '' }}

## Business rules
| BR | Rule | Source | Where | Tested in |
|---|---|---|---|---|
{% for r in br_rows %}| {{ r.id }} | {{ r.rule|cell }} | {{ r.source|cell }} | {{ r.where|cell }} | {{ r.tested_in or 'NOT COVERED' }} |
{% endfor %}
## Assumptions
{% for a in assumptions %}- {{ a }}
{% else %}- None
{% endfor %}
## Coverage checklist
| Perspective | Scenarios |
|---|---|
{% for row in coverage_rows %}| {{ row.name }} | {{ row.value }} |
{% endfor %}
## Scenario summary
| ID | Title | Use case | Business role | App role | Requirement | Type | Priority | Status | Evidence |
|---|---|---|---|---|---|---|---|---|---|
{% for s in d.scenarios %}| {{ s.id }} | {{ s.title|cell }} | {{ s.use_case }} | {{ s.business_role|cell }} | {{ s.app_role }} | {{ s.requirement }} | {{ s.type }} | {{ s.priority }} | {{ s.status }} | {{ s.evidence|join(', ') }} |
{% endfor %}
## Detailed scenarios
{% for s in d.scenarios %}### {{ s.id }} {{ s.title }}
- Objective: {{ s.objective }}
- Preconditions: {{ s.preconditions|join('; ') }}
- Test cases: {{ cases_by_scenario.get(s.id, [])|join(', ') }}
{% if s.notes %}- Notes: {{ s.notes }}
{% endif %}
{% endfor %}""",
"05": """# Test cases: {{ ticket }}

{% for c in d.cases %}## {{ c.id }} {{ c.title }}
| Field | Value |
|---|---|
| Scenario | {{ c.scenario }} |
| Requirement / Use case | {{ c.requirement }} / {{ c.use_case }} |
| Business role | {{ c.business_role|cell }} |
| App role | {{ c.app_role }} |
| Type | {{ c.type }} |
| Priority | {{ c.priority }} |
| Status | {{ c.status }} |
| Evidence | {{ c.evidence|join('; ') }} |
| Verification path | {{ c.verification_path|cell }} |
| Automation candidate | {{ 'yes' if c.automation_candidate else 'no' }} |
| Reusable flows | {{ c.reusable_flows|join(', ') }} |

**Preconditions**
{% for p in c.preconditions %}- {{ p }}
{% endfor %}
**Test data**
| Name | Value | Note |
|---|---|---|
{% for t in c.test_data %}| {{ t.name|cell }} | {{ t.value|cell }} | {{ t.note|cell }} |
{% endfor %}
**Steps**
| # | Action | Expected result |
|---|---|---|
{% for s in c.steps %}| {{ loop.index }} | {{ s.action|cell }} | {{ s.expected|cell }} |
{% endfor %}
**Final expected result**
- {{ c.final_expected }}
{% if c.assumptions %}
**Assumptions**
{% for a in c.assumptions %}- {{ a }}
{% endfor %}{% endif %}
**Actual result (filled at execution time)**
-

{% endfor %}""",

"06": """# Validation report: {{ ticket }}

## Summary
| Total | Passed | Failed | Blocked | Quality judge |
|---|---|---|---|---|
| {{ v.summary.total }} | {{ v.summary.passed }} | {{ v.summary.failed }} | {{ v.summary.blocked }} | {{ 'on' if v.judge_enabled else 'off' }} |

Rounds: {% for r in v.rounds %}round {{ r.round }}: {{ r.failed }}/{{ r.checked }} failed; {% endfor %}

## Per case
| Case | Result | Issues | Fix instruction | Verification path |
|---|---|---|---|---|
{% for p in v.per_case %}| {{ p.case }} | {{ p.result }} | {% for i in p.issues %}{{ i.rule }}: {{ i.message|cell }}; {% endfor %} | {{ p.fix|cell }} | {{ p.verification_path|cell }} |
{% endfor %}
## Coverage
| Requirement | Positive | Negative | Boundary | Cases |
|---|---|---|---|---|
{% for rid, c in v.coverage.requirements.items() %}| {{ rid }} | {{ 'yes' if c.positive else 'NO' }} | {{ 'yes' if c.negative else '-' }} | {{ 'yes' if c.boundary else '-' }} | {{ c.cases|join(', ') }} |
{% endfor %}
## Coverage gaps
{% for g in v.gaps %}- {{ g.rule }}: {{ g.message }}
{% endfor %}""",

"07": """# Review report: {{ ticket }}

The Reviewer assumes the implementation will be wrong and looks for how.

## Verdict
**{{ r.verdict }}**. {{ r.verdict_reason }}

## Challenges to the requirement
{% for c in r.challenges %}- {{ c.challenge }} ({{ c.why }})
{% endfor %}
## Failure ideas not covered by current cases
| Idea | Category | Proposed case | Severity |
|---|---|---|---|
{% for i in r.failure_ideas %}| {{ i.idea|cell }} | {{ i.category }} | {{ i.proposed_case|cell }} | {{ i.severity }} |
{% endfor %}
## Impact map
| Area | Why impacted | Cases at risk | Owner | Confidence |
|---|---|---|---|---|
{% for i in r.impact_map %}| {{ i.area|cell }} | {{ i.why|cell }} | {{ i.cases_at_risk|join(', ') }} | {{ i.owner|cell }} | {{ i.confidence }} |
{% endfor %}
## Regression suggestions
{% for x in r.regression %}- {{ x }}
{% endfor %}""",

"08": """# Traceability matrix (RTM): {{ ticket }}

| REQ | Use case | Scenario | Test cases | Status | Sources |
|---|---|---|---|---|---|
{% for row in rows %}| {{ row.req }} | {{ row.uc }} | {{ row.sc }} | {{ row.tc }} | {{ row.status }} | {{ row.sources }} |
{% endfor %}
## Orphans
- Requirements without cases: {{ orphans.req_no_case|join(', ') or 'none' }}
- Cases without requirement: {{ orphans.case_no_req|join(', ') or 'none' }}
- Cases with only ASSUMED evidence: {{ orphans.assumed_only|join(', ') or 'none' }}
""",

"09": """# {{ q.key }}

## Question
{{ q.text }}

## Why it is needed
{{ q.why }}

## Options
{% for o in q.options %}{{ loop.index }}. {{ o }}
{% endfor %}
## Proposed default
{{ q.default }}

## Answer
- Status: {{ q.status }}
- Answer: {{ q.answer }}
- Answered by: {{ q.answered_by }}
- Answered at: {{ q.answered_at }}
""",

"10": """# Data gaps and clarifications: {{ ticket }}

## Questions
| Key | Stage | Ask | Status | Question | Answer |
|---|---|---|---|---|---|
{% for q in questions %}| {{ q.key }} | {{ q.stage }} | {{ q.role }} | {{ q.status }} | {{ q.text|cell }} | {{ q.answer|cell }} |
{% endfor %}
## Gaps found while reading the sources
{% for g in gaps %}- [{{ g.type }}] {{ g.text }}
{% endfor %}""",
}


def _env() -> Environment:
    env = Environment(loader=DictLoader(_T), trim_blocks=True, lstrip_blocks=True, autoescape=False)
    env.filters["cell"] = lambda s: str(s or "").replace("|", "\\|").replace("\n", " ")
    return env


_ENV = _env()


def front_matter(**kw) -> str:
    kw["template_version"] = TEMPLATE_VERSION
    kw["generated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return "---\n" + yaml.safe_dump(kw, sort_keys=False, allow_unicode=True) + "---\n"


def scenario_context(cycle: dict, outs: dict, bundle: dict | None) -> dict:
    """Everything the scenarios file needs besides the designer JSON. Built by code, never by the LLM."""
    from app.config import get_settings
    m = outs.get("understand") or {"requirements": [], "use_cases": [], "assumptions": []}
    d = outs.get("design") or {"scenarios": [], "cases": []}
    tk = (bundle or {}).get("ticket", {})
    fetch = outs.get("fetch") or {}
    disc = outs.get("discover") or {}
    ucs = {u["id"]: u for u in m.get("use_cases", [])}
    br_rows = []
    for r in m.get("requirements", []):
        scs = sorted({s["id"] for s in d["scenarios"] if s.get("requirement") == r["id"]}
                     | {c["scenario"] for c in d["cases"] if c.get("requirement") == r["id"]})
        covering = [u for u in ucs.values() if r["id"] in u.get("covers", [])]
        br_rows.append({"id": r["id"], "rule": r["statement"], "source": ", ".join(r.get("sources", [])),
                        "where": "; ".join(f"{u['id']} {u['name']}" for u in covering), "tested_in": ", ".join(scs)})
    assumptions = [a["text"] for a in m.get("assumptions", [])]
    assumptions += sorted({f"{c['id']}: {a}" for c in d["cases"] for a in c.get("assumptions", [])})[:30]
    perspectives = [("Positive (main flow)", "positive"), ("Negative", "negative"), ("Boundary", "boundary"),
                    ("Permissions / security", "security"), ("API", "api"), ("Regression", "regression")]
    rows = []
    for name, typ in perspectives:
        ids = [s["id"] for s in d["scenarios"] if s.get("type") == typ]
        rows.append({"name": name, "value": ", ".join(ids) if ids else "Not covered (no scenario of this type)"})
    for role in get_settings().mandatory_roles():
        ids = [s["id"] for s in d["scenarios"] if s.get("app_role") == role]
        rows.append({"name": f"Role {role}", "value": ", ".join(ids) if ids else "Not covered"})
    info = {"summary": tk.get("summary", ""), "issue_type": tk.get("issue_type") or tk.get("issuetype", "-"),
            "priority": tk.get("priority", "-"), "status": tk.get("status", "-"),
            "parent": (bundle or {}).get("parent", {}).get("key", "") if bundle else "",
            "stories": [s["key"] for s in (bundle or {}).get("stories", [])],
            "docs": [x["title"] for x in fetch.get("docs", [])],
            "screens": [s["name"] for s in disc.get("screens", [])],
            "generated": datetime.now(timezone.utc).strftime("%Y-%m-%d")}
    by_sc: dict[str, list[str]] = {}
    for c in d["cases"]:
        by_sc.setdefault(c["scenario"], []).append(c["id"])
    return {"m": m, "info": info, "br_rows": br_rows, "assumptions": assumptions, "coverage_rows": rows,
            "cases_by_scenario": by_sc}

def build_trace(model: dict, design: dict) -> tuple[list[dict], dict]:
    rows = []
    cases = design.get("cases", [])
    for r in model.get("requirements", []):
        cs = [c for c in cases if c["requirement"] == r["id"]]
        scs = sorted({c["scenario"] for c in cs})
        ucs = sorted({c["use_case"] for c in cs if c["use_case"]}
                     | {u["id"] for u in model.get("use_cases", []) if r["id"] in u["covers"]})
        status = "BLOCKED" if cs and all(c["status"] == "BLOCKED" for c in cs) else (
            "ASSUMED" if any(c["status"] == "ASSUMED" for c in cs) or not cs else "CONFIRMED")
        rows.append({"req": r["id"], "uc": ", ".join(ucs), "sc": ", ".join(scs), "tc": ", ".join(c["id"] for c in cs),
                     "status": status, "sources": ", ".join(r["sources"])})
    req_ids = {r["id"] for r in model.get("requirements", [])}
    orphans = {"req_no_case": [row["req"] for row in rows if not row["tc"]],
               "case_no_req": [c["id"] for c in cases if c["requirement"] not in req_ids],
               "assumed_only": [c["id"] for c in cases if c["evidence"] == ["ASSUMED"]]}
    return rows, orphans


# ---- locations -----------------------------------------------------------------------------------------------------
def base_dir(output_root: str, ticket: str) -> str:
    return os.path.join(output_root, ticket)


def out_dir(output_root: str, ticket: str, revision: int | None = None, current: int | None = None) -> str:
    """Directory holding a revision's files: the ticket folder for the current one, _revisions/rev-N for older ones."""
    base = base_dir(output_root, ticket)
    if revision is None or current is None or revision == current:
        return base
    return os.path.join(base, "_revisions", f"rev-{revision}")


def _ensure_marker(output_root: str, ticket: str, cycle_id: str) -> None:
    p = os.path.join(base_dir(output_root, ticket), MARKER)
    if not os.path.exists(p):
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"ticket": ticket, "created_by": "test-design-agents", "cycle": cycle_id}, f)


def _write(root: str, name: str, fm: str, body: str) -> str:
    path = os.path.join(root, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(fm + body)
    return path


def snapshot_revision(output_root: str, ticket: str, revision: int) -> None:
    """Copy the current files into _revisions/rev-N before a reopen overwrites them."""
    base = base_dir(output_root, ticket)
    if not os.path.isdir(base):
        return
    dest = os.path.join(base, "_revisions", f"rev-{revision}")
    if os.path.isdir(dest):
        shutil.rmtree(dest)
    skip = {"attachments", "_revisions", MARKER}
    for n in os.listdir(base):
        if n in skip:
            continue
        src = os.path.join(base, n)
        os.makedirs(dest, exist_ok=True)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(dest, n))
        else:
            shutil.copy2(src, os.path.join(dest, n))


def clear_stage_files(output_root: str, ticket: str, stages: list[str]) -> None:
    base = base_dir(output_root, ticket)
    sf = stage_files(ticket)
    for st in stages:
        for n in sf.get(st, []):
            if st == "fetch":
                continue
            p = os.path.join(base, n)
            if os.path.isfile(p):
                os.remove(p)
    shutil.rmtree(os.path.join(base, "clarifications"), ignore_errors=True)


# ---- rendering ---------------------------------------------------------------------------------------------------------
def write_ticket_md(output_root: str, bundle: dict, cycle_id: str = "") -> str:
    t = bundle["ticket"]["key"]
    _ensure_marker(output_root, t, cycle_id)
    return _write(base_dir(output_root, t), names(t)["jira"], "", _ENV.get_template("jira").render(b=bundle))


def render_gaps(cycle: dict, output_root: str) -> None:
    t, cid, rev = cycle["ticket_id"], cycle["id"], cycle["revision"]
    outs = store.list_outputs(cid, rev)
    qs = store.list_questions(cycle_id=cid, revision=rev)
    gaps = outs.get("fetch", {}).get("gaps", [])
    _ensure_marker(output_root, t, cid)
    body = _ENV.get_template("10").render(ticket=t, questions=qs, gaps=gaps)
    _write(base_dir(output_root, t), GAPS_FILE, front_matter(ticket=t, cycle=cid, revision=rev), body)


def render_stage(cycle: dict, stage: str, output_root: str, svc=None) -> list[str]:
    """Write the Markdown files for one stage into output/<TICKET>/. Returns file names written."""
    t, rev, cid = cycle["ticket_id"], cycle["revision"], cycle["id"]
    root = base_dir(output_root, t)
    _ensure_marker(output_root, t, cid)
    outs = store.list_outputs(cid, rev)
    base = {"ticket": t, "cycle": cid, "revision": rev}
    n = names(t)
    written: list[str] = []

    def put(num: str, st: str, agent: str, pv: str, **ctx):
        body = _ENV.get_template(num).render(ticket=t, **ctx)
        _write(root, n[num], front_matter(**base, stage=st, agent=agent, prompt_version=pv), body)
        written.append(n[num])

    if stage == "understand" and "understand" in outs:
        put("01", "understand", "planner", "planner-v1", m=outs["understand"], questions=store.list_questions(cycle_id=cid, revision=rev))
    if stage == "fetch" and "fetch" in outs and svc:
        bundle = svc.jira.cached_bundle(t)
        if bundle:
            write_ticket_md(output_root, bundle, cid)
            written.append(n["jira"])
            put("02", "fetch", "jira_analyst", "code", b=bundle, f=outs["fetch"])
    if stage == "discover" and "discover" in outs and not outs["discover"].get("skipped"):
        put("03", "discover", "app_explorer", "explorer-v1", d=outs["discover"])
    if stage in ("design", "validate") and "design" in outs:
        d = outs["design"]
        bundle = svc.jira.cached_bundle(t) if svc else None
        put("04", "design", "test_designer", "designer-v2", d=d, **scenario_context(cycle, outs, bundle))
        put("05", "design", "test_designer", "designer-v2", d=d)
    if stage == "validate" and "validate" in outs:
        put("06", "validate", "validator", "validator-v1", v=outs["validate"])
    if stage == "review" and "review" in outs:
        put("07", "review", "reviewer", "reviewer-v1", r=outs["review"])
    if stage in ("validate", "review", "publish") and "understand" in outs and "design" in outs:
        rows, orphans = build_trace(outs["understand"], outs["design"])
        put("08", stage, "code", "code", rows=rows, orphans=orphans)
    if stage == "publish":
        for q in store.list_questions(cycle_id=cid, revision=rev):
            render_question_file(cycle, q, output_root)
            written.append(f"clarifications/{q['key']}.md")
    render_gaps(cycle, output_root)
    return written


def render_question_file(cycle: dict, q: dict, output_root: str) -> None:
    root = base_dir(output_root, cycle["ticket_id"])
    _ensure_marker(output_root, cycle["ticket_id"], cycle["id"])
    body = _ENV.get_template("09").render(q=q)
    _write(root, f"clarifications/{q['key']}.md",
           front_matter(ticket=cycle["ticket_id"], cycle=cycle["id"], revision=cycle["revision"], id=q["key"],
                        stage=q["stage"], raised_by=q["raised_by"], suggested_answerer=q["role"], status=q["status"],
                        blocks=q["blocks"]), body)
    render_gaps(cycle, output_root)
