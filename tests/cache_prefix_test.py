"""離線快取驗收。用 scripts/cache_gate.py 在獨立的臨時目錄執行。"""
import asyncio
import importlib.util
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch


def wire(obj):
    # 連物件欄位順序也比，不能把兩份不同的請求先排序成一樣。
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':')).encode()


def plugin(name):
    spec = importlib.util.spec_from_file_location('check_' + name, Path('plugins') / name / '__init__.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Prefix(unittest.TestCase):
    def setUp(self):
        from woof import store, cachediag
        from woof.loader import REG, Tool, EventBus
        from woof.agent import loop
        self.store, self.loop, self.reg = store, loop, REG
        self.oa = plugin('openai_compat')
        self.sid = store.create_session('m', None, '快取驗收')['id']
        self.addCleanup(cachediag.SESSION.reset, cachediag.SESSION.set(self.sid))
        self.addCleanup(cachediag.forget, self.sid)
        self.addCleanup(loop._TOOLS_FROZEN.clear)
        self.addCleanup(store.delete_session, self.sid)
        saved = patch.multiple(REG, tools={}, config={}, events=EventBus())
        saved.start()
        self.addCleanup(saved.stop)
        self.ctx = NS(session_id=self.sid, session=store.get_session(self.sid), extra_system='', cwd='project',
                      model_cfg={'id': 'm', 'provider': 'openai_compat'}, tool_exclude=set())
        self.define = lambda name, desc, schema, handler, src='files': REG.tools.update(
            {name: Tool(name, desc, schema, handler, src)})
        self.define('read_file', '讀檔', {'type': 'object', 'properties': {'path': {'type': 'string'}}}, None)
        self.define('screen', '截圖', {'type': 'object'}, None)
        self.define('mcp_local_x', '查詢初版', {'type': 'object'}, None, 'mcp_client')

    def state(self, **changes):
        state = self.store.get_session(self.sid)['engine_state'] or {}
        self.ctx.session = self.store.update_session(self.sid, engine_state={**state, **changes})

    def specs(self):
        return asyncio.run(self.loop.tool_specs_for(self.ctx))

    def assertWire(self, a, b, section):
        x, y = wire(a), wire(b)
        if x != y:
            first = next((i for i, pair in enumerate(zip(x, y)) if pair[0] != pair[1]), min(len(x), len(y)))
            self.fail(f'{section}：從位元組 {first} 開始不同，長度 {len(x)} → {len(y)}')

    def test_分頁切換與背景工具變動沿用原定義(self):
        # 比對已送出的位元組，與仍由插件持有的物件分開記錄。
        first = json.loads(wire(self.specs()))
        self.assertEqual([s['name'] for s in first], ['read_file', 'screen', 'mcp_local_x'])
        self.specs()[0]['schema']['properties']['path']['type'] = 'number'
        self.reg.tools.pop('mcp_local_x')
        self.reg.tools['read_file'].schema['properties']['path']['type'] = 'boolean'
        self.reg.tools['read_file'] = self.reg.tools.pop('read_file')
        self.reg.config['disabled_tools'] = ['screen']
        self.assertWire(first, self.specs(), '工具排列、說明和參數')
        self.define('mcp_local_x', '查詢第二版', {'type': 'object'}, None, 'mcp_client')
        for n in range(201):
            self.loop._remember_tools(f'other-{n}', ('signature', '[]'))
        self.assertNotIn(self.sid, self.loop._TOOLS_FROZEN)
        self.assertEqual(len(self.loop._TOOLS_FROZEN), 200)
        db = self.store._conn()
        try:
            with patch.object(self.store, '_db', db):
                self.assertWire(first, self.specs(), '重新開啟資料庫')
        finally:
            db.close()
        self.state(tools_drop=['screen'])
        self.assertWire(first, self.specs(), '等待壓縮')
        self.state(compress_count=1, tools_off=['screen'], tools_drop=[])
        new = self.specs()
        self.assertNotIn('screen', [t['name'] for t in new])
        self.assertIn('查詢第二版', wire(new).decode())
        self.assertWire(new, self.specs(), '壓縮後重新固定')

    def test_壓縮沿用的首份清單獨立於插件(self):
        saved = self.specs()
        sent = json.loads(wire(saved))
        self.reg.tools['read_file'].schema['properties']['path']['type'] = 'boolean'
        self.assertWire(sent, saved, '留給壓縮摘要的第一份清單')
        self.assertWire(sent, self.specs(), '下一次續聊')

    def test_主動立即切換只重建一次(self):
        first = self.specs()
        self.state(tools_revision=1, tools_off=['screen'])
        changed = self.specs()
        self.assertEqual(changed, [t for t in first if t['name'] != 'screen'])
        self.reg.tools['screen'].description = '背景更新'
        self.assertWire(changed, self.specs(), '立即關閉後')
        self.state(tools_revision=2, tools_off=[])
        self.assertIn('背景更新', wire(self.specs()).decode())

    def test_MCP重連與搜尋清單(self):
        plugin('tool_search').register(NS(settings={'mode': '自動', 'threshold': 1}, add_tool=self.define,
            on=lambda name, fn, order: self.reg.events.on(name, fn, 'tool_search', order)))
        first = self.specs()
        self.assertIn('tool_search', [s['name'] for s in first])
        self.assertNotIn('mcp_local_x', wire(first).decode())
        self.assertNotIn('查詢初版', wire(first).decode())
        self.assertTrue({'tool_search','tool_describe','tool_call'} <= {t['name'] for t in first})
        self.reg.tools.pop('mcp_local_x')
        self.assertWire(first, self.specs(), '斷線')
        self.define('mcp_server_y', '新工具', {'type': 'object'}, None, 'mcp_client')
        self.define('mcp_local_x', '新說明', {'type': 'object'}, None, 'mcp_client')
        self.loop._TOOLS_FROZEN.clear()
        self.assertWire(first, self.specs(), '重連後的搜尋清單')

    def test_系統提示詞跨回合與壓縮(self):
        with patch.object(self.loop, 'build_system', AsyncMock(side_effect=['固定提示', '另一份提示'])) as build:
            get = lambda: asyncio.run(self.loop.system_for(self.ctx))
            self.assertEqual(get(), '固定提示')
            self.state(tools_drop=['screen'])
            self.ctx.session['perm'] = 'ask'
            self.assertEqual(get(), '固定提示')
            self.state(compress_count=1)
            self.assertEqual(get(), '另一份提示')
            self.assertEqual(get(), '另一份提示')
            self.assertEqual(build.await_count, 2)
        self._模型來回切換()

    def _模型來回切換(self):
        # 同一個對話，跨廠牌也不能重組共用部分。模擬工具背景更新、重開和實際的 Sign in with ChatGPT 請求。
        astra = dict(id='a', model='gpt-6.3-astra', provider='openai_compat', auth='chatgpt_plan')
        other = dict(id='b', model='other', provider='anthropic')
        sol = dict(astra, id='s', model='gpt-6.2-sol')
        ds = dict(id='ds', model='deepseek-flash', provider='openai_compat')
        self.reg.config['models'] = [astra, other, sol, ds]
        self.state(compress_count=2)
        prev = []
        for i, model in enumerate([astra, other, astra, astra, sol, astra, ds, astra, ds]):
            self.ctx.model_cfg = model
            self.ctx.session = self.store.update_session(self.sid, model=model['id'])
            note, told = self.loop.settings_note(self.ctx.session)
            self.state(told=told)
            self.store.add_message(self.sid, 'user', [{'type':'text','text':f'問題 {i}'}], {'note':note})
            system = asyncio.run(self.loop.system_for(self.ctx))
            tools = self.specs()
            hist = self.loop.history(self.sid)
            if not i:
                fixed = system, tools
                self.reg.tools['screen'].description = '尚未套用的新說明'
            with self.subTest(步驟=i):
                self.assertWire(fixed[0], system, '共用系統提示詞')
                self.assertWire(fixed[1], tools, '共用工具清單')
                self.assertWire(prev, hist[:-1], '已送過的歷史與附註')
                if i in (1, 2, 4, 5, 6, 7, 8):
                    self.assertIn(model['model'], note)
                if i == 3:
                    self.assertFalse(note)
            if model is astra:
                req = asyncio.run(self.request(False, system, astra))
                if not i:
                    first = req
                    self.assertEqual(first['input'][0]['role'], 'developer')
                else:
                    for k in ('tools', 'prompt_cache_key', 'extra_headers'):
                        if k in first:
                            self.assertWire(first[k], req[k], k)
                    self.assertWire(first['input'], req['input'][:len(first['input'])], 'SIWC 歷史')
            if model is ds:
                req = asyncio.run(self.request(True, system, ds))
                if i == 6:
                    first_ds = req
                else:
                    self.assertWire(first_ds['tools'], req['tools'], 'DeepSeek 工具')
                    self.assertWire(first_ds['messages'], req['messages'][:len(first_ds['messages'])], 'DeepSeek 歷史')
            self.store.add_message(self.sid, 'assistant', [{'type':'text','text':f'回答 {i}'}], {'model':model['id']})
            prev = self.loop.history(self.sid)
            self.loop._TOOLS_FROZEN.clear()
        self.state(compress_count=3)
        updated = asyncio.run(self.loop.system_for(self.ctx))
        self.assertIn('deepseek-flash', updated)
        self.assertIn('尚未套用的新說明', wire(self.specs()).decode())
        self.assertWire(updated, asyncio.run(self.loop.system_for(self.ctx)), '壓縮後固定')

    async def request(self, chat, system='固定提示', override=None):
        # 擷取實際傳給 SDK 的參數，停在第一個網路動作之前。
        class Captured(Exception):
            pass
        out = {}
        async def capture(**kwargs):
            out.update(kwargs)
            raise Captured
        target = NS(create=capture)
        sdk = NS(responses=target, chat=NS(completions=target))
        cfg = dict(self.ctx.model_cfg, model='deepseek-flash' if chat else 'gpt-6.3-astra', vision=True,
                   base_url='https://api.deepseek.com' if chat else 'https://api.openai.com/v1',
                   auth='' if chat else 'chatgpt_plan', effort_style='deepseek' if chat else 'openai')
        if override:
            cfg.update(override)
        tools = await self.loop.tool_specs_for(self.ctx)
        history = self.loop.history(self.sid)
        if self.ctx.session['engine_state'].get('summary'):
            hooks = {}
            plugin('context').register(NS(settings={}, on=lambda ev, fn, **kw: hooks.setdefault(ev, fn)))
            history = hooks['before_request'](history, self.ctx)
        engine = self.oa.OpenAICompat(NS(settings={}))
        fn = engine._once_chat if chat else engine._once_responses
        with patch.object(self.oa.openai, 'AsyncOpenAI', return_value=sdk), patch.object(engine, '_max_out', AsyncMock(return_value=4096)):
            with self.assertRaises(Captured):
                async for _ in fn('fixture', cfg, system, history, tools, 'high', **({} if chat else {'chatgpt': True})):
                    pass
        return json.loads(wire(out))

    def chain(self, chat):
        from PIL import Image
        field = 'messages' if chat else 'input'
        add = lambda role, blocks: self.store.add_message(self.sid, role, blocks, {'model': 'm'})
        add('user', [{'type': 'text', 'text': '逐張檢查'}])
        last = asyncio.run(self.request(chat))
        self.assertTrue(last['tools'])
        self.assertEqual(last[field][0]['role'], 'system' if chat else 'developer')
        path = Path(os.environ['WOOF_DATA']) / 'frame.png'
        for i in range(5):
            cid = f'call_{i}'
            Image.new('RGB', (24, 24), (i * 44, 10, 35)).save(path)
            picture = self.loop.snapshot_image({'path': str(path)}, self.sid)
            self.assertTrue(picture.get('snap'))
            if i > 0:
                picture['tool_image'] = True
            add('assistant', [{'type': 'thinking', 'text': f'步驟{i}', 'details': [] if chat else [
                {'type': 'reasoning', 'id': f'rs_{i}', 'summary': [], 'encrypted_content': f'sealed_{i}'}]},
                {'type': 'text', 'phase': 'commentary', 'text': f'查看第{i}張'},
                {'type': 'tool_call', 'id': cid, 'name': 'screen', 'args': {'n': i}, 'arguments_json': '{"n":'+str(i)+'}'}])
            add('tool', [{'type': 'tool_result', 'id': cid, 'name': 'screen', 'output': f'畫面{i}', 'images': [picture]}])
            if i == 2:
                self.reg.tools.pop('mcp_local_x')
                self.loop._TOOLS_FROZEN.clear()
            if i == 4:
                path.unlink()
                add('assistant', [{'type': 'text', 'text': '檢查完成', 'phase': 'final_answer'}])
                add('user', [{'type': 'text', 'text': '繼續'}])
            now = asyncio.run(self.request(chat))
            self.assertWire({k:v for k,v in last.items() if k!=field}, {k:v for k,v in now.items() if k!=field}, '模型參數與工具')
            self.assertGreater(len(now[field]), len(last[field]))
            self.assertWire(last[field], now[field][:len(last[field])], f'第{i+1}次接續的歷史')
            self.assertEqual(wire(now[field]).count(b'data:image/'), i+1)
            if chat:
                results = [m for m in now[field] if m['role'] == 'tool']
                self.assertIsInstance(results[0]['content'], str)
                for n, item in enumerate(results[1:], 1):
                    self.assertEqual(item['tool_call_id'], f'call_{n}')
                    self.assertEqual([p['type'] for p in item['content']], ['text', 'image_url'])
                self.assertEqual([m['reasoning_content'] for m in now[field] if m.get('tool_calls')], [f'步驟{n}' for n in range(i+1)])
            else:
                calls = [m for m in now[field] if m.get('type') == 'function_call']
                self.assertEqual(calls[-1]['arguments'], '{"n":'+str(i)+'}')
                self.assertEqual(sum('encrypted_content' in m for m in now[field]), i+1)
                self.assertEqual(sum(m.get('phase') == 'commentary' for m in now[field]), i+1)
            last = now

        # 中途壓縮後，使用者插話及下一回合只能在已送出的內容後面追加。
        boundary = self.store.get_messages(self.sid)[-1]['id']
        self.state(compress_count=1, summary={'through': boundary, 'text': '已檢查五張', 'quotes': '',
                   'inflight': boundary, 'inflight_text': '壓縮當時的原話：繼續'})
        add('assistant', [{'type': 'text', 'text': '目前進度'}])
        last = asyncio.run(self.request(chat))
        self.assertIn('壓縮當時的原話：繼續', wire(last[field]).decode())
        for text, meta in [('補充說明', {'steer': True}), ('下一題', {})]:
            self.store.add_message(self.sid, 'user', [{'type': 'text', 'text': text}], meta)
            self.loop._TOOLS_FROZEN.clear()
            now = asyncio.run(self.request(chat))
            self.assertWire(last[field], now[field][:len(last[field])], '壓縮後的歷史')
            self.assertIn(text, wire(now[field][len(last[field]):]).decode())
            add('assistant', [{'type': 'text', 'text': '收到'}])
            last = now

    def test_Astra連續五張截圖跨回合(self):
        self.chain(False)

    def test_DeepSeek連續五張截圖跨回合(self):
        self.chain(True)
