import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import httpx

SCRIPTS_DIR = str(Path(__file__).resolve().parents[1] / "scripts")
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import handoff
from handoff import dispatch, local_agent, send_plan


class HandoffTests(unittest.IsolatedAsyncioTestCase):
    async def test_report_arrives_over_one_stream_without_polling(self):
        methods = []
        send = httpx.AsyncClient.send

        async def observe(client, request, **kwargs):
            if request.method == 'POST':
                methods.append(json.loads(request.content)['method'])
            return await send(client, request, **kwargs)

        with TemporaryDirectory() as directory:
            async with local_agent(Path(directory), lambda workspace, plan: 'done') as endpoint:
                with patch.object(httpx.AsyncClient, 'send', observe):
                    self.assertEqual(await send_plan(*endpoint, 'build'), 'done')
        self.assertEqual(methods, ['SendStreamingMessage'])

    async def test_only_authenticated_plan_reaches_the_selected_workspace(self):
        plan = '在目录内创建文件。\n保留引号 " 和 $()。'

        def worker(workspace, received):
            (workspace / 'received.txt').write_text(received, encoding='utf-8')
            return '测试通过 ✓'

        with TemporaryDirectory() as directory:
            workspace = Path(directory)
            async with local_agent(workspace, worker) as (address, token):
                async with httpx.AsyncClient(trust_env=False) as client:
                    card = (await client.get(address + '/.well-known/agent-card.json')).json()
                    interface, = card['supportedInterfaces']
                    self.assertEqual(interface['protocolVersion'], '1.0')
                    self.assertEqual(interface['protocolBinding'], 'JSONRPC')
                    response = await client.post(interface['url'], json={})
                    self.assertEqual(response.status_code, 401)
                self.assertFalse((workspace / 'received.txt').exists())
                self.assertEqual(await send_plan(address, token, plan), '测试通过 ✓')
            self.assertEqual((workspace / 'received.txt').read_text(encoding='utf-8'), plan)
            async with httpx.AsyncClient(trust_env=False) as client:
                with self.assertRaises(httpx.ConnectError):
                    await client.get(address)

    async def test_dispatch_forwards_session_sandbox_ephemeral_and_timeout_options(self):
        recorded = {}

        def fake_worker(workspace, plan, **kwargs):
            recorded.update(workspace=workspace, plan=plan, **kwargs)
            return '[SESSION] thread_id=abc-123\n\n已完成'

        with TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            with patch.object(handoff, 'run_codex', side_effect=fake_worker):
                result = await dispatch(
                    workspace,
                    '返工修复边界',
                    session_id='abc-123',
                    sandbox='danger-full-access',
                    ephemeral=True,
                    timeout=300,
                )
        self.assertEqual(result, '[SESSION] thread_id=abc-123\n\n已完成')
        self.assertEqual(recorded['workspace'], workspace)
        self.assertEqual(recorded['plan'], '返工修复边界')
        self.assertEqual(recorded['mode'], 'exec')
        self.assertEqual(recorded['session_id'], 'abc-123')
        self.assertEqual(recorded['sandbox'], 'danger-full-access')
        self.assertTrue(recorded['ephemeral'])
        self.assertEqual(recorded['timeout'], 300)

    async def test_dispatch_supports_review_mode_without_plan_text(self):
        recorded = {}

        def fake_worker(workspace, plan, **kwargs):
            recorded.update(workspace=workspace, plan=plan, **kwargs)
            return '审查通过，无高危缺陷'

        with TemporaryDirectory() as directory:
            workspace = Path(directory).resolve()
            with patch.object(handoff, 'run_codex', side_effect=fake_worker):
                result = await dispatch(
                    workspace,
                    mode='review',
                    review_uncommitted=True,
                    review_title='Diff Check',
                )
        self.assertEqual(result, '审查通过，无高危缺陷')
        self.assertEqual(recorded['mode'], 'review')
        self.assertEqual(recorded['plan'], '')
        self.assertTrue(recorded['review_uncommitted'])
        self.assertEqual(recorded['review_title'], 'Diff Check')

    async def test_worker_failure_is_reported_as_failure(self):
        def worker(workspace, plan):
            raise RuntimeError('CLI could not authenticate')

        with TemporaryDirectory() as directory:
            async with local_agent(Path(directory), worker) as (address, token):
                with self.assertRaisesRegex(RuntimeError, 'CLI could not authenticate'):
                    await send_plan(address, token, '实现并测试')


if __name__ == '__main__':
    unittest.main()
