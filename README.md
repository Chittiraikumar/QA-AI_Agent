# QA AI Agent

Automated test design from Jira tickets. Enter a ticket ID — agents read the ticket, its parent, linked stories, comments, attachments and linked Confluence pages (read-only), ask clarifying questions when something is unclear, then write scenarios, test cases and a traceability matrix as Markdown files.

LLM calls go to **Ollama** running locally — no cloud API keys required.

## Quick start

1. **Copy and fill `.env`:**
   ```powershell
   copy .env.example .env
   ```
   Required values: `POSTGRES_PASSWORD`, `MAINTENANCE_TOKEN` (random strings), `JIRA_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`, `CONFLUENCE_URL`, `CONFLUENCE_EMAIL`, `CONFLUENCE_API_TOKEN`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL_DEFAULT`.
   Application login for Playwright goes in `.env.us-qa` (`BASE_URL`, `LOGIN_USERNAME`, `LOGIN_PASSWORD`).

2. **Start Ollama** and pull your chosen model:
   ```powershell
   ollama pull qwen2.5-coder
   ```
   Set `OLLAMA_BASE_URL=http://host.docker.internal:11434` and `OLLAMA_MODEL_DEFAULT=qwen2.5-coder` (or whichever model you pulled) in `.env`. Both are required — there are no built-in defaults.

3. **Start Docker Desktop**, then start the containers:
   ```powershell
   docker compose up -d --build
   ```

4. **Open the UI:** http://localhost:8080  
   API docs: http://localhost:8010/docs · n8n: http://localhost:5678

If a host port is taken, set `API_PORT` / `UI_PORT` in `.env`.

See [RUN.md](RUN.md) for step-by-step instructions including tests and troubleshooting.

## What runs

| Container | Purpose |
|---|---|
| `ui` | React app behind nginx (proxies `/api` to the API, including live events) |
| `api` | FastAPI, LangGraph orchestrator, agents, Doc Renderer |
| `postgres` | PostgreSQL with pgvector |
| `mcp-tools` | Custom read-only MCP server over stored tickets, pages and decisions |
| `mcp-playwright` | Playwright MCP (headless Chromium) for app exploration |
| `n8n` | Optional: Teams message after files are saved, nightly cache cleanup |

Ollama runs on the host. Containers reach it via `host.docker.internal:11434` (set in `OLLAMA_BASE_URL`).

## Pipeline

```
fetch (code)
  → understand  (Planner LLM)
  → discover    (Playwright, only if approved)
  → design      (Test Designer LLM)
  → validate    (4 layers, fix loop max 3 rounds)
  → review      (Reviewer LLM)
  → publish     (code — writes Markdown files)
```

Any agent can raise a clarification question. The cycle holds at that stage until you answer in the UI. Answers become decisions and are never asked again on the same ticket.

Reopening a stage creates a new revision; all previous revisions are kept under `output/<TICKET>/_revisions/`.

## Output files

Written to `output/<TICKET>/` (same layout as the test-dashboard):

| File | Author |
|---|---|
| `<TICKET>.md` | Ticket + linked stories (download) |
| `<TICKET>-requirement-model.md` | Planner |
| `<TICKET>-test-scenarios.md` | Test Designer |
| `<TICKET>-test-cases.md` | Test Designer |
| `<TICKET>-rtm.md` | Code (no LLM) |
| `<TICKET>-validation-report.md` | Validator |
| `<TICKET>-review-report.md` | Reviewer |
| `data_gaps_and_clarifications.md` | All agents |
| `clarifications/` | One file per question |
| `attachments/` | Downloaded Jira attachments |

## Requirement files

Agents read the `Requirement/` folder. Two ways to fill it:

- **By hand:** place `.md`, `.txt`, `.docx`, `.pdf`, `.xlsx`, `.csv` or `.json` files anywhere under `Requirement/`.
- **Confluence sync:** UI → Requirements and sync → **Sync now**. Uses `SYNC_ROOTS` from `.env`. Falls back to REST v1 automatically.

If the newest file in `Requirement/` is older than 24 hours the cycle asks before continuing.

## LLM usage

- Fetching, cleaning, masking, validation layers 1–2, traceability and rendering are code — no LLM calls.
- The LLM returns structured JSON only; code writes the Markdown.
- Results are cached by prompt hash. Cached hits cost nothing.
- Per-agent model selection: set a model per agent on the **Settings** page, or leave blank for the default.
- Token counts come directly from Ollama's response (`prompt_eval_count` / `eval_count`).

## Safety

- **Atlassian:** the HTTP client only sends `GET` requests; only the configured host can be accessed; blocked pages are audited. Use a read-only Atlassian account where possible.
- **Secrets:** credentials, tokens and passwords are masked before the LLM sees them, before caching, and in logs.
- **Playwright:** actions are limited to a short tool allow-list, the app's configured domain, and typing only for login/search fields. Credentials appear only as `{{APP_USERNAME}}` / `{{APP_PASSWORD}}` in prompts and stored flows.

## Tests

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m pytest -q
```

48 tests using a fake Atlassian site, fake LLM and fake Playwright — no Ollama required, no credits spent.
