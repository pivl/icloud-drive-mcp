"""CLI entry point. Keep SDK logs and untrusted MCP diagnostics out of agent output."""
import argparse
import asyncio
import json
import logging
import time
from email.utils import parsedate_to_datetime
from contextlib import asynccontextmanager

import httpx2 as http
from mcp import Client
from mcp.client.streamable_http import streamable_http_client


class RequestFailure(Exception):
    """Only fixed messages, never SDK response bodies."""


class Bearer(http.Auth):
    requires_request_body = True

    def __init__(self, url, token, generation=None):
        self.generation = generation
        self.url, self.token = url, token

    async def async_auth_flow(self, request):
        from .auth import renew
        request.headers['Authorization'] = 'Bearer ' + self.token
        response = yield request
        if response.status_code == 401 and str(request.url) == self.url:
            await response.aclose()
            self.token = await asyncio.to_thread(renew, self.url, self.token, self.generation)
            request.headers['Authorization'] = 'Bearer ' + self.token
            yield request


def retry_delay(value):
    if value.isascii() and value.isdigit() and len(value) <= 8:
        return int(value)
    try:
        return max(0, parsedate_to_datetime(value).timestamp() - time.time())
    except (ValueError, TypeError, OverflowError, OSError):
        return None


class BridgeTransport(http.AsyncBaseTransport):
    """Record HTTP errors before MCP converts them to protocol errors.

    One CLI operation issues sequential RPCs. Retry policy belongs to files.py,
    which knows which chunks can safely be repeated.
    """
    def __init__(self, inner):
        self.inner = inner
        self.failure = None

    async def handle_async_request(self, request):
        try:
            response = await self.inner.handle_async_request(request)
            if request.method == 'POST':
                status = response.status_code
                if status in (429, 502, 503, 504, 408):
                    delay = retry_delay(response.headers.get('retry-after', ''))
                    self.failure = TimeoutError()
                    self.failure.retry_after = delay
                    if delay and delay > 300:
                        self.failure = RequestFailure('Server busy. Try again later.')
                elif status in (401, 403):
                    self.failure = RequestFailure('Access denied. Run icloud-bridge login again.')
                # Bridge uses stateless JSON responses. Surface interrupted reads here.
                if 'application/json' in response.headers.get('content-type', ''):
                    await response.aread()
            return response
        except http.TransportError:
            # A raised I/O error would cancel the SDK task group, bypassing
            # per-chunk retries and the final close request.
            if request.method != 'POST':
                raise
            self.failure = TimeoutError()
            return http.Response(503, request=request, content=b'')

    async def aclose(self):
        await self.inner.aclose()


@asynccontextmanager
async def connection(url, token, transport=None, *, generation=None):
    wrapper = BridgeTransport(transport or http.AsyncHTTPTransport())
    async with http.AsyncClient(transport=wrapper, timeout=http.Timeout(300, connect=15),
                                auth=Bearer(url, token, generation)) as http_client:
        stream = streamable_http_client(url, http_client=http_client, terminate_on_close=False)
        async with Client(stream, mode='legacy', read_timeout_seconds=310) as client:
            async def call(name, arguments):
                wrapper.failure = None
                try:
                    result = await client.call_tool(name, arguments)
                except Exception:
                    if wrapper.failure:
                        raise wrapper.failure from None
                    raise
                if result.is_error:
                    raise RequestFailure('Bridge rejected the operation. Check path and permissions.')
                if result.structured_content is None:
                    raise RequestFailure('Missing structured result. Check Bridge version.')
                return result.structured_content
            yield call


def parse(argv):
    parser = argparse.ArgumentParser(prog='icloud-bridge', allow_abbrev=False)
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('login', 'logout', 'status', 'info', 'ls', 'upload', 'download'):
        cmd = sub.add_parser(name, allow_abbrev=False)
        cmd.add_argument('--json', action='store_true', help='Emit one JSON object or array')
        if name == 'login':
            cmd.add_argument('--server', required=True, help='HTTPS URL ending in /mcp')
        if name == 'ls':
            cmd.add_argument('path', nargs='?', default='')
        if name in ('info', 'upload', 'download'):
            cmd.add_argument('path')
        if name in ('upload', 'download'):
            cmd.add_argument('--to', required=True, help='Local directory or full Drive upload path')
        if name == 'download':
            cmd.add_argument('--overwrite', action='store_true')
    return parser.parse_args(argv)


def metadata(item):
    return {k: v for k, v in item.items()
            if k in ('path', 'name', 'type', 'size', 'modified', 'local')
            and (v is None or type(v) in (str, int))}


async def dispatch(args, call):
    if args.command == 'status':
        return {'online': (await call('icloud_status', {}))['online'] is True}
    if args.command == 'ls':
        data = await call('icloud_list', {'path': args.path})
        return [metadata(item) for item in (data['result'] if isinstance(data, dict) else data)]
    if args.command == 'info':
        return metadata(await call('icloud_info', {'path': args.path}))
    from . import files
    if args.command == 'download':
        return await files.download(call, args.path, args.to, args.overwrite)
    return await files.upload(call, args.path, args.to)


async def execute(args):
    from . import auth, files
    try:
        if args.command == 'login':
            auth.login(args.server)
            return {'success': True}
        if args.command == 'logout':
            auth.logout()
            return {'success': True}
        url, token, generation = auth.session()
        async with connection(url, token, generation=generation) as call:
            return await dispatch(args, call)
    except (auth.AuthError, files.TransferError) as exc:
        raise RequestFailure(str(exc)) from None


def main(argv=None):
    args = parse(argv)
    logging.disable(logging.CRITICAL)
    try:
        result = asyncio.run(execute(args))
    except (Exception, KeyboardInterrupt) as exc:
        message = 'Operation failed. Check login, connection and file paths.'
        from . import files, auth
        while isinstance(exc, ExceptionGroup) and len(exc.exceptions) == 1:
            exc = exc.exceptions[0]
        if isinstance(exc, (RequestFailure, files.TransferError, auth.AuthError)):
            message = str(exc)
        elif isinstance(exc, FileExistsError):
            message = 'Destination exists.'
        elif isinstance(exc, KeyboardInterrupt):
            message = 'Interrupted.'
        print(json.dumps({'success': False, 'error': message}))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))
    return 0
