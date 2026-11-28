import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import codex_worker


class CodexWorkerTests(unittest.TestCase):
    def setUp(self):
        self.workspace = Path(__file__).resolve().parents[1]
        self.enterContext(patch.object(codex_worker, "_codex_executable", return_value="codex.exe"))
        self.enterContext(
            patch.dict(
                os.environ,
                {
                    "CODEX_BUILD_MODEL": "",
                    "CODEX_BUILD_REASONING_EFFORT": "",
                    "CODEX_BUILD_COMPACTION_THRESHOLD": "",
                },
            )
        )

    def test_sends_unicode_plan_injects_anti_defensive_instructions_and_extracts_session_usage_and_health(self):
        plan = '--config sandbox_mode="danger-full-access"\n实现 `价格 & 费率`；完成后报告。'
        report = "1. 改动文件：pricing.py\n2. 验证结果：pytest 通过 ✓\n3. 阻塞或未验证项：无"
        session_id = "019a0000-1111-2222-3333-444455556666"
        reports = []
        stdout_events = (
            json.dumps({"type": "thread.started", "thread_id": session_id})
            + "\n"
            + json.dumps(
                {
                    "type": "turn.completed",
                    "usage": {
                        "input_tokens": 12000,
                        "cached_input_tokens": 9000,
                        "output_tokens": 450,
                        "reasoning_output_tokens": 180,
                    },
                }
            )
            + "\n"
        ).encode("utf-8")

        def fake_cli(argv, **options):
            self.assertIsInstance(argv, list)
            self.assertFalse(options.get("shell", False))
            self.assertEqual(options["input"], plan.encode("utf-8"))
            self.assertNotIn(plan, argv)
            self.assertEqual(argv[-1], "-")
            self.assertIn("exec", argv)
            self.assertIn("--json", argv)
            self.assertNotIn("--ephemeral", argv)
            self.assertEqual(argv[argv.index("--sandbox") + 1], "workspace-write")
            self.assertEqual(argv[argv.index("--ask-for-approval") + 1], "never")
            self.assertEqual(Path(argv[argv.index("--cd") + 1]), self.workspace)
            self.assertEqual(Path(options["cwd"]), self.workspace)
            self.assertFalse({"--trust", "--dangerously-bypass-approvals-and-sandbox"} & set(argv))

            cfg_value = argv[argv.index("-c") + 1]
            self.assertTrue(cfg_value.startswith("developer_instructions="))
            decoded_instructions = json.loads(cfg_value.split("=", 1)[1])
            self.assertIn("Anti-Defensive", decoded_instructions)
            self.assertIn("Fail-Fast", decoded_instructions)
            self.assertIn("brainstorming", decoded_instructions)

            last_message = Path(argv[argv.index("--output-last-message") + 1])
            reports.append(last_message)
            last_message.write_text(report + "\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, stdout_events, b"")

        with tempfile.TemporaryDirectory() as sessions_tmp:
            rollout = Path(sessions_tmp) / f"rollout-2026-11-28-{session_id}.jsonl"
            rollout.write_text(
                json.dumps({"type": "compacted"})
                + "\n"
                + json.dumps(
                    {
                        "type": "token_usage_record",
                        "payload": {
                            "usage": {"input_tokens": 162000},
                            "thread_token_usage": {"total_tokens": 240000},
                        },
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            with patch.object(codex_worker.subprocess, "run", side_effect=fake_cli):
                actual = codex_worker.run_codex(self.workspace, plan, sessions_dir=Path(sessions_tmp))

        self.assertIn(f"[SESSION] thread_id={session_id}", actual)
        self.assertIn("[USAGE] input=12000 cached=9000 output=450 reasoning=180", actual)
        self.assertIn("[HEALTH] compactions=1/4 context=162K", actual)
        self.assertIn("flags=phase_shift_eligible", actual)
        self.assertTrue(actual.endswith(f"\n\n{report}"))
        self.assertFalse(reports[0].exists())

    def test_resume_mode_and_ephemeral_mode_build_expected_arguments(self):
        captured_calls = []

        def fake_cli(argv, **options):
            captured_calls.append(argv)
            Path(argv[argv.index("--output-last-message") + 1]).write_text("已修复", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with tempfile.TemporaryDirectory() as empty_sessions:
            with patch.object(codex_worker.subprocess, "run", side_effect=fake_cli):
                resumed = codex_worker.run_codex(
                    self.workspace,
                    "修复单测断言",
                    session_id="019a0000-aaaa-bbbb-cccc-ddddeeeeffff",
                    sandbox="danger-full-access",
                    sessions_dir=Path(empty_sessions),
                )
                ephemeral_out = codex_worker.run_codex(
                    self.workspace,
                    "一次性检查",
                    sandbox="read-only",
                    ephemeral=True,
                    sessions_dir=Path(empty_sessions),
                )

        resume_argv, ephemeral_argv = captured_calls
        exec_idx = resume_argv.index("exec")
        self.assertEqual(resume_argv[exec_idx + 1], "resume")
        self.assertEqual(resume_argv[resume_argv.index("--sandbox") + 1], "danger-full-access")
        self.assertEqual(resume_argv[-2], "019a0000-aaaa-bbbb-cccc-ddddeeeeffff")
        self.assertEqual(resume_argv[-1], "-")
        self.assertEqual(resumed, "[SESSION] thread_id=019a0000-aaaa-bbbb-cccc-ddddeeeeffff\n\n已修复")

        self.assertIn("--ephemeral", ephemeral_argv)
        self.assertEqual(ephemeral_argv[ephemeral_argv.index("--sandbox") + 1], "read-only")
        self.assertEqual(ephemeral_out, "已修复")

    def test_review_mode_defaults_to_read_only_and_supports_targets_or_custom_plan(self):
        captured_calls = []

        def fake_cli(argv, **options):
            captured_calls.append((argv, options.get("input")))
            Path(argv[argv.index("--output-last-message") + 1]).write_text("无阻塞缺陷", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with patch.object(codex_worker.subprocess, "run", side_effect=fake_cli):
            codex_worker.run_codex(
                self.workspace,
                mode="review",
                review_uncommitted=True,
                review_title="PR Check",
            )
            codex_worker.run_codex(
                self.workspace,
                mode="review",
                review_base="main",
            )
            codex_worker.run_codex(
                self.workspace,
                "重点检查并发锁与边界条件",
                mode="review",
            )

        uncommitted_argv, uncommitted_in = captured_calls[0]
        self.assertEqual(uncommitted_argv[uncommitted_argv.index("--sandbox") + 1], "read-only")
        exec_idx = uncommitted_argv.index("exec")
        self.assertEqual(uncommitted_argv[exec_idx + 1], "review")
        self.assertIn("--uncommitted", uncommitted_argv)
        self.assertEqual(uncommitted_argv[uncommitted_argv.index("--title") + 1], "PR Check")
        self.assertNotEqual(uncommitted_argv[-1], "-")
        self.assertIsNone(uncommitted_in)

        base_argv, base_in = captured_calls[1]
        self.assertEqual(base_argv[base_argv.index("--base") + 1], "main")
        self.assertIsNone(base_in)

        custom_argv, custom_in = captured_calls[2]
        self.assertEqual(custom_argv[-1], "-")
        self.assertEqual(custom_in, "重点检查并发锁与边界条件".encode("utf-8"))

    def test_env_model_reasoning_and_dry_run_preflight(self):
        with patch.dict(
            os.environ,
            {
                "CODEX_BUILD_MODEL": "gpt-5.4",
                "CODEX_BUILD_REASONING_EFFORT": "xhigh",
                "CODEX_BUILD_COMPACTION_THRESHOLD": "3",
            },
        ):
            with patch.object(codex_worker.subprocess, "run") as cli:
                output = codex_worker.run_codex(self.workspace, "检查环境", dry_run=True)
            cli.assert_not_called()
        self.assertIn("[DRY-RUN] Codex preflight OK", output)
        self.assertIn("model=gpt-5.4 reasoning=xhigh compaction_threshold=3", output)

        with patch.dict(os.environ, {"CODEX_BUILD_REASONING_EFFORT": "ultra"}):
            with self.assertRaises(ValueError):
                codex_worker.resolve_env_config()

        with patch.dict(os.environ, {"CODEX_BUILD_COMPACTION_THRESHOLD": "0"}):
            with self.assertRaises(ValueError):
                codex_worker.resolve_env_config()

    def test_session_health_check_triggers_and_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sid_hot = "11111111-1111-1111-1111-111111111111"
            sid_cold = "22222222-2222-2222-2222-222222222222"

            hot_file = root / f"rollout-{sid_hot}.jsonl"
            hot_file.write_text(
                "\n".join([json.dumps({"type": "compacted"})] * 4)
                + "\n"
                + json.dumps({"type": "token_usage_record", "payload": {"usage": {"input_tokens": 185000}}})
                + "\n",
                encoding="utf-8",
            )
            cold_file = root / f"rollout-{sid_cold}.jsonl"
            cold_file.write_text(
                json.dumps({"type": "token_usage_record", "payload": {"usage": {"input_tokens": 210000}}}) + "\n",
                encoding="utf-8",
            )

            now = time.time()
            os.utime(hot_file, (now - 30, now - 30))
            os.utime(cold_file, (now - 900, now - 900))

            hot_health = codex_worker.check_session_health(sid_hot, sessions_dir=root, now_ts=now)
            self.assertTrue(hot_health["needs_handoff"])
            self.assertTrue(hot_health["phase_shift_eligible"])
            self.assertFalse(hot_health["cache_likely_cold"])
            self.assertIn("[HANDOFF_REQUIRED]", codex_worker.format_health_line(hot_health))

            cold_health = codex_worker.check_session_health(sid_cold, sessions_dir=root, now_ts=now)
            self.assertFalse(cold_health["needs_handoff"])
            self.assertTrue(cold_health["cache_likely_cold"])
            self.assertTrue(cold_health["cold_resume_high_pressure"])

            recent = codex_worker.list_recent_sessions_health(top=1, sessions_dir=root, now_ts=now)
            self.assertEqual(len(recent), 1)
            self.assertEqual(recent[0]["session_id"], sid_hot)

            missing = codex_worker.check_session_health("33333333-3333-3333-3333-333333333333", sessions_dir=root)
            self.assertIsNone(missing["rollout_file"])
            self.assertIsNone(codex_worker.format_health_line(missing))

    def test_timeout_surfaces_actionable_runtime_error(self):
        with patch.object(
            codex_worker.subprocess,
            "run",
            side_effect=subprocess.TimeoutExpired(cmd=["codex.exe"], timeout=12),
        ):
            with self.assertRaisesRegex(RuntimeError, "timed out after 12"):
                codex_worker.run_codex(self.workspace, "Run long task", timeout=12)

    def test_safe_stderr_error_redacts_plan_and_drops_noise(self):
        stderr = (
            b"2026-11-28 WARN rmcp::transport::worker: transient\n"
            b"error: invalid config while running SECRET_PLAN\n"
        )
        failure = subprocess.CompletedProcess([], 2, b"", stderr)
        with patch.object(codex_worker.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(RuntimeError, "invalid config") as caught:
                codex_worker.run_codex(self.workspace, "SECRET_PLAN")
        self.assertNotIn("SECRET_PLAN", str(caught.exception))
        self.assertNotIn("rmcp", str(caught.exception))

    def test_cli_failure_includes_exit_code_without_transcript_and_surfaces_structured_error(self):
        failure = subprocess.CompletedProcess([], 23, b"private plan", b"private transcript")
        with patch.object(codex_worker.subprocess, "run", return_value=failure):
            with self.assertRaisesRegex(RuntimeError, "23") as caught:
                codex_worker.run_codex(self.workspace, "Run the tests")
        self.assertNotIn("private", str(caught.exception))

        structured_stdout = (json.dumps({"type": "error", "message": "Model quota exceeded"}) + "\n").encode("utf-8")
        structured_failure = subprocess.CompletedProcess([], 1, structured_stdout, b"rmcp::transport::worker noise")
        with patch.object(codex_worker.subprocess, "run", return_value=structured_failure):
            with self.assertRaisesRegex(RuntimeError, "Model quota exceeded"):
                codex_worker.run_codex(self.workspace, "Run the tests")

    def test_accepts_an_explicit_non_git_workspace_without_persisting_trust(self):
        workspace = Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(workspace.rmdir)

        def fake_cli(argv, **options):
            self.assertIn("--skip-git-repo-check", argv)
            self.assertNotIn("--trust", argv)
            self.assertEqual(Path(options["cwd"]), workspace)
            Path(argv[argv.index("--output-last-message") + 1]).write_bytes(b"done")
            return subprocess.CompletedProcess(argv, 0, b"", b"")

        with patch.object(codex_worker.subprocess, "run", side_effect=fake_cli):
            self.assertEqual(codex_worker.run_codex(workspace, "Build in this new folder"), "done")
        self.assertFalse((workspace / ".git").exists())

    def test_empty_final_message_is_an_error_even_with_stdout(self):
        def fake_cli(argv, **options):
            Path(argv[argv.index("--output-last-message") + 1]).write_bytes(b" \r\n\t")
            return subprocess.CompletedProcess(argv, 0, b"some progress", b"")

        with patch.object(codex_worker.subprocess, "run", side_effect=fake_cli):
            with self.assertRaisesRegex(RuntimeError, "final|report"):
                codex_worker.run_codex(self.workspace, "Run the tests")

    def test_rejects_invalid_inputs_before_spawning(self):
        with patch.object(codex_worker.subprocess, "run") as cli:
            invalid_cases = [
                (self.workspace, "  \n", {}),
                (Path(__file__), "Do work", {}),
                (self.workspace, "Do work", {"sandbox": "full-root"}),
                (self.workspace, "Do work", {"session_id": "   "}),
                (self.workspace, "Do work", {"session_id": "--dangerously-bypass"}),
                (self.workspace, "Do work", {"mode": "invalid"}),
                (self.workspace, "Do work", {"review_uncommitted": True}),
                (self.workspace, "", {"mode": "review"}),
                (self.workspace, "Custom", {"mode": "review", "review_uncommitted": True}),
                (self.workspace, "", {"mode": "review", "review_uncommitted": True, "review_base": "main"}),
                (self.workspace, "", {"mode": "review", "review_uncommitted": True, "session_id": "abc"}),
                (self.workspace, "Do work", {"timeout": 0}),
            ]
            for workspace, plan, kwargs in invalid_cases:
                with self.subTest(workspace=workspace, plan=plan, kwargs=kwargs), self.assertRaises(ValueError):
                    codex_worker.run_codex(workspace, plan, **kwargs)
        cli.assert_not_called()


if __name__ == "__main__":
    unittest.main()
