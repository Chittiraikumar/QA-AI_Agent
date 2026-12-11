import json
import re

from app.errors import LlmAuthError
from app.llm.base import LlmResult, est_tokens
from tests.fake_atlassian import BASE, Atlassian, adf  # noqa: F401  (re-exported for the tests)

WORDS = ["alpha apples filter", "bravo bananas sorting", "charlie cherries paging", "delta dates export"]


class FakeLLM:
    """Returns canned JSON chosen by the '### AGENT:' marker in the prompt. Counts calls."""

    def __init__(self):
        self.calls: list[str] = []
        self.prompts: list[str] = []
        self.fail_auth = False
        self.explore = False
        self.judge_flag_first = False
        self.mode = "fake"

    def status(self):
        return {"connected": not self.fail_auth, "models": ["fake-model"], "base_url": "http://fake"}

    def complete(self, prompt, *, model=None, timeout_s=None):
        if self.fail_auth:
            raise LlmAuthError()
        agent = re.match(r"### AGENT: ([\w-]+)", prompt).group(1)
        self.calls.append(agent)
        self.prompts.append(prompt)
        text = getattr(self, "_" + agent.replace("-", "_"))(prompt)
        return LlmResult(text=text, model=model or "auto", mode="fake", duration_s=0.01, chars_in=len(prompt),
                         chars_out=len(text), tokens_in_est=est_tokens(prompt), tokens_out_est=est_tokens(text),
                         credit_multiplier=1.0)

    def _planner(self, prompt):
        revised = "PREVIOUS MODEL" in prompt
        reqs = [{"key": "r1", "statement": "User can search items by name", "clarity": "clear", "sources": ["JIRA:IC-1", "CONF:100"]},
                {"key": "r2", "statement": "User can filter results by category",
                 "clarity": "clear" if revised else "partial", "sources": ["JIRA:IC-1", "BOGUS:1"]}]
        out = {"summary": "Search and filter items", "requirements": reqs,
               "use_cases": [{"key": "u1", "name": "Search items", "covers": ["r1", "r2"], "actor": "Shopper",
                              "business_role": "Store customer", "business_value": "Find items quickly",
                              "main_flow": ["Open search", "Type name", "See results"]}],
               "assumptions": [], "needs_exploration": self.explore, "exploration_targets": ["Search page"] if self.explore else [],
               "questions": [] if revised else [{"question": "Is the category filter single or multi select?", "why": "changes expected results",
                                                 "options": ["single", "multi"], "default": "single", "role": "BA", "blocks": ["r2"]}]}
        return "```json\n" + json.dumps(out) + "\n```"

    def _designer(self, prompt):
        ids = sorted(set(re.findall(r'"id":"(REQ-\d+)"', prompt)))
        scs, cases = [], []
        for i, rid in enumerate(ids, 1):
            scs.append({"key": f"s{i}", "title": f"Scenario for {rid} {WORDS[i % len(WORDS)]}", "use_case": "UC-001", "requirement": rid,
                        "business_role": "Store customer", "type": "positive", "priority": "High", "objective": "check",
                        "status": "CONFIRMED", "evidence": ["JIRA:IC-1"]})
            cases.append({"key": f"c{i}", "scenario": f"s{i}", "title": f"Case for {rid} {WORDS[i % len(WORDS)]}", "requirement": rid,
                          "use_case": "UC-001", "type": "positive", "priority": "High", "status": "CONFIRMED",
                          "evidence": ["JIRA:IC-1", "NOPE:1"], "verification_path": "UI observable" if i != 2 or "PREVIOUS" in prompt else "",
                          "preconditions": ["user is on search page"], "test_data": [{"name": "term", "value": "pen"}],
                          "steps": [{"action": f"type pen then {WORDS[i % len(WORDS)]}", "expected": "results list shows pen"}],
                          "final_expected": "Results list contains the item named pen with price and stock"})
        return json.dumps({"scenarios": scs, "cases": cases, "questions": []})

    def _designer_extras(self, prompt):
        roles = [r.strip() for r in re.search(r"## MISSING ROLES\n(.*)", prompt).group(1).split(",")
                 if r.strip() and r.strip() != "none"]
        rid = (re.findall(r'"id":"(REQ-\d+)"', prompt) or ["REQ-001"])[0]
        scs, cases = [], []
        for i, role in enumerate(roles, 1):
            scs.append({"key": f"x{i}", "title": f"Access as {role} role", "use_case": "UC-001", "requirement": rid,
                        "app_role": role, "type": "security", "priority": "Medium", "objective": f"check {role}",
                        "status": "ASSUMED", "evidence": ["JIRA:IC-1"]})
            cases.append({"key": f"xc{i}", "scenario": f"x{i}", "title": f"Role check for {role}", "requirement": rid,
                          "use_case": "UC-001", "type": "security", "priority": "Medium", "status": "ASSUMED",
                          "app_role": role, "evidence": ["JIRA:IC-1"], "verification_path": "UI observable",
                          "assumptions": ["role access is not documented"], "test_data": [{"name": "term", "value": "pen"}],
                          "steps": [{"action": f"sign in as {role} and search pen", "expected": "results list shows pen"}],
                          "final_expected": f"The {role} user sees the results list with the item named pen"})
        return json.dumps({"scenarios": scs, "cases": cases, "questions": []})

    def _designer_fix(self, prompt):
        m = re.search(r'"key":"(TC-\d+)"', prompt)
        case = {"key": m.group(1), "title": "Fixed case", "requirement": "REQ-002", "type": "positive", "priority": "High",
                "status": "CONFIRMED", "evidence": ["JIRA:IC-1"], "verification_path": "documented rule",
                "steps": [{"action": "choose category", "expected": "list narrows"}],
                "final_expected": "Only items of the chosen category are listed"}
        return json.dumps({"cases": [case]})

    def _validator_judge(self, prompt):
        ids = re.findall(r'"id":"(TC-\d+)"', prompt)
        res = [{"case": i, "issues": [], "fix": ""} for i in ids]
        if self.judge_flag_first and ids and "judged-once" not in self.__dict__:
            self.__dict__["judged-once"] = True
            res[0]["issues"] = [{"rule": "QL-02", "message": "expected not measurable", "severity": "High"}]
            res[0]["fix"] = "state concrete values"
        return json.dumps({"results": res})

    def _reviewer(self, prompt):
        return json.dumps({"challenges": [{"challenge": "What about empty category?", "why": "ambiguous"}],
                           "failure_ideas": [{"idea": "SQL injection in search box", "category": "abuse",
                                              "proposed_case": "search for ' OR 1=1", "severity": "High"}],
                           "impact_map": [{"area": "Item list API", "why": "shares query", "cases_at_risk": ["TC-001"],
                                           "owner": "Catalog team", "confidence": "medium"}],
                           "regression": ["item detail page"], "verdict": "APPROVE WITH CONDITIONS",
                           "verdict_reason": "negative cases missing", "new_gaps": []})

    def _chat(self, prompt):
        return json.dumps({"answer": "Search is by name, see JIRA:IC-1.", "suggests_change": "reopen" in prompt.lower(),
                           "reason": "user asked for change" if "reopen" in prompt.lower() else ""})

    def _explorer_login(self, prompt):
        return json.dumps({"actions": [
            {"tool": "browser_type", "args": {"element": "Username", "ref": "e1", "text": "{{APP_USERNAME}}"}},
            {"tool": "browser_type", "args": {"element": "Password", "ref": "e2", "text": "{{APP_PASSWORD}}"}},
            {"tool": "browser_click", "args": {"element": "Sign in", "ref": "e3"}}], "success_signal": "Dashboard"})

    def _explorer_nav(self, prompt):
        if "Search page" in prompt.split("## SNAPSHOT")[-1]:
            return json.dumps({"done": True, "screen_name": "Search", "elements": ["Search box", "Category filter", "Results table"]})
        return json.dumps({"done": False, "actions": [
            {"tool": "browser_evaluate", "args": {"function": "() => document.cookie"}},
            {"tool": "browser_click", "args": {"element": "Search menu", "ref": "e9"}}]})


class FakePlaywright:
    """Stateful fake of Playwright MCP: login page, then dashboard, then search page. Snapshots carry 'Page URL:' like the real tool."""

    PAGES = {"login": ("https://app.test/login", 'textbox "User Name" textbox "Password" Login form: Sign in'),
             "dashboard": ("https://app.test/app/home", "Dashboard Welcome. Menu: Search menu, Orders"),
             "search": ("https://app.test/app/search", "Dashboard Search page with Search box")}

    def __init__(self, break_login: bool = False):
        self.log: list[tuple[str, dict]] = []
        self.typed: list[str] = []
        self.state = "login"
        self.logged = False
        self.break_login = break_login

    def factory(self):
        fake = self

        class CM:
            async def __aenter__(self_):
                return fake

            async def __aexit__(self_, *a):
                return False
        return CM()

    async def call(self, tool, args=None):
        args = args or {}
        assert "ref" not in args, "explorer must send 'target' (Playwright MCP schema), not 'ref'"
        self.log.append((tool, args))
        if tool == "browser_type":
            self.typed.append(args.get("text", ""))
        if tool == "browser_click" and args.get("element") == "Sign in" and len(self.typed) >= 2 and not self.break_login:
            self.logged, self.state = True, "dashboard"
        if tool == "browser_click" and args.get("element") == "Search menu":
            self.state = "search"
        if tool == "browser_navigate":
            self.state = "dashboard" if self.logged else "login"
        if tool == "browser_snapshot":
            url, body = self.PAGES[self.state]
            return f"### Page\n- Page URL: {url}\n### Snapshot\n```yaml\n- generic [ref=e1]: {body} " + "." * 150 + "\n```"
        return "ok"