"""Shared pieces for agents: context object, prompt blocks with token budgets, source index."""
import json
from dataclasses import dataclass, field
from typing import Callable

from app.config import Settings
from app.errors import AppError
from app.llm.gateway import LlmGateway


@dataclass
class Services:
    jira: object
    kb: object                          # Requirement folder reader
    masker: object
    sync: object | None = None          # ConfluenceSync (manual sync, used only when a human chooses it)
    playwright: Callable | None = None  # factory returning an async context manager (Playwright MCP session)


@dataclass
class Ctx:
    cycle: dict                      # id, ticket_id, revision
    s: Settings
    gw: LlmGateway
    svc: Services
    stage: str
    revise: bool = False             # True when re-running a stage after human answers
    reopen_from: str | None = None
    extra: dict = field(default_factory=dict)

    @property
    def cid(self) -> str:
        return self.cycle["id"]

    @property
    def rev(self) -> int:
        return self.cycle["revision"]


def clip(text: str, n: int) -> str:
    text = text or ""
    return text if len(text) <= n else text[:n] + f"\n...[truncated {len(text) - n} chars]"


def block(title: str, body: str) -> str:
    return f"\n## {title}\n{body.strip()}\n" if body and body.strip() else ""


def header(agent: str, version: str) -> str:
    return f"### AGENT: {agent} | prompt_version: {version}\n"


def dumps(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


JSON_ONLY = ("Return ONLY one JSON object that matches the shape below. No prose, no code fences, no markdown. "
             "Use short plain sentences. Do not invent facts. If a fact is unknown, say so in a question.")


def doc_src(doc: dict) -> str:
    return f"CONF:{doc['page_id']}" if doc.get("page_id") else f"REQ:{doc['path']}"


def load_docs(ctx: Ctx, fetch: dict, max_chars: int = 4000) -> list[dict]:
    """Requirement documents chosen in the fetch stage, with text read from the Requirement folder."""
    out = []
    for d in fetch.get("docs", []):
        try:
            text = (ctx.svc.kb.excerpt(d["path"], d["matched"], max_chars) if d.get("matched")
                    else ctx.svc.kb.read(d["path"], max_chars=max_chars)["text"])
        except AppError:
            continue
        out.append({**d, "text": text})
    return out


def _issues(bundle: dict) -> list[dict]:
    out = [bundle.get("ticket", {})] + list(bundle.get("stories", []))
    return [i for i in out if i]


def build_sources(bundle: dict, docs: list[dict], decisions: list[dict], flows: list[dict]) -> dict[str, str]:
    """Short source IDs the LLM may cite. Code later checks every cited ID exists."""
    src: dict[str, str] = {"ASSUMED": "assumption without a source"}
    for i in _issues(bundle):
        src[f"JIRA:{i['key']}"] = f"Jira {'story' if i is not bundle.get('ticket') else 'ticket'} {i['key']} (updated {i.get('updated', '')})"
        for a in i.get("attachments", []):
            if a.get("text"):
                src[f"ATT:{a['filename']}"] = f"Attachment {a['filename']} of {i['key']}"
    if bundle.get("parent"):
        src[f"JIRA:{bundle['parent']['key']}"] = f"Jira parent {bundle['parent']['key']} (context only)"
    for d in docs:
        src[d["src"]] = f"Requirement doc '{d['title']}' v{d.get('version', 0)}"
    for d in decisions:
        if d["source"].startswith("Q-"):
            src[f"HUMAN:{d['source']}"] = f"Human answer to {d['source']}"
    for f in flows:
        src[f"OBS:{f['name']}"] = f"Observed app flow {f['name']}"
    return src


def _comments_block(comments: list[dict], budget: int) -> str:
    lines, used = [], 0
    for c in reversed(comments):  # newest first, then restore order
        ln = f"- [{c['author']} {c['created'][:10]}] {clip(c['body'], 800)}"
        if used + len(ln) > budget:
            lines.append(f"- ...[{len(comments) - len(lines)} older comments omitted]")
            break
        lines.append(ln)
        used += len(ln)
    return "\n".join(reversed(lines))


def _attachments_block(key: str, atts: list[dict], budget: int) -> str:
    out, used = [], 0
    for a in atts:
        if a.get("text"):
            txt = clip(a["text"], 1500)
            if used + len(txt) > budget:
                break
            used += len(txt)
            out.append(f"[ATT:{a['filename']}] ({key})\n{txt}")
        else:
            out.append(f"[ATT:{a['filename']}] ({key}) no text extracted ({a['text_status']})")
    return "\n\n".join(out)


def ticket_pack(bundle: dict, docs: list[dict], missing: list, decisions: list[dict], *, budget: dict | None = None) -> str:
    """Compact, budgeted text for the Planner. Linked stories are the primary source; the parent epic is context only."""
    b = {"desc": 5000, "comments": 5000, "att": 5000, "doc": 14000, "story": 6000, **(budget or {})}
    t = bundle["ticket"]
    out = [f"TICKET {t['key']} [{t['type']}, {t['status']}, {t['priority']}]: {t['summary']}"]
    out.append(block("DESCRIPTION", clip(t["description"], b["desc"])))
    out.append(block("ACCEPTANCE CRITERIA", clip(t["acceptance_criteria"], 3000)))
    out.append(block("TICKET COMMENTS (all, newest kept first)", _comments_block(t["comments"], b["comments"])))
    out.append(block("TICKET ATTACHMENTS", _attachments_block(t["key"], t["attachments"], b["att"])))
    for st in bundle.get("stories", []):
        body = [f"[JIRA:{st['key']}] {st['summary']} [{st.get('status', '')}] (link: {st.get('link_type', '')})",
                "Description:\n" + clip(st.get("description", ""), b["desc"])]
        if st.get("acceptance_criteria"):
            body.append("Acceptance criteria:\n" + clip(st["acceptance_criteria"], 3000))
        if st.get("comments"):
            body.append("Comments:\n" + _comments_block(st["comments"], b["comments"]))
        if st.get("attachments"):
            body.append("Attachments:\n" + _attachments_block(st["key"], st["attachments"], b["att"]))
        out.append(block(f"LINKED STORY {st['key']} (PRIMARY REQUIREMENT SOURCE)", clip("\n\n".join(body), b["story"] * 2)))
    if not bundle.get("stories"):
        out.append(block("NOTE", "No linked Story issue was found. The requirements must come from the ticket itself."))
    if bundle.get("parent"):
        p = bundle["parent"]
        out.append(block(f"PARENT {p['key']} [{p['type']}] (CONTEXT ONLY, ignore other tickets it lists)",
                         f"{p['summary']}\n{p.get('description', '')}"))
    if bundle.get("other_links"):
        out.append(block("OTHER LINKED ISSUES (titles only)", "\n".join(
            f"- {x['key']} [{x['type']}] ({x['link_type']}) {x['summary']}" for x in bundle["other_links"])))
    pg, used = [], 0
    for d in docs:
        txt = clip(d["text"], 4000)
        if used + len(txt) > b["doc"]:
            pg.append(f"[{d['src']}] '{d['title']}' omitted: document budget reached")
            continue
        used += len(txt)
        pg.append(f"[{d['src']}] '{d['title']}' v{d.get('version', 0)} ({d.get('origin', '')})\n{txt}")
    out.append(block("REQUIREMENT DOCUMENTS (local Requirement folder)", "\n\n".join(pg)))
    if missing:
        out.append(block("LINKED PAGES NOT IN THE REQUIREMENT FOLDER (content unavailable)", "\n".join(f"- page {m}" for m in missing)))
    if decisions:
        out.append(block("HUMAN DECISIONS (final, do not re-ask)",
                         "\n".join(f"- {d['topic'][:200]} -> {d['answer'][:300]} [{d['source']}]" for d in decisions)))
    return "".join(out)
