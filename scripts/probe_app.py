"""Developer probe for the test application (read-only). Runs inside the api container:
    Get-Content scripts\\probe_app.py | docker compose exec -T api python - <step> [<step> ...]
Steps: menu:<icon>:<name>  click:<label>  first:<label>  type:<label>=<text>  wait:<sec>  show  showall
Only navigation, search and opening screens. Never clicks data-changing controls."""
import asyncio
import re
import sys

from app.agents import explorer
from app.config import get_settings
from app.mcp.client import mcp_session

s = get_settings()
RISKY = explorer._RISKY


def ref(sn, label, first=True):
    m = re.search(r'- \w+ "' + re.escape(label) + r'"[^\n]*\[ref=((?:f\d+)?e\d+)\]', sn)
    return m.group(1) if m else None


async def wait_snap(pw, pred=lambda x: True, n=10):
    sn = ""
    for _ in range(n):
        await pw.call("browser_wait_for", {"time": 2})
        sn = await pw.call("browser_snapshot", {})
        if pred(sn):
            break
    return sn


def masked(t):
    return t.replace(s.app_password, "***").replace(s.app_username, "<user>")


async def main(steps):
    async with mcp_session(s.playwright_mcp_url) as pw:
        await pw.call("browser_navigate", {"url": s.app_url})
        sn = await wait_snap(pw, lambda x: 'textbox "User Name"' in x)
        for lab, val in (("User Name", s.app_username), ("Password", s.app_password)):
            await pw.call("browser_type", {"element": lab, "target": ref(sn, lab), "text": val})
        await pw.call("browser_click", {"element": "Login", "target": ref(sn, "Login")})
        await wait_snap(pw, lambda x: "/login" not in x[:300])
        home = s.app_url.rstrip("/") + "/app/asm/dashboard"
        for st in steps:
            kind, _, arg = st.partition(":")
            if kind == "menu":
                icon, _, name = arg.partition(":")
                await explorer.open_menu(pw, home, {"icon": int(icon), "name": name, "group": ""})
                sn = await wait_snap(pw, lambda x: len(x) > 3000)
            elif kind in ("click", "first"):
                if RISKY.search(arg):
                    print("REFUSED risky click", arg); return
                sn = await pw.call("browser_snapshot", {})
                r = ref(sn, arg)
                if not r:
                    print("NOT FOUND:", arg); print(masked(explorer.compact_snapshot(sn, 6000))); return
                await pw.call("browser_click", {"element": arg, "target": r})
                sn = await wait_snap(pw, n=3)
            elif kind == "row":   # click the first gridcell of data row N (1-based)
                sn = await pw.call("browser_snapshot", {})
                cells = re.findall(r'- gridcell "([^"]+)" \[ref=((?:f\d+)?e\d+)\]', sn)
                n = int(arg or 1)
                if len(cells) < n:
                    print("NO ROWS"); return
                print("ROW CELL", cells[n - 1][0])
                await pw.call("browser_click", {"element": cells[n - 1][0], "target": cells[n - 1][1]})
                sn = await wait_snap(pw, n=2)
            elif kind == "type":
                lab, _, text = arg.partition("=")
                sn = await pw.call("browser_snapshot", {})
                await pw.call("browser_type", {"element": lab, "target": ref(sn, lab), "text": text})
            elif kind == "wait":
                await pw.call("browser_wait_for", {"time": int(arg or 2)})
            elif kind in ("show", "showall"):
                sn = await pw.call("browser_snapshot", {})
                print(masked(explorer.compact_snapshot(sn, 60000 if kind == "showall" else 9000)))
            print(f"[done] {st}")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1:]))
