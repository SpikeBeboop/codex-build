---
name: codex-build
description: Trigger on /codex-build or automatically when a request involves writing or modifying code, implementing a feature, refactoring, fixing a bug, adding tests, or reviewing code. Antigravity plans, directs, and independently verifies the work. Local Codex implements changes or runs read-only reviews. Supports immediate execution, plan-only requests, native review, warm same-phase rework, and three triggers for switching sessions.
---

# Antigravity plans and verifies. Codex implements and tests.

As Antigravity, you coordinate the work, make architecture decisions, and verify the result. Delegate frontend and backend implementation and self-tests to local Codex. The bridge injects the anti-defensive execution contract. Settle design trade-offs before dispatch and check the resulting code and behavior yourself.

## 1. Interpret the request and decide what to dispatch

- Read the text after `/codex-build` together with the current conversation. If the user says to execute the plan just agreed on, reuse it.
- If the user wants only a plan or asks to review it first, deliver it and wait. If they request both an overall plan and a build plan, deliver the overall plan first, then the build plan, per the shared convention. If they request implementation, dispatch immediately. If no goal is given, ask only what they want done.
- Dispatch every code change to local Codex via `handoff.py`, even a one-line edit. This applies to explicit and automatic triggers. You own requirements clarification, design decisions, and independent verification.
- Edit project or application code yourself only if the user explicitly asks you to bypass Codex for this task. Never recommend direct editing by Antigravity as the default option.
- Never send Codex an open-ended design question. Read the project's rules, entry points, and call paths, then decide on the approach, data structures, and error boundaries. Unresolved choices invite follow-up questions, disclaimers, and unnecessary fallbacks.

## 2. Write a self-contained build plan and choose when to switch sessions

Reuse an existing UTF-8 Markdown plan or write one in the session's temporary directory (e.g., `<ArtifactDir>/scratch/codex-plan.md`) to keep it out of the target repository. Codex must be able to work from the plan alone.

- Specify expected inputs and outputs, affected files, existing functions and types to reuse, and uncommitted changes to protect. Name the internal invariants Codex can trust. Rule out repeated internal null or type checks, compatibility aliases, and unrequested configuration switches. A few sentences suffice for small tasks.
- Give the exact minimum verification commands. For UI changes, require saved screenshots, file paths, viewport dimensions, and reproduction steps. Inspect the screenshots yourself. Keep high-resolution images out of the executor's context.

**Session handoff.** Never interrupt a turn in progress. Finish and verify it before switching. The report header includes session and usage information when available (`[SESSION]`, `[USAGE]`) and reports health as `[HEALTH]` or `[HANDOFF_REQUIRED]`. For adjustments or rework in the same phase, reuse `[SESSION] thread_id=...` with `--session-id` and send only the corrections unless a trigger applies.

1. **Compaction limit.** `[HANDOFF_REQUIRED]` means compactions reached the threshold (`>= 4` by default, configurable with `CODEX_BUILD_COMPACTION_THRESHOLD`). Have the old session write a handoff in the temporary directory while its cache is warm. Omit `--session-id` to start a new session. Use the [handoff template](./resources/handoff-template.md).
2. **Major phase change.** `phase_shift_eligible` means context is `>= 150K` tokens or compactions are `>= 1`. If you also change phase, switch the main goal or module, or abandon the old approach, have the warm session write the handoff and start a new session. A light session (`< 150K` and `0` compactions) can continue across phases.
3. **Cold or overnight resume.** After `>= 10` minutes, run `--check-health <thread_id>` before resuming (0 tokens). If `cache_likely_cold` (idle `>= 10m` and context `> 150K`) and the previous phase is complete, write the handoff yourself and start a new session to avoid a cold recomputation. For interrupted work, resume by default. Switch only under `cold_resume_high_pressure` (cold cache and either context `> 200K` or compactions `>= 3`).

When switching approaches or sessions, give **failed approaches and their causes** a separate section in the handoff. If the same failure recurs without new evidence, suspend redispatch and report the blocker to the user.

## 3. Dispatch work, run read-only reviews, and wait for completion

Set the absolute paths of the plan and project root in PowerShell and run the installed bridge.

```powershell
$planFile = '<absolute-path-to-plan-file>'
$projectRoot = '<absolute-path-to-project-root>'
$bridge = Join-Path $env:USERPROFILE '.gemini\config\skills\codex-build\scripts\handoff.py'
uv run --script $bridge --workspace $projectRoot --plan $planFile
```

- **Warm resume** — `--session-id '<thread_id>'` continues the same phase.
- **Native review** — the sandbox defaults to `read-only`. Choose `--mode review --uncommitted`, `--mode review --base main`, or `--mode review --commit <sha>`. These targets require no plan. For a custom review, use `--mode review --plan <prompt-file>` alone, without a target flag.
- **Local session health** — `uv run --script $bridge --check-health '<thread_id>'` uses 0 tokens and starts neither A2A nor Codex. Omit the ID to inspect the five most recent sessions.
- **Preflight** — `--dry-run` checks the environment and arguments without a model call.
- **Sandbox and lifetime** — execution defaults to `workspace-write`. Use `--sandbox read-only` for inspection or `--sandbox danger-full-access` only when access outside the workspace (such as a writable cache) or full permissions are necessary. Use `--ephemeral` for a one-off task and `--timeout <seconds>` for an optional deadline.
- **Parallel writes** — when dispatching concurrent changes to the same Git repository, give each task a separate `git worktree` as its `--workspace`.
- **User-controlled settings** — honor `CODEX_BUILD_MODEL`, `CODEX_BUILD_REASONING_EFFORT` (`low|medium|high|xhigh`), and `CODEX_BUILD_COMPACTION_THRESHOLD` when the user sets them. Never downgrade them on your own.

Wait silently for the final report on the single authenticated local A2A stream. The loopback port closes automatically on completion. If the command moves to the background, wait for its completion notification. Never poll or flood the terminal with progress output. After an interruption or timeout, check the original process, `git status`, and `git diff` before deciding whether to resume or redispatch.

## 4. Verify the result independently

A completed A2A stream means Codex returned its report. Perform all four checks yourself.

1. **Code cleanliness.** Inspect `git diff` against the plan. Identify and remove broad `try/except` blocks that swallow errors, redundant internal type or null guards, obsolete compatibility code, and unrequested configuration parameters.
2. **Critical triage.** Check Codex's review findings and extra suggestions against the actual code and call paths. Accept confirmed in-scope defects and reject speculative edge cases, redundant guards, and scope creep.
3. **Behavior and visuals.** Rerun the smallest case that proves the requested behavior. For UI work, use a file-reading tool to inspect the actual screenshots yourself.
4. **Runtime failure gate and reporting.** Distinguish unresolved code defects or implementation blockers from CLI errors, exhausted quotas, or timeouts. Never report completion after a runtime failure. Give the user a concise report in the user's language with separate lists for **Verified Passed**, **Verification Failed**, and **Pending Due to Environment Limits**.
