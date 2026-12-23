"""用假服務和合成畫面驗收，執行時以 WOOF_DATA 指定獨立目錄。"""
import asyncio
import base64
import io
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from PIL import Image

if not os.environ.get('WOOF_DATA'):
    raise RuntimeError('請先指定測試用的 WOOF_DATA')
from woof.agent import loop
from woof.loader import REG, EventBus, PluginAPI
from plugins import mcp_client as mcp, tool_search


def api(name, **settings):
    return PluginAPI(REG, NS(name=name, settings=settings, path=Path('plugins') / name))


def ctx():
    return NS(session_id='fixture', session={'engine_state': {}}, emit=AsyncMock(), tool_exclude=set(),
              tool_include=set(), tool_off=set(), tool_add=set(), cwd=os.environ['WOOF_DATA'])


class RegistryCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        p = patch.multiple(REG, tools={}, config={}, events=EventBus())
        p.start()
        self.addCleanup(p.stop)


class MCP(RegistryCase):
    async def test_按需讀取與離線查詢(self):
        from woof import mcp_catalog as cat
        client = NS(list_tools=AsyncMock(return_value=NS(tools=[NS(name='draw', description='繪製物件',
                    input_schema={'properties':{'radius':{'type':'number'}}})], next_cursor=None)),
                    call_tool=AsyncMock(return_value=NS(content=[], structured_content=None, is_error=False)))
        settings = dict(servers='art | http://localhost/fixture | Test: fixture-value')
        t = ctx()
        tc = NS(turn=t, call_id='x')
        tool_search.register(api('tool_search'))
        with patch.object(mcp._Conn, '_open', AsyncMock(return_value=client)) as opened, \
             patch.object(loop, '_approved', AsyncMock(return_value=(True, ''))) as approved, \
             patch.object(loop, 'complete', AsyncMock()) as model:
            mcp.register(api('mcp_client', **settings))
            await REG.events.emit('prepare_turn', t)
            bridge = await REG.events.pipe('tool_specs', REG.tool_specs(), t)
            boot = next(n for n in REG.tools if n.startswith('mcp_catalog_'))
            self.assertIn(boot, (await REG.tools['tool_search'].handler({'queries':['@art']}, tc))['output'])
            opened.assert_not_awaited()
            call = REG.tools['tool_call'].handler
            self.assertFalse((await call({'calls':[{'name':boot}]}, tc))['is_error'])
            approved.assert_awaited_once()
            spec = mcp._parse(settings['servers'])[0]
            self.assertNotIn('fixture-value', cat._definitions(spec).read_text('utf8'))
            self.assertFalse(cat.load_definitions(dict(spec, url='http://localhost/other')))
            await REG.events.emit('plugin_unload', 'mcp_client')
            await asyncio.sleep(.02)
            REG.tools.pop('mcp_art_draw')
            REG.events = EventBus()
            tool_search.register(api('tool_search'))
            mcp.register(api('mcp_client', **settings))
            try:
                await REG.events.emit('prepare_turn', t)
                self.assertEqual(bridge, await REG.events.pipe('tool_specs', REG.tool_specs(), t))
                self.assertIn('radius', (await REG.tools['tool_describe'].handler({'names':['mcp_art_draw']}, tc))['output'])
                self.assertEqual(opened.await_count, 1)
                f = REG.tools['mcp_art_draw'].handler
                await asyncio.gather(f({}, t), f({}, t))
                self.assertEqual((opened.await_count, client.call_tool.await_count), (2, 2))
                model.assert_not_awaited()
            finally:
                await REG.events.emit('plugin_unload', 'mcp_client')
                await asyncio.sleep(.02)

    async def test_操作完成後才計時與重新喚醒(self):
        from woof.mcp_catalog import signature
        self.assertEqual(mcp.IDLE_SECONDS, 300)
        tool = NS(name='add', description='加法', input_schema={})
        client = NS(list_tools=AsyncMock(return_value=NS(tools=[tool], next_cursor=None)))
        c = mcp._Conn({'name':'工作'}, 3)
        async def slow(*args):
            await asyncio.sleep(.06)
            self.assertIs(c.client, client)
            return NS(content=[], structured_content=None, is_error=False)
        client.call_tool = AsyncMock(side_effect=slow)
        with patch.object(mcp, 'IDLE_SECONDS', .025), patch.object(c, '_open', AsyncMock(return_value=client)) as start:
            try:
                await c.connect()
                sig = signature(tool)
                self.assertFalse((await c.call('add', {}, 'x', sig))['is_error'])
                await asyncio.wait_for(asyncio.shield(c.task), 1)
                self.assertIsNone(c.client)
                tool.input_schema = {'required':['y']}
                self.assertTrue((await c.call('add', {}, 'x', sig))['is_error'])
                self.assertEqual((start.await_count, client.call_tool.await_count), (2, 1))
            finally:
                await c.close()
            self.assertIsNone(c.timer)

    async def test_手動選模型分批整理與更新(self):
        from woof import mcp_catalog as cat
        t = ctx()
        model = {'provider':'demo','id':'自選文字模型'}
        REG.config['models'] = [model]
        tools = [NS(name=f'node_{i:03}', description='node action', input_schema={'properties':{'angle':{}}}) for i in range(300)]
        client = NS(list_tools=AsyncMock(side_effect=lambda **kw: NS(tools=tools, next_cursor=None)))
        batches = []
        async def answer(m, system, messages, **kw):
            self.assertIs(m, model)
            self.assertEqual(len(messages),1)
            self.assertNotIn('fake.exe',str(messages))
            self.assertNotIn('tools',kw)
            batch = json.loads(messages[0]['content'][0]['text'])['tools']
            batches.append(len(batch))
            return json.dumps([dict(id=x['id'], group='材質',summary='調整粗糙度',keywords='玻璃 glass') for x in batch])
        with patch.object(mcp._Conn, '_open', AsyncMock(return_value=client)), patch.object(loop, 'complete', answer), \
             patch.dict(REG.providers, {'demo':object()}), patch.dict(REG.actions, {}):
            tool_search.register(api('tool_search'))
            first = await REG.events.pipe('tool_specs', REG.tool_specs(), t)
            mcp.register(api('mcp_client', servers='Blender | fake.exe'))
            key = 'Blender'
            action = REG.actions['mcp_client','organize']
            body = dict(server=key,model=model['id'])
            try:
                await REG.events.emit('prepare_turn', t)
                self.assertEqual(batches,[])
                self.assertIn('error',await action(dict(body,model='未知')))
                self.assertEqual(batches,[])
                self.assertEqual(await action(body),{'count':300})
                self.assertEqual(sum(batches),300)
                self.assertLessEqual(max(batches),24)
                self.assertEqual(first,await REG.events.pipe('tool_specs',REG.tool_specs(),t))
                old = cat.read(key)
                self.assertEqual(len(old['items']),300)
                t.tool_off.add('mcp_Blender_node_000')
                args = {'queries':['@servers','@Blender','@Blender/材質 #2','玻璃']}
                out = json.loads((await REG.tools['tool_search'].handler(args,NS(turn=t)))['output'])
                self.assertEqual(out['results'][0]['servers'],{'Blender':299})
                self.assertEqual(out['results'][1]['groups'],{'材質':299})
                self.assertEqual(out['results'][2]['matches'][0],'mcp_Blender_node_006')
                self.assertEqual(len(out['results'][3]['matches']),5)
                told = {}
                self.assertIn('材質(300)',cat.notice(REG,t.session,REG.tools,told))
                self.assertFalse(cat.notice(REG,t.session,REG.tools,told))
                self.assertFalse(cat.notice(REG,t.session,set(REG.tools)-{'mcp_Blender_node_001'},told))   # 數量變了也不重說
                self.assertTrue(cat.notice(REG,dict(t.session,engine_state={'compress_count':9}),REG.tools,told))
                with patch.object(loop,'_snapshot',return_value=('x','[{"name":"tool_call"}]')):
                    out = await REG.tools['tool_call'].handler({'calls':[dict(name='tool_search',arguments=args)]},NS(turn=t,call_id='x'))
                    self.assertIn('材質',out['output'])
                tools[1].description = 'changed'
                await REG.events.emit('prepare_turn', t)
                self.assertEqual(sum(batches),300)
                with patch.object(loop,'complete',AsyncMock(return_value='[]')):
                    self.assertIn('error',await action(body))
                self.assertEqual(old,cat.read(key))
                self.assertFalse(REG.tools['mcp_Blender_node_001'].mcp_card)
                self.assertTrue((await REG.events.collect('mcp_status'))[0][0]['catalog']['changed'])
            finally:
                await REG.events.emit('plugin_unload','mcp_client')
                await asyncio.sleep(.02)

    async def test_本機子程序連線與釋放(self):
        spec = mcp._parse(f'本機 | "{sys.executable}" -I -B "{Path("tests/fake_mcp.py").resolve()}"')[0]
        c = mcp._Conn(spec, 12)
        try:
            self.assertTrue(await c.connect())
            self.assertEqual({t.name for t in c.tools}, {'add', 'echo'})
            result = await c.call('add', {'a': 8, 'b': 9}, 'fixture')
            self.assertFalse(result['is_error'])
            self.assertIn('17', result['output'])
        finally:
            await c.close()
        self.assertIsNone(c.task)
        self.assertIsNone(c.client)

    async def test_程式沒開就自動開好再執行(self):
        import socket
        import tempfile
        from woof import launch
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            port = s.getsockname()[1]
        folder = Path(tempfile.mkdtemp(dir=os.environ['WOOF_DATA']))
        app = folder / 'app.py'
        app.write_text(f"""import os,socket,time
open(r'{folder / 'runs.txt'}','a').write(f'{{os.getpid()}}\\n')
s=socket.socket();time.sleep(.6);s.bind(('127.0.0.1',{port}));s.listen();s.settimeout(20)
try:s.accept()
except OSError:pass
""", 'utf8')
        line = launch.put('art | http://localhost/fixture | Test: v', f'"{sys.executable}" -I "{app}"', port)
        self.assertEqual(mcp._parse(line)[0], mcp._parse('art | http://localhost/fixture | Test: v')[0])   # 連線設定不變，清單不用重讀
        self.assertEqual(launch.put(line, '', 0), 'art | http://localhost/fixture | Test: v')

        def reply(text, bad):
            return NS(content=[NS(type='text', text=text)], structured_content=None, is_error=bad)

        async def tool(name, args):
            if name == 'docs':
                return reply('找不到這一頁', True)
            return reply('畫好了', False) if launch.listening(port) else reply(f'Cannot connect to app at localhost:{port}', True)

        client = NS(list_tools=AsyncMock(return_value=NS(tools=[NS(name='draw'), NS(name='docs')], next_cursor=None)),
                    call_tool=AsyncMock(side_effect=tool))
        c = mcp._Conn({'name': 'art'}, 12)
        c.app = launch.parse(line)
        runs = folder / 'runs.txt'
        guards = []
        with patch.object(c, '_open', AsyncMock(return_value=client)), \
             patch.object(launch, 'guard', lambda *a: guards.append(a)):
            try:
                self.assertTrue((await c.call('docs', {}, 'fixture'))['is_error'])     # 跟程式無關的錯：不去開
                self.assertFalse(runs.exists())
                a, b = await asyncio.gather(c.call('draw', {}, 'fixture'), c.call('draw', {}, 'fixture'))
                self.assertFalse(a['is_error'] or b['is_error'])
                self.assertIn('已自動開啟', a['output'])
                self.assertEqual(b['output'], '畫好了')
                self.assertEqual(len(runs.read_text().split()), 1)                    # 同時呼叫也只開一個
                self.assertEqual([g[1:] for g in guards], [(port, mcp.IDLE_SECONDS, None)])   # 只看守自己開的那個
                socket.create_connection(('127.0.0.1', port), 5).close()              # 讓假程式結束
                for _ in range(100):
                    if not launch.listening(port):
                        break
                    await asyncio.sleep(.05)
                c.app_started = 0.0
                with patch.object(launch, 'opened', return_value=True), patch.object(mcp, 'OPENED_SECONDS', .2):
                    out = await c.call('draw', {}, 'fixture')                         # 開著但伺服器沒啟動：不開第二個
                self.assertTrue(out['is_error'])
                self.assertIn('工具本身可以用', out['output'])
                self.assertEqual(len(runs.read_text().split()), 1)
                c.app = {'command': str(folder / 'none.exe'), 'port': port}
                self.assertIn('自動開啟也沒成功', (await c.call('draw', {}, 'fixture'))['output'])
            finally:
                await c.close()

    async def test_自動開的程式閒置後先存檔再關(self):
        import subprocess
        from woof import launch
        port, note = 1, launch._note(1)
        self.assertIsNone(launch.saver({}, ['draw']))
        save = launch.saver({'command': 'x', 'args': []}, ['draw', 'execute_blender_code'])
        self.assertIn('save_mainfile', save['args']['code'])
        compile(save['args']['code'], 'save', 'exec')
        launch.mark(port, busy=False)                                    # 使用者自己開的：沒有紀錄，不會多出來
        self.assertFalse(note.exists())
        note.parent.mkdir(exist_ok=True)

        def run(results, busy=False, idle=.1, host=os.getpid()):
            """假程式跑看守流程，回傳（關了沒, 存檔幾次）。假程式收到關閉就結束。"""
            app = subprocess.Popen([sys.executable, '-c', 'import time;time.sleep(3)'])
            note.write_text(json.dumps({'last': 0, 'busy': busy, 'idle': idle}), 'utf8')
            closed = []
            with patch.object(launch, '_save', side_effect=results) as saved, patch.object(launch, '_using', return_value=False), \
                 patch.object(launch, 'owner', return_value=app.pid), \
                 patch.object(launch, '_close', lambda pid: (closed.append(pid), app.kill())):
                launch._guard(dict(pid=app.pid, port=port, host=host, note=str(note), save=save, step=.05))
            app.wait()
            self.assertFalse(note.exists())
            return closed == [app.pid], saved.call_count

        self.assertEqual(await asyncio.to_thread(run, ['saved']), (True, 1))
        self.assertEqual(await asyncio.to_thread(run, ['working', RuntimeError('滿了'), 'saved']), (True, 3))   # 算圖中、沒存成：先不關
        self.assertEqual(await asyncio.to_thread(run, ['saved'], True), (False, 0))                          # 正在執行
        self.assertEqual(await asyncio.to_thread(run, ['saved'], False, 0), (False, 0))                      # 持續連線
        self.assertEqual(await asyncio.to_thread(run, ['saved'], True, 0, 0), (True, 1))                     # WOOF 結束
        self.assertEqual(await asyncio.to_thread(run, [RuntimeError('滿了')], False, 0, 0), (False, 1))       # 結束時沒存成：留著

    async def test_初始化中斷後可重新連線(self):
        c = mcp._Conn({'name':'測試'}, 1)
        client = NS(list_tools=AsyncMock(return_value=NS(tools=[],next_cursor=None)))
        with patch.object(c, '_open', AsyncMock(side_effect=[ConnectionError(), client])):
            try:
                with self.assertRaises(ConnectionError):
                    await c.connect()
                self.assertTrue(c.error)
                self.assertTrue(await c.connect())
                self.assertIsNone(c.error)
            finally:
                await c.close()

    async def test_分頁與游標(self):
        page = lambda n, c: NS(tools=[NS(name=n)], next_cursor=c)
        client = NS(list_tools=AsyncMock(side_effect=[page('a', 'p2'), page('b', None)]))
        self.assertEqual([t.name for t in await mcp._catalog(client)], ['a', 'b'])
        client.list_tools.assert_called_with(cursor='p2')
        client.list_tools.side_effect = [page('a', 'p2'), page('b', 'p2')]
        with self.assertRaises(ValueError):
            await mcp._catalog(client)

    async def test_斷線只重連不重送(self):
        tool = lambda n: NS(name=n, description='測試', input_schema={'type':'object'})
        first = NS(list_tools=AsyncMock(return_value=NS(tools=[tool('echo')],next_cursor=None)),
                   call_tool=AsyncMock(side_effect=ConnectionResetError()))
        second = NS(list_tools=AsyncMock(return_value=NS(tools=[tool('add')],next_cursor=None)))
        t = ctx()
        with patch.object(mcp._Conn, '_open', AsyncMock(side_effect=[first, second])) as start:
            mcp.register(api('mcp_client', servers='demo | fake', persistent=['demo']))
            try:
                await asyncio.gather(*(REG.events.emit('prepare_turn', t) for _ in range(2)))
                f = REG.tools['mcp_demo_echo'].handler
                self.assertTrue((await f({}, t))['is_error'])
                self.assertTrue((await f({}, t))['is_error'])
                self.assertEqual(first.call_tool.await_count, 1)
                await REG.events.emit('prepare_turn', t)
                self.assertEqual(start.await_count, 2)
                self.assertEqual(list(REG.tools), ['mcp_demo_add'])
            finally:
                await REG.events.emit('plugin_unload', 'mcp_client')
                await asyncio.sleep(.02)

    async def test_工具目錄留在本機(self):
        t = ctx()
        tool_search.register(api('tool_search'))
        a = api('mcp_client')
        for i in range(300):
            a.add_tool(f'mcp_test_{i}', '獨立目錄', {'type':'object'}, None)
        specs = await REG.events.pipe('tool_specs', REG.tool_specs(), t)
        self.assertNotIn('獨立目錄', json.dumps(specs, ensure_ascii=False))
        self.assertEqual([s['name'] for s in specs], list(tool_search.BRIDGE))
        t.tool_off.add('mcp_test_0')
        r = await REG.tools['tool_search'].handler({'queries':['獨立目錄']}, NS(turn=t))
        self.assertNotIn('mcp_test_0', json.loads(r['output'])['tools'])
        self.assertIn('mcp_test_1', json.loads(r['output'])['tools'])

    async def test_圖片經過橋接與服務商(self):
        from plugins import openai_compat, anthropic
        buf = io.BytesIO()
        Image.new('RGB', (80,40), 'orange').save(buf,'PNG')
        block = NS(type='image',data=base64.b64encode(buf.getvalue()).decode())
        r = mcp._result(NS(content=[block],is_error=False,structured_content={'值':0}), 'fixture')
        tool_search.register(api('tool_search'))
        api('mcp_client').add_tool('mcp_demo_art','圖片',{},AsyncMock(return_value=r))
        t = ctx()
        with patch.object(loop, '_approved', AsyncMock(return_value=(True, ''))):
            for count in (1, 2):
                call = {'name':'tool_call','id':'test','args':{'calls':[{'name':'mcp_demo_art'}]*count}}
                result = await loop._run_tool(call, t)
                self.assertEqual(len(result['images']), count)
        history = [{'role':'tool','content':[result]}]
        m = openai_compat._to_chat(history, True, 'all', tool_images=True)
        self.assertEqual([x['role'] for x in m], ['tool'])
        self.assertEqual(len(m[0]['content']), 3)
        self.assertEqual(len(openai_compat._to_chat(history, True, 'all')), 2)
        self.assertEqual(len(anthropic._result_content(result)), 3)
        self.assertIn('input_image', json.dumps(openai_compat._to_responses(history, True, 'all')))


class Desktop(RegistryCase):
    def setUp(self):
        super().setUp()
        from plugins import computer
        self.c = computer
        computer.register(api('computer'))

    async def test_一般工具與權限(self):
        from woof import perms
        from woof.agent.tasks import PLAN_TOOLS
        self.assertIn('computer_use', REG.tools)
        self.assertEqual(loop.active_tool_specs(), [])
        self.assertEqual([x['name'] for x in loop.active_tool_specs(include={'computer_use'})], ['computer_use'])
        self.assertIn('computer_use', PLAN_TOOLS)
        for read_only in (True, False):
            self.assertIn('computer_use', loop.mutating_tools(read_only))
        for mode, decision in [('readonly','deny'),('ask','ask'),('auto','auto')]:
            self.assertEqual(perms.decide(mode,'computer_use',{})['decision'],decision)
        t = ctx()
        with patch.object(self.c,'_run',return_value={'output':'完成'}) as run, patch.object(loop,'_approved',AsyncMock(return_value=(True,''))):
            call = {'id':'a','name':'computer_use','args':{'actions':[{'action':'info'}]}}
            self.assertTrue((await loop._run_tool(call,t))['is_error'])
            run.assert_not_called()
            t.tool_include.add('computer_use')
            self.assertFalse((await loop._run_tool(call,t))['is_error'])
            run.assert_called_once()

    async def test_負座標副螢幕與縮圖點選(self):
        from unittest.mock import Mock
        win = Mock()
        win.desktop.return_value = (-2560,-120,4480,1600)
        win.monitors.return_value = {1:(0,0,1920,1080),2:(-2560,-120,2560,1440)}
        win.capture.side_effect = lambda rect: Image.new('RGB', rect[2:], 'green')
        args = {'actions':[{'action':'screenshot','monitor':2}]}
        r = self.c._perform(win,args,'fixture')
        view = json.loads(r['output'].splitlines()[-1])['view']
        self.assertEqual(view[:4],[-2560,-120,2560,1440])
        self.assertLess(view[4],2560)
        with Image.open(r['images'][0]['path']) as im:
            self.assertEqual(list(im.size),view[4:])
        at = [view[4]//2,view[5]//2]
        acts = [{'action':'click','at':at,'button':'right'}, {'action':'drag','at':at,'to':[0,0]},
                {'action':'scroll','at':at,'delta':[0,-2]}, {'action':'key','key':'Ctrl+S'},
                {'action':'type','text':'剪接 🎵'}, {'action':'resize','hwnd':9,'box':[-200,0,150,160]}]
        self.c._perform(win, {'view':view,'actions':acts}, 'fixture')
        x,y = win.pointer.call_args_list[0].args[1]
        self.assertLessEqual(abs(x+1280),2)
        self.assertLessEqual(abs(y-600),2)
        self.assertEqual(win.pointer.call_count,3)
        win.key.assert_called_once_with('Ctrl+S')
        win.type_text.assert_called_once_with('剪接 🎵')
        win.window.assert_called_once_with('resize',9,(-200,0,150,160))
        with self.assertRaises(ValueError):
            self.c._point([view[4],0],view)
        self.assertEqual(self.c._crop((-300,-80,200,160),(-200,-120,400,280)),(-200,-80,100,160))

    @unittest.skipUnless(sys.platform=='win32','Windows')
    async def test_Windows鍵盤滑鼠封包與拖曳中止(self):
        import threading
        from plugins.computer import windows as w
        win = w.Windows(threading.Event())
        sent = []
        def send(n, events, size):
            self.assertEqual(size, 40 if w.C.sizeof(w.C.c_void_p) == 8 else 28)
            sent.extend(events)
            return n
        with patch.object(w,'_send',send), patch.object(w,'_down',return_value=0), patch.object(w,'_set_pos',return_value=1), patch.object(w,'_from_point',return_value=1), patch.object(win,'cursor',return_value=(-5,0)):
            win.key('Ctrl+Shift+S')
            self.assertEqual([i.event.keyboard.key for i in sent],[17,16,83,83,16,17])
            sent.clear()
            win.type_text('繁中🎵')
            self.assertEqual(bytes().join(int(e.event.keyboard.scan).to_bytes(2,'little') for e in sent[::2]).decode('utf-16-le'),'繁中🎵')
            sent.clear()
            win.pointer('click',(-5,0),(-5,0),{'button':'right'})
            self.assertEqual([i.event.mouse.flags for i in sent],[8,16])
            sent.clear()
            win.cancel.set()
            with self.assertRaises(InterruptedError):
                win.pointer('drag',(-5,0),(40,30),{'key':'Ctrl'})
            self.assertEqual([i.event.mouse.flags for i in sent if i.kind==0],[2,4])
            self.assertEqual(sent[-1].event.keyboard.flags,2)

    async def test_截圖走一般工具結果(self):
        from unittest.mock import Mock
        win = Mock()
        win.desktop.return_value = (0,0,1024,768)
        win.capture.return_value = Image.new('RGB',(100,100),'blue')
        t = ctx()
        t.tool_include.add('computer_use')
        call = {'id':'shot','name':'computer_use','args':{'actions':[{'action':'screenshot','box':[20,10,100,100]}]}}
        with patch.object(self.c,'_run', side_effect=lambda args,sid,cancel:self.c._perform(win,args,sid)), patch.object(loop,'_approved',AsyncMock(return_value=(True,''))):
            result = await loop._run_tool(call,t)
        self.assertEqual(result['images'][0]['size'], [100,100])
        self.assertEqual(result['images'][0]['snap'],result['images'][0]['path'])
        self.assertTrue(Path(result['images'][0]['path']).is_file())


class NetworkMCP(RegistryCase):
    async def test_本機HTTP與標頭(self):
        import socket
        import uvicorn
        from fake_mcp import mcp as demo
        inner = demo.streamable_http_app(streamable_http_path='/mcp', json_response=True)
        received = []
        async def app(scope, receive, send):
            if scope['type']=='http':
                received.append(dict(scope['headers']).get(b'x-woof-fixture'))
            await inner(scope,receive,send)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0))
            url = f'http://127.0.0.1:{sock.getsockname()[1]}/mcp'
            spec = mcp._parse('測試 | '+url+' | X-Woof-Fixture: ok')[0]
            server = uvicorn.Server(uvicorn.Config(app,log_level='error',lifespan='on',ws='none'))
            task = asyncio.create_task(server.serve(sockets=[sock]))
            conn = mcp._Conn(spec, 8)
            try:
                async with asyncio.timeout(5):
                    while not server.started and not task.done():
                        await asyncio.sleep(.02)
                self.assertTrue(server.started)
                await conn.connect()
                r = await conn.call('echo',{'text':'回聲'},'fixture')
                self.assertIn('回聲',r['output'])
                self.assertEqual(set(received),{b'ok'})
            finally:
                await conn.close()
                server.should_exit = True
                await asyncio.wait_for(task,5)


class ToolPanel(RegistryCase):
    async def test_插件載入與本回合開關(self):
        from woof import store, server
        info = next(p for p in REG.discover() if p.name=='computer')
        REG._load(info)
        self.assertTrue(info.loaded,info.error)
        self.assertIn('computer_use',REG.tools)
        if sys.platform == 'win32':
            from importlib import import_module
            win = import_module('woof_plugins.computer.windows')
            with patch.object(win, 'Windows') as driver:
                driver.return_value.__enter__.return_value.info.return_value = {'測試螢幕': 2}
                result = await REG.tools['computer_use'].handler({'actions':[{'action':'info'}]},ctx())
                self.assertIn('測試螢幕',result['output'])
        sid = store.create_session('m',None,'工具開關測試')['id']
        self.addCleanup(store.delete_session,sid)
        def get():
            t = ctx()
            t.session_id = sid
            t.session = store.get_session(sid)
            t.model_cfg = {'id':'m'}
            t.tool_include = set((t.session.get('engine_state') or {}).get('tools_on', []))
            return t
        row = (await loop.tool_overview(get()))[0]
        self.assertEqual((row['name'],row['enabled']),('computer_use',False))
        await server.set_session_tool(sid, {'name':'computer_use','on':True,'when':'now'})
        row = (await loop.tool_overview(get()))[0]
        self.assertTrue(row['enabled'] and row['session_on'] and row['sent'])
        await server.set_session_tool(sid, {'name':'computer_use','on':False,'when':'now'})
        self.assertFalse((await loop.tool_overview(get()))[0]['enabled'])
        with patch.object(server,'broadcast',AsyncMock()),patch.object(server,'save_config'):
            await server.set_tools({'disabled':[]})
            self.assertIn('computer_use',loop.disabled_tools())
            await server.set_tools({'computer_use_enabled':True})
            self.assertNotIn('computer_use',loop.disabled_tools())
            await server.set_tools({'computer_use_enabled':False})
            self.assertIn('computer_use',loop.disabled_tools())
