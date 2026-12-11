# How to run the app, step by step

Open PowerShell in `E:\2026\Agent` for every command below.

## A. First time only

1. **Check `.env` exists** and has these names filled (values are not shown here):
   `POSTGRES_PASSWORD`, `MAINTENANCE_TOKEN`, `JIRA_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN`,
   `CONFLUENCE_URL`, `CONFLUENCE_EMAIL`, `CONFLUENCE_API_TOKEN`, `CONFLUENCE_CLOUD_ID`, `SYNC_ROOTS`,
   `OLLAMA_BASE_URL`, `OLLAMA_MODEL_DEFAULT`.
   If `.env` is missing: `copy .env.example .env`, then fill it.

2. **Check `.env.us-qa` exists** with `BASE_URL`, `LOGIN_USERNAME`, `LOGIN_PASSWORD`
   (only needed for the Playwright exploration).

3. **Create the Python environment** (needed for the tests only):
   ```powershell
   if (-not (Test-Path .\.venv\Scripts\python.exe)) { python -m venv .venv }
   .\.venv\Scripts\python -m pip install -r requirements.txt
   ```

## B. Every time you start working

1. **Make sure Ollama is running** with the model you chose:
   ```powershell
   ollama list
   ```
   If the model is missing, pull it first: `ollama pull llama3.2` (or whichever model is in `OLLAMA_MODEL_DEFAULT`).

2. **Start Docker Desktop** and wait until it says it is running. Check:
   ```powershell
   docker info --format "{{.ServerVersion}}"
   ```

3. **Start the containers:**
   ```powershell
   docker compose up -d --build
   ```
   The first run takes several minutes. Later runs take seconds.

4. **Check everything is healthy:**
   ```powershell
   docker compose ps
   (Invoke-RestMethod http://localhost:8080/api/health) | ConvertTo-Json -Depth 4
   ```
   You want: all services `Up`, `postgres` healthy, `db: true`, `ollama.connected: true`,
   `jira_configured: true`, `confluence_configured: true`.

5. **Open the UI:** http://localhost:8080. On the **MCP status** page `ollama`, `jira`, `confluence`,
   `playwright-mcp` and `tools-mcp` should all show as connected.

Other addresses: API docs http://localhost:8010/docs, n8n http://localhost:5678.

## C. Requirement files (Confluence use cases)

Agents read the `Requirement\` folder. There are two ways to fill it, and you can mix them:

- **Place files yourself.** Put `.md`, `.txt`, `.docx`, `.pdf`, `.xlsx`, `.csv` or `.json` files anywhere under `Requirement\`.
- **Sync from Confluence (manual, optional).** UI, **Requirements and sync**, press **Sync now**.
  It uses your `SYNC_ROOTS` (the same five roots as the dashboard's `do-sync.js`), skips unchanged pages, and shows the
  progress bar, NEW/UPD/SKIP/ERR counters and a live log. Pages with "credential" in the title are never downloaded.
  Tick a folder first to sync only that root. **Stop** ends it after the current page.

**24-hour rule.** At the start of a cycle the app checks the newest file in `Requirement\` (or the last sync, whichever is newer).
If it is older than 24 hours (or the folder is empty), the cycle holds and asks you:
- **Proceed with the existing data** continues without an update.
- **Sync from Confluence first** runs the sync inside the cycle, then continues.

After a sync, pages that no longer exist in Confluence are listed. Nothing is deleted unless you press **Prune**.
Files you placed by hand are never listed or pruned.

## D. Run a ticket (in the UI)

1. **Tickets** page: type a ticket ID such as `IC-6782` and press **Check ticket**. It shows the summary, parent, and the **linked Story
   issues** that will be read. If it is the wrong ticket, press "This is not the right ticket". Otherwise **Confirm and start cycle**.
2. The **Cycle** page opens. Stages: `fetch`, `understand`, `discover`, `design`, `validate`, `review`, `publish`.
   - Click a stage to see its documents (Output tab), its events (Events tab), or ask the agent a question (Ask agent tab).
   - **Preview prompt** shows exactly what will be sent to the LLM, with a token estimate. It costs nothing.
   - **Stop** ends a cycle after its current step. A stopped cycle can be resumed.
3. **If the cycle holds** (`WAITING_HUMAN`): questions appear on the page and under **Clarifications**.
   Pick an option, write an answer, or press **Accept default**. When all are answered, the cycle continues by itself.
4. **If a stage fails** (`FAILED`): read the red message, fix the cause (for example start Ollama, check the model name), then press **Resume**.
5. **When it says `COMPLETED`**: open the files in the Output tab or on the **Output** page, or press **Download all (zip)**.
   Files are in `output\<TICKET>\`:
   `<TICKET>.md` (ticket and linked stories as downloaded), `<TICKET>-requirement-model.md`, `-test-scenarios.md`, `-test-cases.md`,
   `-rtm.md`, `-validation-report.md`, `-review-report.md`, `data_gaps_and_clarifications.md`, `clarifications\`, and `attachments\<KEY>\`.

## E. Change something after completion

- On the Cycle page choose the stage, open the **Reopen** tab, write what should change, press **Reopen from <stage>**.
  A new revision is created. The previous files move to `output\<TICKET>\_revisions\rev-N\`. Compare with the **Revisions** tab.
- Or use **Ask agent** first. If the agent says a change is needed, press **Apply as change**.

## F. Delete and clean up

| Where | What it deletes |
|---|---|
| **Tickets**, Delete (row or "Delete selected") | That ticket only: its cycles, questions, answers, chat, Jira cache and `output\<TICKET>\`. Not the Requirement files, not other tickets, not usage/audit logs. |
| **Output** page, trash icon | The same as the Tickets delete. Folders not created by this app cannot be deleted here. |
| **Jira cache**, Delete cache | Only the cached Jira data of one ticket. |
| **Settings**, Master cleanup | Everything you tick, for all tickets. Press **Preview** first, then type `CLEAN`. The Requirement folder needs its own tick and the words `DELETE REQUIREMENT`. |

Deletes, cleanup, sync and container restarts are refused while a cycle is running, so they cannot disturb it. Press **Stop** on the cycle first.
Also, a cycle cannot start while a Confluence sync is running.

## G. Stop and restart

- Stop everything but keep data: `docker compose stop`
- Start again later: `docker compose up -d` (and make sure Ollama is running)
- Remove containers but keep data volumes: `docker compose down`
- Remove containers **and all stored data** (database, n8n): `docker compose down -v` (cannot be undone)

## H. Run the tests

```powershell
.\.venv\Scripts\python -m pytest -q
```
48 tests should pass. They use fake Atlassian, LLM and Playwright, so they cost no credits.

## I. When something is wrong

| Symptom | Fix |
|---|---|
| UI says `Ollama: not reachable` | Make sure Ollama is running: `ollama serve`. Check `OLLAMA_BASE_URL` in `.env` |
| Cycle fails with `OLLAMA_UNREACHABLE` | Ollama is not running or the URL is wrong. Start Ollama, then press **Resume** |
| Cycle fails with `OLLAMA_ERROR` | The model name in `OLLAMA_MODEL_DEFAULT` is not pulled. Run `ollama pull <model>` |
| MCP page: `jira` or `confluence` not connected | Check the values in `.env`, then `docker compose up -d api mcp-tools` |
| Confluence sync log says `Using Confluence REST v1` | Normal. Your scoped token has no v2 scopes, v1 gives the same pages |
| Pages show `MCP_UNAVAILABLE` | The custom MCP is down: MCP status page, Restart, or `docker compose restart mcp-tools` |
| `ticket already has an open cycle` | Open it from the Tickets list, answer it or press Stop, then delete or restart |
| `A Confluence sync is running` | Wait for it, or press Stop on the Requirements page |
| `docker compose up` says a port is in use | Set `API_PORT` or `UI_PORT` in `.env` (defaults 8010 and 8080) |
| `playwright-mcp` not connected | `docker compose restart mcp-playwright` |
| Page is blank or old after a rebuild | Hard refresh the browser (Ctrl+F5) |
| Need container logs | `docker compose logs api --tail 50` (also `mcp-tools`, `n8n`, `mcp-playwright`, `postgres`) |
| Changed `.env` | `docker compose up -d` (recreates containers with the new values) |
| Changed code in `app\` | `docker compose up -d --build api mcp-tools` |

## J. Optional: Teams message after each cycle

1. Create an incoming webhook in your Teams channel.
2. Put the URL in `.env` as `TEAMS_WEBHOOK_URL=...`
3. `docker compose up -d n8n`

Without it, n8n skips the message. The files are always saved to the output folder first.
