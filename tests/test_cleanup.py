import os

import pytest
from fastapi.testclient import TestClient

from app import store
from app.db.models import Cycle, Decision, TicketBundle, UsageLog
from app.db.session import session_scope
from app.errors import AppError
from app.main import app
from app.orchestrator import runner
from app.services import cleanup
from tests.conftest import write_req

client = TestClient(app)


def _finished_cycle(env):
    c = runner.create_cycle("IC-1")
    q = store.list_questions(cycle_id=c["id"], status="OPEN")[0]
    runner.submit_answer(q["id"], "single")
    assert store.get_cycle(c["id"])["status"] == "COMPLETED"
    return c["id"]


def test_ticket_delete_removes_only_that_ticket(env):
    cid = _finished_cycle(env)
    os.makedirs(os.path.join(env.s.output_dir, "OTHER-1"))                      # someone else's folder, not created by this app
    with session_scope() as db:
        db.add(Decision(ticket_id="IC-77", topic="t", answer="a", source="Q-x", fp="1"))
    out = client.delete("/tickets/ic-1").json()
    assert out["cycles"] == 1 and out["decisions"] >= 1 and out["jira_cache"] == 1 and out["output_folder"] is True
    assert not os.path.exists(os.path.join(env.s.output_dir, "IC-1"))
    assert os.path.isdir(os.path.join(env.s.output_dir, "OTHER-1"))
    assert store.get_cycle(cid) is None and store.list_questions(cycle_id=cid) == []
    assert store.decisions_for("IC-77")                                           # other tickets untouched
    assert os.path.isdir(env.s.requirement_dir)                                   # requirement files untouched
    with session_scope() as db:
        assert db.query(UsageLog).count() > 0                                     # cost records stay
    # a new cycle can start again for the corrected ticket
    assert runner.create_cycle("IC-1")["status"] in ("RUNNING", "WAITING_HUMAN")


def test_unmanaged_output_folder_is_not_deleted(env):
    folder = os.path.join(env.s.output_dir, "IC-5")
    os.makedirs(folder)
    open(os.path.join(folder, "mine.md"), "w").write("x")
    res = client.delete("/tickets/IC-5").json()
    assert res["output_folder"] is False and "not created by this app" in res["skipped"]
    assert os.path.isfile(os.path.join(folder, "mine.md"))
    assert {i["ticket"]: i["managed"] for i in client.get("/output").json()}["IC-5"] is False


def test_delete_and_cleanup_refuse_while_a_cycle_runs(env):
    with session_scope() as db:
        db.add(Cycle(id="r1", ticket_id="IC-8", status="RUNNING", stage="design", revision=1, options={}))
    r = client.delete("/tickets/IC-8")
    assert r.status_code == 409 and r.json()["code"] == "CYCLE_RUNNING"
    assert client.post("/settings/master-cleanup", json={"options": {"runs": True}, "dry_run": True}).status_code == 409
    assert client.delete("/jira/bundles/IC-8").status_code == 409
    assert client.post("/mcp/tools-mcp/restart").status_code == 409                # restart would disturb the running flow
    assert client.post("/requirements/sync/start", json={}).status_code == 409


def test_cleanup_refuses_while_sync_runs(env):
    from app.services import confluence_sync as cs
    env.sync.files.write_state(running=True, heartbeat=cs._now())
    r = client.post("/settings/master-cleanup", json={"options": {"runs": True}, "dry_run": True})
    assert r.status_code == 409 and r.json()["code"] == "SYNC_RUNNING"


def test_master_cleanup_preview_confirm_and_requirement_guard(env):
    _finished_cycle(env)
    opts = {"runs": True, "jira_cache": True, "llm_cache": True, "usage_audit": True}
    prev = client.post("/settings/master-cleanup", json={"options": opts, "dry_run": True}).json()
    assert prev["dry_run"] is True and prev["would_delete"]["cycles"] == 1 and prev["would_delete"]["jira_cache"] == 1
    assert os.path.isdir(os.path.join(env.s.output_dir, "IC-1"))                   # a preview deletes nothing
    r = client.post("/settings/master-cleanup", json={"options": opts, "dry_run": False, "confirm": "no"})
    assert r.status_code == 422 and r.json()["code"] == "CONFIRM_REQUIRED"
    os.makedirs(os.path.join(env.s.output_dir, "KEEP-1"))                           # not ours
    done = client.post("/settings/master-cleanup", json={"options": opts, "dry_run": False, "confirm": "CLEAN"}).json()
    assert done["deleted"]["cycles"] == 1
    assert not os.path.exists(os.path.join(env.s.output_dir, "IC-1")) and os.path.isdir(os.path.join(env.s.output_dir, "KEEP-1"))
    with session_scope() as db:
        assert db.query(Cycle).count() == 0 and db.query(TicketBundle).count() == 0 and db.query(UsageLog).count() == 0
    assert os.path.isfile(os.path.join(env.s.requirement_dir, "Other", "Search spec copy.md"))   # Requirement stays by default
    # requirement files need their own typed confirmation
    ro = {"requirement_files": True}
    r = client.post("/settings/master-cleanup", json={"options": ro, "dry_run": False, "confirm": "CLEAN"})
    assert r.status_code == 422
    ok = client.post("/settings/master-cleanup", json={"options": {**ro, "confirm_requirement": "DELETE REQUIREMENT"},
                                                       "dry_run": False, "confirm": "CLEAN"}).json()
    assert ok["deleted"]["requirement_files"] >= 1 and os.listdir(env.s.requirement_dir) == []


def test_jira_cache_delete_and_refresh_through_mcp(env):
    r = client.post("/jira/refresh", json={"ticket_id": "ic-1"}).json()
    assert r["stories"] == ["IC-2"] and os.path.isfile(os.path.join(env.s.output_dir, "IC-1", "IC-1.md"))
    assert client.delete("/jira/bundles/IC-1").json() == {"deleted": True}
    assert client.get("/jira/bundles/IC-1").status_code == 404


def test_cleanup_service_guard_message(env):
    with session_scope() as db:
        db.add(Cycle(id="r2", ticket_id="IC-9", status="RUNNING", stage="review", revision=1, options={}))
    with pytest.raises(AppError) as e:
        cleanup.delete_ticket_data(env.s, "IC-9")
    assert "Press Stop" in e.value.message
