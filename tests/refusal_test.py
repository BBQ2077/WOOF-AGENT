"""模型被安全過濾器擋下：顯示封禁原因就停，不補問、不執行工具、不換模型。全部用假的服務商，不連網。"""
import asyncio
import importlib
import sys
import types
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from woof import refusal, store
from woof.agent import loop, tasks
from woof.loader import REG

TEXT = lambda t: {"type": "text", "text": t}
CALL = {"type": "tool_call", "id": "t1", "name": "echo", "args": {}}


class Blocked(Exception):
    status_code = 400
    body = {"error": {"code": "content_policy_violation", "message": "這段內容不允許"}}


class Turn(unittest.TestCase):
    def setUp(self):
        self.old = REG.config, REG.providers, dict(REG.tools)
        self.asked, self.ran = [], []
        outer = self

        class Main:
            async def stream(self, model, system, messages, tools, effort):
                outer.asked.append("A")
                r = outer.reply
                if isinstance(r, Exception):
                    raise r
                for b in r["content"]:
                    if b["type"] == "text":
                        yield {"type": "text_delta", "text": b["text"]}
                yield {"type": "message", **r}

        class Backup:
            async def stream(self, model, system, messages, tools, effort):
                outer.asked.append("B")
                yield {"type": "message", "content": [TEXT("備用模型回答")]}

        async def echo(args, ctx):
            outer.ran.append(1)
            return {"output": "ok"}

        REG.config = {"models": [{"id": "A", "provider": "fa", "label": "主模型"}, {"id": "B", "provider": "fb", "label": "備用"}],
                      "aux": {"fallback": "B"}, "default_model": "A"}
        REG.providers = {"fa": Main(), "fb": Backup()}
        REG.tools["echo"] = types.SimpleNamespace(name="echo", plugin="t", handler=echo, description="echo",
                                                  schema={"type": "object"}, bridge=False)
        self.events = []
        self.sid = store.create_session("A", None, "refusal")["id"]

    def tearDown(self):
        REG.config, REG.providers, tools = self.old
        REG.tools.clear()
        REG.tools.update(tools)

    async def emit(self, ev):
        self.events.append(ev)

    def turn(self, reply):
        self.reply = reply
        asyncio.run(loop.run_turn(self.sid, [TEXT("做事")], self.emit))
        msgs = store.get_messages(self.sid)
        self.assertEqual(self.asked, ["A"])   # 只問一次，備用模型沒被叫到
        self.assertEqual(self.ran, [])
        self.assertEqual([m["role"] for m in msgs], ["user", "assistant"])
        self.assertEqual(msgs[-1]["meta"]["model"], "A")
        return msgs[-1]["content"][0]["text"]

    def test_empty_refusal(self):
        text = self.turn({"content": [], "meta": refusal.meta("cyber", "This request triggered restrictions.")})
        self.assertIn("網路安全（cyber）", text)
        self.assertIn("This request triggered restrictions.", text)

    def test_no_reason_given(self):
        self.assertIn("沒有提供原因", self.turn({"content": [], "meta": refusal.meta()}))

    def test_partial_text_and_tool_dropped(self):
        text = self.turn({"content": [TEXT("寫到一半"), CALL], "meta": refusal.meta("bio")})
        self.assertNotIn("寫到一半", text)

    def test_policy_error(self):
        text = self.turn(Blocked("bad request"))
        self.assertIn("content_policy_violation", text)
        self.assertIn("這段內容不允許", text)

    def test_goal_stops(self):
        self.reply = {"content": [], "meta": refusal.meta("cyber")}
        asyncio.run(tasks.run_goal(self.sid, "目標", self.emit, steps=["第一步", "第二步"]))
        self.assertEqual(self.asked, ["A"])   # 不做第二步、不驗收
        es = store.get_session(self.sid)["engine_state"]
        self.assertEqual(es["goal"]["status"], "stopped")
        self.assertEqual([t["status"] for t in es["todos"]], ["pending", "pending"])
        self.assertTrue(any("方案已停下" in e.get("text", "") for e in self.events if e["type"] == "notice"))

    def test_complete_raises_reason(self):
        self.reply = {"content": [], "meta": refusal.meta("cyber")}
        with self.assertRaisesRegex(refusal.RefusedError, "網路安全"):
            asyncio.run(loop.complete(REG.config["models"][0], "", [{"role": "user", "content": [TEXT("x")]}]))


class Detect(unittest.TestCase):
    def test_other_errors_untouched(self):
        for s in ("429 rate limited", "Invalid API key", "maximum context length exceeded", "permission denied",
                  "insufficient_quota", "Unsupported value: reasoning.effort"):
            self.assertIsNone(refusal.of_error(RuntimeError(s)), s)
        self.assertIsNotNone(refusal.of_error(RuntimeError("Content Exists Risk")))


class Wire(unittest.TestCase):
    """各家串流格式都要認得出來。"""

    def setUp(self):
        self.oa = importlib.import_module("plugins.openai_compat")
        self.cfg = {"id": "m", "model": "m", "label": "M", "base_url": "https://example.invalid/v1", "effort_style": "none"}

    def run_once(self, events, responses):
        async def feed():
            for e in events:
                yield e

        target = NS(create=AsyncMock(return_value=feed()))
        sdk = NS(responses=target, chat=NS(completions=target))
        engine = self.oa.OpenAICompat(NS(settings={}))
        fn = engine._once_responses if responses else engine._once_chat

        async def go():
            return [ev async for ev in fn("k", self.cfg, "s", [{"role": "user", "content": [TEXT("x")]}], [], None)]

        with patch.object(self.oa.openai, "AsyncOpenAI", return_value=sdk), \
                patch.object(engine, "_max_out", AsyncMock(return_value=100)):
            return refusal.of_meta(asyncio.run(go())[-1]["meta"])

    @staticmethod
    def chunk(finish=None, **delta):
        d = NS(content=None, tool_calls=None, model_extra={}, **delta)
        return NS(usage=None, choices=[NS(finish_reason=finish, delta=d, model_extra={"native_finish_reason": finish})])

    def test_chat(self):
        self.assertEqual(self.run_once([self.chunk("content_filter")], False)["category"], "content_filter")
        got = self.run_once([self.chunk(refusal="我不能"), self.chunk("stop", refusal="協助")], False)
        self.assertEqual(got, {"category": "", "explanation": "我不能協助"})
        self.assertIsNone(self.run_once([self.chunk("stop")], False))

    def test_responses(self):
        done = lambda **r: [{"type": "response.completed", "response": r}]
        got = self.run_once(done(status="incomplete", incomplete_details={"reason": "content_filter"}, output=[]), True)
        self.assertEqual(got["category"], "content_filter")
        got = self.run_once(done(status="completed", output=[
            {"type": "message", "id": "a", "content": [{"type": "refusal", "refusal": "不能協助"}]}]), True)
        self.assertEqual(got["explanation"], "不能協助")
        with self.assertRaises(refusal.RefusedError):
            self.run_once([{"type": "response.failed", "response": {"error": {"code": "cyber_policy", "message": "blocked"}}}], True)

    def test_anthropic(self):
        an = importlib.import_module("plugins.anthropic")
        usage = NS(input_tokens=1, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        final = NS(content=[], usage=usage, stop_reason="refusal", stop_details=NS(category="cyber", explanation="Blocked."))

        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            def __aiter__(self): return self
            async def __anext__(self): raise StopAsyncIteration
            async def get_final_message(self): return final

        p = an.AnthropicProvider(NS(settings={}))

        async def go():
            return [e async for e in p._once("k", {"id": "c", "model": "c"}, "s", [{"role": "user", "content": [TEXT("x")]}], [], None)]

        with patch.object(p, "_make_client", return_value=NS(messages=NS(stream=lambda **k: Stream()))):
            got = refusal.of_meta(asyncio.run(go())[-1]["meta"])
        self.assertEqual(got, {"category": "cyber", "explanation": "Blocked."})


class HiddenThinking(Wire):
    """思考只提供摘要或加密內容時，用 hidden 通知上層調整等待時間。"""
    test_chat = test_responses = test_anthropic = None

    @staticmethod
    def flags(evs):
        return [e["hidden"] for e in evs if "hidden" in e]

    def feed(self, events, responses):
        with patch.object(refusal, "of_meta", lambda m: m):
            seen = []
            real = self.oa.OpenAICompat._once_responses if responses else self.oa.OpenAICompat._once_chat

            async def spy(engine, *a, **k):
                async for ev in real(engine, *a, **k):
                    seen.append(ev)
                    yield ev

            with patch.object(self.oa.OpenAICompat, real.__name__, spy):
                self.run_once(events, responses)
        return self.flags(seen)

    def chat(self, **extra):
        c = self.chunk()
        c.choices[0].delta.model_extra = extra
        return c

    def test_deepseek_full_thinking(self):
        self.assertEqual(self.feed([self.chat(), self.chat(reasoning_content=""), self.chat(reasoning_content="想"), self.chunk("stop")], False), [])
        full = self.chat(reasoning="想", reasoning_details=[{"type": "reasoning.text", "text": "想", "index": 0}])
        self.assertEqual(self.feed([full, self.chunk("stop")], False), [])

    def test_router_summary_or_encrypted(self):
        for d in ({"type": "reasoning.summary", "summary": "摘要", "index": 0}, {"type": "reasoning.encrypted", "data": "x", "index": 0}):
            self.assertEqual(self.feed([self.chat(reasoning="摘要", reasoning_details=[d]), self.chunk("stop")], False), [True])

    def test_gpt_summary(self):
        item = {"type": "response.output_item.added", "output_index": 0, "item": {"type": "reasoning", "id": "r", "summary": []}}
        done = {"type": "response.completed", "response": {"status": "completed", "output": []}}
        say = lambda k: {"type": f"response.{k}.delta", "item_id": "r", "delta": "想"}
        self.assertEqual(self.feed([item, say("reasoning_summary_text"), done], True), [True])
        self.assertEqual(self.feed([item, say("reasoning_text"), done], True), [True, False])

    def test_claude(self):
        an = importlib.import_module("plugins.anthropic")
        usage = NS(input_tokens=1, output_tokens=0, cache_read_input_tokens=0, cache_creation_input_tokens=0)
        final = NS(content=[], usage=usage, stop_reason="end_turn")
        evs = [NS(type="message_start"), NS(type="content_block_start", index=0, content_block=NS(type="thinking")),
               NS(type="content_block_delta", index=0, delta=NS(type="thinking_delta", thinking=""))]

        class Stream:
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def __aiter__(self):
                for e in evs:
                    yield e
            async def get_final_message(self): return final

        p = an.AnthropicProvider(NS(settings={}))

        async def go():
            return [e async for e in p._once("k", {"id": "c", "model": "c"}, "s", [{"role": "user", "content": [TEXT("x")]}], [], None)]

        with patch.object(p, "_make_client", return_value=NS(messages=NS(stream=lambda **k: Stream()))):
            self.assertEqual(self.flags(asyncio.run(go())), [True])


if __name__ == "__main__":
    unittest.main()
