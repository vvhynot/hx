---
name: hx-team
description: Control an hx team (herdr leader + coding workers) from Claude Code through the `hx` CLI — start/stop the team, file epics and tasks, watch progress, review diffs, approve/reject/retry, check worker accounts. Use when the user mentions hx, "팀", "워커", "리더", "hx up", task IDs like T-003, or asks to hand coding work to the hx team or check what it is doing.
---

# hx-team — drive the hx team from Claude Code

`hx` is a harness on herdr: one **leader** (Claude Code · Opus) plans and reviews, several **workers** (agy / Claude / Codex …) code each task in its own git worktree. You are the **controller**: you operate it through the `hx` CLI. You are not the leader and do not write the feature code yourself.

Run `hx` in the **user's shell for the target repo** (`hx -C <repo> ...` or cd there). On Windows use PowerShell/cmd (`hx.cmd`), not Git Bash (its `hx` may point at an old copy). Prefer the Bash/PowerShell tool; never open herdr's TUI (`herdr`, `hx up` attach screens) — read state with the commands below instead.

## First: orient
```
hx status            # dispatcher, worker slots, tasks, accounts
hx mode              # team (PR, user merges) | solo (direct merge + push)
hx ls                # tasks (--all includes finished)
hx epic show         # epics with sub-task progress
```
If `hx status` says *dispatcher not running*, the team is down.

## Confirm with the user before
These spend quota, change shared state, or publish outward — ask first unless the user already told you to do exactly that:
- `hx up "goal"` / `hx down` — starts/stops leader, dispatcher and workers (uses account quota).
- `hx approve T-xxx` — **team mode opens a PR; solo mode merges into the base branch and pushes.** Show the diff and test result first.
- `hx cancel T-xxx --clean`, `hx epic new` / `hx new` (creates GitHub issues in team mode), `hx auth remove|logout`.
- `hx mode team|solo` — **never change it yourself**; the user owns the mode. Only report it.
- Editing `~/.hx/config.json` (tiers, plans, workers).

Never put anything from `~/.hx/accounts/` (tokens, keys) in output, commits, or requests.

## Start / stop
```
cd <repo>                       # must be a git repo (GitHub origin needed in team mode)
hx up "goal"                    # new leader conversation + dispatcher; no goal = resume leader's last chat
hx up --workers 2 "goal"        # slots for this session only (--no-leader: dispatcher only, --force: new workspace)
hx down                         # closes workspaces; running tasks return to the queue
```
Backend: config `mux` = `auto`/`hc`/`herdr` (`hx up --mux hc|herdr` for one start). `hc` shows the leader and each task as tabs of the space `hx · <repo>` in the herdr desktop app (the app window must be open); `herdr` uses the herdr TUI server. `hx peek` and `hx status` work the same on both.

`hx up` hands the goal to the leader, which plans epics/tasks and drives the loop itself. If the leader is running, prefer giving it direction rather than filing tasks behind its back.

## Watch progress (read-only, safe anytime)
```
hx status                       # overview
hx show T-003 [--all]           # spec, reject history, worker report (--all: every attempt)
hx diff T-003                   # branch vs base
hx log T-003 [-n LINES]         # raw worker log (-f follows forever: only in background)
hx peek leader | w1 | T-003     # current screen of a pane
hx accounts                     # per-account usage / cooldowns
hx models --refresh             # tier → model order and availability
hx wait T-003 [T-004 ...] [--any] [--timeout SEC]   # block until finished — run in background or with --timeout, don't hold the turn
```
Dispatcher log: `<repo>/.hx/logs/dispatch.log`.

## Intervene (only when the leader isn't doing it, or the user asks)
```
hx new "title" -t hard|normal|easy [-m model] [-e epic#] [-a T-001] [--backlog] -s "spec"
hx new -i 34 -t normal          # turn existing GitHub issue #34 into a task
hx start T-005                  # backlog → queue
hx reject T-003 "what to fix" [-t hard]   # send back with feedback (optionally raise tier)
hx retry T-003                  # re-queue a failed task
hx cancel T-003 [--clean]
hx approve T-003                # see "Confirm" above
hx sync                         # check now for merged PRs
```
Task-writing rules: small, independently reviewable; tasks touching the same files are chained with `-a`; later phases `--backlog`. Pick the tier by difficulty (hard = Opus/Carbon class, normal = Sonnet class, easy = Hydrogen/Haiku).

## Review before approving
1. `hx show T-xxx` — read the worker report and reject history.
2. `hx diff T-xxx` — read the real diff; check it matches the spec and touches nothing unrelated.
3. Run the project's tests against the task branch (`hx diff` shows the branch; check it out in its worktree), or ask the leader to.
4. Then `hx approve` (after user OK) or `hx reject T-xxx "specific, actionable feedback"`.

## Accounts (workers)
- `hx auth status` / `hx auth test accN` / `hx auth plan` are safe to run.
- `hx auth add` and `hx auth login accN` are **interactive** (browser/code prompt) — tell the user to run them in their own terminal; the `!` prefix doesn't work for these.
- `⚠ blocked` → `hx auth test accN`, follow its link, retry.
- Windows agy accounts keep separate sign-ins via per-account file storage; accounts created before that fix need `hx auth login accN` again.

## Troubleshooting
| Symptom | Do |
|---|---|
| task `failed` | `hx show T-xxx` for the cause, fix the spec, `hx retry` |
| PR merged but next task idle | `hx sync` |
| dispatcher not running | `hx up` (keeps the leader, restarts the dispatcher) |
| nothing starts, accounts exhausted | `hx accounts`, `hx models --refresh` |
| `herdr` not found | herdr **CLI** must be installed (not just the desktop app): `irm https://herdr.dev/install.ps1 \| iex`, then a new terminal |

## Reporting back
Summarize in the user's language: team up/down, mode, per-task state (queued/running/review/merged/failed), anything waiting on the user (PR to merge, auth to redo, approval needed). Quote task IDs.
