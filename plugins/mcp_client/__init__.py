"""外部 MCP：本機 stdio 或 Streamable HTTP。每台伺服器由同一個工作負責開關連線。"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import re
import shlex
from contextlib import AsyncExitStack


def _parse(text: str) -> list[dict]:
    out = []
    for line in (text or '').splitlines():
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        parts = [v.strip() for v in line.split('|')]
        if len(parts) < 2 or not all(parts[:2]):
            continue
        name, target = parts[:2]
        if target.startswith(('http://', 'https://')):
            headers = {k.strip(): v.strip() for field in parts[2:] if ':' in field
                       for k, v in [field.split(':', 1)]}
            out.append(dict(name=name, url=target, headers=headers))
        else:
            # Windows 的反斜線是路徑的一部分；交給子程序的每個參數已經分好。
            argv = shlex.split(target, posix=False)
            argv = [v[1:-1] if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'" else v for v in argv]
            out.append(dict(name=name, command=argv[0], args=argv[1:]))
    return out


def _name(server, tool):
    raw = f'mcp_{server}_{tool}'
    def safe(value):
        return re.sub('[^0-9A-Za-z_]+', '_', value).strip('_') or 'server'
    clean = f'mcp_{safe(server)}_{safe(tool)}'
    if len(clean) <= 64:
        return clean
    return clean[:51] + '_' + hashlib.sha256(raw.encode()).hexdigest()[:12]


async def _catalog(client):
    tools, seen = {}, set()
    cursor = None
    while True:
        page = await client.list_tools(cursor=cursor)
        for tool in page.tools:
            if tool.name in tools:
                raise ValueError('伺服器回傳重複的工具名稱')
            tools[tool.name] = tool
        cursor = page.next_cursor
        if cursor is None:
            return list(tools.values())
        if cursor in seen:
            raise ValueError('伺服器重複回傳同一頁')
        seen.add(cursor)


def _result(result, sid):
    chunks, images = [], []
    for block in result.content or []:
        if block.type == 'text':
            chunks.append(block.text)
        elif block.type == 'image' and not result.is_error:
            from PIL import Image
            from woof.agent.loop import save_tool_picture
            try:
                raw = base64.b64decode(block.data, validate=True)
                with Image.open(io.BytesIO(raw)) as im:
                    im.verify()
                with Image.open(io.BytesIO(raw)) as im:
                    images.append(save_tool_picture(im, sid))
                chunks.append(f'圖片 {len(images)}')
            except (ValueError, OSError, SyntaxError, Image.DecompressionBombError):
                chunks.append('圖片資料無法解碼')
        else:
            chunks.append(f'[{block.type}]')
    if result.structured_content is not None:
        data = result.structured_content
        try:
            same = len(chunks) == 1 and json.loads(chunks[0]) == data
        except ValueError:
            same = False
        if not same:
            chunks.append(json.dumps(data, ensure_ascii=False))
    return {'output': '\n'.join(chunks).strip() or '（沒有輸出）', 'images': images, 'is_error': bool(result.is_error)}


class _Conn:
    def __init__(self, spec, timeout):
        self.spec, self.timeout = spec, timeout
        self.client = self.error = self.task = None
        self.tools = []
        self.lock = asyncio.Lock()
        self.closed = False

    async def _open(self, stack):
        from mcp import Client, StdioServerParameters
        s = self.spec
        if 'url' not in s:
            target = StdioServerParameters(command=s['command'], args=s['args'])
        elif not s.get('headers'):
            target = s['url']
        else:
            import httpx2
            from mcp.client.streamable_http import streamable_http_client
            http = await stack.enter_async_context(httpx2.AsyncClient(
                headers=s['headers'], timeout=httpx2.Timeout(30.0, read=self.timeout)))
            target = streamable_http_client(s['url'], http_client=http)
        return await stack.enter_async_context(Client(target))

    async def _serve(self, ready):
        try:
            async with AsyncExitStack() as stack:
                client = await self._open(stack)
                tools = await _catalog(client)
                self.client, self.tools, self.error = client, tools, None
                ready.set()
                await self.stop.wait()
        except Exception as exc:
            self.error = f'連線中斷（{type(exc).__name__}）'
        finally:
            self.client = None
            ready.set()

    async def _stop(self):
        if self.task is not None:
            self.stop.set()
            if not self.client and not self.task.done():
                self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None

    async def connect(self):
        async with self.lock:
            if self.closed or self.client is not None:
                return False
            await self._stop()
            self.stop, ready = asyncio.Event(), asyncio.Event()
            self.task = asyncio.create_task(self._serve(ready))
            try:
                await asyncio.wait_for(ready.wait(), self.timeout)
                if self.client is None:
                    raise ConnectionError(self.error or '伺服器已中斷')
            except BaseException:
                await self._stop()
                self.error = self.error or '連線未完成，下回合再連'
                raise
            return True

    async def call(self, tool, args, sid):
        async with self.lock:
            if self.closed or self.client is None or not any(t.name == tool for t in self.tools):
                return {'output': '工具目前離線，下回合會重新連線。', 'is_error': True}
            try:
                result = await asyncio.wait_for(self.client.call_tool(tool, args or {}), self.timeout)
            except BaseException as exc:
                self.error = f'呼叫中斷（{type(exc).__name__}）'
                await self._stop()
                if not isinstance(exc, Exception):
                    raise
                return {'output': self.error + '，操作可能已完成，請先確認結果，不要重送。', 'is_error': True}
        return await asyncio.to_thread(_result, result, sid)

    async def close(self):
        self.closed = True
        async with self.lock:
            await self._stop()


def register(woof):
    from woof import mcp_catalog as catalog
    conns = {}
    timeout = max(5., float(woof.settings.get('timeout') or 120))
    disabled = {s.strip() for s in str(woof.settings.get('disabled') or '').split(',')}
    specs = _parse(woof.settings.get('servers') or '')
    published = {}
    unloaded = False

    def publish(key, conn):
        fresh = {_name(key, t.name): t for t in conn.tools}
        if len(fresh) != len(conn.tools):
            raise ValueError('伺服器有重複的工具名稱')
        for name in fresh:
            if name in woof._reg.tools and name not in published.get(key, set()):
                raise ValueError('兩個 MCP 工具名稱相同，請調整伺服器名稱')
        for name in published.get(key, set()) - fresh.keys():
            woof._reg.tools.pop(name, None)
        for name, tool in fresh.items():
            async def handler(args, ctx, _tool=tool.name):
                return await conn.call(_tool, args, ctx.session_id)
            woof.add_tool(name, f'[MCP {key}] {tool.description or tool.name}',
                          tool.input_schema or {'type': 'object', 'properties': {}}, handler)
            woof._reg.tools[name].mcp_server = key
        catalog.attach(woof._reg, key, fresh, catalog.read(key))
        published[key] = set(fresh)

    async def organize(body):
        from woof.agent import loop
        key = str(body.get('server') or '')
        spec = next((s for s in specs if s['name'] == key), None)
        model = loop.find_model(str(body.get('model') or ''))
        if not spec or key in disabled or unloaded:
            return {'error': '請選擇已啟用的服務。'}
        if (not model or model.get('provider') not in woof._reg.providers or model.get('enabled') is False
                or model.get('kind') in ('image', 'video', 'audio')):
            return {'error': '請選擇可用的文字模型。'}
        if key in catalog.BUSY:
            return {'error': '這個服務正在整理。'}
        catalog.BUSY.add(key)
        try:
            conn = conns.setdefault(key, _Conn(spec, timeout))
            opened = await conn.connect()
            async with conn.lock:
                if not opened:
                    conn.tools = await asyncio.wait_for(_catalog(conn.client), timeout)
                if unloaded or not conn.client:
                    return {'error': '服務已中斷，請重新連線。'}
                publish(key, conn)
                tools = {_name(key, t.name): t for t in conn.tools}
                client = conn.client

            def valid():
                return (not unloaded and conn.client is client and loop.find_model(model['id']) is model
                        and all(getattr(woof._reg.tools.get(n), 'mcp_signature', '') == catalog.signature(t)
                                for n, t in tools.items()))

            record = await catalog.organize(key, tools, model, valid)
            catalog.attach(woof._reg, key, tools, record)
            return {'count': len(tools)}
        except Exception as exc:
            return {'error': f'未完成整理（{type(exc).__name__}），請確認連線和模型回覆格式，再手動重試。'}
        finally:
            catalog.BUSY.discard(key)

    async def prepare_turn(ctx):
        state = ctx.session.get('engine_state') or {}
        if 'mcp_client' in (state.get('plugins_off') or []) or ctx.session.get('parent'):
            return
        active = [s for s in specs if s['name'] not in disabled]
        ctx.mcp_configured = bool(active)
        for spec in active:
            key = spec['name']
            if unloaded:
                return
            if key not in conns:
                conns[key] = _Conn(spec, timeout)
            conn = conns[key]
            try:
                if not await conn.connect() or unloaded:
                    continue
                publish(key, conn)
                msg = f'已連線，{len(conn.tools)} 個工具'
            except Exception as exc:
                if conn.client is not None:
                    await conn.close()
                    conns[key] = _Conn(spec, timeout)
                msg = conn.error or (str(exc) if isinstance(exc, ValueError) else type(exc).__name__)
                conns[key].error = msg
            await ctx.emit({'type': 'notice', 'session_id': ctx.session_id, 'text': f'MCP「{key}」{msg}'})

    def on_unload(name):
        nonlocal unloaded
        if name == woof.name:
            unloaded = True
            for conn in conns.values():
                if conn.task and not conn.task.get_loop().is_closed():
                    conn.task.get_loop().call_soon_threadsafe(lambda c=conn: asyncio.create_task(c.close()))

    def mcp_status(_ctx=None):
        rows = []
        for spec in specs:
            key = spec['name']
            conn = conns.get(key)
            current = {_name(key, t.name): t for t in conn.tools} if conn and conn.client else None
            rows.append(dict(name=key, catalog=catalog.status(key, current), transport='HTTP' if 'url' in spec else 'stdio', enabled=key not in disabled, connected=bool(conn and conn.client),
                             error=conn.error if conn else None, tools=len(conn.tools) if conn and conn.client else 0))
        return rows

    woof.add_action('organize', organize)
    woof.on('mcp_status', mcp_status, order=10)
    woof.on('prepare_turn', prepare_turn, order=40)
    woof.on('plugin_unload', on_unload, order=10)
