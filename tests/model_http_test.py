"""用本機 HTTP/1.1 串流量實際連線，不連模型商。"""
import asyncio
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault('WOOF_DATA', tempfile.mkdtemp(prefix='woof_http_'))
from woof import model_http as http
from plugins import openai_compat as oa
from plugins import anthropic as an


class ModelHTTP(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.seen = []
        self.writers = set()
        self.blocked = asyncio.Event()
        self.release = asyncio.Event()
        self.server = await asyncio.start_server(self.handle, '127.0.0.1', 0)
        self.base = 'http://127.0.0.1:%d/v1' % self.server.sockets[0].getsockname()[1]
        self.model = {'id': 'm', 'model': 'm', 'base_url': self.base, 'effort_style': 'none'}
        self.provider = oa.OpenAICompat(SimpleNamespace(settings={}))
        self.provider._max_out = AsyncMock(return_value=100)
        http.start()
        self.pool = http._pools[asyncio.get_running_loop()]

    async def asyncTearDown(self):
        self.release.set()
        await http.shutdown()
        self.server.close()
        await self.server.wait_closed()
        for w in list(self.writers):
            w.close()
            await w.wait_closed()

    async def handle(self, reader, writer):
        self.writers.add(writer)
        try:
            while line := await reader.readline():
                path = line.split()[1].decode()
                headers = {}
                while (h := await reader.readline()).strip():
                    k, v = h.decode().split(':', 1)
                    headers[k.lower()] = v.strip()
                req = json.loads(await reader.readexactly(int(headers['content-length'])))
                self.seen.append((writer, headers, path, req))
                if req['model'] == 'hold':
                    self.blocked.set()
                    await self.release.wait()
                if path.endswith('/messages'):
                    events = [
                        {'type':'message_start', 'message':{'id':'msg_test','type':'message','role':'assistant',
                         'model':'m','content':[], 'usage':{'input_tokens':10,'output_tokens':1}}},
                        {'type':'content_block_start','index':0,'content_block':{'type':'text','text':''}},
                        {'type':'content_block_delta','index':0,'delta':{'type':'text_delta','text':'ok'}},
                        {'type':'content_block_stop','index':0},
                        {'type':'message_delta','delta':{'stop_reason':'end_turn'},'usage':{'output_tokens':2}},
                        {'type':'message_stop'}]
                elif path.endswith('/responses'):
                    events = [{'type': 'response.completed', 'response': {'id': 'resp_test', 'status': 'completed', 'output': []}}]
                else:
                    events = [{'choices': [{'delta': {'content': 'ok'}, 'finish_reason': 'stop', 'index': 0}]}]
                body = ''.join('data: '+json.dumps(e)+'\n\n' for e in events).encode() + b'data: [DONE]\n\n'
                if path.endswith('/messages'):
                    body = ''.join('event: '+e['type']+'\ndata: '+json.dumps(e)+'\n\n' for e in events).encode()
                writer.write(b'HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nSet-Cookie: marker=1; Path=/\r\nTransfer-Encoding: chunked\r\n\r\n'+b'%x\r\n'%len(body)+body+b'\r\n0\r\n\r\n')
                await writer.drain()
        except ConnectionError:
            pass
        finally:
            self.writers.discard(writer)
            writer.close()

    async def request(self, key='one', responses=False, **cfg):
        fn = self.provider._once_responses if responses else self.provider._once_chat
        return [e async for e in fn(key, {**self.model, **cfg}, 'sys', [], [], None)]

    async def test_串流用完重用連線_不同授權與端點各自獨立(self):
        for responses in (False, True):
            await self.request(responses=responses)
            await self.request(responses=responses)
            await self.request('two', responses)
            await self.request(responses=responses, base_url=self.base+'/other')
            a, b, c, d = self.seen[-4:]
            self.assertIs(a[0], b[0])
            self.assertIsNot(b[0], c[0])
            self.assertIsNot(b[0], d[0])
            self.assertEqual([x[1]['authorization'] for x in (a,b,c,d)], ['Bearer one','Bearer one','Bearer two','Bearer one'])
            self.assertTrue(all('cookie' not in x[1] for x in (a,b,c,d)))
        self.assertIsNot(self.seen[0][0], self.seen[4][0])
        self.assertEqual(len(self.pool.idle), 6)

    async def test_訊息協議重用與金鑰隔離(self):
        provider = an.AnthropicProvider(SimpleNamespace(settings={}))
        for key in ('one','one','two'):
            result = [ev async for ev in provider._once(key, self.model, 'sys', [], [], None)]
            self.assertEqual(result[-1]['content'][0]['text'], 'ok')
        a, b, c = self.seen
        self.assertIs(a[0], b[0])
        self.assertIsNot(b[0], c[0])
        self.assertEqual([h.get('authorization') for _, h, _, _ in self.seen], ['Bearer one', 'Bearer one', 'Bearer two'])
        self.assertTrue(all('cookie' not in h and 'x-api-key' not in h for _, h, _, _ in self.seen))

    async def test_不同服務商與帳號隔離(self):
        await self.request(vendor='provider1')
        await self.request(vendor='provider2')
        await self.request(vendor='provider2', chatgpt_account='second')
        self.assertEqual(len({r[0] for r in self.seen}), 3)

    async def test_並行取消只關自己(self):
        task = asyncio.create_task(self.request(model='hold'))
        try:
            await asyncio.wait_for(self.blocked.wait(), 2)
            await self.request()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await self.request()
            self.assertIsNot(self.seen[0][0], self.seen[1][0])
            self.assertIs(self.seen[1][0], self.seen[2][0])
            self.assertEqual(len(self.pool.idle), 1)
        finally:
            task.cancel()
            self.release.set()

    async def test_閒置回收和關閉時仍在用的連線(self):
        with patch.object(http, 'IDLE_SECONDS', .05):
            async with http.lease(an.anthropic, b'a') as old:
                pass
            await asyncio.sleep(.15)
            self.assertTrue(old.is_closed)
        async with http.lease(an.anthropic, b'a') as active:
            async with http.lease(an.anthropic, b'a') as idle:
                self.assertIsNot(active, idle)
            await http.shutdown()
            self.assertTrue(idle.is_closed)
            self.assertFalse(active.is_closed)
        self.assertTrue(active.is_closed)
        async with http.lease(oa.openai, b'app') as solo:
            pass
        self.assertTrue(solo.is_closed)

    async def test_借用出錯與閒置上限(self):
        with self.assertRaises(ValueError):
            async with http.lease(oa.openai, b'x') as bad:
                raise ValueError()
        self.assertTrue(bad.is_closed)
        with patch.object(http, 'MAX_IDLE', 1):
            async with http.lease(oa.openai, b'x') as old:
                pass
            async with http.lease(oa.openai, b'y'):
                pass
            await http.shutdown()
            self.assertTrue(old.is_closed)
