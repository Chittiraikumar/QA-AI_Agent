"""Convert Jira ADF and Confluence storage format to plain text, in code (no LLM)."""
import re

from bs4 import BeautifulSoup, NavigableString, Tag

_PAGE_ID_RES = [re.compile(r"/pages/(\d+)"), re.compile(r"[?&]pageId=(\d+)")]


def find_page_ids(text: str) -> list[str]:
    ids: list[str] = []
    for rx in _PAGE_ID_RES:
        for m in rx.finditer(text or ""):
            if m.group(1) not in ids:
                ids.append(m.group(1))
    return ids


def adf_to_text(node) -> str:
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    out: list[str] = []

    def walk(n, ctx: dict) -> None:
        t = n.get("type")
        kids = n.get("content", [])
        if t == "text":
            txt = n.get("text", "")
            for m in n.get("marks", []):
                if m.get("type") == "link":
                    href = m.get("attrs", {}).get("href", "")
                    if href and href != txt:
                        txt = f"{txt} ({href})"
            out.append(txt)
        elif t == "hardBreak":
            out.append("\n")
        elif t in ("paragraph", "blockquote", "panel"):
            for k in kids:
                walk(k, ctx)
            out.append("\n")
        elif t == "heading":
            out.append("#" * n.get("attrs", {}).get("level", 1) + " ")
            for k in kids:
                walk(k, ctx)
            out.append("\n")
        elif t in ("bulletList", "orderedList"):
            for i, li in enumerate(kids, 1):
                out.append(("- " if t == "bulletList" else f"{i}. "))
                for k in li.get("content", []):
                    walk(k, ctx)
        elif t == "codeBlock":
            out.append("```\n")
            for k in kids:
                walk(k, ctx)
            out.append("\n```\n")
        elif t == "table":
            for row in kids:
                cells = []
                for cell in row.get("content", []):
                    sub: list[str] = []
                    saved = out[:]
                    out.clear()
                    for k in cell.get("content", []):
                        walk(k, ctx)
                    sub.append("".join(out).strip().replace("\n", " "))
                    out[:] = saved
                    cells.append(sub[0])
                out.append("| " + " | ".join(cells) + " |\n")
        elif t == "mention":
            out.append("@" + n.get("attrs", {}).get("text", "user").lstrip("@"))
        elif t == "inlineCard":
            out.append(n.get("attrs", {}).get("url", ""))
        elif t in ("media", "mediaInline"):
            out.append(f"[attachment: {n.get('attrs', {}).get('alt') or n.get('attrs', {}).get('id', '')}]")
        elif t == "emoji":
            out.append(n.get("attrs", {}).get("text", ""))
        else:
            for k in kids:
                walk(k, ctx)

    walk(node, {})
    text = "".join(out)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def storage_to_text(html: str) -> str:
    """Confluence storage XHTML to readable text. Images become [image: name]."""
    soup = BeautifulSoup(html or "", "html.parser")
    out: list[str] = []

    def walk(el) -> None:
        if isinstance(el, NavigableString):
            s = str(el)
            if s.strip():
                out.append(re.sub(r"\s+", " ", s))
            return
        if not isinstance(el, Tag):
            return
        n = el.name
        if n in ("h1", "h2", "h3", "h4", "h5", "h6"):
            out.append("\n" + "#" * int(n[1]) + " ")
            for c in el.children:
                walk(c)
            out.append("\n")
        elif n in ("p", "div", "br"):
            for c in el.children:
                walk(c)
            out.append("\n")
        elif n == "li":
            out.append("- ")
            for c in el.children:
                walk(c)
            out.append("\n")
        elif n == "tr":
            cells = []
            for td in el.find_all(["td", "th"], recursive=False):
                cells.append(re.sub(r"\s+", " ", td.get_text(" ", strip=True)))
            out.append("| " + " | ".join(cells) + " |\n")
        elif n in ("table", "tbody", "thead", "ul", "ol"):
            for c in el.children:
                walk(c)
        elif n == "ac:image":
            att = el.find("ri:attachment")
            out.append(f"[image: {att.get('ri:filename', '') if att else 'external'}]")
        elif n == "ac:structured-macro":
            name = el.get("ac:name", "")
            body = el.find("ac:rich-text-body") or el.find("ac:plain-text-body")
            if name in ("code", "noformat"):
                out.append("\n```\n" + (body.get_text() if body else "") + "\n```\n")
            else:
                out.append(f"\n[{name}] ")
                if body:
                    for c in body.children:
                        walk(c)
                out.append("\n")
        elif n == "ac:link":
            page = el.find("ri:page")
            out.append(f"[page: {page.get('ri:content-title', '')}]" if page else el.get_text(" ", strip=True))
        elif n == "a":
            txt = el.get_text(" ", strip=True)
            href = el.get("href", "")
            out.append(f"{txt} ({href})" if href and href != txt else txt)
        else:
            for c in el.children:
                walk(c)

    for c in soup.children:
        walk(c)
    return re.sub(r"\n{3,}", "\n\n", "".join(out)).strip()
