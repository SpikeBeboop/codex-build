# /// script
# requires-python = ">=3.11"
# dependencies = ["a2a-sdk[http-server]==1.3.1", "uvicorn==0.54.0"]
# ///
import argparse
import asyncio
import json
import secrets
import socket
import sys
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn
from a2a.client import ClientConfig, ClientFactory
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import (
    AgentCapabilities, AgentCard, AgentInterface, AgentSkill,
    Message, Part, Role, SendMessageRequest, Task, TaskState, TaskStatus,
)
from a2a.utils.errors import TaskNotCancelableError
from starlette.applications import Starlette
from starlette.responses import Response

from codex_worker import (
    VALID_MODES,
    VALID_SANDBOX_MODES,
    check_session_health,
    list_recent_sessions_health,
    run_codex,
)


class CodexExecutor(AgentExecutor):
    def __init__(self, workspace, worker):
        self.workspace = workspace
        self.worker = worker

    async def execute(self, context, event_queue):
        task = Task(id=context.task_id, context_id=context.context_id,
                    status=TaskStatus(state=TaskState.TASK_STATE_SUBMITTED))
        await event_queue.enqueue_event(task)
        updates = TaskUpdater(event_queue, task.id, task.context_id)
        await updates.start_work()
        try:
            report = await asyncio.to_thread(self.worker, self.workspace, context.get_user_input())
        except Exception as error:
            await updates.failed(updates.new_agent_message([Part(text=str(error))]))
            return
        await updates.add_artifact([Part(text=report)], name='codex-report', last_chunk=True)
        await updates.complete()

    async def cancel(self, context, event_queue):
        raise TaskNotCancelableError


@asynccontextmanager
async def local_agent(workspace, worker):
    token = secrets.token_urlsafe(32)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(('127.0.0.1', 0))
        address = f'http://127.0.0.1:{listener.getsockname()[1]}'
        card = AgentCard(
            name='Codex', description='Implement a plan in the selected local workspace.',
            version='1.0.0', capabilities=AgentCapabilities(streaming=True),
            supported_interfaces=[AgentInterface(url=address + '/a2a', protocol_binding='JSONRPC',
                                                 protocol_version='1.0')],
            default_input_modes=['text/plain'], default_output_modes=['text/plain'],
            skills=[AgentSkill(id='build', name='Build', description='Implement and verify a plan.',
                               tags=['coding'])],
            security_schemes={'local': {'http_auth_security_scheme': {'scheme': 'bearer'}}},
            security_requirements=[{'schemes': {'local': {}}}],
        )
        handler = DefaultRequestHandler(CodexExecutor(workspace, worker), InMemoryTaskStore(), card)
        app = Starlette(routes=create_agent_card_routes(card) + create_jsonrpc_routes(handler, '/a2a'))
        expected = f'Bearer {token}'.encode('ascii')

        async def authenticated(scope, receive, send):
            if scope['type'] == 'http' and scope['path'] == '/a2a':
                actual = dict(scope['headers']).get(b'authorization', b'')
                if not secrets.compare_digest(expected, actual):
                    await Response(status_code=401, headers={'WWW-Authenticate': 'Bearer'})(scope, receive, send)
                    return
            await app(scope, receive, send)

        config = uvicorn.Config(authenticated, lifespan='off', ws='none', log_level='warning',
                                access_log=False, proxy_headers=False)
        server = uvicorn.Server(config)
        serving = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            while not server.started:
                if serving.done():
                    await serving
                    raise RuntimeError('The local A2A server did not start.')
                await asyncio.sleep(0.02)
            yield address, token
        finally:
            server.should_exit = True
            await serving
            await handler.aclose()


async def send_plan(address, token, plan):
    headers = {'Authorization': f'Bearer {token}', 'A2A-Version': '1.0'}
    async with httpx.AsyncClient(headers=headers, trust_env=False, timeout=httpx.Timeout(30, read=None)) as http:
        factory = ClientFactory(ClientConfig(httpx_client=http, streaming=True))
        client = await factory.create_from_url(address)
        message = Message(message_id=str(uuid4()), role=Role.ROLE_USER, parts=[Part(text=plan)])
        status = TaskStatus()
        report = ''
        async for event in client.send_message(SendMessageRequest(message=message)):
            if event.HasField('artifact_update'):
                artifact = event.artifact_update.artifact
                if artifact.name == 'codex-report':
                    report = '\n'.join(part.text for part in artifact.parts)
            elif event.HasField('task'):
                task_id, status = event.task.id, event.task.status
                print(f'[A2A] {task_id} {TaskState.Name(status.state)}', file=sys.stderr, flush=True)
            elif event.HasField('status_update'):
                update = event.status_update
                status = update.status
                print(f'[A2A] {update.task_id} {TaskState.Name(status.state)}', file=sys.stderr, flush=True)
        if status.state != TaskState.TASK_STATE_COMPLETED:
            reason = '\n'.join(part.text for part in status.message.parts)
            raise RuntimeError(reason or f'Stream ended with {TaskState.Name(status.state)}.')
        if not report.strip():
            raise RuntimeError('Codex did not return a report.')
        return report


async def dispatch(
    workspace,
    plan='',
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
):
    worker = partial(
        run_codex,
        mode=mode,
        session_id=session_id,
        sandbox=sandbox,
        ephemeral=ephemeral,
        review_uncommitted=review_uncommitted,
        review_base=review_base,
        review_commit=review_commit,
        review_title=review_title,
        timeout=timeout,
    )
    async with local_agent(workspace, worker) as (address, token):
        return await send_plan(address, token, plan)


def main():
    parser = argparse.ArgumentParser(description='Send a local project plan or review request to Codex via A2A.')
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
    args = parser.parse_args()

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

        if args.dry_run:
            report = run_codex(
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
                dry_run=True,
            )
        else:
            report = asyncio.run(
                dispatch(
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
                )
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
