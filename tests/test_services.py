import httpx
import pytest

from app.atlassian.attachments import extract_text
from app.atlassian.client import ReadOnlyHttp
from app.atlassian.convert import adf_to_text, find_page_ids, storage_to_text
from app.errors import AppError
from app.masking import Masker
from tests.conftest import write_req
from tests.fakes import BASE


def test_masking_patterns_and_secrets():
    m = Masker(["supersecretvalue"])
    t, n = m.mask("login password: hunter2 and token=abc123 key supersecretvalue Bearer abcdefghijklmnop IC-123")
    assert "hunter2" not in t and "abc123" not in t and "supersecretvalue" not in t and "abcdefghijklmnop" not in t
    assert "IC-123" in t and n >= 4


def test_client_is_read_only_and_host_locked():
    assert not any(hasattr(ReadOnlyHttp, v) for v in ("post", "put", "delete", "patch"))
    seen = []
    c = ReadOnlyHttp(BASE, "u", "t", transport=httpx.MockTransport(lambda r: (seen.append(r.method), httpx.Response(200, json={}))[1]))
    c.get_json("/rest/api/3/myself")
    assert seen == ["GET"]
    with pytest.raises(AppError) as e:
        c.get_bytes("https://evil.example.com/x")
    assert e.value.code == "ATLASSIAN_HOST_DENIED"


def test_client_error_mapping():
    def h(r):
        return httpx.Response({"/a": 401, "/b": 404, "/c": 429, "/d": 500}[r.url.path], json={})
    c = ReadOnlyHttp(BASE, "u", "t", transport=httpx.MockTransport(h), max_retries=0)
    for path, code in (("/a", "ATLASSIAN_AUTH"), ("/b", "ATLASSIAN_NOT_FOUND"), ("/c", "ATLASSIAN_RATE_LIMIT"),
                       ("/d", "ATLASSIAN_ERROR")):
        with pytest.raises(AppError) as e:
            c.get_json(path)
        assert e.value.code == code


def test_adf_and_storage_conversion():
    doc = {"type": "doc", "content": [
        {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "Title"}]},
        {"type": "bulletList", "content": [{"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "one"}]}]}]},
        {"type": "paragraph", "content": [{"type": "text", "text": "see", "marks": [{"type": "link", "attrs": {"href": "https://x/wiki/pages/12"}}]}]}]}
    t = adf_to_text(doc)
    assert "## Title" in t and "- one" in t and "https://x/wiki/pages/12" in t
    html = '<h2>H</h2><ul><li>a</li></ul><table><tr><td>x</td><td>y</td></tr></table><ac:image><ri:attachment ri:filename="p.png"/></ac:image>'
    out = storage_to_text(html)
    assert "## H" in out and "- a" in out and "| x | y |" in out and "[image: p.png]" in out
    assert find_page_ids("a /pages/123/Title b ?pageId=456") == ["123", "456"]


def test_extract_text_types():
    assert extract_text("a.csv", b"a,b\n1,2")[0] == "a | b\n1 | 2"
    assert extract_text("a.json", b'{"x":1}')[1] == "ok"
    assert extract_text("a.bin", b"\x00")[1] == "unsupported"
    assert extract_text("a.png", b"notanimage")[1] == "ocr_unavailable"


def test_preview_shows_stories_before_starting(env):
    p = env.jira.preview("ic-1")
    assert p["key"] == "IC-1" and p["type"] == "Improvement" and p["parent"]["key"] == "IC-0"
    assert [s["key"] for s in p["stories"]] == ["IC-2"] and [o["key"] for o in p["other_links"]] == ["IC-3"]
    with pytest.raises(AppError) as e:
        env.jira.preview("IC-404")
    assert e.value.code == "ATLASSIAN_NOT_FOUND"


def test_jira_bundle_reads_linked_stories_and_keeps_parent_as_context(env):
    b = env.jira.fetch_bundle("ic-1")
    assert b["cache"] == "miss" and b["ticket"]["key"] == "IC-1"
    assert "hunter2secret" not in str(b) and "abcdef123456" not in str(b)          # masked before storing
    st = b["stories"][0]
    assert st["key"] == "IC-2" and st["acceptance_criteria"].startswith("Only items")
    assert [c["body"] for c in st["comments"]] == ["Single select only"]
    assert st["attachments"][0]["text_status"] == "ok" and "Pens" in st["attachments"][0]["text"]
    assert [o["key"] for o in b["other_links"]] == ["IC-3"]                          # other links: titles only
    assert b["parent"]["key"] == "IC-0" and b["parent"]["context_only"] and "IC-9" not in b["parent"]["description"]
    assert [s["key"] for s in b["siblings"]] == ["IC-9"]
    assert set(b["confluence_page_ids"]) == {"100", "300", "101"}
    assert b["ticket"]["attachments"][0]["rel"] == "attachments/IC-1/notes.txt"
    import os
    assert os.path.isfile(os.path.join(env.s.output_dir, "IC-1", "attachments", "IC-2", "categories.csv"))


def test_jira_cache_checks_ticket_and_story_stamps(env):
    assert env.jira.fetch_bundle("IC-1")["cache"] == "miss"
    assert env.jira.fetch_bundle("IC-1")["cache"] == "hit"
    env.site.story_updated = "2025-03-01T00:00:00.000+0000"                           # only the story changed
    assert env.jira.fetch_bundle("IC-1")["cache"] == "refreshed"
    env.site.updated = "2025-02-01T00:00:00.000+0000"
    assert env.jira.fetch_bundle("IC-1")["cache"] == "refreshed"
    env.site.down = True
    assert env.jira.fetch_bundle("IC-1")["cache"] == "stale-offline"                  # works from the cache when Atlassian is down
    assert all(m == "GET" for m, _ in env.site.requests)


def test_invalid_ticket_id(env):
    with pytest.raises(AppError) as e:
        env.jira.fetch_bundle("not a ticket")
    assert e.value.code == "INVALID_TICKET_ID"


def test_kb_lookup_search_and_freshness(env):
    write_req(env, "Business Analysis/Item master.md", "# Item master\n\nItems have SKU, price and stock. Category is required.\n")
    write_req(env, "Business Analysis/Alerts.md", "# Alerts\n\nAlert logic for low stock.\n", age_hours=100)
    assert env.kb.by_page_id("100")["title"] == "Search spec"
    hits = env.kb.search("item category price stock", k=2)
    assert hits[0]["title"] == "Item master"
    assert env.kb.read("Business Analysis/Alerts.md")["title"] == "Alerts"
    with pytest.raises(AppError):
        env.kb.read("../../etc/passwd")
    f = env.kb.freshness()
    assert f["file_count"] == 3 and f["stale"] is False and f["age_hours"] < 1       # newest file is fresh


def test_kb_stale_and_empty(env, tmp_path):
    import os
    for d, _, fs in os.walk(env.s.requirement_dir):
        for f in fs:
            p = os.path.join(d, f)
            t = os.path.getmtime(p) - 48 * 3600
            os.utime(p, (t, t))
    f = env.kb.freshness()
    assert f["stale"] and not f["empty"] and f["age_hours"] > 47
    env2 = env.kb.__class__(env.s.model_copy(update={"requirement_dir": str(tmp_path / "nothing")}))
    assert env2.freshness()["empty"] and env2.freshness()["stale"]
