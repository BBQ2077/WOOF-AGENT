"""工具延遲載入（tool search）。

工具一多（尤其接了 MCP 伺服器），每回合光是工具的參數說明就要送好幾千 token。
啟用時，可延遲的工具不放進送給模型的工具清單，換成三個橋接工具：
  tool_search(queries, limit?)   用關鍵字找工具（可一次多個查詢）
  tool_describe(names)           拿完整參數說明
  tool_call(calls)               執行，calls＝[{name, arguments}, ...]
MCP 目錄留在本機，模型用關鍵字查詢；少用的內建工具只附簡介。
tool_call 會拆開，每一筆照一般工具的流程執行（停用檢查、先問我、快照等掛鉤都照常）。

哪些可延遲：MCP 工具一律可以；內建工具只有設定裡列出的。
"""
from __future__ import annotations

import json
import re

from woof import mcp_catalog
from woof.tokens import estimate_text, estimate_tools

BRIDGE = ("tool_search", "tool_describe", "tool_call")
MAX_CALLS = 10


def _first_sentence(desc: str, n: int = 60) -> str:
    s = re.split(r"(?<=[。．.!！?？])\s*|\n", (desc or "").strip(), maxsplit=1)[0]
    return s if len(s) <= n else s[: n - 1] + "…"


def _source(tool) -> str:
    if tool is None:
        return "其他"
    if tool.plugin == "mcp_client":
        if getattr(tool, 'mcp_server', None):
            return 'MCP ' + tool.mcp_server
        m = re.match(r"mcp_([^_]+)_", tool.name)
        return f"MCP {m.group(1)}" if m else "MCP"
    return tool.plugin


def _terms(q: str) -> list[str]:
    q = q.lower()
    words = re.findall(r"[a-z0-9]+", q)
    out = []
    for w in words:
        out.append(w)
        if len(w) > 4 and w.endswith("s"):
            out.append(w[:-1])  # issues → issue
    cjk = re.findall(r"[\u4e00-\u9fff]+", q)
    for run in cjk:
        out += [run[i:i + 2] for i in range(max(1, len(run) - 1))] if len(run) > 1 else [run]
    return out


def register(woof):
    from woof.agent import loop

    def _defer_names() -> set[str]:
        return {x.strip() for x in str(woof.settings.get("defer") or "").split(",") if x.strip()}

    def _deferrable(name: str) -> bool:
        tool = loop.REG.tools.get(name)
        if tool is None or name in BRIDGE:
            return False
        return tool.plugin == "mcp_client" or name in _defer_names()

    def _listing(specs: list[dict]) -> str:
        budget = max(200, int(woof.settings.get("listing_max") or 4000))
        groups: dict[str, list[dict]] = {}
        for t in specs:
            groups.setdefault(_source(loop.REG.tools.get(t["name"])), []).append(t)
        full = []
        for g in sorted(groups):
            full.append(f"{g}:")
            full += [f"  - {t['name']}: {_first_sentence(t['description'])}" for t in groups[g]]
        text = "\n".join(full)
        if estimate_text(text) <= budget:
            return text
        names = [f"{g}: " + ", ".join(t["name"] for t in groups[g]) for g in sorted(groups)]
        text = "\n".join(names)
        if estimate_text(text) <= budget:
            return text
        return "\n".join(f"{g}: {len(groups[g])} 個工具" for g in sorted(groups))

    def _bridge_specs(deferred: list[dict]) -> list[dict]:
        listing = _listing(deferred)
        return [
            {"name": "tool_search",
             "description": ("搜尋 MCP 與延遲載入工具。@servers 列服務、@服務名 看分類、@服務名/分類 列工具；也可用功能或名稱搜尋。翻頁在查詢末尾加 #2、#3。用 tool_describe 取得參數，再用 tool_call 執行。"
                             + ("\n內建工具：\n" + listing if listing else "")),
             "schema": {"type": "object", "properties": {
                 "queries": {"type": "array", "items": {"type": "string"}, "description": "一個或多個查詢，每個是一種能力的關鍵字"},
                 "limit": {"type": "integer", "description": "每個查詢最多回傳幾個（預設 5）"}},
                 "required": ["queries"]}},
            {"name": "tool_describe",
             "description": "取得一個或多個未載入工具的完整參數說明。用 tool_call 之前先呼叫。",
             "schema": {"type": "object", "properties": {
                 "names": {"type": "array", "items": {"type": "string"}, "description": "工具名稱"}},
                 "required": ["names"]}},
            {"name": "tool_call",
             "description": "執行未載入的工具。calls 每一筆是 {name, arguments}；互不相關的呼叫可以一次放多筆（最多 10 筆）。",
             "schema": {"type": "object", "properties": {
                 "calls": {"type": "array", "items": {"type": "object", "properties": {
                     "name": {"type": "string"}, "arguments": {"type": "object"}}, "required": ["name"]}}},
                 "required": ["calls"]}},
        ]

    def tool_specs(specs, ctx):
        mode = str(woof.settings.get("mode") or "自動")
        plain = [t for t in specs if t["name"] not in BRIDGE]
        if mode == "關閉":
            return plain
        deferred = [t for t in plain if _deferrable(t["name"])]
        mcp = {t["name"] for t in deferred if loop.REG.tools[t["name"]].plugin == "mcp_client"}
        builtin = [t for t in deferred if t["name"] not in mcp]
        if mode == "自動" and estimate_tools(builtin) < float(woof.settings.get("threshold") or 1500):
            builtin = []
        hidden = mcp | {t["name"] for t in builtin}
        return [t for t in plain if t["name"] not in hidden] + _bridge_specs(builtin)

    def _pool(ctx) -> dict[str, dict]:
        """這個回合可以透過橋接取用的工具（已排除停用的）。"""
        ex = set(getattr(ctx, "tool_exclude", None) or ())
        allowed = loop.active_tool_specs(ex | set(getattr(ctx, "tool_off", None) or ()), getattr(ctx, "tool_include", None))
        # 「先用 tool_call、壓縮時正式加入」的工具：不在清單裡，但這裡找得到、叫得到
        add = set(getattr(ctx, "tool_add", None) or ()) - ex
        allowed += [t for t in loop.REG.tool_specs() if t["name"] in add and t["name"] not in {a["name"] for a in allowed}]
        session = getattr(ctx, 'session', {}) or {}
        hide_mcp = session.get('parent') or 'mcp_client' in ((session.get('engine_state') or {}).get('plugins_off') or [])
        return {t['name']: t for t in allowed if t['name'] not in BRIDGE
                and not (hide_mcp and loop.REG.tools[t['name']].plugin == 'mcp_client')}

    async def h_search(args, tctx):
        pool = _pool(tctx.turn)
        qs = args.get("queries") or []
        if isinstance(qs, str):
            qs = [qs]
        limit = max(1, min(int(args.get("limit") or 5), 25))
        services = mcp_catalog.directory(loop.REG, pool)
        pending = {loop.REG.tools[n].mcp_server: n for n in pool if getattr(loop.REG.tools[n], 'mcp_bootstrap', False)}
        results, tools = [], {}
        for q in qs[:10]:
            query, _, page = str(q).strip().rpartition(' #')
            page_no = max(1, int(page)) if query and page.isdecimal() and len(page) < 7 else 1
            query = query if query and page.isdecimal() else str(q).strip()
            start = (page_no - 1) * limit
            key, _, group = query[1:].partition('/') if query.startswith('@') else ('', '', '')
            if query == '@servers' or (key in services and not group):
                rows = ({k: sum(v.values()) for k, v in sorted(services.items())} if query == '@servers'
                        else dict(services[key].most_common()))
                results.append({'query': q, 'total': len(rows), 'page': page_no,
                                'servers' if query == '@servers' else 'groups': dict(list(rows.items())[start:start+limit])})
                load = {k: v for k, v in pending.items() if k == key or (query == '@servers' and k in results[-1]['servers'])}
                if load:
                    results[-1]['讀取清單（用 tool_call，空參數）'] = load
                continue
            terms = _terms(query)
            scored = []
            for n, t in pool.items():
                obj = loop.REG.tools[n]
                card = getattr(obj, 'mcp_card', {})
                if key:
                    if key != getattr(obj, 'mcp_server', '') or (group not in ('*', card.get('group', '未分類'))):
                        continue
                    score = 1
                else:
                    hay = (n.replace('_', ' ') + ' ' + (t['description'] or '') + ' ' +
                           ' '.join((t.get('schema') or {}).get('properties') or {}) + ' ' +
                           ' '.join(card.get(k, '') for k in ('summary', 'keywords', 'group'))).lower()
                    score = sum((3 if term in n.lower() else 0) + (1 if term in hay else 0) for term in terms)
                if score:
                    scored.append((score, n))
            scored.sort(key=lambda x: (-x[0], x[1]))
            hits = [n for _, n in scored[start:start + limit]]
            row = {'query': q, 'matches': hits, 'total': len(scored), 'page': page_no}
            if not scored:
                row['available_sources'] = sorted({_source(loop.REG.tools.get(n)) for n in pool})[:15]
            results.append(row)
            for n in hits:
                req = (pool[n].get('schema') or {}).get('required') or []
                card = getattr(loop.REG.tools[n], 'mcp_card', {})
                tools[n] = {'description': card.get('summary') or _first_sentence(pool[n]['description'], 160), 'required': req[:16]}
        return {"output": json.dumps({"results": results, "tools": tools}, ensure_ascii=False, indent=1)}

    async def h_describe(args, tctx):
        pool = _pool(tctx.turn)
        names = args.get("names") or []
        if isinstance(names, str):
            names = [names]
        found = {n: {"description": pool[n]["description"], "parameters": pool[n].get("schema") or {}}
                 for n in names if n in pool}
        out = {"tools": found}
        miss = [n for n in names if n not in pool]
        if miss:
            out["not_found"] = miss
        return {"output": json.dumps(out, ensure_ascii=False, indent=1)}

    async def h_call(args, tctx):
        calls = args.get("calls") or []
        if isinstance(calls, dict):
            calls = [calls]
        if not calls:
            return {"output": "calls 是空的", "is_error": True}
        if len(calls) > MAX_CALLS:
            return {"output": f"一次最多 {MAX_CALLS} 筆，請分批", "is_error": True}
        ctx = tctx.turn
        outs, batch = [], []
        for i, c in enumerate(calls):
            name = str((c or {}).get("name") or "")
            if name in BRIDGE:
                outs.extend(await loop.run_tool_batch(batch, ctx))
                batch.clear()
                pair = loop._snapshot(ctx.session_id)
                if name != 'tool_call' and pair and name not in {t['name'] for t in json.loads(pair[1])}:
                    handler = h_search if name == 'tool_search' else h_describe
                    result = await handler(c.get('arguments') or {}, tctx)
                    outs.append(dict(result, name=name, is_error=False))
                else:
                    outs.append({"type": "tool_result", "name": name, "output": "不能用 tool_call 呼叫橋接工具", "is_error": True})
                continue
            batch.append({"id": f"{tctx.call_id}-{i + 1}", "name": name, "args": (c or {}).get("arguments") or {}})
        outs.extend(await loop.run_tool_batch(batch, ctx))
        pictures = [image for o in outs for image in o.get("images", []) if not o["is_error"]]
        if len(outs) == 1:
            return {"images": pictures, "output": outs[0]["output"], "is_error": outs[0]["is_error"]}
        return {"images": pictures, "output": json.dumps([{"name": o["name"], "圖片數": len(o.get("images", [])), "ok": not o["is_error"], "output": o["output"]} for o in outs],
                                     ensure_ascii=False, indent=1),
                "is_error": all(o["is_error"] for o in outs)}

    woof.on("tool_specs", tool_specs, order=90)
    # 橋接工具本身也要登記，執行時才找得到；不會出現在一般工具清單（tool_specs 掛鉤沒啟用時會被拿掉）
    for spec, fn in zip(_bridge_specs([]), (h_search, h_describe, h_call)):
        woof.add_tool(spec["name"], spec["description"], spec["schema"], fn)
        loop.REG.tools[spec["name"]].bridge = True
