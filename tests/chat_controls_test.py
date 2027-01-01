"""對話鎖和回溯。只用隔離資料庫。"""
import os
import tempfile
import unittest
from unittest.mock import patch, AsyncMock

os.environ.setdefault('WOOF_DATA', tempfile.mkdtemp(prefix='woof_chat_controls_'))
from woof import server, store
from woof.agent import loop


class ChatControls(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.sid = store.create_session(None, None)['id']
        self.other = store.create_session(None, None)['id']
        mock = patch.object(server, 'broadcast', new_callable=AsyncMock)
        self.events = mock.start()
        self.addCleanup(mock.stop)

    def msg(self, sid, role='user'):
        return store.add_message(sid, role, [{'type': 'text', 'text': '訊息'}])['id']

    async def test_鎖住子對話時整批保留(self):
        gid = store.create_group('資料')['id']
        store.update_session(self.sid, grp=gid)
        store.update_session(self.other, parent=self.sid, archived=1)
        self.msg(self.other)
        await server.patch_session(self.other, {'locked': True})
        self.assertTrue(store.get_session(self.other)['locked'])
        with self.assertRaises(PermissionError):
            store.delete_session(self.other)
        with patch.object(server.procs, 'stop_session_tasks') as stop:
            for f in (server.delete_session(self.other), server.delete_session(self.sid), server.groups_delete(gid, 1)):
                with self.assertRaises(server.HTTPException) as cm:
                    await f
                self.assertEqual(cm.exception.status_code, 409)
            stop.assert_not_called()
        self.assertEqual(store.group_session_ids(gid), [self.sid])
        self.assertEqual(len(store.get_messages(self.other)), 1)
        await server.patch_session(self.other, {'locked': False})
        self.assertEqual((await server.groups_delete(gid, 1))['deleted'], 2)
        self.assertIsNone(store.get_session(self.other))

    async def test_批刪只留下上鎖的子代理(self):
        free = store.create_session(None, None)['id']
        for sid in (free, self.other):
            store.update_session(sid, parent=self.sid)
        await server.patch_session(self.sid, {'locked': True})
        await server.patch_session(self.other, {'locked': True})
        await server.patch_session(self.other, {'archived': True})
        self.msg(self.other)
        with patch.object(server.procs, 'stop_session_tasks') as stop:
            r = await server.delete_children(self.sid, {'ids': [free, self.other, free]})
            self.assertEqual(r, {'deleted': [free], 'kept': [self.other]})
            stop.assert_called_once_with(free, include_background=True)
            self.assertIsNone(store.get_session(free))
            self.assertEqual(len(store.get_messages(self.other)), 1)
            self.assertTrue(store.get_session(self.other)['locked'])
            self.assertEqual((await server.delete_children(self.sid, {'ids': [self.other]}))['deleted'], [])
            stop.assert_called_once()
        self.assertTrue((await server.patch_session(self.other, {'locked': False}))['archived'])
        self.assertEqual((await server.delete_children(self.sid, {'ids': [self.other]}))['deleted'], [self.other])
        self.assertTrue(store.get_session(self.sid)['locked'])

    async def test_批刪範圍只限本對話(self):
        child = store.create_session(None, None)['id']
        store.update_session(child, parent=self.sid)
        for bad in ([], 'abc', [child, self.sid], [child, self.other], [None], [child, 'missing']):
            with self.assertRaises(server.HTTPException):
                await server.delete_children(self.sid, {'ids': bad})
            self.assertIsNotNone(store.get_session(child))

    async def test_鎖住更深一層時保留它所屬的分支(self):
        branch = store.create_session(None, None)['id']
        leaf = store.create_session(None, None)['id']
        store.update_session(branch, parent=self.sid)
        store.update_session(leaf, parent=branch, locked=1)
        store.update_session(self.other, parent=self.sid)
        result = await server.delete_children(self.sid, {'ids': [branch, self.other]})
        self.assertEqual(result, {'deleted': [self.other], 'kept': [branch]})
        self.assertEqual(store.get_session(leaf)['parent'], branch)
        self.assertEqual(store.get_session(branch)['parent'], self.sid)

    async def test_封存鎖與回溯獨立(self):
        await server.patch_session(self.sid, {'archived': True})
        await server.patch_session(self.sid, {'locked': True})
        with self.assertRaises(server.HTTPException):
            await server.delete_session(self.sid)
        self.assertTrue((await server.patch_session(self.sid, {'archived': False}))['locked'])
        await server.session_rewind(self.sid, {'message_id': self.msg(self.sid)})
        self.assertTrue(store.get_session(self.sid)['locked'])

    def summary_case(self):
        mid = self.msg(self.sid)
        self.msg(self.sid, 'assistant')
        summary = {'through': mid, 'at': 123.45, 'text': '先前的摘要', 'wrap': ['開頭', '原話', '結尾'],
                   'quotes': '使用者原話', 'inflight_text': '正在做的事', 'kept': [mid + 1]}
        store.update_session(self.sid, engine_state={'summary': summary, 'compress_count': 4,
                              'tools_add': ['new'], 'usage': {'context_used': 2000}})
        store.set_prompt_snapshot(self.sid, 'fp', 4, '固定提示')
        return {'version': [123.45, mid, None], 'when': 'compress', 'text': '我要保留的內容'}

    async def test_手改稿排入取消與同時編輯(self):
        body = self.summary_case()
        sig = loop.req_sig(self.sid)
        await server.edit_summary(self.sid, body)
        es = store.get_session(self.sid)['engine_state']
        self.assertEqual(es['summary']['pending_text'], body['text'])
        self.assertEqual(es['summary']['text'], '先前的摘要')
        self.assertEqual(loop.req_sig(self.sid), sig)
        self.assertEqual(es['usage'], {'context_used': 2000})
        with self.assertRaises(server.HTTPException) as err:
            await server.edit_summary(self.sid, dict(body, when='now', text='另一個視窗'))
        self.assertEqual(err.exception.status_code, 409)
        fork = store.fork_session(self.sid, 0, '分支')
        self.assertNotIn('pending_text', fork['engine_state']['summary'])
        body['version'][2] = es['summary']['revision']
        await server.edit_summary(self.sid, dict(body, when='cancel'))
        self.assertNotIn('pending_text', store.get_session(self.sid)['engine_state']['summary'])
        self.assertEqual(loop.req_sig(self.sid), sig)

    async def test_立刻套用只改摘要正文(self):
        body = self.summary_case()
        es = store.get_session(self.sid)['engine_state']
        es['summary'].update(fallback=True, redo={'base':{}}, pending_text='等下次')
        store.update_session(self.sid, engine_state=es)
        sig, messages = loop.req_sig(self.sid), store.get_messages(self.sid)
        snap = store.get_prompt_snapshot(self.sid)
        with patch.dict(loop.LAST_REQ, {self.sid:{'old': True}}):
            await server.edit_summary(self.sid, dict(body, when='now'))
            self.assertNotIn(self.sid, loop.LAST_REQ)
        changed = store.get_session(self.sid)['engine_state']
        self.assertNotEqual(loop.req_sig(self.sid), sig)
        self.assertEqual(changed['summary']['text'], body['text'])
        self.assertTrue(changed['usage']['estimated'])
        self.assertEqual(changed['think_cut'], messages[-1]['id'])
        for k in ('through', 'quotes', 'wrap', 'inflight_text', 'kept'):
            self.assertEqual(changed['summary'][k], es['summary'][k])
        for k in ('pending_text','redo','fallback'):
            self.assertNotIn(k, changed['summary'])
        self.assertEqual((changed['compress_count'], changed['tools_add']), (4, ['new']))
        self.assertEqual(store.get_messages(self.sid), messages)
        self.assertEqual(store.get_prompt_snapshot(self.sid), snap)

    async def test_壓縮途中或舊版編輯器不覆寫(self):
        body = self.summary_case()
        with patch.dict(server.COMPACTING, {self.sid: 1}):
            with self.assertRaises(server.HTTPException) as err:
                await server.edit_summary(self.sid, body)
            self.assertEqual(err.exception.status_code, 409)
        for change in [{'text':'  '}, {'text':None}, {'when':'unknown'}, {'version':[123,0,None]}]:
            with self.assertRaises(server.HTTPException):
                await server.edit_summary(self.sid, {**body, **change})
        self.assertNotIn('pending_text', store.get_session(self.sid)['engine_state']['summary'])

    async def test_回到選取那句送出前(self):
        first = self.msg(self.sid)
        kept = self.msg(self.sid, 'assistant')
        unrelated = self.msg(self.other)
        mid = self.msg(self.sid)
        self.msg(self.sid, 'assistant')
        store.update_session(self.sid, engine_state={'summary': {'through': mid, 'text': '這句也要移除'},
            'prune': {'through': mid}, 'usage': {'through': mid}, 'ctx_window': 200000, 'interrupted': {'kind':'stop'}})
        loop.LAST_REQ[self.sid] = {'through': mid}
        for invalid in (unrelated, kept, 0):
            with self.assertRaises(server.HTTPException):
                await server.session_rewind(self.sid, {'message_id': invalid})
        self.assertEqual(len(store.get_messages(self.sid)), 4)
        r = await server.session_rewind(self.sid, {'message_id': mid})
        self.assertEqual((r['removed'], r['kept_through']), (2, kept))
        self.assertNotIn(self.sid, loop.LAST_REQ)
        es = store.get_session(self.sid)['engine_state']
        self.assertFalse(set(es) & {'summary', 'prune', 'interrupted'})
        self.assertEqual(es['ctx_window'], 200000)
        self.assertEqual(es['usage']['through'], kept)
        self.assertEqual([m['id'] for m in store.get_messages(self.sid)], [first, kept])
        self.assertIsNotNone(store.get_message(unrelated))
        self.events.assert_any_await({'type':'truncated','session_id':self.sid,'from_id':mid})
        r = await server.session_rewind(self.sid, {'message_id': first})
        self.assertEqual(r['kept_through'], 0)
        self.assertEqual(store.get_messages(self.sid), [])

    async def test_最後一句也能撤回且保留之前的摘要(self):
        first = self.msg(self.sid)
        mid = self.msg(self.sid)
        store.update_session(self.sid, engine_state={'summary': {'through':first, 'text':'保留', 'kept':[mid]}})
        with patch.dict(server.COMPACTING, {self.sid: 1}):
            with self.assertRaises(server.HTTPException):
                await server.session_rewind(self.sid, {'message_id': mid})
        self.assertEqual((await server.session_rewind(self.sid, {'message_id':mid}))['removed'], 1)
        self.assertEqual(store.get_session(self.sid)['engine_state']['summary'], {'through':first,'text':'保留','kept':[]})
