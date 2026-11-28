import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / 'scripts')
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import handoff


class HandoffTests(unittest.TestCase):
    def test_dispatch_forwards_exec_options_and_returns_report(self):
        workspace = Path.cwd()
        options = dict(mode='exec', session_id='thread', sandbox='read-only', ephemeral=True,
                       timeout=12.5, dry_run=True)
        with patch.object(handoff, 'run_codex', return_value='report') as worker:
            self.assertEqual(handoff.dispatch(workspace, 'plan', **options), 'report')
        worker.assert_called_once_with(workspace, 'plan', **options, review_uncommitted=False,
                                       review_base=None, review_commit=None, review_title=None)

    def test_dispatch_forwards_review_targets_without_a_plan(self):
        workspace = Path.cwd()
        for uncommitted, base, commit in [(True, None, None), (False, 'main', None), (False, None, 'abc123')]:
            options = dict(mode='review', review_uncommitted=uncommitted, review_base=base,
                           review_commit=commit, review_title='Review')
            with self.subTest(options=options), patch.object(handoff, 'run_codex') as worker:
                handoff.dispatch(workspace, **options)
                worker.assert_called_once_with(workspace, '', **options, session_id=None, sandbox=None,
                                               ephemeral=False, timeout=None, dry_run=False)

    def test_main_reads_unicode_bom_plan_and_prints_report(self):
        plan = '检查 "$(example)" ✓'
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'plan.md'
            path.write_text(plan, encoding='utf-8-sig')
            for flags in ([], ['--dry-run']):
                with self.subTest(flags=flags), redirect_stdout(StringIO()) as output, \
                        patch.object(handoff, 'dispatch', return_value='完成 ✓') as dispatch:
                    handoff.main(['--workspace', directory, '--plan', str(path), *flags])
                    self.assertEqual(dispatch.call_args.args, (path.parent.resolve(), plan))
                    self.assertEqual(dispatch.call_args.kwargs['dry_run'], bool(flags))
                    self.assertEqual(output.getvalue(), '完成 ✓\n')

    def test_main_prints_recent_sessions_as_json(self):
        payload = [{'session_id': 'recent'}]
        with patch.object(handoff, 'list_recent_sessions_health', return_value=payload) as recent, \
                redirect_stdout(StringIO()) as output:
            handoff.main(['--check-health', '--top', '2'])
        recent.assert_called_once_with(top=2)
        self.assertEqual(json.loads(output.getvalue()), payload)

    def test_main_prints_one_session_as_json(self):
        payload = {'session_id': 'thread'}
        with patch.object(handoff, 'check_session_health', return_value=payload) as health, \
                redirect_stdout(StringIO()) as output:
            handoff.main(['--check-health', 'thread'])
        health.assert_called_once_with('thread')
        self.assertEqual(json.loads(output.getvalue()), payload)

    def test_main_reports_worker_failure(self):
        with patch.object(handoff, 'run_codex', side_effect=RuntimeError('worker failed')), \
                redirect_stderr(StringIO()) as errors, self.assertRaises(SystemExit) as failure:
            handoff.main(['--workspace', '.', '--mode', 'review', '--uncommitted'])
        self.assertEqual(failure.exception.code, 1)
        self.assertEqual(errors.getvalue(), 'Handoff failed: worker failed\n')

    def test_main_rejects_empty_plan(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / 'empty.md'
            path.touch()
            with redirect_stderr(StringIO()) as errors, self.assertRaises(SystemExit) as failure:
                handoff.main(['--workspace', directory, '--plan', str(path)])
        self.assertEqual(failure.exception.code, 1)
        self.assertEqual(errors.getvalue(), 'Handoff failed: The plan file is empty.\n')
