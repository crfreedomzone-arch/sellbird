# Execution Control Center

One read-only view of where Sellbird stands. Open it from the dashboard: a thin
global progress bar at the top, and a **Control center** button at the bottom right
(full width on a phone) that opens the side panel.

## What it shows, and where each figure comes from

| Section | Source | When the source is missing |
|---|---|---|
| Global progress | `data/internal/project_progress.json`, through `project_progress.summarise` | "No tracking file yet" |
| Hours left (optimistic, realistic, conservative) | same file; the multipliers are assumptions in `SCENARIOS` | same |
| Pending and blocked hours, kept apart | same file | same |
| Modules | same file, by area | same |
| Current, last completed, next task | `in_progress` flag, file order, first pending task that is not external | "not recorded" |
| Audits and observations | `docs/audit_handoff.md` and `docs/audit_history/*.md`; a verdict is "reviewed" only when the reviewer wrote text under "Reviewer verdict" | "No audit packages yet" |
| Approved by ChatGPT | never shown as yes: an audit does not approve itself | always "no" |
| Tests | `data/internal/last_test_run.txt`, written by the test run | "No test run recorded" |
| External dependencies | tasks marked `external` or with `blocked_by` | empty list |
| Recent changes and branches | `git log` and branch heads, read only | empty list |

Nothing is written, sent or calculated from invented hours. A task counts as done
only with evidence, as before.

## Endpoint

`GET /api/control-center` returns `{progress, audits, tests, history}`. There is no
write route; a `POST` is refused.

## Dependency

This branch is built on `feat/progress-panel` (PR #421), which holds the progress
module. Merge order matters: if PR #421 is not merged, this branch needs its progress
module first. The older compact progress panel from PR #421 is still there; both show
the same progress figures, and one of them should be removed when the PR lands.

## Not checked yet

- The panel has not been opened in a browser. Doing that needs the dashboard token,
  which is not read or shared here.
- The file `data/internal/last_test_run.txt` is not written by any runner yet, so the
  Tests section shows "No test run recorded" until one writes it.
