import argparse
import json
import sys
from pathlib import Path

from codex_worker import (
    VALID_MODES,
    VALID_SANDBOX_MODES,
    check_session_health,
    list_recent_sessions_health,
    run_codex,
)


def dispatch(
    workspace: Path,
    plan: str = '',
    *,
    mode: str = 'exec',
    session_id: str | None = None,
    sandbox: str | None = None,
    ephemeral: bool = False,
    review_uncommitted: bool = False,
    review_base: str | None = None,
    review_commit: str | None = None,
    review_title: str | None = None,
    timeout: float | None = None,
    dry_run: bool = False,
) -> str:
    return run_codex(
        workspace,
        plan,
        mode=mode,
        session_id=session_id,
        sandbox=sandbox,
        ephemeral=ephemeral,
        review_uncommitted=review_uncommitted,
        review_base=review_base,
        review_commit=review_commit,
        review_title=review_title,
        timeout=timeout,
        dry_run=dry_run,
    )


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description='Send a local project plan or review request to Codex CLI.')
    parser.add_argument('--workspace', type=Path, help='Target project directory')
    parser.add_argument('--plan', type=Path, help='UTF-8 plan or custom review prompt file')
    parser.add_argument('--mode', choices=VALID_MODES, default='exec')
    parser.add_argument('--session-id', default=None, help='Existing Codex thread_id to resume')
    parser.add_argument('--sandbox', choices=VALID_SANDBOX_MODES, default=None)
    parser.add_argument('--ephemeral', action='store_true', help='Do not persist Codex session on disk')
    parser.add_argument('--uncommitted', action='store_true', help='Review uncommitted changes (review mode)')
    parser.add_argument('--base', default=None, help='Review changes against base branch (review mode)')
    parser.add_argument('--commit', default=None, help='Review changes introduced by commit SHA (review mode)')
    parser.add_argument('--title', default=None, help='Optional title for review summary (review mode)')
    parser.add_argument('--timeout', type=float, default=None, help='Optional timeout in seconds')
    parser.add_argument('--dry-run', action='store_true', help='Validate local Codex environment and args without running')
    parser.add_argument(
        '--check-health',
        nargs='?',
        const='__TOP__',
        default=None,
        metavar='SESSION_ID',
        help='Zero-token local Codex session health check (omit SESSION_ID to inspect recent sessions)',
    )
    parser.add_argument('--top', type=int, default=5, help='Number of recent sessions to inspect with --check-health')
    args = parser.parse_args(argv)

    try:
        if args.check_health is not None:
            if args.check_health == '__TOP__':
                payload = list_recent_sessions_health(top=args.top)
            else:
                payload = check_session_health(args.check_health)
            print(json.dumps(payload, ensure_ascii=False, indent=2), flush=True)
            return

        if not args.workspace or not args.workspace.is_dir():
            parser.error('--workspace must be an existing project directory')

        plan = ''
        if args.plan is not None:
            plan = args.plan.read_text(encoding='utf-8-sig')
            if not plan.strip():
                raise ValueError('The plan file is empty.')
        elif args.mode == 'exec':
            parser.error('--plan is required in exec mode')

        report = dispatch(
            args.workspace.resolve(),
            plan,
            mode=args.mode,
            session_id=args.session_id,
            sandbox=args.sandbox,
            ephemeral=args.ephemeral,
            review_uncommitted=args.uncommitted,
            review_base=args.base,
            review_commit=args.commit,
            review_title=args.title,
            timeout=args.timeout,
            dry_run=args.dry_run,
        )
        print(report, flush=True)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception as error:
        parser.exit(1, f'Handoff failed: {error}\n')


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8')
    sys.stderr.reconfigure(encoding='utf-8')
    main()
