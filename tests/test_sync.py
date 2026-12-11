import os
import threading

import pytest

from app.errors import AppError
from app.services import confluence_sync as cs
from app.services.confluence_sync import html_to_md, progress_line, replace_confluence_links, replace_image_refs
from tests.conftest import write_req


def _root(env):
    return os.path.join(env.s.requirement_dir, "Use Cases", "Use Cases")


def test_html_to_md_matches_do_sync_rules():
    html = replace_confluence_links(replace_image_refs(
        '<h2>Title</h2><p>Hello <strong>bold</strong> <ac:link><ri:page ri:content-title="Other"/></ac:link></p>'
        '<ac:image><ri:attachment ri:filename="a b.png"/></ac:image><ul><li>one</li></ul>'
        '<table><tr><th>H</th></tr><tr><td>x</td></tr></table>', {"a b.png": "P.attachments/a_b.png"}))
    md = html_to_md(html)
    assert "## Title" in md and "**bold**" in md and "[[Other]]" in md
    assert "![a b.png](P.attachments/a_b.png)" in md and "- one" in md and "| H |" in md and "| x |" in md


def test_progress_line_format():
    assert progress_line(5, 10, 1, 2, 2, 0, None) is None                       # skip-only lines are throttled to every 10
    assert progress_line(10, 10, 1, 2, 7, 1, None).startswith("[10/10] 100% [####################] NEW:1 UPD:2 SKIP:7 ERR:1")
    assert "| Child A" in progress_line(2, 10, 1, 0, 0, 0, "Child A")


def test_sync_downloads_tree_skips_excluded_and_credentials(env):
    res = env.sync.run(threading.Event())
    assert res["new"] == 2 and res["skip"] == 0 and res["err"] == 0 and res["result"] == "ok"
    root = _root(env)
    spec = open(os.path.join(root, "Search spec.md"), encoding="utf-8").read()
    assert spec.startswith("<!-- confluence-metadata\npage-id: 100\nlast-updated: 2025-01-01T00:00:00Z\nversion: 3\n-->")
    assert "![screen.png](Search_spec.attachments/screen.png)" in spec and "[[Child A]]" in spec
    assert os.path.isfile(os.path.join(root, "Search_spec.attachments", "screen.png"))
    assert os.path.isfile(os.path.join(root, "Child A.md"))
    names = os.listdir(root)
    assert not any("Credentials" in n or "Skipped" in n or "Under" in n for n in names)   # excluded pages never downloaded
    st = cs.status(env.s)
    assert st["running"] is False and st["last_sync_at"] and st["last_result"]["result"] == "ok"
    assert any("SUMMARY: NEW:2 UPD:0 SKIP:0 ERR:0" in ln["text"] for ln in st["log"])
    assert all(m == "GET" for m, _ in env.site.requests)                         # read-only
    assert env.kb.freshness()["age_hours"] < 1


def test_second_run_skips_unchanged_and_updates_changed(env):
    env.sync.run(threading.Event())
    again = env.sync.run(threading.Event())
    assert again["new"] == 0 and again["upd"] == 0 and again["skip"] == 2
    env.site.pages["101"][1:3] = [2, "2025-02-01T00:00:00Z"]                       # version 2 in Confluence
    third = env.sync.run(threading.Event())
    assert third["upd"] == 1 and third["skip"] == 1
    assert "version: 2" in open(os.path.join(_root(env), "Child A.md"), encoding="utf-8").read()


def test_orphans_listed_only_for_synced_files_and_pruned_on_request(env):
    env.sync.run(threading.Event())
    hand = write_req(env, "Use Cases/Use Cases/My own notes.md", "# Mine\n\nplaced by hand, no page id\n")
    del env.site.pages["101"]                                                      # page removed in Confluence
    res = env.sync.run(threading.Event())
    assert res["orphans"] == 1
    orphans = cs.status(env.s)["orphans"]
    assert orphans == ["Use Cases/Use Cases/Child A.md"] and os.path.isfile(hand)
    assert env.sync.prune(orphans) >= 1
    assert not os.path.exists(os.path.join(_root(env), "Child A.md")) and os.path.isfile(hand)


def test_stop_and_single_run_lock(env):
    ev = threading.Event()
    ev.set()
    assert env.sync.run(ev)["result"] == "stopped"
    env.sync.files.write_state(running=True, heartbeat=cs._now())
    with pytest.raises(AppError) as e:
        env.sync.run(threading.Event())
    assert e.value.code == "SYNC_RUNNING"
    env.sync.files.write_state(running=True, heartbeat="2020-01-01T00:00:00+00:00")   # stale lock from a crashed run
    assert not cs.is_running(env.s)


def test_roots_validation(env):
    bad = env.sync.__class__(env.s.model_copy(update={"sync_roots": '[{"id": 5, "folder": "a/b"}]'}), env.sync.http)
    with pytest.raises(AppError) as e:
        bad.roots()
    assert e.value.code == "SYNC_ROOTS_INVALID"
    none = env.sync.__class__(env.s.model_copy(update={"sync_roots": ""}), env.sync.http)
    with pytest.raises(AppError) as e:
        none.roots()
    assert e.value.code == "SYNC_ROOTS_MISSING"


def test_sync_through_custom_mcp_tools(env):
    from app.mcp.tools_client import call_tool
    st = call_tool("getRequirementsStatus")
    assert st["sync_configured"] and st["roots"][0]["id"] == "100" and st["freshness"]["file_count"] == 1
    env.sync.run(threading.Event())
    assert call_tool("getConfluenceSyncStatus", {"since": 0})["last_result"]["new"] == 2
    assert call_tool("searchRequirements", {"query": "child filters"})["items"][0]["title"] == "Child A"
    assert call_tool("readRequirement", {"path": "Use Cases/Use Cases/Child A.md"})["title"] == "Child A"
    with pytest.raises(AppError) as e:
        call_tool("pruneConfluenceOrphans", {"confirm": False})
    assert e.value.code == "CONFIRM_REQUIRED"


def test_sync_falls_back_to_v1_when_token_has_no_v2_scope(env):
    env.site.v2_denied = True
    res = env.sync.run(threading.Event())
    assert res["new"] == 2 and res["err"] == 0 and res["result"] == "ok"
    root = _root(env)
    spec = open(os.path.join(root, "Search spec.md"), encoding="utf-8").read()
    assert "page-id: 100" in spec and "version: 3" in spec and "![screen.png](Search_spec.attachments/screen.png)" in spec
    assert os.path.isfile(os.path.join(root, "Search_spec.attachments", "screen.png")) and os.path.isfile(os.path.join(root, "Child A.md"))
    assert not any("Credentials" in n or "Skipped" in n for n in os.listdir(root))
    assert any("REST v1" in ln["text"] for ln in cs.status(env.s)["log"])
    again = env.sync.run(threading.Event())
    assert again["skip"] == 2 and again["new"] == 0                               # version numbers match, nothing re-downloaded
    assert all(m == "GET" for m, _ in env.site.requests)
