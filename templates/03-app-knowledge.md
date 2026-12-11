---
app: <application name>
environment: <test env name>
base_url: <url>
revision: 1
last_verified: 2025-01-01T00:00:00Z
verified_by_run: <cycle id>
template_version: t1
---
# App knowledge: <application>

Credentials are never stored here. Use the secret key name only.

## Reusable flows
### FLOW-login
- Purpose: sign in as a standard user
- Account reference: secret `APP_TEST_USER_STANDARD` (name only)
- Steps (observed):
  1. Open `<base_url>/login`
  2. Type user name in field "<label>"
  3. Type password in field "<label>"
  4. Click "<button>"
- Success signal: element "<label>" visible
- Last verified:
- Allowed to submit: yes (login only)

### FLOW-<name>
(same structure)

## Screens
| Screen | URL pattern | Key elements (role + name) | Observed in run | Evidence (screenshot id) |
|---|---|---|---|---|

## Navigation map
- Home -> Search -> Results -> Detail

## Differences between documentation and observed behaviour
| Item | Confluence/Jira says | Observed | Linked question |
|---|---|---|---|

## Drift check
If a flow fails when reused, mark it `STALE`, re-run discovery, bump revision.
