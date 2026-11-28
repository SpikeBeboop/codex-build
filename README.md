[English](README.md) | [简体中文](README.zh-CN.md)

# codex-build

An Antigravity skill for delegating implementation and code review to the local Codex CLI. Antigravity clarifies requirements, makes design decisions, and independently verifies the result. Codex applies the approved plan, runs its checks, or performs a read-only review.

## How it works

`handoff.py` → `codex_worker.py` → `codex exec`

- For each dispatch, `handoff.py` opens an ephemeral port on `127.0.0.1` and authenticates requests to its A2A 1.0 JSON-RPC endpoint with a per-run Bearer token. One stream carries the result. The listener closes when the dispatch ends, so the caller can wait without polling.
- The worker injects `developer_instructions` to enforce the anti-defensive execution contract. Codex trusts internal invariants, handles errors at the specified boundaries, runs verification, and reports what it actually changed and checked.
- Execution uses `workspace-write` by default. Native `codex exec review` defaults to `read-only` and accepts uncommitted changes, a base branch, a commit, or a custom review prompt. `--skip-git-repo-check` lets execution run in a non-Git workspace without persisting a trust setting.

## Installation

The cross-platform Python bridge requires Python 3.11+, `uv`, and the `codex` CLI. Run the installer from the repository root in PowerShell. The default target is `%USERPROFILE%\.gemini\config\skills\codex-build`. To choose another directory, use the second command instead.

```powershell
.\install.ps1
.\install.ps1 -TargetDir 'C:\skills\codex-build'
```

## Usage

In Antigravity, type `/codex-build` followed by your request or refer to a plan in the conversation. Requests to write or modify code, implement features, refactor, fix bugs, add tests, or review code also trigger the skill automatically. A plan-only request stops after planning.

For direct use, run these independent examples from the repository root in PowerShell. Set `$project` to the target workspace and `$plan` to an existing UTF-8 plan. Replace the thread ID, commit SHA, and custom prompt path with your own values.

```powershell
$bridge = '.\scripts\handoff.py'
$project = 'C:\work\my-project'
$plan = 'C:\plans\build.md'

uv run --script $bridge --workspace $project --plan $plan --dry-run
uv run --script $bridge --workspace $project --mode exec --plan $plan
uv run --script $bridge --workspace $project --session-id '<thread_id>' --plan $plan
uv run --script $bridge --workspace $project --plan $plan --sandbox workspace-write --ephemeral --timeout 300

uv run --script $bridge --workspace $project --mode review --uncommitted
uv run --script $bridge --workspace $project --mode review --base main
uv run --script $bridge --workspace $project --mode review --commit '<sha>'
uv run --script $bridge --workspace $project --mode review --plan 'C:\plans\review.md'

uv run --script $bridge --check-health '<thread_id>'
uv run --script $bridge --check-health
```

`--dry-run` validates the local executable and arguments without starting Codex. `--ephemeral` skips saving the session. `--timeout` is in seconds. Choose one review target per invocation. For a custom review, supply only `--plan` as the target.

## Session handoff

Reuse the reported `[SESSION]` thread ID for same-phase corrections and send only the changes needed. `--check-health` reads local session files with zero model tokens and no A2A server. With no ID, it inspects the five most recent sessions. Finish and verify the current turn before switching.

| Trigger | When and how to switch |
| --- | --- |
| Compaction limit | At `>= 4` compactions by default, `[HANDOFF_REQUIRED]` signals the warm session to write a handoff. Omit `--session-id` for the next run. |
| Major phase change | `phase_shift_eligible` means context `>= 150K` tokens or `>= 1` compaction. Have the warm session write a handoff when the phase, goal, module, or approach also changes. |
| Cold resume | Check health after `>= 10m` idle. `cache_likely_cold` also requires context `> 150K`. If the phase finished, Antigravity writes the handoff. For interrupted work, resume unless `cold_resume_high_pressure` also applies (context `> 200K` or `>= 3` compactions). |

Record failed approaches and their causes so the next session can avoid them. [Handoff template](resources/handoff-template.md)

## Environment variables

| Variable | Effect when set | Default |
| --- | --- | --- |
| `CODEX_BUILD_MODEL` | Pin the Codex model. | Codex configuration |
| `CODEX_BUILD_REASONING_EFFORT` | Pin reasoning effort to `low`, `medium`, `high`, or `xhigh`. | Codex configuration |
| `CODEX_BUILD_COMPACTION_THRESHOLD` | Set the number of compactions that triggers a handoff (positive integer). | `4` |

## Repository layout

The skill files mirror the installed Antigravity layout. Tests live in `tests/` and run from the repository root.

| Path | Purpose |
| --- | --- |
| `SKILL.md`, `PROMPT.txt` | Antigravity dispatch rules and the short invocation prompt |
| `resources/handoff-template.md` | Seven-section handoff for a new session |
| `scripts/handoff.py`, `scripts/codex_worker.py` | Streaming bridge and CLI entry point, and the worker that invokes Codex |
| `install.ps1` | Copies skill files, resources, and Python scripts into the chosen install directory |
| `tests/test_handoff.py`, `tests/test_codex_worker.py` | Bridge and worker tests |
| `README.md`, `README.zh-CN.md`, `.gitignore` | English and Chinese documentation and Python ignore rules |

## Run the tests

```powershell
uv run --with "a2a-sdk[http-server]==1.3.1" --with "uvicorn==0.54.0" python -m unittest discover -s tests -p "test_*.py" -v
```
