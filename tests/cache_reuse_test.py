"""只用隔離資料與 SDK 的記憶體傳輸，檢查實際送出的 JSON。"""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

os.environ.setdefault('WOOF_DATA', tempfile.mkdtemp(prefix='woof_reuse_'))
from woof import cachediag as d
from plugins import openai_compat as oa


class Context:
    def setUp(self):
        self.sid = self.id()
        self.addCleanup(d.SESSION.reset, d.SESSION.set(self.sid))
        self.addCleanup(d.KIND.reset, d.KIND.set('turn'))
        self.addCleanup(d.forget, self.sid)
        self.log = Path(self.enterContext(tempfile.TemporaryDirectory()))/'events.jsonl'
        self.enterContext(patch.object(d, 'LOG', self.log))
        self.state = self.enterContext(patch.object(d, '_state', return_value={'compress': 0}))


class Reuse(Context, unittest.TestCase):
    def step(self, inp, hit, **changes):
        req = dict(model_id='m', system='sys', tools=[], messages=[{'role':'user', 'content':'原話'}], scope=b'one')
        d.record(**{**req, **changes})
        return d.finish(self.sid, inp, hit)

    def test_新增和舊輸入分開算(self):
        self.assertIsNone(self.step(100000, 0))
        msgs = [{'role':'user', 'content':'原話'}, {'role':'tool', 'content':'大量工具結果'}]
        self.assertEqual(self.step(150000, 99900, messages=msgs),
                         dict(previous=100000, reused=99900, missed=100, added=50000))
        self.assertEqual(self.step(500000, 150001, messages=msgs)['missed'], 0)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.step(510000, 0, messages=msgs)['missed'], 500000)
        self.assertEqual(json.loads(self.log.read_text(encoding='utf8'))['result'], 'low_hit')
        self.step(510000, 510000, messages=msgs)
        d._LAST[self.sid]['at'] -= 520
        self.step(510000, 0, messages=msgs)
        self.assertIn('9 分鐘', json.loads(self.log.read_text(encoding='utf8').splitlines()[-1])['detail'])

    def test_不同比較條件與缺用量(self):
        for change in [dict(scope=b'two'), dict(model_id='b'), dict(system='s'), dict(tools=[{'name':'t'}]),
                       dict(params={'effort':'high'}), dict(messages=[{'role':'user','content':'改寫'}])]:
            self.step(20000, 1000)
            self.assertIsNone(self.step(21000, 1000, **change))
        self.step(20000, 1000)
        self.state.return_value = {'compress':1}
        self.assertIsNone(self.step(21000, 1000))
        for inp, hit in [(15000, 0), (21000, None), (21000, 21001), (None, 0)]:
            self.assertIsNone(self.step(inp, hit))

    def test_壓縮與重送不會蓋過上一次有效用量(self):
        self.step(20000, 100)
        d.KIND.set('compact')
        self.assertIsNone(self.step(25000, 100))
        d.KIND.set('turn')
        d.record('other', 'other', [], [])
        self.assertEqual(self.step(31000, 19000)['added'], 11000)
        d.forget(self.sid)
        self.assertIsNone(self.step(35000, 19000))


class Official(Context, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        import httpx2
        self.sent = []
        self.reject = False
        self.status = 'completed'
        self.cfg = {'id':'test-gpt', 'model':'gpt-6.3-astra', 'base_url':'https://api.openai.com/v1', 'effort_style':'none'}
        self.provider = oa.OpenAICompat(SimpleNamespace(settings={}))
        self.provider._max_out = AsyncMock(return_value=2048)
        self.enterContext(patch.object(oa, '_NO_DIAGNOSTICS', set()))

        def handle(req):
            body = json.loads(req.content)
            self.sent.append(body)
            if self.reject and 'prompt_cache_options' in body:
                return httpx2.Response(400, json={'error':{'message':'Unsupported parameter: prompt_cache_options',
                                                           'param':'prompt_cache_options', 'code':'unsupported_parameter'}})
            r = {'status':self.status, 'id':f'resp_{len(self.sent)}', 'output':[],
                 'usage':{'input_tokens':20000,'output_tokens':2,'input_tokens_details':{'cached_tokens':18000}},
                 'prompt_cache_diagnostics':{'type':'cache_miss','cache_missed_tokens':145,'reason':'input_changed'}}
            event = {'type':'response.'+self.status, 'response':r}
            return httpx2.Response(200, headers={'content-type':'text/event-stream'}, text='data: '+json.dumps(event)+'\n\n')
        self.enterContext(patch.object(oa.openai, 'DefaultAsyncHttpxClient',
                                      side_effect=lambda **kw: httpx2.AsyncClient(transport=httpx2.MockTransport(handle))))

    async def send(self, key='fake-key', **cfg):
        result = None
        async for e in self.provider._once_responses(key, {**self.cfg, **cfg}, '固定', [], [], None,
                                                      chatgpt=cfg.get('auth') == 'chatgpt_plan'):
            if e['type'] == 'usage':
                result = d.finish(self.sid, e['input_tokens'], e['cache_read'])
        return result

    async def test_同一主請求帶比對_不改歷史與快取鍵(self):
        self.assertIsNone(await self.send())
        for i in [1,2]:
            stats = await self.send()
            self.assertEqual((stats['official'],stats['official_missed'],stats['missed']), ('cache_miss',145,2000))
            self.assertEqual(stats['official_reason'], 'input_changed')
            self.assertEqual(self.sent[i].pop('prompt_cache_options'), {'comparison_response_id':f'resp_{i}'})
            self.assertEqual(self.sent[0], self.sent[i])
        self.assertEqual(len(self.sent), 3)
        self.assertNotIn('previous_response_id', self.sent[0])
        self.assertNotIn('fake-key', self.log.read_text(encoding='utf8'))

    async def test_第三方和舊模型不加欄位(self):
        for cfg in [{'base_url':url,'auth':'chatgpt_plan'} for url in
                    ['https://api.openai.com.example/v1', 'http://api.openai.com/v1', 'https://other.invalid/v1',
                     'https://api.openai.com/v1/proxy']] + [{'model':'gpt-5.5'}, {'model':'other-gpt-6'}]:
            await self.send(**cfg)
            await self.send(**cfg)
        self.assertTrue(all('prompt_cache_options' not in q for q in self.sent))
        for _ in range(2):
            await self.send(extra_body={'prompt_cache_options':{'mode':'explicit'}})
        self.assertEqual(self.sent[-1]['prompt_cache_options'], {'mode':'explicit'})

    async def test_更換授權壓縮或未完成時不沿用ID(self):
        await self.send()
        await self.send('other')
        self.state.return_value = {'compress':1}
        self.status = 'incomplete'
        await self.send('other')
        self.status = 'completed'
        await self.send('other')
        d.KIND.set('compact')
        await self.send('other')
        self.assertTrue(all('prompt_cache_options' not in q for q in self.sent))
        d.KIND.set('turn')
        await self.send('other')
        self.assertEqual(self.sent[-1]['prompt_cache_options']['comparison_response_id'], 'resp_4')

    async def test_方案換新憑證仍算同一帳號(self):
        plan = dict(auth='chatgpt_plan', chatgpt_account='甲')
        await self.send('old-token', **plan)
        self.assertEqual((await self.send('new-token', **plan))['reused'], 18000)
        self.assertIsNone(await self.send('new-token', **dict(plan, chatgpt_account='乙')))
        self.assertTrue(all('prompt_cache_options' not in q for q in self.sent))

    async def test_只在明確拒絕診斷欄位時退回一次(self):
        await self.send()
        self.reject = True
        await self.send()
        await self.send()
        self.assertEqual(['prompt_cache_options' in q for q in self.sent], [False, True, False, False])
        self.assertEqual(self.sent[0], self.sent[2])
