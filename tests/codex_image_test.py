"""用模擬的 GPT HTTP 傳輸測試生圖工具、權限、額度上限與插件載入。"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

TMP = tempfile.TemporaryDirectory(prefix="woof_image_gpt_", ignore_cleanup_errors=True)
os.environ["WOOF_DATA"] = TMP.name
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from woof import codex_image, codex_quota, media, perms, server, store
from woof.config import CONFIG_PATH
from woof.agent import loop
from woof.loader import REG

N = "image_generate_gpt"
PIC = io.BytesIO()
Image.new("RGB", (8, 8), "#c13").save(PIC, format="PNG")
B64 = base64.b64encode(PIC.getvalue()).decode()


class GPTImageGate(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls = []
        self.events = []
        self.response = httpx.Response(200, json={"data": [{"b64_json": B64}]})
        self.approval = "allow"
        self.pending_action = None
        self.state = {"id": "test-chat", "perm": "auto", "engine_state": {"allow_all": "auto"}}
        self.ctx = SimpleNamespace(session_id="test-chat", cwd=TMP.name, emit=self.emit)
        CONFIG_PATH.unlink(missing_ok=True)
        REG.load_all()
        self.client = httpx.AsyncClient

        def fake_update(sid, **fields):
            if "engine_state" in fields:
                self.state["engine_state"] = fields["engine_state"] or {}
            for key in ("perm", "model", "effort", "title", "archived", "pinned"):
                if key in fields:
                    self.state[key] = fields[key]
            return self.state

        p1 = patch.object(codex_image.httpx, "AsyncClient", side_effect=self.mock_client)
        p2 = patch.object(codex_quota, "credentials_for_image", return_value=("FAKE-BEARER", "FAKE-ACCOUNT"))
        p3 = patch.object(store, "get_session", return_value=self.state)
        p4 = patch.object(loop, "_auto_review", new_callable=AsyncMock, return_value=False)
        p5 = patch.object(store, "update_session", side_effect=fake_update)
        for p in (p1, p2, p3, p4, p5):
            p.start()
            self.addCleanup(p.stop)
        self.get_creds = codex_quota.credentials_for_image

    def mock_client(self, **kw):
        kw["transport"] = httpx.MockTransport(self.handle)
        return self.client(**kw)

    def handle(self, req):
        self.calls.append(req)
        return self.response

    async def emit(self, event):
        self.events.append(event)
        if event["type"] == "approval":
            before = len(self.calls)
            if self.pending_action:
                await self.pending_action()
            assert loop.resolve_approval(event["id"], self.approval)
            assert len(self.calls) == before, "使用者確認前已送出請求"

    async def switch(self, on):
        rows = await server.set_tools({"gpt_image_enabled": on})
        row = next(r for r in rows if r["name"] == N)
        self.assertEqual(row["plugin"], "media")
        self.assertEqual(row["enabled"], on)
        return rows

    async def ask(self, **args):
        return await loop._run_tool({"name": N, "id": "gpt-1", "args": {"prompt": "雨中的貓", **args}}, self.ctx)

    async def test_同回合二十筆生圖並行且結果依原順序(self):
        calls = [{"name": N, "id": str(i), "args": {"prompt": str(i)}} for i in range(20)]
        self.assertEqual(loop.plan_segments(calls + [{"name": "image_generate", "args": {}}], None),
                         [("parallel", list(range(21)))])
        for bridge, count in ((False, 20), (True, 10)):
            ready = asyncio.Barrier(count)

            async def run(call, ctx):
                await ready.wait()
                return {"name": call["name"], "output": call["args"]["prompt"], "is_error": False}

            with patch.object(loop, "_run_tool", run):
                async with asyncio.timeout(5):
                    if bridge:
                        args = {"calls": [{"name": N, "arguments": c["args"]} for c in calls[:count]]}
                        result = await REG.tools["tool_call"].handler(args, SimpleNamespace(turn=self.ctx, call_id="batch"))
                        rows = json.loads(result["output"])
                    else:
                        rows = await loop.run_tool_batch(calls, self.ctx)
            self.assertEqual([r["output"] for r in rows], [str(i) for i in range(count)])

    async def test_並行預留不超額且失敗歸還名額(self):
        sid = self.ctx.session_id
        self.state["engine_state"]["gpt_image_limit"] = 3
        slots = await asyncio.gather(*(asyncio.to_thread(codex_image._reserve, sid) for _ in range(20)),
                                     return_exceptions=True)
        self.assertEqual(sum(isinstance(x, codex_image.ImageGenerationError) for x in slots), 17)
        self.assertEqual(codex_image.quota_info(sid)["used"], 3)
        codex_image._release(sid)
        self.assertEqual(codex_image.quota_info(sid)["remaining"], 1)

    async def test_預設關閉且與一般生圖分開設定(self):
        rows = {r["name"]: r for r in await server.list_tools()}
        self.assertTrue(rows["image_generate"]["enabled"])
        self.assertFalse(rows[N]["enabled"])
        self.assertEqual(rows[N]["plugin"], "media")
        self.assertNotIn(N, {t["name"] for t in loop.active_tool_specs()})
        self.assertIn(N, {t["name"] for t in loop.active_tool_specs(include={N})})
        await self.switch(True)
        REG.load_all()
        self.assertIn(N, {t["name"] for t in loop.active_tool_specs()})
        rows = await server.set_tools({"disabled": ["image_generate"]})
        self.assertFalse(next(r for r in rows if r["name"] == "image_generate")["enabled"])
        self.assertTrue(next(r for r in rows if r["name"] == N)["enabled"])
        await self.switch(False)
        self.assertFalse(loop.tool_enabled(N, self.ctx))
        self.get_creds.assert_not_called()

    async def test_bulk_toggle_keeps_gpt_switch(self):
        await server.set_tools({"disabled": []})
        self.assertIn(N, loop.disabled_tools())
        await self.switch(True)
        await server.set_tools({"disabled": []})
        self.assertNotIn(N, loop.disabled_tools())
        await server.set_tools({"disabled": ["image_generate"], "gpt_image_enabled": False})
        self.assertIn(N, loop.disabled_tools())
        self.assertIn("image_generate", loop.disabled_tools())

    async def test_全域關閉時只開指定對話(self):
        sessions = {"test-chat": self.state, "other": {"id": "other", "engine_state": {}}}
        with patch.object(store, "get_session", side_effect=sessions.get):
            result = await server.set_session_tool("test-chat", {"name": N, "on": True, "when": "now"})
            self.assertIn(N, result["tools_on"])
            self.assertIn(N, loop.disabled_tools())
            for sid, session in sessions.items():
                turn = loop.TurnContext(session, {"id": "m"}, None, self.emit)
                row = next(r for r in await loop.tool_overview(turn) if r["name"] == N)
                enabled = sid == "test-chat"
                self.assertEqual((row["enabled"], row["session_on"], row["sent"]), (enabled,) * 3)
                self.assertEqual(loop.tool_enabled(N, turn), enabled)
                self.assertEqual(loop.tool_enabled(N, turn, live=True), enabled)
            turn = loop.TurnContext(self.state, {"id": "m"}, None, self.emit)
            await server.set_session_tool("test-chat", {"name": N, "on": False, "when": "now"})
            self.assertFalse(loop.tool_enabled(N, turn, live=True))
            self.assertFalse(loop.tool_enabled(N, loop.TurnContext(self.state, {"id": "m"}, None, self.emit)))
        self.get_creds.assert_not_called()

    async def test_下次壓縮加入時可查工具且沿用清單(self):
        sid = self.state["id"]
        self.addCleanup(loop._TOOLS_FROZEN.pop, sid, None)
        turn = loop.TurnContext(self.state, {"id": "m"}, None, self.emit)
        with patch.object(store, "save_tool_snapshot"), patch.object(store, "tool_snapshot", return_value=None):
            first = await loop.tool_specs_for(turn)
            self.assertNotIn(N, [t["name"] for t in first])
            await server.set_session_tool(sid, {"name": N, "on": True, "when": "compress"})
            self.assertEqual(first, await loop.tool_specs_for(turn))
            self.assertTrue(loop.tool_enabled(N, turn))
            self.assertTrue(loop.tool_enabled(N, turn, live=True))
            desc = await REG.tools["tool_describe"].handler({"names": [N]}, SimpleNamespace(turn=turn))
            self.assertIn(N, json.loads(desc["output"])["tools"])
            turn.tool_exclude.add(N)
            self.assertFalse(loop.tool_enabled(N, turn))
            self.assertFalse(loop.tool_enabled(N, turn, live=True))
            turn.tool_exclude.clear()
            await server.set_session_tool(sid, {"name": N, "on": False, "when": "unadd"})
            self.assertFalse(loop.tool_enabled(N, turn, live=True))
            self.assertEqual(first, await loop.tool_specs_for(turn))
            self.assertFalse(loop.tool_enabled(N, turn))
        self.get_creds.assert_not_called()

    async def test_success_one_post_returns_chat_artifact(self):
        await self.switch(True)
        result = await self.ask(size="1536x1024", quality="medium")
        self.assertFalse(result["is_error"], result)
        [req] = self.calls
        self.assertEqual((req.method, str(req.url)), ("POST", codex_image.URL))
        self.assertEqual(req.headers["authorization"], "Bearer FAKE-BEARER")
        self.assertEqual(req.headers["chatgpt-account-id"], "FAKE-ACCOUNT")
        self.assertEqual(req.headers["originator"], "codex_cli_rs")
        self.assertEqual(req.headers["user-agent"], "codex-cli")
        self.assertEqual(json.loads(req.content), {"model": "gpt-image-2", "prompt": "雨中的貓",
                                                 "n": 1, "size": "1536x1024", "quality": "medium"})
        path = Path(result["output"].split("MEDIA:", 1)[1].split(" 讓", 1)[0])
        self.assertEqual(path.parent, media.MEDIA / "test-chat")
        self.assertEqual(path.read_bytes(), PIC.getvalue())
        self.assertEqual([x["type"] for x in self.events if x["type"].startswith("approval")], [])
        loop._auto_review.assert_not_awaited()

    async def test_參考圖改走編輯端點且讀不到時不送出(self):
        await self.switch(True)
        Path(TMP.name, "角色.jpg").write_bytes(PIC.getvalue())    # 內容是 PNG，格式以內容為準
        other = Path(TMP.name, "場景.webp")
        Image.new("RGB", (8, 8), "#13c").save(other, format="WEBP")
        result = await self.ask(images=["角色.jpg", str(other)])
        self.assertFalse(result["is_error"], result)
        [req] = self.calls
        self.assertEqual(str(req.url), codex_image.EDIT_URL)
        body = json.loads(req.content)
        self.assertEqual(body["images"], [
            {"image_url": "data:image/png;base64," + B64},
            {"image_url": "data:image/webp;base64," + base64.b64encode(other.read_bytes()).decode()}])
        self.assertEqual((body["prompt"], body["n"]), ("雨中的貓", 1))
        used = codex_image.quota_info("test-chat")["used"]
        Path(TMP.name, "壞.png").write_bytes(b"not an image")
        for bad in (["沒有.png"], ["壞.png"], ["角色.jpg"] * 17):
            result = await self.ask(images=bad)
            self.assertTrue(result["is_error"])
            self.assertIn("參考圖", result["output"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(codex_image.quota_info("test-chat")["used"], used)

    async def test_參考圖上限可單對話調整且工具說明不變(self):
        from fastapi import HTTPException
        await self.switch(True)
        Path(TMP.name, "參考.png").write_bytes(PIC.getvalue())
        spec = (json.dumps(loop.active_tool_specs(include={N}), ensure_ascii=False), loop._tool_signature("m", self.state["engine_state"]))
        for limit, count, ok in (("預設", 2, True), ("預設", 3, False), (3, 3, True), (0, 1, False), (0, 0, True), (None, 3, False)):
            if limit != "預設":
                await server.set_gpt_image_refs("test-chat", {"limit": limit})
            sent = len(self.calls)
            result = await self.ask(images=["參考.png"] * count)
            self.assertEqual((not result["is_error"], len(self.calls) - sent), (ok, int(ok)), result)
        self.assertEqual((json.dumps(loop.active_tool_specs(include={N}), ensure_ascii=False), loop._tool_signature("m", self.state["engine_state"])), spec)
        for bad in (-1, 17, "3", True):
            with self.assertRaises(HTTPException):
                await server.set_gpt_image_refs("test-chat", {"limit": bad})

    async def test_permission_policy_matches_original_tool(self):
        for mode in perms.MODES:
            for extra in ({}, {"headless": True}):
                self.assertEqual(perms.decide(mode, N, extra), perms.decide(mode, "image_generate", extra))

    async def test_ask_mode_allow_and_always(self):
        self.state["perm"] = "edits"
        self.state["engine_state"] = {}
        await self.switch(True)
        first = await self.ask()
        self.assertFalse(first["is_error"], first)
        self.assertEqual([x["type"] for x in self.events if x["type"].startswith("approval")],
                         ["approval", "approval_done"])
        self.events.clear()
        self.approval = "always"
        second = await self.ask()
        self.assertFalse(second["is_error"], second)
        self.events.clear()
        third = await self.ask()
        self.assertFalse(third["is_error"], third)
        self.assertFalse(any(x["type"] == "approval" for x in self.events))
        self.assertEqual(len(self.calls), 3)

    async def test_deny_blocks_request(self):
        self.state["perm"] = "edits"
        self.state["engine_state"] = {}
        await self.switch(True)
        self.approval = "deny"
        self.assertTrue((await self.ask())["is_error"])
        self.get_creds.assert_not_called()
        self.assertFalse(self.calls)

    async def test_disabled_while_awaiting_approval(self):
        self.state["perm"] = "edits"
        self.state["engine_state"] = {}
        await self.switch(True)
        async def pending():
            await self.switch(False)
        self.pending_action = pending
        self.assertTrue((await self.ask())["is_error"])
        self.get_creds.assert_not_called()

    async def test_invalid_size_and_missing_auth(self):
        await self.switch(True)
        bad = await self.ask(size="4k")
        self.assertTrue(bad["is_error"])
        self.get_creds.assert_not_called()
        self.get_creds.side_effect = codex_quota.ReloginRequired()
        result = await self.ask()
        self.assertTrue(result["is_error"])
        self.assertIn("連接 Codex 額度授權", result["output"])
        self.assertFalse(self.calls)

    async def test_429_response_output(self):
        await self.switch(True)
        self.response = httpx.Response(429, json={"error": "SECRET"})
        res = await self.ask()
        self.assertTrue(res["is_error"])
        self.assertIn("429", res["output"])
        self.assertNotIn("SECRET", res["output"])
        self.assertEqual(len(self.calls), 1)

    async def test_redirect_response(self):
        await self.switch(True)
        self.response = httpx.Response(307, headers={"location": "https://elsewhere.invalid/"})
        self.assertTrue((await self.ask())["is_error"])
        self.assertEqual(len(self.calls), 1)

    async def test_malformed_response(self):
        await self.switch(True)
        self.ctx.session_id = "bad-image"
        self.response = httpx.Response(200, json={"data": [{"b64_json": "aW52YWxpZA=="}]})
        self.assertTrue((await self.ask())["is_error"])
        self.assertFalse((media.MEDIA / self.ctx.session_id).exists())

    async def test_limit_counts_and_edit_extends_remaining(self):
        await self.switch(True)
        r = await server.set_gpt_image_limit("test-chat", {"limit": 2})
        self.assertEqual((r["limit"], r["used"], r["remaining"]), (2, 0, 2))
        self.assertFalse((await self.ask())["is_error"])
        self.assertEqual(codex_image.quota_info("test-chat"), {"limit": 2, "used": 1, "remaining": 1})
        self.assertFalse((await self.ask())["is_error"])
        blocked = await self.ask()
        self.assertTrue(blocked["is_error"])
        self.assertIn("上限是 2 張", blocked["output"])
        self.assertEqual(len(self.calls), 2)
        r = await server.set_gpt_image_limit("test-chat", {"limit": 4})
        self.assertEqual((r["limit"], r["used"], r["remaining"]), (4, 2, 2))
        self.assertFalse((await self.ask())["is_error"])
        self.assertFalse((await self.ask())["is_error"])
        self.assertTrue((await self.ask())["is_error"])
        self.assertEqual(len(self.calls), 4)

    async def test_limit_after_unlimited_counts_previous_images(self):
        await self.switch(True)
        self.assertFalse((await self.ask())["is_error"])
        self.assertEqual(codex_image.quota_info("test-chat")["used"], 1)
        r = await server.set_gpt_image_limit("test-chat", {"limit": 1})
        self.assertEqual((r["limit"], r["used"], r["remaining"]), (1, 1, 0))
        self.assertTrue((await self.ask())["is_error"])
        r = await server.set_gpt_image_limit("test-chat", {"limit": 0})
        self.assertEqual((r["limit"], r["used"], r["remaining"]), (0, 1, None))
        self.assertFalse((await self.ask())["is_error"])

    async def test_limit_does_not_count_failed_request(self):
        await self.switch(True)
        await server.set_gpt_image_limit("test-chat", {"limit": 1})
        self.response = httpx.Response(429, json={"error": "SECRET"})
        self.assertTrue((await self.ask())["is_error"])
        self.assertEqual(codex_image.quota_info("test-chat"), {"limit": 1, "used": 0, "remaining": 1})
        self.response = httpx.Response(200, json={"data": [{"b64_json": B64}]})
        self.assertFalse((await self.ask())["is_error"])
        self.assertEqual(codex_image.quota_info("test-chat"), {"limit": 1, "used": 1, "remaining": 0})

    async def test_limit_validation(self):
        from fastapi import HTTPException
        await self.switch(True)
        for value in (-1, "abc"):
            with self.assertRaises(HTTPException) as ctx:
                await server.set_gpt_image_limit("test-chat", {"limit": value})
            self.assertEqual(ctx.exception.status_code, 400)


class OAuthCredentials(unittest.TestCase):
    def test_same_account_refreshes_without_usage_request(self):
        rec = {"account": {"account_id": "selected-workspace"}}
        with patch.object(codex_quota, "_load_store", return_value=rec), \
             patch.object(codex_quota, "_refresh_locked", return_value="access") as refresh, \
             patch.object(codex_quota, "_usage_request") as usage:
            self.assertEqual(codex_quota.credentials_for_image(), ("access", "selected-workspace"))
            refresh.assert_called_once_with(rec)
            usage.assert_not_called()

    def test_missing_account_skips_refresh(self):
        with patch.object(codex_quota, "_load_store", return_value={"account": {}}), \
             patch.object(codex_quota, "_refresh_locked") as refresh:
            with self.assertRaises(codex_quota.ReloginRequired):
                codex_quota.credentials_for_image()
            refresh.assert_not_called()


if __name__ == "__main__":
    try:
        unittest.main()
    finally:
        store._db.close()
