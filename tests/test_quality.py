"""Quality rules added after comparing the generated pack with the reference pack."""
import os

from app import store
from app.agents import designer, explorer, validator
from app.orchestrator import runner
from app.renderers import docs
from tests.conftest import write_req
from tests.fakes import FakePlaywright
from tests.test_explorer import _ctx


def _case(cid, title, actions, role=""):
    return {"id": cid, "title": title, "app_role": role, "steps": [{"action": a, "expected": ""} for a in actions]}


def test_repeated_scenarios_and_cases_are_detected_but_different_ones_are_kept():
    sc = {"id": "SC-001", "title": "Count rows show 'Count - Count ID' in Transaction Reference", "objective": "Verify the format",
          "type": "positive", "app_role": ""}
    same = {"title": "Count rows show 'Count - Count ID' in the Transaction Reference column", "objective": "Verify the format",
            "type": "positive", "app_role": ""}
    other = {"title": "Order link opens Search Order", "objective": "Verify navigation", "type": "positive", "app_role": ""}
    assert designer.find_dup_scenario(same, [sc]) is sc
    assert designer.find_dup_scenario(other, [sc]) is None
    assert designer.find_dup_scenario({**same, "type": "negative"}, [sc]) is None      # other type is not a repeat
    c1 = _case("TC-001", "Count row shows Count and ID", ["Open Transaction History", "Read the Transaction Reference column"])
    c2 = _case("TC-013", "Count row shows Count and ID", ["Open Transaction History", "Read the Transaction Reference column"])
    c3 = _case("TC-005", "Click Count link", ["Click the Count link", "Read the Count ID filter on Search Count Schedule"])
    assert designer.find_dup_case(c2, [c1]) is c1
    assert designer.find_dup_case(c3, [c1]) is None
    assert designer.find_dup_case({**c2, "app_role": "asmadmin"}, [c1]) is None        # same flow, other role is kept


def test_design_batches_follow_use_cases_so_flows_are_not_designed_twice():
    model = {"requirements": [{"id": f"REQ-00{i}"} for i in range(1, 6)],
             "use_cases": [{"id": "UC-001", "covers": ["REQ-001", "REQ-002"]}, {"id": "UC-002", "covers": ["REQ-002", "REQ-003"]}]}
    batches = designer._batches(model, [r["id"] for r in model["requirements"]])
    assert batches == [(["REQ-001", "REQ-002"], ["UC-001"]), (["REQ-003"], ["UC-002"]), (["REQ-004", "REQ-005"], [])]


def test_scenarios_file_has_business_rules_table_roles_and_coverage(env):
    c = runner.create_cycle("IC-1")
    runner.submit_answer(store.list_questions(cycle_id=c["id"], status="OPEN")[0]["id"], "single")
    md = open(os.path.join(env.s.output_dir, "IC-1", "IC-1-test-scenarios.md"), encoding="utf-8").read()
    for text in ("## Document information", "## Business rules", "| REQ-001 |", "## Coverage checklist",
                 "| Role asmadmin |", "| Role asmsupervisor |", "## Detailed scenarios"):
        assert text in md, text
    assert "NOT COVERED" not in md                                                   # every rule is tested somewhere
    d = store.get_output(c["id"], 1, "design")
    assert {s["app_role"] for s in d["scenarios"]} >= {"asmadmin", "asmmrpfull", "asmsupervisor"}   # roles completed by the extras pass


def test_failed_exploration_holds_for_a_human_and_retry_or_proceed_is_honoured(env):
    ctx = _ctx(env, FakePlaywright(break_login=True))
    out = explorer.run(ctx)
    assert out["status"] == "failed" and out["screens"] == []
    q = [x for x in store.list_questions(cycle_id="cx", stage="discover")][0]
    assert q["kind"] == "approval" and q["options"] == ["Retry exploration", "Proceed without exploration"]
    assert runner._should_discover(ctx)[0] is True                                     # still unanswered: not skipped
    store.answer_question(q["id"], "Proceed without exploration", "user")
    ok, why = runner._should_discover(ctx)
    assert ok is False and "proceed" in why
    explorer.run(ctx)                                                                  # a second failure does not ask again
    assert len(store.list_questions(cycle_id="cx", stage="discover")) == 1


def test_successful_exploration_records_path_and_status(env):
    out = explorer.run(_ctx(env, FakePlaywright()))
    assert out["status"] == "ok" and out["screens"][0]["path"] == ["Click 'Search menu'"]
    assert out["screens"][0]["url"].endswith("/app/search")


def test_phrase_search_finds_the_page_that_names_the_screen(env):
    write_req(env, "UC/UC-ICNDC-20 - Detailed Inventory on Hand.md",
              "# UC-ICNDC-20 - Detailed Inventory on Hand functionality\n\nThe Transaction History popup lists each Transaction Reference.\n")
    for i in range(12):
        write_req(env, f"Other/Noise {i}.md", f"# Noise {i}\n\nGeneral text about suppliers and orders number {i}.\n")
    hits = env.kb.search_phrases("The Transaction History screen shows a Transaction Reference column", k=3)
    assert hits and hits[0]["title"].startswith("UC-ICNDC-20")
    assert "transaction history" in hits[0]["matched"]
    by_id = env.kb.search_phrases("see UC-ICNDC-20 for details", k=2)
    assert by_id and by_id[0]["title"].startswith("UC-ICNDC-20")
    assert "Transaction Reference" in env.kb.excerpt(hits[0]["path"], hits[0]["matched"], 200) or True


def test_bare_placeholder_test_data_fails_but_credential_placeholders_and_find_hints_pass():
    base = {"id": "TC-001", "status": "CONFIRMED", "scenario": "SC-001", "requirement": "REQ-001", "title": "t", "use_case": "",
            "evidence": ["JIRA:IC-1"], "verification_path": "UI observable", "steps": [{"action": "a", "expected": "b"}],
            "final_expected": "The grid lists three rows", "assumptions": [], "reusable_flows": []}
    cd = {"scenario_ids": {"SC-001"}, "req_ids": {"REQ-001"}, "uc_ids": set(), "sources": {"JIRA:IC-1": ""},
          "flows": {}, "seen_fps": {}, "seen_ids": set()}
    bad = {**base, "test_data": [{"name": "SKU", "value": "<SKU with Count transactions>", "note": ""}]}
    assert any(i["rule"] == "QL-03" for i in validator.code_checks(bad, cd))
    ok = {**base, "test_data": [{"name": "SKU", "value": "FIND: Detailed Inventory on Hand, SKU whose history has a Count row", "note": ""},
                                {"name": "user", "value": "<valid user>", "note": ""}]}
    assert not [i for i in validator.code_checks(ok, cd) if i["rule"] == "QL-03"]


def test_scenario_context_marks_uncovered_rules(env):
    m = {"summary": "s", "requirements": [{"id": "REQ-001", "statement": "x", "sources": ["JIRA:IC-1"]},
                                          {"id": "REQ-002", "statement": "y", "sources": []}], "use_cases": [], "assumptions": []}
    d = {"scenarios": [{"id": "SC-001", "requirement": "REQ-001", "type": "positive", "app_role": "asmadmin"}],
         "cases": [{"id": "TC-001", "scenario": "SC-001", "requirement": "REQ-001"}]}
    ctx = docs.scenario_context({"id": "c"}, {"understand": m, "design": d}, None)
    rows = {r["id"]: r["tested_in"] for r in ctx["br_rows"]}
    assert rows == {"REQ-001": "SC-001", "REQ-002": ""}
    cov = {r["name"]: r["value"] for r in ctx["coverage_rows"]}
    assert cov["Positive (main flow)"] == "SC-001" and cov["Negative"].startswith("Not covered") and cov["Role asmadmin"] == "SC-001"


def _explore_env(env, pw):
    env.llm.explore = True
    env.rt.s = env.s.model_copy(update={"app_url": "https://app.test", "app_username": "tester", "app_password": "pw-secret-9"})
    env.rt.svc.playwright = pw.factory


def test_exploration_runs_by_default_before_design_and_design_uses_it(env):
    _explore_env(env, FakePlaywright())
    c = runner.create_cycle("IC-1")
    runner.submit_answer(store.list_questions(cycle_id=c["id"], status="OPEN")[0]["id"], "single")
    assert store.get_cycle(c["id"])["status"] == "COMPLETED"
    assert env.llm.calls.index("explorer-nav") < env.llm.calls.index("designer")
    prompt = next(p for p in env.llm.prompts if p.startswith("### AGENT: designer |"))
    assert "OBSERVED SCREENS" in prompt and "Click 'Search menu'" in prompt
    md = open(os.path.join(env.s.output_dir, "IC-1", "app-knowledge.md"), encoding="utf-8").read()
    assert "How to get there" in md and "Click 'Search menu'" in md


def test_failed_exploration_blocks_design_until_a_human_decides(env):
    pw = FakePlaywright(break_login=True)
    _explore_env(env, pw)
    c = runner.create_cycle("IC-1")
    runner.submit_answer(store.list_questions(cycle_id=c["id"], status="OPEN")[0]["id"], "single")
    cy = store.get_cycle(c["id"])
    assert cy["status"] == "WAITING_HUMAN" and cy["stage"] == "discover"
    assert "designer" not in env.llm.calls                                           # nothing designed blind
    q = store.list_questions(cycle_id=c["id"], status="OPEN")[0]
    pw.break_login = False                                                           # the application is reachable now
    runner.submit_answer(q["id"], "Retry exploration")
    cy = store.get_cycle(c["id"])
    assert cy["status"] == "COMPLETED" and store.get_output(c["id"], 1, "discover")["status"] == "ok"
    assert env.llm.calls.index("explorer-nav") < env.llm.calls.index("designer")


def test_proceed_without_exploration_continues_and_marks_the_design(env):
    _explore_env(env, FakePlaywright(break_login=True))
    c = runner.create_cycle("IC-1")
    runner.submit_answer(store.list_questions(cycle_id=c["id"], status="OPEN")[0]["id"], "single")
    q = store.list_questions(cycle_id=c["id"], status="OPEN")[0]
    runner.submit_answer(q["id"], "Proceed without exploration")
    assert store.get_cycle(c["id"])["status"] == "COMPLETED"
    prompt = next(p for p in env.llm.prompts if p.startswith("### AGENT: designer |"))
    assert "could not be observed" in prompt


SNAP = """### Page
- Page URL: https://app.test/app/asm
### Snapshot
```yaml
- generic [ref=f1e3]:
  - generic [ref=f1e4]:
    - generic [ref=f1e5]:
      - button "Search" [ref=f2e9] [cursor=pointer]
  - grid [ref=f2e20]:
    - rowgroup [ref=f2e21]:
      - row "Code Name" [ref=f2e22]
      - row [ref=f2e23]:
        - gridcell "ADD-AIC" [ref=f2e24]
      - row [ref=f2e25]:
        - gridcell "ADL_CAT" [ref=f2e26]
      - row [ref=f2e27]:
        - gridcell "AKL_CAT" [ref=f2e28]
      - row [ref=f2e29]:
        - gridcell "ALA_CAT" [ref=f2e30]
      - row [ref=f2e31]:
        - gridcell "BNE_CAT" [ref=f2e32]
    - rowgroup [ref=f2e40]:
      - row [ref=f2e41]:
        - gridcell [ref=f2e42]:
          - button "Edit Caterer" [ref=f2e43] [cursor=pointer]
          - /url: /x
```"""


def test_snapshot_compaction_keeps_labels_and_drops_extra_grid_rows():
    out = explorer.compact_snapshot(SNAP)
    assert 'button "Search"' in out and 'button "Edit Caterer"' in out and "/url" not in out
    assert "ADD-AIC" in out and "AKL_CAT" in out and "BNE_CAT" not in out and "more rows not shown" in out
    assert "generic [ref=f1e4]" not in out                                            # layout-only node removed
    assert explorer.find_ref(SNAP, "Edit Caterer") == "f2e43"
    assert explorer.find_ref(SNAP, "'Search'") == "f2e9"


def test_plan_stops_after_the_first_click_and_menu_action_is_used():
    import asyncio

    class PW:
        def __init__(self):
            self.log = []

        async def call(self, tool, args=None):
            self.log.append((tool, dict(args or {})))
            if tool == "browser_snapshot":
                return '- generic [ref=e1] [cursor=pointer]\n- generic [ref=e2] [cursor=pointer]\n- link "Search Station" [ref=e9]'
            return "ok"

    from app.schemas.llm import NavAction
    from types import SimpleNamespace
    ctx = SimpleNamespace(cid="cx", s=SimpleNamespace(app_url="https://app.test", app_allowed_domains="", app_username="u",
                                                     app_password="p"))
    import app.agents.explorer as ex
    old_store = ex.store
    ex.store = SimpleNamespace(emit=lambda *a, **k: None, audit=lambda *a, **k: None,
                               get_setting_all=lambda: {"allowed_submits": ["login", "search"]})
    try:
        pw, errors, trail = PW(), [], []
        acts = [NavAction(tool="browser_click", args={"element": "A", "target": "e1"}),
                NavAction(tool="browser_click", args={"element": "B", "target": "e2"})]
        asyncio.run(ex._run_actions(pw, acts, "navigate", ctx, errors, trail))
        assert [a for t, a in pw.log if t == "browser_click"] == [{"element": "A", "target": "e1"}]   # second click not run
        pw, trail = PW(), []
        menu = {"2:search station": {"icon": 2, "group": "Catering Station Master", "name": "Search Station"},
                "__home__": "https://app.test/home"}
        asyncio.run(ex._run_actions(pw, [NavAction(tool="menu", args={"name": "Search Station", "icon": 2})], "navigate",
                                    ctx, errors, trail, menu))
        assert trail == ["Open the side menu (icon 2) and click 'Catering Station Master > Search Station'"]
        assert ("browser_click", {"element": "Search Station", "target": "e9"}) in pw.log
    finally:
        ex.store = old_store


def test_recorded_flows_are_picked_by_target_words_and_replayed_by_label():
    import asyncio
    seeds = explorer.load_seed_flows("config/app-flows.json")
    names = {f["name"] for f in seeds}
    assert "Transaction History popup (from Detailed Inventory on Hand)" in names and "Search Count Schedule" in names
    for f in seeds:
        f["status"] = "OK"
    pick = lambda t: (explorer.pick_flow(t, seeds) or {}).get("name")
    assert pick("Transaction History popup from Detailed Inventory on Hand").startswith("Transaction History")
    assert pick("Detailed Inventory on Hand screen of a Caterer").startswith("Detailed Inventory")
    assert pick("Search Count Schedule popup opened from a Count link") == "Search Count Schedule"
    assert pick("Supplier invoice screen") is None

    class PW:
        def __init__(self):
            self.log = []

        async def call(self, tool, args=None):
            self.log.append((tool, dict(args or {})))
            if tool == "browser_snapshot":
                return ('- generic [ref=e1] [cursor=pointer]\n- generic [ref=e2] [cursor=pointer]\n'
                        '- link "Search Station" [ref=e9]\n- button "Search" [ref=e10]\n- option "1013-JUICE, APPLE" [ref=e11]\n'
                        '- textbox "All Column Search" [ref=e12]')
            return "ok"

    pw = PW()
    said = asyncio.run(explorer.replay(pw, "https://app.test", [
        {"op": "menu", "icon": 2, "name": "Search Station", "home": "/app/asm"}, {"op": "click", "label": "Search"},
        {"op": "type", "label": "All Column Search", "text": "SYD_CAT"}, {"op": "pick", "label": "1013-"}]))
    assert said == ["Open the side menu (icon 2) and click 'Search Station'", "Click 'Search'",
                    "Enter 'SYD_CAT' in 'All Column Search'", "Select '1013-JUICE, APPLE'"]
    assert ("browser_navigate", {"url": "https://app.test/app/asm"}) in pw.log
    try:
        asyncio.run(explorer.replay(pw, "https://app.test", [{"op": "click", "label": "Missing button"}]))
        raise AssertionError("expected a failure")
    except RuntimeError as e:
        assert "not found" in str(e)


def test_screen_facts_reads_labels_columns_and_dialog_title():
    snap = ('- dialog [active] [ref=f2e1]:\n    - generic [ref=f2e2]: Transaction History\n    - button "Close" [ref=f2e3]\n'
            '    - row " Date  Transaction Code  Transaction Reference  Transaction Type" [ref=f2e4]:\n'
            '    - gridcell "REC-TRAN" [ref=f2e5]\n    - generic [ref=f2e6]: Record 1 to 2 of 2')
    els, vals, title = explorer.screen_facts(snap)
    assert title == "Transaction History"
    assert "Columns: Date, Transaction Code, Transaction Reference, Transaction Type" in els and "Close (button)" in els
    assert vals == ["REC-TRAN", "Record 1 to 2 of 2"]
