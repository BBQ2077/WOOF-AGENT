"""請求裡有圖、服務商回看不出原因的錯：圖片轉成文字重送一次，成功才記住不能看圖。不連網。"""
import asyncio
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("WOOF_DATA", tempfile.mkdtemp(prefix="woof_test_"))
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import openai  # noqa: E402


def _plugin():
    spec = importlib.util.spec_from_file_location("oa_plugin_img", ROOT / "plugins" / "openai_compat" / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _err(text, code=404):
    return openai.NotFoundError(text, response=httpx.Response(code, request=httpx.Request("POST", "http://x/v1")), body=None)


class ImageRetry(unittest.TestCase):
    def setUp(self):
        self.mod = _plugin()
        entry = types.SimpleNamespace(key="k")
        pool = types.SimpleNamespace(name="p", entries=[entry], get=lambda: entry, mark=lambda *a, **k: None)
        self.prov = self.mod.OpenAICompat(types.SimpleNamespace(settings={}, keys=lambda *a: pool))
        self.calls = []

        async def describe(woof, messages):
            return [{**m, "content": [b for b in m["content"] if b.get("type") != "image"] + [{"type": "text", "text": "[圖]"}]}
                    if m["role"] == "user" else m for m in messages]

        self.patches = [mock.patch.object(self.mod, "_describe_images", describe),
                        mock.patch.object(self.mod.caps, "learned", return_value={}),
                        mock.patch.object(self.mod.caps, "learn")]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)
        self.learn = self.mod.caps.learn

    def _run(self, fail_with_image, fail_without=None, **extra):
        async def once(key, model, system, messages, tools, effort):
            img = self.mod._has_image(messages)
            self.calls.append(img)
            if img:
                raise fail_with_image
            if fail_without:
                raise fail_without
            yield {"type": "text", "text": "ok"}

        self.prov._once = once
        model = {"id": "od:hy", "label": "hy", "model": "hy", "vision": True, **extra}
        msgs = [{"role": "user", "content": [{"type": "text", "text": "看"}, {"type": "image", "path": "a.png"}]}]

        async def go():
            return [ev async for ev in self.prov.stream(model, "sys", msgs, [], None)]

        return asyncio.run(go())

    def test_generic_404_with_image_retries_and_learns(self):
        evs = self._run(_err("[code=upstream_error] The request could not be completed."))
        self.assertEqual(self.calls, [True, False])
        self.assertEqual(evs[-1], {"type": "text", "text": "ok"})
        self.assertEqual(sum(e["type"] == "notice" for e in evs), 2)
        kw = self.learn.call_args.kwargs
        self.assertTrue(kw["no_vision"])
        self.assertTrue(kw["no_vision_why"].startswith("404："), kw)

    def test_retry_also_fails_raises_and_does_not_learn(self):
        with self.assertRaises(Exception):
            self._run(_err("[code=upstream_error] x"), fail_without=_err("[code=upstream_error] y"))
        self.assertEqual(self.calls, [True, False])
        self.learn.assert_not_called()

    def test_manual_vision_on_retries_without_learning(self):
        evs = self._run(_err("[code=upstream_error] x"), vision_mode="on")
        self.assertEqual(self.calls, [True, False])
        self.assertEqual(evs[-1]["text"], "ok")
        self.learn.assert_not_called()

    def test_model_unavailable_is_not_treated_as_image(self):
        with self.assertRaises(RuntimeError):
            self._run(_err("model not found"))
        self.assertEqual(self.calls, [True])
        self.learn.assert_not_called()

    def test_clear_image_reject_still_learns_directly(self):
        evs = self._run(_err("The model does not support image input.", 400))
        self.assertEqual(self.calls, [True, False])
        self.assertEqual(evs[-1]["text"], "ok")
        self.assertTrue(self.learn.call_args.kwargs["no_vision_why"].startswith("400："))


class VisionRoute(unittest.TestCase):
    """「模型用途 → 看圖」兩種用法：主模型優先（預設）／一律用看圖模型"""

    def setUp(self):
        from woof.agent import loop
        from woof.loader import REG
        self.loop, self.REG = loop, REG
        spec = importlib.util.spec_from_file_location("vis_plugin_route", ROOT / "plugins" / "vision" / "__init__.py")
        self.V = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.V)
        self.main = {"id": "od:main", "label": "main", "provider": "openai_compat", "vision": True}
        for p in (mock.patch.object(REG, "model_cfg", lambda mid: dict(self.main) if mid == "od:main" else None),
                  mock.patch.object(self.V, "caps", types.SimpleNamespace(down=lambda *_: False), create=True)):
            p.start()
            self.addCleanup(p.stop)

    def _cfg(self, **c):
        p = mock.patch.object(self.REG, "config", c)
        p.start()
        self.addCleanup(p.stop)

    def test_route_values(self):
        self._cfg()
        self.assertEqual(self.loop.vision_route(), "native")
        self._cfg(aux={"vision": "cc:ds"})
        self.assertEqual(self.loop.vision_route(), "native")
        self._cfg(aux={"vision": "cc:ds"}, vision_route="aux")
        self.assertEqual(self.loop.vision_route(), "aux")
        self._cfg(aux={}, vision_route="aux")   # 沒選看圖模型：一定是主模型自己看
        self.assertEqual(self.loop.vision_route(), "native")

    def test_main_model_sees_tool_images_even_with_vision_model_chosen(self):
        self._cfg(aux={"vision": "cc:ds"})
        self.assertEqual((self.V._native_model(None, self.main) or {}).get("id"), "od:main")
        self._cfg(aux={"vision": "cc:ds"}, vision_route="aux")
        self.assertIsNone(self.V._native_model(None, self.main))

    def test_describe_images_turns_pasted_and_tool_images_into_text(self):
        self.loop._DESC_CACHE.clear()
        seen = []

        async def complete(vm, system, msgs, *a, **k):
            seen.append(vm["id"])
            return "紅色圓形"

        msgs = [{"role": "user", "content": [{"type": "text", "text": "看"}, {"type": "image", "path": "a.png"}]},
                {"role": "tool", "content": [{"type": "tool_result", "id": "t1", "output": "截圖",
                                              "images": [{"type": "image", "path": "b.png"}]}]}]
        self.assertTrue(self.loop.has_images(msgs))
        with mock.patch.object(self.loop, "complete", complete), \
                mock.patch.object(self.loop, "vision_chain", lambda _m: [{"id": "cc:ds", "vision": True}]):
            out = asyncio.run(self.loop.describe_images(msgs))
        self.assertFalse(self.loop.has_images(out))
        self.assertEqual(seen, ["cc:ds", "cc:ds"])
        self.assertIn("紅色圓形", out[0]["content"][1]["text"])
        self.assertIn("紅色圓形", out[1]["content"][0]["output"])


if __name__ == "__main__":
    unittest.main()
