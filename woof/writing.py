"""模型正在寫工具參數（例如整份檔案）時，畫面上不會有字：記下在寫哪個工具、哪個檔、寫了多少，給畫面顯示。
寫到一半被插話或停止時，已經寫出來的內容存成草稿，不直接寫進目標檔（半份會蓋壞原本的檔）。
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path

from .config import DATA

DRAFTS = DATA / "spill" / "draft"   # 放 7 天，由 woof.retention 刪
DRAFT_MIN = 200                     # 比這短的重寫也很快，不留
_PATH = re.compile(r'"path"\s*:\s*("(?:[^"\\]|\\.)*")')


class Writing:
    def __init__(self) -> None:
        self.key, self.now, self._head = None, None, ""
        self.calls: dict = {}   # 第幾個工具 →｛name, raw｝，raw 是目前收到的參數原文

    def feed(self, key, name: str, piece: str = "") -> bool:
        """key＝第幾個工具（服務商給的編號）。換到新工具、剛知道檔名時回 True：要馬上告訴畫面，不等下一次心跳。"""
        new = self.now is None or key != self.key
        if new:
            self.key, self._head = key, ""
            self.now = {"n": (self.now or {"n": 0})["n"] + 1, "name": name or "", "path": "", "chars": 0}
        w = self.now
        w["name"] = name or w["name"]
        c = self.calls.setdefault(key, {"name": "", "raw": []})
        c["name"] = w["name"]
        c["raw"].append(piece)
        w["chars"] += len(piece)
        if piece and not w["path"] and len(self._head) < 2000:   # 檔名都在最前面，不用一直找
            self._head += piece[:2000]
            if m := _PATH.search(self._head):
                try:
                    w["path"] = json.loads(m[1])
                except ValueError:
                    pass
                return bool(w["path"]) or new
        return new

    def event(self) -> dict:
        return {"type": "alive", "writing": dict(self.now), "writer": self} if self.now else {"type": "alive"}

    def save(self, session_id: str) -> list[dict]:
        """把還沒執行的長內容存成草稿，回傳［{name, target, draft, chars, done, tail}］。"""
        out = []
        for i, c in enumerate(self.calls.values(), 1):
            args, done = partial_args("".join(c["raw"]))
            texts = [v for k, v in args.items() if isinstance(v, str) and k not in ("path", "old_string")]
            text = max(texts, key=len, default="")
            if len(text) < DRAFT_MIN:
                continue
            target = args.get("path") if isinstance(args.get("path"), str) else ""
            base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", re.split(r"[\\/]", target)[-1])[-80:] or f"{c['name'] or '內容'}.txt"
            f = DRAFTS / session_id / f"{time.strftime('%m%d-%H%M%S')}-{i}-{base}"
            try:
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(text, encoding="utf-8", errors="replace", newline="")
            except OSError:
                continue
            out.append({"name": c["name"], "target": target, "draft": f.as_posix(), "chars": len(text), "done": done, "tail": text[-200:]})
        return out


def partial_args(raw: str) -> tuple[dict, bool]:
    """工具參數的 JSON 可能只收到一半：回傳（讀得出來的欄位, 是不是完整的）。最後一個字串寫到哪就留到哪。"""
    dec, ws = json.JSONDecoder(strict=False), re.compile(r"[\s,]*")
    try:
        v = dec.decode(raw)
        return (v, True) if isinstance(v, dict) else ({}, True)
    except ValueError:
        pass
    out: dict = {}
    i = raw.find("{") + 1
    while i:
        try:
            key, i = dec.raw_decode(raw, ws.match(raw, i).end())
            i = ws.match(raw, raw.index(":", i) + 1).end()
        except ValueError:
            break
        try:
            out[key], i = dec.raw_decode(raw, i)
        except ValueError:
            if raw[i:i + 1] == '"':
                for cut in range(7):   # 剛好斷在跳脫字元中間（\\n、\\u4e2d）：退到讀得通的地方
                    try:
                        s = dec.decode(raw[i:len(raw) - cut] + '"')
                    except ValueError:
                        continue
                    out[key] = s[:-1] if s and "\ud800" <= s[-1] <= "\udbff" else s
                    break
            break
    return out, False


def lines(drafts: list[dict]) -> str:
    return "\n".join(f"- {d['name']}{' → ' + d['target'] if d['target'] else ''}：{'已寫完' if d['done'] else '寫到一半'}，"
                     f"{d['chars']:,} 字，草稿 {d['draft']}" for d in drafts)
