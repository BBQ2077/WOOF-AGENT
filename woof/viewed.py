"""模型看過的圖（data/imgsnap/<對話>/）：每張只留一份，每個對話有容量上限。

- 看圖工具產生的圖交給模型時會存成「送出的那份」，工具自己的暫存檔用完就刪；舊對話留下的雙份由 dedupe 收掉。
- 一個對話超過上限（設定 → 一般 → 看過的圖上限，預設 2 GB，0＝不限）就從最久沒用到的開始刪。
- 還在上下文裡的圖不刪（刪了送出的內容會變，快取整段重算），所以上下文裡的圖比上限還多時會暫時超過。
- 使用者貼的圖（data/uploads）和生成的圖（data/media）不歸這裡管。
開程式時整理一次，之後每 6 小時一次。
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from .config import DATA, load_config

SNAP = DATA / "imgsnap"
CAP_GB = 2.0
_found: dict[str, str] = {}   # 刪掉的暫存檔名 → 送出的那份


def clean_cap(v) -> float:
    try:
        n = float(v)
    except (TypeError, ValueError):
        return CAP_GB
    return round(min(1000.0, max(0.0, n)), 2) if n == n else CAP_GB


def cap_gb() -> float:
    return clean_cap(load_config().get("image_cap_gb", CAP_GB))


def _rows(where: str, *args) -> list[tuple]:
    from . import store

    return [(r["session_id"], int(r["id"]), r["role"], r["content"] or "") for r in store._db.execute(
        f"SELECT session_id, id, role, content FROM messages WHERE {where} ORDER BY id", args).fetchall()]


def _blocks(content: str) -> list[dict]:
    try:
        v = json.loads(content)
    except ValueError:
        return []
    return [b for b in v if isinstance(b, dict)] if isinstance(v, list) else []


def _pics(blocks: list[dict]) -> list[dict]:
    return [i for b in blocks if b.get("type") == "tool_result" for i in b.get("images") or [] if isinstance(i, dict)]


def settle(block: dict) -> dict:
    """工具結果的圖存好「送出的那份」之後：工具標了 temp 的暫存檔刪掉，位置改指向留下的那份。"""
    if not block.get("temp"):
        return block
    out = {k: v for k, v in block.items() if k != "temp"}
    snap = out.get("snap")
    if snap and Path(snap) != Path(out["path"]) and Path(snap).is_file():
        try:
            Path(out["path"]).unlink(missing_ok=True)
        except OSError:
            return out
        out["path"] = snap
    return out


def stand_in(path: Path) -> Path | None:
    """data/uploads 裡已經收掉的看圖暫存檔：找出留下的那份。不是這種檔、或那份也清掉了就回 None。"""
    from . import uploads

    if path.parent != uploads.DIR or path.is_file():
        return None
    if path.name not in _found:
        for _, _, _, content in _rows("role='tool' AND content LIKE ?", f"%{path.name}%"):
            for i in _pics(_blocks(content)):
                if i.get("snap") and Path(str(i.get("path"))).name == path.name:
                    _found[path.name] = i["snap"]
    p = Path(_found.get(path.name) or "")
    return p if _found.get(path.name) and p.is_file() else None


def spare() -> list[Path]:
    """data/uploads 裡多出來的那份：只有工具結果的圖用到，而且「送出的那份」還在。別處有提到的都留著。"""
    from . import uploads

    extra: set[str] = set()
    keep: set[str] = set()
    for _, _, role, content in _rows("content LIKE '%uploads%'"):
        blocks = _blocks(content)
        if role != "tool" or not blocks:
            keep |= uploads.names_in(content)
            continue
        for i in _pics(blocks):
            p, snap = Path(str(i.get("path") or "")), i.get("snap")
            if p.parent == uploads.DIR and snap and Path(snap) != p and Path(snap).is_file():
                extra.add(f"uploads/{p.name}")
            else:
                keep |= uploads.names_in(str(i.get("path") or ""))
        rest = [{k: v for k, v in b.items() if k != "images"} for b in blocks]
        keep |= uploads.names_in(json.dumps(rest, ensure_ascii=False))
    return [p for k in extra - keep if (p := uploads.DIR / k.split("/", 1)[1]).is_file()]


def _drop(paths) -> tuple[int, int]:
    n = size = 0
    for p in paths:
        try:
            s = p.stat().st_size
            p.unlink()
        except OSError:
            continue
        n += 1
        size += s
    return n, size


def dedupe() -> tuple[int, int]:
    return _drop(spare())


def sizes() -> dict[str, int]:
    """每個對話看過的圖佔多少。"""
    out = {}
    for d in SNAP.iterdir() if SNAP.is_dir() else []:
        if d.is_dir():
            n = 0
            for p in d.iterdir():
                try:
                    n += p.stat().st_size
                except OSError:
                    pass
            out[d.name] = n
    return out


def _usage() -> tuple[dict[str, int], set[str]]:
    """（每張圖最後一次出現在哪則訊息, 還在任何一個對話上下文裡的圖）。分支對話跟原對話共用同一份檔，要一起看。"""
    from . import store

    last: dict[str, int] = {}
    live: set[str] = set()
    marks: dict[str, tuple[int, set[int]]] = {}
    for sid, mid, _, content in _rows("role='tool' AND content LIKE '%imgsnap%'"):
        if sid not in marks:
            s = ((store.get_session(sid) or {}).get("engine_state") or {}).get("summary") or {}
            marks[sid] = (int(s.get("through") or 0), {int(i) for i in s.get("kept") or []})
        through, kept = marks[sid]
        for i in _pics(_blocks(content)):
            if i.get("snap"):
                key = Path(i["snap"]).name
                last[key] = max(mid, last.get(key, 0))
                if mid > through or mid in kept:
                    live.add(key)
    return last, live


def trim(cap: int | None = None) -> tuple[int, int]:
    """超過上限的對話從最久沒用到的圖開始刪，回 (張數, bytes)。cap 用 bytes，None＝照設定，0＝不限。"""
    cap = int(cap_gb() * 1024 ** 3) if cap is None else cap
    over = {sid: n for sid, n in sizes().items() if cap and n > cap}
    if not over:
        return 0, 0
    last, live = _usage()
    fresh = time.time() - 24 * 3600   # 剛存、還沒寫進訊息的不動
    count = size = 0
    for sid, total in over.items():
        files = []
        for p in (SNAP / sid).iterdir():
            try:
                st = p.stat()
            except OSError:
                continue
            if p.name in live or (p.name not in last and st.st_mtime > fresh):
                continue
            files.append((last.get(p.name, 0), st.st_mtime, p, st.st_size))
        for _, _, p, s in sorted(files, key=lambda x: x[:2]):
            if total <= cap:
                break
            if _drop([p])[0]:
                total -= s
                count += 1
                size += s
    return count, size


def tidy() -> dict:
    a, b = dedupe(), trim()
    return {"dup": a[0], "dup_bytes": a[1], "old": b[0], "old_bytes": b[1]}
