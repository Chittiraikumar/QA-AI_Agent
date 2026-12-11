# Template set (draft for your review)

All agent outputs are Markdown files with YAML front matter. IDs link the files, so the traceability matrix is built by code, not by the LLM.

| File | Written by | Purpose |
|---|---|---|
| 01-requirement-model.md | Planner | Requirements, use cases, clarity, open questions |
| 02-ticket-digest.md | Jira Analyst | Ticket + parent + linked tickets + linked Confluence, gaps |
| 03-app-knowledge.md | App Explorer (Playwright) | Observed screens, flows, reusable steps (login etc.) |
| 04-test-scenario.md | Test Designer | One scenario per use-case flow |
| 05-test-case.md | Test Designer | Steps, data, expected, evidence tag |
| 06-validation-report.md | Test Validator | Rule results per case |
| 07-review-report.md | Reviewer | Opposite-view analysis, impact areas |
| 08-traceability-matrix.md | Code (no LLM) | REQ -> UC -> SC -> TC -> sources |
| 09-clarification-question.md | Any agent | Question that holds the cycle until answered |
| 10-validation-rules.md | Validator rules | Definition of a valid test case |

ID scheme: `REQ-001`, `UC-001`, `SC-001`, `TC-001`, `Q-<stage>-001`, `FLOW-<name>` (reusable app flow). IDs are unique within a ticket and revision.

Evidence tags used everywhere: `JIRA`, `CONFLUENCE`, `OBSERVED` (seen by Playwright), `HUMAN` (answer given), `ASSUMED`.

Status tags: `CONFIRMED` (at least one non-ASSUMED source), `ASSUMED` (listed assumption, question raised), `BLOCKED` (no way to derive expected result).
