import os

from fastapi.testclient import TestClient

from app import store
from app.main import app
from app.orchestrator import runner
from tests.conftest import write_req

client = TestClient(app)


def _out(env, *p):
    return os.path.join(env.s.output_dir, "IC-1", *p)


def test_full_cycle_hold_answer_resume_reopen(env):
    c = runner.create_cycle("IC-1")
    c = store.get_cycle(c["id"])
    # holds at understand: planner raised a clarify question
    assert c["status"] == "WAITING_HUMAN" and c["stage"] == "understand"
    qs = store.list_questions(cycle_id=c["id"], status="OPEN")
    assert len(qs) == 1 and qs[0]["key"] == "Q-understand-001" and qs[0]["role"] == "BA"
    assert env.llm.calls == ["planner"]                                    # nothing downstream ran
    fetch = store.get_output(c["id"], 1, "fetch")
    assert fetch["stories"] == ["IC-2"] and [d["src"] for d in fetch["docs"]] == ["CONF:100"]
    assert set(fetch["missing_pages"]) == {"300", "101"}                   # linked pages that are not in the Requirement folder
    assert any(g["type"] == "blocked" for g in fetch["gaps"])
    # prompt: the story is the primary source, the epic is context only, other tickets of the epic are absent
    planner_prompt = env.llm.prompts[0]
    assert "LINKED STORY IC-2 (PRIMARY REQUIREMENT SOURCE)" in planner_prompt and "Only items of the chosen category" in planner_prompt
    assert "CONTEXT ONLY" in planner_prompt and "IC-9" not in planner_prompt and "Pens" in planner_prompt
    assert "hunter2secret" not in planner_prompt
    # files go to output/<TICKET>/ like the dashboard
    for name in ("IC-1.md", "IC-1-ticket-digest.md", "IC-1-requirement-model.md", "data_gaps_and_clarifications.md",
                 os.path.join("clarifications", "Q-understand-001.md"), os.path.join("attachments", "IC-2", "categories.csv"),
                 ".agent-run.json"):
        assert os.path.exists(_out(env, name)), name
    jira_md = open(_out(env, "IC-1.md"), encoding="utf-8").read()
    assert "# Linked Stories" in jira_md and "<!-- STORY: IC-2 -->" in jira_md and "<!-- PARENT TICKET (context only) -->" in jira_md

    # answer -> planner revises -> design -> validate (one case lacks a path, gets fixed) -> review -> publish
    runner.submit_answer(qs[0]["id"], "single")
    c = store.get_cycle(c["id"])
    assert c["status"] == "COMPLETED", c
    assert env.llm.calls[:2] == ["planner", "planner"]
    assert "designer-fix" in env.llm.calls and "validator-judge" in env.llm.calls and "reviewer" in env.llm.calls
    plan = store.get_output(c["id"], 1, "understand")
    assert [r["id"] for r in plan["requirements"]] == ["REQ-001", "REQ-002"]
    assert plan["requirements"][1]["sources"] == ["JIRA:IC-1"]            # bogus source dropped by code
    val = store.get_output(c["id"], 1, "validate")
    assert val["summary"] == {"total": 5, "passed": 5, "failed": 0, "blocked": 0} and len(val["rounds"]) == 2
    design = store.get_output(c["id"], 1, "design")
    assert design["cases"][0]["id"] == "TC-001" and design["cases"][0]["evidence"] == ["JIRA:IC-1"]
    assert not os.path.exists(_out(env, "app-knowledge.md"))                # discover skipped
    for name in ("IC-1-test-scenarios.md", "IC-1-test-cases.md", "IC-1-validation-report.md", "IC-1-review-report.md", "IC-1-rtm.md"):
        assert os.path.exists(_out(env, name)), name
    cases_md = open(_out(env, "IC-1-test-cases.md"), encoding="utf-8").read()
    assert cases_md.startswith("---\n") and "prompt_version: designer-v2" in cases_md and "| 1 | type pen then" in cases_md
    assert "TC-001" in open(_out(env, "IC-1-rtm.md"), encoding="utf-8").read()
    assert "Q-understand-001" in open(_out(env, "data_gaps_and_clarifications.md"), encoding="utf-8").read()
    assert env.delivered and env.delivered[0]["ticket"] == "IC-1" and "IC-1-test-cases.md" in env.delivered[0]["files"]
    assert store.decisions_for("IC-1")[0]["answer"] == "single"

    # a completed cycle can be reopened as revision 2. Revision 1 files move to _revisions/rev-1
    calls_before = len(env.llm.calls)
    r = runner.reopen(c["id"], "design", "Add a case for empty search")
    assert r["revision"] == 2 and store.get_cycle(c["id"])["status"] == "COMPLETED"
    assert os.path.exists(_out(env, "_revisions", "rev-1", "IC-1-test-cases.md"))
    assert os.path.exists(_out(env, "IC-1-test-cases.md")) and os.path.exists(_out(env, "IC-1-requirement-model.md"))
    assert store.get_output(c["id"], 2, "understand") == plan                # earlier stages reused, not re-run
    new_calls = env.llm.calls[calls_before:]
    assert "planner" not in new_calls and "designer" in new_calls
    assert any(d["source"] == "reopen" for d in store.decisions_for("IC-1"))


def test_stale_requirements_ask_a_human_and_continue_on_approval(env):
    for d, _, fs in os.walk(env.s.requirement_dir):
        for f in fs:
            p = os.path.join(d, f)
            t = os.path.getmtime(p) - 30 * 3600
            os.utime(p, (t, t))
    c = runner.create_cycle("IC-1")
    c = store.get_cycle(c["id"])
    assert c["status"] == "WAITING_HUMAN" and c["stage"] == "fetch" and env.llm.calls == []     # held before any LLM call
    q = store.list_questions(cycle_id=c["id"], status="OPEN")[0]
    assert q["kind"] == "approval" and "older than 24 hours" in q["text"]
    assert q["options"] == ["Proceed with the existing data", "Sync from Confluence first"]
    runner.submit_answer(q["id"], "Proceed with the existing data")
    c = store.get_cycle(c["id"])
    assert c["status"] == "WAITING_HUMAN" and c["stage"] == "understand"                        # went on to the planner's question
    assert env.llm.calls == ["planner"]


def test_stale_requirements_sync_first_option(env):
    for d, _, fs in os.walk(env.s.requirement_dir):
        for f in fs:
            p = os.path.join(d, f)
            t = os.path.getmtime(p) - 30 * 3600
            os.utime(p, (t, t))
    c = runner.create_cycle("IC-1")
    q = store.list_questions(cycle_id=c["id"], status="OPEN")[0]
    runner.submit_answer(q["id"], "Sync from Confluence first")
    assert os.path.isfile(os.path.join(env.s.requirement_dir, "Use Cases", "Use Cases", "Child A.md"))   # sync ran inside the cycle
    cyc = store.get_cycle(c["id"])
    assert cyc["stage"] == "understand" and cyc["status"] == "WAITING_HUMAN"
    assert not any(x["kind"] == "approval" and x["status"] == "OPEN" for x in store.list_questions(cycle_id=c["id"]))
    assert env.sync.files.read_state()["lastResult"]["result"] == "ok"


def test_failure_then_resume(env):
    env.llm.fail_auth = True
    c = runner.create_cycle("IC-1")
    c = store.get_cycle(c["id"])
    assert c["status"] == "FAILED" and c["error"]["code"] == "OLLAMA_UNREACHABLE" and c["stage"] == "understand"
    env.llm.fail_auth = False
    runner.resume(c["id"])
    assert store.get_cycle(c["id"])["status"] == "WAITING_HUMAN"            # continues, then holds for the question


def test_llm_result_cache_and_usage(env):
    first_cycle = runner.create_cycle("IC-1")
    from app.db.usage import list_usage, usage_summary
    first = len(env.llm.calls)
    runner.cancel_cycle(first_cycle["id"])                                  # frees the ticket
    runner.create_cycle("IC-1")                                             # same input: planner answer comes from the result cache
    assert env.llm.calls.count("planner") == 1 and len(env.llm.calls) == first
    assert any(u["cache_hit"] for u in list_usage()) and usage_summary()["cache_hit_rate"] > 0


def test_ticket_busy_and_blocked_while_sync_runs(env):
    runner.create_cycle("IC-1")
    r = client.post("/cycles", json={"ticket_id": "IC-1"})
    assert r.status_code == 409 and r.json()["code"] == "TICKET_BUSY"
    from app.services import confluence_sync as cs
    env.sync.files.write_state(running=True, heartbeat=cs._now())
    r = client.post("/cycles", json={"ticket_id": "IC-2"})
    assert r.status_code == 409 and r.json()["code"] == "SYNC_RUNNING"


def test_stop_cycle(env):
    c = runner.create_cycle("IC-1")                                         # on hold
    r = client.post(f"/cycles/{c['id']}/stop").json()
    assert r["status"] == "CANCELLED"
    # a running cycle only gets a flag; the next LLM call or stage boundary stops it
    from app.db.models import Cycle
    from app.db.session import session_scope
    with session_scope() as db:
        db.add(Cycle(id="run1", ticket_id="IC-7", status="RUNNING", stage="design", revision=1, options={}))
    client.post("/cycles/run1/stop")
    assert store.is_cancelled("run1") and store.get_cycle("run1")["status"] == "RUNNING"
    import pytest
    from app.errors import AppError
    from app.schemas.llm import ChatOut
    with pytest.raises(AppError) as e:
        env.rt.gw.json("### AGENT: chat | v\nx", ChatOut, agent="chat", stage="design", cycle_id="run1", prompt_version="v")
    assert e.value.code == "CANCELLED"
    assert client.post(f"/cycles/{c['id']}/resume").json()["status"] in ("WAITING_HUMAN", "RUNNING")  # a stopped cycle can be resumed


def test_api_surface(env):
    r = client.get("/jira/preview/ic-1").json()
    assert r["key"] == "IC-1" and r["stories"][0]["key"] == "IC-2"
    cid = client.post("/cycles", json={"ticket_id": "ic-1"}).json()["id"]
    d = client.get(f"/cycles/{cid}").json()
    assert d["status"] == "WAITING_HUMAN" and [s["state"] for s in d["stages"]][:2] == ["done", "waiting"]
    assert d["stage_files"]["design"] == ["IC-1-test-scenarios.md", "IC-1-test-cases.md"]
    ev = client.get(f"/cycles/{cid}/events").json()
    assert [e["type"] for e in ev][0] == "cycle_created" and any(e["type"] == "hold" for e in ev)
    # prompt preview: masked, no credits spent
    calls = len(env.llm.calls)
    p = client.post(f"/cycles/{cid}/preview", json={"stage": "understand", "message": ""}).json()
    assert "hunter2secret" not in p["prompt"] and p["tokens_in_est"] > 100
    assert len(env.llm.calls) == calls
    assert client.post(f"/cycles/{cid}/preview", json={"stage": "fetch", "message": ""}).json()["code"] == "NO_LLM_CALL"
    # chat
    ch = client.post(f"/cycles/{cid}/chat", json={"stage": "understand", "message": "what does search match?"}).json()
    assert "JIRA:IC-1" in ch["answer"]
    assert len(client.get(f"/cycles/{cid}/chat?stage=understand").json()) == 2
    # output browser (through the custom MCP) and path guard
    outs = client.get("/output").json()
    assert outs[0]["ticket"] == "IC-1" and outs[0]["managed"] is True
    files = client.get("/output/IC-1/files").json()["files"]
    assert "IC-1-requirement-model.md" in files and "attachments/IC-2/categories.csv" in files and ".agent-run.json" not in files
    assert "# Requirement model" in client.get("/output/IC-1/file", params={"file": "IC-1-requirement-model.md"}).text
    assert client.get("/output/IC-1/file", params={"file": "../../etc/passwd"}).status_code == 404
    assert client.get("/output-file", params={"ticket": "IC-1", "file": "attachments/IC-2/categories.csv"}).status_code == 200
    assert client.get("/output-file", params={"ticket": "IC-1", "file": "../x"}).status_code == 404
    # answer through the API
    q = client.get("/questions", params={"status": "OPEN"}).json()[0]
    assert client.post(f"/questions/{q['id']}/answer", json={"answer": " "}).json()["code"] == "EMPTY_ANSWER"
    client.post(f"/questions/{q['id']}/answer", json={"answer": "multi"})
    assert client.get(f"/cycles/{cid}").json()["status"] == "COMPLETED"
    assert client.get(f"/cycles/{cid}/export").headers["content-type"] == "application/zip"
    assert client.post(f"/cycles/{cid}/reopen", json={"stage": "nope", "query": "x"}).json()["code"] == "INVALID_STAGE"
    client.post(f"/cycles/{cid}/reopen", json={"stage": "design", "query": "more negative cases"})
    assert client.get("/output/IC-1/files").json()["revisions"] == [1]
    assert client.get("/output/IC-1/files", params={"revision": 1}).json()["files"]
    diff = client.get(f"/cycles/{cid}/diff", params={"name": "IC-1-test-cases.md", "a": 1, "b": 2}).text
    assert isinstance(diff, str)
    # settings, requirements, memory, usage, audit
    assert client.put("/settings/quality_judge", json={"value": False}).json()["quality_judge"] is False
    assert client.put("/settings/nope", json={"value": 1}).status_code == 404
    st = client.get("/requirements/status").json()
    assert st["freshness"]["file_count"] >= 1 and st["roots"][0]["folder"] == "Use Cases" and st["sync_configured"]
    assert client.get("/jira/bundles").json()[0]["ticket_id"] == "IC-1" and client.get("/jira/bundles").json()[0]["stories"] == ["IC-2"]
    assert len(client.get("/memory/versions", params={"ticket_id": "IC-1"}).json()) == 2
    assert client.get("/memory/decisions", params={"ticket_id": "IC-1"}).json()
    assert client.get("/usage").json() and client.get("/usage/summary").json()["calls"] > 0
    assert client.get("/audit").json()
    assert client.post("/maintenance/cleanup-cache").status_code == 403
    tools = client.post("/mcp/call", json={"tool": "readConfig", "args": {}}).json()
    assert tools["req_max_age_hours"] == 24


def test_cycle_with_exploration_approval(env):
    from tests.fakes import FakePlaywright
    store.set_setting("explore_auto", False)                                 # ask a human each time
    env.llm.explore = True
    pw = FakePlaywright()
    env.rt.s = env.s.model_copy(update={"app_url": "https://app.test", "app_username": "tester", "app_password": "pw-secret-9"})
    env.rt.svc.playwright = pw.factory
    c = runner.create_cycle("IC-1")
    qs = store.list_questions(cycle_id=c["id"], status="OPEN")
    assert {q["kind"] for q in qs} == {"clarify", "approval"}
    clarify = next(q for q in qs if q["kind"] == "clarify")
    approval = next(q for q in qs if q["kind"] == "approval")
    runner.submit_answer(clarify["id"], "single")
    assert store.get_cycle(c["id"])["status"] == "WAITING_HUMAN"          # approval still open: stays on hold
    runner.submit_answer(approval["id"], "Approve")
    assert store.get_cycle(c["id"])["status"] == "COMPLETED"
    disc = store.get_output(c["id"], 1, "discover")
    assert disc["screens"][0]["name"] == "Search"
    assert any("OBSERVED SCREENS" in p for p in env.llm.prompts if p.startswith("### AGENT: designer |"))
    assert os.path.exists(_out(env, "app-knowledge.md"))
    assert not any("pw-secret-9" in p for p in env.llm.prompts)


def test_exploration_skipped_when_not_approved(env):
    from tests.fakes import FakePlaywright
    store.set_setting("explore_auto", False)
    env.llm.explore = True
    env.rt.s = env.s.model_copy(update={"app_url": "https://app.test"})
    env.rt.svc.playwright = FakePlaywright().factory
    c = runner.create_cycle("IC-1")
    for q in store.list_questions(cycle_id=c["id"], status="OPEN"):
        runner.submit_answer(q["id"], "Skip" if q["kind"] == "approval" else "single")
    assert store.get_output(c["id"], 1, "discover")["skipped"] is True
    assert store.get_cycle(c["id"])["status"] == "COMPLETED"
