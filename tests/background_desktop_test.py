"""合成視窗、輸入封包和本機助手通訊。"""
import asyncio
import json
import os
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from PIL import Image

if not os.environ.get('WOOF_DATA'):
    raise RuntimeError('請指定測試用 WOOF_DATA')
from woof.agent import loop, desktop, tasks
from plugins import computer as c


def driver():
    win=Mock()
    win.identity.return_value=(51,9,-800,20,800,500)
    win.capture_window.side_effect=lambda h:(Image.new('RGB',(800,500),'green'),(-800,20,800,500))
    win.active.return_value=True
    return win


class Operations(unittest.TestCase):
    def setUp(self):
        self.win=driver()

    def go(self,*actions,**opts):
        return c._perform(self.win,{'hwnd':12,'actions':list(actions),**opts},self.id(),{'physical':False})

    def test_條件成立後才輸入並核對值(self):
        self.win.request.side_effect=[None,{'enabled':True},{'element':'3.4'},{'matches':True,'value':'1920'}]
        r=self.go({'action':'wait_for','name':'寬度','state':'enabled'},
                  {'action':'type','aid':'width','text':'1920'})
        self.assertEqual([x.args[0] for x in self.win.request.call_args_list],['read','read','set_value','read'])
        self.assertEqual(self.win.request.call_args.kwargs['element'],'3.4')
        self.assertEqual(r['output'].count('已驗證'),2)
        self.assertFalse(r['images'])

    def test_讀回不符停止剩餘動作(self):
        self.win.request.side_effect=[{'element':'3'},{'matches':False,'value':'100'}]
        with self.assertRaisesRegex(RuntimeError,'第 1 步.*100'):
            self.go({'action':'set_value','aid':'w','text':'1920','ms':0},{'action':'key','key':'Enter'})
        self.win.background.assert_not_called()

    def test_先辨認新視窗再切換操作對象(self):
        self.win.info.return_value={'windows':[{'hwnd':15,'title':'素材匯入'}]}
        self.go({'action':'wait_for','window':'匯入'}, {'action':'key','key':'Tab'})
        self.assertEqual(self.win.background.call_args.args[:2],(15,'key'))
        self.win.focus.assert_not_called()
        self.win.key.assert_not_called()

    def test_同名視窗保留判斷給模型(self):
        self.win.info.return_value={'windows':[{'hwnd':i,'title':'素材'} for i in (1,2)]}
        with self.assertRaisesRegex(RuntimeError,'多個'):
            self.go({'action':'wait_for','window':'素材'},{'action':'key','key':'Enter'})
        self.win.background.assert_not_called()

    def test_視窗尺寸或程序改變即停(self):
        self.win.identity.side_effect=[(51,9,1,2,3,4),(52,9,1,2,3,4)]
        with self.assertRaisesRegex(RuntimeError,'第 2 步'):
            self.go({'action':'key','key':'Tab'},{'action':'key','key':'Enter'})
        self.win.background.assert_called_once()

    def test_遮住的視窗取獨立圖與差異圖(self):
        def shot(**params):
            return self.go({'action':'screenshot',**params})
        first=shot()
        self.assertEqual(first['images'][0]['size'],[800,500])
        self.assertFalse(shot()['images'])
        blue=Image.new('RGB',(800,500),'green')
        blue.putpixel((400,200),(0,0,255))
        self.win.capture_window.side_effect=None
        self.win.capture_window.return_value=blue,(-800,20,800,500)
        note=json.loads(shot()['output'].splitlines()[-1])
        self.assertEqual(note['範圍'],'變動區域')
        self.assertEqual(note['view'][:4],[-464,156,129,129])
        self.go({'action':'click','at':[64,64]},view=note['view'],snapshot=note['snapshot'])
        self.assertEqual(self.win.background.call_args.args[3],(-400,220))
        self.assertEqual(shot(full=True)['images'][0]['size'],[800,500])
        self.assertEqual(shot(box=[-450,120,100,100])['images'][0]['size'],[100,100])
        self.win.capture.assert_not_called()
        self.win.identity.return_value=(55,9,-800,20,800,500)
        with self.assertRaisesRegex(RuntimeError,'重新截圖'):
            self.go({'action':'click','at':[64,64]},view=note['view'],snapshot=note['snapshot'])
        self.win.background.assert_called_once()

    def test_人正在操作時中止元件變更(self):
        self.win.quiet.side_effect=InterruptedError('使用者正在操作')
        with self.assertRaisesRegex(RuntimeError,'使用者正在操作'):
            self.go({'action':'click','name':'確定'})
        self.win.request.assert_not_called()
        self.win.pointer.assert_not_called()

    def test_送出後依實際狀態驗收(self):
        self.win.request.side_effect=[{'element':'3'},{'toggle':'Off'}]
        with self.assertRaisesRegex(RuntimeError,'第 2 步') as r:
            self.go({'action':'toggle','name':'循環'},{'action':'verify','name':'循環','state':'checked'},
                    {'action':'key','key':'Enter'})
        self.assertIn('已送出',str(r.exception))
        self.win.background.assert_not_called()


class Permission(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ctx=SimpleNamespace(turn=SimpleNamespace(session={}),session_id='fixture')
        self.args={'hwnd':12,'foreground':True,'actions':[{'action':'key','key':'Enter'}]}

    async def test_僅限背景與明確拒絕(self):
        with patch.object(tasks,'ask',AsyncMock(return_value='保持背景')) as ask,patch.object(c,'_run') as run:
            r=await c.computer_use(self.args,self.ctx,{'mode':'僅限背景'})
            self.assertTrue(r['is_error'])
            ask.assert_not_called()
            r=await c.computer_use(self.args,self.ctx)
            self.assertTrue(r['is_error'])
            ask.assert_awaited_once()
            run.assert_not_called()

    async def test_只有本批前景(self):
        with patch.object(tasks,'ask',AsyncMock(return_value='允許這一批使用前景')) as ask,patch.object(c,'_run') as run:
            await c.computer_use(self.args,self.ctx)
            self.assertTrue(run.call_args.args[0]['_settings']['physical'])
            await c.computer_use({**self.args,'foreground':False,'_settings':{'physical':True}},self.ctx)
            self.assertFalse(run.call_args.args[0]['_settings']['physical'])
            ask.assert_awaited_once()

    async def test_中止等待子程序完成(self):
        start=threading.Event(); end=threading.Event()
        def work(args,sid,cancel):
            start.set()
            if cancel.wait(2): end.set()
        with patch.object(c,'_run',side_effect=work):
            task=asyncio.create_task(c.computer_use({'actions':[{'action':'info'}]},self.ctx))
            self.assertTrue(await asyncio.to_thread(start.wait,2))
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task
            self.assertTrue(end.is_set())


class Scheduling(unittest.TestCase):
    def test_只有獨立背景批次可並行(self):
        def call(h,**kw):
            return {'name':'computer_use','args':dict(hwnd=h,actions=[{'action':'key','key':'Enter'}],**kw)}
        a,b=call(1,independent=True),call(2,independent=True)
        self.assertEqual(loop.plan_segments([a,b],None),[('parallel',[0,1])])
        for other in (a,call(2),call(2,foreground=True,independent=True)):
            self.assertEqual(loop.plan_segments([a,other],None),[('seq',[0,1])])
        r,s=call(1),call(2)
        for x in r,s: x['args']['actions']=[{'action':'screenshot'}]
        self.assertEqual(loop.plan_segments([r,s],None),[('parallel',[0,1])])

    def test_桌面獨占等待與視窗並行(self):
        from concurrent.futures import ThreadPoolExecutor
        cancel=threading.Event()
        def enter(h):
            with desktop.reserve(h,cancel): return h
        with ThreadPoolExecutor(3) as pool:
            with desktop.reserve(1,cancel):
                same=pool.submit(enter,1)
                other=pool.submit(enter,2)
                self.assertEqual(other.result(2),2)
                all_windows=pool.submit(enter,None)
                self.assertFalse(same.done())
                self.assertFalse(all_windows.done())
            self.assertEqual(same.result(2),1)
            self.assertIsNone(all_windows.result(2))


@unittest.skipUnless(sys.platform=='win32','Windows')
class NativeTest(unittest.TestCase):
    def test_編譯與繁中管線(self):
        from plugins.computer.native import Native
        agent=Native(lambda:None)
        try:
            for name in ('本機視窗','第二筆 🎵'):
                self.assertEqual(agent.call('ping',name=name),{'ready':True,'name':name})
        finally:
            agent.close()
        self.assertIsNotNone(agent.p.poll())

    def test_模擬背景點擊鍵盤拖曳與放開(self):
        from plugins.computer import windows as w
        win=w.Windows(threading.Event())
        win.quiet=Mock();win.available=Mock();win.identity=Mock(return_value=(1,2,3,4,5,6))
        with patch.multiple(w,_post=Mock(return_value=1),_root=Mock(return_value=20),
                _identity=Mock(return_value=(1,2)),_keyboard_target=Mock(return_value=21),
                _mouse_target=Mock(return_value=(21,(17,12))),_client_point=Mock(return_value=(18,19)),
                _down=Mock(return_value=0),_send=Mock(),_set_pos=Mock(),_scan=Mock(return_value=1)):
            win.background(20,'click',{},(1,1))
            self.assertEqual([x.args[1] for x in w._post.call_args_list],[0x201,0x202])
            self.assertEqual(w._post.call_args.args[3],12<<16|17)
            w._post.reset_mock()
            win.background(20,'type',{'text':'繁中🎬'})
            self.assertEqual(b''.join(x.args[2].to_bytes(2,'little') for x in w._post.call_args_list).decode('utf-16-le'),'繁中🎬')
            w._post.reset_mock()
            win.background(20,'key',{'key':'Enter'})
            self.assertEqual([x.args[1] for x in w._post.call_args_list],[0x100,0x101])
            win.background(20,'scroll',{'delta':[0,-2]},(1,1))
            self.assertEqual(w._post.call_args.args[1],0x20a)
            win.pause=Mock(side_effect=InterruptedError())
            with self.assertRaises(InterruptedError):win.background(20,'drag',{},(1,1),(6,6))
            self.assertEqual(w._post.call_args.args[1],0x202)
            w._send.assert_not_called();w._set_pos.assert_not_called()


class BatchChecks(unittest.IsolatedAsyncioTestCase):
    async def test_已插話或更新設定就不開始(self):
        ctx=SimpleNamespace(session_id='fixture')
        args={'actions':[{'action':'info'}]}
        with patch.object(c,'_run') as run:
            with patch.object(loop,'_user_steer_waiting',return_value=True):
                self.assertTrue((await c.computer_use(args,ctx))['is_error'])
            self.assertTrue((await c.computer_use(args,ctx,{'active':lambda:False}))['is_error'])
            run.assert_not_called()

    async def test_前景模式工具按原順序執行(self):
        plugin=SimpleNamespace(settings={'mode':'前景操作'})
        calls=[{'name':'computer_use','args':{'hwnd':n,'independent':True,'actions':[{'action':'click','at':[5,5]}]}} for n in (1,2)]
        with patch.dict(loop.REG.plugins,{'computer':plugin}):
            self.assertEqual(loop.plan_segments(calls,None),[('seq',[0,1])])

    async def test_重新取得中斷批次的畫面(self):
        win=driver();sid=self.id()
        args={'hwnd':7,'actions':[{'action':'screenshot'},{'action':'verify','name':'匯出完成'}]}
        win.request.return_value=None
        with self.assertRaisesRegex(RuntimeError,'第 2 步'):
            c._perform(win,args,sid,{'physical':False})
        args['actions'].pop()
        self.assertEqual(len(c._perform(win,args,sid,{'physical':False})['images']),1)

    @unittest.skipUnless(sys.platform=='win32','Windows')
    async def test_插件模式與視窗批次串接(self):
        from woof.loader import PluginAPI
        from plugins.computer import windows
        api=PluginAPI(loop.REG,SimpleNamespace(name='computer',path='.',settings={'mode':'僅限背景'}))
        win=driver();win.request.return_value={'name':'按鈕','enabled':True}
        with patch.dict(loop.REG.tools,{},clear=True),patch.object(windows,'Windows') as fake:
            fake.return_value.__enter__.return_value=win
            c.register(api)
            args={'hwnd':12,'actions':[{'action':'click','at':[-410,120]},{'action':'verify','name':'按鈕','state':'enabled'},{'action':'screenshot'}]}
            r=await loop.REG.tools['computer_use'].handler(args,SimpleNamespace(session_id=self.id()))
            self.assertIn('已驗證',r['output'])
            self.assertEqual(len(r['images']),1)
            win.background.assert_called_once()
            win.pointer.assert_not_called()
            win.focus.assert_not_called()
