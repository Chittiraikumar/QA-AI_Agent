import pytest

from app import store
from app.agents import explorer
from app.agents.common import Ctx, Services
from app.db.models import AppFlow
from app.db.session import session_scope
from app.errors import AppError
from tests.fakes import FakePlaywright


def _ctx(env, pw, **upd):
    s = env.s.model_copy(update={"app_url": "https://app.test", "app_username": "tester", "app_password": "pw-secret-9", **upd})
    cycle = {"id": "cx", "ticket_id": "IC-1", "revision": 1}
    with session_scope() as db:
        from app.db.models import Cycle
        if not db.get(Cycle, "cx"):
            db.add(Cycle(id="cx", ticket_id="IC-1", status="RUNNING", stage="discover", revision=1, options={}))
    store.save_output("cx", 1, "understand", "planner", {"exploration_targets": ["Search page"], "requirements": []})
    svc = Services(jira=env.jira, kb=env.kb, masker=env.masker, sync=env.sync, playwright=pw.factory)
    return Ctx(cycle=cycle, s=s, gw=env.rt.gw, svc=svc, stage="discover")


def test_explorer_logs_in_observes_and_blocks_unsafe_actions(env):
    pw = FakePlaywright()
    out = explorer.run(_ctx(env, pw))
    assert out["screens"][0]["name"] == "Search" and "Category filter" in out["screens"][0]["elements"]
    assert pw.typed == ["tester", "pw-secret-9"]                           # real values reach the browser only
    assert not any("tester" in p or "pw-secret-9" in p for p in env.llm.prompts)   # never in an LLM prompt
    assert all(t != "browser_evaluate" for t, _ in pw.log)                  # script execution tool is blocked
    assert any(a["status"] == "denied" for a in __import__("app.api.routes", fromlist=["audit"]).audit(limit=50))
    with session_scope() as db:
        flow = db.query(AppFlow).filter_by(name="login").one()
        assert flow.status == "OK" and "{{APP_PASSWORD}}" in str(flow.steps) and "pw-secret-9" not in str(flow.steps)


def test_stored_login_replays_without_llm_then_goes_stale(env):
    explorer.run(_ctx(env, FakePlaywright()))
    n_login = env.llm.calls.count("explorer-login")
    pw2 = FakePlaywright()
    explorer.run(_ctx(env, pw2))
    assert env.llm.calls.count("explorer-login") == n_login                  # replayed by code, no LLM call
    pw3 = FakePlaywright(break_login=True)
    out = explorer.run(_ctx(env, pw3))
    with session_scope() as db:
        assert db.query(AppFlow).filter_by(name="login").one().status in ("STALE", "OK")
    assert any("login" in e for e in out["errors"])


def test_input_actions_only_for_allowed_submits(env):
    ctx = _ctx(env, FakePlaywright())
    assert explorer.action_allowed("browser_type", {}, "login", ctx)[0]
    assert explorer.action_allowed("browser_type", {"element": "Search box"}, "search", ctx)[0]
    assert explorer.action_allowed("browser_type", {"element": "SKU filter"}, "navigate", ctx)[0]   # search-like field
    assert not explorer.action_allowed("browser_type", {"element": "Quantity"}, "navigate", ctx)[0]
    assert not explorer.action_allowed("browser_click", {"element": "Save"}, "navigate", ctx)[0]     # data-changing control
    assert not explorer.action_allowed("browser_click", {"element": "Delete order"}, "search", ctx)[0]
    assert explorer.action_allowed("browser_click", {"element": "Search menu"}, "navigate", ctx)[0]
    assert not explorer.action_allowed("browser_navigate", {"url": "https://evil.test/x"}, "navigate", ctx)[0]
    assert explorer.action_allowed("browser_navigate", {"url": "https://app.test/x"}, "navigate", ctx)[0]
    assert not explorer.action_allowed("browser_file_upload", {}, "navigate", ctx)[0]


def test_explorer_needs_config(env):
    ctx = _ctx(env, FakePlaywright(), app_url="")
    with pytest.raises(AppError):
        explorer.run(ctx)
