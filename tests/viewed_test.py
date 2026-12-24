"""模型看過的圖：只留一份、每個對話有上限、還在上下文裡的不刪、你貼的不動。"""
import asyncio
import sys
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image

from woof import config, server, store, uploads, viewed
from woof.agent import loop


def picture(color=(200, 30, 30)) -> Path:
    uploads.DIR.mkdir(parents=True, exist_ok=True)
    p = uploads.DIR / f"{uuid.uuid4().hex[:12]}.png"
    Image.new("RGB", (64, 48), color).save(p)
    return p


class Viewed(unittest.TestCase):
    def setUp(self):
        self.sid = store.create_session("m", "high", "看圖")["id"]
        self.addCleanup(store.delete_session, self.sid)

    def result(self, *images, output="圖片已放進你的上下文。"):
        return store.add_message(self.sid, "tool", [{"type": "tool_result", "id": "c", "name": "vision_analyze",
                                                      "output": output, "images": list(images)}])

    def shot(self, name: str, size: int = 1000) -> Path:
        d = viewed.SNAP / self.sid
        d.mkdir(parents=True, exist_ok=True)
        p = d / name
        p.write_bytes(b"x" * size)
        return p

    def block(self, p: Path) -> dict:
        return {"type": "image", "path": p.as_posix(), "snap": p.as_posix(), "media_type": "image/png"}

    def mid(self) -> int:
        return int(store.get_messages(self.sid)[-1]["id"])

    def test_new_image_kept_once(self):
        p = picture()
        b = viewed.settle(loop.snapshot_image({"type": "image", "path": str(p), "media_type": "image/png", "temp": True}, self.sid))
        self.assertFalse(p.exists())
        self.assertEqual(b["path"], b["snap"])
        self.assertNotIn("temp", b)
        self.assertTrue(Path(b["path"]).is_file())

    def test_other_tools_original_untouched(self):
        p = picture()
        b = viewed.settle(loop.snapshot_image({"type": "image", "path": str(p), "media_type": "image/png"}, self.sid))
        self.assertTrue(p.is_file())
        self.assertEqual(b["path"], str(p))

    def test_old_copies_removed_without_changing_request(self):
        twice, pasted, quoted = picture(), picture((1, 2, 3)), picture((9, 9, 9))
        blocks = [loop.snapshot_image({"type": "image", "path": str(p), "media_type": "image/png"}, self.sid) for p in (twice, pasted, quoted)]
        store.add_message(self.sid, "user", [{"type": "image", "path": str(pasted)}])
        self.result(*blocks)
        store.add_message(self.sid, "assistant", [{"type": "text", "text": f"MEDIA:{quoted}"}])

        def sent():
            loop._IMG_CACHE.clear()
            ms = loop.trim_images(self.sid, loop.history(self.sid))
            return [(m["role"], m["content"]) for m in ms], [loop.load_image_b64(i) for m in ms for i in loop._pictures(m)]

        before = sent()
        self.assertEqual(viewed.dedupe()[0], 1)
        self.assertFalse(twice.exists())
        self.assertTrue(pasted.is_file() and quoted.is_file())
        self.assertEqual(sent(), before)
        self.assertEqual(viewed.stand_in(twice), Path(blocks[0]["snap"]))
        r = asyncio.run(server.get_file(str(twice)))
        self.assertEqual(Path(r.path), Path(blocks[0]["snap"]))
        self.assertIsNone(viewed.stand_in(uploads.DIR / "ffffffffffff.png"))

    def test_cap_removes_oldest_and_keeps_context(self):
        a, b, c, d = (self.shot(f"{n}.png") for n in "abcd")
        self.result(self.block(a))
        self.result(self.block(b))
        self.result(self.block(c))
        through = self.mid()
        self.result(self.block(d), self.block(a))   # a 又看了一次：還在上下文裡
        store.update_session(self.sid, engine_state={"summary": {"through": through, "text": "摘要"}})
        self.assertEqual(viewed.trim(0), (0, 0))
        self.assertEqual(viewed.trim(4000), (0, 0))
        self.assertEqual(viewed.trim(3000), (1, 1000))
        self.assertEqual([p.exists() for p in (a, b, c, d)], [True, False, True, True])
        viewed.trim(1)
        self.assertEqual([p.exists() for p in (a, b, c, d)], [True, False, False, True])

    def test_not_compacted_keeps_all(self):
        a = self.shot("a.png")
        self.result(self.block(a))
        self.assertEqual(viewed.trim(1), (0, 0))
        self.assertTrue(a.is_file())

    def test_fork_still_using_it(self):
        a = self.shot("a.png")
        self.result(self.block(a))
        fork = store.create_session("m", "high", "分支")["id"]
        self.addCleanup(store.delete_session, fork)
        store.add_message(fork, "tool", store.get_messages(self.sid)[-1]["content"])
        store.update_session(self.sid, engine_state={"summary": {"through": self.mid(), "text": "摘要"}})
        self.assertEqual(viewed.trim(1), (0, 0))
        self.assertTrue(a.is_file())

    def test_setting(self):
        self.assertEqual([viewed.clean_cap(v) for v in ("2", "0", "0.5", "", None, -1, "nan")], [2, 0, 0.5, 2, 2, 0, 2])


if __name__ == "__main__":
    unittest.main()
