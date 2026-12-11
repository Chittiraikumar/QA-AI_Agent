"""Requirement folder reader. The folder is filled by the Confluence sync (same layout as do-sync.js) or by hand.

No LLM and no database: files are read from disk, scored in memory, cached by modification time.
"""
import json
import math
import os
import re
import threading
from datetime import datetime, timezone

from app.atlassian.attachments import extract_text
from app.config import Settings
from app.errors import AppError

_META = re.compile(r"<!--\s*confluence-metadata\s*\n([\s\S]*?)-->")
_WORD = re.compile(r"[a-z0-9_]{3,}")
_PHRASE = re.compile(r"\b[A-Z][a-z]+(?:\s+(?:of|on|for|and|to|the|by|in)\s+|\s+)[A-Z][a-z]+(?:(?:\s+(?:of|on|for|and|to|the|by|in)\s+|\s+)[A-Z][a-z]+){0,3}")
_CONNECT = {"of", "on", "for", "and", "to", "the", "by", "in"}
_UC_ID = re.compile(r"\bUC-[A-Z]+-\d+\b")
TEXT_EXT = {".md", ".txt"}
DOC_EXT = TEXT_EXT | {".docx", ".pdf", ".xlsx", ".pptx", ".csv", ".json"}
STATE_FILE = "sync-state.json"


def parse_meta(text: str) -> dict:
    m = _META.search(text or "")
    meta: dict = {}
    if m:
        for line in m.group(1).split("\n"):
            k, _, v = line.partition(":")
            if k.strip() and v.strip():
                meta[k.strip()] = v.strip()
    return meta


def _title(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


class Kb:
    def __init__(self, s: Settings):
        self.s = s
        self.root = os.path.abspath(s.requirement_dir)
        self._cache: dict[str, dict] = {}
        self._lock = threading.Lock()

    # -- scanning -------------------------------------------------------------
    def _paths(self) -> list[str]:
        out = []
        for d, dirs, files in os.walk(self.root):
            dirs[:] = [x for x in dirs if not x.endswith(".attachments") and not x.startswith(".")]
            for f in files:
                if os.path.splitext(f)[1].lower() in DOC_EXT and f != STATE_FILE:
                    out.append(os.path.join(d, f))
        return out

    def _load(self, path: str) -> dict:
        st = os.stat(path)
        key = f"{st.st_mtime_ns}:{st.st_size}"
        with self._lock:
            hit = self._cache.get(path)
            if hit and hit["sig"] == key:
                return hit
        ext = os.path.splitext(path)[1].lower()
        if ext in TEXT_EXT:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        else:
            with open(path, "rb") as f:
                text, _ = extract_text(os.path.basename(path), f.read())
        meta = parse_meta(text)
        rel = os.path.relpath(path, self.root).replace("\\", "/")
        title = _title(text, os.path.splitext(os.path.basename(path))[0])
        body = _META.sub("", text).strip()
        doc = {"sig": key, "path": rel, "title": title, "page_id": meta.get("page-id", ""),
               "version": int(meta["version"]) if meta.get("version", "").isdigit() else 0,
               "last_updated": meta.get("last-updated", ""), "mtime": st.st_mtime, "text": body,
               "tokens": _WORD.findall((title + " " + title + " " + body).lower())}
        with self._lock:
            self._cache[path] = doc
        return doc

    def docs(self) -> list[dict]:
        if not os.path.isdir(self.root):
            return []
        out = []
        for p in self._paths():
            try:
                out.append(self._load(p))
            except OSError:
                continue
        return out

    # -- status ---------------------------------------------------------------
    def state(self) -> dict:
        try:
            with open(os.path.join(self.root, STATE_FILE), encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def freshness(self) -> dict:
        """Age of the newest file or successful sync, whichever is newer."""
        paths = self._paths() if os.path.isdir(self.root) else []
        newest = max((os.path.getmtime(p) for p in paths), default=0.0)
        last_sync = self.state().get("lastSyncAt")
        sync_ts = 0.0
        if last_sync:
            try:
                sync_ts = datetime.fromisoformat(last_sync.replace("Z", "+00:00")).timestamp()
            except ValueError:
                pass
        latest = max(newest, sync_ts)
        age_h = (datetime.now(timezone.utc).timestamp() - latest) / 3600 if latest else None
        stale = (not paths) or age_h is None or age_h > self.s.req_max_age_hours
        return {"file_count": len(paths), "newest_file": datetime.fromtimestamp(newest, timezone.utc).isoformat() if newest else None,
                "last_sync_at": last_sync, "age_hours": round(age_h, 1) if age_h is not None else None,
                "max_age_hours": self.s.req_max_age_hours, "stale": stale, "empty": not paths}

    # -- lookup ----------------------------------------------------------------
    def by_page_id(self, page_id: str) -> dict | None:
        for d in self.docs():
            if d["page_id"] == str(page_id):
                return d
        return None

    def excerpt(self, rel_path: str, terms: list[str], max_chars: int = 4000) -> str:
        """Head of the page plus the paragraphs that mention the given screen names, so a long page is not cut blindly."""
        full = os.path.join(self.root, rel_path)
        if not os.path.abspath(full).startswith(self.root) or not os.path.isfile(full):
            raise AppError("NOT_FOUND", "file not in the Requirement folder", status_code=404)
        text = self._load(full)["text"]
        if len(text) <= max_chars or not terms:
            return text[:max_chars]
        low = [t.lower() for t in terms]
        parts = re.split(r"\n\s*\n", text)
        out, used = [text[:700]], 700
        for p in parts[1:]:
            if used >= max_chars:
                break
            if any(t in p.lower() for t in low) and p[:200] not in out[0]:
                out.append(p[: max_chars - used])
                used += len(out[-1])
        return "\n\n".join(out)
    def search_phrases(self, text: str, k: int = 4, exclude: set[str] | None = None) -> list[dict]:
        """Rank documents by the screen / feature names and UC ids that appear in the ticket text.
        A phrase such as 'Transaction History' that is rare in the corpus is a strong signal; a common one is not."""
        docs = [d for d in self.docs() if d["path"] not in (exclude or set())]
        if not docs or not text:
            return []
        phrases: set[str] = set()
        for m in _PHRASE.findall(text):  # 'Transaction History Transaction Reference' also yields 'transaction history'
            w = m.split()
            for a in range(len(w)):
                for b in range(a + 2, min(len(w), a + 4) + 1):
                    p = " ".join(w[a:b]).lower()
                    if len(p) > 8 and w[a].lower() not in _CONNECT and w[b - 1].lower() not in _CONNECT:
                        phrases.add(p)
        ucs = {u.lower() for u in _UC_ID.findall(text)}
        n = len(docs)
        lowered = [(d, d["text"].lower(), d["title"].lower(), d["path"].lower()) for d in docs]
        scored: dict[str, float] = {}
        hits: dict[str, list[str]] = {}
        for p in phrases:
            having = [(d, ti) for d, body, ti, _ in lowered if p in body or p in ti]
            if not having or len(having) > max(8, n // 4):
                continue
            w = math.log(n / len(having)) + 1
            for d, ti in having:
                scored[d["path"]] = scored.get(d["path"], 0) + w * (3 if p in ti else 1)
                hits.setdefault(d["path"], []).append(p)
        for u in ucs:
            for d, body, ti, pa in lowered:
                if u in ti or u in pa:
                    scored[d["path"]] = scored.get(d["path"], 0) + 12
                    hits.setdefault(d["path"], []).append(u.upper())
        by_path = {d["path"]: d for d in docs}
        out = []
        for path, sc in sorted(scored.items(), key=lambda x: -x[1])[:k]:
            out.append({**by_path[path], "score": round(sc, 3), "matched": hits[path][:6]})
        return out
    def search(self, query: str, k: int = 3, exclude: set[str] | None = None) -> list[dict]:
        docs = [d for d in self.docs() if d["path"] not in (exclude or set())]
        q = set(_WORD.findall((query or "").lower()))
        if not docs or not q:
            return []
        n = len(docs)
        df: dict[str, int] = {}
        for d in docs:
            for t in set(d["tokens"]) & q:
                df[t] = df.get(t, 0) + 1
        scored = []
        for d in docs:
            if not d["tokens"]:
                continue
            counts: dict[str, int] = {}
            for t in d["tokens"]:
                if t in q:
                    counts[t] = counts.get(t, 0) + 1
            score = sum((c / math.sqrt(len(d["tokens"]))) * math.log(1 + n / df[t]) for t, c in counts.items())
            if score > 0:
                scored.append((score, d))
        scored.sort(key=lambda x: -x[0])
        return [{**d, "score": round(s, 4)} for s, d in scored[:k]]

    def read(self, rel: str, max_chars: int = 60000) -> dict:
        p = os.path.abspath(os.path.join(self.root, rel))
        if not p.startswith(self.root + os.sep) or not os.path.isfile(p):
            raise AppError("NOT_FOUND", "requirement file not found", status_code=404)
        d = self._load(p)
        return {"path": d["path"], "title": d["title"], "page_id": d["page_id"], "version": d["version"],
                "text": d["text"][:max_chars], "truncated": len(d["text"]) > max_chars}

    def tree_summary(self) -> list[dict]:
        """Top-level folders with file counts, for the UI."""
        counts: dict[str, int] = {}
        for d in self.docs():
            top = d["path"].split("/")[0] if "/" in d["path"] else "."
            counts[top] = counts.get(top, 0) + 1
        return [{"folder": k, "files": v} for k, v in sorted(counts.items())]
