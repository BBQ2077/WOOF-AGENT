"""各家剩餘額度查詢（只讀端點，不呼叫模型、不花錢）。

支援：DeepSeek（餘額）、OpenRouter（金鑰額度）、CommandCode（訂閱的 5 小時／每週／每月用量）、
OpenCode Go（訂閱的 5 小時／每週／每月用量；和 Zen 共用同一把 key，Zen 餘額沒有查詢端點）、
Ollama Cloud（方案額度與加購）、Vercel AI Gateway（餘額與 Token Pass）、Tavily（用量）、Firecrawl（點數）。
沒有餘額端點的商（NVIDIA NIM 等）回傳 supported=False；沒訂閱、已過期又沒剩額度的回傳 gone=True。兩種畫面都不顯示。
結果快取 120 秒，避免每次開面板都打一次。
"""
from __future__ import annotations

import asyncio
import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta

from woof import keypool

CACHE_TTL = 120
_cache: dict[str, tuple[float, str, dict]] = {}   # 池名 → (時間, 用哪把 key 查的, 結果)

# 依 key_pool 名稱對應查詢函式
TOOLS = {"tavily": "Tavily", "firecrawl": "Firecrawl"}   # 不是模型商、但查得到額度的工具


class HTTPFail(RuntimeError):
    def __init__(self, code: int, body: str) -> None:
        super().__init__(f"HTTP {code}")
        self.code, self.body = code, body


def _get(url: str, key: str, timeout: float = 15) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json",
                                               "User-Agent": "WOOF"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        try:
            body = e.read().decode("utf-8", "replace")[:1000]
        except OSError:
            body = ""
        raise HTTPFail(e.code, body) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise RuntimeError(f"連線失敗：{getattr(e, 'reason', e)}") from None


def _money(v) -> str:
    try:
        return f"{float(v):,.2f}"
    except (TypeError, ValueError):
        return str(v)


def _amount(v) -> str:
    """金額字串；負數代表欠費（DeepSeek 會回負的餘額）。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return str(v)
    return f"欠費 {abs(f):,.2f}" if f < -1e-9 else f"{f:,.2f}"


def _fetch_deepseek(key: str) -> dict:
    d = _get("https://api.deepseek.com/user/balance", key)
    items = []
    for b in d.get("balance_infos") or []:
        cur = b.get("currency", "")
        total = b.get("total_balance")
        # 這個幣別完全沒有金額就不列（DeepSeek 只有 CNY 帳戶時仍會回 USD 0）
        if all(float(b.get(k) or 0) == 0 for k in ("total_balance", "granted_balance", "topped_up_balance")):
            continue
        items.append({"label": f"餘額（{cur}）", "value": _amount(total), "unit": cur})
        if float(b.get("granted_balance") or 0) != 0:
            items.append({"label": "贈送餘額", "value": _amount(b.get("granted_balance")), "unit": cur})
        if float(b.get("topped_up_balance") or 0) != 0:
            items.append({"label": "儲值餘額", "value": _amount(b.get("topped_up_balance")), "unit": cur})
    if not items:
        items.append({"label": "餘額", "value": "0.00", "unit": ""})
    return {"items": items, "available": d.get("is_available")}


def _fetch_openrouter(key: str) -> dict:
    d = (_get("https://openrouter.ai/api/v1/key", key).get("data") or {})
    items = []
    limit = d.get("limit")
    rem = d.get("limit_remaining")
    if limit is not None:
        items.append({"label": "金鑰額度", "value": f"剩 {_money(rem)} / {_money(limit)}", "unit": "USD",
                      "pct": None if not limit else max(0.0, min(100.0, (1 - float(rem or 0) / float(limit)) * 100))})
    else:
        items.append({"label": "金鑰額度", "value": "無上限", "unit": ""})
    items.append({"label": "本月已用", "value": _money(d.get("usage_monthly", d.get("usage"))), "unit": "USD"})
    items.append({"label": "今天已用", "value": _money(d.get("usage_daily")), "unit": "USD"})
    if d.get("is_free_tier"):
        items.append({"label": "免費層", "value": "是", "unit": ""})
    return {"items": items}


def _pct(used, cap) -> float | None:
    try:
        return max(0.0, min(100.0, float(used) / float(cap) * 100)) if float(cap) > 0 else None
    except (TypeError, ValueError):
        return None


def _num(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def _past(when) -> bool:
    """這個時間（ISO 字串或毫秒）已經過了；看不懂就當作還沒過。"""
    try:
        t = float(when) / 1000 if isinstance(when, (int, float)) else datetime.fromisoformat(str(when).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return False
    return t < time.time()


def _fetch_commandcode(key: str) -> dict:
    """CommandCode 訂閱用量：它自己的 CLI 指令 /usage 用的 /alpha 端點（API key 就能查，只讀）。"""
    base = "https://api.commandcode.ai/alpha"
    d = _get(f"{base}/billing/credits", key)
    items = []
    wl = d.get("windowLimits") or {}
    for k, label in (("fiveHour", "5 小時"), ("weekly", "每週")):
        w = wl.get(k) or {}
        if w.get("cap") is None:
            continue
        items.append({"label": label, "value": f"已用 {_money(w.get('used') or 0)} / {_money(w.get('cap'))}", "unit": "USD",
                      "pct": 100.0 if w.get("exceeded") else _pct(w.get("used"), w.get("cap")), "reset_ms": w.get("resetAt")})
    c = d.get("credits") or {}
    period_end, plan, ending, active = None, "", False, False
    try:
        s = (_get(f"{base}/billing/subscriptions", key).get("data") or {})
        period_end, plan = s.get("currentPeriodEnd"), s.get("planId") or ""
        ending = bool(s.get("cancelAtPeriodEnd") or s.get("cancelAt"))
        active = (bool(plan or period_end) and str(s.get("status") or "active").lower() in ("active", "trialing", "past_due")
                  and not (period_end and _past(period_end)))
    except RuntimeError:
        pass
    left = c.get("monthlyCredits")
    if not active:
        if not any(_num(c.get(k)) > 0 for k in ("monthlyCredits", "purchasedCredits", "freeCredits")):
            return {"items": [], "gone": True}   # 訂閱過期、也沒剩額度：官方仍會回上個月的數字，不能當成現在的
        items, plan, period_end = [], "", None
        if _num(left) <= 0:
            left = None
    used = None
    try:
        used = _get(f"{base}/usage/summary", key).get("totalMonthlyCredits")
    except RuntimeError:
        pass
    if left is not None:
        if used is not None:
            total = float(left) + float(used)
            items.append({"label": "本月額度", "value": f"剩 {_money(left)} / {_money(total)}", "unit": "USD",
                          "pct": _pct(used, total), "reset_ms": period_end})
        else:
            items.append({"label": "本月剩餘", "value": _money(left), "unit": "USD", "reset_ms": period_end})
    for k, label in (("purchasedCredits", "加購額度"), ("freeCredits", "贈送額度")):
        if float(c.get(k) or 0):
            items.append({"label": label, "value": _money(c.get(k)), "unit": "USD"})
    out = {"items": items}
    if plan:
        out["plan"] = plan + ("（不續訂）" if ending else "")
    return out


def _fetch_opencode(key: str) -> dict:
    """OpenCode Go 訂閱用量：官方 GET /zen/go/v1/usage（API key 就能查，只讀）。沒訂閱時官方回 403。"""
    try:
        d = _get("https://opencode.ai/zen/go/v1/usage", key)
    except HTTPFail as e:
        if e.code == 403:
            return {"items": [], "gone": True}
        raise
    now_ms = time.time() * 1000
    items = []
    for k, label in (("rollingUsage", "5 小時"), ("weeklyUsage", "每週"), ("monthlyUsage", "每月")):
        w = d.get(k) or {}
        if w.get("usagePercent") is None:
            continue
        pct = max(0.0, min(100.0, float(w["usagePercent"])))
        if str(w.get("status") or "ok").lower() != "ok":
            pct = 100.0
        reset = now_ms + float(w["resetInSec"]) * 1000 if w.get("resetInSec") is not None else None
        items.append({"label": label, "value": "", "unit": "", "pct": pct, "reset_ms": reset})
    if "useBalance" in d:
        items.append({"label": "用完改扣餘額", "value": "開" if d.get("useBalance") else "關", "unit": ""})
    return {"items": items, "plan": "OpenCode Go"}


def _fetch_ollama(key: str) -> dict:
    """Ollama Cloud：官方 GET /api/balance。新方案給金額，舊方案給 5 小時和每週剩餘百分比。"""
    d = _get("https://ollama.com/api/balance", key)
    inc = d.get("included") or {}
    items = []
    if inc.get("allowance_usd") is not None:
        left, cap = _num(inc.get("balance_usd")), _num(inc.get("allowance_usd"))
        if cap > 0 or left > 0:
            items.append({"label": "本月額度", "value": f"剩 {_money(left)} / {_money(cap)}", "unit": "USD",
                          "pct": _pct(cap - left, cap), "reset_ms": (inc.get("period") or {}).get("until")})
    for k, label in (("session", "5 小時"), ("weekly", "每週")):
        w = inc.get(k) or {}
        if w.get("remaining_percent") is None:
            continue
        left = max(0.0, min(100.0, _num(w["remaining_percent"])))
        items.append({"label": label, "value": "", "unit": "", "pct": 100 - left, "reset_ms": w.get("resets_at")})
    bought = _num((d.get("purchased") or {}).get("balance_usd"))
    if bought:
        items.append({"label": "加購額度", "value": _money(bought), "unit": "USD"})
    return {"items": items, "gone": not items}


def _fetch_vercel(key: str) -> dict:
    """Vercel AI Gateway：官方 GET /v1/credits。"""
    d = _get("https://ai-gateway.vercel.sh/v1/credits", key)
    items = [{"label": "餘額", "value": _amount(d.get("balance") or 0), "unit": "USD"}]
    if _num(d.get("total_used")):
        items.append({"label": "累計已用", "value": _money(d["total_used"]), "unit": "USD"})
    tp = d.get("token_pass") or {}
    w = tp.get("window") or {}
    if w.get("limit") is not None:
        items.append({"label": "5 小時", "value": f"已用 {_money(w.get('used') or 0)} / {_money(w['limit'])}", "unit": "USD",
                      "pct": _pct(w.get("used") or 0, w["limit"]), "reset_ms": w.get("resets_at")})
    if tp.get("remaining") is not None:
        items.append({"label": "Token Pass 剩餘", "value": _money(tp["remaining"]), "unit": "USD", "reset_ms": tp.get("resets_at")})
    return {"items": items}


def _fetch_tavily(key: str) -> dict:
    d = _get("https://api.tavily.com/usage", key)
    k = d.get("key") or {}
    a = d.get("account") or {}
    items = []
    if a.get("plan_limit"):
        items.append({"label": "本月額度", "value": f"已用 {a.get('plan_usage') or 0} / {a['plan_limit']}", "unit": "點",
                      "pct": _pct(a.get("plan_usage") or 0, a["plan_limit"])})
    if k.get("limit") or not items:
        items.append({"label": "這把 key", "value": f"已用 {k.get('usage') or 0} / {k.get('limit') or '無上限'}", "unit": "點",
                      "pct": _pct(k.get("usage") or 0, k.get("limit"))})
    return {"items": items, "plan": str(a.get("current_plan") or "")}


def _fetch_firecrawl(key: str) -> dict:
    d = (_get("https://api.firecrawl.dev/v2/team/credit-usage", key).get("data") or {})
    left, cap = d.get("remainingCredits"), d.get("planCredits")
    items = [{"label": "本月點數", "value": f"剩 {'—' if left is None else left} / {'—' if cap is None else cap}", "unit": "點",
              "pct": None if left is None else _pct(_num(cap) - _num(left), cap)}]
    reset = None
    if d.get("billingPeriodEnd"):
        try:
            reset = datetime.fromisoformat(str(d["billingPeriodEnd"]).replace("Z", "+00:00")).isoformat()
        except ValueError:
            reset = None
    return {"items": items, "reset_at": reset}


FETCH = {"deepseek": _fetch_deepseek, "openrouter": _fetch_openrouter, "commandcode": _fetch_commandcode,
         "opencode-zen": _fetch_opencode, "opencode-go": _fetch_opencode,
         "ollama": _fetch_ollama, "vercel": _fetch_vercel,
         "tavily": _fetch_tavily, "firecrawl": _fetch_firecrawl}


def _month_day(y: int, m: int, day: int) -> datetime:
    """某年某月的第 day 天；超過當月天數（例如 31 號遇到 2 月）就取當月最後一天。"""
    import calendar
    last = calendar.monthrange(y, m)[1]
    return datetime(y, m, min(int(day), last))


def next_billing_day(day: int, now: datetime | None = None) -> str | None:
    """每月 day 號為帳單重置日（1–31；超過當月天數取月底）。回傳下一次日期（YYYY-MM-DD）。"""
    if not (1 <= int(day) <= 31):
        return None
    now = now or datetime.now()
    cand = _month_day(now.year, now.month, day)
    if cand.date() <= now.date():
        y, m = (now.year + 1, 1) if now.month == 12 else (now.year, now.month + 1)
        cand = _month_day(y, m, day)
    return cand.date().isoformat()


def _key_for(pool_name: str) -> str | None:
    """拿來查額度的 key：優先用目前可用的；都用完或限流中就拿第一把沒停用的，用完了更需要看額度。"""
    p = keypool.pool(pool_name)
    e = p.get() or next((x for x in p.entries if x.status != "disabled"), None)
    return e.key if e else None


def _query_one(pool_name: str, key: str) -> dict:
    try:
        return {"supported": True, "ok": True, **FETCH[pool_name](key)}
    except HTTPFail as e:
        return {"supported": True, "ok": False, "error": "key 無效或已過期" if e.code == 401 else str(e)}
    except Exception as e:   # 一家的回應格式變了，不能讓整欄都讀不到
        return {"supported": True, "ok": False, "error": str(e) if isinstance(e, RuntimeError) else "回應格式看不懂"}


async def query(pool_name: str, force: bool = False) -> dict:
    now = time.time()
    if pool_name not in FETCH:
        return {"supported": False}
    key = _key_for(pool_name)
    if not key:
        return {"supported": True, "gone": True}
    hit = _cache.get(pool_name)
    if hit and not force and now - hit[0] < CACHE_TTL and hit[1] == key:
        return hit[2]
    res = {**await asyncio.to_thread(_query_one, pool_name, key), "at": int(now)}
    _cache[pool_name] = (now, key, res)
    return res
