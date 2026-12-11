"""Stage 'fetch': code only (no LLM).

1. Jira Ticket Bundle (ticket + linked STORIES in full, parent as context) and its Markdown download.
2. Requirement documents from the local Requirement folder: pages linked in the tickets, plus best text matches.
3. Freshness check of the Requirement folder. Older than the limit (default 24 h): ask a human before going on.
"""
from app import store
from app.agents.common import Ctx, doc_src
from app.store import emit

STALE_PREFIX = "The Requirement folder is"


def _entry(d: dict, origin: str, score: float | None = None) -> dict:
    return {"matched": d.get("matched", []), "src": doc_src(d), "title": d["title"], "path": d["path"], "version": d["version"], "page_id": d["page_id"],
            "origin": origin, "score": score}


def stale_acknowledged(ctx: Ctx) -> bool:
    if ctx.extra.get("gate_done"):
        return True
    qs = store.list_questions(cycle_id=ctx.cid, revision=ctx.rev, stage="fetch")
    return any(q["kind"] == "approval" and q["status"] == "ANSWERED" and q["text"].startswith(STALE_PREFIX) for q in qs)


def run(ctx: Ctx) -> dict:
    t = ctx.cycle["ticket_id"]
    emit(ctx.cid, "tool", stage="fetch", agent="jira_analyst", message=f"fetch ticket bundle {t}")
    bundle = ctx.svc.jira.fetch_bundle(t, force=ctx.extra.get("force_refresh", False))
    emit(ctx.cid, "tool", stage="fetch", agent="jira_analyst",
         message=f"{len(bundle['stories'])} linked story issue(s), {len(bundle['confluence_page_ids'])} linked page id(s)")
    kb = ctx.svc.kb
    docs, missing, used = [], [], set()
    for pid in bundle["confluence_page_ids"]:
        d = kb.by_page_id(pid)
        if d and d["path"] not in used:
            docs.append(_entry(d, "linked in the ticket or story"))
            used.add(d["path"])
        elif not d:
            missing.append(pid)
    tk = bundle["ticket"]
    query = " ".join([tk["summary"], tk["description"][:400]]
                     + [f"{s['summary']} {s.get('description', '')[:300]} {s.get('acceptance_criteria', '')[:300]}"
                        for s in bundle["stories"]])
    full_text = " ".join([tk["summary"], tk["description"]] + [f"{s['summary']} {s.get('description', '')} {s.get('acceptance_criteria', '')}"
                                                              for s in bundle["stories"]])
    for d in kb.search_phrases(full_text, k=4, exclude=used):
        docs.append(_entry(d, "names in the ticket: " + ", ".join(d["matched"][:4]), d["score"]))
        used.add(d["path"])
    for d in kb.search(query, k=2, exclude=used):
        docs.append(_entry(d, "best text match", d["score"]))
        used.add(d["path"])
    emit(ctx.cid, "tool", stage="fetch", agent="confluence_reader", message=f"{len(docs)} requirement document(s) selected locally")

    gaps = []
    if not bundle["stories"]:
        gaps.append({"type": "missing", "text": "No linked Story issue. Requirements come from the ticket itself."})
    if not tk["description"].strip() and not any(s.get("description", "").strip() for s in bundle["stories"]):
        gaps.append({"type": "missing", "text": "Neither the ticket nor its stories have a description"})
    for s in bundle["stories"]:
        if not s.get("acceptance_criteria", "").strip():
            gaps.append({"type": "missing", "text": f"Story {s['key']} has no acceptance criteria field"})
        if s.get("error"):
            gaps.append({"type": "error", "text": f"Story {s['key']} could not be read: {s['error']}"})
    for pid in missing:
        gaps.append({"type": "blocked", "text": f"Linked page {pid} is not in the Requirement folder. Run the Confluence sync or add the file."})
    for i in [tk] + list(bundle["stories"]):
        for a in i.get("attachments", []):
            if a["text_status"] != "ok":
                gaps.append({"type": "attachment", "text": f"{i['key']} / {a['filename']}: {a['text_status']}"})

    fresh = kb.freshness()
    if fresh["stale"] and not stale_acknowledged(ctx):
        if fresh["empty"]:
            what = f"{STALE_PREFIX} empty. Nothing can be read from it."
        else:
            when = fresh["last_sync_at"] or fresh["newest_file"]
            what = (f"{STALE_PREFIX} older than {fresh['max_age_hours']} hours (newest file or sync: {when}, "
                    f"{fresh['age_hours']} h ago). Requirements may have changed in Confluence.")
        options = ["Proceed with the existing data"]
        if ctx.svc.sync and ctx.svc.sync.configured():
            options.append("Sync from Confluence first")
        store.add_question(ctx.cycle, "fetch", "jira_analyst", kind="approval", role="Any", text=what,
                           why="Sync is manual. Tests written from outdated requirements can be wrong.",
                           options=options, default=options[0])
    return {"ticket_id": t, "jira_updated": tk["updated"], "cache": bundle.get("cache", ""), "docs": docs,
            "missing_pages": missing, "stories": [s["key"] for s in bundle["stories"]], "gaps": gaps,
            "freshness": fresh, "masked_count": bundle.get("masked_count", 0)}
