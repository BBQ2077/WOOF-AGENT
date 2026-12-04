"""模型的輸出上限、本機伺服器實際開的上下文：照服務商 API 回報的數字。

- 雲端：查一次 /models，找到這個模型的輸出上限（各家欄位名稱不同），記在 caps（learned.max_out）。
- 本機 llama.cpp（含 GGUFRun）：查 /props，記下實際開的上下文（learned.srv_ctx）；
  伺服器沒設 -n（n_predict = -1）＝沒有輸出上限，記成 max_out = -1，送出時不帶 max_tokens。
查不到就什麼都不記，送出時照插件設定（預設 32000）。模型設定裡填了輸出上限一律照填的。
"""
from __future__ import annotations

import ipaddress
import time
from urllib.parse import urlsplit

from woof import caps

LOCAL_TTL = 300         # 本機：伺服器可能換了上下文重開，送出前距離上次查超過 5 分鐘才再查
CLOUD_TTL = 86400       # 雲端：一天查一次
_seen: dict[str, float] = {}

OUT_FIELDS = (("max_output_tokens",), ("max_completion_tokens",), ("output_token_limit",), ("max_tokens",),
              ("limit", "output"), ("top_provider", "max_completion_tokens"), ("metadata", "output_budget"))
CTX_FIELDS = (("context_length",), ("context_window",), ("max_context_window",), ("max_model_len",),
              ("limit", "context"), ("top_provider", "context_length"), ("metadata", "context_limit"))


def is_local(base_url: str) -> bool:
    host = (urlsplit(base_url or "").hostname or "").lower()
    if host in ("localhost", "host.docker.internal") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def _dig(it: dict, fields) -> int:
    for path in fields:
        v = it
        for k in path:
            v = v.get(k) if isinstance(v, dict) else None
        try:
            n = int(v or 0)
        except (TypeError, ValueError):
            n = 0
        if n > 0:
            return n
    return 0


def out_of(it: dict) -> int:
    return _dig(it, OUT_FIELDS)


def ctx_of(it: dict) -> int:
    return _dig(it, CTX_FIELDS)


def from_props(d: dict) -> dict:
    """llama.cpp /props → {srv_ctx, max_out}；不是 llama.cpp 的回應回 {}。"""
    g = d.get("default_generation_settings") if isinstance(d, dict) else None
    if not isinstance(g, dict):
        return {}
    n_ctx = int(g.get("n_ctx") or d.get("n_ctx") or 0)
    if n_ctx <= 0:
        return {}
    p = g.get("params") if isinstance(g.get("params"), dict) else g
    try:
        n_pred = int(p.get("n_predict", g.get("n_predict", -1)))
    except (TypeError, ValueError):
        n_pred = -1
    return {"srv_ctx": n_ctx, "max_out": n_pred if n_pred > 0 else -1}


def from_models(d, name: str) -> dict:
    """/models 清單裡找這個模型 → {max_out, api_ctx}（有回報才有）。"""
    items = d.get("data") or d.get("models") if isinstance(d, dict) else d
    for it in items or []:
        if not isinstance(it, dict):
            continue
        if name in (it.get("id"), it.get("name"), it.get("model")):
            got = {}
            if out_of(it):
                got["max_out"] = out_of(it)
            if ctx_of(it):
                got["api_ctx"] = ctx_of(it)
            return got
    return {}


async def refresh(model: dict, key: str | None) -> None:
    """送出前呼叫：到時間才查，失敗不影響送出。"""
    import httpx

    base = (model.get("base_url") or "").rstrip("/")
    mid = model.get("id")
    if not base or not mid:
        return
    local = is_local(base)
    now = time.time()
    if now - _seen.get(mid, 0) < (LOCAL_TTL if local else CLOUD_TTL):
        return
    if not local:
        _seen[mid] = now
    name = model.get("model") or mid
    try:
        async with httpx.AsyncClient(timeout=5 if local else 15, follow_redirects=True) as c:
            got: dict = {}
            if local:
                root = base[:-3] if base.endswith("/v1") else base
                r = await c.get(root + "/props")
                _seen[mid] = now   # 本機有連上才算查過：WOOF 先開、伺服器後開時，第一次送出會再查
                if r.status_code == 200:
                    got = from_props(r.json())
            if not got:
                h = {"Authorization": "Bearer " + key} if key else {}
                r = await c.get(base + "/models", headers=h)
                if r.status_code == 200:
                    got = from_models(r.json(), name)
    except Exception:
        return
    old = caps.learned(mid)
    if got and any(old.get(k) != v for k, v in got.items()):
        caps.learn(mid, **got)


async def refresh_local_all(models: list[dict]) -> None:
    """WOOF 啟動時把本機端點的模型都查一次（伺服器沒開就略過）。"""
    for m in models:
        if m.get("enabled") is not False and is_local(str(m.get("base_url") or "")):
            await refresh(m, None)


def forget_seen(model_id: str | None = None) -> None:
    """下次送出前重查（伺服器回上下文超過時用）。"""
    if model_id is None:
        _seen.clear()
    else:
        _seen.pop(model_id, None)


def max_tokens_for(model: dict, fallback: int, est_input: int = 0) -> int | None:
    """這次要送的輸出上限；None＝不送。
    模型設定填了就照填的；伺服器回報沒有上限就不送；回報了就用回報的；都沒有就用插件設定（預設 32000）。
    雲端回報的上限加上這次輸入超過上下文時縮到放得下（有的服務商兩者相加超過上下文會拒收）。"""
    if model.get("max_tokens"):
        return int(model["max_tokens"])
    got = caps.learned(model.get("id") or "")
    mo = int(got.get("max_out") or 0)
    if mo == -1:
        return None
    if mo <= 0:
        return int(fallback or 32000)
    ctx = int(got.get("api_ctx") or 0)
    if ctx and est_input and mo + est_input > ctx:
        mo = max(ctx - est_input - 1024, min(mo, int(fallback or 32000)), 1024)
    return mo
