"""快取前綴比對：找出「這次請求為什麼沒吃到快取」。

服務商的快取只認完全相同的前綴（模型 → 工具清單 → 系統提示詞 → 訊息，依序），改到哪裡，那裡之後全部重算。
每次送出前，供應商插件把實際要送的內容交給 record()：算每一段的指紋，跟同一個對話上一次送的比，
找出第一個不一樣的地方。收到用量後 finish() 把結果寫進 data/logs/cache_diag.jsonl：
  - 前綴有變：寫出變在哪（換模型、工具清單、系統提示詞、第幾則訊息），以及這段期間對話有沒有壓縮、收起舊圖、清舊工具輸出
  - 前綴沒變但回報低命中：隔太久才送的寫出間隔，其餘只記原因無法判定，不直接歸因服務商
  - 附上 response ID、usage、官方 prompt_cache_diagnostics 與 input_transformations（有就記）
只存指紋、長度、計數與原因，不存對話內容。
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import time

from .config import DATA

# 這次請求屬於哪個對話、是哪一種（loop 設定，供應商插件送出前讀）
SESSION: contextvars.ContextVar[str | None] = contextvars.ContextVar("woof_cache_sid", default=None)
KIND: contextvars.ContextVar[str] = contextvars.ContextVar("woof_cache_kind", default="turn")

LOG = DATA / "logs" / "cache_diag.jsonl"
_LAST: dict[str, dict] = {}      # 對話 → 上一次主回合請求的指紋
_PENDING: dict[tuple, tuple[dict, dict]] = {}   # （對話, 種類）→ 這次請求的比對結果，等用量回來一起寫；背景壓縮和主對話會同時在送，分開記
IDLE_S = 300                     # 隔這麼久才送下一步，服務商的快取就可能過期（Claude 是 5 分鐘）
MISS_MIN_TOK = 8000              # 太短的請求不記（服務商有最低快取長度）
_OBS_KEYS = ("response_id", "response_model", "service_tier", "prompt_cache_diagnostics",
             "input_transformations", "cache_write_reported", "response_completed", "comparison_requested")


def _bare(x):
    """拿掉快取斷點標記：它每步都往後移，不影響前綴比對"""
    if isinstance(x, dict):
        return {k: _bare(v) for k, v in x.items() if k != "cache_control"}
    return [_bare(v) for v in x] if isinstance(x, list) else x


def _h(x) -> str:
    return hashlib.sha1(json.dumps(x, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def _shape(m: dict) -> dict:
    """一則訊息的輪廓：角色、欄位、圖片張數、文字長度。只拿來描述差在哪，不存內容。"""
    imgs, chars, kinds = 0, 0, []

    def walk(x):
        nonlocal imgs, chars
        if isinstance(x, dict):
            t = x.get("type")
            if t in ("image", "image_url", "input_image"):
                imgs += 1
                return
            if t:
                kinds.append(t)
            for k, v in x.items():
                if k in ("text", "content", "thinking", "reasoning_content", "output", "arguments") and isinstance(v, str):
                    chars += len(v)
                elif isinstance(v, (list, dict)):
                    walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)

    walk(m)
    return {"role": m.get("role"), "keys": sorted(k for k in m if k not in ("role",)), "imgs": imgs, "chars": chars,
            "kinds": kinds[:40]}


def _tool_names(tools) -> list[str]:
    out = []
    for t in tools or []:
        f = t.get("function") if isinstance(t, dict) else None
        out.append(str((f or t).get("name") if isinstance(f or t, dict) else t))
    return out


def _state(sid: str) -> dict:
    """對話裡會改到前綴的狀態：壓縮次數、舊圖收起線、清舊工具輸出到哪、摘要到哪。"""
    try:
        from . import store

        es = (store.get_session(sid) or {}).get("engine_state") or {}
        return {"compress": int(es.get("compress_count") or 0), "img_before": int(es.get("img_before") or 0), "img_partial": es.get("img_partial"),
                "prune": int((es.get("prune") or {}).get("through") or 0),
                "summary": int((es.get("summary") or {}).get("through") or 0)}
    except Exception:
        return {}


def _why_state(a: dict, b: dict) -> list[str]:
    out = []
    if a.get("compress") != b.get("compress") or a.get("summary") != b.get("summary"):
        out.append("壓縮")
    if a.get("img_before") != b.get("img_before") or a.get("img_partial") != b.get("img_partial"):
        out.append("收起舊圖")
    if a.get("prune") != b.get("prune"):
        out.append("清舊工具輸出")
    return out


def _diff_msg(a: dict, b: dict) -> str:
    """同一個位置的訊息，上次和這次差在哪。"""
    bits = []
    if a["role"] != b["role"]:
        bits.append(f"角色 {a['role']}→{b['role']}")
    gone = [k for k in a["keys"] if k not in b["keys"]]
    new = [k for k in b["keys"] if k not in a["keys"]]
    if gone:
        bits.append("少了欄位 " + ",".join(gone))
    if new:
        bits.append("多了欄位 " + ",".join(new))
    if a["imgs"] != b["imgs"]:
        bits.append(f"圖片 {a['imgs']}→{b['imgs']} 張")
    if a["chars"] != b["chars"]:
        bits.append(f"文字 {a['chars']}→{b['chars']} 字")
    if a["kinds"] != b["kinds"] and not bits:
        bits.append("區塊組成不同")
    return "；".join(bits) or "內容不同（長度一樣）"


def _plain(v, depth: int = 0):
    """診斷欄位只留短小的純資料，避免把對話內容或大型物件寫進日誌。"""
    if v is None or isinstance(v, (bool, int, float)):
        return v
    if isinstance(v, str):
        return v[:300]
    if depth >= 3:
        return str(v)[:160]
    if isinstance(v, dict):
        return {str(k)[:80]: _plain(x, depth + 1) for k, x in list(v.items())[:20]}
    if isinstance(v, (list, tuple)):
        return [_plain(x, depth + 1) for x in list(v)[:20]]
    return str(v)[:160]


def observe(**fields) -> None:
    """供應商收到最終回應時附上原始診斷欄位；不改變快取判定。"""
    sid = SESSION.get()
    pending = _PENDING.get((sid, KIND.get())) if sid else None
    if not pending:
        return
    res, _ = pending
    for k in _OBS_KEYS:
        v = fields.get(k)
        if v is not None and v != "" and v != {} and v != []:
            res[k] = _plain(v)


def comparison_id(model_id: str, scope) -> str | None:
    """只跟同一對話、同一授權的上個主請求比。壓縮後另起一段。"""
    sid = SESSION.get()
    prev = _LAST.get(sid) if sid and KIND.get() == "turn" else None
    if (prev and prev.get("completed_id") and prev["scope"] == scope and prev["model"] == model_id
            and prev["state"] == _state(sid)):
        return prev["completed_id"]
    return None


def record(model_id: str, system, tools, messages: list, params: dict | None = None, *, scope=None) -> dict | None:
    """送出前呼叫。回傳比對結果（也留著等 finish 寫紀錄）；不在對話裡的請求（標題、看圖等）不比。"""
    sid = SESSION.get()
    if not sid:
        return None
    try:
        kind = KIND.get()
        pending = _PENDING.pop((sid, kind), None)
        messages = [_bare(m) for m in messages]
        fp = {"model": model_id, "scope": scope, "params": _h(params or {}), "tools": _h(tools or []), "tool_names": _tool_names(tools),
              "system": _h(system), "msgs": [_h(m) for m in messages], "shapes": [_shape(m) for m in messages],
              "state": _state(sid), "at": time.time()}
        # 重送時以收到用量的上一步為準。首次失敗的指紋只供排查差異。
        prev = _LAST.get(sid) or (pending[1] if pending else None)
        res: dict = {"sid": sid, "kind": kind, "model": model_id, "n": len(messages)}
        if prev is None:
            res["where"] = "first"
        elif prev["model"] != fp["model"]:
            res["where"], res["detail"] = "model", f"{prev['model']}→{fp['model']}"
        elif prev["scope"] != scope:
            res["where"], res["detail"] = "params", "連線或授權已切換"
        elif prev["tools"] != fp["tools"]:
            a, b = prev["tool_names"], fp["tool_names"]
            add, rm = [x for x in b if x not in a], [x for x in a if x not in b]
            d = []
            if add:
                d.append("多了 " + ",".join(add))
            if rm:
                d.append("少了 " + ",".join(rm))
            if not d:
                d.append("順序或說明變了")
            res["where"], res["detail"] = "tools", "；".join(d)
        elif prev["system"] != fp["system"]:
            res["where"] = "system"
        elif prev["params"] != fp["params"]:
            res["where"], res["detail"] = "params", "思考強度或請求參數變了"
        else:
            pm, cm = prev["msgs"], fp["msgs"]
            i = next((k for k in range(min(len(pm), len(cm))) if pm[k] != cm[k]), None)
            if i is None and len(cm) < len(pm):
                i = len(cm)
            if i is None:
                res["where"] = "ok"
            elif (i >= len(pm) - 1 and i < len(cm)) or (kind == "compact" and i >= len(cm) - 1):
                # 只改到上一次請求的最後一則（例如便條拿掉、插話併進同一則）：快取找得到前一個斷點，影響很小
                res["where"], res["idx"] = "tail", i
            else:
                res["where"], res["idx"] = "messages", i
                res["detail"] = (_diff_msg(prev["shapes"][i], fp["shapes"][i]) if i < len(cm)
                                 else f"訊息變少 {len(pm)}→{len(cm)} 則")
                res["of"] = len(pm)
        why = _why_state(prev["state"], fp["state"]) if prev else []
        if why:
            res["because"] = why
        if prev:
            res["gap_s"] = round(fp["at"] - prev["at"], 1)
        if kind == "turn" and prev and res["where"] == "ok" and not why:
            fp["baseline"] = prev.get("input")
        _PENDING[(sid, kind)] = res, fp
        return res
    except Exception:
        return None


def finish(sid: str, input_tokens, cache_read, cache_write=None) -> dict | None:
    """總命中用本次輸入當分母；上次輸入原樣保留時才估算其中重用了多少。"""
    kind = KIND.get()
    pending = _PENDING.pop((sid, kind), None)
    if not pending:
        return None
    res, fp = pending
    stats = {}
    try:
        inp = int(input_tokens or 0)
        hit = int(cache_read) if cache_read is not None else None
        valid = hit is not None and 0 <= hit <= inp and inp > 0
        old = fp.pop("baseline", None)
        if kind == "turn":
            if valid:
                fp["input"] = inp
            if res.get("response_completed") and res.get("response_id"):
                fp["completed_id"] = res["response_id"]
            _LAST[sid] = fp
        if valid and old and inp >= old:
            stats.update(previous=old, added=inp - old, reused=min(old, hit), missed=max(0, old - hit))
        if res.get("comparison_requested"):
            diag = res.get("prompt_cache_diagnostics") or {}
            if isinstance(diag, dict) and diag.get("type") in ("cache_hit", "cache_miss", "unavailable", "comparison_response_not_found"):
                stats["official"] = diag["type"]
                n = diag.get("cache_missed_tokens")
                if diag["type"] == "cache_miss" and type(n) is int and n >= 0:
                    stats["official_missed"] = n
                reason = diag.get("reason")
                if isinstance(reason, str) and reason in ("model_changed", "prompt_cache_key_changed", "tools_changed",
                        "text_format_changed", "reasoning_effort_changed", "verbosity_changed", "context_compacted",
                        "input_changed", "service_tier_changed"):
                    stats["official_reason"] = reason
        if stats:
            res["reuse"] = stats
        res["in"], res["cache"] = inp, hit
        if cache_write is not None:
            res["cache_write"] = int(cache_write or 0)
        _log(res, inp, hit, stats.get("previous"))
    except Exception:
        pass
    return stats or None


def _log(res, inp, hit, old):
    changed = res["where"] in ("model", "tools", "system", "params", "messages")
    base = old or inp
    missed = (res["where"] in ("ok", "tail") and base >= MISS_MIN_TOK and hit is not None
              and 0 <= hit < base * 0.5)
    if missed:
        res["where"] = "low_hit"
        res["hit_pct"] = round(hit * 100.0 / inp, 1)
        gap = res.get("gap_s") or 0
        res["detail"] = (f"距離上一步 {gap / 60:.0f} 分鐘，快取可能已經過期" if gap > IDLE_S
                         else "回報命中低，單靠用量無法判斷原因")
    traced = any(k in res for k in _OBS_KEYS)
    if not (changed or missed or traced):
        return
    res["result"] = "changed" if changed else "low_hit" if missed else ("hit" if hit else "reported")
    res["ts"] = round(time.time(), 1)
    LOG.parent.mkdir(parents=True, exist_ok=True)
    if LOG.exists() and LOG.stat().st_size > 2_000_000:
        LOG.write_text("\n".join(LOG.read_text(encoding="utf-8").splitlines()[-2000:]) + "\n", encoding="utf-8")
    with LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps(res, ensure_ascii=False) + "\n")


def forget(sid: str) -> None:
    _LAST.pop(sid, None)
    for k in [k for k in _PENDING if k[0] == sid]:
        _PENDING.pop(k, None)
