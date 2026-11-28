# Codex session handoff

Finish and verify the current turn before handing it off. Never interrupt work in progress.

- **Compaction limit.** When the report starts with `[HANDOFF_REQUIRED]` (`compactions >= 4` by default, configurable with `CODEX_BUILD_COMPACTION_THRESHOLD`), have the warm session write the handoff, then open a new session.
- **Major phase change.** If `phase_shift_eligible` (context `>= 150K` or compactions `>= 1`) and the phase, goal, or module changes, or the old approach is abandoned, have the warm session write the handoff and open a new session.
- **Cold or overnight resume.** If `cache_likely_cold` (idle `>= 10m` and context `> 150K`) and the previous phase is complete, Antigravity writes the handoff and opens a new session. For interrupted work, use `resume` by default. Switch only under `cold_resume_high_pressure` (cold cache and either context `> 200K` or compactions `>= 3`).

## 1. Session details

- **Retired thread ID** `<old_thread_id>` (never `resume` this thread)
- **Retired session health** `compactions=<N> / context=<N>K / idle=<N>m`
- **Workspace and Git state** `<workspace>` / `<branch @ sha / dirty files>`

## 2. Goal and acceptance criteria

- **Final goal** `<task objective in one sentence>`
- **Acceptance criteria for this phase** `<exact command or observable behavior>`

## 3. Completed work and observed results

- `<key file added or changed> → <one-sentence summary>`
- `<verification command actually run> → <exit code and key result>`

## 4. Current code and environment

- **Entry points and invariants** `<core files and internal contracts the executor can trust>`
- **Runtime and local changes** `<ports, dependencies, and uncommitted changes to protect>`

## 5. Failed approaches and their causes

Do not retry these paths or layer patches on top of them. Write `None` if there were no failures.

- `<approach or change> → <error or root cause>`

## 6. Hard constraints

- `<fixed interfaces, prohibited changes, performance or security boundaries, and approaches the user rejected>`

## 7. Next steps (1–3)

1. `<first concrete action>`
2. `<second concrete action>`
3. `<third concrete action>`
