"""App Explorer: looks at the running test application through Playwright MCP before scenarios are designed.

- Stored flows (FLOW-login ...) are replayed by code, without the LLM.
- The LLM (light model) only reads a snapshot to plan navigation for a screen it has not seen.
- Credentials come from .env, appear only as {{APP_USERNAME}} / {{APP_PASSWORD}} in prompts and stored steps.
- Read-only: only the tools below, domains limited to the app, typing/selecting only for login or search.
NOTE: written against Playwright MCP tool names; verify against your Playwright MCP version.
"""
import asyncio
import json
import os
import html
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from sqlalchemy import select

from app import store
from app.agents.common import Ctx, JSON_ONLY, clip, dumps, header
from app.db.models import AppFlow
from app.db.session import session_scope
from app.errors import AppError
from app.schemas.llm import LoginPlan, NavPlan

VERSION = "explorer-v1"
NAV_TOOLS = {"browser_navigate", "browser_snapshot", "browser_click", "browser_navigate_back", "browser_wait_for",
             "browser_hover", "browser_tabs"}
INPUT_TOOLS = {"browser_type", "browser_fill_form", "browser_select_option", "browser_press_key"}
MAX_ITER = 8
SETTLE_TRIES = 6
# Read-only guard: never click controls that change data, whatever the model asks for.
_RISKY = re.compile(r"\b(delete|remove|save|submit|create|add new|approve|reject|confirm|import|upload|send|post|"
                    r"close count|finali[sz]e|publish|clear all|reset|logout|log out|sign out)\b", re.I)
_SEARCHY = re.compile(r"search|filter|find|sku|part|code|name|number|\bid\b|ndc|caterer|station|supplier|keyword", re.I)
_LOGIN_FIELDS = re.compile(r"textbox ""(user ?name|password|email)", re.I)


def _domains(ctx: Ctx) -> set[str]:
    extra = {d.strip() for d in ctx.s.app_allowed_domains.split(",") if d.strip()}
    return extra | {urlparse(ctx.s.app_url).netloc}


def _fill(args: dict, ctx: Ctx) -> dict:
    out = {}
    args = dict(args)
    if "ref" in args and "target" not in args:  # the LLM may say "ref"; Playwright MCP calls it "target"
        args["target"] = args.pop("ref")
    for k, v in args.items():
        if isinstance(v, str):
            v = v.replace("{{APP_USERNAME}}", ctx.s.app_username).replace("{{APP_PASSWORD}}", ctx.s.app_password)
        out[k] = v
    return out


def action_allowed(tool: str, args: dict, purpose: str, ctx: Ctx) -> tuple[bool, str]:
    if tool == "browser_navigate":
        host = urlparse(str(args.get("url", ""))).netloc
        if host not in _domains(ctx):
            return False, f"domain {host} is not allowed"
        return True, ""
    if tool == "browser_click" and purpose != "login" and _RISKY.search(str(args.get("element", ""))):
        return False, f"click on '{args.get('element')}' looks like a data-changing control (read-only run)"
    if tool in NAV_TOOLS:
        return True, ""
    if tool in INPUT_TOOLS:
        allowed = store.get_setting_all()["allowed_submits"]
        if purpose == "login" and "login" in allowed:
            return True, ""
        if purpose != "login" and "search" in allowed and _SEARCHY.search(str(args.get("element", ""))):
            return True, ""
        return False, f"input/submit not allowed for '{purpose}' on '{args.get('element', '')}'"
    return False, f"tool {tool} is not allowed"


# ---- snapshot compaction (code) ---------------------------------------------------------------
_NAMED = re.compile(r'"[^"]+"|\]: \S|: "\S')
_ROLE = re.compile(r"^\s*- (button|link|textbox|combobox|checkbox|radio|tab|menuitem|option|heading|gridcell|cell|columnheader|"
                   r"row|rowgroup|grid|table|dialog|alert|status|listitem|iframe|searchbox|spinbutton|switch)\b")
GRID_ROWS = 3


def compact_snapshot(snap: str, max_chars: int = 14000) -> str:
    """Keep what a person would read or click; drop layout-only nodes and /url lines; show only the first rows of a grid."""
    out: list[str] = []
    skip_indent: int | None = None
    rows_seen: dict[int, int] = {}
    hidden: dict[int, int] = {}
    for line in (snap or "").splitlines():
        if line.lstrip().startswith("- /url:"):
            continue
        ind = len(line) - len(line.lstrip())
        if skip_indent is not None:
            if ind > skip_indent:
                continue
            skip_indent = None
        if re.match(r"^\s*- row\b", line):
            n = rows_seen.get(ind, 0) + 1
            rows_seen[ind] = n
            if n > GRID_ROWS + 1:            # header row + GRID_ROWS data rows
                hidden[ind] = hidden.get(ind, 0) + 1
                skip_indent = ind
                continue
        else:
            for k in [k for k in rows_seen if k > ind]:
                if hidden.get(k):
                    out.append(" " * k + f"- ({hidden[k]} more rows not shown)")
                rows_seen.pop(k, None)
                hidden.pop(k, None)
        keep = (not line.lstrip().startswith("- ") or _ROLE.match(line) or _NAMED.search(line)
                or "[cursor=pointer]" in line or line.startswith(("###", "- Page")))
        if keep:
            out.append(line)
    for k, v in hidden.items():
        if v:
            out.append(" " * k + f"- ({v} more rows not shown)")
    text = "\n".join(out)
    return text if len(text) <= max_chars else text[:max_chars] + "\n- (snapshot cut)"


def find_ref(snap: str, label: str) -> str | None:
    """Find an element again by its visible label after its ref went stale."""
    label = (label or "").strip().strip("'\"")
    if not label:
        return None
    m = re.search(r'- \w+ "' + re.escape(label) + r'"[^\n]*\[ref=((?:f\d+)?e\d+)\]', snap)
    return m.group(1) if m else None


# ---- application menu (code, no LLM) ----------------------------------------------------------
_ICON = re.compile(r'- generic \[ref=((?:f\d+)?e\d+)\] \[cursor=pointer\]\n')
_MENU_LINK = re.compile(r'link "([^"]+)" \[ref=((?:f\d+)?e\d+)\]')
_MENU_GROUP = re.compile(r'listitem \[ref=(?:f\d+)?e\d+\]: ([^\n]+)')


async def _icons(pw) -> tuple[str, list[str]]:
    snap = ""
    for _ in range(10):
        await pw.call("browser_wait_for", {"time": 2})
        snap = await pw.call("browser_snapshot", {})
        icons = _ICON.findall(snap)
        if len(icons) >= 2:
            return snap, icons[:6]
    return snap, []


async def crawl_menu(pw, home: str) -> list[dict]:
    """Open each side-navigation icon from a fresh page and list the menu entries behind it."""
    entries: list[dict] = []
    seen: set[tuple[int, str]] = set()
    await pw.call("browser_navigate", {"url": home})
    _, icons = await _icons(pw)
    for i in range(1, len(icons) + 1):
        await pw.call("browser_navigate", {"url": home})
        _, cur = await _icons(pw)
        if len(cur) < i:
            continue
        try:
            await pw.call("browser_click", {"element": f"side navigation icon {i}", "target": cur[i - 1]})
            await pw.call("browser_wait_for", {"time": 2})
            snap = await pw.call("browser_snapshot", {})
        except Exception:  # noqa: BLE001
            continue
        group = ""
        for line in snap.splitlines():
            g = _MENU_GROUP.search(line)
            if g and '"' not in g.group(1):
                group = g.group(1).strip()
            m = _MENU_LINK.search(line)
            if m and (i, m.group(1)) not in seen and not m.group(1).lower().startswith(("click here", "release notes")):
                seen.add((i, m.group(1)))
                entries.append({"icon": i, "group": group, "name": m.group(1)})
    return entries


def _menu(app: str) -> list[dict]:
    with session_scope() as s:
        f = s.scalar(select(AppFlow).where(AppFlow.app == app, AppFlow.name == "_menu"))
        return list(f.screens) if f else []


def _save_menu(app: str, entries: list[dict]) -> None:
    with session_scope() as s:
        f = s.scalar(select(AppFlow).where(AppFlow.app == app, AppFlow.name == "_menu"))
        if f:
            f.screens, f.last_verified = entries, datetime.now(timezone.utc)
        else:
            s.add(AppFlow(app=app, name="_menu", steps=[], screens=entries))


async def open_menu(pw, home: str, entry: dict) -> None:
    await pw.call("browser_navigate", {"url": home})
    _, icons = await _icons(pw)
    if len(icons) < entry["icon"]:
        raise RuntimeError("side navigation did not load")
    await pw.call("browser_click", {"element": f"side navigation icon {entry['icon']}", "target": icons[entry["icon"] - 1]})
    snap = ""
    for _ in range(4):
        await pw.call("browser_wait_for", {"time": 1})
        snap = await pw.call("browser_snapshot", {})
        r = find_ref(snap, entry["name"])
        if r:
            await pw.call("browser_click", {"element": entry["name"], "target": r})
            await pw.call("browser_wait_for", {"time": 2})
            return
    raise RuntimeError(f"menu entry '{entry['name']}' not found")


def _menu_text(entries: list[dict]) -> str:
    lines, last = [], None
    for e in entries:
        head = f"icon {e['icon']}" + (f" / {e['group']}" if e["group"] else "")
        if head != last:
            lines.append(f"[{head}]")
            last = head
        lines.append(f"  {e['name']}")
    return "\n".join(lines)

# ---- recorded flows (code replays them by label, no LLM) -----------------------------------
def load_seed_flows(path: str) -> list[dict]:
    try:
        with open(path, encoding="utf-8") as f:
            return [x for x in json.load(f).get("flows", []) if x.get("name") and x.get("steps")]
    except (OSError, ValueError):
        return []


def _recorded(app: str, seed_path: str) -> list[dict]:
    """Seed flows from the file, overridden by flows the explorer recorded or marked STALE in the database."""
    by_name = {f["name"]: {**f, "status": "OK", "origin": "seed"} for f in load_seed_flows(seed_path)}
    with session_scope() as s:
        for f in s.scalars(select(AppFlow).where(AppFlow.app == app, AppFlow.name.like("screen:%"))):
            meta = (f.screens or [{}])[0]
            by_name[f.name[7:]] = {"name": f.name[7:], "steps": f.steps, "signal": meta.get("signal", ""),
                                   "aliases": meta.get("aliases", []), "status": f.status, "origin": "recorded"}
    return list(by_name.values())


def _save_screen_flow(app: str, flow: dict, status: str) -> None:
    _save_flow(app, "screen:" + flow["name"], flow["steps"], status, flow.get("signal", ""))
    with session_scope() as s:
        f = s.scalar(select(AppFlow).where(AppFlow.app == app, AppFlow.name == "screen:" + flow["name"]))
        if f:
            f.screens = [{"signal": flow.get("signal", ""), "aliases": flow.get("aliases", [])}]


def pick_flow(target: str, flows: list[dict]) -> dict | None:
    best, score = None, 0.0
    want = _tokens(target)
    for f in flows:
        if f.get("status") == "STALE":
            continue
        names = [f["name"]] + list(f.get("aliases", []))
        for n in names:
            have = _tokens(n)
            if not have:
                continue
            hit = sum(1 for w in have if w in want)
            sc = hit / len(have) + (0.01 * len(have))  # all words of the alias present; longer aliases win ties
            if hit == len(have) and sc > score:
                best, score = f, sc
    return best


async def replay(pw, base: str, steps: list[dict]) -> list[str]:
    """Run recorded steps by visible label. Returns the steps as words for test cases. Raises when a label is missing."""
    said: list[str] = []
    for st in steps:
        op = st.get("op")
        if op == "open":
            await pw.call("browser_navigate", {"url": base.rstrip("/") + st["path"]})
            await pw.call("browser_wait_for", {"time": 3})
        elif op == "menu":
            await open_menu(pw, base.rstrip("/") + st.get("home", ""), {"icon": st["icon"], "name": st["name"], "group": ""})
            said.append(f"Open the side menu (icon {st['icon']}) and click '{st['name']}'")
        elif op in ("click", "type", "pick"):
            label = st["label"]
            r = None
            for _ in range(5):
                snap = await pw.call("browser_snapshot", {})
                if op == "pick":
                    m = re.search(r'- option "(' + re.escape(label) + r'[^"]*)"[^\n]*\[ref=((?:f\d+)?e\d+)\]', snap)
                    r, label = (m.group(2), m.group(1)) if m else (None, label)
                else:
                    r = find_ref(snap, label)
                if r:
                    break
                await pw.call("browser_wait_for", {"time": 2})
            if not r:
                raise RuntimeError(f"'{st['label']}' not found on the page")
            if op == "type":
                await pw.call("browser_type", {"element": label, "target": r, "text": st["text"]})
                said.append(f"Enter '{st['text']}' in '{label}'")
            else:
                if _RISKY.search(label):
                    raise RuntimeError(f"recorded step '{label}' looks like a data-changing control")
                await pw.call("browser_click", {"element": label, "target": r})
                said.append(f"Select '{label}'" if op == "pick" else f"Click '{label}'")
        elif op == "wait":
            await pw.call("browser_wait_for", {"time": int(st.get("seconds", 2))})
    return said


_EL = re.compile(r'- (button|link|textbox|combobox|checkbox|tab|heading|searchbox) "([^"]+)"')
_HEADER_ROW = re.compile(r'- row "([^"]+)"')


def screen_facts(snap: str) -> tuple[list[str], list[str], str]:
    """Labels, example values and a title read from a snapshot by code."""
    els: list[str] = []
    for role, name in _EL.findall(snap):
        item = f"{name} ({role})"
        if item not in els and not name.lower().startswith("click here"):
            els.append(item)
    for row in _HEADER_ROW.findall(snap):
        cols = [c.strip() for c in re.split(r"\s{2,}|\uf0de|\uf0dd", row.replace("\uf126", "")) if c.strip()]
        if len(cols) >= 3:
            item = "Columns: " + ", ".join(cols)
            if item not in els:
                els.append(item)
    vals = []
    for v in re.findall(r'- gridcell "([^"]{1,40})"', snap) + re.findall(r"\]: (Record \d+ to \d+ of \d+)", snap):
        if v not in vals:
            vals.append(v)
    m = re.search(r"- dialog[^\n]*\n\s*- generic \[ref=[^\]]+\]: ([^\n]+)", snap)
    return els[:80], vals[:10], (m.group(1).strip() if m else "")


async def _observe_by_flow(pw, ctx: Ctx, flow: dict, target: str) -> dict:
    said = await replay(pw, ctx.s.app_url, flow["steps"])
    snap = await _settle(pw, ctx, first_wait=1)
    raw = await pw.call("browser_snapshot", {})
    sig = flow.get("signal", "")
    if sig and sig.lower() not in raw.lower():
        raise RuntimeError(f"after the recorded steps '{sig}' is not visible")
    els, vals, title = screen_facts(raw)
    vals, _ = ctx.svc.masker.mask_obj(vals)
    return {"name": flow["name"], "target": target, "elements": els, "sample_values": vals,
            "notes": (f"Opens as a dialog titled '{title}'. " if title else "") + f"Observed by replaying the recorded flow ({flow.get('origin', 'seed')}).",
            "path": said, "url": _url_of(snap), "flow": flow["name"]}

def _url_of(snap: str) -> str:
    m = re.search(r"Page URL:\s*(\S+)", snap or "")
    return m.group(1) if m else ""


def logged_in(snap: str) -> bool:
    """Deterministic login check: the URL left the login page and no user name / password box is left."""
    url = _url_of(snap)
    return bool(url) and "login" not in url.lower() and not _LOGIN_FIELDS.search(snap or "")


async def _settle(pw, ctx: Ctx, first_wait: int = 1) -> str:
    """The app is a single page app: wait until the snapshot is no longer the 'Loading' splash, then mask it."""
    snap = ""
    for n in range(SETTLE_TRIES):
        await pw.call("browser_wait_for", {"time": first_wait if n == 0 else 2})
        snap = await pw.call("browser_snapshot", {})
        body = snap.split("```yaml", 1)[-1].strip()
        if len(body) > 120 and not re.search(r"\]: Loading\s*$", body, re.M):
            break
    masked, _ = ctx.svc.masker.mask(compact_snapshot(snap))
    return masked


def _label(a, ctx: Ctx) -> str:
    el = str(a.args.get("element", "") or a.args.get("url", ""))
    if a.tool == "browser_navigate":
        return f"Open {el}"
    if a.tool == "browser_click":
        return f"Click '{el}'"
    if a.tool in INPUT_TOOLS:
        txt = str(a.args.get("text", ""))
        txt = "<value>" if "{{APP_" in txt or ctx.s.app_password and ctx.s.app_password in txt else txt
        return f"Enter '{txt}' in '{el}'" if txt else f"Use '{el}'"
    return f"{a.tool} {el}".strip()


async def _run_actions(pw, actions: list, purpose: str, ctx: Ctx, errors: list, trail: list | None = None,
                       menu: dict | None = None, ops: list | None = None) -> None:
    """Run a plan up to its first page-changing action (click, menu, navigate): after that the refs are new."""
    for a in actions:
        if a.tool == "menu":
            nm = str(a.args.get("name", "")).strip().lower()
            entry = (menu or {}).get(f"{a.args.get('icon')}:{nm}") or (menu or {}).get(nm)
            if not entry:
                errors.append(f"menu entry '{a.args.get('name')}' is not in the application menu")
                break
            store.emit(ctx.cid, "tool", stage="discover", agent="app_explorer", message=f"menu {entry['name']}")
            try:
                await open_menu(pw, menu["__home__"], entry)
                if ops is not None:
                    ops.append({"op": "menu", "icon": entry["icon"], "name": entry["name"], "home": menu.get("__home_path__", "")})
                if trail is not None:
                    where = f"{entry['group']} > " if entry["group"] else ""
                    trail.append(f"Open the side menu (icon {entry['icon']}) and click '{where}{entry['name']}'")
            except Exception as e:  # noqa: BLE001
                errors.append(f"menu '{entry['name']}': {str(e)[:120]}")
            break
        ok, why = action_allowed(a.tool, a.args, purpose, ctx)
        if not ok:
            store.audit("explorer.denied", a.tool, status="denied", cycle_id=ctx.cid, detail={"why": why})
            errors.append(why)
            continue                      # a refused action did not change the page
        store.emit(ctx.cid, "tool", stage="discover", agent="app_explorer",
                   message=f"{a.tool} {a.args.get('url', a.args.get('element', ''))}")
        args = _fill(a.args, ctx)
        real_label = ""
        if ops is not None and a.tool in ("browser_click", "browser_type") and args.get("target"):
            cur = await pw.call("browser_snapshot", {})
            m = re.search(r'- \w+ "([^"]+)"[^\n]*\[ref=' + re.escape(str(args["target"])) + r'\]', cur)
            real_label = m.group(1) if m else ""
        try:
            try:
                await pw.call(a.tool, args)
            except Exception as e:  # noqa: BLE001
                if "not found in the current page snapshot" not in str(e):
                    raise
                fresh = await pw.call("browser_snapshot", {})      # stale ref: find the same label again
                r = find_ref(fresh, str(a.args.get("element", "")))
                if not r:
                    raise
                await pw.call(a.tool, {**args, "target": r})
        except Exception as e:  # noqa: BLE001  a timeout or blocked click is normal in a live app: look again
            msg = str(e).replace("### Error", "").strip().splitlines()[-1][:160] if str(e).strip() else "tool error"
            errors.append(f"{a.tool} '{a.args.get('element', '')}': {msg}")
            if trail is not None and purpose != "login":
                trail.append(f"(did not work: {_label(a, ctx)})")
            break
        if trail is not None and purpose != "login":
            trail.append(_label(a, ctx))
        if ops is not None:
            if real_label and a.tool == "browser_click":
                ops.append({"op": "click", "label": real_label})
            elif real_label and a.tool == "browser_type" and "{{APP_" not in str(a.args.get("text", "")):
                ops.append({"op": "type", "label": real_label, "text": str(a.args.get("text", ""))})
            else:
                ops.append({"op": "unreplayable", "tool": a.tool})
            ops.append({"op": "wait", "seconds": 3})
        if a.tool in ("browser_click", "browser_navigate", "browser_tabs") and purpose != "login":
            await pw.call("browser_wait_for", {"time": 1})
            break

def _flow(name: str, app: str) -> dict | None:
    with session_scope() as s:
        f = s.scalar(select(AppFlow).where(AppFlow.app == app, AppFlow.name == name))
        return {"steps": f.steps, "status": f.status, "revision": f.revision, "signal": (f.screens or [{}])[0].get("signal", "")} if f else None


def _save_flow(app: str, name: str, steps: list, status: str, signal: str = "") -> None:
    with session_scope() as s:
        f = s.scalar(select(AppFlow).where(AppFlow.app == app, AppFlow.name == name))
        if f:
            f.steps, f.status, f.revision = steps, status, f.revision + 1
            f.last_verified, f.screens = datetime.now(timezone.utc), [{"signal": signal}]
        else:
            s.add(AppFlow(app=app, name=name, steps=steps, status=status, screens=[{"signal": signal}]))


def _merge_map(app: str, screens: list[dict]) -> None:
    with session_scope() as s:
        f = s.scalar(select(AppFlow).where(AppFlow.app == app, AppFlow.name == "_map"))
        cur = {x["name"]: x for x in (f.screens if f else [])}
        for sc in screens:
            cur[sc["name"]] = sc
        if f:
            f.screens, f.last_verified = list(cur.values()), datetime.now(timezone.utc)
        else:
            s.add(AppFlow(app=app, name="_map", steps=[], screens=list(cur.values())))


_STOP = {"screen", "popup", "page", "from", "opened", "open", "view", "menu", "window", "with", "that", "this", "the", "for", "and"}


def _tokens(text: str) -> list[str]:
    seen: list[str] = []
    for w in re.findall(r"[a-z0-9]{4,}", (text or "").lower()):
        if w not in _STOP and w not in seen:
            seen.append(w)
    return seen


def matches_target(target: str, screen_name: str, elements: list[str], notes: str = "") -> bool:
    """The model may call any screen 'done'. Accept it only when the screen really looks like the one asked for."""
    want = _tokens(target)
    if not want:
        return True
    have = " ".join([screen_name, notes] + list(elements)).lower()
    return sum(1 for w in want if w in have) >= max(1, (len(want) + 1) // 2) and any(w in screen_name.lower() for w in want)


def _hints(ctx: Ctx, target: str, limit: int = 1800) -> str:
    """How the requirement documents say a user gets to this screen (menu paths, buttons), so the model need not guess."""
    fetch = store.get_output(ctx.cid, ctx.rev, "fetch") or {}
    words = _tokens(target)
    nav = re.compile(r"\b(navigat\w*|menu|click\w*|select\w*|open\w*|access\w*|launch\w*|go to|button|icon|via|search\w*)\b", re.I)
    out: list[str] = []
    used = 0
    for d in fetch.get("docs", []):
        try:
            text = html.unescape(ctx.svc.kb.excerpt(d["path"], words, 8000))
        except AppError:
            continue
        for line in text.splitlines():
            line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line).strip(" |-*")
            low = line.lower()
            if 20 < len(line) and sum(1 for w in words if w in low) >= min(2, len(words)) and nav.search(line):
                chunk = f"[{d['title'][:40]}] {line[:400]}"
                if chunk not in out:
                    out.append(chunk)
                    used += len(chunk)
                if used >= limit:
                    return "\n".join(out)
    return "\n".join(out)

def login_prompt(snapshot: str) -> str:
    return (header("explorer-login", VERSION) + "Plan the actions to sign in to this web application. Tools: "
            "browser_type {element, target, text, submit}, browser_click {element, target}. target is the ref shown in the "
            "snapshot (for example e12), element is a short description. Use the literal placeholders "
            "{{APP_USERNAME}} and {{APP_PASSWORD}} as typed text. Never invent credentials. " + JSON_ONLY +
            '\nSHAPE: {"actions":[{"tool":"browser_type","args":{"element":"Username field","target":"e5","text":"{{APP_USERNAME}}"}}],'
            '"success_signal":""}\n\n## SNAPSHOT\n' + snapshot)


def nav_prompt(target: str, snapshot: str, known: list[str], trail: list[str], hints: str = "", app_hint: str = "",
               menu_text: str = "") -> str:
    return (header("explorer-nav", VERSION) + f"Goal: observe the screen for '{target}' in a read-only way. Read the snapshot. "
            "If this screen is already visible, set done=true, give screen_name, the visible element labels (menus, buttons, "
            "fields, column headers, messages) in elements, and up to 8 real example values shown on the screen "
            "(SKU codes, IDs, order numbers, statuses) in sample_values. Otherwise give the next actions that move toward it "
            "(only the first click is run, then you see the new page): menu {name, icon} opens an entry of APPLICATION MENU by its exact "
            "name and icon number (best way to open a screen; when two icons have the same name, pick the module that fits), "
            "browser_click {element, target}, browser_navigate {url} within the app, browser_tabs {action:'select', index} "
            "when the snapshot lists another open tab or popup, or browser_type {element, target, text} ONLY into a search or "
            "filter field (use a value you can see on the screen, never invent data). target is the ref in the snapshot, "
            "for example e12; element is the visible label. Never click Save, Delete, Create, Submit, Approve, Import or "
            "anything that changes data. Menus may be icon-only: try hovering or clicking the side navigation icons. "
            + JSON_ONLY +
            '\nSHAPE: {"done":false,"screen_name":"","elements":[],"sample_values":[],"notes":"","actions":[{"tool":"browser_click",'
            '"args":{"element":"Search menu","target":"e12"}}]}\n\n## STEPS TAKEN SO FAR\n' + dumps(trail)
            + ("\n\n## APPLICATION MENU (use menu {name})\n" + menu_text if menu_text else "")
            + ("\n\n## HOW THIS APPLICATION IS LAID OUT\n" + app_hint if app_hint else "")
            + ("\n\n## DOCUMENTED NAVIGATION (from the requirement documents; menu names may differ slightly)\n" + hints if hints else "")
            + "\n\n## KNOWN SCREENS\n" + dumps(known) + "\n\n## SNAPSHOT\n" + snapshot)


async def _login(pw, ctx: Ctx, app: str, errors: list) -> tuple[bool, str]:
    flow = _flow("login", app)
    snap = ""
    if flow and flow["status"] == "OK":
        try:
            for st in flow["steps"]:
                await pw.call(st["tool"], _fill(st["args"], ctx))
                if st["tool"] == "browser_navigate":
                    await _settle(pw, ctx)
            snap = await _settle(pw, ctx)
            if logged_in(snap):
                return True, _url_of(snap)
            _save_flow(app, "login", flow["steps"], "STALE")
            errors.append("stored login flow no longer works, rediscovering")
        except Exception as e:  # noqa: BLE001
            _save_flow(app, "login", flow["steps"], "STALE")
            errors.append(f"login replay failed: {str(e)[:120]}")
    await pw.call("browser_navigate", {"url": app})
    snap = await _settle(pw, ctx)
    if logged_in(snap):  # still signed in from an earlier session
        return True, _url_of(snap)
    plan: LoginPlan = await asyncio.to_thread(
        ctx.gw.json, login_prompt(snap), LoginPlan, agent="explorer", stage="discover", cycle_id=ctx.cid,
        prompt_version=VERSION + "-login", purpose="explorer_login")
    await _run_actions(pw, plan.actions, "login", ctx, errors)
    snap = await _settle(pw, ctx, first_wait=3)
    if not logged_in(snap):
        errors.append(f"login did not leave the sign-in page (page: {_url_of(snap) or 'unknown'})")
        return False, ""
    steps = [{"tool": a.tool, "args": a.args} for a in plan.actions]
    steps.insert(0, {"tool": "browser_navigate", "args": {"url": app}})
    _save_flow(app, "login", steps, "OK")
    return True, _url_of(snap)


async def _explore(ctx: Ctx, targets: list[str], kept: list[dict] | None = None) -> dict:
    app = ctx.s.app_url
    errors: list[str] = []
    screens: list[dict] = list(kept or [])
    flows: list[dict] = []
    async with ctx.svc.playwright() as pw:
        logged, home = await _login(pw, ctx, app, errors)
        with session_scope() as s:
            f = s.scalar(select(AppFlow).where(AppFlow.app == app, AppFlow.name == "login"))
            flows.append({"name": "login", "status": f.status if f else "NONE"})
        if not logged:
            return {"screens": screens, "flows": flows, "errors": errors, "base_url": app, "targets": targets}
        known = [s["name"] for s in _flow_map(app)]
        entries = _menu(app)
        if not entries and home:
            try:
                entries = await crawl_menu(pw, home)
                if entries:
                    _save_menu(app, entries)
            except Exception as e:  # noqa: BLE001
                errors.append(f"menu crawl failed: {str(e)[:120]}")
        menu_text = _menu_text(entries)
        menu_idx: dict = {}
        for e in entries:                       # "4:search order" is exact; a bare name means its first entry
            menu_idx[f"{e['icon']}:{e['name'].lower()}"] = e
            menu_idx.setdefault(e["name"].lower(), e)
        menu_idx["__home__"] = home
        menu_idx["__home_path__"] = "/" + home.split("://", 1)[-1].split("/", 1)[-1] if home and "/" in home.split("://", 1)[-1] else ""
        recorded = _recorded(app, ctx.s.app_flows_file)
        for target in targets[:6]:
            flow = pick_flow(target, recorded)
            if flow:
                store.emit(ctx.cid, "tool", stage="discover", agent="app_explorer", message=f"replay flow {flow['name']}")
                last = ""
                for _attempt in range(2):          # one retry: the application is sometimes slow to load
                    try:
                        screens.append(await _observe_by_flow(pw, ctx, flow, target))
                        if flow.get("origin") == "recorded":
                            _save_screen_flow(app, flow, "OK")
                        last = ""
                        break
                    except Exception as e:  # noqa: BLE001
                        last = str(e)[:150]
                if not last:
                    continue
                errors.append(f"recorded flow '{flow['name']}' failed twice: {last}")
                _save_screen_flow(app, flow, "STALE")   # the screen changed: mark it, fall back to the model
            purpose = "search" if "search" in target.lower() else "navigate"
            trail: list[str] = []
            ops: list[dict] = []
            hints = _hints(ctx, target)
            if home:  # every target starts from the landing page, so the recorded path is reproducible
                await pw.call("browser_navigate", {"url": home})
            reached = False
            for _ in range(MAX_ITER):
                snap = await _settle(pw, ctx)
                nav: NavPlan = await asyncio.to_thread(
                    ctx.gw.json, nav_prompt(target, snap, known, trail, hints, ctx.s.app_nav_hint, menu_text), NavPlan, agent="explorer", stage="discover",
                    cycle_id=ctx.cid, prompt_version=VERSION + "-nav", purpose="explorer_nav")
                if nav.done and nav.screen_name and not matches_target(target, nav.screen_name, nav.elements, nav.notes):
                    trail.append(f"(did not work: '{nav.screen_name}' is not '{target}')")
                    errors.append(f"'{target}': the model reported '{nav.screen_name}', which is a different screen")
                    nav.done = False
                if nav.done and nav.screen_name:
                    vals, _ = ctx.svc.masker.mask_obj(nav.sample_values[:8])
                    screens.append({"name": nav.screen_name, "target": target, "elements": nav.elements[:60],
                                    "sample_values": vals, "notes": nav.notes,
                                    "path": [x for x in trail if not x.startswith("(did not work")],
                                    "url": _url_of(snap)})
                    reached = True
                    if ops and not any(o["op"] == "unreplayable" for o in ops):   # next time: replay by code, no LLM
                        _save_screen_flow(app, {"name": nav.screen_name, "steps": ops, "signal": "",
                                                "aliases": [target.lower()]}, "OK")
                    break
                if not nav.actions:
                    errors.append(f"'{target}': the model found no next action")
                    break
                await _run_actions(pw, nav.actions, purpose, ctx, errors, trail, menu_idx, ops)
            if not reached:
                errors.append(f"could not reach '{target}' in {MAX_ITER} steps")
    _merge_map(app, screens)
    return {"screens": screens, "flows": flows, "errors": errors, "base_url": app, "targets": targets}


def _flow_map(app: str) -> list[dict]:
    with session_scope() as s:
        f = s.scalar(select(AppFlow).where(AppFlow.app == app, AppFlow.name == "_map"))
        return list(f.screens) if f else []


def approved(ctx: Ctx) -> bool:
    """Exploration is a normal part of every cycle. With explore_auto on (default) no approval is needed."""
    if store.get_setting_all()["explore_auto"]:
        return True
    qs = [q for q in store.list_questions(cycle_id=ctx.cid, revision=ctx.rev) if q["kind"] == "approval"]
    return any(q["answer"].strip().lower().startswith("approve") for q in qs)


def _gate(ctx: Ctx, out: dict) -> None:
    """Scenarios must not be designed blind. If nothing could be observed, a human decides: retry or proceed."""
    prior = [q for q in store.list_questions(cycle_id=ctx.cid, revision=ctx.rev, stage="discover") if q["kind"] == "approval"]
    if any(q["status"] == "ANSWERED" and q["answer"].strip().lower().startswith("proceed") for q in prior):
        out["proceeded_without_observation"] = True
        return
    why = "; ".join(out["errors"][:3]) or "no screen could be reached"
    seen = [s["name"] for s in out.get("screens", [])]
    total = len(set(out.get("targets", [])[:6]))
    got = f"It observed {len(seen)} of {total} screens ({', '.join(seen)})." if seen else "It could not observe any screen."
    store.add_question(
        ctx.cycle, "discover", "app_explorer", kind="approval", role="QA",
        text=f"The App Explorer could not observe enough of the test application (attempt {len(prior) + 1}). {got} "
             f"Problems: {why}. Without it, steps and test data are written from documents only and may not match the real screens.",        why="Scenarios should be designed after seeing the real flow. Choose Retry after the application is reachable, "
            "or Proceed to design from documents only (steps will be marked ASSUMED).",
        options=["Retry exploration", "Proceed without exploration"], default="Retry exploration")


_BROWSER_LOCK = __import__("threading").Lock()   # Playwright MCP drives one shared browser


def run(ctx: Ctx) -> dict:
    if not ctx.s.app_url or not ctx.svc.playwright:
        raise AppError("EXPLORER_NOT_CONFIGURED", "APP_URL or Playwright MCP is not configured", status_code=503)
    plan = store.get_output(ctx.cid, ctx.rev, "understand") or {}
    targets = plan.get("exploration_targets", [])
    if not targets:
        return {"screens": [], "flows": [], "errors": [], "base_url": ctx.s.app_url, "targets": [],
                "note": "the requirement names no application screen to observe", "known_flows": []}
    prev = store.get_output(ctx.cid, ctx.rev, "discover") or {}
    kept = [s for s in prev.get("screens", []) if s.get("target") in targets]     # a retry only looks for what is missing
    if not _BROWSER_LOCK.acquire(timeout=1800):
        raise AppError("BROWSER_BUSY", "another exploration is using the browser", status_code=409, retryable=True)
    try:
        out = asyncio.run(_explore(ctx, [x for x in targets if x not in {s["target"] for s in kept}], kept))
    except BaseException as e:  # noqa: BLE001  MCP errors arrive wrapped in ExceptionGroup
        inner = e
        while isinstance(inner, BaseExceptionGroup) and inner.exceptions:
            inner = inner.exceptions[0]
        if isinstance(inner, AppError):
            raise inner
        out = {"screens": kept, "flows": [], "errors": [f"browser session failed: {type(inner).__name__}: {str(inner)[:200]}"],
               "base_url": ctx.s.app_url, "targets": targets}
    finally:
        _BROWSER_LOCK.release()
    all_targets = list(dict.fromkeys(targets))
    out["targets"] = all_targets
    out["known_flows"] = [f["name"] for f in out["flows"]]
    out["status"] = "ok" if len(out["screens"]) >= len(set(targets[:6])) else ("partial" if out["screens"] else "failed")
    if out["status"] != "ok":
        _gate(ctx, out)
    return out


__all__ = ["run", "approved", "action_allowed", "login_prompt", "nav_prompt", "logged_in", "re"]