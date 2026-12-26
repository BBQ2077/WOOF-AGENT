"""模型在寫檔案內容時，畫面要知道在寫哪個檔、寫了多少；Claude 的思考用量要記下來。全部用假的服務商，不連網。"""
import asyncio
import importlib
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from woof import store
from woof.agent import loop
from woof.loader import REG
from woof.writing import DRAFTS, Writing, partial_args


class Track(unittest.TestCase):
    def test_換工具和知道檔名時馬上通知(self):
        w = Writing()
        self.assertEqual(w.event(), {"type": "alive"})
        self.assertTrue(w.feed(1, "write_file"))
        self.assertFalse(w.feed(1, "write_file", '{"pa'))
        self.assertTrue(w.feed(1, "write_file", 'th": "C:\\\\遊戲\\\\a.gd", "content": "'))
        self.assertFalse(w.feed(1, "write_file", "x" * 100))
        self.assertEqual({k: w.now[k] for k in ("n", "name", "path")}, {"n": 1, "name": "write_file", "path": "C:\\遊戲\\a.gd"})
        self.assertGreater(w.now["chars"], 100)
        self.assertTrue(w.feed(2, "terminal", '{"command": "ls"}'))
        self.assertEqual(w.now, {"n": 2, "name": "terminal", "path": "", "chars": 17})


class Claude(unittest.TestCase):
    def test_寫檔進度和思考用量(self):
        an = importlib.import_module("plugins.anthropic")
        usage = NS(input_tokens=1, output_tokens=90, cache_read_input_tokens=0, cache_creation_input_tokens=0,
                   output_tokens_details=NS(thinking_tokens=40))
        piece = lambda s: NS(type="content_block_delta", index=1, delta=NS(type="input_json_delta", partial_json=s))
        events = [NS(type="content_block_start", index=0, content_block=NS(type="thinking")),
                  NS(type="content_block_start", index=1, content_block=NS(type="tool_use", name="write_file")),
                  piece('{"path": "a.gd", '), piece('"content": "hi"}')]

        class Stream:
            response = NS(headers={})
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def __aiter__(self):
                for e in events:
                    yield e
            async def get_final_message(self): return NS(content=[], usage=usage, stop_reason="end_turn")

        pool = NS(get=lambda: NS(key="k"), entries=[1])
        p = an.AnthropicProvider(NS(settings={}, keys=lambda name: pool))

        async def go():
            return [e async for e in p.stream({"id": "c", "model": "c"}, "s",
                                              [{"role": "user", "content": [{"type": "text", "text": "x"}]}], [], None)]
        with patch.object(p, "_make_client", return_value=NS(messages=NS(stream=lambda **k: Stream()))):
            evs = asyncio.run(go())
        self.assertEqual([e["writing"]["path"] for e in evs if e.get("writing")], ["", "a.gd"])
        self.assertEqual(next(e for e in evs if e["type"] == "usage")["reasoning_tokens"], 40)


class Turn(unittest.TestCase):
    def test_進度送到畫面(self):
        class Main:
            async def stream(self, model, system, messages, tools, effort):
                w = Writing()
                for i in range(50):
                    if w.feed(1, "write_file", '{"path": "a.gd", ' if i == 1 else ""):
                        yield w.event()
                    yield {"type": "alive"}
                yield {"type": "message", "content": [{"type": "text", "text": "好"}]}

        old, seen = (REG.config, REG.providers), []

        async def emit(ev):
            seen.append(ev)
        REG.config, REG.providers = {"models": [{"id": "A", "provider": "fa"}], "default_model": "A"}, {"fa": Main()}
        try:
            asyncio.run(loop.run_turn(store.create_session("A", None, "w")["id"], [{"type": "text", "text": "做事"}], emit))
        finally:
            REG.config, REG.providers = old
        got = [e.get("writing") for e in seen if e["type"] == "step_data"]
        self.assertEqual([w["path"] for w in got if w], ["", "a.gd"])   # 兩次都馬上送；其他心跳照樣兩秒一次
        self.assertLessEqual(len(got), 3)


class Draft(unittest.TestCase):
    """寫檔寫到一半被插話、按停止：內容存成草稿，目標檔不動。"""

    def test_半截參數讀得出來(self):
        import json
        body = '第一行\n"引號" \\ 反斜線\t😀結尾'
        for ascii_ in (True, False):
            raw = json.dumps({"path": "C:\\a.gd", "content": body}, ensure_ascii=ascii_)
            self.assertEqual(partial_args(raw), ({"path": "C:\\a.gd", "content": body}, True))
            for n in range(len(raw)):
                args, done = partial_args(raw[:n])
                self.assertFalse(done)
                self.assertTrue(body.startswith(args.get("content", "")), (n, args))
                args.get("content", "").encode("utf8")
            self.assertEqual(partial_args(raw[:-2])[0]["content"], body)
        self.assertEqual(partial_args(""), ({}, False))

    def run_it(self, stop):
        import json
        import tempfile
        text = "她抬起頭，\n" * 100
        asked, state = [], {}
        with tempfile.TemporaryDirectory() as d:
            target = Path(d, "ch1.story")
            target.write_text("原本的內容", "utf8")

            class Main:
                async def stream(self, model, system, messages, tools, effort):
                    asked.append(messages)
                    if len(asked) == 1:
                        w = Writing()
                        w.feed(0, "write_file", json.dumps({"path": "done.md", "content": "完" * 300}))
                        w.feed(1, "terminal", json.dumps({"command": "ls"}))
                        w.feed(2, "write_file", json.dumps({"path": str(target), "content": text}, ensure_ascii=False)[:-2])
                        yield w.event()
                        state["go"].set()
                        await asyncio.sleep(30)
                    yield {"type": "message", "content": [{"type": "text", "text": "好"}]}

            async def emit(ev):
                pass

            async def main():
                state["go"] = asyncio.Event()
                t = asyncio.create_task(loop.run_turn(sid, [{"type": "text", "text": "寫第一章"}], emit))
                await asyncio.wait_for(state["go"].wait(), 5)
                await asyncio.sleep(.1)
                if stop:
                    t.cancel()
                else:
                    loop.push_steer(sid, [{"type": "text", "text": "語氣再冷一點"}], {"steer": True})
                await asyncio.wait([t], timeout=10)

            old = REG.config, REG.providers
            REG.config, REG.providers = {"models": [{"id": "A", "provider": "fa"}], "default_model": "A"}, {"fa": Main()}
            try:
                sid = store.create_session("A", None, "d")["id"]
                asyncio.run(main())
            finally:
                REG.config, REG.providers = old
            self.assertEqual(target.read_text("utf8"), "原本的內容")
        files = sorted((DRAFTS / sid).iterdir(), key=lambda f: f.name.split("-")[2])
        self.assertEqual([f.name.split("-", 3)[3] for f in files], ["done.md", "ch1.story"])   # 短指令不留
        self.assertEqual([f.read_bytes().decode("utf8") for f in files], ["完" * 300, text])
        return asked, store.get_messages(sid), files

    def test_插話(self):
        asked, msgs, files = self.run_it(False)
        self.assertEqual([(m["role"], m["meta"].get("internal"), bool(m["meta"].get("steer"))) for m in msgs],
                         [("user", None, False), ("user", "draft", False), ("user", None, True), ("assistant", None, False)])
        sent = str(asked[1])
        for s in ("寫到一半", "已寫完", files[1].name, "語氣再冷一點"):
            self.assertIn(s, sent)

    def test_停止(self):
        asked, msgs, files = self.run_it(True)
        self.assertEqual(len(asked), 1)
        self.assertTrue(msgs[-1]["meta"]["stopped"])
        self.assertIn(files[1].name, msgs[-1]["content"][-1]["text"])


class Socket(unittest.TestCase):
    """真的走 WebSocket：Enter 排在上面、刪掉一則、立刻插，模型收到半截思考和那句話。"""

    def test_排隊再立刻插(self):
        import threading

        from fastapi.testclient import TestClient

        from woof import server
        asked, started = [], threading.Event()

        class Main:
            async def stream(self, model, system, messages, tools, effort):
                asked.append(str(messages))
                if len(asked) == 1:
                    yield {"type": "thinking_delta", "text": "先想到這裡"}
                    yield {"type": "alive", "writing": {"n": 1, "name": "write_file", "path": "", "chars": 0}}
                    started.set()
                    await asyncio.sleep(30)
                yield {"type": "message", "content": [{"type": "text", "text": "好"}]}

        old = REG.config, REG.providers
        REG.config, REG.providers = {"models": [{"id": "A", "provider": "fa"}], "default_model": "A"}, {"fa": Main()}
        try:
            sid = store.create_session("A", None, "ws")["id"]
            head = {"x-woof-token": server.TOKEN or ""}
            c = TestClient(server.app)
            with c.websocket_connect(f"/ws?token={server.TOKEN or ''}") as ws:
                def until(ok):
                    for _ in range(200):
                        ev = ws.receive_json()
                        if ev.get("session_id") == sid and ok(ev):
                            return ev
                    self.fail("等不到事件")

                def send(**kw):
                    ws.send_json({"session_id": sid, **kw})
                send(type="send", text="做事")
                self.assertTrue(started.wait(10))
                send(type="send", text="不要了", soft=True)
                qid = until(lambda e: e["type"] == "queue")["items"][0]["qid"]
                self.assertEqual(c.get("/api/state", headers=head).json()["queues"][sid][0]["text"], "不要了")
                drop = lambda: c.post(f"/api/sessions/{sid}/steer_drop", json={"qid": qid}, headers=head).json()["ok"]
                self.assertEqual([drop(), drop()], [True, False])
                send(type="send", text="改這個", soft=True)
                until(lambda e: e["type"] == "queue" and any(i["text"] == "改這個" for i in e["items"]))
                self.assertEqual(len(asked), 1)
                send(type="steer_now")
                self.assertEqual(until(lambda e: e["type"] == "run_end")["status"], "done")
        finally:
            REG.config, REG.providers = old
        self.assertIn("先想到這裡", asked[1])
        self.assertIn("改這個", asked[1])
        self.assertNotIn("不要了", asked[1])


class Screen(unittest.TestCase):
    """開真的伺服器和連線：測試用的假連線沒有「線路塞住」這回事。"""
    def play(self, act):
        import random
        import socket

        import uvicorn
        import websockets
        from woof import server
        words = [chr(c) for c in range(0x4e00, 0x9fa5)]
        text = lambda: "".join(random.choices(words, k=10000))   # 每則都不同：重複的會被連線壓縮掉，線路塞不住

        async def go():
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            srv = uvicorn.Server(uvicorn.Config(server.app, log_level="error", ws="websockets", lifespan="off"))
            task = asyncio.create_task(srv.serve([s]))
            try:
                async with websockets.connect(f"ws://127.0.0.1:{s.getsockname()[1]}/ws?token={server.TOKEN or ''}",
                                              max_size=None, max_queue=1) as ws:
                    while not server.CLIENTS:
                        await asyncio.sleep(0.02)
                    return await asyncio.wait_for(act(server, ws, text), 20)
            finally:
                srv.should_exit = True
                await task
        return asyncio.run(go())

    def test_很多工具同時做完一則都不漏(self):
        async def act(server, ws, text):
            jobs = [asyncio.create_task(server.broadcast({"type": "tool_end", "id": i, "output": text()}))
                    for i in range(60)]
            await asyncio.sleep(0.5)   # 畫面忙著，先不收
            got = [json.loads(await asyncio.wait_for(ws.recv(), 5))["id"] for _ in jobs]
            await asyncio.gather(*jobs)
            await server.broadcast({"type": "tool_end", "id": "後面的"})
            return got, json.loads(await asyncio.wait_for(ws.recv(), 5))["id"]
        self.assertEqual(self.play(act), (list(range(60)), "後面的"))

    def test_送失敗就斷線讓畫面重連_內容有問題只丟那一則(self):
        async def act(server, ws, text):
            await server.broadcast({"type": "notice", "bad": {1, 2}})
            await server.broadcast({"type": "notice", "id": "還在"})
            first = json.loads(await asyncio.wait_for(ws.recv(), 5))["id"]
            one = next(iter(server.CLIENTS))

            async def broken(ev):
                raise AssertionError
            one.send_json = broken
            await server.broadcast({"type": "notice"})
            await asyncio.wait_for(ws.wait_closed(), 5)
            return first, ws.close_code, one in server.CLIENTS
        with self.assertLogs("woof.server", "WARNING") as logs:
            self.assertEqual(self.play(act), ("還在", 1011, False))
        self.assertEqual(len(logs.output), 2)


if __name__ == "__main__":
    unittest.main()
