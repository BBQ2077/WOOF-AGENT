"""壓縮插件：行號編輯指令、附的原話、按 token 切保留區、整段壓縮流程（假模型，不連外）。
寫摘要只有一種做法：接在下一步本來就要送的內容後面（前面吃快取）；第一次寫整份，之後只寫要改的行。"""
import asyncio
import importlib.util
import os
import sys
import tempfile
import time
import types
import unittest
import unittest.mock
from pathlib import Path

TMP = os.environ.get("WOOF_DATA") or tempfile.mkdtemp(prefix="woof_test_")
os.environ["WOOF_DATA"] = TMP
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from woof import store, tokens  # noqa: E402
from woof.agent import loop  # noqa: E402

spec = importlib.util.spec_from_file_location("ctx_plugin_t", ROOT / "plugins" / "context" / "__init__.py")
C = importlib.util.module_from_spec(spec)
spec.loader.exec_module(C)

PREV = "\n".join([
    "## 使用者的要求",
    "- 做 A",
    "## 回顧",
    "1. 改了 a.py",
    "2. 跑測試全過",
    "## 各件事",
    "- 在改 b.py",
])
GOOD = "## 回顧\n" + "1. 讀完 f0 到 f3，內容是資料。\n" * 20
FAKE = "<tool_call>\n[呼叫 terminal] cd C:/x && ls\n</tool_call>"


def edit(prev, out):
    text, flags, _ = C._apply_edits(prev, out)
    assert not flags, flags
    return text


class Edits(unittest.TestCase):
    def test_replace_delete_insert(self):
        out = "@@ 插 5\n3. 改好 b.py\n@@ 改 7\n- 在寫 README\n@@ 刪 2\n@@ 完"
        self.assertEqual(edit(PREV, out), "\n".join([
            "## 使用者的要求", "## 回顧", "1. 改了 a.py", "2. 跑測試全過", "3. 改好 b.py",
            "## 各件事", "- 在寫 README"]))

    def test_unchanged_prefix_and_chatter_ignored(self):
        self.assertEqual(edit(PREV, "@@ 不變"), PREV)
        out = edit(PREV, "好的，以下是修改：\n```\n@@ 插 0\n1| # 交接\n```\n以上。")
        self.assertTrue(out.startswith("# 交接\n## 使用者的要求"))   # 前面的說明、``` 、行號前綴都略過
        self.assertNotIn("以上", out)
        self.assertNotIn("好的", out)
        out = edit(PREV, "@@ 插 5\n3. 改好 b.py\n@@ 完\n以上是這次的修改。")
        self.assertNotIn("以上", out)                                   # @@ 完 後面的都不算

    def test_trailing_chatter_without_end_kept_and_flagged(self):
        text, flags, _ = C._apply_edits(PREV, "@@ 插 5\n3. 改好 b.py\n以上是這次的修改。")
        self.assertIn("3. 改好 b.py", text)                             # 內容一定收進去
        self.assertEqual(len(flags), 1)                                 # 結尾那句交給模型補正
        self.assertIn("@@ 完", flags[0]["why"])
        self.assertEqual(flags[0]["lines"], [(6, 7)])
        self.assertEqual(C._apply_edits(PREV, "@@ 插 5\n3. 改好 b.py\n- 在寫 c.py")[1], [])   # 條列結尾不算說明

    def test_insert_after_replaced_range(self):
        out = edit(PREV, "@@ 改 6-7\n## 各件事\n- 沒有\n@@ 插 7\n## 當時還沒做完的\n- 發版\n@@ 完")
        self.assertTrue(out.endswith("## 各件事\n- 沒有\n## 當時還沒做完的\n- 發版"))

    def test_new_section_appended_past_end(self):
        out = edit(PREV, "@@ 插 99\n## 重要的檔案、指令與數據\n- plugins/context/__init__.py\n- 測試 317 個\n@@ 完")
        self.assertTrue(out.startswith(PREV))                          # 原本的全部留著
        self.assertTrue(out.endswith("## 重要的檔案、指令與數據\n- plugins/context/__init__.py\n- 測試 317 個"))

    def test_bad_ops_applied_without_losing_content(self):
        cases = [
            ("@@ 改 9\n- 新的\n@@ 完", "超過最後一行", PREV + "\n- 新的"),
            ("@@ 插\n- 新的\n@@ 完", "沒寫行號", PREV + "\n- 新的"),
            ("@@ 刪 2\n- 新的\n@@ 完", "當成改", PREV.replace("- 做 A", "- 新的")),
            ("@@ 改 2\n@@ 完", "先留著", PREV),
            ("@@ 改 2-3\n- 甲\n@@ 改 3\n- 乙\n@@ 完", "重疊",
             PREV.replace("- 做 A\n## 回顧", "- 甲\n- 乙")),
            ("@@ 改 7-12\n- 在寫 c.py\n@@ 完", "超出", PREV.replace("- 在改 b.py", "- 在寫 c.py")),
        ]
        for out, hint, want in cases:
            text, flags, why = C._apply_edits(PREV, out)
            self.assertEqual(text, want, out)                            # 照不掉內容的方式套上
            self.assertTrue(flags and hint in flags[0]["why"], (out, flags))
        self.assertEqual(C._apply_edits(PREV, "@@ 不變\n@@ 插 7\n- 新的\n@@ 完")[0], PREV + "\n- 新的")
        self.assertEqual(C._apply_edits(PREV, "@@ 插 3\n@@ 完")[0], PREV)       # 沒附內容的插：本來就沒東西
        text, _, why = C._apply_edits(PREV, "這是新的摘要全文")
        self.assertIsNone(text)
        self.assertIn("沒有寫出", why)

    def test_big_delete_held_until_confirmed(self):
        long = "\n".join(f"{i}. 很長的一行內容，記錄做過的事情與結果，" * 3 for i in range(60))
        text, flags, _ = C._apply_edits(long, "@@ 刪 1-50\n@@ 完")
        self.assertEqual(text, long)                                     # 先不刪
        self.assertIn("一次刪掉大半", flags[0]["why"])
        self.assertEqual(flags[0]["lines"], [(1, 50)])
        self.assertEqual(len(C._apply_edits(long, "@@ 刪 1-50\n@@ 完", allow_big=True)[0].split("\n")), 10)

    def test_fix_items_show_new_line_numbers(self):
        text, flags, _ = C._apply_edits(PREV, "@@ 改 9\n- 新的\n@@ 完")
        items = C._fix_items(text, flags)
        self.assertIn("8| - 新的", items)
        self.assertIn("超過最後一行（7）", items)

    def test_full_summary_instead_of_edits_accepted(self):
        full = PREV.replace("- 在改 b.py", "- 在寫 README") + "\n## 當時還沒做完的\n- 發版"
        self.assertEqual(edit(PREV, full), full)                       # 直接寫了整份（段落齊、長度夠）：照用
        self.assertIsNone(C._apply_edits(PREV, "## 回顧\n- 只有新的")[0])   # 只寫新的那一點：不採用（會丟掉舊的）


class Quotes(unittest.TestCase):
    def msgs(self):
        out, i = [], 0
        for text in ["第一個要求" * 30, "好", "第三個要求", "照這樣", "最後的要求" * 10]:
            i += 1
            out.append({"id": i, "role": "assistant", "content": [{"type": "text", "text": f"提議{i}：" + "內容" * 200}]})
            i += 1
            out.append({"id": i, "role": "user", "content": [{"type": "text", "text": text}], "created": 1795666632})
        return out

    def test_latest_few_with_cap(self):
        s = C._users_section(self.msgs(), 99, 3, 2000)
        self.assertEqual(s.count("使用者："), 3)
        self.assertIn("最後的要求", s)
        self.assertNotIn("第一個要求", s)
        self.assertEqual(s.count("助手前一則（開頭）：提議"), 3)   # 每則都附它回應的那則開頭
        self.assertNotIn("提議1", s)
        self.assertIn("內容" * 50, s)
        self.assertNotIn("內容" * 200, s)                       # 只附開頭 250 字
        self.assertNotIn("助手前一則", C._users_section(self.msgs(), 99, 3, 2000, 0))
        self.assertLessEqual(len(C._users_section(self.msgs(), 99, 20, 300)), 900)
        self.assertEqual(C._users_section(self.msgs(), 99, 0, 2000), "")

    def test_long_paste_cut_with_search_hint(self):
        msgs = self.msgs()
        msgs[-1]["content"][0]["text"] = "開頭" + "貼上的文件內容" * 300 + "結尾"
        s = C._users_section(msgs, 99, 1, 5000)
        self.assertIn("開頭", s)
        self.assertIn("結尾", s)
        self.assertIn("全文查對話紀錄 around=10", s)   # 單則超過 750 字只附開頭和結尾
        self.assertLess(len(s.split("使用者：")[1]), 850)
        s2 = C._users_section(msgs, 99, 1, 9000, each=4000)              # 設定 quote_each_chars 調大
        self.assertNotIn("中間省略", s2)


def big(n):
    return "資料內容 " * n


class Calib(unittest.TestCase):
    def test_ratio_from_real_report(self):
        s = store.create_session("m", None, "t")
        last = store.add_message(s["id"], "user", [{"type": "text", "text": "中文內容" * 3000}])
        es = {}
        est = tokens._estimate_all(s["id"], es, last["id"])
        store.update_session(s["id"], engine_state={"usage": {"input_tokens": int(est * 1.5), "through": last["id"]}})
        self.assertAlmostEqual(tokens.calib(s["id"]), 1.5, places=2)
        store.update_session(s["id"], engine_state={"usage": {"input_tokens": est * 9, "through": last["id"]}})
        self.assertEqual(tokens.calib(s["id"]), 2.5)                  # 太離譜的夾在 2.5
        store.update_session(s["id"], engine_state={"tok_k": 1.3, "usage": {"input_tokens": 5, "estimated": True}})
        self.assertEqual(tokens.calib(s["id"]), 1.3)                  # 估計值不拿來校正，沿用上次的


class Flow(unittest.TestCase):
    """預設：上一步剛送過（記憶體裡有那份請求），壓縮接在它後面送"""

    def setUp(self):
        self.hooks = {}
        C._fails.clear()
        C._bg.clear()
        C._redo_t.clear()
        C._redo_snap.clear()
        C._jobs.clear()
        C._stopped.clear()
        short = C.SHORT_SRC_TOK
        C.SHORT_SRC_TOK = 10 ** 9                        # 這裡的假摘要只有幾行，不檢查長度（test_two_bad_answers 另外測）
        self.addCleanup(setattr, C, "SHORT_SRC_TOK", short)
        self.fake = types.SimpleNamespace(settings={"trigger": 50, "tail_tokens": 3000, "quote_count": 2},
                                          on=lambda ev, fn, **k: self.hooks.setdefault(ev, fn))
        C.register(self.fake)
        s = store.create_session("m", None, "t")
        self.sid = s["id"]
        add = lambda role, content: store.add_message(self.sid, role, content)  # noqa: E731
        add("user", [{"type": "text", "text": "最早的要求"}])
        for r in range(4):
            add("assistant", [{"type": "tool_call", "id": f"c{r}", "name": "read_file", "args": {"path": f"f{r}"}}])
            add("tool", [{"type": "tool_result", "id": f"c{r}", "name": "read_file", "output": big(1500)}])
            add("assistant", [{"type": "text", "text": f"第 {r} 步做完"}])
            last = add("user", [{"type": "text", "text": f"第 {r} 個追加要求"}])
        es = {"summary": {"through": 0, "text": PREV}, "tok_k": 1.0,
              "usage": {"context_used": 60000, "input_tokens": 60000, "through": last["id"], "estimated": True}}
        store.update_session(self.sid, engine_state=es)
        self.events = []
        self.calls = []

        async def emit(ev):
            self.events.append(ev)
        self.ctx = types.SimpleNamespace(session_id=self.sid, emit=emit, force_compact=False, manual=True,
                                         model_cfg={"id": "m", "provider": "anthropic", "context_window": 100000},
                                         registry=types.SimpleNamespace(providers={"anthropic": object()}, tools={}))
        # 上一步實際送出的內容（系統提示詞、工具、歷史）
        self.sent = [{"id": m["id"], "role": m["role"], "content": m["content"]} for m in store.get_messages(self.sid)]
        self.snap = {"model": "m", "at": time.time(), "sig": "s", "through": last["id"], "system": "系統",
                     "specs": [{"name": "read_file", "description": "讀檔", "schema": {}}], "effort": "high", "messages": self.sent}
        for p in (unittest.mock.patch.dict(loop.LAST_REQ, {self.sid: self.snap}),
                  unittest.mock.patch.object(loop, "req_sig", lambda sid: "s"),
                  unittest.mock.patch.object(loop, "aux_model", lambda task, fb: None)):
            p.start()
            self.addCleanup(p.stop)

    def fake_complete(self, replies):
        async def complete(model, system, messages, tools=None, effort=None, session_id=None, kind=None, retry=0, sdk_retry=None):
            self.calls.append({"system": system, "messages": messages, "tools": tools, "effort": effort, "kind": kind,
                               "ask": messages[-1]["content"][0]["text"], "retry": retry, "sdk_retry": sdk_retry})
            n = sum(tokens.estimate_messages([m]) for m in messages)
            loop.AUX_USAGE[session_id] = {"input_tokens": n, "cache_read": n - 100}
            r = replies.pop(0)
            if r is None:
                raise loop.ToolCallInstead("tool")
            if isinstance(r, Exception):
                raise r
            return r
        return complete

    def run_with(self, replies, hook="force_compact"):
        with unittest.mock.patch.object(loop, "complete", self.fake_complete(replies)):
            return asyncio.run(self.hooks[hook](self.ctx))

    def run_then_redo(self, replies, rounds=1):
        """先手動壓縮（寫不出來→程式整理），再等背景的重寫跑完"""
        async def main():
            await self.hooks["force_compact"](self.ctx)
            for _ in range(rounds):
                while C._redo_t.get(self.sid) and not C._redo_t[self.sid].done():
                    await C._redo_t[self.sid]
                    await asyncio.sleep(0)
        with unittest.mock.patch.object(loop, "complete", self.fake_complete(replies)), \
                unittest.mock.patch.multiple(C, REDO_DELAY=0, REDO_GAP=0):
            asyncio.run(main())

    def summ(self):
        return store.get_session(self.sid)["engine_state"].get("summary")

    def notices(self):
        return " / ".join(e.get("text") or "" for e in self.events if e.get("type") == "notice")

    def _check_picture_cap(self, available, expected, cap=None):
        if cap is not None:
            self.fake.settings['keep_images'] = cap
        def pair(tag, n):
            call = store.add_message(self.sid, 'assistant', [dict(type='tool_call', name='demo', id=tag, args={})])
            result = store.add_message(self.sid, 'tool', [dict(type='tool_result', name='demo', id=tag,
                output='畫面', images=[dict(index=i, source=tag) for i in range(n)])])
            return [call['id'], result['id']]
        pair('舊畫面', 12)
        boundary = store.add_message(self.sid, 'user', [dict(type='text', text=big(1200))])
        recent = pair('本段', available)
        with unittest.mock.patch.object(tokens, 'image_tokens', return_value=200), \
             unittest.mock.patch.multiple(loop, _img_side=lambda b:1200, _img_b64_len=lambda b:200):
            self.assertTrue(self.run_with(['@@ 改 7\n- 已讀取畫面']))
            self.assertEqual(self.summ()['through'], boundary['id'])
            self.assertEqual(self.summ()['kept'], recent)
            kept = self.hooks['before_request'](loop.history(self.sid), self.ctx)
            after = loop.trim_images(self.sid, kept)
            actual = [img for m in after for img in loop._pictures(m)]
            self.assertEqual(actual, [dict(index=i, source='本段') for i in range(available-expected, available)])
            self.assertEqual(after, loop.trim_images(self.sid, kept))

    def test_保留段沒有圖就只留文字(self):
        self._check_picture_cap(0, 0)

    def test_保留段三張就留三張(self):
        self._check_picture_cap(3, 3)

    def test_保留段八張全留(self):
        self._check_picture_cap(8, 8)

    def test_保留段十張只留最新八張(self):
        self._check_picture_cap(10, 8)

    def test_自訂上限沿用同一段對話(self):
        self._check_picture_cap(10, 2, cap=2)

    def test_上限為零時只留工具文字(self):
        self._check_picture_cap(3, 0, cap=0)

    def test_圖片超限壓縮仍依一萬Token切分(self):
        self.fake.settings['tail_tokens'] = 10000
        self.enterContext(unittest.mock.patch.object(tokens, 'image_tokens', return_value=1500))
        for i in range(11):
            store.add_message(self.sid,'assistant',[dict(type='tool_call',name='demo',id=str(i),args={})])
            store.add_message(self.sid,'tool',[dict(type='tool_result',name='demo',id=str(i),output='畫面',images=[dict(index=i)])])
        def count(rows):
            return [i['index'] for m in rows for i in loop._pictures(m)]
        with unittest.mock.patch.multiple(loop, IMG_MAX=10, _img_side=lambda b:1200, _img_b64_len=lambda b:200):
            original = loop.trim_images(self.sid,loop.history(self.sid))
            self.assertTrue(loop.image_overflow(original))
            self.assertNotIn('img_before',store.get_session(self.sid)['engine_state'])
            self.ctx.manual = False
            self.ctx.force_compact = True
            self.ctx.mid_turn = True
            self.ctx.compact_reason = '工具圖片超過張數或容量上限'
            self.assertTrue(self.run_with(['@@ 改 7\n- 已完成繪圖'],'mid_turn'))
            self.assertEqual(len(self.calls),1)
            self.assertEqual(count(self.calls[0]['messages']),list(range(5)))   # 後面幾張還沒送過、會原樣保留，不附
            kept = self.hooks['before_request'](loop.history(self.sid),self.ctx)
            after = loop.trim_images(self.sid,kept)
            self.assertEqual(count(after),list(range(5,11)))
            self.assertEqual(after,loop.trim_images(self.sid,kept))
            self.assertEqual(count(original),list(range(11)))
            self.assertEqual(store.get_session(self.sid)['engine_state']['compress_count'],1)

    def test_服務商回413先用文字摘要再保留最新圖(self):
        for i in range(3):
            store.add_message(self.sid,'assistant',[dict(type='tool_call',name='demo',id=str(i),args={})])
            store.add_message(self.sid,'tool',[dict(type='tool_result',name='demo',id=str(i),output='畫面',images=[dict(index=i)])])
        self.ctx.manual = False
        self.ctx.force_compact = True
        self.ctx.mid_turn = True
        self.ctx.compact_reason = '請求太大（413）'
        with unittest.mock.patch.multiple(loop, _img_side=lambda b:1200, _img_b64_len=lambda b:200):
            self.assertTrue(self.run_with(['@@ 改 7\n- 畫面完成'],'mid_turn'))
            self.assertFalse(loop._has_tool_images(self.calls[0]['messages']))
            kept = self.hooks['before_request'](loop.history(self.sid),self.ctx)
            self.assertEqual([i['index'] for m in loop.trim_images(self.sid,kept) for i in loop._pictures(m)],[2])

    def test_圖片容量和同一批工具圖(self):
        images = [dict(index=i) for i in range(22)]
        row = store.add_message(self.sid,'tool',[dict(type='tool_result',output='圖',images=images)])
        es = {}
        with unittest.mock.patch.multiple(loop, _img_side=lambda b:2100, _img_b64_len=lambda b:100):
            self.assertEqual(loop.image_fit(images),20)
            self.assertEqual(loop.summary_images([row],True)[0]['content'][0].get('images'),None)
            with unittest.mock.patch.object(loop,'IMG_BUDGET',500):
                self.assertEqual(loop.image_fit(images),5)
                self.assertTrue(loop.image_overflow([row]))
                self.assertEqual(loop.retire_images_on_compact(loop.visible_images([row],es),es,16),17)
                self.assertEqual(loop._pictures(loop.visible_images([row],es)[0]),images[-5:])
            self.assertEqual(loop.retire_images_on_compact(loop.visible_images([row],es),es,16),0)
            self.assertEqual(loop.retire_images_on_compact(loop.visible_images([row],es),es,0),5)
            self.assertEqual(loop._pictures(loop.visible_images([row],es)[0]),[])
            self.assertEqual(len(loop._pictures(row)),22)

    def test_appended_to_last_request(self):
        self.run_with(["@@ 插 5\n3. 讀完 f0 到 f2\n@@ 改 7\n- 在讀 f3"])
        self.assertEqual(len(self.calls), 1)
        c = self.calls[0]
        self.assertEqual(c["system"], "系統")                         # 系統提示詞、工具、思考強度跟上一步一字不差
        self.assertEqual(c["tools"], [{"name": "read_file", "description": "讀檔", "schema": {}}])
        self.assertEqual(c["effort"], "high")
        self.assertEqual(c["messages"][:-1], self.sent)                # 歷史原封不動，前面整段吃快取
        self.assertEqual(c["messages"][-1]["meta"], {"internal": "compact_ask"})
        self.assertIn("1| ## 使用者的要求", c["ask"])            # 舊摘要附行號
        self.assertIn("@@ 插 n", c["ask"])
        self.assertIn("7＝接在最後面", c["ask"])
        s = self.summ()
        self.assertIn("3. 讀完 f0 到 f2", s["text"])
        self.assertIn("- 做 A", s["text"])                            # 沒提到的行原樣留著
        self.assertTrue(s["text"].endswith("- 在讀 f3"))
        self.assertEqual(s["quotes"].count("使用者："), 2)
        self.assertEqual(s["cache"][0] - s["cache"][1], 100)
        self.assertIn("快取命中", self.notices())
        kept = [m for m in store.get_messages(self.sid) if m["id"] > s["through"]]
        self.assertTrue(kept)
        self.assertLessEqual(tokens.estimate_messages(kept), 3000)
        sent = self.hooks["before_request"]([{**m, "meta": {}} for m in store.get_messages(self.sid)], self.ctx)
        self.assertIn(s["quotes"], sent[0]["content"][0]["text"])

    def queue_summary(self):
        from woof import server
        original = self.hooks['before_request'](self.sent, self.ctx)
        self.snap['messages'] = original
        draft = PREV.replace('- 做 A', '- 做 B，保留成果\n- 先處理另一件事')
        with unittest.mock.patch.object(server, 'broadcast', unittest.mock.AsyncMock()):
            asyncio.run(server.edit_summary(self.sid, {'when':'compress', 'text':draft,
                        'version':tokens.summary_version(self.summ())}))
        self.assertEqual(self.hooks['before_request'](self.sent, self.ctx), original)
        self.assertEqual(self.summ()['text'], PREV)
        return original, draft

    def test_手改稿只接在壓縮指令_套用它的行號(self):
        original, draft = self.queue_summary()
        self.ctx.tidy = True
        self.run_with(['@@ 改 8\n- 接著處理 f3\n@@ 完'])
        self.assertEqual(len(self.calls), 1)
        c = self.calls[0]
        self.assertEqual(c['messages'][:-1], original)
        self.assertEqual(c['system'], self.snap['system'])
        self.assertEqual(c['tools'], self.snap['specs'])
        self.assertEqual(c['ask'].count(C._numbered(draft)), 1)
        self.assertTrue(c['ask'].startswith('【使用者親自改寫'))
        self.assertNotIn('內容和最前面那份一樣', c['ask'])
        self.assertEqual(self.summ()['text'], draft.replace('- 在改 b.py', '- 接著處理 f3'))
        self.assertNotIn('pending_text', self.summ())

    def test_手改稿失敗重寫仍接在最後(self):
        original, draft = self.queue_summary()
        self.run_then_redo(['不合格式', FAKE, '@@ 不變\n@@ 完'])
        self.assertEqual(self.calls[-1]['messages'][:-1], original)
        self.assertIn(C._numbered(draft), self.calls[-1]['ask'])
        self.assertEqual(self.summ()['text'], draft)
        self.assertNotIn('pending_text', self.summ())

    def test_手改稿放不下時不送截短的舊對話(self):
        _, draft = self.queue_summary()
        self.ctx.model_cfg['context_window'] = 2000
        self.assertTrue(self.run_with([]))
        self.assertFalse(self.calls)
        self.assertTrue(self.summ()['text'].startswith(draft))
        self.assertEqual(self.summ()['redo']['n'], C.REDO_MAX)
        self.assertIn('手改稿', self.notices())

    def test_手改稿停止壓縮後仍保留(self):
        _, draft = self.queue_summary()
        async def stop(*a, **kw):
            raise asyncio.CancelledError()
        with unittest.mock.patch.object(loop, 'complete', stop):
            self.assertFalse(asyncio.run(self.hooks['force_compact'](self.ctx)))
        self.assertEqual(self.summ()['text'], PREV)
        self.assertEqual(self.summ()['pending_text'], draft)
        self.assertNotIn(self.sid, loop.COMPACTING)

    def test_不夠壓縮會保留手改稿(self):
        _, draft = self.queue_summary()
        es = store.get_session(self.sid)['engine_state']
        es['summary']['through'] = self.sent[-2]['id']
        store.update_session(self.sid, engine_state=es)
        self.assertFalse(self.run_with([]))
        self.assertEqual(self.summ()['pending_text'], draft)
        self.assertEqual(self.summ()['text'], PREV)
        self.assertFalse(self.calls)

    def test_manual_tidies_with_edits(self):
        self.ctx.tidy = True                                             # 已經有摘要、按「立即壓縮」：一樣只寫編輯指令，順便整份清理
        self.run_with(["@@ 刪 2\n@@ 插 5\n3. 讀完 f0 到 f2\n4. 查到 X 可以用\n@@ 改 7\n- 在讀 f3\n@@ 完"])
        c = self.calls[0]
        self.assertEqual(c["messages"][:-1], self.sent)                  # 接在原本的請求後面，前面吃快取
        self.assertIn("1| ## 使用者的要求", c["ask"])              # 舊摘要附行號，只寫要改的行
        self.assertIn("逐段檢查整份", c["ask"])
        text = self.summ()["text"]
        self.assertNotIn("- 做 A", text)
        self.assertIn("2. 跑測試全過\n3. 讀完 f0 到 f2\n4. 查到 X 可以用", text)   # 新的照樣插進去
        self.assertTrue(text.endswith("- 在讀 f3"))
        self.assertIn("順便整份清理", self.notices())

    def test_auto_compact_no_tidy(self):
        self.run_with(["@@ 改 7\n- 在讀 f3\n@@ 完"])
        self.assertNotIn("逐段檢查整份", self.calls[0]["ask"])

    def test_rules_by_matter_without_quota(self):
        from woof import prompts
        for mode in ("lean", "normal"):
            r = prompts.get_in("compact", mode, recap=1000)
            at = [r.index(f"## {t}") for t in (C.TASK, C.RECAP, C.WANTS, C.WORK, C.SHARED)]
            self.assertEqual(at, sorted(at))
            self.assertIn("少了這行", r)
            self.assertIn("各段不設字數", r)
            self.assertIn("系統提示裡已經有的", r)
            e = prompts.get_in("compact_edit", mode, n=1, cap=1, last=1)
            self.assertIn("沒有新東西的段落不要碰", e)
        with unittest.mock.patch.object(prompts, "overrides", lambda: {"compact": "自訂 {recap}", "compact_edit": "{n} {cap} {last}"}):
            self.assertEqual(prompts.get_in("compact", "lean", recap=1000), "自訂 1000")   # 使用者以前自訂的照樣能用
            self.assertEqual(prompts.get_in("compact_edit", "lean", n=1, cap=2, last=3), "1 2 3")

    def test_due_only_when_over(self):
        recap = "## 回顧\n" + "\n".join(f"- 第 {i} 件" for i in range(10))
        old = "### 舊事（完成）\n" + "- 很久沒動的細節\n" * 40
        text = f"## 現在的任務\n做 A\n{recap}\n## 各件事\n{old}### 新事（進行中）\n- 剛開始"
        self.assertEqual(C._due(text, {}, 5, 10 ** 6), [])                # 都沒到：完全不提長度
        more = text.replace("- 第 9 件", "- 第 9 件\n- 第 10 件")
        due = C._due(more, {"舊事": 2, "新事": 5}, 5, 10 ** 6)
        self.assertEqual(len(due), 2)
        self.assertIn("第 4-9 行", due[0])                                     # 11 條，最近 5 條不動
        self.assertIn("「舊事」已經完成", due[1])
        self.assertIn("超過上限 100 字", C._due(text, {}, 5, 100)[0])
        self.assertEqual(C._due(text, {"舊事": 5}, 5, 10 ** 6), [])        # 剛做完那次先不催
        self.assertIn("「舊事」已經完成", C._due(text, {"舊事": 4}, 5, 10 ** 6)[0])
        for state in ("完成，等使用者看", "進行中", "未完成"):                      # 還會回來談的照舊等 3 次
            t = text.replace("舊事（完成）", f"舊事（{state}）")
            self.assertEqual(C._due(t, {"舊事": 3}, 5, 10 ** 6), [])
            self.assertIn("連續 3 次壓縮沒動", C._due(t, {"舊事": 2}, 5, 10 ** 6)[0])
        after = C._touched(text, text.replace("剛開始", "做到一半").replace("新事（進行中）", "新事（完成）"), {"舊事": 2, "新事": 4}, 6)
        self.assertEqual(after, {"舊事": 2, "新事": 6})
        self.run_with(["@@ 改 7\n- 在讀 f3\n@@ 完"])
        self.assertNotIn("該整理", self.calls[0]["ask"])

    def test_old_format_moved_by_program(self):
        old = ("## 目前目標\n- 做 A\n## 仍然有效的要求\n- 要省\n## 結論\n- X 可用\n## 回顧\n- 早的事\n## 已完成\n1. 改 a.py\n"
               "## 決定與理由（目前有效）\n- 不做 B\n## 我自己加的\n- 留著\n## 已知的坑\n- 換行\n## 壓縮當時進行中\n- 在改 b.py")
        self.assertEqual(C._regroup(old), "\n".join([
            "## 現在的任務", "- 做 A", "做到哪：", "- 在改 b.py", "## 回顧", "- 早的事", "1. 改 a.py", "## 使用者的要求", "- 要省",
            "## 各件事", "### 結論", "- X 可用", "### 決定與理由", "- 不做 B", "### 我自己加的", "- 留著", "## 共用的坑和指令", "- 換行"]))
        self.assertEqual(C._regroup(PREV), PREV)

    def head(self):
        return self.hooks["before_request"](loop.history(self.sid), self.ctx)[0]

    def test_摘要帶行號送出後下次不重附(self):
        self.run_with(["@@ 改 7\n- 在讀 f3\n@@ 完"])
        self.assertIn("1| ## 使用者的要求", self.calls[0]["ask"])              # 以前的摘要沒行號：附一次
        text, head = self.summ()["text"], self.head()
        self.assertNotIn("1| ", text)                                          # 存的、畫面看的不帶行號
        self.assertIn(C._numbered(text), head["content"][0]["text"])
        for r in range(4, 7):
            store.add_message(self.sid, "assistant", [{"type": "text", "text": big(1500)}])
            last = store.add_message(self.sid, "user", [{"type": "text", "text": f"第 {r} 個追加要求"}])
        sent = self.hooks["before_request"](loop.history(self.sid), self.ctx)
        loop.LAST_REQ[self.sid] = dict(self.snap, messages=sent, through=last["id"])
        self.calls.clear()
        now = time.time() + 60
        with unittest.mock.patch.object(C.time, "time", lambda: now):
            self.run_with(["@@ 改 7\n- 在讀 f6\n@@ 完"])
        self.assertEqual(self.calls[0]["messages"][0], head)
        self.assertNotIn("1| ## 使用者的要求", self.calls[0]["ask"])
        self.assertIn("各段在第幾行：使用者的要求 1-2、回顧 3-5、各件事 6-7", self.calls[0]["ask"])
        self.assertTrue(self.summ()["text"].endswith("- 在讀 f6"))

    def test_摘要開頭壓縮後不受設定和提示詞影響(self):
        from woof import prompts
        self.run_with(["@@ 改 7\n- 在讀 f3\n@@ 完"])
        head = self.head()
        self.ctx.registry.tools["session_search"] = object()
        with unittest.mock.patch.object(prompts, "overrides", lambda: {"compact_head": "換掉 {summary}", "compact_end": "換掉"}):
            self.assertEqual(self.head(), head)

    def test_以前的摘要開頭一字不變(self):
        text = self.head()["content"][0]["text"]
        self.assertIn(PREV, text)
        self.assertNotIn("行號", text)
        self.assertTrue(text.startswith("【上下文摘要，只供參考】"))
        self.assertIn("「壓縮當時進行中」「當時還沒做完」", text)
        self.ctx.registry.tools["session_search"] = object()
        self.assertIn("用 session_search，", self.head()["content"][0]["text"])   # 已經送出過的照舊
        self.run_with(["@@ 改 7\n- 在讀 f3\n@@ 完"])
        text = self.head()["content"][0]["text"]
        self.assertNotIn("session_search", text)                                   # 新的不寫死工具名
        self.assertIn("查過去對話紀錄的那個工具", text)

    def test_放不下先拿掉會原樣保留的(self):
        full = tokens.estimate_messages(self.sent)
        for window in range(full + 16000, full, -100):                         # 找到剛好放不下的窗口
            self.setUp()
            self.fake.settings["tail_tokens"] = 5000
            self.ctx.model_cfg = dict(self.ctx.model_cfg, context_window=window)
            self.ctx.force_compact = True
            self.run_with(["@@ 改 7\n- 在讀 f3\n@@ 完"])
            got = self.calls[0]["messages"][:-1]
            if len(got) < len(self.sent):
                break
        self.assertGreater(len(self.summ()["kept"]), 2)
        self.assertEqual(got, self.sent[:len(got)])                            # 前面一字不動，快取照用
        self.assertTrue(all(m["id"] in [x["id"] for x in got] for m in self.sent if m["id"] <= self.summ()["through"]))
        self.assertNotIn("這次沒送", self.notices())

    def test_還沒送過的大段結果不附(self):
        a = store.add_message(self.sid, "assistant", [{"type": "tool_call", "id": "n", "name": "read_file", "args": {}}])
        store.add_message(self.sid, "tool", [{"type": "tool_result", "id": "n", "name": "read_file", "output": big(8000)}])
        self.run_with(["@@ 改 7\n- 在讀 f3\n@@ 完"])
        self.assertEqual(self.calls[0]["messages"][:-1], self.sent)
        self.assertIn("會原樣保留，這裡沒有附上", self.calls[0]["ask"])
        self.assertIn(a["id"], self.summ()["kept"])

    def test_分支沿用摘要開頭(self):
        self.ctx.registry.tools["session_search"] = object()
        self.run_with(["@@ 改 7\n- 在讀 f3\n@@ 完"])
        new = store.fork_session(self.sid, 0, "分支")
        text = "".join(new["engine_state"]["summary"]["wrap"])
        self.assertIn(new["id"], text)
        self.assertNotIn(self.sid, text)

    def test_背景壓縮和主對話的快取紀錄分開(self):
        from woof import cachediag as D
        D.forget(self.sid)
        a, b = D.SESSION.set(self.sid), D.KIND.set("turn")
        try:
            msg = lambda t: {"role": "user", "content": [{"type": "text", "text": t, "cache_control": {"type": "ephemeral"}}]}  # noqa: E731
            D.record("m", "s", [], [msg("一")], {})
            D.KIND.set("compact")
            D.record("m", "s", [], [msg("一"), msg("壓縮")], {})
            self.assertEqual({k[1] for k in D._PENDING if k[0] == self.sid}, {"turn", "compact"})
            D.finish(self.sid, 10, 5)
            self.assertEqual([k[1] for k in D._PENDING if k[0] == self.sid], ["turn"])
        finally:
            D.KIND.reset(b)
            D.SESSION.reset(a)
            D.forget(self.sid)

    def test_new_messages_after_last_request_appended(self):
        self.snap["messages"] = self.sent[:-2]
        self.snap["through"] = self.sent[-3]["id"]
        self.run_with(["@@ 改 7\n- 在讀 f3"])
        got = self.calls[0]["messages"][:-1]
        self.assertEqual(got[:-2], self.sent[:-2])                     # 上一步送過的原封不動
        hist = {m["id"]: m for m in loop.history(self.sid)}
        self.assertEqual(got[-2:], [hist[m["id"]] for m in self.sent[-2:]])   # 之後新增的照主對話的送法接在後面

    def test_壓縮後的原話在插話換回合和重載後都相同(self):
        def add(role, text, meta=None):
            return store.add_message(self.sid, role, [{"type": "text", "text": text}], meta or {})

        add("user", "保留這句追加要求", {"steer": True})
        add("assistant", big(4000))
        add("assistant", "進度")
        self.ctx.mid_turn = True
        self.run_with(["@@ 改 7\n- 在讀 f3"])
        saved = self.summ()["inflight_text"]
        self.assertIn("第 3 個追加要求", saved)
        self.assertIn("保留這句追加要求", saved)
        first = self.hooks["before_request"](loop.history(self.sid), self.ctx)
        self.assertIn(saved, first[0]["content"][0]["text"])
        for text, meta in [("先等一下", {"steer": True}), ("換下一個任務", {})]:
            add("user", text, meta)
            hooks = {}
            C.register(types.SimpleNamespace(settings={}, on=lambda ev, fn, **kw: hooks.setdefault(ev, fn)))
            now = hooks["before_request"](loop.history(self.sid), self.ctx)
            self.assertEqual(first, now[:len(first)])
            self.assertNotIn(text, now[0]["content"][0]["text"])
            self.assertIn(text, str(now[-1]["content"]))
            first = now

    def test_既有摘要按上次實際送出的位置保留原話(self):
        earlier, later = self.sent[-2]["id"], self.sent[-1]["id"]
        for anchor, present in [(earlier, True), (later, False)]:
            es = {"summary": {"text": PREV, "through": earlier, "inflight": self.sent[0]["id"], "quotes": ""},
                  "usage": {"through": anchor}}
            store.update_session(self.sid, engine_state=es)
            head = self.hooks["before_request"](loop.history(self.sid), self.ctx)[0]
            self.assertEqual("最早的要求" in head["content"][0]["text"], present)
            es = store.get_session(self.sid)["engine_state"]
            self.assertEqual(bool(es["summary"]["inflight_text"]), present)
            es["usage"]["through"] = later
            store.update_session(self.sid, engine_state=es)
            self.assertEqual(head, self.hooks["before_request"](loop.history(self.sid), self.ctx)[0])

    def test_first_summary_full_text(self):
        es = dict(store.get_session(self.sid)["engine_state"])
        es.pop("summary")
        store.update_session(self.sid, engine_state=es)
        self.run_with([GOOD])
        self.assertNotIn("先前摘要", self.calls[0]["ask"])
        self.assertIn("這是保險，不是目標", self.calls[0]["ask"])
        self.assertIn("上限 12000 字", self.calls[0]["ask"])               # 只看摘要上限（8000 token），不看原文比例
        self.assertEqual(self.summ()["text"], GOOD.strip())

    def test_summary_cap_lowered_only_past_half(self):
        self.fake.settings["summary_tokens"] = 30000
        self.ctx.model_cfg = dict(self.ctx.model_cfg, context_window=40000)
        self.ctx.force_compact = True
        self.run_with(["@@ 改 7\n- 在讀 f3\n@@ 完"])
        self.assertIn("超過上下文 40,000 的一半", self.notices())          # 摘要加原樣保留超過一半才壓低，會通知
        self.assertNotIn("上限 45000 字", self.calls[0]["ask"])

    def test_unreadable_edit_retried_as_edit_with_cache(self):
        self.run_with(["我把摘要整理如下：……", "@@ 改 7\n- 在讀 f3\n@@ 完"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[1]["messages"][:-1], self.sent)    # 同一份請求，前面照樣吃快取
        self.assertIn("@@ 編輯指令（行號照", self.calls[1]["ask"])     # 還是只寫要改的行，不是整份重寫
        self.assertIn("2. 跑測試全過", self.summ()["text"])
        self.assertTrue(self.summ()["text"].endswith("- 在讀 f3"))
        self.assertIn("沒有寫出 @@ 編輯指令", self.notices())

    def test_guessed_spots_fixed_by_follow_up(self):
        first = "@@ 改 30\n- 在讀 f3\n@@ 插 5\n3. 讀完 f0 到 f2\n@@ 完"
        self.run_with([first, "@@ 刪 8\n@@ 完"])
        self.assertEqual(len(self.calls), 2)                            # 第一次的都套上，第二次只補正那一處
        c = self.calls[1]
        self.assertEqual(c["messages"][:len(self.sent)], self.sent)     # 接著同一份請求，前面吃快取
        self.assertEqual(c["messages"][-2]["role"], "assistant")
        self.assertEqual(c["messages"][-2]["content"][0]["text"], first)
        self.assertIn("@@ 改 30 超過最後一行（7），內容接在最後面", c["ask"])
        self.assertIn("9| - 在讀 f3", c["ask"])                         # 附上新行號
        self.assertNotIn("先前摘要】", c["ask"])                         # 不是整份重來
        text = self.summ()["text"]
        self.assertIn("3. 讀完 f0 到 f2", text)
        self.assertTrue(text.endswith("## 各件事\n- 在讀 f3"))
        self.assertNotIn("- 在改 b.py", text)

    def test_bad_follow_up_keeps_first_result(self):
        self.run_with(["@@ 改 30\n- 在讀 f3\n@@ 插 5\n3. 讀完\n@@ 完", "好的我看看"])
        text = self.summ()["text"]                                       # 照樣存，內容都在
        self.assertIn("3. 讀完", text)
        self.assertTrue(text.endswith("- 在讀 f3"))
        self.assertIn("用補正前的摘要", self.notices())

    def test_fake_call_rewritten_once_with_cache(self):
        self.run_with([FAKE, "@@ 改 7\n- 在讀 f3"])
        self.assertEqual([c["system"] for c in self.calls], ["系統", "系統"])
        self.assertEqual(self.calls[1]["messages"][:-1], self.sent)
        self.assertIn("寫成了工具呼叫", self.notices())

    def test_no_summary_when_must_uses_fallback(self):
        es = dict(store.get_session(self.sid)["engine_state"])
        es.pop("summary")
        store.update_session(self.sid, engine_state=es)
        self.ctx.manual, self.ctx.force_compact = False, True            # 上下文爆了：一定要壓下去
        C.SHORT_SRC_TOK = 200
        self.assertTrue(self.run_with([None, "好的，我來看看。"]))       # 去呼叫工具、太短
        self.assertEqual(len(self.calls), 2)
        s = self.summ()
        self.assertTrue(s["fallback"])
        self.assertIn("使用者說過：", s["text"])                         # 程式整理：使用者的話、工具、檔案
        self.assertIn("- 第 2 個追加要求", s["text"])
        self.assertIn("read_file×", s["text"])
        self.assertIn("f0", s["text"])
        self.assertIn("先用程式整理的摘要頂著", self.notices())
        self.assertEqual(s["redo"], {"base": {}, "n": 0})                # 第一次就寫不出來：重寫時從頭寫

    def test_fallback_keeps_previous_summary(self):
        self.ctx.manual = True
        self.run_with(["我把摘要整理如下", FAKE])
        s = self.summ()
        self.assertTrue(s["text"].startswith(PREV))                      # 先前摘要原樣保留
        self.assertIn("程式整理", s["text"])

    def test_fallback_redone_by_model_with_cache(self):
        self.run_then_redo(["我把摘要整理如下", FAKE, "@@ 插 5\n3. 讀完 f0 到 f3\n@@ 完"])
        self.assertEqual(len(self.calls), 3)
        c = self.calls[2]                                                # 背景重寫：同一份請求，前面吃快取
        self.assertEqual(c["system"], "系統")
        self.assertEqual(c["messages"][:-1], self.sent)
        self.assertIn("1| ## 使用者的要求", c["ask"])              # 照程式整理之前的那份摘要編輯
        self.assertNotIn("程式整理", c["ask"])
        s = self.summ()
        self.assertNotIn("fallback", s)
        self.assertNotIn("程式整理", s["text"])
        self.assertIn("3. 讀完 f0 到 f3", s["text"])
        self.assertIn("取代先前程式整理的摘要", self.notices())
        self.assertNotIn(self.sid, C._redo_snap)

    def test_redo_fails_twice_then_stops(self):
        self.run_then_redo(["我把摘要整理如下", FAKE, FAKE, FAKE, FAKE, FAKE], rounds=2)
        self.assertEqual(len(self.calls), 6)                             # 第一次 2 個、重寫 2 輪各 2 個，就停
        s = self.summ()
        self.assertTrue(s["fallback"])                                   # 程式整理的那份照用
        self.assertEqual(s["redo"]["n"], C.REDO_MAX)
        self.assertIn("秒後再試一次", self.notices())
        self.assertIn("自動重寫先停", self.notices())
        self.calls.clear()
        now = time.time() + 30
        with unittest.mock.patch.object(C.time, "time", lambda: now):
            self.run_with(["@@ 插 5\n3. 讀完\n@@ 完"])                 # 之後手動壓縮：再請模型重寫
        self.assertIn("1| ## 使用者的要求", self.calls[0]["ask"])
        self.assertNotIn("fallback", self.summ())

    def test_redo_after_restart_rebuilds_from_base(self):
        self.run_with(["我把摘要整理如下", FAKE])
        C._redo_snap.clear()                                             # WOOF 重開過
        seen = []

        async def rebuild(sid, model, turn=None):
            seen.append((C._override.get(sid) or {}).get("text"))
            return {"system": "重組的系統", "messages": self.sent, "specs": [], "effort": None}

        async def main():
            self.ctx.manual = False
            await self.hooks["after_turn"](self.ctx)                     # 這一步結束：排一次重寫
            await C._redo_t[self.sid]
        with unittest.mock.patch.object(loop, "complete", self.fake_complete(["@@ 插 5\n3. 讀完\n@@ 完"])), \
                unittest.mock.patch.object(loop, "rebuild_request", rebuild):
            asyncio.run(main())
        self.assertEqual(seen, [PREV])                                   # 重組時用程式整理之前的那份摘要
        self.assertEqual(self.calls[-1]["system"], "重組的系統")
        self.assertNotIn("fallback", self.summ())

    def test_transient_error_resent(self):
        err = RuntimeError("503 service unavailable")
        with unittest.mock.patch.object(loop, "retry_wait", lambda e, n: 0):
            self.run_with([err, "@@ 插 5\n3. 讀完\n@@ 完"])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[1]["messages"], self.calls[0]["messages"])   # 同一份重送
        self.assertIn("暫時失敗", self.notices())
        self.assertIn("3. 讀完", self.summ()["text"])

    def test_big_delete_confirmed_in_follow_up(self):
        long = "\n".join(f"{i}. 很長的一行內容，記錄做過的事情與結果，" * 3 for i in range(60))
        es = dict(store.get_session(self.sid)["engine_state"])
        es["summary"] = {"through": 0, "text": long}
        store.update_session(self.sid, engine_state=es)
        self.run_with(["@@ 刪 1-55\n@@ 完", "@@ 刪 1-55\n@@ 完"])
        self.assertIn("一次刪掉大半", self.calls[1]["ask"])
        self.assertEqual(len(self.summ()["text"].split("\n")), 5)       # 模型確認了才刪

    def test_rebuilt_when_not_in_memory(self):
        loop.LAST_REQ.pop(self.sid)
        seen = []

        async def rebuild(sid, model, turn=None):
            seen.append(sid)
            return {"system": "重組的系統", "messages": self.sent, "specs": [], "effort": None}
        with unittest.mock.patch.object(loop, "rebuild_request", rebuild):
            self.run_with(["@@ 改 7\n- 在讀 f3"])
        self.assertEqual(seen, [self.sid])
        self.assertEqual(self.calls[0]["system"], "重組的系統")         # 同一種做法：照現在的狀態重組
        self.assertEqual(self.calls[0]["messages"][:-1], self.sent)
        self.assertIn("照現在的狀態重組", self.notices())

    def test_overflow_drops_oldest_last(self):
        self.ctx.model_cfg = dict(self.ctx.model_cfg, context_window=13000)
        self.ctx.force_compact = True
        self.run_with(["@@ 改 7\n- 在讀 f3"])
        msgs = self.calls[0]["messages"][:-1]
        self.assertLess(len(msgs), len(self.sent))
        self.assertEqual(msgs[0]["role"], "user")                     # 不從呼叫和結果中間切
        s = self.summ()
        older = [m for m in self.sent if m["id"] <= s["through"]]
        self.assertEqual(msgs[-1], older[-1])                         # 會原樣保留的先拿掉，要摘要的最近幾則都在
        self.assertIn("這次沒送", self.notices())

    def test_other_model_noted(self):
        other = {"id": "small", "label": "小模型", "provider": "anthropic", "context_window": 100000}
        with unittest.mock.patch.object(loop, "aux_model", lambda task, fb: other):
            self.run_with(["@@ 改 7\n- 在讀 f3"])
        self.assertIn("吃不到主對話的快取", self.notices())

    def test_auto_failure_retries_after_step_then_fallback(self):
        self.ctx.manual, self.ctx.is_bg = False, True
        with self.assertRaises(RuntimeError):
            self.run_with([FAKE, FAKE], hook="prepare_turn")             # 背景、還沒到等待線：這次先不存
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(C._fails[self.sid], 1)
        self.assertEqual(self.summ()["text"], PREV)
        self.assertIn("這一步結束後再試一次", self.notices())
        self.ctx.is_bg, self.ctx.mid_turn = False, True
        self.assertIsNone(self.run_with([], hook="prepare_turn"))      # 回合中每一步不重試
        self.assertIsNone(C._bg.get(self.sid))

        async def after():
            async def complete(*a, **k):
                return FAKE
            with unittest.mock.patch.object(loop, "complete", complete):
                await self.hooks["after_turn"](self.ctx)                 # 這一步結束：再試一次
                await C._bg[self.sid]
        asyncio.run(after())
        s = self.summ()
        self.assertTrue(s["fallback"])                                   # 還是寫不出來：程式整理的摘要，上下文照樣降
        self.assertTrue(s["text"].startswith(PREV))
        self.assertNotIn(self.sid, C._fails)

    def test_stored_fake_summary_ignored(self):
        es = dict(store.get_session(self.sid)["engine_state"])
        es["summary"] = {"through": 5, "text": FAKE}
        store.update_session(self.sid, engine_state=es)
        self.assertEqual(tokens.summary_of(es), {})
        self.assertTrue(tokens.fake_call("  [呼叫 read_file] a.py"))
        self.assertFalse(tokens.fake_call("## 回顧\n1. [呼叫 x] 之後改好"))
        sent = self.hooks["before_request"]([{**m, "meta": {}} for m in store.get_messages(self.sid)], self.ctx)
        self.assertIsNone(sent)                           # 整段原文照送
        self.run_with([GOOD])
        self.assertNotIn("先前摘要", self.calls[0]["ask"])  # 從頭寫，不拿壞的當舊摘要
        self.assertEqual(self.summ()["text"], GOOD.strip())

    def test_no_second_path_left(self):
        for name in ("_call", "_summarize", "_summarize_cached", "_render", "_text_of", "_BEGIN", "_END",
                     "_ASK_AGAIN", "_segments", "_parallel", "_method"):
            self.assertFalse(hasattr(C, name), name)
        src = (ROOT / "plugins" / "context" / "__init__.py").read_text(encoding="utf-8")
        self.assertNotIn("多工", src)


class Background(unittest.TestCase):
    """超過門檻：交給背景寫摘要，對話不等；到等待線才等；快取過期先不壓"""
    run_with, summ, notices = Flow.run_with, Flow.summ, Flow.notices

    def setUp(self):
        Flow.setUp(self)
        self.ctx.force_compact, self.ctx.manual, self.ctx.mid_turn = False, False, True

    def set_used(self, n):
        es = dict(store.get_session(self.sid)["engine_state"])
        es["usage"] = dict(es["usage"], context_used=n, input_tokens=n)
        store.update_session(self.sid, engine_state=es)

    def run_bg(self, used, wait_at=None):
        if wait_at is not None:
            self.fake.settings["wait_at"] = wait_at
        self.set_used(used)
        gate, out = asyncio.Event(), {}

        async def complete(model, system, messages, *a, **k):
            await gate.wait()
            return "@@ 插 5\n3. 背景寫的摘要"

        async def main():
            with unittest.mock.patch.object(loop, "complete", complete):
                step = asyncio.create_task(self.hooks["mid_turn"](self.ctx))
                await asyncio.sleep(0.05)
                out["returned_before_summary"] = step.done()
                out["bg_running"] = bool(C._bg.get(self.sid)) and not C._bg[self.sid].done()
                gate.set()
                out["result"] = await step
                if C._bg.get(self.sid):
                    await C._bg[self.sid]
        asyncio.run(main())
        return out

    def astra(self):
        self.fake.settings["trigger"] = 70
        self.ctx.model_cfg.update(model="gpt-6.3-astra", provider="openai_compat", context_window=272000)
        self.ctx.registry.providers["openai_compat"] = object()
        es = dict(store.get_session(self.sid)["engine_state"])
        es["usage"].update(estimated=False, cache_read=189000)
        store.update_session(self.sid, engine_state=es)

    def test_Astra_十九萬輸入延續同一份歷史(self):
        self.astra()
        before = store.get_session(self.sid)["engine_state"]["summary"]
        self.assertFalse(self.run_bg(191008)["bg_running"])
        es = store.get_session(self.sid)["engine_state"]
        self.assertNotIn("prune", es)
        self.assertEqual(es["summary"], before)
        async def finish():
            await self.hooks["after_turn"](self.ctx)
            self.assertFalse(C._bg.get(self.sid))
        asyncio.run(finish())

    def test_Astra_到門檻直接摘要(self):
        self.astra()
        self.assertTrue(self.run_bg(232000)["bg_running"])
        es = store.get_session(self.sid)["engine_state"]
        self.assertNotIn("prune", es)
        self.assertEqual(es["compress_count"], 1)

    def test_Astra_自訂門檻優先(self):
        self.astra()
        self.fake.settings["trigger"] = 60
        self.assertTrue(self.run_bg(191008)["bg_running"])

    def test_over_trigger_runs_in_background(self):
        out = self.run_bg(60000)
        self.assertTrue(out["returned_before_summary"])      # 這一步照常送，不等摘要
        self.assertTrue(out["bg_running"])
        self.assertFalse(out["result"])
        self.assertIn("背景寫的摘要", self.summ()["text"])     # 寫好後存起來，下一次送出就用
        self.assertIn("在背景寫摘要", self.notices())

    def test_cold_cache_sends_first(self):
        self.snap["at"] = time.time() - 3600                 # 上一步一小時前：快取大概過期了
        out = self.run_bg(60000)
        self.assertTrue(out["returned_before_summary"])
        self.assertFalse(out["bg_running"])                  # 先讓這一步送出去（順便把快取建回來）
        self.assertEqual(self.summ()["text"], PREV)
        self.snap["at"] = time.time()                        # 這一步送完了
        self.ctx.mid_turn = False

        async def after():
            async def complete(model, system, messages, *a, **k):
                return "@@ 插 5\n3. 背景寫的摘要"
            with unittest.mock.patch.object(loop, "complete", complete):
                await self.hooks["after_turn"](self.ctx)
                self.assertTrue(C._bg.get(self.sid))        # 這時才在背景壓縮
                await C._bg[self.sid]
        asyncio.run(after())
        self.assertIn("背景寫的摘要", self.summ()["text"])

    def test_wait_is_shown(self):
        """停下來等摘要時畫面寫明在等壓縮，寫完就收掉；背景壓縮、照常送的時候不顯示"""
        got, emit = [], self.ctx.emit

        async def spy(ev):
            if ev.get("type") == "flow_stage":
                got.append(ev["text"])
            await emit(ev)
        self.ctx.emit = spy
        self.run_bg(60000)
        self.assertEqual(got, [])
        self.run_bg(95000)
        self.assertEqual(len(got), 2)
        self.assertIn("等壓縮寫完", got[0])
        self.assertEqual(got[1], "")

    def test_over_wait_line_waits(self):
        out = self.run_bg(95000)
        self.assertFalse(out["returned_before_summary"])     # 快爆了：停下來等
        self.assertTrue(out["result"])
        self.assertIn("背景寫的摘要", self.summ()["text"])

    def test_overflow_while_background_running_uses_it(self):
        self.set_used(60000)
        gate, n = asyncio.Event(), []

        async def complete(model, system, messages, *a, **k):
            n.append(1)
            await gate.wait()
            return "@@ 插 5\n3. 背景寫的摘要"

        async def main():
            with unittest.mock.patch.object(loop, "complete", complete):
                await self.hooks["mid_turn"](self.ctx)           # 開始背景壓縮
                await asyncio.sleep(0.05)
                self.ctx.force_compact = True                     # 這時模型回報上下文爆了
                forced = asyncio.create_task(self.hooks["mid_turn"](self.ctx))
                await asyncio.sleep(0.05)
                self.assertFalse(forced.done())                   # 等背景那份
                gate.set()
                return await forced
        self.assertTrue(asyncio.run(main()))
        self.assertEqual(len(n), 1)                               # 只寫一次摘要
        self.assertEqual(store.get_session(self.sid)["engine_state"]["compress_count"], 1)

    def send_while_compacting(self, used, first, disturb):
        """壓縮寫到一半時做 disturb，再傳一則新訊息；回傳總共請模型寫了幾次摘要"""
        self.set_used(used)
        n = []

        async def main():
            gate = asyncio.Event()

            async def complete(model, system, messages, *a, **k):
                n.append(1)
                await gate.wait()
                return "@@ 插 5\n3. 背景寫的摘要"

            with unittest.mock.patch.object(loop, "complete", complete):
                turn = asyncio.create_task(first())
                await asyncio.sleep(0.05)
                self.assertEqual(len(n), 1)
                await disturb(turn)
                store.add_message(self.sid, "user", [{"type": "text", "text": "壓到一半傳的新訊息"}])
                self.ctx.manual = self.ctx.force_compact = self.ctx.mid_turn = False
                nxt = asyncio.create_task(self.hooks["prepare_turn"](self.ctx))
                await asyncio.sleep(0.05)
                gate.set()
                await asyncio.wait_for(asyncio.gather(turn, nxt, return_exceptions=True), 5)
                if C._bg.get(self.sid):
                    await asyncio.wait_for(C._bg[self.sid], 5)
        asyncio.run(main())
        self.assertIn("背景寫的摘要", self.summ()["text"])
        self.assertEqual(store.get_session(self.sid)["engine_state"]["compress_count"], 1)
        self.assertGreater(store.get_messages(self.sid)[-1]["id"], self.summ()["through"])   # 新訊息原樣接在摘要後面
        return len(n)

    async def nothing(self, turn):
        pass

    async def steer(self, turn):
        loop.push_steer(self.sid, [{"type": "text", "text": "插話"}], {"steer": True, "soft": True, "qid": "q"})
        loop.hurry_steer(self.sid)                               # 再按一次 Enter：立刻插
        await asyncio.sleep(0.05)
        self.assertFalse(turn.done())
        loop.pop_steer(self.sid)

    async def stop_turn(self, turn):
        turn.cancel()                                            # 停止、重新導向、切到方案模式都是取消回合
        await asyncio.wait({turn}, timeout=2)
        self.assertTrue(turn.cancelled())

    def test_send_during_background(self):
        self.assertEqual(self.send_while_compacting(60000, lambda: self.hooks["mid_turn"](self.ctx), self.nothing), 1)

    def test_send_during_manual(self):
        self.assertEqual(self.send_while_compacting(60000, lambda: self.hooks["force_compact"](self.ctx), self.nothing), 1)

    def test_send_during_manual_near_full(self):
        self.assertEqual(self.send_while_compacting(95000, lambda: self.hooks["force_compact"](self.ctx), self.nothing), 1)

    def test_steer_while_waiting(self):
        self.assertEqual(self.send_while_compacting(95000, lambda: self.hooks["mid_turn"](self.ctx), self.steer), 1)

    def test_stop_turn_while_waiting_keeps_summary(self):
        self.assertEqual(self.send_while_compacting(95000, lambda: self.hooks["mid_turn"](self.ctx), self.stop_turn), 1)

    def test_stop_turn_on_overflow_keeps_summary(self):
        self.ctx.force_compact = True
        self.assertEqual(self.send_while_compacting(95000, lambda: self.hooks["mid_turn"](self.ctx), self.stop_turn), 1)

    def test_stop_turn_waiting_on_background_keeps_summary(self):
        async def first():
            await self.hooks["mid_turn"](self.ctx)               # 先在背景開始寫
            self.set_used(95000)
            await self.hooks["mid_turn"](self.ctx)               # 到等待線：停下來等背景那份
        self.assertEqual(self.send_while_compacting(60000, first, self.stop_turn), 1)

    def test_under_trigger_nothing(self):
        out = self.run_bg(30000)
        self.assertFalse(out["result"])
        self.assertFalse(out["bg_running"])
        self.assertIn("做 A", self.summ()["text"])

    def test_stop_while_waiting(self):
        """到等待線、回合在等摘要：按停止只停壓縮，這一步照原文送；同一則訊息裡不再壓，下一則訊息才壓"""
        self.set_used(95000)
        n = []

        async def stuck(model, system, messages, *a, **k):
            n.append(1)
            await asyncio.Event().wait()

        async def main():
            with unittest.mock.patch.object(loop, "complete", stuck):
                step = asyncio.create_task(self.hooks["mid_turn"](self.ctx))
                await asyncio.sleep(0.05)
                self.assertFalse(step.done())
                self.assertTrue(await self.hooks["compact_stop"](self.sid, "user", ""))
                r = await asyncio.wait_for(step, 2)
                again = await self.hooks["mid_turn"](self.ctx)        # 同一回合下一步：不再壓
                store.add_message(self.sid, "user", [{"type": "text", "text": "下一則"}])
                nxt = asyncio.create_task(self.hooks["mid_turn"](self.ctx))
                await asyncio.sleep(0.05)
                started = len(n)
                await self.hooks["compact_stop"](self.sid, "user", "")
                await asyncio.wait_for(nxt, 2)
                return r, again, started
        r, again, started = asyncio.run(main())
        self.assertFalse(r)
        self.assertFalse(again)
        self.assertEqual(started, 2)                                  # 下一則訊息又開始壓
        self.assertEqual(self.summ()["text"], PREV)
        self.assertIn("壓縮已停止", self.notices())

    def test_model_switch_stops_old_model(self):
        self.set_used(60000)

        async def stuck(model, system, messages, *a, **k):
            await asyncio.Event().wait()

        async def main():
            with unittest.mock.patch.object(loop, "complete", stuck):
                await self.hooks["mid_turn"](self.ctx)                # 背景開始用 m 壓
                await asyncio.sleep(0.05)
                same = await self.hooks["compact_stop"](self.sid, "model", "m")
                other = await self.hooks["compact_stop"](self.sid, "model", "m2")
                await asyncio.wait_for(C._bg[self.sid], 2)            # 背景那個 task 自己正常結束
                return same, other
        self.assertEqual(asyncio.run(main()), (False, True))
        self.assertEqual(self.summ()["text"], PREV)

    def test_delete_stops_background(self):
        self.set_used(60000)

        async def stuck(model, system, messages, *a, **k):
            await asyncio.Event().wait()

        async def main():
            with unittest.mock.patch.object(loop, "complete", stuck):
                await self.hooks["mid_turn"](self.ctx)
                await asyncio.sleep(0.05)
                bg = C._bg[self.sid]
                await self.hooks["compact_stop"](self.sid, "delete", "")
                await asyncio.sleep(0.05)
                return bg.done()
        self.assertTrue(asyncio.run(main()))
        self.assertNotIn(self.sid, C._bg)


class StallRetry(unittest.TestCase):
    """摘要模型逾時最多重送 2 次；每次等待上限照「重試時每次多等」加長；SDK 不自己偷偷重試"""
    run_with, summ, notices, fake_complete = Flow.run_with, Flow.summ, Flow.notices, Flow.fake_complete

    def setUp(self):
        Flow.setUp(self)
        p = unittest.mock.patch.object(loop, "retry_wait", lambda e, n: 0)
        p.start()
        self.addCleanup(p.stop)

    def test_stall_gives_up_after_two(self):
        st = loop.StallTimeout("沒動靜")
        self.run_with([st, st, st, "@@ 插 5\n3. 不該到這"])
        self.assertEqual([c["retry"] for c in self.calls], [0, 1, 2])
        self.assertEqual({c["sdk_retry"] for c in self.calls}, {0})
        self.assertIn("（2/2）", self.notices())
        self.assertNotIn("不該到這", self.summ()["text"])             # 第三次逾時就放棄（手動壓縮改用程式整理的摘要）

    def test_other_errors_follow_api_retries(self):
        err = TimeoutError("連線逾時")   # 不是 StallTimeout：照一般的重試次數
        with unittest.mock.patch.object(loop, "api_retries", lambda: 3):
            self.run_with([err, err, err, "@@ 插 5\n3. 第四次寫好"])
        self.assertEqual(len(self.calls), 4)
        self.assertIn("第四次寫好", self.summ()["text"])



class PluginSettingsSave(unittest.TestCase):
    """設定頁各存各的：只送改的鍵，其他鍵不能被蓋掉"""

    def test_post_merges_keys(self):
        from fastapi.testclient import TestClient
        from woof import server, store

        class Fake:   # 不真的載入插件（載入會改到其他測試用的全域狀態）
            def public(self):
                return {"name": "ctx_save_t", "settings": (store.get_plugin_state("ctx_save_t") or {}).get("settings")}

        c, h = TestClient(server.app), {"x-woof-token": server.TOKEN or ""}
        with unittest.mock.patch.object(server.REG, "load_all", lambda *a, **k: None), \
                unittest.mock.patch.dict(server.REG.plugins, {"ctx_save_t": Fake()}), \
                unittest.mock.patch.object(server, "broadcast", unittest.mock.AsyncMock()):
            store.set_plugin_state("ctx_save_t", settings={"keep": 1})
            r = c.post("/api/plugins/ctx_save_t", json={"settings": {"trigger": 61}}, headers=h)
            self.assertEqual(r.status_code, 200, r.text)
            r = c.post("/api/plugins/ctx_save_t", json={"settings": {"summary_tokens": 9000}}, headers=h)
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["settings"], {"keep": 1, "trigger": 61, "summary_tokens": 9000})


if __name__ == "__main__":
    unittest.main()
