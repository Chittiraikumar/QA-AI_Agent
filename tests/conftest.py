import json
import os

import httpx
import pytest

from app.agents.common import Services
from app.atlassian.client import ReadOnlyHttp
from app.config import Settings
from app.db import session as dbs
from app.db.models import Base
from app.llm.gateway import LlmGateway
from app.masking import Masker
from app.orchestrator import runner
from app.services.confluence_sync import ConfluenceSync
from app.services.jira_service import JiraService
from app.services.kb import Kb
from tests.fakes import BASE, Atlassian, FakeLLM

ROOTS = [{"id": "100", "folder": "Use Cases", "skip": ["Skipped Section"]}]


def write_req(env, rel: str, text: str, age_hours: float = 0.0) -> str:
    p = os.path.join(env.s.requirement_dir, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write(text)
    if age_hours:
        t = os.path.getmtime(p) - age_hours * 3600
        os.utime(p, (t, t))
    return p


@pytest.fixture
def env(tmp_path):
    from mcp_servers import tools_server
    eng = dbs.configure("sqlite://")
    Base.metadata.drop_all(eng)
    Base.metadata.create_all(eng)
    s = Settings(_env_file=None, data_dir=str(tmp_path / "data"), output_dir=str(tmp_path / "out"),
                 requirement_dir=str(tmp_path / "req"), sync_roots=json.dumps(ROOTS),
                 jira_url=BASE, jira_username="u@x.com", jira_api_token="tok-jira-123456",
                 confluence_url=BASE + "/wiki", confluence_username="u@x.com", confluence_api_token="tok-conf-123456",
                 app_url="", playwright_mcp_url="", n8n_webhook_url="")
    site = Atlassian()
    transport = httpx.MockTransport(site.handler)
    masker = Masker(s.secret_values())
    jira = JiraService(ReadOnlyHttp(BASE, "u", "t", transport=transport, max_retries=0), s, masker)
    conf_http = ReadOnlyHttp(BASE + "/wiki", "u", "t", transport=transport, max_retries=0)
    sync = ConfluenceSync(s, conf_http)
    kb = Kb(s)
    llm = FakeLLM()
    delivered: list[dict] = []
    rt = runner.Runtime(s=s, gw=LlmGateway(llm, s, masker), svc=Services(jira=jira, kb=kb, masker=masker, sync=sync),
                        sync=True, deliver=delivered.append, tools=lambda n, a: tools_server.TOOLS[n](**a))
    runner.set_runtime(rt)
    e = type("Env", (), {"s": s, "site": site, "llm": llm, "rt": rt, "jira": jira, "kb": kb, "sync": sync,
                         "delivered": delivered, "masker": masker})
    # a fresh Requirement file linked from the ticket (page id 100), so most tests start with up-to-date requirements
    write_req(e, "Other/Search spec copy.md",
              "<!-- confluence-metadata\npage-id: 100\nlast-updated: 2025-01-01T00:00:00Z\nversion: 3\n-->\n\n"
              "# Search spec\n\nSearch matches name, case-insensitive. Category filter narrows the list.\n")
    yield e
    runner.set_runtime(None)
