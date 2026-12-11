# Test Design Agents

Enter a Jira ticket ID. Agents read the ticket, its parent, linked tickets, comments, attachments and linked Confluence
pages (read-only), ask you questions when something is unclear, then write scenarios and test cases as Markdown.

## Run it
1. `copy .env.example .env`. Fill `POSTGRES_PASSWORD`, `BRIDGE_TOKEN`, `MAINTENANCE_TOKEN` (random strings) and the Jira/Confluence values.
   Application login for Playwright can stay in `.env.us-qa` (`BASE_URL`, `LOGIN_USERNAME`, `LOGIN_PASSWORD`).
2. Make sure `kiro-cli whoami` shows you logged in (SSO).
3. `.\.venv\Scripts\python -m pip install -r requirements.txt` (only needed for the bridge and tests)
4. `.\scripts\start-bridge.ps1` (host process that lets the containers use your Kiro login)
5. Start Docker Desktop, then `docker compose up -d --build`
6. Open **http://localhost:8080** (UI). API docs: http://localhost:8010/docs. n8n: http://localhost:5678.

If a host port is taken, set `API_PORT` / `UI_PORT` in `.env`.

## What runs
| Container | Purpose |
|---|---|
| ui | React app behind nginx (proxies `/api` to the API, including live events) |
| api | FastAPI, LangGraph orchestrator, agents, Doc Renderer |
| postgres | PostgreSQL (pgvector image, semantic search not used yet) |
| mcp-tools | Custom read-only MCP server over stored tickets/pages/decisions |
| mcp-playwright | Playwright MCP (headless Chromium) |
| n8n | Teams message after files are saved, nightly cache cleanup (10 days) |

The Kiro bridge runs on the host, not in Docker (`scripts/start-bridge.ps1`). It calls your own `kiro-cli` and never reads Kiro's token.

## Flow
`fetch` (code) â†’ `understand` (Planner) â†’ `discover` (Playwright, only if approved) â†’ `design` â†’ `validate` (4 layers, fix loop max 3) â†’ `review` â†’ `publish`.
Any agent can raise a question. The cycle then holds at that stage until you answer in the UI. Answers become decisions and are never asked twice.
Reopen on any stage creates a new revision; older revisions stay.

Output goes to `output/<TICKET>/` (same layout as the test-dashboard): `<TICKET>.md` (ticket + linked stories), `-requirement-model`, `-test-scenarios`, `-test-cases`, `-rtm`, `-validation-report`, `-review-report`, `data_gaps_and_clarifications.md`, `clarifications/`, `attachments/`. Older revisions go to `_revisions/rev-N/`. Existing files in `output/` that this app did not create are never deleted.

Requirements: agents read the `Requirement/` folder. Fill it by hand or run the manual Confluence sync (same roots and layout as `do-sync.js`; falls back to REST v1 when the token has no v2 scopes). If the newest file is older than 24 hours, the cycle asks before going on. `output/` and `Requirement/` are git-ignored.

Jira: the linked **Story** issues are read in full (description, comments, attachments); the parent epic is context only.

UI operations (outputs, delete, cleanup, Jira download, Requirement folder, sync) run as tools of the custom MCP (`mcp-tools`); the API relays them. Deletes, cleanup and sync refuse while a cycle runs.

## Cost controls
Fetching, cleaning, masking, allow-list, validation layers 1 and 2, traceability and rendering are code, not LLM. The LLM returns JSON only and code writes the Markdown.
Result cache by prompt hash, per-agent models (cheap model for simple steps), batching, and a prompt preview (no credits) on every LLM stage. The Usage page lists every call
(tokens are estimated: the Kiro CLI does not report them).

## Safety
- Atlassian: the client class has only `get`; only the configured host can be downloaded from; blocked pages are audited. Use a read-only Atlassian account if you can.
- Credentials, tokens and passwords are masked before the LLM, the cache and logs. Playwright credentials appear only as `{{APP_USERNAME}}` / `{{APP_PASSWORD}}` in prompts and stored flows.
- Playwright actions are limited to a short tool list, the app's domain, and typing only for login/search.

## Tests
`.\.venv\Scripts\python -m pytest -q` (48 tests with a fake Atlassian site, fake LLM and fake Playwright). Step by step usage: `RUN.md`.

## Not verified yet
- A full cycle (Planner to Reviewer) on a real ticket after the new fetch stage. Fetch, ticket download and the sync of one root were checked against your real Jira and Confluence.
- The sync of all five roots (312 files). One root was compared with the dashboard sync and gave the same files and Markdown.
- The explorer against your real application (needs your app login to be a plain username/password form).
- Teams message (needs `TEAMS_WEBHOOK_URL`; the payload is `{"text": ...}`, which fits a classic incoming webhook. Power Automate "Workflows" webhooks expect an Adaptive Card).
- Container login mode for Kiro (`INSTALL_KIRO=true`); the host bridge is the tested path.
- Restart button for containers (off by default; needs the Docker socket mounted).
