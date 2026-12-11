"""Jira Ticket Bundle. Code only, GET only.

Primary requirement sources are the LINKED STORY issues of the ticket (read in full: description, acceptance criteria,
all comments, attachments). The parent epic is kept as short context only. Other linked issues are listed by title.
The bundle is cached by the `updated` stamp of the ticket and of each story.
"""
import os
import re
from datetime import datetime, timezone

from app.atlassian.attachments import extract_text
from app.atlassian.client import ReadOnlyHttp
from app.atlassian.convert import adf_to_text, find_page_ids
from app.config import Settings
from app.db.models import TicketBundle
from app.db.session import session_scope
from app.errors import AppError
from app.masking import Masker
from app.store import audit

TICKET_RE = re.compile(r"^[A-Z][A-Z0-9_]+-\d+$")
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")
ATT_TEXT_CAP = 30000
PARENT_CLIP = 600


def validate_ticket_id(ticket_id: str) -> str:
    t = (ticket_id or "").strip().upper()
    if not TICKET_RE.match(t):
        raise AppError("INVALID_TICKET_ID", "Ticket ID must look like PROJ-123", status_code=422)
    return t


def is_story(type_name: str) -> bool:
    return "story" in (type_name or "").lower()


class JiraService:
    def __init__(self, http: ReadOnlyHttp, settings: Settings, masker: Masker):
        self.http, self.s, self.masker = http, settings, masker

    # -- preview (cheap: one call) --------------------------------------------------
    def preview(self, ticket_id: str) -> dict:
        key = validate_ticket_id(ticket_id)
        raw = self.http.get_json(f"/rest/api/3/issue/{key}", {"fields": "summary,issuetype,status,parent,issuelinks,updated"})
        f = raw["fields"]
        stories, others = [], []
        for ln in f.get("issuelinks", []):
            other = ln.get("outwardIssue") or ln.get("inwardIssue")
            if not other:
                continue
            of = other.get("fields", {})
            item = {"key": other["key"], "summary": of.get("summary", ""), "type": (of.get("issuetype") or {}).get("name", ""),
                    "status": (of.get("status") or {}).get("name", "")}
            (stories if is_story(item["type"]) else others).append(item)
        parent = f.get("parent")
        return {"key": key, "summary": f.get("summary", ""), "type": (f.get("issuetype") or {}).get("name", ""),
                "status": (f.get("status") or {}).get("name", ""), "updated": f.get("updated", ""),
                "parent": {"key": parent["key"], "summary": parent.get("fields", {}).get("summary", "")} if parent else None,
                "stories": stories, "other_links": others}

    # -- public ---------------------------------------------------------------------
    def fetch_bundle(self, ticket_id: str, force: bool = False) -> dict:
        key = validate_ticket_id(ticket_id)
        with session_scope() as s:
            cached = s.get(TicketBundle, key)
            cached_data = dict(cached.data) if cached else None
        if cached_data and not force:
            try:
                if self._unchanged(key, cached_data):
                    self._touch(key)
                    audit("jira.bundle", key, detail={"cache": "hit"})
                    return {**cached_data, "cache": "hit"}
            except AppError as e:
                if e.code in ("ATLASSIAN_UNREACHABLE", "ATLASSIAN_RATE_LIMIT"):  # work offline from the cache
                    audit("jira.bundle", key, status="error", detail={"cache": "stale-offline", "code": e.code})
                    return {**cached_data, "cache": "stale-offline"}
                raise
        bundle = self._build(key)
        bundle, masked = self.masker.mask_obj(bundle)
        bundle["masked_count"] = masked
        with session_scope() as s:
            row = s.get(TicketBundle, key)
            now = datetime.now(timezone.utc)
            if row:
                row.jira_updated, row.data, row.fetched_at, row.last_used = bundle["ticket"]["updated"], bundle, now, now
            else:
                s.add(TicketBundle(ticket_id=key, jira_updated=bundle["ticket"]["updated"], data=bundle))
        audit("jira.bundle", key, detail={"cache": "refreshed" if cached_data else "miss", "masked": masked,
                                          "stories": len(bundle["stories"])})
        return {**bundle, "cache": "refreshed" if cached_data else "miss"}

    def cached_bundle(self, ticket_id: str) -> dict | None:
        with session_scope() as s:
            row = s.get(TicketBundle, ticket_id)
            return dict(row.data) if row else None

    def delete_cache(self, ticket_id: str) -> bool:
        with session_scope() as s:
            row = s.get(TicketBundle, ticket_id.upper())
            if not row:
                return False
            s.delete(row)
            return True

    # -- internals ------------------------------------------------------------------------
    def _unchanged(self, key: str, cached: dict) -> bool:
        def updated(k: str) -> str:
            return self.http.get_json(f"/rest/api/3/issue/{k}", {"fields": "updated"})["fields"]["updated"]
        if updated(key) != cached["ticket"]["updated"]:
            return False
        return all(updated(st["key"]) == st["updated"] for st in cached.get("stories", []))

    def _touch(self, key: str) -> None:
        with session_scope() as s:
            row = s.get(TicketBundle, key)
            if row:
                row.last_used = datetime.now(timezone.utc)

    def _issue(self, key: str, fields: str = "*all") -> dict:
        return self.http.get_json(f"/rest/api/3/issue/{key}", {"fields": fields, "expand": "names"})

    def _remote_page_ids(self, key: str) -> list[str]:
        ids: list[str] = []
        try:
            links = self.http.get_json(f"/rest/api/3/issue/{key}/remotelink")
        except AppError:
            return ids
        for ln in links if isinstance(links, list) else []:
            for pid in find_page_ids(ln.get("object", {}).get("url", "")):
                if pid not in ids:
                    ids.append(pid)
        return ids

    def _comments(self, key: str) -> list[dict]:
        out, start = [], 0
        while True:
            page = self.http.get_json(f"/rest/api/3/issue/{key}/comment", {"startAt": start, "maxResults": 100})
            for c in page.get("comments", []):
                out.append({"author": c.get("author", {}).get("displayName", ""), "created": c.get("created", ""),
                            "body": adf_to_text(c.get("body"))})
            start += len(page.get("comments", []))
            if not page.get("comments") or start >= page.get("total", 0):
                return out

    def _attachments(self, ticket: str, key: str, items: list[dict], budget: dict) -> list[dict]:
        """Download to output/<ticket>/attachments/<key>/ (same layout as the dashboard's downloadJiraTicket)."""
        base = os.path.join(self.s.output_dir, ticket, "attachments", key)
        limit_one = self.s.max_attachment_mb * 1024 * 1024
        limit_all = self.s.max_ticket_attachments_mb * 1024 * 1024
        out = []
        for a in items:
            rec = {"id": a["id"], "filename": a["filename"], "mime": a.get("mimeType", ""), "size": a.get("size", 0),
                   "path": "", "rel": "", "text": "", "text_status": "skipped"}
            if rec["size"] > limit_one or budget["used"] + rec["size"] > limit_all:
                rec["text_status"] = "skipped:size_limit"
                out.append(rec)
                continue
            try:
                data = self.http.get_bytes(a["content"], max_bytes=limit_one)
            except AppError as e:
                rec["text_status"] = f"error:{e.code}"
                out.append(rec)
                continue
            budget["used"] += len(data)
            os.makedirs(base, exist_ok=True)
            fname = _SAFE.sub("_", a["filename"])
            rec["path"] = os.path.join(base, fname)
            rec["rel"] = f"attachments/{key}/{fname}"
            with open(rec["path"], "wb") as f:
                f.write(data)
            text, status = extract_text(a["filename"], data)
            rec["text_status"] = status
            rec["text"] = self.masker.mask(text)[0][:ATT_TEXT_CAP] if text else ""
            out.append(rec)
        return out

    def _detail(self, ticket: str, key: str, budget: dict, raw: dict | None = None) -> tuple[dict, dict]:
        raw = raw or self._issue(key)
        f, names = raw["fields"], raw.get("names", {})
        description = adf_to_text(f.get("description"))
        ac = ""
        for fid, nm in names.items():
            if "acceptance" in nm.lower() and f.get(fid):
                ac = adf_to_text(f[fid]) if isinstance(f[fid], dict) else str(f[fid])
        page_ids = find_page_ids(description + " " + ac)
        for pid in self._remote_page_ids(key):
            if pid not in page_ids:
                page_ids.append(pid)
        d = {"key": key, "summary": f.get("summary", ""), "type": (f.get("issuetype") or {}).get("name", ""),
             "status": (f.get("status") or {}).get("name", ""), "priority": (f.get("priority") or {}).get("name", ""),
             "description": description, "acceptance_criteria": ac, "labels": f.get("labels", []),
             "components": [c.get("name") for c in f.get("components", [])], "updated": f.get("updated", ""),
             "url": f"{self.http.base_url}/browse/{key}", "comments": self._comments(key),
             "attachments": self._attachments(ticket, key, f.get("attachment", []), budget), "confluence_page_ids": page_ids}
        return d, f

    def _build(self, key: str) -> dict:
        budget = {"used": 0}
        ticket, f = self._detail(key, key, budget, self._issue(key))
        page_ids = list(ticket["confluence_page_ids"])

        parent, siblings = None, []
        if f.get("parent"):
            pk = f["parent"]["key"]
            pf = self._issue(pk, "summary,description,issuetype,status")["fields"]
            pdesc = "\n".join(ln for ln in adf_to_text(pf.get("description")).splitlines() if not ln.strip().startswith("|"))
            parent = {"key": pk, "summary": pf.get("summary", ""), "type": (pf.get("issuetype") or {}).get("name", ""),
                      "status": (pf.get("status") or {}).get("name", ""),
                      "description": pdesc.strip()[:PARENT_CLIP], "context_only": True}
            found = self.http.get_json("/rest/api/3/search/jql", {"jql": f"parent = {pk}", "fields": "summary,status",
                                                                  "maxResults": 50})
            siblings = [{"key": i["key"], "summary": i["fields"].get("summary", "")} for i in found.get("issues", [])
                        if i["key"] != key]

        stories, others = [], []
        for ln in f.get("issuelinks", []):
            other = ln.get("outwardIssue") or ln.get("inwardIssue")
            if not other:
                continue
            direction = "outward" if ln.get("outwardIssue") else "inward"
            link_type = ln["type"].get(direction, ln["type"].get("name", ""))
            ofields = other.get("fields", {})
            otype = (ofields.get("issuetype") or {}).get("name", "")
            if is_story(otype):
                try:
                    d, _ = self._detail(key, other["key"], budget)
                    d["link_type"] = link_type
                    stories.append(d)
                    for pid in d["confluence_page_ids"]:
                        if pid not in page_ids:
                            page_ids.append(pid)
                except AppError as e:
                    stories.append({"key": other["key"], "summary": ofields.get("summary", ""), "type": otype, "status": "",
                                    "description": "", "acceptance_criteria": "", "comments": [], "attachments": [],
                                    "updated": "", "link_type": link_type, "confluence_page_ids": [], "error": e.code})
            else:
                others.append({"key": other["key"], "link_type": link_type, "summary": ofields.get("summary", ""),
                               "type": otype, "status": (ofields.get("status") or {}).get("name", "")})
        return {"ticket": ticket, "parent": parent, "siblings": siblings, "stories": stories, "other_links": others,
                "confluence_page_ids": page_ids, "fetched_at": datetime.now(timezone.utc).isoformat()}
