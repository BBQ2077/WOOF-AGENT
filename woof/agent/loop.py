"""WOOF 工具迴圈：驅動「模型轉換器」插件，執行工具，直到模型給出最終回答。

自帶工具迴圈的引擎插件（engine）不走這裡，直接由 run_turn 交給引擎處理。

中立訊息格式（content 為區塊陣列）：
  {"type": "text", "text": str}
  {"type": "image", "path": str, "media_type": str}
  {"type": "thinking", "text": str, "signature"?: str}
  {"type": "tool_call", "id": str, "name": str, "args": dict}
  {"type": "tool_result", "id": str, "name": str, "output": str, "is_error": bool, "images"?: [image 區塊]}
角色：user / assistant / tool
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import itertools
import json
import logging
import os
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable

from .. import store
from ..config import DATA
from ..loader import REG
from ..prompts import get as _P
from .. import redact as _redact
from .. import cachediag, refusal, writing

log = logging.getLogger("woof.agent")

Emit = Callable[[dict], Awaitable[None]]

MAX_STEPS = 0  # 0＝不限；continuation 插件可設上限
# 單次工具結果送進上下文的上限（字元）：頭 2/3、尾 1/4；超過的全文存 spill 檔，需要時用 read_file 讀
MAX_TOOL_CHARS = 12_000
SPILL = DATA / "spill"
SPILL.mkdir(exist_ok=True)


def _clean_spill(days: int = 7) -> None:
    """工具長輸出的全文存檔放 7 天就刪（開程式時；之後由 woof.retention 每 6 小時整理）。"""
    cut = time.time() - days * 86400
    for p in SPILL.glob("*.txt"):
        try:
            if p.stat().st_mtime < cut:
                p.unlink()
        except OSError:
            pass


_clean_spill()

TPE = datetime.now().astimezone().tzinfo  # 這台電腦的時區

from ..promptfiles import DEFAULT_IDENTITY as BASE_PROMPT, DEFAULT_IDENTITY_EN as BASE_PROMPT_EN


def base_prompt(lang: str | None = None) -> str:
    """身份與環境：設定 → 提示詞與記憶 → 身份與環境（data/prompts/IDENTITY.md）。
    檔案是空的才用程式裡的預設；介面語言是英文且沒改過內容，就用英文預設。"""
    from woof import promptfiles
    from woof.lang import ui_lang

    en = (lang or ui_lang()) == "en"
    try:
        txt = promptfiles.read("identity")
    except Exception:
        txt = ""
    if not txt.strip():
        return BASE_PROMPT_EN if en else BASE_PROMPT
    if en and txt.strip() == BASE_PROMPT.strip():
        return BASE_PROMPT_EN
    return txt


class ToolContext:
    def __init__(self, session_id: str, cwd: str, emit: Emit, call_id: str) -> None:
        self.session_id = session_id
        self.cwd = cwd
        self._emit = emit
        self.call_id = call_id

    async def output(self, chunk: str) -> None:
        if _redact.enabled():
            chunk = _redact.redact(chunk)
        await self._emit({"type": "tool_output", "session_id": self.session_id, "id": self.call_id, "chunk": chunk})

    async def emit(self, event: dict) -> None:
        event.setdefault("session_id", self.session_id)
        await self._emit(event)


class TurnContext:
    def __init__(self, session: dict, model_cfg: dict, effort: str | None, emit: Emit) -> None:
        self.session = session
        self.session_id = session["id"]
        CUR_SID.set(self.session_id)   # 送圖時照這個對話的每張圖上限縮
        self.model_cfg = model_cfg
        # 使用者選的是想要的強度；依模型支援的檔位向下兼容（woof/effort.py）
        from woof.effort import resolve as _resolve_effort
        self.effort_want = effort
        self.effort = _resolve_effort(model_cfg.get("efforts"), effort, model_cfg.get("default_effort"))
        self.emit = emit
        # 對話自己設的工作目錄優先（woof/workspace.py），沒設就用預設工作目錄
        from woof.workspace import of_session as _wd_of
        self.cwd = _wd_of(session)
        self.registry = REG
        # 子代理用：權限跟著哪個對話、哪些工具不給用、額外的系統提示
        self.root_session_id = session["id"]
        self.tool_exclude: set[str] = set()
        # 這個對話手動開的工具（全域「設定中停用」的才算），送出時排在工具清單最後面
        self.tool_include: set[str] = set((session.get("engine_state") or {}).get("tools_on") or [])
        # 這個對話手動關的工具（全域開著的）
        self.tool_off: set[str] = set((session.get("engine_state") or {}).get("tools_off") or [])
        # 「先用 tool_call、壓縮時正式加入」的工具：不在工具清單裡（快取不斷），透過 tool_call 照樣能用
        self.tool_add: set[str] = set((session.get("engine_state") or {}).get("tools_add") or [])
        self.extra_system = ""
        # 寫入子代理可改的範圍（None＝不限；唯讀子代理用不到）
        self.write_scope: list | None = None
        # 這一回合的使用者訊息 id：工作區快照（woof/snapshot.py）用它當檢查點
        self.turn_mid: int = 0
        # 子代理：派出時記在對話裡的唯讀／寫入範圍／工作目錄。不管從哪條路接回（程式重開、在子代理對話裡打字）都照原本的派工
        sub = (session.get("engine_state") or {}).get("sub") or {}
        if session.get("parent") and "read_only" not in sub:
            sub = _recover_dispatch(session) or sub
        if session.get("parent") and "read_only" in sub:
            ro = bool(sub["read_only"])
            self.root_session_id = sub.get("root") or session["parent"]
            self.tool_exclude |= {"delegate_task"} | mutating_tools(ro)
            self.write_scope = None if ro else [Path(p) for p in sub.get("scope") or []]
            if sub.get("cwd"):
                self.cwd = sub["cwd"]


def _recover_dispatch(session: dict) -> dict | None:
    """舊版派的子代理沒把派工記在自己對話裡：從接回紀錄或主對話當初的 delegate_task 找回唯讀／寫入範圍，記下來。"""
    import re
    from woof.agent import live
    from woof.workspace import of_session as _wd_of
    sid, pid = session["id"], session.get("parent") or ""
    found = None
    try:
        live._load()
        bg = (live._live.get(sid) or {}).get("bg") or {}
    except Exception:
        bg = {}
    if "read_only" in bg:
        found = {"read_only": bool(bg["read_only"]), "scope": [str(p) for p in bg.get("scope") or []],
                 "cwd": bg.get("cwd") or "", "root": bg.get("root") or pid}
    else:
        parent = store.get_session(pid) or {}
        msgs = store.get_messages(pid) if parent else []
        calls = {b.get("id"): b for m in msgs if m["role"] == "assistant" for b in m["content"]
                 if b.get("type") == "tool_call" and b.get("name") == "delegate_task"}
        for m in msgs:
            if m["role"] != "tool":
                continue
            for b in m["content"]:
                out = str(b.get("output") or "")
                if b.get("type") != "tool_result" or sid not in out or b.get("id") not in calls:
                    continue
                args = calls[b["id"]].get("args") or {}
                tasks = args.get("tasks") if isinstance(args.get("tasks"), list) else [args]
                tasks = [{"mode": args.get("mode"), "scope": args.get("scope"), **t} for t in tasks if isinstance(t, dict)]
                if not tasks:
                    continue
                ids = list(dict.fromkeys(re.findall(r"\b[0-9a-f]{12}\b", out)))
                t = tasks[ids.index(sid)] if sid in ids and ids.index(sid) < len(tasks) else tasks[0]
                if len({(str(x.get("mode") or ""), str(x.get("scope") or "")) for x in tasks}) > 1 and sid not in ids:
                    continue
                cwd = Path(_wd_of(parent))
                scope = []
                for raw in str(t.get("scope") or "").replace(",", ";").split(";"):
                    raw = raw.strip()
                    if raw:
                        p = Path(os.path.expanduser(raw))
                        scope.append(str((p if p.is_absolute() else cwd / p).resolve()))
                write = str(t.get("mode") or "").strip().lower() == "write" or (not t.get("mode") and bool(scope))
                found = {"read_only": not write, "scope": scope if write else [], "cwd": str(cwd),
                         "root": pid}
    if not found:
        return None
    fresh = store.get_session(sid) or session
    es = dict(fresh.get("engine_state") or {})
    sub = {**(es.get("sub") or {}), **found}
    es["sub"] = sub
    store.update_session(sid, engine_state=es)
    return sub


async def build_parts(ctx: TurnContext) -> list[dict]:
    from woof.prompts import get as _prompt_get
    """系統提示詞拆成段落，送出與面板預覽共用。覆寫只取代「基礎提示詞」，插件片段一律保留。"""
    # 系統提示詞在對話第一次送出時固定（system_for），這裡的日期就是對話開始那天；精確時間用 current_time 工具
    now = datetime.now(TPE).strftime("%Y-%m-%d（%A，UTC%z）")
    ov = prompt_override(ctx.session)
    parts = [{"key": "base", "source": "基礎提示詞", "text": ov if ov is not None else base_prompt(),
              "overridden": ov is not None}]
    identity = model_identity(ctx.model_cfg)
    # 舊通知留在壓縮保留區，不把當時的模型誤認成現在的。
    current = store.get_session(ctx.session_id) or ctx.session
    seq = ((current.get("engine_state") or {}).get("told") or {}).get("seq")
    if seq:
        identity += f"\n設定變更 #{seq}（含）之前的模型通知已併入這個開頭。"
    parts.append({"key": "env", "source": "系統", "text": f"{identity}\n對話開始日期：{now}；現在的日期與時間請用 current_time 工具查詢。\n工作目錄：{ctx.cwd}（相對路徑以這裡為準）"
                  + (("\n" + _bt) if (_bt := _prompt_get("batch_tools")) else "")
                  + (("\n" + _tr) if (_tr := _prompt_get("trust")) else "")})
    # 提示詞檔（人物檔、設定檔、使用者檔、記憶檔）是核心的，不掛在任何插件上：
    # 關掉某個插件不該讓它們跟著從系統提示消失
    from woof import promptfiles as _pf

    _pf_text = _pf.build_prompt_gated()
    if _pf_text:
        parts.append({"key": "promptfiles", "source": "提示詞檔", "text": _pf_text})
    for plugin, text in await REG.events.collect_named("build_prompt", ctx):
        if isinstance(text, str) and text.strip():
            parts.append({"key": "plugin", "source": plugin, "text": text})
    if ctx.extra_system:
        parts.append({"key": "mode", "source": "計畫模式／子代理", "text": ctx.extra_system})
    return parts


async def build_system(ctx: TurnContext) -> str:
    return "\n\n".join(p["text"] for p in await build_parts(ctx))


def preview_ctx(session: dict, model_cfg: dict | None) -> "TurnContext":
    """面板預覽用：套用和 run_turn 相同的對話設定（計畫模式、停用插件），但不跑 prepare_turn（會觸發壓縮與 MCP 連線）。"""
    async def _noop(ev):
        return None
    ctx = TurnContext(session, model_cfg or {}, None, _noop)
    es = session.get("engine_state") or {}
    if es.get("plan"):
        from woof.agent.tasks import PLAN_TOOLS
        from woof.prompts import get as _prompt
        ctx.tool_exclude |= PLAN_TOOLS
        ctx.extra_system = _prompt("plan_mode")
    off = set(es.get("plugins_off") or [])
    if off:
        ctx.tool_exclude |= {n for n, t in REG.tools.items() if t.plugin in off}
    return ctx


def tool_cost(name: str, description: str, schema) -> tuple[int, int]:
    """工具送給模型時的成本粗估：回傳 (字元數, 約略 token)。
    字元數＝名稱＋說明＋參數結構的 JSON。英文約 4 字元／token，中日韓字約 1.5 字元／token。"""
    txt = json.dumps({"name": name, "description": description, "parameters": schema}, ensure_ascii=False)
    asc = sum(1 for ch in txt if ord(ch) < 128)
    return len(txt), round(asc / 4 + (len(txt) - asc) / 1.5)


async def tool_specs_for(ctx: TurnContext) -> list[dict]:
    """這一步實際送給模型的工具：先排除停用的，再交給 tool_specs 掛鉤（例如工具延遲載入）。"""
    live = store.get_session(ctx.session_id) if getattr(ctx, "session_id", None) else None
    if live is not None:  # 回合中途壓縮時換掉的工具，這一步就照新的送（不等下一回合，免得再重算一次）
        les = live.get("engine_state") or {}
        ctx.tool_include = set(les.get("tools_on") or [])
        ctx.tool_off = set(les.get("tools_off") or [])
        ctx.tool_add = set(les.get("tools_add") or [])
    sid = getattr(ctx, "session_id", None)
    es = (live or {}).get("engine_state") or {}
    signature = _tool_signature(ctx.model_cfg.get("id"), es) if sid else ""
    old = _snapshot(sid) if sid else None
    if old and old[0] == signature:
        return json.loads(old[1])
    specs = await REG.events.pipe("tool_specs", active_tool_specs(ctx.tool_exclude | getattr(ctx, "tool_off", set()),
                                                                  getattr(ctx, "tool_include", None)), ctx)
    if not sid:
        return specs
    # 多個請求同時建清單時，沿用先完成的那份。儲存原順序，提供給模型的副本可獨立修改。
    old = _snapshot(sid)
    if old and old[0] == signature:
        return json.loads(old[1])
    encoded = json.dumps(specs, ensure_ascii=False, separators=(",", ":"))
    if live is not None:
        store.save_tool_snapshot(sid, signature, encoded)
    _remember_tools(sid, (signature, encoded))
    dis = sorted(disabled_tools())
    cur = store.get_session(sid) if live is not None else None
    if cur is not None:   # 工具說明重新產生了：裡面已經是目前的生成模型名稱，之後只有再換才補設定變更
        from woof import media
        es2 = dict(cur.get("engine_state") or {})
        told = dict(es2.get("told") or {})
        gen = media.gen_labels()
        if told.get("gen") != gen or told.get("dis") != dis:
            es2["told"] = {**told, "gen": gen, "dis": dis}
            store.update_session(sid, engine_state=es2)
    # 第一份也用快照副本，壓縮時沿用的參數才會跟送出時一樣。
    return json.loads(encoded)


def tool_defs(names: list[str]) -> str:
    """中途打開的工具的完整說明（名稱、說明、參數），寫進設定變更，模型不用再 tool_describe。"""
    want = set(names)
    return "\n".join(json.dumps({"name": t["name"], "description": t["description"], "parameters": t.get("schema") or {}},
                                ensure_ascii=False, separators=(",", ":")) for t in REG.tool_specs() if t["name"] in want)


def _has_call(specs: list[dict]) -> bool:
    return any(t.get("name") == "tool_call" for t in specs)


def _tool_signature(model, es):
    # 第一格原本存模型代號，現在固定留空。同一個對話換模型不換工具。
    return json.dumps([None, es.get("compress_count", 0), es.get("tools_revision", 0),
                       sorted(es.get("tools_off") or []), sorted(es.get("tools_on") or [])], ensure_ascii=False)


_TOOLS_FROZEN: dict[str, tuple[str, str]] = {}


def _remember_tools(sid, pair):
    _TOOLS_FROZEN[sid] = pair
    if len(_TOOLS_FROZEN) > 200:
        _TOOLS_FROZEN.pop(next(iter(_TOOLS_FROZEN)))


def _snapshot(sid):
    pair = _TOOLS_FROZEN.get(sid)
    if pair is None:
        pair = store.tool_snapshot(sid)
        if pair:
            # 舊版沿用原本的工具內容，只在比對時忽略當初的模型。
            key = json.loads(pair[0])
            pair = (json.dumps([None, *key[1:]], ensure_ascii=False), pair[1])
            _remember_tools(sid, pair)
    return pair


def frozen_has_call(sid: str) -> bool | None:
    pair = _snapshot(sid)
    return _has_call(json.loads(pair[1])) if pair else None


async def tool_overview(ctx: TurnContext) -> list[dict]:
    """本回合會送給模型的工具，附上被排除的原因。排除規則與 run_turn 相同。"""
    from woof.agent.tasks import PLAN_TOOLS
    es = ctx.session.get("engine_state") or {}
    reasons: dict[str, str] = {}
    inc = set(getattr(ctx, "tool_include", None) or ()) & disabled_tools()
    for n in disabled_tools() - inc:
        reasons[n] = "設定中停用"
    off = set(es.get("plugins_off") or [])
    for n, t in REG.tools.items():
        if t.plugin in off:
            reasons.setdefault(n, "插件已停用")
    if es.get("plan"):
        for n in PLAN_TOOLS:
            reasons.setdefault(n, "計畫模式不給")
    for ex in await REG.events.collect("tool_exclude", ctx):
        for n in ex:
            reasons.setdefault(n, "權限設定關閉")
    for ex in [ctx.tool_exclude]:
        for n in ex:
            reasons.setdefault(n, "這個對話停用")
    for n in getattr(ctx, "tool_off", ()) or ():
        reasons.setdefault(n, "這個對話關了")
    pre = [t for t in REG.tool_specs() if t["name"] not in reasons]
    pre = [t for t in pre if t["name"] not in inc] + [t for t in pre if t["name"] in inc]
    snap = _snapshot(ctx.session_id)
    frozen = snap and snap[0] == _tool_signature((getattr(ctx, "model_cfg", {}) or {}).get("id"), es)
    actual = json.loads(snap[1]) if frozen else await REG.events.pipe("tool_specs", pre, ctx)
    sent = {t["name"]: t for t in actual}
    out = []
    for t in REG.tool_specs():
        tool = REG.tools.get(t["name"])
        n = t["name"]
        if getattr(tool, "bridge", False) and n not in sent:
            continue
        t = sent.get(n, t)
        chars, tok = tool_cost(n, t["description"], t.get("schema"))
        deferred = n not in reasons and n not in sent
        out.append({"name": n, "plugin": getattr(tool, "plugin", ""), "description": t["description"],
                    **({"mcp_server": tool.mcp_server} if getattr(tool, "mcp_server", None) else {}),
                    "bridge": bool(getattr(tool, "bridge", False)), "enabled": n not in reasons, "reason": reasons.get(n, "") or ("延遲載入：用到時才載入說明" if deferred else ""),
                    "deferred": deferred, "chars": chars, "tokens_est": 0 if deferred else tok,
                    "session_on": n in inc and n not in reasons,
                    "session_off": reasons.get(n) == "這個對話關了",
                    "drop_pending": n in set(es.get("tools_drop") or ()),
                    "add_pending": n in set(es.get("tools_add") or ())})
    for n, t in sent.items():
        if n not in REG.tools:
            chars, tok = tool_cost(n, t["description"], t.get("schema"))
            out.append({"name": n, "plugin": "tool_search", "description": t["description"], "enabled": True,
                        "reason": "", "bridge": True, "chars": chars, "tokens_est": tok})
    order = {name: i for i, name in enumerate(sent)}
    for row in out:
        row["sent"] = row["name"] in sent
        if row["deferred"] and frozen and not _has_call(actual):
            row.update(enabled=False, reason="等待下次壓縮", session_off=True)
    out.sort(key=lambda row: order.get(row["name"], len(sent)))
    return out


# 子代理禁用的工具：唯讀不給任何會改東西的工具；寫入模式不給終端機（無法限定範圍）
READ_ONLY_EXCLUDE = {"write_file", "patch", "terminal", "process", "skill_write"}
WRITE_EXCLUDE = {"process", "skill_write"}  # 寫入子代理可以用 terminal 跑測試，限制在 terminal 插件裡（範圍內、不能背景）


def mutating_tools(read_only: bool) -> set[str]:
    names = set(READ_ONLY_EXCLUDE if read_only else WRITE_EXCLUDE) | {"computer_use"}
    # 外部 MCP 工具會不會改東西無從得知，子代理一律不給
    names |= {n for n, t in REG.tools.items() if getattr(t, "plugin", "") == "mcp_client"}
    return names


def model_identity(m: dict | None) -> str:
    """告訴模型它是誰：模型自己常答錯（訓練資料裡的舊名稱），以 WOOF 實際連的為準。"""
    if not m:
        return ""
    label = m.get("label") or m.get("id")
    wire = m.get("model") or m.get("id")
    vid = m.get("vendor") or ""
    v = next((x for x in REG.config.get("vendors", []) if x.get("id") == vid), None) if vid else None
    vendor = (v or {}).get("label") or vid
    return _P("model_identity", label=label, vendor=vendor or "（未分類）", wire=wire)


def prompt_override(session: dict) -> str | None:
    """這個對話手動覆寫的系統提示詞；沒有就用預設組合。"""
    t = (session.get("engine_state") or {}).get("prompt_override")
    return t if isinstance(t, str) and t.strip() else None


def prompt_fp(ctx: "TurnContext", legacy=None) -> str:
    """同一份開頭沿用到壓縮、主動重算或更改對話的固定設定。"""
    es = ctx.session.get("engine_state") or {}
    key = [prompt_override(ctx.session) or "", ctx.extra_system or "",
           sorted(es.get("plugins_off") or []), ctx.cwd]
    if legacy is not None:
        key.extend([legacy.get("provider") or "", legacy.get("id") or ""])
    return hashlib.sha1(json.dumps(key, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def prompt_matches(ctx, snap) -> bool:
    if not snap:
        return False
    if snap["fp"] == prompt_fp(ctx):
        return True
    # 升級時可能已切到別的模型。用原來的設定核對舊指紋，不重組舊提示詞。
    return any(snap["fp"] == prompt_fp(ctx, m) for m in [ctx.model_cfg, *REG.config.get("models", [])])


def prompt_gen(session_id: str) -> int:
    st = store.get_session(session_id) or {}
    return int((st.get("engine_state") or {}).get("compress_count") or 0)


async def system_for(ctx: "TurnContext") -> str:
    """送給模型的系統提示詞。第一次送出時組好存起來，之後同一個對話一直用同一份，
    模型那邊的前綴快取（Anthropic、DeepSeek、OpenAI 等）才不會每回合失效。"""
    fp, gen = prompt_fp(ctx), prompt_gen(ctx.session_id)
    snap = store.get_prompt_snapshot(ctx.session_id)
    if snap and int(snap["gen"] or 0) == gen and snap["text"] and prompt_matches(ctx, snap):
        if snap["fp"] != fp:
            store.set_prompt_snapshot(ctx.session_id, fp, gen, snap["text"])
        return snap["text"]
    text = await build_system(ctx)
    store.set_prompt_snapshot(ctx.session_id, fp, gen, text)
    # 系統提示詞裡已經是目前的模型與語言：記下來，之後只有再改才需要附設定變更
    s = store.get_session(ctx.session_id)
    if s is not None:
        es = dict(s.get("engine_state") or {})
        from woof.lang import ui_lang
        es["told"] = {**(es.get("told") or {}), "model": ctx.model_cfg.get("id"), "lang": ui_lang()}
        store.update_session(ctx.session_id, engine_state=es)
    return text


def _model_change(model: dict, told: dict) -> str:
    mid, prev = model.get("id"), told.get("model")
    if not mid or not prev or prev == mid:
        return ""
    old = REG.model_cfg(prev) or {}
    told["model"] = mid
    text = _P("model_switch", label=model.get("label") or mid, wire=model.get("model") or mid,
              prev=old.get("label") or prev)
    if vendor := model.get("vendor_label") or model.get("vendor"):
        text += f" 模型商：{vendor}。"
    return text


def settings_note(session: dict, model: dict | None = None) -> tuple[str, dict]:
    """這個對話的權限、模型、介面語言跟上次告訴模型的不一樣 → 回傳要附在使用者訊息最後的說明，和新的 told。"""
    from woof import perms

    es = session.get("engine_state") or {}
    told = dict(es.get("told") or {})
    lines = []
    perm = session.get("perm") or "auto"
    prev = told.get("perm", "auto")
    if perm != prev:
        lines.append(perms.describe(perm))
        freed = perms.loosened(prev, perm)
        if freed:
            lines.append(_P("perm_freed", cats="、".join(freed)))
        told["perm"] = perm
    mid = session.get("model") or ""
    if told.get("model"):
        snap = store.get_prompt_snapshot(session["id"])
        # 正式壓縮後第一步會把當前模型寫進開頭，不在同一句重複通知。
        if snap and int(snap["gen"] or 0) == int(es.get("compress_count") or 0):
            current = model or REG.model_cfg(mid) or {"id": mid}
            change = _model_change(current, told)
            if change:
                lines.append(change)
    from woof.lang import reply_name, ui_lang
    lang = ui_lang()
    prev_lang = told.get("lang") or ("zh" if "style" in told else None)  # 舊對話沒記過：當時系統提示詞是中文
    if prev_lang and lang != prev_lang:
        lines.append("From now on, reply in English (the user switched the interface to English)." if lang == "en"
                     else _P("lang_switch", lang=reply_name(lang)))
        told["lang"] = lang
    # 工具清單凍結著（壓縮才換）時，中途換的生成模型、設定頁開關的工具補在這裡；
    # 還沒凍結的（新對話）這一則會照目前設定重組清單，不用另外說
    from woof import media
    has_call = frozen_has_call(session.get("id") or "")
    catalog = ""
    search = REG.plugins.get('tool_search')
    if 'tool_search' in REG.tools and (has_call or (has_call is None and (not search or search.settings.get('mode') != '關閉'))):
        from woof import mcp_catalog
        pair = _snapshot(session.get('id') or '') if has_call else None
        legacy = bool(pair and not any(t['name'] == 'tool_search' for t in json.loads(pair[1])))
        off = set(es.get('tools_off') or []) | (disabled_tools() - set(es.get('tools_on') or []))
        available = (set(REG.tools) - off) | set(es.get('tools_add') or [])
        text = mcp_catalog.notice(REG, session, available, told, legacy)
        if text:   # 只是目錄，不是設定變更：分開附，不編號、不蓋掉前面的設定
            catalog = "【MCP 目錄・WOOF 自動附上】\n" + text
    gen = media.gen_labels()
    if has_call is not None and "gen" in told:
        for k, lab in gen.items():
            if lab and lab != (told["gen"] or {}).get(k):
                lines.append(_P("gen_model_note", kind=media.KIND_LABEL[k], label=lab))
    told["gen"] = gen
    dis = sorted(disabled_tools())
    if has_call and "dis" in told:
        mine_on, mine_off = set(es.get("tools_on") or []), set(es.get("tools_off") or [])
        was = set(told["dis"] or [])
        g_on = sorted(n for n in was - set(dis) if n in REG.tools and n not in mine_off)
        g_off = sorted(n for n in set(dis) - was if n in REG.tools and n not in mine_on)
        g_on = [n for n in g_on if REG.tools[n].plugin != "mcp_client"]
        g_off = [n for n in g_off if n not in REG.tools or REG.tools[n].plugin != "mcp_client"]
        if g_on:
            lines.append(_P("tools_add_note", names="、".join(g_on), defs=tool_defs(g_on)))
        if g_off:
            lines.append(_P("tools_off_note", names="、".join(g_off)))
    if has_call is not None:
        told["dis"] = dis
    add = [n for n in (es.get("tools_add") or []) if n in REG.tools]
    new_add = [n for n in add if n not in (told.get("tools_add") or []) and REG.tools[n].plugin != "mcp_client"]
    if new_add and has_call:
        lines.append(_P("tools_add_note", names="、".join(new_add), defs=tool_defs(new_add)))
    if add or told.get("tools_add"):
        told["tools_add"] = add
    if not lines:
        return catalog, told
    note = _settings_text(lines, told)
    return "\n\n".join(x for x in (note, catalog) if x), told


# 壓縮重建開頭後就寫在開頭裡的項目；其餘（權限、MCP 目錄）只存在通知裡
_TOLD_IN_HEAD = {"model", "lang", "gen", "dis", "tools_add", "seq", "at"}


def told_undo(es: dict, told: dict) -> dict:
    """附通知時把改之前的值一起存進訊息：那則之後被刪掉，才知道要退回哪裡。"""
    old = es.get("told") or {}
    return {"compress": int(es.get("compress_count") or 0),
            "old": {k: old.get(k) for k in {*old, *told} if old.get(k) != told.get(k)}}


def told_before(session_id: str, mid: int) -> dict:
    """刪掉 mid（含）之後的訊息後，模型還知道哪些設定。要在刪除前呼叫。"""
    es = (store.get_session(session_id) or {}).get("engine_state") or {}
    told = dict(es.get("told") or {})
    for meta in store.metas_from(session_id, mid):   # 新的在前，一則一則退回去
        undo = meta.get("told_undo")
        if not undo:
            continue
        rebuilt = undo.get("compress") != int(es.get("compress_count") or 0)
        for k, v in (undo.get("old") or {}).items():
            if rebuilt and k in _TOLD_IN_HEAD:
                continue
            if v is None:
                told.pop(k, None)
            else:
                told[k] = v
    return told


def _settings_text(lines: list[str], told: dict) -> str:
    # 編號＋時間：之後再改，模型看得出哪一則比較新，不會被舊的那則綁住
    told["seq"] = int(told.get("seq") or 0) + 1
    told["at"] = time.time()
    when = datetime.now(TPE).strftime("%m/%d %H:%M")
    return _P("settings_note", n=told["seq"], when=when, lines="\n".join("- " + x for x in lines))


# ---------------------------------------------------------------- 模型與工具挑選
def find_model(model_id: str | None) -> dict | None:
    for m in REG.config.get("models", []):
        if m["id"] == model_id:
            return m
    return None


def aux_model(task: str, fallback: dict | None) -> dict | None:
    """輔助工作（vision / compact / subagent / fallback / review）用的模型；沒設定就用 fallback。"""
    want = (REG.config.get("aux") or {}).get(task) or ""
    if want:
        return find_model(want)
    if task in ("fallback", "review"):  # 這兩個沒設定就是不啟用
        return fallback
    # 沒指定：跟這個對話的模型（拓展、審核、子代理、壓縮都跟主代理同一個）；沒有對話模型才用設定頁的「主要模型」
    return fallback or find_model(REG.config.get("default_model") or "")


def vision_route() -> str:
    """「模型用途 → 看圖」的用法。native（預設）＝主模型能看圖就自己看，不能看才交給看圖模型；
    aux＝不管主模型能不能看，圖一律先交給看圖模型轉成文字。沒選看圖模型時一定是 native"""
    if (REG.config.get("aux") or {}).get("vision") and REG.config.get("vision_route") == "aux":
        return "aux"
    return "native"


def has_images(messages: list[dict]) -> bool:
    return any(isinstance(b, dict) and (b.get("type") == "image" or b.get("images"))
               for m in messages if m.get("role") in ("user", "tool") and isinstance(m.get("content"), list)
               for b in m["content"])


_DESC_CACHE: dict[str, str] = {}   # 圖片路徑 → 看圖模型的描述（同一張圖每一步不重看）


async def describe_images(messages: list[dict]) -> list[dict]:
    """圖交給看圖模型轉成文字（主模型不能看圖，或「模型用途 → 看圖」設成一律用看圖模型）；沒有可用的看圖模型就留路徑說明。
    使用者貼的圖換成文字區塊；工具附的圖（vision_analyze）把描述接在工具結果後面。"""
    from woof.prompts import get as _prompt
    chain = [m for m in vision_chain(None) if m.get("vision") is not False]
    cache = _DESC_CACHE

    async def desc_of(b: dict, who: str) -> str:
        key = b.get("path") or b.get("sha") or str(id(b))
        if key not in cache:
            desc = ""
            errs = []
            for vm in chain[:3]:
                try:
                    desc = await complete(vm, _prompt("vision"), [{"role": "user", "content": [
                        b, {"type": "text", "text": "詳細描述這張圖，包含所有看得到的文字。"}]}])
                    break
                except Exception as ex:  # 換下一個看圖模型
                    errs.append(f"{vm.get('label', vm['id'])}：{str(ex)[:160]}")
            if not desc and errs:
                return f"[{who}附上一張圖片：{b.get('path', '')}，看圖模型都失敗：{'；'.join(errs)}]"
            cache[key] = (f"[{who}附上一張圖片：{b.get('path', '')}。以下是看圖模型的描述]\n{desc}" if desc
                          else f"[{who}附上一張圖片：{b.get('path', '')}，這個模型不能直接看圖，也沒有設定看圖輔助模型]")
        if len(cache) > 200:
            cache.pop(next(iter(cache)))
        return cache[key]

    out = []
    for m in messages:
        if m["role"] == "tool" and any(b.get("images") for b in m["content"]):
            blocks = []
            for b in m["content"]:
                if b.get("type") == "tool_result" and b.get("images"):
                    texts = [await desc_of(p, "工具") for p in b["images"]]
                    b = {**{k: v for k, v in b.items() if k != "images"},
                         "output": "\n".join([b.get("output") or ""] + texts)}
                blocks.append(b)
            out.append({**m, "content": blocks})
            continue
        if m["role"] != "user" or not any(b.get("type") == "image" for b in m["content"]):
            out.append(m)
            continue
        blocks = []
        for b in m["content"]:
            blocks.append({"type": "text", "text": await desc_of(b, "使用者")} if b.get("type") == "image" else b)
        out.append({**m, "content": blocks})
    return out


def vision_chain(turn_model: dict | None) -> list[dict]:
    """主模型不能看圖時（或設成一律用看圖模型時）用的看圖模型：設了「模型用途 → 看圖」就只用它；
    沒設就用這個對話的模型（能看圖時）、主要模型。
    不會自己換別的模型。跳過不能看圖的（手動關掉或自動偵測到）、服務商暫停中的（caps.down）、不是 API 連線的。"""
    from woof import caps

    if (REG.config.get("aux") or {}).get("vision"):
        m = aux_model("vision", None)
        cfg = (REG.model_cfg(m["id"]) or m) if m else None
        return [cfg] if cfg and cfg.get("provider") in REG.providers else []
    out: list[dict] = []
    for m in (turn_model, find_model(REG.config.get("default_model") or "")):
        if not m or any(x["id"] == m["id"] for x in out):
            continue
        cfg = REG.model_cfg(m["id"]) or m
        if cfg.get("vision") is False or caps.down(m["id"]):   # vision 已含自動偵測，手動指定能看的不跳過
            continue
        if cfg.get("provider") not in REG.providers:
            continue
        out.append(cfg)
    return out


def disabled_tools() -> set[str]:
    s = set(REG.config.get("disabled_tools") or [])
    if REG.config.get("computer_use_enabled") is not True:
        s.add("computer_use")
    if REG.config.get("gpt_image_enabled") is True:
        s.discard("image_generate_gpt")
    else:
        s.add("image_generate_gpt")
    if "memory" in s:  # 舊設定：memory 拆成 memory_view（只讀）與 memory_write 之前停用的，當成停用寫入
        s.add("memory_write")
    return s


def tool_enabled(name: str, ctx, *, live: bool = False) -> bool:
    """一般呼叫看本回合開關；等待確認或授權後，依這個對話最新的設定判斷。"""
    if name in getattr(ctx, "tool_exclude", ()):
        return False
    if live:
        session = store.get_session(ctx.session_id)
        tool = REG.tools.get(name)
        if not session or not tool:
            return False
        es = session.get("engine_state") or {}
        if tool.plugin in (es.get("plugins_off") or ()):
            return False
        add, off, include = (es.get(k) or () for k in ("tools_add", "tools_off", "tools_on"))
    else:
        add, off, include = (getattr(ctx, k, ()) or () for k in ("tool_add", "tool_off", "tool_include"))
    return name in add or (name not in off and (name in include or name not in disabled_tools()))


def active_tool_specs(exclude: set[str] | None = None, include: set[str] | None = None) -> list[dict]:
    """include＝這個對話手動開的（全域停用的工具）：排在最後面，前面的工具順序不變。"""
    ex = exclude or set()
    inc = set(include or ()) & disabled_tools()
    off = disabled_tools() | ex
    specs = REG.tool_specs()
    return [t for t in specs if t["name"] not in off] + [t for t in specs if t["name"] in inc and t["name"] not in ex]


class ToolCallInstead(RuntimeError):
    """帶工具的輔助呼叫，模型卻去呼叫工具、沒有直接回文字。"""


async def complete(model_cfg: dict, system: str, messages: list[dict], max_text: int = 0, *,
                   tools: list[dict] | None = None, effort: Any = "__model__", session_id: str | None = None,
                   kind: str = "aux", retry: int = 0, sdk_retry: int | None = None) -> str:
    """一次性的模型呼叫（壓縮摘要、看圖等輔助工作用）。平常不帶工具。
    tools／effort／session_id：壓縮沿用主對話的快取時用——工具清單和思考強度要跟上一步一字不差，
    模型若改去呼叫工具就丟 ToolCallInstead（不執行）。
    retry＝呼叫端自己重試的第幾次（等待上限照「重試時每次多等」加長）；sdk_retry＝0 時 SDK 不自己偷偷重試。"""
    sd_tok, kd_tok = cachediag.SESSION.set(session_id), cachediag.KIND.set(kind)
    sr_tok = SDK_RETRIES.set(sdk_retry) if sdk_retry is not None else None
    try:
        return await _complete(model_cfg, system, messages, tools, model_cfg.get("effort") if effort == "__model__" else effort,
                               session_id, retry)
    finally:
        cachediag.SESSION.reset(sd_tok)
        cachediag.KIND.reset(kd_tok)
        if sr_tok is not None:
            SDK_RETRIES.reset(sr_tok)


async def _complete(model_cfg: dict, system: str, messages: list[dict], tools, effort, session_id, retry: int = 0) -> str:
    backend = model_cfg.get("provider")
    provider = REG.providers.get(backend)
    if provider is None:
        raise RuntimeError(f"「{model_cfg.get('label', model_cfg['id'])}」不能做輔助工作（{backend} 不是 API 型連線），"
                           "請在「設定 → 輔助模型」換一個")
    final = None
    from woof.tokens import estimate_messages, estimate_text
    first_s, idle_s = wait_limits(estimate_messages(messages) + estimate_text(system), retry)
    stall = Wait(first_s, idle_s)
    # 呼叫端可以在 model_cfg 放 effort（例如寵物、五子棋照自己的設定）；沒放就不送，用模型預設
    try:
        async with asyncio.timeout(first_s or None) as tmo:   # 卡住偵測同主回合（設定 → 一般的等待時間）
            async for ev in provider.stream(model=model_cfg, system=system, messages=messages, tools=tools or [],
                                            effort=effort):
                lim = stall.seen(ev)
                tmo.reschedule(asyncio.get_running_loop().time() + lim if lim else None)
                if ev.get("type") == "message":
                    final = ev
                elif ev.get("type") == "usage":
                    # 輔助呼叫（壓縮摘要、看圖、審核、標題）也記進用量，用量面板才不會少算
                    try:
                        store.log_usage("aux", model_cfg.get("id"), ev)
                    except Exception:
                        pass
                    if session_id:
                        cachediag.finish(session_id, ev.get("input_tokens"), ev.get("cache_read"), ev.get("cache_write"))
                        AUX_USAGE[session_id] = {"input_tokens": ev.get("input_tokens"), "cache_read": ev.get("cache_read")}
    except TimeoutError as err:
        if not tmo.expired():
            stall.lost(err)
            raise
        e = StallTimeout(f"{model_cfg.get('label', model_cfg['id'])} {stall.why()}")
        stall.lost(e)
        raise e from None
    except Exception as e:
        stall.lost(e)
        raise
    if final is None:
        raise RuntimeError("模型沒有回傳完整訊息")
    blocked = refusal.of_meta(final.get("meta"))
    if blocked:
        raise refusal.RefusedError(blocked)
    if tools and any(b.get("type") == "tool_call" for b in final["content"]):
        raise ToolCallInstead("模型去呼叫工具，沒有直接寫摘要")
    return "".join(b.get("text", "") for b in final["content"] if b.get("type") == "text").strip()


def _clip(text: str, call_id: str) -> str:
    if len(text) <= MAX_TOOL_CHARS:
        return text
    path = SPILL / f"{call_id}.txt"
    path.write_text(text, encoding="utf-8")
    head, tail = text[: MAX_TOOL_CHARS * 2 // 3], text[-MAX_TOOL_CHARS // 4:]
    return (f"{head}\n\n…（中間省略 {len(text) - len(head) - len(tail)} 字，全文存於 {path.as_posix()}，"
            f"需要時用 read_file 讀取）…\n\n{tail}")


# 同一回合的多個工具怎麼跑：只讀、查詢類的一起跑；寫檔看路徑，跟同一批的讀寫不重疊才一起跑；
# 跑指令、MCP、會改檔的子代理、不認得的工具照順序，一個做完才開始下一個。
# （模型同時發「截圖」和「看圖」時，看圖要等截圖完成，不然看到的是舊圖或沒圖）
PARALLEL_SAFE = {"read_file", "search_files", "list_tree", "vision_analyze", "view_page", "watch_video", "skill_view", "skills_list",
                 "current_time", "system_info", "session_search", "tool_search", "tool_describe", "memory_view",
                 "web_search", "web_extract", "image_generate", "image_generate_gpt", "video_generate", "delegate_task"}
_SCOPED_READERS = {"read_file", "search_files", "list_tree", "vision_analyze", "view_page", "watch_video"}
_SCOPED_WRITERS = {"write_file", "patch"}
_PATH_LOCKS: dict[str, asyncio.Lock] = {}


def _path_lock(path: str, cwd: str) -> asyncio.Lock:
    p = os.path.normcase(os.path.abspath(os.path.join(cwd or ".", os.path.expanduser(path))))
    if len(_PATH_LOCKS) > 500:
        for k in [k for k, v in _PATH_LOCKS.items() if not v.locked()][:250]:
            _PATH_LOCKS.pop(k, None)
    return _PATH_LOCKS.setdefault(p, asyncio.Lock())


def _call_scope(name: str, args: dict, cwd: str | None) -> Path | None:
    raw = args.get("path")
    if not raw and name in ("search_files", "list_tree"):
        raw = "."
    if not isinstance(raw, str) or not raw.strip():
        return None
    p = Path(raw.strip()).expanduser()
    if not p.is_absolute():
        p = Path(cwd or ".") / p
    try:
        p = p.resolve()
    except OSError:
        p = Path(os.path.abspath(p))
    if name == "view_page":
        p = p.parent   # 網頁會一起載入旁邊的 js、css、圖：整個資料夾都算它在讀
    return Path(os.path.normcase(str(p)))


def _overlap(a: Path, b: Path) -> bool:
    return a == b or a in b.parents or b in a.parents


def plan_segments(calls: list[dict], cwd: str | None) -> list[tuple[str, list[int]]]:
    """把一回合的工具呼叫切成依序執行的段落：("parallel", [索引…]) 一起跑、("seq", [索引…]) 一個一個跑。
    順序不會跨過前面的屏障，結果和全部照順序跑一樣，只是能一起的一起。"""
    from .desktop import parallel_target
    windows = set()
    computer = REG.plugins.get('computer')
    foreground = computer and computer.settings.get('mode') == '前景操作'
    segs: list[tuple[str, list[int]]] = []
    cur: list[int] = []
    held: list[tuple[Path, bool]] = []

    def seq(ix: list[int]) -> None:
        if segs and segs[-1][0] == "seq":
            segs[-1][1].extend(ix)
        else:
            segs.append(("seq", list(ix)))

    def close() -> None:
        nonlocal cur, held
        if len(cur) >= 2:
            segs.append(("parallel", cur))
        elif cur:
            seq(cur)
        cur, held = [], []
        windows.clear()

    for i, c in enumerate(calls):
        name, args = c.get("name") or "", c.get("args")
        if not isinstance(args, dict) or "_raw" in args:
            close(); seq([i]); continue
        if name == 'computer_use' and not foreground and (h := parallel_target(args)):
            if (cur and not windows) or h in windows:
                close()
            windows.add(h)
            cur.append(i)
            continue
        if windows:
            close()
        if name in _SCOPED_READERS or name in _SCOPED_WRITERS:
            subs = [x for x in args["images"] if isinstance(x, dict)] if isinstance(args.get("images"), list) else [args]
            ps = [p for p in (_call_scope(name, x, cwd) for x in subs) if p is not None]
            if not ps:
                if name in _SCOPED_WRITERS or name in ("read_file",):
                    close(); seq([i]); continue
                cur.append(i); continue   # 看網址的圖、網頁：不碰本機檔
            w = name in _SCOPED_WRITERS
            if any((w or hw) and _overlap(p, h) for p in ps for h, hw in held):
                close()
            held.extend((p, w) for p in ps); cur.append(i); continue
        if name == "delegate_task":
            tasks = [args] + [t for t in (args.get("tasks") or []) if isinstance(t, dict)]
            if any(t.get("mode") == "write" for t in tasks):
                close(); seq([i]); continue
        if name == "memory" and str(args.get("action") or "") == "list":
            cur.append(i); continue
        if name in PARALLEL_SAFE:
            cur.append(i); continue
        close(); seq([i])
    close()
    return segs


# 很快就好的工具：有插話在等也照跑，跳過省不到時間
_QUICK = _SCOPED_READERS | _SCOPED_WRITERS | {
    "todo", "process", "memory", "memory_view", "session_search", "skill_view", "skills_list", "current_time",
    "system_info", "tool_search", "tool_describe", "web_search", "web_extract"}
_LONG_ARGS = 2000


def _soft_stop(calls: list[dict], start: int, groups=()) -> int:
    """不急的插話在等：從第幾個工具起先不跑。會跑比較久的先不跑，它後面的可能要用到它的結果，也一起不跑；
    參數很長的（模型花很久寫出來的）照跑，不然要整份重寫。
    groups：可以同時跑的每一批（例如一次十幾張圖）。插話時正在寫的落在某一批裡，就整批一起跑；參數長度也是整批加起來算。"""
    size = [len(json.dumps(c.get("args"), ensure_ascii=False, default=str)) for c in calls]
    group = {i: g for g in groups for i in g}
    for i in range(len(calls) - 1, start - 1, -1):
        if sum(size[j] for j in group.get(i, (i,))) > _LONG_ARGS:
            start = i + 1
            break
    if start - 1 in group:
        start = group[start - 1][-1] + 1
    return next((i for i in range(start, len(calls)) if calls[i].get("name") not in _QUICK), len(calls))


async def run_tool_batch(calls: list[dict], ctx: TurnContext) -> list[dict]:
    """一般呼叫和延遲載入的工具共用排程，結果照呼叫順序回傳。"""
    results: list = [None] * len(calls)
    keep = _soft_keep(ctx.session_id)
    segs = plan_segments(calls, ctx.cwd)
    groups = [idx for kind, idx in segs if kind == "parallel"]
    stop = len(calls)   # 從這個開始都不跑；跳過一個之後，後面的也不再跑

    def check(i: int) -> None:
        # 使用者插話了：正在跑的工具跑完就好，還沒開始的不跑，模型帶著插話重新決定
        nonlocal stop
        if i >= stop:
            return
        if _user_steer_waiting(ctx.session_id):
            stop = i
        elif _soft_steer_waiting(ctx.session_id):
            stop = _soft_stop(calls, max(i, keep), groups)
        else:
            stop = len(calls)   # 還沒跳過任何一個，那句話就被刪掉了

    for kind, idx in segs:
        if kind == "parallel":
            check(idx[0])
            go = [i for i in idx if i < stop]
            for i, r in zip(go, await asyncio.gather(*[_run_tool(calls[i], ctx) for i in go])):
                results[i] = r
            for i in idx[len(go):]:
                results[i] = await _steer_skip(calls[i], ctx)
        else:
            for i in idx:
                check(i)
                results[i] = await (_run_tool if i < stop else _steer_skip)(calls[i], ctx)
    return results


# 「先問我」模式下不用確認的唯讀工具
SAFE_TOOLS = {"read_file", "search_files", "list_tree", "web_search", "web_extract", "vision_analyze", "view_page", "skill_view", "skills_list",
              # 工具延遲載入的橋接：tool_call 拆開後每一筆照常確認
              "tool_search", "tool_describe", "tool_call"}
_approvals: dict[str, dict] = {}


def pending_approvals() -> list[dict]:
    return [{k: v for k, v in a.items() if k != "future"} for a in _approvals.values()]


def resolve_approval(call_id: str, decision: str) -> bool:
    a = _approvals.get(call_id)
    if not a or a["future"].done():
        return False
    a["future"].set_result(decision)
    return True


def allowed_all(session: dict) -> bool:
    """「這個對話都允許」記在對話裡，重開 WOOF 照樣有效；只認按下時的權限模式，換過模式就不算。"""
    return (session.get("engine_state") or {}).get("allow_all") == (session.get("perm") or "auto")


def set_allow_all(session_id: str) -> dict | None:
    s = store.get_session(session_id) or {}
    es = dict(s.get("engine_state") or {})
    es["allow_all"] = s.get("perm") or "auto"
    return store.update_session(session_id, engine_state=es)


def reset_allow_all(session_id: str) -> None:
    s = store.get_session(session_id) or {}
    es = dict(s.get("engine_state") or {})
    if es.pop("allow_all", None) is not None:
        store.update_session(session_id, engine_state=es)


async def _auto_review(name: str, args: dict, ctx: TurnContext) -> str:
    """設定了「自動審核」模型時，先問它這個動作安不安全。回放行理由；空字串＝要問使用者。
    只給工具名稱、參數、工作目錄，不給對話內容。"""
    model = aux_model("review", None)
    if not model or model.get("provider") not in REG.providers:
        return ""
    raw = json.dumps(args, ensure_ascii=False, indent=1, default=str)
    if len(raw) > 6000:
        return ""  # 參數太長看不完整，交給人
    text = f"工具：{name}\n工作目錄：{ctx.cwd}\n參數：\n{raw}"
    try:
        out = await asyncio.wait_for(
            complete(model, _P("auto_review"), [{"role": "user", "content": [{"type": "text", "text": text}]}]), 30)
    except asyncio.CancelledError:
        raise
    except Exception:
        return ""
    line = (out or "").strip().splitlines()[0].strip() if (out or "").strip() else ""
    if line.upper().startswith("SAFE"):
        try:
            store.log_op(ctx.session_id, "review", name, 0, None, False)
        except Exception:
            pass
        return line[4:].strip(" ：:-—") or "判定安全"
    return ""


async def _approved(call: dict, ctx: TurnContext) -> tuple[bool, str]:
    """權限檢查（woof/perms.py）：回傳（可否執行, 擋下時給模型看的原因）。"""
    from woof import perms

    name, cid = call["name"], call["id"]
    sid = getattr(ctx, "root_session_id", ctx.session_id)
    st = store.get_session(sid) or {}
    if name in ("tool_search", "tool_describe", "tool_call"):  # 延遲載入的橋接；拆開後每一筆照常檢查
        return True, ""
    headless = bool((st.get("engine_state") or {}).get("headless"))
    perm = st.get("perm") or "auto"
    if ctx.session_id != sid:   # 子代理：用它自己派出時記下的權限，不看主對話現在切成什麼
        own = (((store.get_session(ctx.session_id) or {}).get("engine_state") or {}).get("sub") or {}).get("perm")
        perm = own if own in perms.MODES else perm
    r = perms.decide(perm, name, call.get("args") or {}, headless, str(getattr(ctx, "cwd", "") or ""))
    if r["decision"] == "deny":
        return False, _P("perm_denied", reason=r["reason"])
    # 「這個對話都允許」＝使用者對這個對話整個放行，危險指令也算（絕對禁止、黑名單在上面已經擋掉，不受影響）
    if r["decision"] == "auto" or (allowed_all(st) and not r.get("force")):
        return True, ""
    if not headless and not r["reason"].startswith("危險指令") and not r.get("force"):
        verdict = await _auto_review(name, call.get("args") or {}, ctx)
        if verdict:
            await ctx.emit({"type": "notice", "session_id": sid, "text": f"自動審核放行 {name}：{verdict}"})
            return True, ""
    fut = asyncio.get_running_loop().create_future()
    _approvals[cid] = {"session_id": sid, "id": cid, "name": name, "args": call.get("args") or {}, "future": fut,
                       "reason": r["reason"]}
    await ctx.emit({"type": "approval", "session_id": sid, "id": cid, "name": name, "args": call.get("args") or {},
                    "reason": r["reason"]})
    try:
        decision = await fut
    finally:
        _approvals.pop(cid, None)
        await ctx.emit({"type": "approval_done", "session_id": sid, "id": cid})
    if decision == "always":
        s2 = set_allow_all(sid)
        if s2:
            await ctx.emit({"type": "session_updated", "session": s2})
    return decision in ("allow", "always"), "使用者拒絕執行這個工具。不要換寫法、寫成腳本或改用其他工具做同一件事；需要的話問使用者。"


async def _steer_skip(call: dict, ctx: TurnContext) -> dict:
    """使用者插話後還沒開始的工具：不執行，告訴模型原因。"""
    output = _P("steer_skip", name=call["name"])
    await ctx.emit({"type": "tool_end", "session_id": ctx.session_id, "id": call["id"], "name": call["name"],
                    "output": output, "is_error": True, "skipped": True, "ms": 0})
    return {"type": "tool_result", "id": call["id"], "name": call["name"], "output": output, "is_error": True,
            "skipped": True}


async def _run_tool(call: dict, ctx: TurnContext) -> dict:
    name, args, cid = call["name"], call.get("args") or {}, call["id"]
    t0 = time.time()
    await ctx.emit({"type": "tool_start", "session_id": ctx.session_id, "id": cid, "name": name, "args": args})
    tool = REG.tools.get(name)
    is_error = False
    images: list[dict] = []
    # 原地打轉：同一個工具、同樣參數在這一回合已經失敗 2 次，第 3 次不再執行，請模型換方法
    fails = ctx.__dict__.setdefault("tool_fails", {})
    fp = name + json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)[:4000]
    if fails.get(fp, 0) >= 2:
        output, is_error = _P("repeat_fail", name=name, n=fails[fp]), True
        fails[fp] += 1
        ms = 0
        await ctx.emit({"type": "tool_end", "session_id": ctx.session_id, "id": cid, "name": name,
                        "output": output, "is_error": True, "ms": ms})
        return {"type": "tool_result", "id": cid, "name": name, "output": output, "is_error": True}
    if tool is None:
        output, is_error = f"找不到工具：{name}", True
    elif tool.plugin == 'mcp_client' and (getattr(ctx, 'session', {}).get('parent') or
            'mcp_client' in ((getattr(ctx, 'session', {}).get('engine_state') or {}).get('plugins_off') or [])):
        output, is_error = '這個對話沒有開啟 MCP 工具', True
    elif isinstance(args, dict) and "_raw" in args:
        output, is_error = _P("raw_args"), True
    elif not tool_enabled(name, ctx):
        output, is_error = f"工具 {name} 已被停用", True
    elif not (ok := await _approved(call, ctx))[0]:
        output, is_error = ok[1], True
    else:
        try:
            args = await REG.events.pipe("before_tool", args, name, ctx)
            tctx = ToolContext(ctx.session_id, ctx.cwd, ctx.emit, cid)
            tctx.turn = ctx
            if name in _SCOPED_WRITERS and isinstance(args, dict) and args.get("path"):
                # 好幾個子代理同時寫同一個檔：一次寫一個，不會互蓋（不同檔照樣同時寫）
                async with _path_lock(str(args["path"]), ctx.cwd):
                    result = await tool.handler(args, tctx)
            else:
                result = await tool.handler(args, tctx)
            result = await REG.events.pipe("after_tool", result, name, args, ctx)
            if isinstance(result, dict):
                is_error = bool(result.get("is_error"))
                # 工具交給主模型自己看的圖（vision_analyze）：跟著工具結果送，模型不能看圖時由服務商插件轉文字
                images = [i for i in (result.get("images") or []) if isinstance(i, dict) and i.get("path")
                          and Path(i["path"]).is_file()] if not is_error else []
                output = result.get("output", "")
                if not isinstance(output, str):
                    output = json.dumps(output, ensure_ascii=False, indent=1)
            else:
                output = str(result)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            output, is_error = f"{type(e).__name__}: {e}", True
    if _redact.enabled():
        output = _redact.redact(output)  # 金鑰遮罩：送模型、存對話、畫面都看不到完整的 key
    output = _clip(output, cid)
    if is_error:
        fails[fp] = fails.get(fp, 0) + 1
    else:
        fails.pop(fp, None)
    ms = int((time.time() - t0) * 1000)
    if images:
        from woof import viewed
        images = [viewed.settle(snapshot_image(i, ctx.session_id)) for i in images]
    await ctx.emit({"type": "tool_end", "session_id": ctx.session_id, "id": cid, "name": name,
                    "output": output, "is_error": is_error, "ms": ms, **({"images": images} if images else {})})
    try:
        store.log_op(ctx.session_id, "tool", name, ms, None, is_error)
    except Exception:
        pass
    res = {"type": "tool_result", "id": cid, "name": name, "output": output, "is_error": is_error}
    if images:
        res["images"] = images
    return res



# 正在跑的子代理對話（run_subagent 開的）。使用者在那些子對話裡打字＝插話給它，不是開新回合。
AGENT_RUNS: set[str] = set()

_steer: dict[str, list[list[dict]]] = {}
_steer_lock = threading.Lock()


def _steer_file():
    return DATA / "steer_queue.json"


def _save_steer() -> None:
    """排隊中的訊息同步寫到磁碟（呼叫時已持有鎖）：程式重開、當掉也不會丟。"""
    try:
        f = _steer_file()
        live = {k: v for k, v in _steer.items() if v}
        if not live:
            f.unlink(missing_ok=True)
            return
        tmp = f.with_suffix(".tmp")
        tmp.write_text(json.dumps(live, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, f)
    except Exception:
        log.exception("寫入排隊訊息失敗")


def restore_steer() -> list[str]:
    """開程式時把上次沒送出的排隊訊息放回佇列（照原本順序、保留插話／回報的標記），回傳有排隊的對話。
    接回的回合、方案、子代理照常在下一步送進去；沒有要接回的對話，開程式後另開一回合處理，不會被晾著。"""
    f = _steer_file()
    try:
        saved = json.loads(f.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    except Exception:
        log.exception("讀取排隊訊息失敗")
        return []
    with _steer_lock:
        for sid, items in (saved or {}).items():
            if items and store.get_session(sid):
                _steer.setdefault(sid, []).extend(items)
        _save_steer()
        return [k for k, v in _steer.items() if v]


def push_steer(session_id: str, blocks: list[dict], meta: dict | None = None) -> None:
    """執行中排隊的訊息：使用者插話，或內部通知（例如背景指令結束，meta 帶 internal）。
    soft 的記下送出時模型寫到第幾個工具（at）：寫到那個為止的照跑，見 _soft_keep。
    meta 帶 soft＝模型還沒開始就馬上送；正在想、寫回覆或跑工具時等手上的做完。沒帶＝立刻插。
    這一步結束後才寫進資料庫，順序才對；排隊期間同步存在磁碟。"""
    if (meta or {}).get("soft"):
        meta = {**meta, "at": (_CUT.get(session_id) or {}).get("n", 0)}
    with _steer_lock:
        _steer.setdefault(session_id, []).append({"blocks": blocks, "meta": meta})
        _save_steer()
    m = meta or {}
    if m.get("internal"):
        return
    _cut_now(session_id, bool(m.get("soft")))
    _wake(session_id, bool(m.get("soft")))


def _urgent(it: dict) -> bool:
    """要馬上打斷的插話（內部通知、等這一步做完再插的都不算）。"""
    m = it.get("meta") or {}
    return not m.get("internal") and not m.get("soft")


def queue_items(session_id: str) -> list[dict]:
    """畫面上輸入框上方那排：內部通知，和等這一步做完再插的話。"""
    out = []
    for it in peek_steer(session_id):
        m = it.get("meta") or {}
        texts = [b.get("text", "") for b in it["blocks"] if b.get("type") == "text"]
        if m.get("internal"):
            out.append({"text": texts[0] if texts else "", "internal": m["internal"]})
        elif m.get("qid"):
            out.append({"text": texts[-1] if texts else "", "qid": m["qid"], "now": not m.get("soft"),
                        "plain": len(it["blocks"]) == 1 and bool(texts)})
    return out


def all_queues() -> dict[str, list[dict]]:
    with _steer_lock:
        sids = list(_steer)
    return {sid: q for sid in sids if (q := queue_items(sid))}


def hurry_steer(session_id: str) -> bool:
    """「立刻插」：還在等的話不等了，馬上打斷這一步。已經送進去就什麼都不做。"""
    with _steer_lock:
        hit = [it for it in _steer.get(session_id, []) if (it.get("meta") or {}).get("soft")]
        for it in hit:
            it["meta"] = {k: v for k, v in it["meta"].items() if k not in ("soft", "held")} | {"hurried": True}
        if hit:
            _save_steer()
    if hit:
        _cut_now(session_id)
        _wake(session_id)
    return bool(hit)


def drop_steer(session_id: str, qid: str) -> bool:
    """拿掉一則還沒送進去的話；已經送進去回 False。"""
    with _steer_lock:
        q = _steer.get(session_id, [])
        left = [it for it in q if (it.get("meta") or {}).get("qid") != qid]
        if len(left) == len(q):
            return False
        _steer[session_id] = left
        _save_steer()
        return True


def hold_steer(session_id: str) -> None:
    """回合被停掉或出錯：還在等的話留著，使用者按送出、或下次送訊息時才送，重開程式也不自己送。"""
    with _steer_lock:
        for it in _steer.get(session_id, []):
            if (it.get("meta") or {}).get("soft"):
                it["meta"] = {**it["meta"], "held": True}
        _save_steer()


# 工具在等東西（process wait、前景指令）時掛的叫醒鈴：使用者插話就響，工具馬上不等了，不用自己一直查
_WAKE: dict[str, set] = {}


def _wake(session_id: str, soft: bool = False) -> None:
    with _steer_lock:
        bells = list(_WAKE.get(session_id, ()))
    try:
        here = asyncio.get_running_loop()
    except RuntimeError:
        here = None
    for lp, ev, soft_ok in bells:
        if soft and not soft_ok:
            continue
        if lp is here:
            ev.set()
        else:
            lp.call_soon_threadsafe(ev.set)


class steer_bell:
    """with steer_bell(sid) as ev：這段期間使用者插話，ev 就被設起來（已經有插話在排隊的話一開始就是設起來的）。
    soft=True 給單純在等的工具用：不急的插話也叫醒它，停止等待不會弄丟東西。"""

    def __init__(self, session_id: str, soft: bool = False) -> None:
        self.sid = session_id
        self.item = (asyncio.get_running_loop(), asyncio.Event(), soft)

    def __enter__(self) -> asyncio.Event:
        with _steer_lock:
            _WAKE.setdefault(self.sid, set()).add(self.item)
            queued = any(_urgent(it) or (self.item[2] and not (it.get("meta") or {}).get("internal"))
                         for it in _steer.get(self.sid, []))
        if queued:
            self.item[1].set()
        return self.item[1]

    def __exit__(self, *a) -> None:
        with _steer_lock:
            s = _WAKE.get(self.sid)
            if s is not None:
                s.discard(self.item)
                if not s:
                    _WAKE.pop(self.sid, None)


# 一步內只要開始思考、寫回覆或工具，就保持忙碌到串流結束。n 是正在寫的工具序號。
# 一般插話等手上的做完；立刻插才會中斷已開始的工作。
_CUT: dict[str, dict] = {}


def _cut_now(session_id: str, soft: bool = False) -> None:
    it = _CUT.get(session_id)
    if not it:
        return

    def go() -> None:
        if _CUT.get(session_id) is it and not it["cut"] and not (soft and it["busy"]):
            it["cut"] = True
            it["task"].cancel()

    loop = it["task"].get_loop()
    try:
        here = asyncio.get_running_loop()
    except RuntimeError:
        here = None
    if here is loop:
        go()
    else:
        loop.call_soon_threadsafe(go)


def requeue_steer(session_id: str, items: list[dict]) -> None:
    with _steer_lock:
        _steer.setdefault(session_id, [])[:0] = items
        _save_steer()


def peek_steer(session_id: str) -> list[dict]:
    with _steer_lock:
        return list(_steer.get(session_id, []))


def pop_steer(session_id: str) -> list[dict]:
    with _steer_lock:
        out = _steer.pop(session_id, [])
        if out:
            _save_steer()
        for it in out:   # 排隊用的記號不寫進對話
            if it.get("meta"):
                it["meta"] = {k: v for k, v in it["meta"].items() if k not in ("soft", "qid", "held", "at")}
        return out


def _user_steer_waiting(session_id: str) -> bool:
    """排隊裡有要馬上打斷的插話（內部通知、不急的插話不算，那些等這一步寫完再送）。"""
    with _steer_lock:
        return any(_urgent(it) for it in _steer.get(session_id, ()))


def _soft_steer_waiting(session_id: str) -> bool:
    """排隊裡有不急的插話：手上這個工具做完就送。"""
    with _steer_lock:
        return any((it.get("meta") or {}).get("soft") for it in _steer.get(session_id, ()))


def _soft_keep(session_id: str) -> int:
    """工具開跑前就在等的不急插話：這一步的前幾個工具照跑。送出時模型正在寫的那個（和它前面的）做完才插，至少一個，寫好的不白寫。"""
    with _steer_lock:
        at = [int(m.get("at") or 0) for it in _steer.get(session_id, ()) if (m := it.get("meta") or {}).get("soft")]
    return max(1, min(at)) if at else 0


async def flush_steer(session_id: str, emit) -> bool:
    """把排隊的訊息寫進資料庫。放在目前這步的回覆之後，順序才對。"""
    batch = pop_steer(session_id)
    if not batch:
        return False
    for it in batch:
        m = store.add_message(session_id, "user", it["blocks"], it.get("meta"))
        await emit({"type": "message", "session_id": session_id, "message": m})
    await emit({"type": "queue", "session_id": session_id, "items": []})
    return True


FROM_PARENT = {"subagent_task", "subagent_followup", "review_request", "expand_request"}   # 子對話裡主模型交辦的


def _tag_name(key: str) -> str:
    return _P(key).strip().strip("【】").split("：")[0].strip()


def _tagged(key: str, content: list[dict]) -> list[dict]:
    """開頭一行標記（含簡短說明）、結尾【/名稱】（帶 _wrap，摘要、重述時略過）。"""
    head = _P(key).strip()
    return [{"type": "text", "text": head, "_wrap": True}, *content,
            {"type": "text", "text": f"【/{_tag_name(key)}】", "_wrap": True}]


def _defang(text: str) -> str:
    """工具輸出（網頁、檔案、指令結果）裡長得像 WOOF 標記的字換掉括號，假冒不了使用者、主模型或內部指令。"""
    if not text or "【" not in text:
        return text
    for n in {_tag_name("user_tag"), _tag_name("steer_tag"), _tag_name("parent_tag"), "內部指令"}:
        text = text.replace(f"【{n}", f"〔{n}").replace(f"【/{n}", f"〔/{n}")
    return text


def _defang_out(out):
    """工具結果可能是純文字，也可能是圖文混合的清單（MCP、看圖）：裡面的文字都要處理。"""
    if isinstance(out, str):
        return _defang(out)
    if isinstance(out, list):
        return [{**x, "text": _defang(x["text"])} if isinstance(x, dict) and isinstance(x.get("text"), str) else x for x in out]
    return out


def _user_tag_from(session_id: str, rows: list[dict]) -> int:
    """從哪一則訊息起加標記。有這個功能以前的對話，從現在最後一則起：已經送過的訊息一個字都不改，快取和 Claude 的思考才不會斷。"""
    s = store.get_session(session_id) or {}
    es = s.get("engine_state") or {}
    if "utag_from" not in es:
        es = dict(es)
        # 還沒回過的新對話全部標；舊對話從最後一則起
        es["utag_from"] = max((int(m["id"]) for m in rows), default=0) if any(m["role"] == "assistant" for m in rows) else 0
        store.update_session(session_id, engine_state=es)
    return int(es["utag_from"])


def _with_note(message: dict, text: str) -> dict:
    return {**message, "content": [*message["content"], {"type": "note", "text": text}]}


def history(session_id: str) -> list[dict]:
    from woof.agent import internal

    out = []
    rows = store.get_messages(session_id)
    tag_from = _user_tag_from(session_id, rows)
    is_child = bool((store.get_session(session_id) or {}).get("parent"))
    for i, m in enumerate(rows):
        content, meta = m["content"], m.get("meta") or {}
        if m["role"] == "assistant" and meta.get("steered") and all(b.get("type") == "thinking" for b in content):
            continue   # 只有半截思考：畫面上看得到，送出去會變成空訊息；內容由下一則 cut_think 帶給模型
        kind = meta.get("internal") if m["role"] == "user" else None
        tag = m["role"] == "user" and int(m["id"]) >= tag_from
        # 訊息前後加標記，模型才分得出是誰說的、到哪結束（插話、回報接在工具結果後面，不標會被當成工具輸出）。存的原文不變
        if kind and tag and is_child and kind in FROM_PARENT:
            content = _tagged("parent_tag", content)    # 子對話：主模型交辦的，照做
        elif kind:
            content = internal.for_model(kind, content)
            if tag:
                content = [*content, {"type": "text", "text": "【/內部指令】", "_wrap": True}]
        elif m["role"] == "tool" and int(m["id"]) >= tag_from:
            content = [{**b, "output": _defang_out(b["output"])} if b.get("type") == "tool_result" else b for b in content]
        elif m["role"] == "user":
            if tag:
                content = _tagged("steer_tag" if meta.get("steer") else "user_tag", content)
            if meta.get("note"):
                content = [*content, {"type": "text", "text": meta["note"]}]  # 設定變更附在最後（標記外面，不算使用者說的）
        if m["role"] == "assistant" and meta.get("handoff") and out:
            out[-1] = _with_note(out[-1], meta["handoff"])
        out.append({"id": m["id"], "role": m["role"], "content": content, "meta": meta, "created": m.get("created")})
        # 工具呼叫沒有對應結果（工具執行中程式被關掉）：補上「沒有結果」，否則 API 會拒絕整段對話
        if m["role"] == "assistant":
            ids = [b["id"] for b in content if b.get("type") == "tool_call"]
            nxt = rows[i + 1] if i + 1 < len(rows) else None
            got = {b.get("id") for b in (nxt or {}).get("content") or [] if b.get("type") == "tool_result"} \
                if nxt and nxt["role"] == "tool" else set()
            miss = [c for c in content if c.get("type") == "tool_call" and c["id"] not in got]
            if ids and miss:
                fill = [{"type": "tool_result", "id": c["id"], "name": c.get("name", ""), "is_error": True,
                         "output": _missing_result(session_id, c, m, nxt)} for c in miss]
                if got:
                    nxt["content"] = list(nxt["content"]) + fill  # 只缺一部分：併進原本的工具訊息（rows 是新讀的，不影響資料庫）
                else:
                    out.append({"id": m["id"], "role": "tool", "content": fill, "meta": {"synthetic": True}})
    return out


def _missing_result(session_id: str, call: dict, msg: dict, nxt: dict | None) -> str:
    """工具執行到一半程式被關掉時補的結果。派子代理那種要照實說派出了哪些（它們重開後自動接回），不能叫模型重派。"""
    if call.get("name") == "delegate_task":
        t0 = float(msg.get("created") or 0) - 1
        t1 = float((nxt or {}).get("created") or 9e18)
        kids = [k for k in store.child_sessions(session_id) if t0 <= float(k.get("created") or 0) <= t1]
        if kids:
            names = "；".join(f"{k['id']}（{str(k.get('title') or '')[:30]}）"
                             + ("，還在跑" if k["id"] in BG_BY_SID and not BG_BY_SID[k["id"]].done() else "")
                             for k in reversed(kids))
            return (f"這次派工途中程式被關閉，但已經派出這些子代理：{names}。程式重開後它們自動接回，做完會照樣回報；"
                    "不要重派。要改方向帶 session_id 追加要求，不需要了帶 session_id 加 stop=true 停")
    return "沒有結果：工具執行到一半，程式被關閉或中斷。需要的話重新執行。"


# 模型說「上下文太長」的錯誤字樣（各家說法不同）
_OVERFLOW_PAT = (
    "context length", "context size", "maximum context", "context window", "context_length_exceeded",
    "prompt is too long", "prompt too long", "input is too long", "too many tokens", "reduce the length",
    "max_model_len", "maximum model length", "exceeds the maximum number of input tokens", "token limit",
    "超过最大长度", "上下文长度", "超過最大長度",
)


def _status(e: Exception):
    return getattr(e, "status_code", None) or getattr(getattr(e, "response", None), "status_code", None)


def is_too_large_error(e: Exception) -> bool:
    s = str(e).lower()
    return _status(e) == 413 or "payload too large" in s or "request entity too large" in s or "error code: 413" in s


_TRANSIENT_STATUS = {408, 409, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 529}
_TRANSIENT_PAT = ("timed out", "timeout", "connection", "overloaded", "temporarily", "try again", "server disconnected",
                  "eof occurred", "reset by peer", "bad gateway", "service unavailable", "remoteprotocolerror")


def is_transient_error(e: Exception) -> bool:
    """暫時性錯誤：等一下重送可能就好。金鑰、格式、額度、內容政策這類重送也一樣的不算。"""
    if is_too_large_error(e) or is_overflow_error(e) or refusal.of_error(e):
        return False
    if isinstance(e, TimeoutError):
        return True
    code = _status(e)
    if code is not None:
        return int(code) in _TRANSIENT_STATUS
    if type(e).__name__ in ("APIConnectionError", "APITimeoutError", "ConnectError", "ReadTimeout", "ReadError",
                            "RemoteProtocolError", "TimeoutError", "ConnectionResetError"):
        return True
    s = f"{type(e).__name__} {e}".lower()
    return any(p in s for p in _TRANSIENT_PAT)


def api_retries() -> int:
    """API 暫時性錯誤自動重試幾次（設定 → 一般；config.toml 的 api_retries），預設 3。"""
    try:
        return max(0, min(10, int(REG.config.get("api_retries", 3))))
    except (TypeError, ValueError):
        return 3


def retry_wait(e: Exception, n: int) -> int:
    """第 n 次重試等幾秒：3、6、12、24、48，最多 60；服務商有說 Retry-After 就照它（最多 120）。"""
    import random

    ra = None
    try:
        ra = float(getattr(getattr(e, "response", None), "headers", {}).get("retry-after") or 0)
    except (TypeError, ValueError, AttributeError):
        ra = None
    if ra and ra > 0:
        return int(min(ra, 120)) or 1
    return max(1, min(60, int(3 * 2 ** (n - 1) * random.uniform(0.85, 1.15))))


class StallTimeout(TimeoutError):
    """模型連線卡住：開始回應前或回應中途太久沒有任何資料。算暫時性錯誤，照「API 失敗自動重試」重送。"""


# 主回合呼叫模型時設成 0：SDK 自己不重試，失敗全交給 WOOF 重試（畫面看得到第幾次、為什麼）。
# 輔助模型（標題、審核、壓縮等）沒設，照模型商的 max_retries（預設 2）
SDK_RETRIES: contextvars.ContextVar[int | None] = contextvars.ContextVar("woof_sdk_retries", default=None)


def sdk_retries(model: dict, default: int = 2) -> int:
    """服務商插件建 SDK client 時用的重試次數。"""
    v = SDK_RETRIES.get()
    if v is not None:
        return v
    try:
        return int(model.get("max_retries", default))
    except (TypeError, ValueError):
        return default


THINK_WAIT = 900   # 模型已經在想、但服務商扣著內容不送時，最多等幾秒。真的斷線由連線層的保持連線發現，不靠這個
THINK_LOST = 60    # 想了超過這麼多秒才失敗，就算白想一次：重送要從頭想、再花一次額度，見 give_up


class Wait:
    """卡住偵測：每收到一筆資料呼叫 seen()，回傳接下來最多等幾秒（0＝不限）。
    還沒回應用 first，開始回應後用 idle；模型在想但看不到內容（hidden）時可能很久沒動靜，至少等 THINK_WAIT，不砍掉重想。"""

    def __init__(self, first: int, idle: int) -> None:
        self.first, self.idle = first, idle
        self.got = False     # 收到過模型的資料了沒（服務商自己的提示不算）
        self.quiet = False   # 正在想，內容還沒送來
        self._w = None
        self.t0 = time.monotonic()

    def lost(self, e: Exception) -> bool:
        """失敗時是不是已經想了一陣子（在 e 上記 lost，呼叫端照它決定要不要重送）。"""
        e.lost = self.quiet and time.monotonic() - self.t0 > THINK_LOST
        return e.lost

    def seen(self, ev: dict) -> int:
        t, w = ev.get("type"), ev.get("writing")
        if t in ("text_delta", "thinking_delta", "message"):
            self.got = True
        if "hidden" in ev:
            self.quiet = ev["hidden"]
        elif t == "text_delta" or (w and w != self._w):
            self.quiet = False
        self._w = w or self._w
        lim = self.limit()
        return lim + 60 if lim and t == "notice" else lim   # 服務商在限流等待、換 key 時多給 60 秒

    def limit(self) -> int:
        lim = self.idle if self.got else self.first
        return max(lim, THINK_WAIT) if lim and self.quiet else lim

    def why(self) -> str:
        return f"{'回應中途' if self.got or self.quiet else '開始回應前'} {self.limit()} 秒沒有動靜"


def give_up(e: Exception, losts: int) -> bool:
    """白想的不照一般次數重試，免得一直從頭想、額度一直花：等到上限的不重送，斷線的只重送一次。losts＝連這次白想了幾次。"""
    return bool(getattr(e, "lost", False)) and (isinstance(e, StallTimeout) or losts > 1)


def wait_limits(est_tokens: int, retry: int = 0) -> tuple[int, int]:
    """這一步等模型的上限（設定 → 一般；config.toml 的 first_timeout、idle_timeout、retry_extra），0＝不限。
    開始回應前：first_timeout 秒，再加上下文每 1000 token 多等 1 秒（上下文長，模型讀完要比較久）；
    第 n 次重試再多等 retry_extra × n 秒（填充本來就慢的話，每次都等一樣久只會一直逾時）；
    開始回應後：連續 idle_timeout 秒完全沒收到資料（思考也算資料）就當卡住。"""
    def num(k: str, d: int) -> int:
        try:
            return max(0, min(3600, int(REG.config.get(k, d))))
        except (TypeError, ValueError):
            return d
    first, idle = num("first_timeout", 60), num("idle_timeout", 120)
    return (first + max(0, int(est_tokens)) // 1000 + num("retry_extra", 60) * max(0, retry) if first else 0), idle


def retry_extra() -> int:
    try:
        return max(0, min(3600, int(REG.config.get("retry_extra", 60))))
    except (TypeError, ValueError):
        return 60


def _short_err(e: Exception) -> str:
    code = _status(e)
    msg = str(getattr(e, "message", "") or e).strip().splitlines()[0][:120] if str(e).strip() else type(e).__name__
    return f"HTTP {code}：{msg}" if code and str(code) not in msg else msg


def _has_tool_images(messages: list[dict]) -> bool:
    return any(_pictures(m) for m in messages)


def is_overflow_error(e: Exception) -> bool:
    s = str(e).lower()
    return any(p in s for p in _OVERFLOW_PAT)


async def _compact_now(ctx: TurnContext, force: bool, reason: str = "") -> bool:
    """回合進行中壓縮（context 插件的 mid_turn 掛鉤）。force＝已經超出上下文，不看門檻一定壓。"""
    ctx.mid_turn, ctx.force_compact, ctx.compact_reason = True, force, reason
    try:
        done = await REG.events.collect("mid_turn", ctx)
    finally:
        ctx.mid_turn, ctx.force_compact = False, False
    return any(done)


async def _add_internal(ctx: TurnContext, kind: str, text: str) -> None:
    from woof.agent.internal import meta as _imeta
    nm = store.add_message(ctx.session_id, "user", [{"type": "text", "text": text}], _imeta(kind))
    await ctx.emit({"type": "message", "session_id": ctx.session_id, "message": nm})


def mark_interrupted(session_id: str, reason: str, kind: str) -> dict | None:
    """記下「這一回合沒做完」：前端顯示「繼續」，下一回合開始時清掉。"""
    st = store.get_session(session_id)
    if not st:
        return None
    es = dict(st.get("engine_state") or {})
    es["interrupted"] = {"reason": reason, "kind": kind, "at": time.time()}
    return store.update_session(session_id, engine_state=es)


def clear_interrupted(session_id: str) -> dict | None:
    st = store.get_session(session_id)
    es = dict((st or {}).get("engine_state") or {})
    if "interrupted" not in es:
        return None
    es.pop("interrupted", None)
    return store.update_session(session_id, engine_state=es)


def apply_pending(session: dict | None) -> dict | None:
    """套用排隊中的插件開關：只在這個對話的系統提示詞本來就會重組時做（壓縮過、提示詞覆寫或模型換過）。

    中途改 plugins_off 會改到 prompt_fp，讓模型的前綴快取整段失效；改成排隊，
    等下一次重組（ compress_count 改變、或 fp 本來就不同）再一次套用，不多花一次快取。
    """
    # 從資料庫重新讀：呼叫端手上的 session 可能是 await 之前讀的，期間壓縮寫進去的摘要不能被蓋掉
    fresh = store.get_session(session["id"]) if session else None
    es = dict((fresh or session or {}).get("engine_state") or {})
    off = es.pop("pending_off", None)
    gen = es.pop("pending_gen", None)
    if off is None:
        return session
    es["plugins_off"] = [str(x) for x in off]
    es["preset_gen"] = gen
    return store.update_session(session["id"], engine_state=es) or session


def pending_off(session: dict | None) -> list[str]:
    """這個對話還沒套用的插件開關（面板顯示用）。"""
    return [str(x) for x in ((session or {}).get("engine_state") or {}).get("pending_off") or []]


def _speed(t_req: float, t_first: float | None, out_tok, text_buf: dict, in_tok=None, cache_tok=None) -> dict:
    """這一步的生成速度，存在助理訊息的 meta：out_tok（輸出 token，含思考）、gen_s（第一個字到最後一個字）、
    ttft_s（送出到第一個字）、in_tok（這一步送進去的上下文 token，含快取）、cache_tok（其中命中快取的）。
    填充速度＝in_tok／ttft_s。服務商沒回用量時輸出用字數估，標 tok_est；沒回輸入用量就不記 in_tok。"""
    end = time.time()
    if t_first is None:
        return {}
    d = {"gen_s": round(max(end - t_first, 0.0), 2), "ttft_s": round(t_first - t_req, 2)}
    if in_tok:
        d["in_tok"] = int(in_tok)
        if cache_tok is not None:
            d["cache_tok"] = int(cache_tok)
    if out_tok:
        d["out_tok"] = int(out_tok)
    else:
        from woof.tokens import estimate_text

        d["out_tok"] = estimate_text(text_buf.get("text", "") + text_buf.get("thinking", ""))
        d["tok_est"] = True
    return d


async def _stop_refused(ctx: TurnContext, info: dict) -> None:
    """被安全過濾器擋下：把封禁原因存成這一步的回覆，這一回合到此為止。"""
    ctx.refused = refusal.reason(info)
    text = _redact.redact(refusal.notice(info, ctx.model_cfg.get("label") or ctx.model_cfg["id"]))
    m = store.add_message(ctx.session_id, "assistant", [{"type": "text", "text": text}],
                          {"model": ctx.model_cfg["id"], "stop_reason": "refusal", "refusal": info})
    await ctx.emit({"type": "message", "session_id": ctx.session_id, "message": m})


async def run_model_loop(ctx: TurnContext) -> None:
    provider = REG.providers[ctx.model_cfg["provider"]]
    nudged = False  # 工具結果後模型給空內容，只請它文字總結一次
    overflow_retry = 0
    big_retry = 0        # 413（請求太大）：壓縮後再送
    losts = 0            # 這一步白想了幾次（想很久才失敗），見 give_up
    api_retry = 0        # 連線／伺服器暫時性錯誤：等一下重送同一步（每一步成功就歸零）
    retry_log: list[dict] = []   # 這一步重試過的原因，存進訊息 meta，訊息下方顯示「重試 N 次」
    ctx.fell_back = getattr(ctx, "fell_back", False)
    ctx.refused = None   # 這次被安全過濾器擋下的原因；方案流程看到就整個停下
    ctx.cont_counts = getattr(ctx, "cont_counts", None) or {}
    if not ctx.session.get("parent"):
        # 一回合＝最近一則使用者訊息起算（方案模式每做一項 TODO 是一回合）；子代理每回合上限、改檔快照都靠它
        ctx.turn_mid = store.last_user_id(ctx.session_id) or ctx.turn_mid
    max_steps = MAX_STEPS
    for p in await REG.events.collect("max_steps", ctx):
        max_steps = int(p) if int(p) > 0 else 0  # 0＝不限
    ctx.max_steps = max_steps
    for _step in (range(max_steps) if max_steps else itertools.count()):
        ctx.step = _step
        if _step:
            # 回合進行中也看用量：工具結果一直疊上去時，先壓縮再送，不等爆掉
            await _compact_now(ctx, False)
        if max_steps >= 20 and _step == max_steps - 5:
            # 快到步數上限：先提醒模型收尾，不要做到一半被硬切
            await _add_internal(ctx, "steps_low", _P("steps_low", left=5, total=max_steps))
        if _step:   # 剛才壓縮、補問的時候送到的話：這一步就帶進去，不用再等一步
            await flush_steer(ctx.session_id, ctx.emit)
        system = await system_for(ctx)
        sig0 = req_sig(ctx.session_id)
        hist = await asyncio.to_thread(history, ctx.session_id)   # 長對話要讀一陣子：放旁邊跑，不卡住圖片和其他畫面
        if getattr(ctx, "_call_ids", None) is None:
            ctx._call_ids = _call_ids(hist)
        through = hist[-1]["id"] if hist else 0
        messages = await REG.events.pipe("before_request", hist, ctx)
        messages = trim_images(ctx.session_id, messages)
        if image_overflow(messages):
            if not await _compact_now(ctx, True, '工具圖片超過張數或容量上限'):
                raise RuntimeError('工具圖片已達上限，請在上下文面板完成壓縮後繼續。')
            system = await system_for(ctx)
            sig0 = req_sig(ctx.session_id)
            hist = await asyncio.to_thread(history, ctx.session_id)
            through = hist[-1]['id'] if hist else 0
            messages = trim_images(ctx.session_id, await REG.events.pipe('before_request', hist, ctx))
            if image_overflow(messages):
                raise RuntimeError('圖片仍超出傳輸上限，請減少一次回傳的圖片量。')
        messages = strip_stale_thinking(ctx.session_id, messages, ctx.model_cfg)
        if vision_route() == "aux" and has_images(messages):
            # 設成一律用看圖模型：貼的圖、工具附的圖都先轉成文字，主模型只收文字（同一張圖的描述有快取，每一步不重看）
            messages = await describe_images(messages)
        specs = await tool_specs_for(ctx)
        # 備用模型接手或重開接續：設定變更仍附在最後，跟接手的回覆一起存。
        # 每一步都比對：第一步可能重試或被插話收掉，還沒存進歷史就要再附一次。
        handoff = ""
        if messages and messages[-1]["role"] in ("user", "tool"):
            state = (store.get_session(ctx.session_id) or {}).get("engine_state") or {}
            told = dict(state.get("told") or {})
            if change := _model_change(ctx.model_cfg, told):
                handoff = _settings_text([change], told)
                messages = [*messages[:-1], _with_note(messages[-1], handoff)]
        # 壓縮沿用快取用：記下這一步實際送出的內容（只放記憶體）
        LAST_REQ[ctx.session_id] = {"system": system, "messages": messages, "specs": specs, "effort": ctx.effort,
                                    "model": ctx.model_cfg.get("id"), "through": through, "at": time.time(),
                                    "sig": sig0}
        if len(LAST_REQ) > 50:
            LAST_REQ.pop(next(iter(LAST_REQ)))
        cachediag.SESSION.set(ctx.session_id)
        cachediag.KIND.set("turn")
        final: dict | None = None
        partial: list[dict] = []
        text_buf = {"text": "", "thinking": ""}
        t_req, t_first, out_tok = time.time(), None, None
        in_tok = cache_tok = cache_write_tok = reuse = None
        from woof.tokens import estimate_messages, estimate_text, estimate_tools
        est_tok = estimate_messages(messages) + estimate_tools(specs) + estimate_text(system)
        first_s, idle_s = wait_limits(est_tok, api_retry)
        await ctx.emit({"type": "step_wait", "session_id": ctx.session_id, "first_s": first_s, "idle_s": idle_s,
                        "first_base": wait_limits(0)[0], "ctx_tok": est_tok, "retry_add": retry_extra() * api_retry if first_s else 0,
                        "retry": api_retry, "retries": api_retries()})
        writer = None   # 正在寫的工具參數（woof.writing）：中途被收掉時存成草稿
        w_key = None   # 畫面上顯示的「正在寫哪個工具、哪個檔」
        t_data = 0.0   # 上次送 step_data 的時間：模型在寫工具參數這種畫面上看不到字的資料，也讓畫面知道它有在動
        tmo = None
        stall = Wait(first_s, idle_s)
        sdk_tok = SDK_RETRIES.set(0)
        cut = False
        cut_it = _CUT[ctx.session_id] = {"task": asyncio.current_task(), "cut": False, "busy": False, "n": 0}
        if _user_steer_waiting(ctx.session_id) or _soft_steer_waiting(ctx.session_id):
            _cut_now(ctx.session_id)
        try:
            # 卡住偵測：開始回應前等 first_s 秒，之後每收到一筆資料就重新算 idle_s 秒；逾時丟 StallTimeout 走下面的重試
            async with asyncio.timeout(first_s or None) as tmo:
                gen = provider.stream(
                    model=ctx.model_cfg, system=system, messages=messages,
                    tools=specs, effort=ctx.effort,
                )
                async for ev in gen:
                    t = ev.get("type")
                    now = asyncio.get_running_loop().time()
                    # 有任何資料（含 alive：工具參數之類不會變成字的）就重新起算
                    was, lim = stall.quiet, stall.seen(ev)
                    tmo.reschedule(now + lim if lim else None)
                    w, writer = ev.get("writing"), ev.get("writer") or writer
                    if w or ev.get("hidden") or t in ("thinking_delta", "text_delta", "message"):
                        cut_it["busy"] = True
                    if w:
                        cut_it["n"] = w["n"]
                    key = (w["n"], w["path"]) if w else w_key
                    if t not in ("text_delta", "thinking_delta", "usage", "notice") and (now - t_data >= 2 or key != w_key or was != stall.quiet):
                        t_data, w_key = now, key
                        await ctx.emit({"type": "step_data", "session_id": ctx.session_id} | ({"writing": w} if w else {})
                                       | ({"think": lim or -1} if stall.quiet else {}))
                    if t_first is None and t in ("text_delta", "thinking_delta"):
                        t_first = time.time()
                    if t in ("text_delta", "thinking_delta"):
                        kind = "text" if t == "text_delta" else "thinking"
                        text_buf[kind] += ev["text"]
                        await ctx.emit({"type": "delta", "session_id": ctx.session_id, "kind": kind, "text": ev["text"]})
                    elif t == "usage":
                        usage = {k: ev.get(k) for k in ("input_tokens", "output_tokens", "cache_read", "cache_write", "reasoning_tokens")}
                        out_tok = ev.get("output_tokens") or out_tok
                        in_tok = ev.get("input_tokens") or in_tok
                        cache_tok = ev["cache_read"] if ev.get("cache_read") is not None else cache_tok
                        cache_write_tok = ev["cache_write"] if ev.get("cache_write") is not None else cache_write_tok
                        from woof.tokens import window_of
                        usage["context_window"] = window_of(ctx.model_cfg, ctx.session_id) or None
                        # input_tokens 已含快取讀寫；上下文用量＝輸入＋輸出。through＝這次請求包含到哪一則（用量錨點）
                        usage["context_used"] = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
                        usage["through"] = through
                        reuse = cachediag.finish(ctx.session_id, in_tok, cache_tok, cache_write_tok)
                        if reuse:
                            usage["cache_reuse"] = reuse
                        # 送出後背景剛好壓縮完：這份是壓縮前的用量，不拿來當錨點（否則會以為又該壓縮）
                        if req_sig(ctx.session_id) == sig0:
                            await ctx.emit({"type": "usage", "session_id": ctx.session_id, **usage})
                            st = store.get_session(ctx.session_id) or {}
                            es = st.get("engine_state") or {}
                            es["usage"] = usage
                            store.update_session(ctx.session_id, engine_state=es)
                        store.log_usage(ctx.session_id, ctx.model_cfg.get("id"), usage)
                    elif t == "notice":
                        await ctx.emit({"type": "notice", "session_id": ctx.session_id, "text": ev.get("text", "")})
                    elif t == "message":
                        final = ev
            if final is None:
                raise RuntimeError("模型沒有回傳完整訊息")
        except asyncio.CancelledError:
            # 使用者插話：只收掉這一步（不是停止），已出的字留著，下面把插話交給模型接著想
            if not (cut_it["cut"] and asyncio.current_task().uncancel() == 0):
                if text_buf["thinking"]:
                    partial.append({"type": "thinking", "text": text_buf["thinking"]})
                drafts = writer.save(ctx.session_id) if writer else []
                if text_buf["text"] or drafts:
                    note = "（已停止）" + (f"\n\n還沒執行的內容已存成草稿：\n{writing.lines(drafts)}" if drafts else "")
                    partial.append({"type": "text", "text": (text_buf["text"] + "\n\n" + note).strip()})
                if partial:
                    m = store.add_message(ctx.session_id, "assistant", partial, {"model": ctx.model_cfg["id"], "stopped": True})
                    await ctx.emit({"type": "message", "session_id": ctx.session_id, "message": m})
                raise
            cut = True
        except Exception as e:
            if _CUT.get(ctx.session_id) is cut_it:   # 處理錯誤（等重試、壓縮）時不收；重送這一步會重新登記
                _CUT.pop(ctx.session_id)
            if cut_it["cut"]:
                # 插話收掉時連線跟著斷，有的服務商回成一般錯誤：一樣當成插話
                asyncio.current_task().uncancel()
                cut = True
            else:
                name = ctx.model_cfg.get("label", ctx.model_cfg["id"])
                if isinstance(e, TimeoutError) and tmo is not None and tmo.expired():
                    e = StallTimeout(stall.why())
                losts += stall.lost(e)
                blocked = refusal.of_error(e)
                if blocked:   # 內容被擋：不重試、不壓縮、不換備用模型
                    await _stop_refused(ctx, blocked)
                    return
                # 已達思考等待或重送上限，這一步就結束，後面只處理還能繼續的錯誤。
                if give_up(e, losts):
                    mins = max(1, round((time.monotonic() - stall.t0) / 60))
                    raise StallTimeout(f"{name} 想了 {mins} 分鐘，" + ("內容一直沒送來" if isinstance(e, StallTimeout) else
                                       f"連線又斷了（{_short_err(e)}），已經重送過一次") +
                                       "。為了不再白花額度，先停在這裡；要接著做就送「繼續」") from None
                if is_too_large_error(e) and not text_buf['text'] and big_retry < 1:
                    big_retry += 1
                    await ctx.emit({'type': 'notice', 'session_id': ctx.session_id,
                                    'text': f'{name} 回 413，將圖片和上下文一起壓縮後重送。'})
                    if await _compact_now(ctx, True, '請求太大（413）'):
                        continue
                # 連線中斷、逾時、伺服器 5xx、限流：還沒輸出正文就等一下重送同一步，次數在「設定 → 一般」
                if is_transient_error(e) and not text_buf["text"] and api_retry < api_retries():
                    api_retry += 1
                    wait = retry_wait(e, api_retry)
                    why = _short_err(e)
                    retry_log.append({"reason": why, "wait": wait})
                    await ctx.emit({"type": "notice", "session_id": ctx.session_id,
                                    "retry": {"n": api_retry, "max": api_retries(), "wait": wait, "reason": why},
                                    "text": f"{name} 暫時失敗（{why}），{wait} 秒後自動重試（{api_retry}/{api_retries()}）"})
                    await asyncio.sleep(wait)
                    continue
                # 上下文超出模型上限：壓縮後重送這一步（最多兩次），不讓整個回合中斷
                if is_overflow_error(e) and not text_buf["text"] and overflow_retry < 2:
                    overflow_retry += 1
                    from woof import limits

                    if limits.is_local(str(ctx.model_cfg.get("base_url") or "")):
                        # 本機伺服器可能換了較小的上下文重開：先重查實際大小，壓縮才照新的算
                        limits.forget_seen(ctx.model_cfg["id"])
                        await limits.refresh(ctx.model_cfg, None)
                    await ctx.emit({"type": "notice", "session_id": ctx.session_id,
                                    "text": "上下文超出模型上限，先壓縮再重送這一步…"})
                    if await _compact_now(ctx, True, "上下文超出模型上限"):
                        continue
                # 這一步還沒輸出正文就失敗（服務商自己的重試、換 key、限流等待都用完了）：
                # 回合中途也改用備用模型接著做，前面的工具結果都保留；每回合只換一次
                fb = None if ctx.fell_back or text_buf["text"] else aux_model("fallback", None)
                if fb and fb["id"] != ctx.model_cfg["id"] and fb.get("provider") in REG.providers:
                    old = ctx.model_cfg.get("label", ctx.model_cfg["id"])
                    ctx.fell_back = True
                    ctx.model_cfg, ctx.effort = fb, fb.get("default_effort")
                    provider = REG.providers[fb["provider"]]
                    await ctx.emit({"type": "notice", "session_id": ctx.session_id,
                                    "text": f"{old} 失敗（{str(e)[:160]}），這一回合改用備用模型 {fb.get('label', fb['id'])} 接著做"})
                    continue
                if isinstance(e, StallTimeout):
                    raise StallTimeout(f"{name} {e}" + (f"，已自動重試 {api_retry} 次" if api_retry else "")
                                       + "。等待時間在「設定 → 一般」調整") from None
                raise
        finally:
            SDK_RETRIES.reset(sdk_tok)
            if _CUT.get(ctx.session_id) is cut_it:
                _CUT.pop(ctx.session_id)

        store.log_op(ctx.session_id, "model", ctx.model_cfg.get("id"), (time.time() - t_req) * 1000,
                     (t_first - t_req) * 1000 if t_first else None)
        api_retry = big_retry = losts = 0
        if cut:
            part, thought = [], text_buf["thinking"].strip()
            if thought:
                part.append({"type": "thinking", "text": text_buf["thinking"]})
            if text_buf["text"].strip():
                part.append({"type": "text", "text": text_buf["text"]})
            if part:
                m = store.add_message(ctx.session_id, "assistant", part, {"model": ctx.model_cfg["id"], "steered": True})
                await ctx.emit({"type": "message", "session_id": ctx.session_id, "message": m})
            if thought:   # 沒寫完的思考沒有簽章，服務商不收：改用文字交給模型，不用從頭想
                if len(thought) > 24000:
                    thought = "…" + thought[-24000:]
                await _add_internal(ctx, "cut_think", _P("cut_think", thinking=thought))
            if drafts := writer.save(ctx.session_id) if writer else []:
                last = drafts[-1]
                tail = "" if last["done"] else f"最後一個寫到這裡：「…{last['tail']}」\n"
                await _add_internal(ctx, "draft", _P("draft", files=writing.lines(drafts), tail=tail))
            await flush_steer(ctx.session_id, ctx.emit)
            continue
        content = final["content"]
        fmeta = final.get("meta") or {}
        blocked = refusal.of_meta(fmeta)
        if blocked:   # 被擋下：半截文字和工具呼叫都不採用，不補問、不換模型
            await _stop_refused(ctx, blocked)
            return
        _unique_call_ids(ctx, content)
        calls = [b for b in content if b.get("type") == "tool_call"]
        has_text = any(b.get("type") == "text" and str(b.get("text", "")).strip() for b in content)
        if not calls and not has_text:
            # 模型回了空內容：不存空訊息。先請它用文字回覆一次；還是空就明確告知
            if await flush_steer(ctx.session_id, ctx.emit):
                continue
            if fmeta.get("stop_reason") in ("max_tokens", "length"):
                # 輸出額度全被思考用掉、正文還沒開始就被截斷：思考內容不丟，交回給模型，
                # 下一步關掉思考、整個輸出額度拿來直接寫正文或呼叫工具；還是一樣就明說原因
                if not ctx.cont_counts.get("think_out"):
                    ctx.cont_counts["think_out"] = 1
                    thought = "\n".join(b.get("text") or "" for b in content if b.get("type") == "thinking").strip() \
                        or text_buf.get("thinking", "").strip()
                    if len(thought) > 24000:
                        thought = "…" + thought[-24000:]
                    await _add_internal(ctx, "truncated", _P("think_out", thinking=thought or "（沒有收到思考內容）"))
                    continue
                content = [{"type": "text", "text": "（模型的思考用完了輸出上限，正文還沒開始就被截斷。可以調高這個供應商的輸出上限 max_tokens，"
                                                    "或把思考強度調低後再試。）"}]
                m = store.add_message(ctx.session_id, "assistant", content, {"model": ctx.model_cfg["id"], "empty": True})
                await ctx.emit({"type": "message", "session_id": ctx.session_id, "message": m})
                return
            if not nudged:
                nudged = True
                last = hist[-1] if hist else {}
                ask = _P("nudge_tool") if last.get("role") == "tool" else _P("nudge_empty")
                await _add_internal(ctx, "nudge", ask)
                continue
            content = [{"type": "text", "text": "（模型這一步沒有給出文字回覆。可以再問一次，或換一個模型。）"}]
            m = store.add_message(ctx.session_id, "assistant", content, {"model": ctx.model_cfg["id"], "empty": True})
            await ctx.emit({"type": "message", "session_id": ctx.session_id, "message": m})
            return
        meta = {"model": ctx.model_cfg["id"], **fmeta, **_speed(t_req, t_first, out_tok, text_buf, in_tok, cache_tok)}
        if reuse:
            meta["cache_reuse"] = reuse
        if handoff:
            meta["handoff"] = handoff
            state = (store.get_session(ctx.session_id) or {}).get("engine_state") or {}
            if req_sig(ctx.session_id) == sig0:
                current = dict(state.get("told") or {})
                current.update({k: told[k] for k in ("model", "seq", "at")})
                meta["told_undo"] = told_undo(state, current)
                store.update_session(ctx.session_id, engine_state={**state, "told": current})
        if retry_log:
            meta["retries"], retry_log = retry_log, []
        m = store.add_message(ctx.session_id, "assistant", content, meta)
        await ctx.emit({"type": "message", "session_id": ctx.session_id, "message": m})
        await REG.events.emit("on_message", m, ctx)

        if not calls:
            if await flush_steer(ctx.session_id, ctx.emit):
                continue
            # 做到一半停下（輸出被截斷、說要做卻沒呼叫工具、待辦沒做完）：插件判斷要不要補一句請它接著做
            nudge = None
            for r in await REG.events.collect("continue_turn", ctx, m, specs):
                if isinstance(r, tuple) and len(r) == 2 and r[1]:
                    nudge = r
                    break
            if nudge:
                await _add_internal(ctx, nudge[0], nudge[1])
                continue
            return
        try:
            results = await run_tool_batch(calls, ctx)
        except asyncio.CancelledError:
            # 工具階段被停止：前面那則 assistant（模型剛說的話）要標成已停止，前端才會顯示
            store.mark_message_stopped(m["id"])
            stopped = [{"type": "tool_result", "id": c["id"], "name": c["name"],
                        "output": "使用者已停止執行。", "is_error": True} for c in calls]
            m = store.add_message(ctx.session_id, "tool", stopped)
            await ctx.emit({"type": "message", "session_id": ctx.session_id, "message": m})
            raise
        m = store.add_message(ctx.session_id, "tool", list(results))
        await ctx.emit({"type": "message", "session_id": ctx.session_id, "message": m})
        # 工具結果之後、下一次呼叫模型之前：把執行中插入的句子併入，模型這一步就看得到
        await flush_steer(ctx.session_id, ctx.emit)
    s2 = mark_interrupted(ctx.session_id, f"已達單次最多 {max_steps} 步", "max_steps")
    if s2:
        await ctx.emit({"type": "session_updated", "session": s2})
    await ctx.emit({"type": "notice", "session_id": ctx.session_id,
                    "text": f"已達單次最多 {max_steps} 步，先暫停。按輸入框上方的「繼續」接著做。"})


async def run_turn(session_id: str, blocks: list[dict], emit: Emit) -> None:
    session = store.get_session(session_id)
    if session is None:
        raise RuntimeError("對話不存在")
    model_cfg = REG.model_cfg(session.get("model"))
    if model_cfg is None:
        if session.get("model"):
            raise RuntimeError(f"這個對話用的模型「{session.get('model')}」已經不在模型清單裡（被刪除或改名），"
                               "請在輸入框右下角重新選一個模型再送")
        raise RuntimeError("config.toml 裡還沒有設定任何模型")
    effort = session.get("effort") or model_cfg.get("default_effort")

    # 預算：超過每日／每月上限時依設定只警告、暫停，或這一回合改用備用模型（排程、子代理同樣算在內）
    from woof import cost
    bst = cost.status(REG.config) if (REG.config.get("budget") or {}).get("enabled") else None
    if bst and bst["over"] and cost.price_of(model_cfg) is not None:
        why = "；".join(bst["over"])
        if bst["action"] == "pause":
            raise RuntimeError(f"{why}。已暫停送出（設定在右側面板「用量」的預算）")
        fb = aux_model("fallback", None) if bst["action"] == "fallback" else None
        if fb and fb["id"] != model_cfg["id"] and fb.get("provider") in REG.providers:
            await emit({"type": "notice", "session_id": session_id,
                        "text": f"{why}，這一回合改用備用模型 {fb.get('label', fb['id'])}"})
            model_cfg, effort = fb, fb.get("default_effort")
        else:
            await emit({"type": "notice", "session_id": session_id, "text": f"{why}（只提醒，照常送出）"})

    # 排隊的插件開關：這個對話已經送出過訊息，現在換會改到 prompt_fp、讓系統提示詞重組、
    # 前綴快取整段失效。所以等 compress_count 或提示詞指紋本來就要變的那一次才套用。
    pend = pending_off(session)
    if pend:
        es0 = dict(session.get("engine_state") or {})
        gen0 = int(es0.get("compress_count") or 0)
        pg = es0.get("pending_gen")
        pg = -1 if pg is None else int(pg)  # 0 是「還沒壓縮過」，不能用 or 當成沒設
        ctx_probe = TurnContext(session, model_cfg, effort, emit)
        snap = store.get_prompt_snapshot(session_id)
        if gen0 != pg or not prompt_matches(ctx_probe, snap):
            session = apply_pending(session) or session
            if not pending_off(session):
                await emit({"type": "notice", "session_id": session_id,
                            "text": "已套用排隊的插件開關（系統提示詞重新組裝了一次）。"})

    note, told = settings_note(session, model_cfg)
    note_meta = None
    if note:
        # 重新讀最新的：中間有 await，期間手動壓縮寫進去的摘要不能被回合開始時讀到的舊狀態蓋掉
        es = dict((store.get_session(session_id) or session).get("engine_state") or {})
        note_meta = {"note": note, "told_undo": told_undo(es, told)}
        es["told"] = told
        session = store.update_session(session_id, engine_state=es) or session
    await flush_steer(session_id, emit)   # 上一回合停掉時還沒送的話：排在這一則前面
    m = store.add_message(session_id, "user", blocks, note_meta)
    await emit({"type": "message", "session_id": session_id, "message": m})
    s_clr = clear_interrupted(session_id)
    if s_clr:
        await emit({"type": "session_updated", "session": s_clr})
    if session.get("title") in (None, "", "新對話"):
        text = " ".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
        s = store.auto_title(session_id, text)
        if s:
            await emit({"type": "session_updated", "session": s})

    ctx = TurnContext(session, model_cfg, effort, emit)
    ctx.turn_mid = m["id"]
    if (session.get("engine_state") or {}).get("plan"):
        from woof.agent.tasks import PLAN_TOOLS
        from woof.prompts import get as _prompt
        ctx.tool_exclude |= PLAN_TOOLS
        ctx.extra_system = _prompt("plan_mode")
    off_plugins = set((session.get("engine_state") or {}).get("plugins_off") or [])
    if off_plugins:
        ctx.tool_exclude |= {n for n, t in REG.tools.items() if t.plugin in off_plugins}
    await REG.events.emit("prepare_turn", ctx)
    backend = model_cfg.get("provider")
    if backend in REG.engines:
        await REG.engines[backend].run(ctx, blocks)
    elif backend in REG.providers:
        # 第一步和後續步驟都由模型迴圈決定是否重試或換備用模型。
        await run_model_loop(ctx)
    else:
        raise RuntimeError(f"模型「{model_cfg.get('label', model_cfg['id'])}」需要的插件 {backend} 沒有載入")
    await REG.events.emit("after_turn", ctx)


# ---------------------------------------------------------------- 子代理
import contextvars as _cv

# 同一次 delegate_task 派出的子代理共用一個批次 id（側欄依批次分層、可整批刪）
SUB_BATCH: "_cv.ContextVar[str]" = _cv.ContextVar("woof_sub_batch", default="")
SUB_KIND = {"review_request": "review", "expand_request": "review"}

async def _prepare_subagent(parent: TurnContext, goal: str, context: str = "", model_id: str = "",
                            progress: Callable[[str], Awaitable[None]] | None = None, label: str = "",
                            title_hint: str = "", kind: str = "subagent_task", read_only: bool = True,
                            write_scope: list | None = None,
                            session_id: str = "", activity: Callable[[dict], None] | None = None) -> tuple[dict, dict, TurnContext]:
    """建一個子對話（或接續既有的那一個）並把任務寫進去。回 (對話, 模型設定, ctx)。"""
    if parent.session.get("parent"):  # 工具清單已經拿掉 delegate_task，這裡再擋一次，萬一別的插件繞過來呼叫
        raise RuntimeError("子代理不能再派子代理")
    model_cfg = find_model(model_id) if model_id else aux_model("subagent", parent.model_cfg)
    if model_cfg is None:
        raise RuntimeError(f"找不到模型 {model_id}")
    if model_cfg.get("provider") not in REG.providers:
        raise RuntimeError(f"「{model_cfg.get('label', model_cfg['id'])}」不能當子代理（需要 API 型連線），"
                           "請在「設定 → 輔助模型」指定子代理模型")
    # 思考強度：拓展／審核跟主對話一樣；一般子代理照「模型用途 → 子代理」的設定（跟隨主對話／模型預設／固定一檔）。
    # 固定的檔位在 TurnContext 依子代理模型支援的檔位向下兼容
    follow = getattr(parent, "effort_want", None) or parent.session.get("effort")
    if kind in SUB_KIND:
        want = follow
    else:
        sp = REG.plugins.get("subagent")
        pick = str(((sp.settings if sp else None) or {}).get("effort") or "follow").strip().lower()
        want = follow if pick == "follow" else (None if pick == "default" else pick)
    effort = want or model_cfg.get("default_effort")
    if session_id:
        # 接續同一個子代理：同一個對話、同一份上下文，不要再開新的
        child = store.get_session(session_id)
        if not child:
            raise RuntimeError(f"找不到子代理對話 {session_id}")
        owner = child.get("parent") or ""
        if owner not in (parent.session_id, getattr(parent, "root_session_id", "")):
            raise RuntimeError("那個對話不是這個對話的子代理，不能接續")
        title = child.get("title") or "子代理"
        own = REG.model_cfg(child.get("model"))
        if own and own.get("provider") in REG.providers:
            model_cfg = own
    else:
        title = title_hint or f"子代理：{goal.strip().splitlines()[0][:24]}"
        child = store.create_session(model_cfg["id"], effort, title)
        # 側欄分層用：審核／拓展跟一般子代理分開放；同一次 delegate_task 派出的算同一批
        sub = {"kind": SUB_KIND.get(kind, "task"), "batch": SUB_BATCH.get() or ""}
        store.update_session(child["id"], parent=parent.session_id, engine_state={"sub": sub})
        child = store.get_session(child["id"])
        await parent.emit({"type": "session_updated", "session": child})
    # 權限：子代理用派出那一刻主對話的權限，之後主對話再切換，已經在跑的子代理不跟著變
    from woof import perms
    es = dict(child.get("engine_state") or {})
    sub_es = dict(es.get("sub") or {})
    if sub_es.get("perm") not in perms.MODES:
        root = store.get_session(getattr(parent, "root_session_id", parent.session_id)) or {}
        rp = root.get("perm") or "auto"
        # 主對話是唯讀時派不出子代理，所以這個子代理一定是切成唯讀之前派的，改用預設權限
        sub_es["perm"] = perms.settings()["default_mode"] if rp == "readonly" else rp
    # 派工內容也記在子代理對話裡：程式重開後不管走哪條路接回，範圍都還在
    sub_es.update(read_only=bool(read_only), scope=[str(p) for p in (write_scope or [])] if not read_only else [],
                  cwd=str(parent.cwd), root=getattr(parent, "root_session_id", parent.session_id))
    es["sub"] = sub_es
    child = store.update_session(child["id"], engine_state=es) or store.get_session(child["id"])

    async def emit(ev: dict) -> None:
        await parent.emit(ev)
        if activity is not None:
            activity(ev)
        if progress and ev.get("type") == "tool_start":
            a = ev.get("args") or {}
            brief = a.get("command") or a.get("path") or a.get("query") or "、".join(map(str, a.get("queries") or [])) or a.get("url") or ""
            await progress(f"{label}{ev.get('name')} {str(brief)[:120]}".rstrip())

    ctx = TurnContext(child, model_cfg, effort, emit)
    ctx.root_session_id = getattr(parent, "root_session_id", parent.session_id)
    ctx.turn_mid = getattr(parent, "turn_mid", 0)
    ctx.tool_exclude = set(parent.tool_exclude) | {"delegate_task"}
    ctx.tool_exclude |= mutating_tools(read_only)
    ctx.write_scope = None if read_only else list(write_scope or [])
    ctx.cwd = parent.cwd
    from woof.prompts import get as _prompt
    ctx.extra_system = _prompt("subagent")
    text = goal.strip() + (_prompt("subagent_ctx", context=context.strip()) if context.strip() else "")
    from woof.agent import internal

    m = store.add_message(child["id"], "user", [{"type": "text", "text": text}], meta=internal.meta(kind))
    await emit({"type": "message", "session_id": child["id"], "message": m})
    return child, model_cfg, ctx


def _subagent_report(child_id: str, title: str, model_cfg: dict) -> dict:
    """從子對話整理出結構化回報：結論、步數、改過的檔、跑過的指令、出錯的工具。"""
    msgs = store.get_messages(child_id)
    last = next((x for x in reversed(msgs) if x["role"] == "assistant"), None)
    answer = "".join(b.get("text", "") for b in (last or {}).get("content", []) if b.get("type") == "text").strip()
    steps = sum(1 for x in msgs if x["role"] == "tool")
    files, cmds, errs, names = [], [], [], {}
    for x in msgs:
        for b in x["content"]:
            if b.get("type") == "tool_call":
                names[b.get("id")] = b.get("name")
                a = b.get("args") or {}
                if b.get("name") in ("write_file", "patch", "edit_file") and a.get("path") and a["path"] not in files:
                    files.append(str(a["path"]))
                elif b.get("name") == "terminal" and a.get("command"):
                    cmds.append(str(a["command"])[:160])
            elif b.get("type") == "tool_result" and b.get("is_error"):
                errs.append(f"{b.get('name') or names.get(b.get('id'))}：{str(b.get('output') or '')[:120]}")
    return {"session_id": child_id, "title": title, "model": model_cfg.get("label", model_cfg.get("id", "")),
            "answer": answer or "（子代理沒有給出文字回覆）", "steps": steps,
            "files_touched": files, "commands_run": cmds[-10:], "errors": errs[-5:]}


def report_text(r: dict) -> str:
    """把回報變成一段文字（送回主對話的內部訊息）。"""
    facts = []
    if r.get("files_touched"):
        facts.append("改過的檔：" + "、".join(r["files_touched"]))
    if r.get("commands_run"):
        facts.append("跑過的指令：" + "；".join(r["commands_run"]))
    if r.get("errors"):
        facts.append("出錯的工具：" + "；".join(r["errors"]))
    if r.get("error"):
        facts.append("失敗原因：" + str(r["error"]))
    head = f"子代理〔{r.get('title') or ''}〕（對話 {str(r.get('session_id') or '')[:12]}，{r.get('model') or ''}，{r.get('steps', 0)} 次工具）回報："
    tail = ("\n\n［實際紀錄］\n" + "\n".join(facts)) if facts else ""
    return head + "\n" + str(r.get("answer") or "") + tail


async def _drive(ctx: TurnContext) -> None:
    AGENT_RUNS.add(ctx.session_id)
    try:
        while True:
            await run_model_loop(ctx)
            # 收尾那一刻才送到的插話／追加要求：還沒讀到就接著做，不讓它卡在佇列裡
            # （這裡到 finally 拿掉 AGENT_RUNS 之間沒有 await，之後送來的會走「重新叫它做」）
            if not peek_steer(ctx.session_id):
                break
            await flush_steer(ctx.session_id, ctx.emit)
    finally:
        AGENT_RUNS.discard(ctx.session_id)
        # 子代理最後一個事件送出時還在 AGENT_RUNS（busy=True），收尾補一個，前端才不會一直顯示「還在跑：審核…」
        try:
            await asyncio.shield(ctx.emit({"type": "flow_end", "session_id": ctx.session_id}))
        except Exception:
            pass


async def run_subagent(parent: TurnContext, goal: str, context: str = "", model_id: str = "",
                       progress: Callable[[str], Awaitable[None]] | None = None, label: str = "",
                       title_hint: str = "", kind: str = "subagent_task",
                       read_only: bool = True, write_scope: list | None = None,
                       session_id: str = "", activity: Callable[[dict], None] | None = None) -> dict:
    """跑到完（對抗、審核這種要拿到結果才能往下走的地方用）。activity：子代理每個事件都呼叫一次（判斷卡住用）。"""
    child, model_cfg, ctx = await _prepare_subagent(
        parent, goal, context, model_id, progress, label, title_hint, kind, read_only, write_scope, session_id, activity)
    await _drive(ctx)
    return _subagent_report(child["id"], child.get("title") or title_hint, model_cfg)


# 每個對話同時在跑的子代理數（設定 → 模型用途 → 子代理「同時最多幾個」）；超過的排隊，前面的跑完自動開始
_SUB_RUNNING: dict[str, int] = {}
_SUB_COND: list = []


def sub_limit() -> int:
    sp = (getattr(REG, "plugins", None) or {}).get("subagent")
    try:
        return max(1, min(64, int(((sp.settings if sp else None) or {}).get("max_parallel") or 3)))
    except (TypeError, ValueError):
        return 3


def _sub_cond() -> asyncio.Condition:
    loop = asyncio.get_running_loop()
    if not _SUB_COND or _SUB_COND[0][0] is not loop:
        _SUB_COND[:] = [(loop, asyncio.Condition())]
    return _SUB_COND[0][1]


class _SubSlot:
    """拿一個名額才開始跑；名額滿了就排隊（等的時候呼叫 on_wait 一次）。"""

    def __init__(self, root: str, on_wait: Callable[[int], Awaitable[None]] | None = None):
        self.root, self.on_wait = root, on_wait

    async def __aenter__(self):
        cond = _sub_cond()
        async with cond:
            if _SUB_RUNNING.get(self.root, 0) >= sub_limit() and self.on_wait is not None:
                await self.on_wait(sub_limit())
            await cond.wait_for(lambda: _SUB_RUNNING.get(self.root, 0) < sub_limit())
            _SUB_RUNNING[self.root] = _SUB_RUNNING.get(self.root, 0) + 1
        return self

    async def __aexit__(self, *exc):
        cond = _sub_cond()
        async with cond:
            n = _SUB_RUNNING.get(self.root, 1) - 1
            if n > 0:
                _SUB_RUNNING[self.root] = n
            else:
                _SUB_RUNNING.pop(self.root, None)
            cond.notify_all()
        return False


# 背景子代理：放著讓它跑，跑完自己把結果送回來（不要擋住主對話）
BG_TASKS: set[asyncio.Task] = set()
BG_BY_SID: dict[str, asyncio.Task] = {}   # 子代理對話 id → 背景任務（要能單獨停掉那一個）
BG_PARENT: dict[str, str] = {}             # 子代理對話 id → 派它的對話 id
BG_ROOT: dict[str, str] = {}               # 子代理對話 id → 最上層的主對話 id（名額照這個算）
BG_RESERVED: dict[str, str] = {}           # 重開後還沒接回的子代理 → 主對話 id（接回前先佔著名額）
SUB_HELD: dict[str, int] = {}              # 主對話 id → 正在派、還沒登記好的子代理數


def sub_live(root: str) -> list[str]:
    """這個主對話底下還在跑或排隊的子代理（含重開接回的、子代理再派出去的、重開後等著接回的）。
    名額只看這一本帳。"""
    alive = [c for c, r in list(BG_ROOT.items()) if r == root and c in BG_BY_SID and not BG_BY_SID[c].done()]
    return alive + [c for c, r in list(BG_RESERVED.items()) if r == root and c not in alive]


def sub_take(root: str, n: int) -> tuple[bool, int]:
    """要 n 個名額：夠就當場佔下（檢查和佔名額之間沒有 await，同時派也不會一起擠過上限）。
    回傳（有沒有拿到, 已經在用的數量）。用完呼叫 sub_give_back。"""
    used = len(sub_live(root)) + SUB_HELD.get(root, 0)
    if n and used + n > sub_limit():
        return False, used
    if n:
        SUB_HELD[root] = SUB_HELD.get(root, 0) + n
    return True, used


def sub_give_back(root: str, n: int) -> None:
    left = SUB_HELD.get(root, 0) - n
    if left > 0:
        SUB_HELD[root] = left
    else:
        SUB_HELD.pop(root, None)


def bg_children(session_id: str) -> list[str]:
    """這個對話派出去、還沒回報的背景子代理（排隊等名額的也算）。方案流程驗收前要等它們回來。"""
    return [c for c, p in list(BG_PARENT.items())
            if p == session_id and c in BG_BY_SID and not BG_BY_SID[c].done()]


# 正在寫摘要的對話（session_id → 開始時間）：context 插件寫，事件和側欄用來亮「正在壓縮」
COMPACTING: dict[str, float] = {}


def sub_alive(session_id: str) -> bool:
    """這個子代理對話還有人在跑它：正在跑一步、或背景任務還沒結束（排隊等名額、重開後剛接回）。
    這時對它說話一律當插話排進去，不能另開一輪（同一個對話兩邊同時跑會互相打架）。"""
    t = BG_BY_SID.get(session_id)
    return session_id in AGENT_RUNS or bool(t and not t.done())


def stop_agent(session_id: str) -> bool:
    """停掉某個子代理對話的背景任務（不影響主對話）。回傳有沒有真的停到。"""
    t = BG_BY_SID.get(session_id)
    if t and not t.done():
        t.cancel()
        return True
    return False


async def run_subagent_bg(parent: TurnContext, goal: str, context: str = "", model_id: str = "",
                          progress: Callable[[str], Awaitable[None]] | None = None, label: str = "",
                          title_hint: str = "", kind: str = "subagent_task", read_only: bool = True,
                          write_scope: list | None = None, session_id: str = "",
                          done: Callable[[dict], Awaitable[None]] | None = None,
                          lock: "asyncio.Lock | None" = None) -> dict:
    """派出子代理但「不等它」：立刻回傳子代理對話，主對話可以繼續做別的事或跟使用者對話。
    跑完把回報送進主對話（閒置就開一步處理，執行中就在下一步看到）。"""
    from woof.agent import live

    child, model_cfg, ctx = await _prepare_subagent(
        parent, goal, context, model_id, progress, label, title_hint, kind, read_only, write_scope, session_id)
    parent_sid = parent.session_id
    # 記到磁碟：程式重開後照這些接回這個子代理，做完照樣回報給派它的對話
    live.mark(child["id"], "bg", {"parent": parent_sid, "root": getattr(parent, "root_session_id", parent_sid),
                                  "read_only": bool(read_only), "scope": [str(p) for p in (write_scope or [])],
                                  "cwd": str(getattr(parent, "cwd", "") or ""),
                                  "exclude": sorted(getattr(parent, "tool_exclude", None) or ()),
                                  "title": child.get("title") or title_hint})

    async def _bg() -> None:
        status = "done"
        err = ""
        await parent.emit({"type": "run_start", "session_id": ctx.session_id})
        root = getattr(parent, "root_session_id", parent.session_id)

        async def queued(n: int) -> None:
            text = f"排隊中：這個對話已經有 {n} 個子代理在跑（同時最多 {n} 個，設定 → 模型用途 → 子代理），前面的跑完就開始"
            await parent.emit({"type": "notice", "session_id": ctx.session_id, "text": text})
            if progress:
                await progress(f"{label}{text}")

        try:
            if lock is None:
                async with _SubSlot(root, queued):
                    await _drive(ctx)
            else:
                async with lock:      # 寫入範圍跟正在寫的重疊才排隊（不重疊的同時跑）；主對話照樣能動，等的時候不佔名額
                    async with _SubSlot(root, queued):
                        await _drive(ctx)
        except asyncio.CancelledError:
            # 被停掉也要回報，否則主對話會一直以為「它還在跑」而卡住
            err, status = ("子代理被停下（主對話叫停或你按了停止），任務還沒做完，上面是它停下前最後說的；"
                           "要它接著做，帶同一個 session_id 呼叫 delegate_task"), "stopped"
            raise
        except Exception as e:  # 背景任務炸掉不能拖垮主對話
            err, status = f"{type(e).__name__}: {e}", "error"
        finally:
            try:
                # 這時背景任務本身還沒結束（要送回報），不能讓「還在跑」的判斷算到它：明講已經跑完
                await asyncio.shield(parent.emit({"type": "run_end", "session_id": ctx.session_id, "status": status,
                                                  "busy": False, "flow": False}))
            except Exception:
                pass
            # 不管成功、出錯、被停掉，都要讓主對話聽到結果（不然它會一直等一個不會來的回報）。
            # 回報送出後才清掉磁碟紀錄：中間被關掉的話，下次開程式接回、照樣回報，不會兩頭落空。
            # 程式關閉途中被收掉：不算結束，不送「被停止」的回報，紀錄留著，下次開程式接著做完再回報
            try:
                if live.SHUTTING:
                    raise _Shutting
                r = _subagent_report(ctx.session_id, child.get("title") or title_hint, model_cfg)
                if err:
                    r["error"] = err
                if done is not None:
                    await asyncio.shield(done(r))
                inject = getattr(REG, "inject", None)
                if inject is not None:
                    await asyncio.shield(inject(parent_sid, "bg_done", report_text(r)))
            except _Shutting:
                pass
            except Exception:
                log.exception("子代理回報送出失敗")
            live.unmark(child["id"], "bg")

    task = asyncio.create_task(_bg())
    BG_TASKS.add(task)
    child_id = child["id"]
    BG_BY_SID[child_id] = task
    BG_PARENT[child_id] = parent_sid
    BG_ROOT[child_id] = getattr(parent, "root_session_id", parent_sid)
    BG_RESERVED.pop(child_id, None)

    def _done(_t):
        BG_TASKS.discard(_t)
        if BG_BY_SID.get(child_id) is _t:
            BG_BY_SID.pop(child_id, None)
            BG_PARENT.pop(child_id, None)
            BG_ROOT.pop(child_id, None)

    task.add_done_callback(_done)
    return {"session_id": child["id"], "title": child.get("title") or title_hint,
            "model": model_cfg.get("label", model_cfg.get("id", "")), "background": True}


class _Shutting(Exception):
    pass




async def resume_bg(child_id: str, rec: dict, emit: Emit) -> bool:
    """程式重開後接回背景子代理：同一個子對話、同樣的權限與範圍，接著把任務做完，做完照樣回報給派它的對話。"""
    from pathlib import Path

    parent = store.get_session(rec.get("parent") or "")
    child = store.get_session(child_id)
    if not parent or not child:
        return False
    pm = REG.model_cfg(parent.get("model")) or REG.model_cfg(child.get("model"))
    if pm is None:
        return False
    pctx = TurnContext(parent, pm, parent.get("effort") or pm.get("default_effort"), emit)
    pctx.root_session_id = rec.get("root") or parent["id"]
    pctx.tool_exclude = set(rec.get("exclude") or []) - {"delegate_task"}
    if rec.get("cwd"):
        pctx.cwd = rec["cwd"]
    scope = [Path(p) for p in rec.get("scope") or []]
    write = not rec.get("read_only", True)
    from woof.agent.tasks import resume_digest

    goal = _P("resume", reason="程式重開")
    try:
        digest = resume_digest(child_id)
    except Exception:
        digest = ""
    if digest:
        goal = goal.rstrip() + "\n\n" + digest
    await run_subagent_bg(pctx, goal, "", "", None, "", title_hint=rec.get("title") or "",
                          kind="subagent_followup", read_only=not write, write_scope=scope, session_id=child_id)
    return True


async def resume_session(session_id: str, emit: Emit) -> None:
    """插話已寫進資料庫後，接續同一個對話，不再新增使用者訊息。"""
    session = store.get_session(session_id)
    if session is None:
        return
    model_cfg = REG.model_cfg(session.get("model"))
    if model_cfg is None:
        return
    effort = session.get("effort") or model_cfg.get("default_effort")
    s_clr = clear_interrupted(session_id)
    if s_clr:
        await emit({"type": "session_updated", "session": s_clr})
    ctx = TurnContext(session, model_cfg, effort, emit)
    ctx.turn_mid = store.last_user_id(session_id)
    backend = model_cfg.get("provider")
    if backend in REG.engines:
        msgs = store.get_messages(session_id)
        last = next((m for m in reversed(msgs) if m["role"] == "user"), None)
        if last:
            await REG.engines[backend].run(ctx, last["content"])
    elif backend in REG.providers:
        await run_model_loop(ctx)


def new_call_id() -> str:
    return "call_" + uuid.uuid4().hex[:16]


def _call_ids(rows: list[dict]) -> set:
    return {b.get("id") for x in rows if x["role"] == "assistant" for b in x["content"] if b.get("type") == "tool_call"}


def _unique_call_ids(ctx, content: list[dict]) -> None:
    """有些模型的工具呼叫 id 是照順序編的（call_0、functions.terminal:0…），每一步都重複。
    確認列、工具卡、工具結果都靠 id 對應，重複了會把「要確認」掛到舊的、早就跑完的那張卡上，
    兩個對話同時等確認也會互相蓋掉。這裡在存檔、送出任何事件之前，把重複的換成新的。"""
    seen = getattr(ctx, "_call_ids", None)
    if seen is None:
        seen = _call_ids(store.get_messages(ctx.session_id))
        try:
            ctx._call_ids = seen
        except AttributeError:
            pass
    for b in content:
        if b.get("type") != "tool_call":
            continue
        if not b.get("id") or b["id"] in seen or b["id"] in _approvals:
            b["id"] = new_call_id()
        seen.add(b["id"])


LAST_REQ: dict[str, dict] = {}   # 對話 → 上一步實際送出的 system／messages／工具／思考強度（壓縮沿用快取用）
AUX_USAGE: dict[str, dict] = {}  # 對話 → 最近一次帶 session_id 的輔助呼叫（壓縮）回報的輸入量、快取讀取量


async def rebuild_request(session_id: str, model_cfg: dict, turn: "TurnContext | None" = None) -> dict | None:
    """照現在的對話狀態重組下一步要送的請求（壓縮用：WOOF 重開過、記憶體裡沒有上一步，或對話狀態已經變了）。
    跟主回合同一套流程；回合中就用這一回合的 ctx，背景、手動用跟面板預覽一樣的設定；
    系統提示詞用存下的那份（跟送過的一字不差），還沒存過才照常組。"""
    from woof.effort import resolve as _resolve_effort

    session = store.get_session(session_id)
    hist = await asyncio.to_thread(history, session_id) if session else []
    if not hist:
        return None
    if isinstance(turn, TurnContext):
        ctx = turn
        system = await system_for(ctx)
    else:
        ctx = preview_ctx(session, model_cfg)
        ctx.effort = _resolve_effort(model_cfg.get("efforts"), session.get("effort") or model_cfg.get("default_effort"),
                                     model_cfg.get("default_effort"))
        snap = store.get_prompt_snapshot(session_id)
        system = (snap["text"] if snap and snap.get("text") and int(snap["gen"] or 0) == prompt_gen(session_id)
                  else await system_for(ctx))
    messages = await REG.events.pipe("before_request", hist, ctx)
    messages = trim_images(session_id, messages)
    messages = strip_stale_thinking(session_id, messages, model_cfg)
    return {"system": system, "messages": messages, "specs": await tool_specs_for(ctx), "effort": ctx.effort}


def req_sig(session_id: str) -> list:
    """會改到送出內容的對話狀態：壓縮次數、摘要到哪、清舊工具輸出到哪、舊圖收起線。跟記下時不同＝那份請求已經過時。"""
    es = (store.get_session(session_id) or {}).get("engine_state") or {}
    return [int(es.get("compress_count") or 0), int((es.get("summary") or {}).get("through") or 0),
            int((es.get("prune") or {}).get("through") or 0), int(es.get("img_before") or 0), es.get("img_partial"),
            (es.get("summary") or {}).get("applied_revision")]

IMG_SIDE = 1568            # 送給模型的圖最長邊預設值（看圖插件的設定 max_px 可改，256～2576）
IMG_SIDE_MAX = 2576        # Claude 高解析度等級的最長邊上限，再大服務商也會縮
IMG_TOK = 1500             # 每張圖最多幾 token 的預設值（看圖插件的設定 max_tokens 可改，200～4784）


def img_side() -> int:
    """送給模型的圖最長邊：看圖插件的設定（max_px），所有圖片（使用者貼的、工具附的）都照這個縮。
    Claude 每 28×28 像素算 1 個 token，邊長減半、token 約剩四分之一。"""
    vp = (getattr(REG, "plugins", None) or {}).get("vision")
    try:
        v = int(((vp.settings if vp else None) or {}).get("max_px") or IMG_SIDE)
    except (TypeError, ValueError):
        v = IMG_SIDE
    return max(256, min(v, IMG_SIDE_MAX))


CUR_SID: contextvars.ContextVar[str] = contextvars.ContextVar("woof_cur_sid", default="")


def img_tok_max() -> int:
    """每張圖最多幾 token：這個對話有自訂（上下文面板）就用它，否則用看圖插件的設定 max_tokens。不管圖是什麼形狀都縮到這個量以內。"""
    sid = CUR_SID.get()
    if sid:
        try:
            v = int(((store.get_session(sid) or {}).get("engine_state") or {}).get("img_tok") or 0)
        except (TypeError, ValueError):
            v = 0
        if v:
            return max(200, min(v, 4784))
    vp = (getattr(REG, "plugins", None) or {}).get("vision")
    try:
        v = int(((vp.settings if vp else None) or {}).get("max_tokens") or IMG_TOK)
    except (TypeError, ValueError):
        v = IMG_TOK
    return max(200, min(v, 4784))


def img_fit(w: int, h: int, side: int | None = None, tok: int | None = None) -> tuple[int, int]:
    """縮到最長邊不超過 side、token（每 28×28 像素 1 個）不超過 tok 的最大尺寸，保持長寬比；本來就夠小原樣回傳。"""
    import math

    side = side or img_side()
    tok = tok or img_tok_max()
    s = min(1.0, side / max(w, h, 1), math.sqrt(tok * 784 / max(w * h, 1)))
    while s > 0:
        nw, nh = max(1, int(w * s)), max(1, int(h * s))
        if max(nw, nh) <= side and math.ceil(nw / 28) * math.ceil(nh / 28) <= tok:
            return nw, nh
        s *= 0.98
    return 1, 1
IMG_JPEG_OVER = 700_000    # 縮完還超過這麼大就轉 JPEG（截圖存成 PNG 常常一張 1～2 MB）
_IMG_CACHE: dict = {}


def load_image_b64(block: dict) -> tuple[str, str]:
    """讀圖轉 base64 給模型：太大的先縮到最長邊 IMG_SIDE、還是太大就轉 JPEG。
    同一張圖（路徑＋修改時間＋大小）只轉一次，每次請求送出的位元組一樣，快取前綴不會變。"""
    import base64

    snap = block.get("snap")
    if snap and Path(snap).is_file():
        # 工具結果的圖在當下存了一份：原檔之後被覆寫或刪掉，送出的還是當時那張，前綴不變
        hit = _IMG_CACHE.get(snap)
        if not hit:
            hit = (_SNAP_MT.get(Path(snap).suffix.lower(), "image/png"), base64.b64encode(Path(snap).read_bytes()).decode())
            _IMG_CACHE[snap] = hit
        return hit
    p = Path(block["path"])
    st = p.stat()
    side, tok = img_side(), img_tok_max()
    key = (str(p), st.st_mtime_ns, st.st_size, side, tok)
    hit = _IMG_CACHE.get(key)
    if hit:
        return hit
    data, mt = p.read_bytes(), block.get("media_type") or "image/png"
    try:
        from io import BytesIO

        from PIL import Image

        im = Image.open(BytesIO(data))
        fit = img_fit(*im.size, side, tok)
        resized = fit != tuple(im.size)
        if (resized or len(data) > IMG_JPEG_OVER) and not getattr(im, "is_animated", False):
            if resized:
                im = im.resize(fit, Image.LANCZOS)
            buf = BytesIO()
            if mt == "image/png" and im.mode in ("RGBA", "LA", "P"):
                im.save(buf, "PNG", optimize=True)
            if not buf.tell() or buf.tell() > IMG_JPEG_OVER:
                buf = BytesIO()
                im.convert("RGB").save(buf, "JPEG", quality=85, optimize=True)
                mt = "image/jpeg"
            if resized or buf.tell() < len(data):   # 縮了尺寸一定用新的（token 才會降）
                data = buf.getvalue()
            else:
                mt = block.get("media_type") or "image/png"
    except Exception:
        pass   # 讀不了（格式不明）就原樣送
    out = (mt, base64.b64encode(data).decode())
    if len(_IMG_CACHE) > 300:
        _IMG_CACHE.clear()
    _IMG_CACHE[key] = out
    return out


_SNAP_MT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}
_MT_EXT = {v: k for k, v in _SNAP_MT.items() if k != ".jpeg"}
SNAP_DIR = DATA / "imgsnap"


def save_tool_picture(image, session_id: str) -> dict:
    """把桌面或 MCP 回傳的圖片依對話存一份，回傳的尺寸就是模型用的座標系。"""
    import io
    from PIL import Image

    folder = SNAP_DIR / session_id
    folder.mkdir(parents=True, exist_ok=True)
    size = img_fit(*image.size)
    if image.size != size:
        image = image.resize(size, Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    image.save(buf, 'PNG')
    ext = '.png'
    if buf.tell() > IMG_JPEG_OVER and 'A' not in image.getbands():
        buf = io.BytesIO()
        image.convert('RGB').save(buf, 'JPEG', quality=88)
        ext = '.jpg'
    raw = buf.getvalue()
    path = folder / (hashlib.sha256(raw).hexdigest()[:32] + ext)
    if not path.exists():
        tmp = folder / (uuid.uuid4().hex + '.tmp')
        tmp.write_bytes(raw)
        tmp.replace(path)
    return {'type': 'image', 'path': path.as_posix(), 'snap': path.as_posix(),
            'media_type': _SNAP_MT[ext], 'size': list(size), 'tool_image': True}


def snapshot_image(block: dict, session_id: str | None) -> dict:
    """工具結果附的圖：把「送給模型的那份」（已縮圖）存進 data/imgsnap/<對話>/，記在 snap。
    之後原檔被覆寫（例如每次都輸出成同一個 frame.png）或刪掉，舊訊息送出的位元組不變，快取不會從那一則斷掉。
    對話刪掉時整個資料夾一起刪。存不了就原樣回傳（照舊讀原檔）。"""
    if not session_id or not isinstance(block, dict) or not block.get("path") or block.get("snap"):
        return block
    try:
        import base64

        mt, b64 = load_image_b64(block)
        if mt not in _MT_EXT:
            return block
        raw = base64.b64decode(b64)
        d = SNAP_DIR / session_id
        d.mkdir(parents=True, exist_ok=True)
        p = d / (hashlib.sha1(raw).hexdigest()[:20] + _MT_EXT.get(mt, ".png"))
        if not p.exists():
            p.write_bytes(raw)
        return {**block, "snap": p.as_posix()}
    except Exception:
        return block


# ---- 每次請求帶多少張工具圖：
# 服務商的快取只認「完全相同的前綴」，改到哪一則，那一則之後全部重算。所以舊圖平常一張都不動，
# 圖片超限時先完成摘要，再一起套用新的圖片保留範圍。
IMG_MAX_STRICT = 20          # 有圖最長邊超過 2000 px 時 Anthropic 的張數門檻（我們送出前都縮到 1568，正常碰不到）
IMG_MAX = 100                # 圖都在 2000 px 內時的張數上限
IMG_BUDGET = 24_000_000      # 工具圖 base64 合計上限（請求上限多是 32 MB，留空間給文字）


def _img_b64_len(block: dict) -> int:
    try:
        return len(load_image_b64(block)[1])
    except Exception:
        return 0


def _img_side(block: dict) -> int:
    """送出時這張圖的最長邊（讀 base64 開頭的檔頭；讀不出來當作超過 2000，走嚴格門檻）。"""
    try:
        import base64 as _b

        from io import BytesIO

        from PIL import Image

        raw = _b.b64decode(load_image_b64(block)[1][:65536])
        return max(Image.open(BytesIO(raw)).size)
    except Exception:
        return 99999


def _strip_tool_images(msg: dict) -> dict:
    """工具結果的圖從這次請求拿掉，換成一句說明（資料庫裡的原訊息不動）。"""
    content = []
    for b in msg["content"]:
        if b.get("type") == "tool_result" and b.get("images"):
            paths = "、".join(str(i.get("path")) for i in b["images"])
            b = {**{k: v for k, v in b.items() if k != "images"},
                 "output": (b.get("output") or "") + f"\n[這裡附的 {len(b['images'])} 張圖已收起，沒有再送給你（圖太多會超過服務商的請求大小上限）：{paths}。要再看就用 vision_analyze]"}
        content.append(b)
    return {**msg, "content": content}


IMG_KEEP_ON_COMPACT = 8


def _pictures(m):
    if m.get('role') != 'tool':
        return []
    return [i for b in m.get('content') or [] if b.get('type') == 'tool_result' for i in b.get('images') or []]


def image_fit(images, limit=None):
    """依傳入順序計算可以保留的連續圖片數。"""
    limit = IMG_MAX if limit is None else min(limit, IMG_MAX)
    size = count = 0
    for img in images:
        if count >= limit:
            break
        size += _img_b64_len(img)
        if _img_side(img) > 2000:
            limit = min(limit, IMG_MAX_STRICT)
        if size > IMG_BUDGET or count >= limit:
            break
        count += 1
    return count


def image_overflow(messages):
    pictures = [img for m in messages for img in _pictures(m)]
    return image_fit(pictures) < len(pictures)


def summary_images(messages, rejected=False):
    """只調整摘要用的副本。優先沿用上一步已送過的圖片，超出部分保留工具文字。"""
    remaining = image_fit((i for m in messages for i in _pictures(m)), 0 if rejected else IMG_MAX)
    result = []
    for m in messages:
        n = len(_pictures(m))
        if n > remaining:
            m = _strip_tool_images(m)
            remaining = 0
        else:
            remaining -= n
        result.append(m)
    return result


def _tail_pictures(m, count):
    """同一則有多張圖時只留最後幾張，呼叫與結果仍是一整對。"""
    if count <= 0:
        return _strip_tool_images(m)
    blocks = []
    for b in reversed(m['content']):
        imgs = b.get('images') or []
        if len(imgs) > count:
            hidden = imgs[:len(imgs)-count]
            old = _strip_tool_images({'content': [dict(b, images=hidden)]})['content'][0]
            b = dict(old, images=imgs[-count:]) if count else old
        count = max(0, count-len(imgs))
        blocks.append(b)
    return dict(m, content=blocks[::-1])


def visible_images(messages, es):
    before = int(es.get('img_before') or 0)
    partial = es.get('img_partial') or {}
    if not before and not partial:
        return messages
    out = []
    for m in messages:
        mid = int(m.get('id') or 0)
        if _pictures(m):
            if mid <= before:
                m = _strip_tool_images(m)
            elif partial.get('id') == mid:
                m = _tail_pictures(m, partial['keep'])
        out.append(m)
    return out


def retire_images_on_compact(tail: list[dict], es: dict, keep: int | None = None) -> int:
    """只對這次切好的原樣保留區間計算工具圖上限。"""
    limit = IMG_KEEP_ON_COMPACT if keep is None else max(0, int(keep))
    carriers = [(m['id'], images) for m in tail if (images := _pictures(m))]
    left = image_fit((img for _, imgs in reversed(carriers) for img in reversed(imgs)), limit)
    moved = sum(len(imgs) for _, imgs in carriers) - left
    if not moved:
        return 0
    es.pop('img_partial', None)
    for mid, imgs in reversed(carriers):
        if left >= len(imgs):
            left -= len(imgs)
        elif left:
            es['img_partial'] = {'id': mid, 'keep': left}
            left = 0
        else:
            es['img_before'] = mid
            break
    return moved


def _drop_missing_images(messages: list[dict]) -> list[dict]:
    """圖檔已經不在（對話或子代理刪掉時跟著清掉、被搬走）：這次請求拿掉那幾張，換成一句說明，其餘照送。
    資料庫裡的原訊息不動；檔案放回原處就又會送。"""
    def gone(i: dict) -> bool:
        return (bool(i.get("path")) and not Path(i["path"]).is_file()
                and not (i.get("snap") and Path(i["snap"]).is_file()))

    out = []
    for m in messages:
        blocks, changed = [], False
        for b in m.get("content") or []:
            if b.get("type") == "image" and gone(b):
                b, changed = {"type": "text", "text": f"[這裡原本附的圖已經不存在，沒有送給你：{b['path']}]"}, True
            elif b.get("type") == "tool_result" and b.get("images") and any(gone(i) for i in b["images"]):
                lost = [i for i in b["images"] if gone(i)]
                keep = [i for i in b["images"] if not gone(i)]
                b = {**{k: v for k, v in b.items() if k != "images"},
                     "output": (b.get("output") or "") + f"\n[這裡附的 {len(lost)} 張圖已經不存在，沒有送給你："
                               + "、".join(str(i["path"]) for i in lost) + "]",
                     **({"images": keep} if keep else {})}
                changed = True
            blocks.append(b)
        out.append({**m, "content": blocks} if changed else m)
    return out


def mark_rewrite(es: dict, upto: int) -> None:
    """改到前面的內容（壓縮、清舊工具輸出、收圖）時記下改到哪一則（訊息 id，只往後移），由呼叫端存回 engine_state。
    Claude 的每段思考綁著它前面的全部內容，前面改過，到這一則為止的思考就對不上了，之後送出時拿掉（strip_stale_thinking）。"""
    es["think_cut"] = max(int(es.get("think_cut") or 0), int(upto or 0))


def strip_stale_thinking(session_id: str, messages: list[dict], model_cfg: dict | None) -> list[dict]:
    """Claude：前面的內容改過之後，改動時已經存在的思考送出時拿掉（對不上的思考可能被退件，也可能照收費、
    讓模型讀到過期的推理）。之後新產生的思考照送。資料庫裡的原訊息不動；其他服務商不處理。"""
    if (model_cfg or {}).get("provider") != "anthropic":
        return messages
    es = (store.get_session(session_id) or {}).get("engine_state") or {}
    cut = int(es.get("think_cut") or 0)
    kept = (es.get("summary") or {}).get("kept") or []
    if kept:   # 這個欄位出現以前就壓縮過的對話：壓縮時已經存在的訊息也算
        cut = max(cut, max(int(i) for i in kept))
    if not cut:
        return messages
    out = []
    for m in messages:
        if (m.get("role") == "assistant" and 0 < int(m.get("id") or 0) <= cut
                and any(b.get("type") in ("thinking", "redacted_thinking") for b in m.get("content") or [])):
            blocks = [b for b in m["content"] if b.get("type") not in ("thinking", "redacted_thinking")]
            if not blocks:
                continue
            m = {**m, "content": blocks}
        out.append(m)
    return out


def _drop_hollow_replies(messages: list[dict]) -> list[dict]:
    """沒有正文也沒有工具呼叫的助手訊息（例如思考到一半被停止，只存下思考）：這次請求不送。
    這種訊息轉成 API 格式會變成空的 assistant，多數端點會整個請求退件。資料庫裡的原訊息不動。"""
    def hollow(m: dict) -> bool:
        return m.get("role") == "assistant" and not any(
            b.get("type") == "tool_call" or (b.get("type") == "text" and str(b.get("text") or "").strip())
            for b in m.get("content") or [])
    return [m for m in messages if not hollow(m)]


def trim_images(session_id: str, messages: list[dict]) -> list[dict]:
    """組裝請求只讀取已提交的保留範圍。"""
    messages = _drop_hollow_replies(_drop_missing_images(messages))
    es = (store.get_session(session_id) or {}).get('engine_state') or {}
    return visible_images(messages, es)


__all__: list[Any] = ["run_turn", "TurnContext", "ToolContext", "new_call_id", "load_image_b64", "history"]
