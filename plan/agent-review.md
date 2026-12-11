# Review: reference QA pack generator vs our multi-agent app

Scope: read-only comparison. Reference is one Kiro chat agent (`jira-test-generator.prompt.md`, `qa-standards.md`, templates, output for IC-6782). Ours is the staged app under `app\`.
Nothing was run. No network, no Docker, no API calls.

## 1. How the reference pack is produced

One LLM chat session. The model reads files with `fs_read`, writes Markdown itself, and checks its own work with checklists inside the prompt.

| Phase | What it does | Inputs | Outputs |
|---|---|---|---|
| 0 | Calls `readConfig` for paths, project name, mandatory roles | MCP config | Session variables (OUTPUT_FOLDER, USE_CASES_DIR, roles) |
| 1 | Downloads ticket plus parent and children, then reads EVERY `.md` in the Use Case folder in full, every run, no cache | Jira via MCP, whole UC corpus | `<TICKET>.md`, knowledge in chat context |
| 2 | Gap analysis with source priority P1 (Confluence) to P5 (manual). Flags PENDING/TBD items | Phase 1 context | `data_gaps_and_clarifications.md` |
| 3 | Scenarios TS-xx: BR table (Use Case # mandatory, Tested In mandatory), coverage checklist, steps table min 4 rows, senior QA enrichment, mandatory roles | Phases 1 and 2 | `<T>-test-scenarios.md` |
| 4 | Exhaustive test cases TC-xx.n using EP, BVA, DT, ST, EG. Metadata table plus Gherkin per case | Phase 3 | `<T>-test-cases.md` |
| 5 | RTM, one row per test case | Phases 3 and 4 | `<T>-rtm.md` |
| 6 | Coverage checklist (BR, UC, test types, roles, regression, derived scenarios, gaps) | Phases 3 to 5 | `checklist.md` |
| 7 | Self-sufficient run guide: environment, UI cases, API cases, auto-derived DB-xx blocks with SQL, summaries, cleanup, bug template | Phases 3 to 6 | `qa_manual_run.md` |
| 8 | Upserts the ticket section in the shared coverage matrix | All files | `coverage-matrix.md` |
| 9 | Automation plan after scanning the Playwright framework (page objects, tags, data keys). Consolidates scenarios into parametrised tests | Scenarios, framework code | `<T>-automation-plan.md` |
| Post | Gate checklist: deliverables present, steps >= 4, DB blocks, counts match, roles covered | All files | `run-checklist.md` |

Observed in the IC-6782 output: 14 scenarios, 32 cases, 11 BRs each with a UC citation, 5 missing-info rows, one P5 question. Cases use values such as `NDC-QA-01`, `SKU-TH-001` and a hard-coded QA URL.

## 2. How our pack is produced

Seven stages in `app\orchestrator\runner.py` (`STAGES`, `make_node`, `build_graph`). State is stored per stage (`store.save_output`). Markdown is rendered by code after each stage (`docs.render_stage`). Open questions put the cycle in `WAITING_HUMAN`.

| Stage | What it does | Inputs | Outputs | File / function |
|---|---|---|---|---|
| fetch | Jira bundle (ticket, linked stories, parent as context), attachments, selects at most about 6 requirement docs (linked page ids, `search_phrases` k=4, `search` k=2). Freshness gate: asks a human if the folder is older than the limit | Jira (read-only), local Requirement folder | `<T>.md`, `<T>-ticket-digest.md`, gaps list | `agents\fetch.py: run`, `services\kb.py: by_page_id, search_phrases, search, freshness` |
| understand | One LLM call. Requirements (REQ-nnn), use cases (UC-nnn) with main/alternate/exception flows, assumptions, questions, exploration targets. Code assigns stable ids by fingerprint | `ticket_pack` (budgeted: 14000 chars of docs, 4000 per doc) | `<T>-requirement-model.md` | `agents\planner.py: run`, `agents\common.py: ticket_pack, build_sources` |
| discover | Playwright MCP explores the real app read-only. Skipped if not approved or not configured | Exploration targets | `app-knowledge.md` (screens, paths, elements, sample values) | `agents\explorer.py`, `runner._should_discover` |
| design | LLM per use case batch (`_batches`), then an extras pass for missing roles and API. Code assigns SC-nnn / TC-nnn, cleans evidence, merges near duplicates | Requirement model, observed screens, human decisions | `<T>-test-scenarios.md`, `<T>-test-cases.md` | `agents\designer.py: run, _add_out, _extras, find_dup_scenario, find_dup_case` |
| validate | Code layers 1 and 2 (structure, hygiene), optional batched LLM judge (QL rules), up to 3 fix rounds, coverage gaps (VF-01, 03, 04, 05) | Design output | `<T>-validation-report.md`, `<T>-rtm.md` | `agents\validator.py: code_checks, _judge, run`, `designer.fix` |
| review | One LLM call on compact data: challenges, failure ideas, impact map, regression, verdict | Model, cases, validation, doc excerpts | `<T>-review-report.md` | `agents\reviewer.py: run` |
| publish | Renders all files, builds RTM, writes question files, delivers to n8n | All outputs | Output folder, `data_gaps_and_clarifications.md`, `clarifications\Q-*.md` | `runner._publish`, `renderers\docs.py: render_stage, build_trace, scenario_context, render_gaps` |

Validation rules are documented in `templates\10-validation-rules.md`. Note one mismatch: the document defines VF-05 as boundary coverage, but `validator.run` uses VF-05 for mandatory role coverage. Boundary coverage is not checked in code.

## 3. Rule-by-rule comparison

| Rule (reference) | Reference | Ours | Gap / note |
|---|---|---|---|
| BR table with Use Case # on every row | Every UC bullet, decision and rule becomes a BR with UC doc and section | Partly: `docs.scenario_context` builds `br_rows` from REQ items. `Source` column holds ids like `CONF:123` | Rows are planner requirements, not enumerated rule bullets. No section name. Rules in doc text beyond the 4000 char excerpt are never seen (`kb.excerpt`) |
| Every BR has a Tested In scenario | Mandatory, blank is invalid | Partly: `tested_in` is computed by code and shows `NOT COVERED` | Shown, but nothing blocks or raises a question. VF-03 only checks a positive case exists |
| Steps table, min 4 rows per scenario | Steps table inside each scenario | No: steps live in cases (`Case.steps`). Scenario section has objective, preconditions, case list. `ST-03` needs 1 step | Different structure. Minimum is 1, not 4 |
| Full menu paths | Required in every navigation step | Partly: `designer.RULES` says use observed `path`, button and field names. Not checked in code | Quality depends on discover stage. If a screen was not observed, case is ASSUMED, which is correct |
| Exact values, no vague fields | Banned phrases list, literal values, PENDING if fields unknown | Partly: `QL-03` check rejects bare `<placeholder>`; `FIND:` pattern; HY-01 catches vague expected results of 6 words or less | No check for "fill all mandatory fields", "etc." in steps. No field-list requirement from UC field tables |
| Gherkin per test case | Mandatory block per TC | No | Reference repeats the same data in table, Gherkin and run guide. Can be rendered by code from steps |
| Test design techniques EP/BVA/DT/ST/EG | Named per case, boundary values literal | No: `Case.type` has positive, negative, boundary, security, regression, api. No `technique` field | Boundary cases only if the LLM chooses. No bounded-field detection |
| Mandatory roles covered | Every role from config in scenarios, checklist, run guide | Yes: `config.mandatory_roles`, `designer._extras`, `validator` VF-05, coverage rows in `scenario_context` | Ours also checks it in code and adds missing role scenarios automatically |
| Senior QA enrichment categories | 15 categories (filters, sorting, paging, export, audit, etc.), `[DERIVED]` label | Partly: reviewer `failure_ideas` and `regression` (report only), designer negative/boundary rule, API extras | Reviewer ideas are not turned into cases. No category list, no N/A with reason. No `[DERIVED]` flag |
| Source priority P1 to P5 | Confluence first, then parent, child, other Jira, then manual | Partly: `build_sources` ids, `ST-07` rejects unknown evidence, linked stories primary, parent context only, ASSUMED status | Different priority (stories before docs). No explicit P-level label. Evidence is verified by code, which the reference cannot do |
| PENDING / TBD flagging | Every pending item in docs becomes a High question and an inline marker | Partly: ASSUMED status, `ST-08` needs an assumption, planner questions, fetch gaps for missing pages | No code scan of docs for TBD, "Open Question", warning marks. Depends on the LLM noticing |
| DB validation blocks | One DB-xx per persisting UI case, SQL, fields, audit check | No | Not present anywhere in `app\` |
| RTM per test case | One row per TC with BR, scenario, type, automation, status | Partly: `docs.build_trace` makes one row per requirement with its cases | Row grain differs. Orphan list is a plus. No automation or type column, no roll-up counts |
| Coverage checklist | Many categories, each Covered or N/A with reason | Partly: `scenario_context.coverage_rows` (6 types plus roles). `Not covered` has no reason | No UI/API/DB/filter/sort/export rows. No BR or UC coverage table in one file |
| `qa_manual_run.md` guide | Self-sufficient: environment, roles, setup, UI, API, DB, cleanup, bug template | No: `<T>-test-cases.md` has steps, data, expected, blank actual result | No environment, setup, cleanup or bug section. Credentials must stay out, so roles are names only |
| Automation plan | Framework scan, consolidation, page object contracts, tags, run commands | No: only `automation_candidate` flag on a case | Needs access to the automation repo. Out of reach for our read-only, JSON-only design |
| Run checklist (gates) | Post-run file with PASS/FAIL gates | Partly: `<T>-validation-report.md` (per case, coverage, gaps) | No deliverable-present gate, no count-match gate |
| Data gaps file | Tables: missing info, ambiguous, assumptions, questions, pending, resolved | Yes: `docs.render_gaps` (template `10`) plus `clarifications\Q-*.md` | Ours has statuses, answers and resume. Lacks ambiguity and assumption tables in this file (assumptions are in the model file) |
| Coverage matrix across tickets | Upsert shared file | No | Writes outside the ticket folder. Not needed unless a team wants it |

## 4. Where ours is stronger

- Code assigns ids and renders Markdown, so counts and links always agree. `designer._add_out` (SC/TC ids), `docs.build_trace`, `docs.scenario_context`. The reference relies on the model to keep counts consistent.
- Evidence is checked by code. `designer._clean_evidence` drops unknown source ids, `validator.code_checks` ST-07 and ST-08 reject unsupported claims. The reference only asks the model to cite.
- Humans are asked, not assumed. `store.add_question`, `runner.make_node` hold at `WAITING_HUMAN`, `runner.resume` re-runs with answers (`MAX_REVISE_ROUNDS`). The reference writes "Assumed behaviour" and moves on.
- Real application is observed before design. `explorer.py`, `designer._observed`. Reference values such as `NDC-QA-01` are invented; ours uses sample values or `FIND:`.
- Lower cost. `common.ticket_pack` has fixed budgets, `kb.search_phrases` selects docs by rare phrases and UC ids, design runs per use case batch, `_reuse` keeps cases for unchanged requirements on reopen. The reference reads about 312 files each run.
- Duplicate control. `designer.find_dup_scenario` and `find_dup_case` (Jaccard), `validator` HY-03.
- Fix loop. `validator.run` plus `designer.fix` repairs only failing cases, up to 3 rounds.
- Secrets. `masking.py`, HY-02 check, Jira/Confluence through `ReadOnlyHttp`. The reference passes the base URL into Gherkin.
- Freshness gate. `kb.freshness` and `fetch.run` ask before using old requirements. The reference has no staleness signal, it just reads everything.
- Revisions and reopen. `runner.reopen`, `docs.snapshot_revision`.

## 5. Gaps to close, in priority order

All items keep: LLM returns JSON, code renders, no full-corpus prompt, read-only Jira/Confluence, humans asked, no credentials.

1. **Rule-level BR table with UC and section.**
   - What: one BR row per rule bullet, decision or testable field rule, with doc title and section.
   - Why: this is the reference's main traceability strength. Today a rule inside a long doc can be lost by `kb.excerpt` truncation.
   - How: code in `services\kb.py` (new `extract_rules(doc)`): split selected docs by heading, pick bullets under "Business Rules", "Decision", "Notes", "Exceptions", and rows of field tables. Pass them to the planner as numbered `RULE-n` items (id, doc, section, text) instead of raw 4000 char text. Add `rule_ids` and `section` to `Req` in `schemas\llm.py`. Show them in template `04` in `docs.py`. Add a code check in `validator.run`: every extracted rule is cited by some requirement or listed as out of scope.
   - Cost: small. Prompt gets denser, not longer. May reduce tokens for large docs.

2. **Code scan for PENDING / TBD / open-question markers.**
   - What: find markers in selected docs and the ticket, raise High questions automatically.
   - Why: reference makes this mandatory. Ours depends on the model noticing.
   - How: regex in `kb.extract_rules` or `fetch.run`, add to `gaps` and call `store.add_question` (kind clarify, role from marker). Mark dependent cases ASSUMED in `validator` when their requirement cites a pending rule.
   - Cost: none.

3. **Case structure rules checked by code.**
   - What: ban phrases ("all mandatory fields", "etc.", "required fields"), require literal values, require at least 4 steps for UI cases of type positive, and full menu path in step 1.
   - Why: matches reference non-negotiables and the gap between `QL-03` and real executability.
   - How: new `HY-05` and `ST-09` in `validator.code_checks`. Update `templates\10-validation-rules.md`. Feed field lists from rule extraction (item 1) into the designer prompt.
   - Cost: none for checks. Small if fix rounds increase.

4. **Technique tag and boundary enumeration.**
   - What: add `technique` (EP, BVA, DT, ST, EG) to `Case`. When a rule has a limit (max length, min, range), require min, max, min-1, max+1 cases.
   - Why: reference gets exhaustive cases from this. Ours depends on model choice.
   - How: `schemas\llm.py: Case`, `designer.RULES`, a code detector for numbers in rules (`kb.extract_rules`), `validator` check (fix the doc/code mismatch on VF-05 at the same time). Show technique in template `05`.
   - Cost: medium on output tokens (more cases). Input cost unchanged.

5. **RTM per test case, checklist, run-checklist, all by code.**
   - What: RTM row per TC with BR, scenario, type, automation, status. Add `checklist.md` (BR, UC, type, role, N/A reasons) and `run-checklist.md` (deliverable present, counts match, steps rule, roles).
   - Why: closes three reference deliverables with no model use.
   - How: extend `docs.build_trace`, add templates in `docs._T` and files in `names()` and `stage_files()`. N/A reasons: take from a short `na_reason` map filled by the designer extras pass (one line per category) or leave `Not assessed`.
   - Cost: none.

6. **Gherkin and `qa_manual_run.md` rendered from existing JSON.**
   - What: Gherkin per case (Given = preconditions, When = actions, Then = expected) and a run guide: environment (URL name only), roles by name, setup, UI cases, API cases, cleanup, bug template, blank result fields.
   - Why: gives testers one file to execute. Matches reference without a second LLM pass.
   - How: new Jinja templates in `docs.py`; no new fields except optional `cleanup` on `Case`. Passwords are never written; say "credentials from the secret store".
   - Cost: none. Avoid putting Gherkin in `test-cases.md` as well (see risks).

7. **DB validation blocks, limited and honest.**
   - What: for cases that create, edit, delete or change status, one DB-xx block: linked TC, trigger, tables, SELECT query, fields, result line.
   - Why: reference requires it. Useful only if tables are known.
   - How: add `persists: bool` and `db_check {tables, query, fields}` to `Case`. Table names must be `FIND: <how to learn it>` unless in SOURCES. Raise one question per run ("Which tables hold X? Is DB access available?"). Queries are SELECT only, executed by a human. Add `HY-06`: no write SQL, no guessed schema without PENDING.
   - Cost: small to medium (extra fields on persisting cases only).

8. **Senior QA categories with N/A reasons.**
   - What: category list (filters, sorting, pagination, export, field validation, API, permissions, audit, regression) checked against observed screens. Label derived scenarios.
   - Why: improves coverage beyond the ticket. Reviewer ideas currently stop at the report.
   - How: in `designer._extras`, pass the category list and `explorer` element names (a column header means sorting is possible). Add `derived: bool` to `Scenario`. Optionally convert reviewer `failure_ideas` with severity High into extra cases after `review` (one more small call).
   - Cost: small to medium.

9. **Targeted regeneration when a question is answered.**
   - What: reference updates only affected scenarios. `designer.run` with `ctx.revise` rebuilds everything.
   - How: use `Q.blocks` (already stored) to find affected REQ ids, reuse other cases like `designer._reuse`.
   - Cost: reduces cost (negative impact). Priority medium.

10. **Coverage matrix and automation plan.** Defer.
    - Coverage matrix is a shared file outside the ticket folder; add only if a team needs it. A code-rendered row per ticket would cost nothing.
    - Automation plan needs the Playwright repo scan. Without it the plan would invent method names. Keep `automation_candidate` and add a code-grouped list (same use case and same screen path) as a hint only.

## 6. Risks in copying the reference

- **Reading the whole corpus each run.** About 312 files into one context is the main cost driver and hits context limits. Keep `kb.search_phrases` selection and add rule extraction (item 1) instead.
- **Invented concrete values.** The reference output contains `NDC-QA-01`, `SKU-TH-001`, count ids and a QA URL that no source states. The prompt demands "exact values", so the model fills gaps. Our `FIND:` rule and ASSUMED status protect against this. Do not add a "never use placeholders" rule without the `FIND:` escape.
- **Exact error messages.** The reference asks for the exact text or `[TO BE CONFIRMED]`. Same risk. Require the message to appear in SOURCES or OBS, else ask.
- **Gherkin duplication.** Reference repeats the same case in the metadata table, Gherkin, and again in `qa_manual_run.md`. Three copies drift apart and triple review effort. Render Gherkin from the same JSON, and keep one source of truth.
- **DB blocks with placeholder tables.** Reference writes `asm_supplier` style names marked PENDING. Testers cannot run them, and the gap list fills with the same warning per case. Use one question per run, table names as `FIND:`, and read-only SELECT only.
- **BR inflation.** "Every bullet becomes a BR" and "every BR needs a scenario" can create hundreds of rows for generic requirements. Group by rule and cap per-screen expansion, as the reference itself allows ("highest-risk first, list the rest").
- **Exhaustive cases.** BVA with 8 values per field multiplies cases and validation cost (`validator._judge` batches of 10). Apply only to bounded fields found in sources.
- **Self-checking by the model.** The reference gates are ticks the model writes itself. Keep ours in code (`validator`, item 5).
- **Automation plan from memory.** Reference forbids invented method names only by instruction. Skip the plan unless the framework is scanned by code.
- **Source priority.** Reference puts Confluence above Jira stories. Ours puts linked stories first. Switching would let stale docs override a newer story. Keep ours, and add a `P-level` label only for display.
