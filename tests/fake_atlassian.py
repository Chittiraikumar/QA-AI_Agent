import json
import re

import httpx

BASE = "https://x.atlassian.net"


def adf(text: str) -> dict:
    return {"type": "doc", "version": 1, "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}


def _link_issue(key, summary, typ, status="To Do"):
    return {"key": key, "fields": {"summary": summary, "issuetype": {"name": typ}, "status": {"name": status}}}


ISSUES = {
    "IC-1": {
        "key": "IC-1", "names": {"customfield_10001": "Acceptance Criteria"},
        "fields": {
            "summary": "Search items by name", "issuetype": {"name": "Improvement"}, "status": {"name": "To Do"},
            "priority": {"name": "High"}, "updated": "2025-01-01T10:00:00.000+0000", "labels": ["search"],
            "components": [{"name": "Catalog"}],
            "description": adf("User can search items by name and filter by category. password: hunter2secret"),
            "customfield_10001": adf("Empty search shows all items. Results show name, price, stock."),
            "parent": {"key": "IC-0", "fields": {"summary": "Catalog epic"}},
            "issuelinks": [
                {"type": {"name": "Relates", "outward": "relates to"}, "outwardIssue": _link_issue("IC-2", "Category filter story", "Story")},
                {"type": {"name": "Blocks", "outward": "blocks"}, "outwardIssue": _link_issue("IC-3", "Old bug", "Bug")}],
            "subtasks": [],
            "attachment": [{"id": "55", "filename": "notes.txt", "mimeType": "text/plain", "size": 20,
                            "content": f"{BASE}/rest/api/3/attachment/content/55"}],
        },
    },
    "IC-0": {"key": "IC-0", "fields": {"summary": "Catalog epic", "issuetype": {"name": "Epic"}, "status": {"name": "In Progress"},
                                       "description": {"type": "doc", "content": [
                                           {"type": "paragraph", "content": [{"type": "text", "text": "Sprint priorities for the catalog."}]},
                                           {"type": "table", "content": [{"type": "tableRow", "content": [
                                               {"type": "tableCell", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "IC-9 other ticket"}]}]}]}]}]}}},
    "IC-2": {
        "key": "IC-2", "names": {"customfield_10001": "Acceptance Criteria"},
        "fields": {
            "summary": "Category filter story", "issuetype": {"name": "Story"}, "status": {"name": "In Progress"},
            "priority": {"name": "Medium"}, "updated": "2025-01-05T09:00:00.000+0000", "labels": [], "components": [],
            "description": adf("As a shopper I filter results by one category."),
            "customfield_10001": adf("Only items of the chosen category are listed."),
            "issuelinks": [], "subtasks": [],
            "attachment": [{"id": "56", "filename": "categories.csv", "mimeType": "text/csv", "size": 30,
                            "content": f"{BASE}/rest/api/3/attachment/content/56"}],
        },
    },
    "IC-3": {"key": "IC-3", "fields": {"summary": "Old bug", "issuetype": {"name": "Bug"}, "status": {"name": "Done"},
                                       "description": adf("x")}},
}

# page id -> (title, version, createdAt, parent, html)
PAGES_V2 = {
    "100": ["Search spec", 3, "2025-01-01T00:00:00Z", None,
            '<h1>Search</h1><p>Search matches name, case-insensitive.</p><ac:image><ri:attachment ri:filename="screen.png"/></ac:image>'
            '<p>See <ac:link><ri:page ri:content-title="Child A"/></ac:link></p>'],
    "101": ["Child A", 1, "2025-01-02T00:00:00Z", "100", "<p>Child page about filters.</p>"],
    "102": ["AI - ASM Credentials page", 1, "2025-01-02T00:00:00Z", "100", "<p>password: topsecret</p>"],
    "103": ["Skipped Section", 1, "2025-01-02T00:00:00Z", "100", "<p>skip me</p>"],
    "104": ["Under skipped", 1, "2025-01-02T00:00:00Z", "103", "<p>skip me too</p>"],
}


class Atlassian:
    """Fake Atlassian site. Records every request so tests can prove only GET was used."""

    def __init__(self):
        self.requests: list[tuple[str, str]] = []
        self.updated = ISSUES["IC-1"]["fields"]["updated"]
        self.story_updated = ISSUES["IC-2"]["fields"]["updated"]
        self.down = False
        self.v2_denied = False
        self.pages = {k: list(v) for k, v in PAGES_V2.items()}

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if self.down:
            raise httpx.ConnectError("down")
        p = request.url.path
        q = dict(request.url.params)
        m = re.match(r"/rest/api/3/issue/([A-Z]+-\d+)$", p)
        if m:
            key = m.group(1)
            if key not in ISSUES:
                return httpx.Response(404, json={})
            issue = json.loads(json.dumps(ISSUES[key]))
            if key == "IC-1":
                issue["fields"]["updated"] = self.updated
            if key == "IC-2":
                issue["fields"]["updated"] = self.story_updated
            if q.get("fields") == "updated":
                return httpx.Response(200, json={"fields": {"updated": issue["fields"]["updated"]}})
            return httpx.Response(200, json=issue)
        m = re.match(r"/rest/api/3/issue/([A-Z]+-\d+)/comment$", p)
        if m:
            cs = {"IC-1": [("Ann", "Use ILIKE matching"), ("Bob", "Token: abcdef123456")], "IC-2": [("Cy", "Single select only")]}.get(m.group(1), [])
            return httpx.Response(200, json={"total": len(cs), "comments": [
                {"author": {"displayName": a}, "created": "2025-01-02T00:00:00Z", "body": adf(t)} for a, t in cs]})
        m = re.match(r"/rest/api/3/issue/([A-Z]+-\d+)/remotelink$", p)
        if m:
            urls = {"IC-1": [100, 300], "IC-2": [101]}.get(m.group(1), [])
            return httpx.Response(200, json=[{"object": {"url": f"{BASE}/wiki/spaces/S/pages/{i}/Title"}} for i in urls])
        if p == "/rest/api/3/search/jql":
            return httpx.Response(200, json={"issues": [
                {"key": "IC-1", "fields": {"summary": "x", "status": {"name": "To Do"}}},
                {"key": "IC-9", "fields": {"summary": "Sibling", "status": {"name": "Done"}}}]})
        if p == "/rest/api/3/attachment/content/55":
            return httpx.Response(200, content=b"attachment note: items have SKU")
        if p == "/rest/api/3/attachment/content/56":
            return httpx.Response(200, content=b"id,name\n1,Pens\n2,Paper")
        if p == "/rest/api/3/myself":
            return httpx.Response(200, json={"displayName": "Reader"})
        # ---- Confluence v2 (used by the sync). A scoped token may have no v2 scopes
        if p.startswith("/wiki/api/v2") and self.v2_denied:
            return httpx.Response(401, json={"code": 401, "message": "Unauthorized; scope does not match"})
        m = re.match(r"/wiki/api/v2/pages/(\d+)/children$", p)
        if m:
            kids = [i for i, v in self.pages.items() if v[3] == m.group(1)]
            return httpx.Response(200, json={"results": [{"id": i, "title": self.pages[i][0], "type": "page", "status": "current"} for i in kids],
                                             "_links": {}})
        m = re.match(r"/wiki/api/v2/pages/(\d+)/attachments$", p)
        if m:
            if m.group(1) == "100":
                return httpx.Response(200, json={"results": [{"title": "screen.png", "mediaType": "image/png",
                                                              "_links": {"download": "/wiki/download/attachments/100/screen.png"}}], "_links": {}})
            return httpx.Response(200, json={"results": [], "_links": {}})
        m = re.match(r"/wiki/api/v2/pages/(\d+)$", p)
        if m and m.group(1) in self.pages:
            t, ver, created, _, html = self.pages[m.group(1)]
            body = {"id": m.group(1), "title": t, "status": "current", "version": {"number": ver, "createdAt": created}}
            if q.get("body-format") == "storage":
                body["body"] = {"storage": {"value": html}}
            return httpx.Response(200, json=body)
        # ---- Confluence v1 (fallback)
        m = re.match(r"/wiki/rest/api/content/(\d+)/child/page$", p)
        if m:
            kids = [i for i, v in self.pages.items() if v[3] == m.group(1)]
            return httpx.Response(200, json={"results": [{"id": i, "title": self.pages[i][0], "type": "page", "status": "current"} for i in kids]})
        m = re.match(r"/wiki/rest/api/content/(\d+)/child/attachment$", p)
        if m:
            if m.group(1) == "100":
                return httpx.Response(200, json={"results": [{"id": "att1", "title": "screen.png", "extensions": {"mediaType": "image/png"}}]})
            return httpx.Response(200, json={"results": []})
        if p == "/wiki/rest/api/content/100/child/attachment/att1/download":
            return httpx.Response(200, content=b"\x89PNG fake")
        m = re.match(r"/wiki/rest/api/content/(\d+)$", p)
        if m and m.group(1) in self.pages:
            t, ver, created, _, html = self.pages[m.group(1)]
            body = {"id": m.group(1), "title": t, "status": "current", "version": {"number": ver, "when": created}}
            if "body.storage" in q.get("expand", ""):
                body["body"] = {"storage": {"value": html}}
            return httpx.Response(200, json=body)
        if p == "/wiki/download/attachments/100/screen.png":
            return httpx.Response(200, content=b"\x89PNG fake")
        if p == "/wiki/rest/api/space":
            return httpx.Response(200, json={"results": []})
        return httpx.Response(404, json={})
