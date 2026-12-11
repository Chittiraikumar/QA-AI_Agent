"""Confluence sync. A port of AiAgent/confluence-download/do-sync.js with the same folder layout, metadata header,
NEW/UPD/SKIP/ERR counters and progress lines. GET only. Manual: nothing here runs unless someone starts it.

State and log are files inside the Requirement folder, so the API, the custom MCP and a running cycle all see them.
"""
import json
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from app.atlassian.client import ReadOnlyHttp
from app.config import Settings
from app.errors import AppError
from app.services.kb import STATE_FILE, parse_meta

LOG_FILE = "sync-log.jsonl"
HEARTBEAT_STALE_S = 120
_STOPS: dict[str, threading.Event] = {}


# ---- markdown conversion (same rules as do-sync.js) ----------------------------------------------------------
def sanitize(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*]', "-", name or "")).strip()


def _strip(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html).strip()


_LINK_BODY = r"\s*(?:<ac:plain-text-link-body><!\[CDATA\[([\s\S]*?)\]\]></ac:plain-text-link-body>|<ac:link-body>([\s\S]*?)</ac:link-body>)?\s*</ac:link>"


def replace_confluence_links(html: str) -> str:
    html = re.sub(r'<ac:link[^>]*>\s*<ri:url[^>]*ri:value="([^"]+)"[^>]*/?>' + _LINK_BODY,
                  lambda m: f'<a href="{m.group(1)}">{(m.group(2) or m.group(3) or m.group(1)).strip()}</a>', html, flags=re.I)

    def internal(m):
        title, text = m.group(1), (m.group(2) or m.group(3) or "").strip()
        return f"[[{title}|{text}]]" if text and text != title else f"[[{title}]]"
    return re.sub(r'<ac:link[^>]*>\s*<ri:page[^>]*ri:content-title="([^"]+)"[^>]*/?>' + _LINK_BODY, internal, html, flags=re.I)


def replace_attachment_links(html: str, file_map: dict) -> str:
    def rep(m):
        local, text = file_map.get(m.group(1)), (m.group(2) or m.group(3) or m.group(1)).strip()
        return f'<a href="{local}">{text}</a>' if local else f"[{text}]"
    return re.sub(r'<ac:link[^>]*>\s*<ri:attachment[^>]*ri:filename="([^"]+)"[^/]*/?>' + _LINK_BODY, rep, html, flags=re.I)


def replace_image_refs(html: str, image_map: dict) -> str:
    def att(m):
        local = image_map.get(m.group(1))
        return f'<img src="{local}" alt="{m.group(1)}"/>' if local else f"[image: {m.group(1)}]"
    html = re.sub(r'<ac:image[^>]*>[\s\S]*?<ri:attachment[^>]*ri:filename="([^"]+)"[^>]*/?>[\s\S]*?</ac:image>', att, html, flags=re.I)
    html = re.sub(r'<ac:image[^>]*>[\s\S]*?<ri:url[^>]*ri:value="([^"]+)"[^>]*/?>[\s\S]*?</ac:image>',
                  lambda m: f'<img src="{m.group(1)}" alt="image"/>', html, flags=re.I)
    return re.sub(r"<ac:image[^>]*>[\s\S]*?</ac:image>", "[image]", html, flags=re.I)


def html_to_md(html: str) -> str:
    if not html:
        return ""
    s = re.sub(r"<ac:structured-macro[^>]*>[\s\S]*?</ac:structured-macro>", "", html, flags=re.I)
    s = re.sub(r"<ac:image[^>]*>[\s\S]*?</ac:image>", "[image]", s, flags=re.I)
    s = re.sub(r"<h([1-6])[^>]*>([\s\S]*?)</h[1-6]>", lambda m: "#" * int(m.group(1)) + " " + _strip(m.group(2)) + "\n\n", s, flags=re.I)
    s = re.sub(r"<th[^>]*>([\s\S]*?)</th>", r"| \1 ", s, flags=re.I)
    s = re.sub(r"</tr>", "|\n", s, flags=re.I)
    s = re.sub(r"<tr[^>]*>", "", s, flags=re.I)
    s = re.sub(r"<td[^>]*>([\s\S]*?)</td>", r"| \1 ", s, flags=re.I)
    s = re.sub(r"<p[^>]*>([\s\S]*?)</p>", r"\1\n\n", s, flags=re.I)
    s = re.sub(r"<strong>([\s\S]*?)</strong>", r"**\1**", s, flags=re.I)
    s = re.sub(r"<em>([\s\S]*?)</em>", r"*\1*", s, flags=re.I)
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.I)
    s = re.sub(r"<li[^>]*>([\s\S]*?)</li>", r"- \1\n", s, flags=re.I)
    s = re.sub(r'<a[^>]*href="([^"]*)"[^>]*>([\s\S]*?)</a>', r"[\2](\1)", s, flags=re.I)
    s = re.sub(r'<img[^>]+src="([^"]+)"[^>]*alt="([^"]*)"[^>]*/?>', r"![\2](\1)", s, flags=re.I)
    s = re.sub(r'<img[^>]+alt="([^"]*)"[^>]*src="([^"]+)"[^>]*/?>', r"![\1](\2)", s, flags=re.I)
    s = re.sub(r'<img[^>]+src="([^"]+)"[^>]*/?>', r"![](\1)", s, flags=re.I)
    s = re.sub(r"!\[([^\]]*)\]\(([^)]*\s[^)]*)\)", r"![\1](<\2>)", s)
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").replace("&nbsp;", " ").replace("&quot;", '"')
    return re.sub(r"\n{3,}", "\n\n", s).strip()


def progress_line(cur: int, total: int, new: int, upd: int, skip: int, err: int, title: str | None) -> str | None:
    pct = round(cur / total * 100) if total else 0
    fill = round(pct / 5)
    bar = "[" + "#" * fill + "-" * (20 - fill) + "]"
    counts = f" NEW:{new} UPD:{upd} SKIP:{skip}" + (f" ERR:{err}" if err else "")
    if title is not None or cur % 10 == 0 or cur == total:
        return f"[{cur}/{total}] {pct}% {bar}{counts}" + (f" | {title[:60]}" if title else "")
    return None


# ---- state and log files -----------------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SyncFiles:
    def __init__(self, root: str):
        self.root = root
        self.state_path = os.path.join(root, STATE_FILE)
        self.log_path = os.path.join(root, LOG_FILE)

    def read_state(self) -> dict:
        try:
            with open(self.state_path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def write_state(self, **patch) -> dict:
        os.makedirs(self.root, exist_ok=True)
        st = self.read_state()
        st.update(patch)
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, indent=2)
        os.replace(tmp, self.state_path)
        return st

    def is_running(self) -> bool:
        st = self.read_state()
        if not st.get("running"):
            return False
        try:
            beat = datetime.fromisoformat(st.get("heartbeat", "").replace("Z", "+00:00")).timestamp()
        except ValueError:
            return False
        return time.time() - beat < HEARTBEAT_STALE_S

    def log(self, kind: str, text: str) -> None:
        os.makedirs(self.root, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": _now(), "type": kind, "text": text}) + "\n")

    def read_log(self, since: int = 0, limit: int = 400) -> tuple[list[dict], int]:
        try:
            with open(self.log_path, encoding="utf-8") as f:
                lines = f.read().splitlines()
        except OSError:
            return [], 0
        out = []
        for i, ln in enumerate(lines[since:since + limit], start=since):
            try:
                d = json.loads(ln)
                d["i"] = i
                out.append(d)
            except ValueError:
                continue
        return out, min(len(lines), since + limit)


def status(s: Settings, since: int = 0) -> dict:
    files = SyncFiles(os.path.abspath(s.requirement_dir))
    st = files.read_state()
    log, nxt = files.read_log(since)
    running = files.is_running()
    return {"running": running, "phase": st.get("phase", "idle") if running else st.get("phase", "idle"),
            "current": st.get("current", 0), "total": st.get("total", 0), "new": st.get("new", 0), "upd": st.get("upd", 0),
            "skip": st.get("skip", 0), "err": st.get("err", 0), "root": st.get("root", ""),
            "started_at": st.get("lastSyncStarted"), "last_sync_at": st.get("lastSyncAt"),
            "last_result": st.get("lastResult"), "orphans": st.get("orphans", []), "log": log, "next": nxt}


def is_running(s: Settings) -> bool:
    return SyncFiles(os.path.abspath(s.requirement_dir)).is_running()


# ---- Confluence REST adapters ---------------------------------------------------------------------------------
# do-sync.js uses the v2 API. A scoped API token often has no v2 scopes ("scope does not match"), but works on the v1
# content API, so the sync tries v2 first and falls back to v1. Both give the same page data.
class _V2:
    name = "v2"

    def __init__(self, http: ReadOnlyHttp, prefix_abs):
        self.http, self._abs = http, prefix_abs

    def _next(self, data: dict) -> str | None:
        nxt = (data.get("_links") or {}).get("next")
        return f"https://{self.http.host}{nxt}" if nxt else None

    def head(self, pid: str) -> dict:
        d = self.http.get_json(f"/api/v2/pages/{pid}")
        v = d.get("version") or {}
        return {"title": d.get("title", ""), "status": d.get("status", "current"), "number": v.get("number", 1), "when": v.get("createdAt")}

    def full(self, pid: str) -> dict:
        d = self.http.get_json(f"/api/v2/pages/{pid}", {"body-format": "storage"})
        v = d.get("version") or {}
        return {"title": d.get("title", ""), "number": v.get("number", 1), "when": v.get("createdAt"),
                "html": ((d.get("body") or {}).get("storage") or {}).get("value", "")}

    def children(self, pid: str) -> list[dict]:
        out, url = [], f"/api/v2/pages/{pid}/children?limit=250"
        while url:
            data = self.http.get_json(url)
            for p in data.get("results", []):
                if p.get("type") and p["type"] != "page":
                    continue
                out.append({"id": p["id"], "title": p.get("title", ""), "status": p.get("status", "current"), "parentId": pid})
            url = self._next(data)
        return out

    def attachments(self, pid: str) -> list[dict]:
        out, url = [], f"/api/v2/pages/{pid}/attachments?limit=250"
        while url:
            data = self.http.get_json(url)
            for a in data.get("results", []):
                dl = (a.get("_links") or {}).get("download") or a.get("downloadLink")
                if dl:
                    out.append({"title": a.get("title", "file"), "media": a.get("mediaType") or "", "fetch": self._abs(dl)})
            url = self._next(data)
        return out


class _V1:
    name = "v1"

    def __init__(self, http: ReadOnlyHttp):
        self.http = http

    def head(self, pid: str) -> dict:
        d = self.http.get_json(f"/rest/api/content/{pid}", {"expand": "version"})
        v = d.get("version") or {}
        return {"title": d.get("title", ""), "status": d.get("status", "current"), "number": v.get("number", 1), "when": v.get("when")}

    def full(self, pid: str) -> dict:
        d = self.http.get_json(f"/rest/api/content/{pid}", {"expand": "body.storage,version"})
        v = d.get("version") or {}
        return {"title": d.get("title", ""), "number": v.get("number", 1), "when": v.get("when"),
                "html": ((d.get("body") or {}).get("storage") or {}).get("value", "")}

    def _paged(self, path: str, extra: dict | None = None) -> list[dict]:
        out, start = [], 0
        while True:
            data = self.http.get_json(path, {"limit": 100, "start": start, **(extra or {})})
            res = data.get("results", [])
            out.extend(res)
            if len(res) < 100:
                return out
            start += len(res)

    def children(self, pid: str) -> list[dict]:
        return [{"id": str(p["id"]), "title": p.get("title", ""), "status": p.get("status", "current"), "parentId": pid}
                for p in self._paged(f"/rest/api/content/{pid}/child/page") if p.get("type", "page") == "page"]

    def attachments(self, pid: str) -> list[dict]:
        return [{"title": a.get("title", "file"), "media": (a.get("extensions") or {}).get("mediaType", ""),
                 "fetch": f"/rest/api/content/{pid}/child/attachment/{a['id']}/download"}
                for a in self._paged(f"/rest/api/content/{pid}/child/attachment")]


# ---- the sync -------------------------------------------------------------------------------------------------
class ConfluenceSync:
    def __init__(self, s: Settings, http: ReadOnlyHttp):
        self.s, self.http = s, http
        self.base = os.path.abspath(s.requirement_dir)
        self.out_root = os.path.join(self.base, s.sync_output_dir.strip() or "Use Cases")
        self.files = SyncFiles(self.base)
        self.skip_contains = [x.strip().lower() for x in s.sync_skip_contains.split(",") if x.strip()]
        self.api = None

    # settings -----------------------------------------------------------------
    def roots(self) -> list[dict]:
        raw = (self.s.sync_roots or "").strip()
        if not raw:
            raise AppError("SYNC_ROOTS_MISSING", "SYNC_ROOTS is not set in .env (see .env.example)", status_code=503)
        try:
            parsed = json.loads(re.sub(r",\s*([}\]])", r"\1", raw))
        except ValueError as e:
            raise AppError("SYNC_ROOTS_INVALID", f"SYNC_ROOTS is not valid JSON: {e}", status_code=503)
        if not isinstance(parsed, list) or not parsed:
            raise AppError("SYNC_ROOTS_INVALID", "SYNC_ROOTS must be a non-empty JSON array", status_code=503)
        errs = []
        for i, r in enumerate(parsed):
            if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not isinstance(r.get("folder"), str):
                errs.append(f"[{i}] needs string id and folder")
            elif "/" in r["folder"] or "\\" in r["folder"]:
                errs.append(f"[{i}] folder must be a plain name")
            elif r.get("skip") is not None and (not isinstance(r["skip"], list) or any(not isinstance(x, str) for x in r["skip"])):
                errs.append(f"[{i}] skip must be a list of strings")
        if errs:
            raise AppError("SYNC_ROOTS_INVALID", "; ".join(errs), status_code=503)
        return parsed

    def configured(self) -> bool:
        return bool(self.s.sync_roots.strip() and self.http.configured and self.s.confluence_api_token)

    # http ----------------------------------------------------------------------
    def _abs(self, path: str) -> str:
        if path.startswith("http"):
            return path
        prefix = f"/ex/confluence/{self.s.confluence_cloud_id}" if self.s.confluence_cloud_id else ""
        return f"https://{self.http.host}{prefix}{path}"

    def _pick_api(self, root_id: str, log):
        try:
            v2 = _V2(self.http, self._abs)
            v2.head(root_id)
            return v2
        except AppError as e:
            if e.code not in ("ATLASSIAN_AUTH", "ATLASSIAN_NOT_FOUND"):
                raise
        v1 = _V1(self.http)
        v1.head(root_id)  # raises if the token cannot read the page either
        log("stdout", "Using Confluence REST v1 (the token has no v2 scopes)")
        return v1

    def _discover(self, root_id: str, skip: set[str], log) -> list[dict]:
        pages, queue, n = [], [root_id], 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            while queue:
                level = list(pool.map(self.api.children, queue))
                nxt = []
                for children in level:
                    for p in children:
                        title = (p.get("title") or "").lower()
                        if title in skip or any(x in title for x in self.skip_contains):
                            log("stdout", "  SKIP (excluded): " + p.get("title", ""))
                            continue
                        pages.append(p)
                        nxt.append(p["id"])
                        n += 1
                if n and n % 20 == 0:
                    log("progress", f"  Discovered {n} pages...")
                queue = nxt
        if n:
            log("stdout", f"  Discovered {n} pages.")
        return pages

    def _attachments(self, page_id: str, title: str, page_dir: str, log) -> tuple[dict, dict]:
        image_map, file_map = {}, {}
        limit = self.s.max_attachment_mb * 1024 * 1024
        try:
            for att in self.api.attachments(page_id):
                is_img = att["media"].startswith("image/")
                if is_img and not self.s.download_images:
                    continue
                slug = sanitize(title).replace(" ", "_")
                att_dir = os.path.join(page_dir, slug + ".attachments")
                fname = sanitize(att["title"]).replace(" ", "_")
                try:
                    os.makedirs(att_dir, exist_ok=True)
                    data_b = self.http.get_bytes(att["fetch"], max_bytes=limit)
                    with open(os.path.join(att_dir, fname), "wb") as f:
                        f.write(data_b)
                    local = f"{slug}.attachments/{fname}"
                    (image_map if is_img else file_map)[att["title"]] = local
                    log("stdout", f"  {'IMG' if is_img else 'FILE'}: {att['title']}")
                except AppError as e:
                    log("stderr", f'  WARN: attachment "{att["title"]}": {e.code}')
        except AppError as e:
            log("stderr", f"  WARN: could not fetch attachments for page {page_id}: {e.code}")
        return image_map, file_map

    # run -------------------------------------------------------------------------
    def run(self, stop: threading.Event, only: list[str] | None = None) -> dict:
        roots = self.roots()
        if only:
            roots = [r for r in roots if r["folder"] in only or r["id"] in only]
            if not roots:
                raise AppError("SYNC_ROOT_UNKNOWN", "no sync root matches the selection", status_code=422)
        if not self.http.configured or not self.s.confluence_api_token:
            raise AppError("ATLASSIAN_NOT_CONFIGURED", "Confluence credentials are not set in .env", status_code=503)
        if self.files.is_running():
            raise AppError("SYNC_RUNNING", "A sync is already running", status_code=409)
        try:
            os.remove(self.files.log_path)
        except OSError:
            pass
        started = _now()
        self.files.write_state(running=True, heartbeat=started, lastSyncStarted=started, phase="discovering", current=0,
                               total=0, new=0, upd=0, skip=0, err=0, root="", orphans=[])
        last_beat = [time.time()]

        def log(kind: str, text: str) -> None:
            self.files.log(kind, text)
            if time.time() - last_beat[0] > 5:
                self.files.write_state(heartbeat=_now())
                last_beat[0] = time.time()

        totals = {"new": 0, "upd": 0, "skip": 0, "err": 0, "pages": 0}
        seen: set[str] = set()
        stopped = False
        try:
            log("stdout", "=== Confluence Sync Started ===")
            log("stdout", f"SYNC_ROOTS: {len(roots)} root(s)")
            self.api = self._pick_api(roots[0]["id"], log)
            for r in roots:
                if stop.is_set():
                    stopped = True
                    break
                stopped = self._sync_root(r, totals, seen, stop, log) or stopped
                if stopped:
                    break
            log("stdout", "=== Sync Complete ===" if not stopped else "=== Sync Stopped ===")
            log("stdout", f"SUMMARY: NEW:{totals['new']} UPD:{totals['upd']} SKIP:{totals['skip']} ERR:{totals['err']} TOTAL:{totals['pages']}")
            orphans = [] if (stopped or totals["err"]) else self.find_orphans(seen)
            result = "stopped" if stopped else ("errors" if totals["err"] else "ok")
            patch = {"running": False, "phase": "done", "lastResult": {**totals, "result": result}, "orphans": orphans,
                     "heartbeat": _now()}
            if not stopped:
                patch["lastSyncAt"] = _now()
            self.files.write_state(**patch)
            return {**totals, "result": result, "orphans": len(orphans)}
        except Exception as e:  # noqa: BLE001
            self.files.log("stderr", f"Fatal: {e}")
            self.files.write_state(running=False, phase="done", lastResult={**totals, "result": "failed", "error": str(e)[:200]})
            raise

    def _sync_root(self, root: dict, totals: dict, seen: set, stop: threading.Event, log) -> bool:
        self._base = totals
        folder = root["folder"]
        out_dir = self.out_root if folder == "." else os.path.join(self.out_root, folder)
        label = self.s.sync_output_dir if folder == "." else f"{self.s.sync_output_dir}/{folder}"
        skip = {t.lower() for t in root.get("skip", [])}
        if skip:
            log("stdout", f"Excluding {len(skip)} subfolder(s): {', '.join(root['skip'])}")
        log("stdout", f'Fetching pages under "{label}" (root {root["id"]})...')
        self.files.write_state(phase="discovering", root=label)
        descendants = self._discover(root["id"], skip, log)
        by_id = {p["id"]: p for p in descendants}
        pages = [p for p in descendants if p.get("status", "current") == "current"]
        rp = self.api.head(root["id"])
        if rp["status"] == "current":
            pages.insert(0, {"id": root["id"], "title": rp["title"], "parentId": None})
        total = len(pages)
        log("stdout", f"Found {total} pages\n")
        self.files.write_state(phase="syncing", total=total, current=0)
        new = upd = skipped = err = 0
        for i, page in enumerate(pages):
            if stop.is_set():
                log("stdout", "Stopped by user.")
                self._add(totals, new, upd, skipped, err, i)
                return True
            parts, cur = [], by_id.get(page.get("parentId"))
            while cur and cur["id"] != root["id"]:
                parts.insert(0, sanitize(cur["title"]))
                cur = by_id.get(cur.get("parentId"))
            page_dir = os.path.join(out_dir, *parts) if parts else out_dir
            file_path = os.path.join(page_dir, sanitize(page["title"]) + ".md")
            seen.add(os.path.abspath(file_path))
            try:
                local = self._local_meta(file_path)
                head = self.api.head(page["id"])
                if local and local.get("version") == str(head["number"]):
                    skipped += 1
                    self._progress(i + 1, total, new, upd, skipped, err, None, log)
                    continue
                remote = self.api.full(page["id"])
                os.makedirs(page_dir, exist_ok=True)
                img_map, file_map = self._attachments(page["id"], sanitize(page["title"]), page_dir, log)
                html = replace_confluence_links(replace_attachment_links(replace_image_refs(remote["html"], img_map), file_map))
                md = html_to_md(html)
                with open(file_path, "w", encoding="utf-8") as f:
                    f.write(f"<!-- confluence-metadata\npage-id: {page['id']}\nlast-updated: {remote['when']}\nversion: {remote['number']}\n-->\n\n"
                            f"# {remote['title'] or page['title']}\n\n{md}\n")
                if local:
                    upd += 1
                    log("stdout", f"Ã¢â€ â€˜ UPD: {page['title']}")
                else:
                    new += 1
                    log("stdout", f"+ NEW: {page['title']}")
                self._progress(i + 1, total, new, upd, skipped, err, page["title"], log)
            except AppError as e:
                err += 1
                log("stderr", f"  ERROR: {page['title']} - {e.code}: {e.message}")
            if (i + 1) % 5 == 0:
                self.files.write_state(current=i + 1, new=totals["new"] + new, upd=totals["upd"] + upd,
                                       skip=totals["skip"] + skipped, err=totals["err"] + err)
        log("stdout", f'\n--- "{label}" done: NEW:{new} UPD:{upd} SKIP:{skipped} ERR:{err} TOTAL:{total} ---\n')
        self._add(totals, new, upd, skipped, err, total)
        self.files.write_state(current=total, new=totals["new"], upd=totals["upd"], skip=totals["skip"], err=totals["err"])
        return False

    @staticmethod
    def _add(totals: dict, new: int, upd: int, skipped: int, err: int, pages: int) -> None:
        totals["new"] += new
        totals["upd"] += upd
        totals["skip"] += skipped
        totals["err"] += err
        totals["pages"] += pages

    def _progress(self, cur, total, new, upd, skip, err, title, log) -> None:
        line = progress_line(cur, total, new, upd, skip, err, title)
        if line:
            log("progress" if title is None else "stdout", line)
        base = getattr(self, "_base", {"new": 0, "upd": 0, "skip": 0, "err": 0})
        self.files.write_state(current=cur, new=base["new"] + new, upd=base["upd"] + upd, skip=base["skip"] + skip,
                               err=base["err"] + err)

    @staticmethod
    def _local_meta(path: str) -> dict | None:
        if not os.path.exists(path):
            return None
        with open(path, encoding="utf-8", errors="replace") as f:
            return parse_meta(f.read()) or {"exists": "1"}

    # orphans ---------------------------------------------------------------------
    def find_orphans(self, seen: set[str]) -> list[str]:
        """Synced files (they carry a page-id header) that no longer exist in Confluence. Hand-placed files are never listed."""
        out = []
        for d, dirs, files in os.walk(self.out_root):
            dirs[:] = [x for x in dirs if not x.endswith(".attachments")]
            for f in files:
                p = os.path.abspath(os.path.join(d, f))
                if f.endswith(".md") and p not in seen:
                    try:
                        with open(p, encoding="utf-8", errors="replace") as fh:
                            if parse_meta(fh.read()).get("page-id"):
                                out.append(os.path.relpath(p, self.base).replace("\\", "/"))
                    except OSError:
                        pass
        return out

    def prune(self, rels: list[str]) -> int:
        n = 0
        for rel in rels:
            p = os.path.abspath(os.path.join(self.base, rel))
            if not p.startswith(self.out_root + os.sep) or not p.endswith(".md"):
                continue
            att = p[:-3].replace(" ", "_") + ".attachments"
            for target in (p, att):
                if os.path.isdir(target):
                    shutil.rmtree(target, ignore_errors=True)
                elif os.path.isfile(target):
                    os.remove(target)
                    n += 1
        st = self.files.read_state()
        self.files.write_state(orphans=[o for o in st.get("orphans", []) if o not in rels])
        return n


# ---- background control (used by the custom MCP and by a cycle that chose "sync first") ---------------------
def start_background(sync: ConfluenceSync, only: list[str] | None = None) -> dict:
    sync.roots()  # validate before starting a thread
    if sync.files.is_running():
        raise AppError("SYNC_RUNNING", "A sync is already running", status_code=409)
    stop = threading.Event()
    _STOPS[sync.base] = stop

    def job():
        try:
            sync.run(stop, only)
        except Exception:  # noqa: BLE001  (the error is already in the log and state file)
            pass
    threading.Thread(target=job, daemon=True, name="confluence-sync").start()
    return {"status": "started"}


def request_stop(s: Settings) -> dict:
    ev = _STOPS.get(os.path.abspath(s.requirement_dir))
    if ev:
        ev.set()
        return {"status": "stopping"}
    return {"status": "not running here"}
