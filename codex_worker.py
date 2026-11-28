import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

VALID_MODES = ("exec", "review")
VALID_SANDBOX_MODES = ("read-only", "workspace-write", "danger-full-access")
VALID_REASONING_EFFORTS = ("low", "medium", "high", "xhigh")

DEFAULT_COMPACTION_THRESHOLD = 4
PHASE_SHIFT_CONTEXT_TOKENS = 150_000
COLD_IDLE_MINUTES = 10.0
COLD_RESUME_HIGH_CONTEXT_TOKENS = 200_000

EXECUTOR_INSTRUCTIONS = """You are the non-interactive code executor dispatched by Antigravity. Requirements, architecture, and plan approval are settled upstream. Treat the input as the approved build plan. Make the changes and run verification.

Role and interactive gates
- Never trigger or follow interactive questioning or planning skills such as brainstorming, grill-me, grilling, writing-plans, or using-superpowers.
- Never ask for confirmation or permission, redesign the solution, or stop at verbal advice. Stop and report the blocker only when progress is impossible, for example because credentials are missing, a target path does not exist and cannot be inferred from the repository, or a conflict would cause data loss.

Anti-Defensive Coding Rules
1. Trust internal contracts. For calls within the repository, rely on established types and caller invariants. Do not add redundant isinstance or hasattr checks, getattr defaults, chains of null checks, or unfounded fallbacks for known internal parameters.
2. Fail-Fast. Never hide errors with broad try/except blocks, silent pass statements, or fake defaults. Handle specific exceptions only at real external boundaries (user input, networks, external processes, or unreliable file I/O) and only when the plan or existing architecture requires it.
3. Implement only the requested behavior. Do not add compatibility aliases, legacy path fallbacks, unrequested settings, switches or optional parameters, single-use wrappers, or abstractions for future extensions. Delete obsolete code without leaving commented-out remnants.
4. Make the smallest direct change. Reuse existing tools, types, and conventions. Leave unrelated code alone.

Context and screenshots
- Never dump large files, long logs, or broad search results to the terminal. Read line ranges and use short commands to filter for relevant results.
- Antigravity inspects high-resolution and 2K screenshots. Unless the plan explicitly asks you to inspect them, keep the full-size images out of your context. Save the screenshots and return their paths, viewport dimensions, and reproduction steps.

Final report
- Omit pleasantries, disclaimers, hedging, restatements of the requirements, and unsolicited risk lectures.
- Report exactly three concise factual items in English:
  1. Modified files: give each path and one sentence describing the actual change.
  2. Verification results: give the exact commands executed, their exit codes, and key outcomes.
  3. Blockers or unverified items: list only objective environment limits or hard blockers. Write None if all checks passed."""

_CONFIG_CLI_RE = re.compile(r"""CODEX_CLI_PATH\s*=\s*['"]([^'"]+)['"]""")
_SAFE_STDERR_RE = re.compile(r"^(?:error|fatal|caused by)\s*:", re.IGNORECASE)
_NOISE_STDERR_RE = re.compile(
    r"(?:rmcp::transport::worker|failed to load skill|failed to refresh available models)",
    re.IGNORECASE,
)
_SESSION_UUID_RE = re.compile(
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl$",
    re.IGNORECASE,
)


def resolve_env_config() -> tuple[str | None, str | None, int]:
    model = os.environ.get("CODEX_BUILD_MODEL", "").strip() or None
    reasoning = os.environ.get("CODEX_BUILD_REASONING_EFFORT", "").strip() or None
    if reasoning is not None and reasoning not in VALID_REASONING_EFFORTS:
        raise ValueError(
            f"Unsupported CODEX_BUILD_REASONING_EFFORT: {reasoning}. "
            f"Expected one of {', '.join(VALID_REASONING_EFFORTS)}."
        )

    raw_threshold = os.environ.get("CODEX_BUILD_COMPACTION_THRESHOLD", "").strip()
    if raw_threshold:
        try:
            threshold = int(raw_threshold)
        except ValueError as err:
            raise ValueError(
                f"Invalid CODEX_BUILD_COMPACTION_THRESHOLD: {raw_threshold}. Expected a positive integer."
            ) from err
        if threshold < 1:
            raise ValueError(
                f"Invalid CODEX_BUILD_COMPACTION_THRESHOLD: {raw_threshold}. Expected a positive integer."
            )
    else:
        threshold = DEFAULT_COMPACTION_THRESHOLD

    return model, reasoning, threshold


def _codex_executable() -> str:
    if os.name == "nt":
        for entry in os.get_exec_path():
            directory = Path(entry)
            if not directory.is_absolute():
                continue
            native = directory / "codex.exe"
            if native.is_file():
                return str(native)
            if (directory / "codex.cmd").is_file():
                package = directory / "node_modules/@openai/codex/node_modules/@openai"
                for binary in package.glob("codex-win32-*/vendor/*-pc-windows-msvc/bin/codex.exe"):
                    if binary.is_file():
                        return str(binary)

        config_path = Path.home() / ".codex" / "config.toml"
        if config_path.is_file():
            text = config_path.read_text(encoding="utf-8", errors="ignore")
            match = _CONFIG_CLI_RE.search(text)
            if match and Path(match.group(1)).is_file():
                return str(Path(match.group(1)))

        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            local_root = Path(local_app_data)
            bin_root = local_root / "OpenAI" / "Codex" / "bin"
            if bin_root.is_dir():
                candidates = [p for p in bin_root.rglob("codex.exe") if p.is_file()]
                if candidates:
                    candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                    return str(candidates[0])
            win_apps = local_root / "Microsoft" / "WindowsApps" / "codex.exe"
            if win_apps.is_file():
                return str(win_apps)

        program_files = os.environ.get("ProgramFiles")
        if program_files:
            appx_root = Path(program_files) / "WindowsApps"
            if appx_root.is_dir():
                try:
                    appx_candidates = [
                        p
                        for p in appx_root.glob("OpenAI.Codex*/app/resources/codex.exe")
                        if p.is_file()
                    ]
                except OSError:
                    appx_candidates = []
                if appx_candidates:
                    appx_candidates.sort(key=lambda p: p.stat().st_mtime, reverse=True)
                    return str(appx_candidates[0])
    else:
        native = shutil.which("codex")
        if native:
            return native
    raise FileNotFoundError("Install Codex CLI and put its native executable or npm launcher on PATH.")


def _parse_json_events(stdout_bytes: bytes | None) -> tuple[str | None, dict[str, int] | None, list[str]]:
    if not stdout_bytes:
        return None, None, []
    thread_id: str | None = None
    usage: dict[str, int] | None = None
    errors: list[str] = []
    for raw_line in stdout_bytes.decode("utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        event_type = event.get("type")
        if event_type == "thread.started" and not thread_id:
            candidate = event.get("thread_id")
            if isinstance(candidate, str) and candidate.strip():
                thread_id = candidate.strip()
        elif event_type == "turn.completed":
            raw_usage = event.get("usage")
            if isinstance(raw_usage, dict):
                extracted = {
                    key: raw_usage[key]
                    for key in ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")
                    if isinstance(raw_usage.get(key), int)
                }
                if extracted:
                    usage = extracted
        elif event_type == "turn.failed":
            err = event.get("error")
            msg = err.get("message") if isinstance(err, dict) else None
            if isinstance(msg, str) and msg.strip():
                errors.append(msg.strip())
        elif event_type == "error":
            msg = event.get("message")
            if isinstance(msg, str) and msg.strip():
                errors.append(msg.strip())
    return thread_id, usage, errors


def _extract_safe_cli_error(stderr_bytes: bytes | None, plan: str) -> str | None:
    if not stderr_bytes:
        return None
    lines: list[str] = []
    for raw_line in stderr_bytes.decode("utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or _NOISE_STDERR_RE.search(line):
            continue
        if _SAFE_STDERR_RE.match(line):
            if plan and plan in line:
                line = line.replace(plan, "<redacted>")
            lines.append(line[:240])
    return " | ".join(lines[:3]) if lines else None


def _default_sessions_dir() -> Path:
    codex_home = os.environ.get("CODEX_HOME", "").strip()
    if codex_home:
        return Path(codex_home) / "sessions"
    return Path.home() / ".codex" / "sessions"


def _inspect_rollout_file(
    rollout_file: Path,
    *,
    threshold: int,
    now_ts: float | None = None,
) -> dict[str, Any]:
    compactions = 0
    last_token_line: str | None = None
    match = _SESSION_UUID_RE.search(rollout_file.name)
    resolved_id = match.group(1) if match else rollout_file.stem

    with rollout_file.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if '"type":"compacted"' in line or '"type": "compacted"' in line:
                compactions += 1
            elif '"type":"token_usage_record"' in line or '"type": "token_usage_record"' in line:
                last_token_line = line

    last_context_tokens: int | None = None
    cumulative_thread_tokens: int | None = None
    if last_token_line:
        try:
            parsed = json.loads(last_token_line)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            payload = parsed.get("payload")
            if isinstance(payload, dict):
                usage = payload.get("usage")
                if isinstance(usage, dict) and isinstance(usage.get("input_tokens"), int):
                    last_context_tokens = usage["input_tokens"]
                thread_usage = payload.get("thread_token_usage")
                if isinstance(thread_usage, dict) and isinstance(thread_usage.get("total_tokens"), int):
                    cumulative_thread_tokens = thread_usage["total_tokens"]

    stat = rollout_file.stat()
    now = time.time() if now_ts is None else now_ts
    idle_minutes = max(0.0, round((now - stat.st_mtime) / 60.0, 1))
    needs_handoff = compactions >= threshold
    phase_shift_eligible = (
        last_context_tokens is not None and last_context_tokens >= PHASE_SHIFT_CONTEXT_TOKENS
    ) or compactions >= 1
    cache_likely_cold = (
        idle_minutes >= COLD_IDLE_MINUTES
        and last_context_tokens is not None
        and last_context_tokens > PHASE_SHIFT_CONTEXT_TOKENS
    )
    cold_resume_high_pressure = cache_likely_cold and (
        (last_context_tokens is not None and last_context_tokens > COLD_RESUME_HIGH_CONTEXT_TOKENS)
        or compactions >= 3
    )

    return {
        "session_id": resolved_id,
        "rollout_file": str(rollout_file),
        "compaction_count": compactions,
        "threshold": threshold,
        "needs_handoff": needs_handoff,
        "phase_shift_eligible": phase_shift_eligible,
        "idle_minutes": idle_minutes,
        "cache_likely_cold": cache_likely_cold,
        "cold_resume_high_pressure": cold_resume_high_pressure,
        "last_context_tokens": last_context_tokens,
        "cumulative_thread_tokens": cumulative_thread_tokens,
        "file_size_mb": round(stat.st_size / (1024 * 1024), 2),
    }


def check_session_health(
    session_id: str,
    *,
    sessions_dir: Path | None = None,
    threshold: int | None = None,
    now_ts: float | None = None,
) -> dict[str, Any]:
    normalized = session_id.strip()
    if not normalized or normalized.startswith("-"):
        raise ValueError("session_id must be a non-empty session identifier.")
    if threshold is None:
        _, _, threshold = resolve_env_config()

    root = Path(sessions_dir) if sessions_dir is not None else _default_sessions_dir()
    if root.is_dir():
        matches = [p for p in root.rglob(f"*{normalized}*.jsonl") if p.is_file()]
        if matches:
            matches.sort(key=lambda p: p.stat().st_mtime, reverse=True)
            return _inspect_rollout_file(matches[0], threshold=threshold, now_ts=now_ts)

    return {
        "session_id": normalized,
        "rollout_file": None,
        "compaction_count": 0,
        "threshold": threshold,
        "needs_handoff": False,
        "phase_shift_eligible": False,
        "idle_minutes": 0.0,
        "cache_likely_cold": False,
        "cold_resume_high_pressure": False,
        "last_context_tokens": None,
        "cumulative_thread_tokens": None,
        "file_size_mb": 0.0,
        "note": "No persisted rollout file found (session may be ephemeral or not yet flushed).",
    }


def list_recent_sessions_health(
    *,
    top: int = 5,
    sessions_dir: Path | None = None,
    threshold: int | None = None,
    now_ts: float | None = None,
) -> list[dict[str, Any]]:
    if top < 1:
        raise ValueError("top must be >= 1.")
    if threshold is None:
        _, _, threshold = resolve_env_config()

    root = Path(sessions_dir) if sessions_dir is not None else _default_sessions_dir()
    if not root.is_dir():
        return []
    files = [p for p in root.rglob("*.jsonl") if p.is_file()]
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    return [_inspect_rollout_file(f, threshold=threshold, now_ts=now_ts) for f in files[:top]]


def format_usage_line(usage: dict[str, int] | None) -> str | None:
    if not usage:
        return None
    parts: list[str] = []
    if "input_tokens" in usage:
        parts.append(f"input={usage['input_tokens']}")
    if "cached_input_tokens" in usage:
        parts.append(f"cached={usage['cached_input_tokens']}")
    if "output_tokens" in usage:
        parts.append(f"output={usage['output_tokens']}")
    if "reasoning_output_tokens" in usage:
        parts.append(f"reasoning={usage['reasoning_output_tokens']}")
    return f"[USAGE] {' '.join(parts)}" if parts else None


def format_health_line(health: dict[str, Any] | None) -> str | None:
    if not health or not health.get("rollout_file"):
        return None
    tag = "[HANDOFF_REQUIRED]" if health["needs_handoff"] else "[HEALTH]"
    ctx = health["last_context_tokens"]
    ctx_str = f"{round(ctx / 1000)}K" if isinstance(ctx, int) else "n/a"
    flags = [
        name
        for name in (
            "needs_handoff",
            "phase_shift_eligible",
            "cache_likely_cold",
            "cold_resume_high_pressure",
        )
        if health.get(name)
    ]
    flag_str = ",".join(flags) if flags else "ok"
    return (
        f"{tag} compactions={health['compaction_count']}/{health['threshold']} "
        f"context={ctx_str} idle={health['idle_minutes']}m flags={flag_str}"
    )


def _validate_and_build_argv(
    executable: str,
    workspace: Path,
    plan: str,
    report_path: Path,
    *,
    mode: str,
    session_id: str | None,
    sandbox: str,
    ephemeral: bool,
    review_uncommitted: bool,
    review_base: str | None,
    review_commit: str | None,
    review_title: str | None,
    model: str | None,
    reasoning: str | None,
) -> tuple[list[str], str | None, bool]:
    if mode not in VALID_MODES:
        raise ValueError(f"Unsupported mode: {mode}")
    if sandbox not in VALID_SANDBOX_MODES:
        raise ValueError(f"Unsupported sandbox mode: {sandbox}")

    normalized_session: str | None = None
    if session_id is not None:
        normalized_session = session_id.strip()
        if not normalized_session or normalized_session.startswith("-"):
            raise ValueError("session_id must be a non-empty session identifier.")

    has_plan = isinstance(plan, str) and bool(plan.strip())
    review_targets = sum(bool(x) for x in (review_uncommitted, review_base, review_commit))

    if mode == "exec":
        if not has_plan:
            raise ValueError("Codex plan must contain text.")
        if review_targets or review_title:
            raise ValueError("Review options require mode='review'.")
    else:
        if normalized_session is not None:
            raise ValueError("session_id cannot be used with mode='review'.")
        if review_targets > 1:
            raise ValueError("Specify at most one of review_uncommitted, review_base, or review_commit.")
        if review_targets == 0 and not has_plan:
            raise ValueError("Review mode requires --uncommitted/--base/--commit or a non-empty plan.")
        if review_targets == 1 and has_plan:
            raise ValueError("Review mode cannot combine --uncommitted/--base/--commit with a custom plan.")

    dev_instructions_cfg = f"developer_instructions={json.dumps(EXECUTOR_INSTRUCTIONS, ensure_ascii=False)}"
    argv = [
        executable,
        "--ask-for-approval",
        "never",
        "--sandbox",
        sandbox,
        "--cd",
        str(workspace),
        "-c",
        dev_instructions_cfg,
    ]
    if model:
        argv.extend(["-c", f"model={json.dumps(model, ensure_ascii=False)}"])
    if reasoning:
        argv.extend(["-c", f"model_reasoning_effort={json.dumps(reasoning, ensure_ascii=False)}"])

    argv.append("exec")
    if mode == "review":
        argv.append("review")
        if review_uncommitted:
            argv.append("--uncommitted")
        elif review_base:
            argv.extend(["--base", review_base.strip()])
        elif review_commit:
            argv.extend(["--commit", review_commit.strip()])
        if review_title:
            argv.extend(["--title", review_title.strip()])
    elif normalized_session:
        argv.append("resume")

    if ephemeral:
        argv.append("--ephemeral")

    argv.extend([
        "--json",
        "--skip-git-repo-check",
        "--disable",
        "multi_agent",
        "--disable",
        "multi_agent_v2",
        "--output-last-message",
        str(report_path),
    ])

    uses_stdin = False
    if mode == "exec":
        if normalized_session:
            argv.append(normalized_session)
        argv.append("-")
        uses_stdin = True
    elif has_plan:
        argv.append("-")
        uses_stdin = True

    return argv, normalized_session, uses_stdin


def run_codex(
    workspace: Path,
    plan: str = "",
    *,
    mode: str = "exec",
    session_id: str | None = None,
    sandbox: str | None = None,
    ephemeral: bool = False,
    review_uncommitted: bool = False,
    review_base: str | None = None,
    review_commit: str | None = None,
    review_title: str | None = None,
    timeout: float | None = None,
    dry_run: bool = False,
    sessions_dir: Path | None = None,
) -> str:
    workspace = Path(workspace).resolve()
    if not workspace.is_dir():
        raise ValueError("Codex workspace must be an existing directory.")
    if timeout is not None and timeout <= 0:
        raise ValueError("timeout must be a positive number of seconds.")

    effective_sandbox = sandbox if sandbox is not None else ("read-only" if mode == "review" else "workspace-write")
    model, reasoning, threshold = resolve_env_config()
    executable = _codex_executable()

    if dry_run:
        argv, normalized_session, uses_stdin = _validate_and_build_argv(
            executable,
            workspace,
            plan,
            Path("<temp-report>"),
            mode=mode,
            session_id=session_id,
            sandbox=effective_sandbox,
            ephemeral=ephemeral,
            review_uncommitted=review_uncommitted,
            review_base=review_base,
            review_commit=review_commit,
            review_title=review_title,
            model=model,
            reasoning=reasoning,
        )
        summary = [
            "[DRY-RUN] Codex preflight OK",
            f"executable={executable}",
            f"workspace={workspace}",
            f"mode={mode} sandbox={effective_sandbox} ephemeral={ephemeral}",
            f"model={model or '<config.toml>'} reasoning={reasoning or '<config.toml>'} compaction_threshold={threshold}",
            f"session_id={normalized_session or '<new>'} stdin_plan={uses_stdin}",
            f"argv={' '.join(argv[:6])} ... ({len(argv)} args)",
        ]
        return "\n".join(summary)

    with tempfile.NamedTemporaryFile(prefix="codex-report-", suffix=".txt", delete=False) as report:
        report_path = Path(report.name)
    try:
        argv, normalized_session, uses_stdin = _validate_and_build_argv(
            executable,
            workspace,
            plan,
            report_path,
            mode=mode,
            session_id=session_id,
            sandbox=effective_sandbox,
            ephemeral=ephemeral,
            review_uncommitted=review_uncommitted,
            review_base=review_base,
            review_commit=review_commit,
            review_title=review_title,
            model=model,
            reasoning=reasoning,
        )

        try:
            result = subprocess.run(
                argv,
                cwd=workspace,
                input=plan.encode("utf-8") if uses_stdin else None,
                capture_output=True,
                timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except subprocess.TimeoutExpired as err:
            raise RuntimeError(
                f"Codex timed out after {timeout}s. Check git status/diff and running processes before resuming."
            ) from err

        thread_id, usage, event_errors = _parse_json_events(result.stdout)
        if result.returncode:
            detail = " | ".join(event_errors[:2]) or _extract_safe_cli_error(result.stderr, plan)
            suffix = f" Detail: {detail}" if detail else " Check workspace trust and Codex login status."
            raise RuntimeError(f"Codex exited with code {result.returncode}.{suffix}")

        message = report_path.read_text(encoding="utf-8").strip()
        if not message:
            raise RuntimeError("Codex returned an empty final report.")

        effective_session = thread_id or normalized_session
        headers: list[str] = []
        if effective_session and not ephemeral:
            headers.append(f"[SESSION] thread_id={effective_session}")
        usage_line = format_usage_line(usage)
        if usage_line:
            headers.append(usage_line)
        if effective_session and not ephemeral:
            health = check_session_health(effective_session, sessions_dir=sessions_dir, threshold=threshold)
            health_line = format_health_line(health)
            if health_line:
                headers.append(health_line)

        if headers:
            return "\n".join(headers) + f"\n\n{message}"
        return message
    finally:
        report_path.unlink(missing_ok=True)
