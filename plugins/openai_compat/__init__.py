"""OpenAI 相容端點（Chat Completions／Responses API）。

config.toml 的模型欄位：
  provider = "openai_compat"
  model = "deepseek-flash"            實際送給 API 的模型名稱
  base_url = "https://api.deepseek.com"
  key_pool = "deepseek"               keys.toml 裡的金鑰池名稱
  effort_style = "deepseek"           deepseek / openai / openrouter / nim / none；沒寫就依位址判斷（woof/caps.py）
  沒寫 efforts 時預設有思考、預設強度「高」，可選 OpenAI 相容 API 的全部檔位（關／最小／低／中／高／極高／最高），
  模型不收的檔位撞到一次就記住、往下用最近一檔；沒寫 vision 時預設會看圖。
  端點回「不支援這個參數／不能看圖」就記住並改掉重送（data/model_caps.json）。
  echo_reasoning = "all" / "turn" / "off"   自動：DeepSeek、支援跨回合推理的官方 GPT Responses 每回合回傳，其餘只回傳本回合
  api_style = "chat" / "responses"    走哪種 API：沒寫＝chat（Chat Completions）；"responses" 走 /responses；
                                      模型商層級可一起設（woof/loader.py 的 VENDOR_FIELDS），模型自己寫的優先。
  auth = "chatgpt_plan"               用 ChatGPT 方案額度（Sign in with ChatGPT，woof/openai_oauth.py）：不用金鑰池，
                                      一律走 Responses，照官方預覽限制送（store=false、stream=true、不送輸出上限，
                                      工具包在 namespace 裡）；chatgpt_account 可指定用哪個已登入帳號的 client_id
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import socket
import time
from urllib.parse import urlsplit

from woof.lazy import lazy_module

# SDK 很大（約 25 MB、1 秒）：第一次真的呼叫模型時才載入，開程式比較快
openai = lazy_module("openai")

from woof import cachediag, caps, limits, model_http, refusal, tokens
from woof.keypool import reset_at as _reset_at
from woof.agent.loop import load_image_b64, new_call_id, sdk_retries
from woof.writing import Writing

_RETRY_STATUS = {401, 402, 403, 429}


def _echo_mode(model: dict) -> str:
    """思考回傳範圍：all＝每回合都回傳、turn＝只回傳使用者最後一則訊息之後的（工具呼叫鏈）、off＝不回傳。"""
    v = model.get("echo_reasoning")
    if v is True or v == "all":
        return "all"
    if v is False or v == "off" or caps.learned(model["id"]).get("no_echo"):
        return "off"
    if v == "turn":
        return "turn"
    if model.get("effort_style") == "deepseek" or "deepseek.com" in str(model.get("base_url") or ""):
        return "all"
    # 經別家轉接的 DeepSeek（OpenDesign、CommandCode 等）：官方規定帶工具時每一輪的思考都要回傳。
    # 只回傳最新一輪的話，每次使用者發新訊息，上一輪的思考就從歷史裡消失，前綴從那裡斷掉、快取重算
    if "deepseek" in str(model.get("model") or model.get("id") or "").lower():
        return "all"
    return "turn"


def _to_chat(messages: list[dict], vision: bool, echo: str, tool_images: bool = False) -> list[dict]:
    out: list[dict] = []
    # 這一回合從使用者最後一則真正的訊息開始（WOOF 自動發的接續、補推不算新回合）
    turn_start = 0
    for k, m in enumerate(messages):
        if m["role"] == "user" and not (m.get("meta") or {}).get("internal"):
            turn_start = k
    for k, m in enumerate(messages):
        role, blocks = m["role"], m["content"]
        if role == "user":
            parts = []
            for b in blocks:
                if b["type"] in ("text", "note"):  # note＝重點便條，只在這次請求的最後面
                    parts.append({"type": "text", "text": b["text"]})
                elif b["type"] == "image":
                    if vision:
                        mt, data = load_image_b64(b)
                        parts.append({"type": "image_url", "image_url": {"url": f"data:{mt};base64,{data}"}})
                    else:
                        parts.append({"type": "text", "text": f"[使用者附上一張圖片：{b['path']}，此模型無法直接看圖]"})
            if all(p["type"] == "text" for p in parts):
                out.append({"role": "user", "content": "\n".join(p["text"] for p in parts)})
            else:
                out.append({"role": "user", "content": parts})
        elif role == "assistant":
            text = "".join(b["text"] for b in blocks if b["type"] == "text")
            thinking = "".join(b.get("text", "") for b in blocks if b["type"] == "thinking")
            calls = [{"id": b["id"], "type": "function",
                      "function": {"name": b["name"], "arguments": json.dumps(b.get("args") or {}, ensure_ascii=False)}}
                     for b in blocks if b["type"] == "tool_call"]
            msg: dict = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            if echo == "all" or (echo == "turn" and k > turn_start and thinking):
                msg["reasoning_content"] = thinking
            # Responses 的加密推理只屬於原端點，不混進其他模型的 Chat Completions。
            details = [d for b in blocks if b["type"] == "thinking" and not b.get("responses_scope")
                       for d in (b.get("details") or [])]
            if details:
                msg["reasoning_details"] = details
            out.append(msg)
        elif role == "tool":
            extra = []
            for b in blocks:
                if b["type"] != "tool_result":
                    continue
                content = b["output"] or "(無輸出)"
                images = b.get("images") or []
                # 官方 Flash 直接把桌面與 MCP 圖片放在對應的工具結果，舊訊息維持原格式。
                if vision and tool_images and images and all(p.get('tool_image') for p in images):
                    content = [{"type": "text", "text": content}]
                    for p in images:
                        mt, data = load_image_b64(p)
                        content.append({"type": "image_url", "image_url": {"url": f"data:{mt};base64,{data}"}})
                else:
                    extra.extend(images)
                out.append({"role": "tool", "tool_call_id": b["id"], "content": content})
            # 一般相容端點把圖片放在工具結果後。
            # 圖在前、便條在後：便條只出現在最後一次請求，拿掉時圖那段的快取前綴不變
            parts = []
            for p in extra:
                if vision:
                    mt, data = load_image_b64(p)
                    parts.append({"type": "image_url", "image_url": {"url": f"data:{mt};base64,{data}"}})
                else:
                    parts.append({"type": "text", "text": f"[工具附上一張圖片：{p['path']}，此模型無法直接看圖]"})
            if parts:
                parts.insert(0, {"type": "text", "text": "[上面工具結果附的圖片]"})
            parts += [{"type": "text", "text": b["text"]} for b in blocks if b["type"] == "note"]
            if parts:  # 重點便條：工具結果後面另起一則，工具結果本身一個字都不動，快取前綴不受影響
                out.append({"role": "user", "content": parts if any(p["type"] != "text" for p in parts)
                            else "\n".join(p["text"] for p in parts)})
    return out


def _tool_images(blocks: list[dict]) -> list[dict]:
    return [i for b in blocks if b.get("type") == "tool_result" for i in (b.get("images") or [])]


_REASONING_MODELS = ("gpt-5", "gpt-6", "o1", "o3", "o4", "codex")


def _api_style(model: dict) -> str:
    """用哪種 API：寫 "responses" 走 /v1/responses、寫 "chat" 走 Chat Completions。

    沒寫時只有官方 OpenAI 的推理模型（gpt-5／gpt-6／o 系列）預設走 Responses，官方建議這類模型
    用 Responses 做工具呼叫；其他相容服務商一律維持 Chat Completions，行為不變。
    """
    v = str(model.get("api_style") or "").lower()
    if v in ("chat", "responses"):
        return v
    mid = str(model.get("model") or model.get("id") or "").lower()
    if "://api.openai.com" in str(model.get("base_url") or "") and mid.startswith(_REASONING_MODELS):
        return "responses"
    return "chat"


def _openai_responses(model: dict) -> bool:
    return _is_chatgpt(model) or urlsplit(model.get("base_url") or "").hostname == "api.openai.com"


def _all_turns(model: dict) -> bool:
    name = str(model.get("model") or model["id"]).lower()
    return _openai_responses(model) and bool(re.match(r"gpt-(?:5\.[456]|6)(?:[.-]|$)", name))


def _response_scope(model: dict) -> str:
    # 不存帳號原文。切換模型、服務商或登入帳號後，不把別處簽發的推理送過去。
    origin = [model["id"], model.get("model"), model.get("base_url"), model.get("chatgpt_account"), model.get("key_pool")]
    return hashlib.sha256(json.dumps(origin).encode()).hexdigest()[:24]


_NO_DIAGNOSTICS: set[tuple] = set()


def _comparison(model, kw, scope):
    """只向官方支援的 Responses 端點比對；自訂請求欄位照原設定送。ChatGPT 方案一律回無法判定，不送。"""
    if _is_chatgpt(model) or model.get("base_url") not in ("https://api.openai.com/v1", "https://api.openai.com/v1/"):
        return None
    name = kw["model"]
    extra = kw.get("extra_body") or {}
    if ((scope, name) in _NO_DIAGNOSTICS or "prompt_cache_options" in extra or "model" in extra
            or not re.fullmatch(r"gpt-(?:5\.[6-9]|6(?:\.\d+)?)(?:-[a-z0-9-]+)?", name)):
        return None
    return cachediag.comparison_id(name, scope)


def _cache_affinity(kw: dict, system: str, chatgpt: bool) -> None:
    """以對話和固定前綴分組。歷史、工具結果、回合編號和 OAuth token 不參與。"""
    sid = cachediag.SESSION.get()
    if not sid:
        return
    extra = kw.get("extra_body") or {}
    if "prompt_cache_key" in extra:
        key = extra["prompt_cache_key"]
    else:
        prefix = json.dumps([sid, system, kw.get("tools") or []], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        key = "pck_" + hashlib.sha256(prefix.encode()).hexdigest()[:24]
        kw["prompt_cache_key"] = key
    # ChatGPT 方案用 HTTP session-id 做快取分流；API key 端點只送 body。
    if chatgpt and isinstance(key, str) and re.fullmatch(r"[!-~]{1,64}", key):
        kw["extra_headers"] = {"session-id": key}


def _call_arguments(b: dict) -> str:
    args = b.get("args") or {}
    raw = b.get("arguments_json")
    if isinstance(raw, str):
        try:
            if json.loads(raw) == args:
                return raw
        except ValueError:
            pass
    return json.dumps(args, ensure_ascii=False)


def _to_responses(messages: list[dict], vision: bool, echo: str, model: dict | None = None) -> list[dict]:
    """WOOF 中立格式 → Responses API 的 input 陣列。

    user／assistant 訊息、function_call、function_call_output 都是一筆 item；
    reasoning item 只在有 id 時原樣送回（沒有 id 的舊思考無法回傳）。
    echo 的 turn 範圍跟 Chat Completions 一樣：只保留使用者最後一則訊息之後的思考。
    """
    scope = _response_scope(model) if model else None
    out: list[dict] = []
    turn_start = 0
    for k, m in enumerate(messages):
        if m["role"] == "user" and not (m.get("meta") or {}).get("internal"):
            turn_start = k
    for k, m in enumerate(messages):
        role, blocks = m["role"], m["content"]
        if role == "user":
            parts = []
            for b in blocks:
                if b["type"] in ("text", "note"):
                    parts.append({"type": "input_text", "text": b["text"]})
                elif b["type"] == "image":
                    if vision:
                        mt, data = load_image_b64(b)
                        parts.append({"type": "input_image", "image_url": f"data:{mt};base64,{data}"})
                    else:
                        parts.append({"type": "input_text", "text": f"[使用者附上一張圖片：{b['path']}，此模型無法直接看圖]"})
            if parts:
                out.append({"role": "user", "content": parts})
        elif role == "assistant":
            # 依原始輸出順序回放；同一回覆可能有多組推理、進度訊息及工具呼叫。
            origin = (m.get("meta") or {}).get("model")
            replay = echo == "all" or (echo == "turn" and k > turn_start)
            for b in blocks:
                if b["type"] == "thinking" and replay:
                    if model and (origin not in (None, model["id"]) or b.get("responses_scope", scope) != scope):
                        continue
                    for d in b.get("details") or []:
                        if not isinstance(d, dict) or not d.get("id") or d.get("type") != "reasoning":
                            continue
                        item = {"type": "reasoning", "id": d["id"], "summary": d.get("summary") or []}
                        if d.get("content"):
                            item["content"] = d["content"]
                        if d.get("encrypted_content"):
                            item["encrypted_content"] = d["encrypted_content"]
                        out.append(item)
                elif b["type"] == "text" and b["text"]:
                    item = {"type": "message", "role": "assistant",
                            "content": [{"type": "output_text", "text": b["text"]}]}
                    if b.get("phase") in ("commentary", "final_answer"):
                        item["phase"] = b["phase"]
                    out.append(item)
                elif b["type"] == "tool_call":
                    call = {"type": "function_call", "name": b["name"],
                            "arguments": _call_arguments(b), "call_id": b["id"]}
                    if b.get("item_id"):
                        call["id"] = b["item_id"]
                    if b.get("namespace"):
                        call["namespace"] = b["namespace"]
                    out.append(call)
        elif role == "tool":
            for b in blocks:
                if b["type"] == "tool_result":
                    out.append({"type": "function_call_output", "call_id": b["id"],
                                "output": b["output"] or "(無輸出)"})
            parts = []
            for p in _tool_images(blocks):
                if vision:
                    mt, data = load_image_b64(p)
                    parts.append({"type": "input_image", "image_url": f"data:{mt};base64,{data}"})
                else:
                    parts.append({"type": "input_text", "text": f"[工具附上一張圖片：{p['path']}，此模型無法直接看圖]"})
            if parts:
                parts.insert(0, {"type": "input_text", "text": "[上面工具結果附的圖片]"})
            notes = [b["text"] for b in blocks if b["type"] == "note"]
            if notes:
                parts.append({"type": "input_text", "text": "\n".join(notes)})
            if parts:
                out.append({"role": "user", "content": parts})
    return out


def _get(obj, name, default=None):
    """SDK 物件或 dict 都拿得到欄位（串流事件、response、usage 用）。"""
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _as_dict(obj):
    if isinstance(obj, dict):
        return obj
    if obj is None:
        return {}
    dump = getattr(obj, "model_dump", None)
    return dump() if callable(dump) else {}


def _merge_detail(details: list[dict], item: dict) -> None:
    """OpenRouter 串流的 reasoning_details 會分段送出；同 index、同 type 的片段接起來。

    Gemini 等模型的工具呼叫需要把 reasoning_details（含簽章）原樣回傳。
    """
    if not isinstance(item, dict):
        return
    for d in details:
        if d.get("index") == item.get("index") and d.get("type") == item.get("type"):
            for k, v in item.items():
                if k in ("text", "summary", "data", "signature") and isinstance(v, str):
                    d[k] = (d.get(k) or "") + v
                elif k not in d or d[k] is None:
                    d[k] = v
            return
    details.append(dict(item))




def _has_image(messages: list[dict]) -> bool:
    return any(b.get("type") == "image" or b.get("images") for m in messages if m["role"] in ("user", "tool")
               for b in m["content"])


def _short_reason(e, n: int = 160) -> str:
    b = getattr(e, "body", None)
    msg = ""
    if isinstance(b, dict):
        msg = str((b.get("error") or {}).get("message") if isinstance(b.get("error"), dict) else b.get("message") or b.get("detail") or "")
    msg = msg or str(getattr(e, "message", "") or e)
    return " ".join(msg.split())[:n]



# 連線層的讀取上限只當最後一道，要比上層 loop.THINK_WAIT 長：模型想很久時不送任何資料，不能在這裡先斷
_READ_S = 3700


def _keep_line(resp) -> None:
    """安靜 60 秒就開始替連線保溫：路由器不會因為太久沒資料把它丟掉。由作業系統問對方的作業系統，跟模型多久沒說話無關；
    連續 10 次（約 6 分鐘）都沒人應才算斷線，網路閃一下不會誤斷。"""
    try:
        s = resp.response.extensions["network_stream"].get_extra_info("socket")
        s.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        for k, v in (("TCP_KEEPIDLE", 60), ("TCP_KEEPINTVL", 30), ("TCP_KEEPCNT", 10)):
            if hasattr(socket, k):
                s.setsockopt(socket.IPPROTO_TCP, getattr(socket, k), v)
    except Exception:   # 拿不到底層連線（測試的假串流、特殊代理）就照原本的
        pass


async def _close(resp) -> None:
    """關掉串流回應（SDK 的串流有 close，測試的假串流可能只有 aclose 或都沒有）。"""
    c = getattr(resp, "close", None) or getattr(resp, "aclose", None)
    if c is not None:
        r = c()
        if asyncio.iscoroutine(r) or isinstance(r, asyncio.Future):
            await r


def _json_closed(text: str) -> bool:
    """參數 JSON 是否已經收尾（括號在字串外配平）：用來判斷同一個 index 來了新 id 是不是下一個呼叫。"""
    depth, in_str, esc, started = 0, False, False, False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            depth, started = depth + 1, True
        elif ch in "}]":
            depth -= 1
    return started and depth == 0 and not in_str

async def _describe_images(woof, messages: list[dict]) -> list[dict]:
    from woof.agent.loop import describe_images
    return await describe_images(messages)


def _pool_down_text(pool) -> str:
    """金鑰池全部不能用時給人看的說明：哪一種狀況、什麼時候恢復。"""
    es = pool.entries
    ex = [e for e in es if e.status == "exhausted" and e.until]
    if ex and len(ex) == len(es):
        t = time.strftime("%m-%d %H:%M", time.localtime(min(e.until for e in ex)))
        return f"金鑰池「{pool.name}」額度用完，{t} 重置；要現在用請在對話換一個模型，或在「設定 → API 金鑰」加一把"
    return f"金鑰池「{pool.name}」的 key 都在冷卻或失效，稍後再試或加一把新的"


def _effort_kwargs(style: str, effort: str | None) -> dict:
    if not effort or style == "none":
        return {}
    if style == "deepseek":
        if effort == "off":
            return {"extra_body": {"thinking": {"type": "disabled"}}}
        return {"reasoning_effort": effort, "extra_body": {"thinking": {"type": "enabled"}}}
    if style == "openrouter":
        if effort == "off":
            return {"extra_body": {"reasoning": {"enabled": False}}}
        return {"extra_body": {"reasoning": {"effort": effort}}}
    if style == "openai":
        # 關＝none（OpenAI 相容 API 的寫法）；模型不收就照 caps.OFF_WIRE 換 minimal、off
        return {"reasoning_effort": "none" if effort == "off" else effort}
    if style == "nim":
        # NVIDIA NIM Nemotron（Lightning、Omni、Laguna）：chat_template_kwargs.enable_thinking（實測 2026-11-11）
        return {"extra_body": {"chat_template_kwargs": {"enable_thinking": effort != "off"}}}
    return {}


def _responses_reasoning(model: dict, effort: str | None) -> dict:
    """Responses API 的 reasoning 參數：思考強度 reasoning.effort 跟摘要 summary。

    強度換算跟 Chat Completions 一樣（"off" 送 none），學到的拒收值兩邊共用；
    summary 要 "auto" 才會回摘要，摘要就當畫面顯示的思考內容。
    """
    if not effort or model.get("effort_style", "none") == "none":
        return {}
    v = caps.effort_value(model["id"], "none" if effort == "off" else effort)
    if v is None:
        return {}
    return {"reasoning": {"effort": v, "summary": "auto"}}


def _wire_effort(model: dict, effort: str | None) -> str | None:
    """這次實際送出的 reasoning_effort 值（沒送就 None）。"""
    ek = _effort_kwargs(model.get("effort_style", "none"), effort)
    v = ek.get("reasoning_effort") or ((ek.get("extra_body") or {}).get("reasoning") or {}).get("effort")
    return caps.effort_value(model["id"], v) if v else None


CHATGPT_NS = "woof"
_CHATGPT_NS_DESC = "WOOF 本機工具：檔案、終端機、網頁、看圖、子代理、排程等"

# ChatGPT 方案額度的錯誤碼（developers.openai.com/siwc/token-sharing-open-source/errors-and-recovery）。
# 值：(說明, 能不能等一下重送)。能重送的帶 503，交給上層「API 失敗自動重試」
_CHATGPT_ERRORS = {
    "subscription_sharing_user_not_eligible": ("這個 ChatGPT 帳號或工作區不能把方案額度用在 WOOF（免費方案目前不支援）", False),
    "subscription_sharing_usage_limit_exceeded": ("已達使用上限，詳見 https://chatgpt.com/settings/usage", False),
    "subscription_sharing_usage_unavailable": ("ChatGPT 暫時查不到額度狀態", True),
    "subscription_sharing_user_unavailable": ("ChatGPT 帳號或工作區暫時無法使用", True),
    "subscription_sharing_unsupported_capability": ("這次請求用到 ChatGPT 方案額度不支援的功能", False),
    "subscription_sharing_route_not_supported": ("ChatGPT 方案額度不支援這個 API 路徑", False),
    "subscription_sharing_invalid_user": ("ChatGPT 驗不過這個帳號的方案狀態，請到「設定 → 模型商」重新登入", False),
    "chatpass_v2_scope_not_authorized": ("這次登入的權限不包含這個請求，請重新登入並允許使用 ChatGPT 方案", False),
    "chatpass_v2_invalid_authorization_context": ("ChatGPT 的授權狀態不允許這個請求，請重新登入", False),
    "model_not_found": ("這個 ChatGPT 帳號不能用這個模型，請到「設定 → 模型商」重新取得模型清單", False),
}
_CHATGPT_LEGACY = {
    "subscription_sharing_v2_user_not_eligible": "subscription_sharing_user_not_eligible",
    "subscription_sharing_v2_route_not_supported": "subscription_sharing_route_not_supported",
    "subscription_sharing_v2_invalid_user": "subscription_sharing_invalid_user",
    "subscription_sharing_v2_user_unavailable": "subscription_sharing_user_unavailable",
}


_CHATGPT_LIMIT = "subscription_sharing_usage_limit_exceeded"


class ChatGPTPlanError(RuntimeError):
    """ChatGPT 方案額度回的錯誤。能重送的帶 status_code=503（上層照暫時性錯誤重試）。"""

    def __init__(self, msg: str, code: str = "", retry: bool = False) -> None:
        super().__init__(msg)
        self.code = code
        if retry:
            self.status_code = 503


def _is_chatgpt(model: dict) -> bool:
    return str(model.get("auth") or "").lower() in ("chatgpt_plan", "chatgpt")


def _leading_developer(model: dict) -> bool:
    """GPT-6.2 起，頂層 instructions 會被接到 input 後面、不算快取；固定提示改放 input 第一則 developer。
    舊模型及名稱認不出來的維持原樣。"""
    name = str(model.get("model") or model.get("id") or "").lower()
    m = re.search(r"gpt-(\d+)(?:\.(\d+))?", name)
    if not m:
        return False
    return (int(m.group(1)), int(m.group(2) or 0)) >= (6, 2)


def _norm_code(c) -> str:
    c = str(c or "")
    return _CHATGPT_LEGACY.get(c, c)


def _err_code(e) -> str:
    """APIStatusError 的 error.code。"""
    c = getattr(e, "code", None)
    if not c:
        b = getattr(e, "body", None)
        if isinstance(b, dict):
            inner = b.get("error") if isinstance(b.get("error"), dict) else b
            c = inner.get("code")
    return _norm_code(c)


def _chatgpt_error(code: str, detail: str = ""):
    hit = _CHATGPT_ERRORS.get(code)
    if not hit:
        return None
    msg, retry = hit
    tail = f"：{detail}" if detail else ""
    return ChatGPTPlanError(f"ChatGPT 方案：{msg}（{code}{tail}）", code, retry)


def _ns_tools(tools: list[dict]) -> list[dict]:
    """ChatGPT 方案額度只收包在 namespace 裡的 function 工具（預覽限制）。"""
    return [{"type": "namespace", "name": CHATGPT_NS, "description": _CHATGPT_NS_DESC,
             "tools": [{"type": "function", "name": t["name"], "description": t["description"],
                        "parameters": t["schema"]} for t in tools]}]


class OpenAICompat:
    def __init__(self, woof) -> None:
        self.woof = woof

    async def stream(self, model: dict, system: str, messages: list[dict], tools: list[dict], effort: str | None):
        from woof import media
        kind = media.kind_of(model)
        if kind != "chat":  # 生圖／影片模型：這則訊息當提示詞，回生成的檔案
            async for ev in media.chat_turn(self.woof, model, messages, kind):
                yield ev
            return
        pool = self.woof.keys(model.get("key_pool") or model.get("provider"))
        tried = 0
        waited = 0
        wait_budget = int(model.get("rate_limit_wait") or 0)
        if not model.get("vision") and _has_image(messages):
            messages = await _describe_images(self.woof, messages)
        if effort == "off" and "off" in (caps.learned(model["id"]).get("bad_effort") or []):
            effort = "low"   # 這個模型的思考關不掉（例如推理是強制的）：改用最低強度
        if _is_chatgpt(model):
            async for ev in self._stream_chatgpt(model, system, messages, tools, effort):
                yield ev
            return
        # 請求裡有圖、服務商回的錯看不出原因（例如 OpenDesign 對不能看圖的模型回 404 upstream_error）：
        # 圖片轉成文字重送一次；重送成功才記住不能看圖，重送也失敗就照常報錯
        img_probed = False
        img_guess = ""
        while True:
            entry = pool.get()
            base = str(model.get("base_url") or "")
            # 本機端點（例如本機 Ollama、GGUFRun）不需要 key；出錯一樣走下面的處理（思考強度降級等）
            keyless = entry is None and not pool.entries and any(h in base for h in ("://127.0.0.1", "://localhost", "://[::1]"))
            if entry is None and not keyless:
                if not pool.entries:
                    raise RuntimeError(f"「{model.get('label', model.get('id'))}」還沒設定 API key（金鑰池「{pool.name}」是空的），"
                                       "請到「設定 → API 金鑰」貼上")
                raise RuntimeError(_pool_down_text(pool))
            started = False
            try:
                async for ev in self._once("none" if keyless else entry.key, model, system, messages, tools, effort):
                    if img_guess and not started:
                        caps.learn(model["id"], no_vision=True, no_vision_why=img_guess)
                        yield {"type": "notice", "text": f"{model.get('label', model['id'])} 圖片轉成文字後就成功，判定不能直接看圖並記住"
                                                         f"（服務商原本回 {img_guess}）。判斷錯了可以到「設定 → 模型商」把看圖改成「能看」"}
                        img_guess = ""
                    started = True
                    yield ev
                return
            except openai.APIError as e:
                # 先假設有思考、會看圖；端點明說不支援就記下來，這次改掉重送（下次直接不送）。
                # 有的端點在 HTTP 200 的串流裡才回錯（例如 NIM 的 multimodal），所以抓 APIError 全部。
                hit = refusal.of_error(e)
                if hit:   # 內容被擋：不換 key、不改寫重送
                    raise refusal.RefusedError(hit) from e
                code = getattr(e, "status_code", None)
                if not started and code in (None, 400, 404, 415, 422):
                    body = f"{e.message} {json.dumps(e.body, ensure_ascii=False) if e.body else ''}"
                    name = model.get("label", model["id"])
                    from woof import media
                    k = media.kind_from_error(body)
                    if k:  # 服務商說這是圖片／影片模型：記住，這次直接改走生成
                        caps.learn(model["id"], kind=k)
                        yield {"type": "notice", "text": f"{name} 是{media.KIND_LABEL[k]}模型，已記住；這則訊息改當生成提示詞"}
                        async for ev in media.chat_turn(self.woof, model, messages, k):
                            yield ev
                        return
                    wire = _wire_effort(model, effort)
                    if wire and caps.is_effort_value_reject(body, wire):
                        # 只是這個強度值不收：記住，往下用最近一檔重送（關掉思考則換另一種寫法）
                        caps.learn_bad_effort(model["id"], wire)
                        nxt = _wire_effort(model, effort)
                        if nxt:
                            yield {"type": "notice", "text": f"{name} 不收思考強度「{wire}」，改用「{nxt}」並記住"}
                            tried = 0
                            continue
                        if effort == "off":
                            caps.learn_bad_effort(model["id"], "off")
                            yield {"type": "notice", "text": f"{name} 的思考不能關，改用最低強度「low」並記住"}
                            effort = "low"
                            tried = 0
                            continue
                    if effort == "off" and not wire and caps.is_effort_reject(body):
                        # 思考關不掉（端點說推理是強制的）：記住，改用最低強度重送，不是整個不送強度
                        caps.learn_bad_effort(model["id"], "off")
                        yield {"type": "notice", "text": f"{name} 的思考不能關，改用最低強度「low」並記住"}
                        effort = "low"
                        tried = 0
                        continue
                    if effort and model.get("effort_style", "none") != "none" and caps.is_effort_reject(body):
                        caps.learn(model["id"], no_effort=True)
                        model.update(effort_style="none", efforts=[], default_effort=None)
                        yield {"type": "notice", "text": f"{name} 不接受思考強度參數，已改成不送並記住（設定 → 模型可重新偵測）"}
                        tried = 0
                        continue
                    if _echo_mode(model) != "off" and "reasoning_content" in body and not caps.learned(model["id"]).get("no_echo"):
                        # 端點不收 assistant 訊息裡的 reasoning_content：記住，之後不回傳思考
                        caps.learn(model["id"], no_echo=True)
                        yield {"type": "notice", "text": f"{name} 不收回傳的思考內容，已改成不回傳並記住"}
                        tried = 0
                        continue
                    sure = caps.is_image_reject(body)
                    guess = (not sure and not img_probed and code in (400, 404, 415, 422)
                             and not caps.is_unavailable(body))
                    if model.get("vision") and _has_image(messages) and (sure or guess):
                        if model.get("vision_mode") == "on":
                            # 使用者手動指定能看圖：照他的，不記住；只有這一次先轉成文字
                            img_probed = True
                            yield {"type": "notice", "text": f"{name} 這次拒收圖片（你手動設成能看圖，所以不記住）；這次先轉成文字再送"}
                        elif guess:
                            img_probed = True
                            img_guess = f"{code}：{_short_reason(e, 300)}"
                            yield {"type": "notice", "text": f"{name} 回 {img_guess}；請求裡有圖片，先把圖片轉成文字重送一次"}
                        else:
                            why = _short_reason(e, 300)
                            caps.learn(model["id"], no_vision=True, no_vision_why=f"{code}：{why}")
                            yield {"type": "notice", "text": f"{name} 不能直接看圖（服務商回 {code}：{why}），已記住；圖片改給看圖模型轉成文字再送。"
                                                             "判斷錯了可以到「設定 → 模型商」把看圖改成「能看」"}
                        model["vision"] = False
                        messages = await _describe_images(self.woof, messages)
                        tried = 0
                        continue
                if not started and code in (403, 404, 410, 503):
                    body = f"{e.message} {json.dumps(e.body, ensure_ascii=False) if e.body else ''}"
                    if caps.is_unavailable(body):
                        # 服務商暫停或下架這個模型（例如免費路由需求太高暫停）：記一小時，選單標「暫停」，看圖改找下一個
                        why = _short_reason(e)
                        caps.mark_down(model["id"], why)
                        raise RuntimeError(f"{model.get('label', model['id'])} 現在不能用（服務商回 {code}：{why}）。"
                                           "這是服務商那邊暫停或下架，不是 WOOF 或金鑰的問題；先換一個模型，"
                                           "或在「設定 → 模型用途 → 備用模型」設一個，下次會自動切過去") from e
                if not isinstance(e, openai.APIStatusError):
                    raise
                tried += 1
                if e.status_code == 402 and entry is not None:
                    # 額度用完：這把 key 記到服務商說的重置時間（沒說就一天），期間不再送請求；還有別把 key 就換下一把
                    body = f"{e.message} {json.dumps(e.body, ensure_ascii=False) if e.body else ''}"
                    until = _reset_at(body) or time.time() + 86400
                    pool.mark(entry, "exhausted", until, f"HTTP 402 額度用完，{time.strftime('%m-%d %H:%M', time.localtime(until))} 重置")
                    if pool.get() is not None:
                        continue
                    raise RuntimeError(f"{model.get('label', model['id'])}：{_pool_down_text(pool)}（{_short_reason(e)}）") from e
                if e.status_code in _RETRY_STATUS and tried < len(pool.entries):
                    status = {429: "rate_limited"}.get(e.status_code, "invalid")
                    until = time.time() + (60 if status == "rate_limited" else 86400)
                    pool.mark(entry, status, until, f"HTTP {e.status_code}")
                    continue
                if e.status_code == 429 and not started and waited < wait_budget:
                    delay = min(5 * (1 + waited // 15), wait_budget - waited, 30)
                    waited += delay
                    yield {"type": "notice", "text": f"{model.get('label', model['id'])} 被限流，{delay} 秒後重試（累計 {waited}/{wait_budget} 秒）"}
                    await asyncio.sleep(delay)
                    tried = 0
                    continue
                raise

    async def _stream_chatgpt(self, model: dict, system: str, messages: list[dict], tools: list[dict], effort):
        """ChatGPT 方案額度：token 來自 woof.openai_oauth，401 先強制刷新一次，錯誤碼照官方說明處理。
        目前帳號的額度用完（或登入失效）才換下一個已登入的帳號，換過去就留著；模型商指定了帳號就不換。"""
        from woof import openai_oauth as oo

        fixed = bool(model.get("chatgpt_account"))
        tried: set[str] = set()   # 這次請求已經用過、確定不行的帳號
        model = {**model, "api_style": "responses", "base_url": model.get("base_url") or oo.API_BASE}
        acct = str(model.get("chatgpt_account") or oo.active_client_id())
        model["chatgpt_account"] = acct
        name = model.get("label", model["id"])
        refreshed = False
        while True:
            try:
                token = await asyncio.to_thread(oo.ensure_token, acct)
            except (oo.ReloginRequired, oo.PlanNotGranted) as e:
                tried.add(acct)
                nxt = "" if fixed else await asyncio.to_thread(oo.next_account, acct, tried)
                if not nxt:
                    raise ChatGPTPlanError(f"ChatGPT 方案：{e}") from e
                refreshed = False
                yield {"type": "notice", "text": f"ChatGPT 帳號「{oo.account_label(acct)}」登入失效，要重新登入；改用「{oo.account_label(nxt)}」接著做"}
                acct = model["chatgpt_account"] = nxt
                continue
            started = shown = False   # shown＝已經有內容送到畫面（只有「還在動」的訊號不算）
            err = None
            try:
                async for ev in self._once_responses(token, model, system, messages, tools, effort, chatgpt=True):
                    started = True
                    shown = shown or ev["type"] != "alive" or bool(ev.get("writing"))
                    yield ev
                return
            except ChatGPTPlanError as e:   # 串流開始後才回來的錯誤
                if e.code != _CHATGPT_LIMIT or err is not None:   # 上一個帳號的額度錯誤已經記著了：這是後來那個帳號自己出錯
                    raise
                err = e
            except openai.APIStatusError as e:
                code = _err_code(e)
                if e.status_code == 401 and not started:
                    if not refreshed:
                        refreshed = True
                        await asyncio.to_thread(oo.force_refresh, acct)
                        continue
                    await asyncio.to_thread(oo.mark_dead, acct)
                    continue   # 回到開頭：登入失效，換下一個帳號；沒得換就報要重新登入
                if (not started and code == "subscription_sharing_unsupported_capability" and effort
                        and model.get("effort_style", "none") != "none"):
                    # 已知：有的模型在方案額度下不收思考強度（opencode #54075）。記住，改成不送再試一次
                    caps.learn(model["id"], no_effort=True)
                    model.update(effort_style="none", efforts=[], default_effort=None)
                    yield {"type": "notice", "text": f"{name} 用 ChatGPT 方案時不收思考強度，已改成不送並記住"}
                    continue
                err = _chatgpt_error(code, _short_reason(e))
                if err is None:
                    raise
                if code != _CHATGPT_LIMIT:
                    raise err from e
            # 走到這裡＝這個帳號的額度用完了
            windows = await asyncio.to_thread(oo.note_limited, acct)
            if windows:
                parts = []
                for window in windows:
                    mins = window["minutes"]
                    label = {300: "5 小時", 10080: "每週"}.get(mins, f"{mins} 分鐘")
                    when = time.strftime("%m/%d %H:%M", time.localtime(window["reset"]))
                    parts.append(f"{label}額度已用完，{when} 重置")
                err = ChatGPTPlanError("ChatGPT 方案：" + "；".join(parts)
                                       + "。詳見 https://chatgpt.com/settings/usage", _CHATGPT_LIMIT)
            if fixed:
                raise err
            tried.add(acct)
            nxt = await asyncio.to_thread(oo.next_account, acct, tried)
            if not nxt:
                raise err
            text = f"ChatGPT 帳號「{oo.account_label(acct)}」額度用完，改用「{oo.account_label(nxt)}」接著做"
            if shown:   # 已經寫出一部分：交給上層重送這一步（正文寫到一半的會停下來，送「繼續」就用新帳號接著做）
                raise ChatGPTPlanError(text, _CHATGPT_LIMIT, retry=True)
            yield {"type": "notice", "text": text}
            acct = model["chatgpt_account"] = nxt
            refreshed = False

    async def _once(self, key: str, model: dict, system: str, messages: list[dict], tools: list[dict], effort):
        if _api_style(model) == "responses":
            async for ev in self._once_responses(key, model, system, messages, tools, effort):
                yield ev
            return
        async for ev in self._once_chat(key, model, system, messages, tools, effort):
            yield ev

    async def _max_out(self, key: str, model: dict, system: str, messages: list[dict]) -> int | None:
        """輸出上限：模型設定填的 → 服務商 API 回報的（本機伺服器沒上限就不送）→ 插件設定（預設 32000）。"""
        await limits.refresh(model, None if key == "none" else key)
        est = tokens.estimate_text(system) + tokens.estimate_messages(messages)
        return limits.max_tokens_for(model, int(self.woof.settings.get("max_tokens") or 32000), est)

    @model_http.stream(openai, "chat")
    async def _once_chat(self, key: str, model: dict, system: str, messages: list[dict], tools: list[dict], effort, *, http_client, request_scope):
        client = openai.AsyncOpenAI(http_client=http_client, api_key=key, base_url=model.get("base_url"), timeout=_READ_S,
                                    max_retries=sdk_retries(model))
        chat = [{"role": "system", "content": system}] + _to_chat(
            messages, bool(model.get("vision")), _echo_mode(model),
            tool_images=(urlsplit(model.get('base_url') or '').hostname == 'api.deepseek.com'
                         and (model.get('model') or model['id']) == 'deepseek-flash'))
        kw: dict = {
            "model": model.get("model") or model["id"],
            "messages": chat,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        mt = await self._max_out(key, model, system, messages)
        if mt:
            kw["max_tokens"] = mt
        if tools:
            kw["tools"] = [{"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["schema"]}} for t in tools]
        ek = _effort_kwargs(model.get("effort_style", "none"), effort)
        if "reasoning_effort" in ek:
            v = caps.effort_value(model["id"], ek["reasoning_effort"])
            if v is None:
                ek.pop("reasoning_effort")
            else:
                ek["reasoning_effort"] = v
        r_ = (ek.get("extra_body") or {}).get("reasoning")
        if isinstance(r_, dict) and r_.get("effort"):
            v = caps.effort_value(model["id"], r_["effort"])
            if v is None:
                r_.pop("effort")
            else:
                r_["effort"] = v
        extra = {**(model.get("extra_body") or {}), **ek.pop("extra_body", {})}
        kw.update(ek)
        if extra:
            kw["extra_body"] = extra
        cachediag.record(kw["model"], None, kw.get("tools"), chat,
                         {k: v for k, v in kw.items() if k not in ("messages", "tools", "stream", "stream_options")}, scope=request_scope)

        text, thinking = "", ""
        details: list[dict] = []
        calls: dict[int, dict] = {}
        slot_of: dict = {}   # 服務給的 index → 實際存放的位置
        usage = None
        finish = native = refused = ""
        resp = await client.chat.completions.create(**kw)
        _keep_line(resp)
        alive, writing, hidden = 0.0, Writing(), False
        try:
            async for chunk in resp:
                if time.monotonic() - alive > 1:   # 有資料在流（含工具參數這種不會變成字的）：讓上層的卡住偵測知道還活著
                    alive = time.monotonic()
                    yield writing.event()
                if getattr(chunk, "usage", None):
                    usage = chunk.usage
                if not chunk.choices:
                    continue
                if getattr(chunk.choices[0], "finish_reason", None):
                    finish = chunk.choices[0].finish_reason
                    native = (getattr(chunk.choices[0], "model_extra", None) or {}).get("native_finish_reason") or ""
                d = chunk.choices[0].delta
                extra_fields = getattr(d, "model_extra", None) or {}
                kinds = set()
                said_no = getattr(d, "refusal", None)
                if isinstance(said_no, str):
                    refused += said_no
                for item in extra_fields.get("reasoning_details") or []:
                    _merge_detail(details, item)
                    kinds.add(_get(item, "type"))
                r = getattr(d, "reasoning_content", None) or extra_fields.get("reasoning_content") or extra_fields.get("reasoning")
                if r or kinds:   # 只給摘要或加密的思考：打斷就白想了，告訴上層先別收
                    now_hidden = not r or bool(kinds & {"reasoning.summary", "reasoning.encrypted"})
                    if now_hidden != hidden:
                        hidden = now_hidden
                        yield {"type": "alive", "hidden": hidden}
                if r:
                    thinking += r
                    yield {"type": "thinking_delta", "text": r}
                if d.content:
                    text += d.content
                    yield {"type": "text_delta", "text": d.content}
                for tc in d.tool_calls or []:
                    raw_i = tc.index if tc.index is not None else 0
                    slot = slot_of.setdefault(raw_i, raw_i)
                    name = tc.function.name if tc.function else None
                    cur = calls.get(slot)
                    # 有的中轉站一次發好幾個工具時都標同一個 index，只靠 id 分：帶名字的新 id 而且
                    # （名字不同，或上一個參數已經收尾）就是下一個呼叫，不然會黏成「vision_analyzevision_analyze」
                    if (cur and tc.id and cur["id"] and str(tc.id) != cur["id"] and name
                            and (name != cur["name"] or _json_closed(cur["args"]))):
                        slot = slot_of[raw_i] = max(calls) + 1
                    c = calls.setdefault(slot, {"id": "", "name": "", "args": ""})
                    if tc.id:
                        c["id"] = str(tc.id)
                    if name:
                        c["name"] = name   # 名字是整段送來的，有的服務每段都重送一次，用覆寫不用接
                    if tc.function and tc.function.arguments:
                        c["args"] += tc.function.arguments
                    if writing.feed(slot, c["name"], (tc.function.arguments if tc.function else "") or ""):
                        yield writing.event()
        finally:
            await _close(resp)   # 中途收掉（插話、停止）時關掉連線，伺服器那邊才會停下，不會在背景繼續生成

        content: list[dict] = []
        if thinking or details:
            block = {"type": "thinking", "text": thinking}
            if details:
                block["details"] = details
            content.append(block)
        if text:
            content.append({"type": "text", "text": text})
        for i in sorted(calls):
            c = calls[i]
            try:
                args = json.loads(c["args"]) if c["args"].strip() else {}
            except json.JSONDecodeError:
                args = {"_raw": c["args"]}
            content.append({"type": "tool_call", "id": c["id"] or new_call_id(), "name": c["name"], "args": args})
        if usage:
            extra_u = getattr(usage, "model_extra", None) or {}
            # 快取欄位：DeepSeek 原生用 prompt_cache_hit_tokens；OpenRouter 等用 prompt_tokens_details.cached_tokens
            det = getattr(usage, "prompt_tokens_details", None) or extra_u.get("prompt_tokens_details") or {}
            if not isinstance(det, dict):
                det = det.model_dump() if hasattr(det, "model_dump") else {}
            cached = extra_u.get("prompt_cache_hit_tokens")
            if cached is None:
                cached = det.get("cached_tokens")
            cd = _as_dict(getattr(usage, "completion_tokens_details", None) or extra_u.get("completion_tokens_details"))
            yield {"type": "usage", "input_tokens": usage.prompt_tokens, "output_tokens": usage.completion_tokens,
                   "reasoning_tokens": cd.get("reasoning_tokens"),
                   "cache_read": cached, "cache_write": det.get("cache_write_tokens")}
        # 輸出長度用完被截斷：統一記成 max_tokens（和 Anthropic 的 stop_reason 一樣），接續插件據此請模型接著寫
        meta = {"stop_reason": "max_tokens"} if finish == "length" else {}
        if refused or finish in refusal.FINISH:
            meta = refusal.meta((native or finish) if finish in refusal.FINISH else "", refused)
        # 有些服務商（Respan 免費路由等）有算思考 token 卻不回傳思考內容：記下數量，畫面標「有思考、沒回傳內容」
        if usage and not thinking and not details and cd.get("reasoning_tokens"):
            meta["hidden_reasoning"] = int(cd["reasoning_tokens"])
        yield {"type": "message", "content": content, "meta": meta}

    @model_http.stream(openai, "responses", subscription_flag="chatgpt")
    async def _once_responses(self, key: str, model: dict, system: str, messages: list[dict],
                              tools: list[dict], effort, chatgpt: bool = False, *, http_client, request_scope):
        """Responses API（POST /responses）：送出 item 陣列，串流事件一個一個回來。

        思考是 reasoning item（摘要靠 reasoning.summary，原文要 include 才有）；
        工具呼叫是 function_call item，回結果用 call_id 對應的 function_call_output。
        """
        client = openai.AsyncOpenAI(http_client=http_client, api_key=key, base_url=model.get("base_url"), timeout=_READ_S,
                                    max_retries=0 if chatgpt else sdk_retries(model))
        echo = _echo_mode(model)
        if _all_turns(model) and echo == "turn" and model.get("echo_reasoning") != "turn":
            echo = "all"
        inp = _to_responses(messages, bool(model.get("vision")), echo, model)
        leading = bool(_openai_responses(model) and system and _leading_developer(model))
        if leading:
            inp.insert(0, {"role": "developer", "content": [{"type": "input_text", "text": system}]})
        kw: dict = {"model": model.get("model") or model["id"], "input": inp, "stream": True, "store": False}
        if not leading:
            kw["instructions"] = system
        if not chatgpt:   # ChatGPT 方案額度不收 max_output_tokens
            mt = await self._max_out(key, model, system, messages)
            if mt:
                kw["max_output_tokens"] = mt
        if tools:
            kw["tools"] = _ns_tools(tools) if chatgpt else [
                {"type": "function", "name": t["name"], "description": t["description"],
                 "parameters": t["schema"]} for t in tools]
        if echo != "off":  # 不在伺服器端留存時，要靠加密的思考內容才送得回下一輪
            kw["include"] = ["reasoning.encrypted_content"]
        kw.update(_responses_reasoning(model, effort))
        if model.get("extra_body"):
            kw["extra_body"] = model["extra_body"]
        if _openai_responses(model):
            _cache_affinity(kw, system, chatgpt)
        if (echo == "all" and _all_turns(model) and model.get("effort_style") != "none"
                and not caps.learned(model["id"]).get("no_all_turns")):
            kw.setdefault("reasoning", {})["context"] = "all_turns"
        items: dict[str, dict] = {}  # 串流依 item id 累積；完成事件可補齊漏掉的 item
        usage = None
        out_det: dict = {}
        stop = ""
        completed = False
        comparison = _comparison(model, kw, request_scope)
        while True:
            # 比對 ID 只隨這次 HTTP 請求送出，不進入固定參數、歷史或快取鍵。
            send = kw
            if comparison:
                send = {**kw, "extra_body": {**kw.get("extra_body", {}),
                        "prompt_cache_options": {"comparison_response_id": comparison}}}
            try:
                resp = await client.responses.create(**send)
                break
            except openai.BadRequestError as e:
                if refusal.of_error(e):
                    raise
                reason = f"{getattr(e, 'param', '')} {_short_reason(e)}".lower()
                # 只移除被明確退回的可選參數，各最多一次，串流開始後不重送。
                if comparison and ("prompt_cache_options" in reason or "comparison_response_id" in reason):
                    _NO_DIAGNOSTICS.add((request_scope, kw["model"]))
                    comparison = None
                    continue
                if not (kw.get("reasoning") or {}).get("context") or not ("reasoning.context" in reason or "all_turns" in reason):
                    raise
                caps.learn(model["id"], no_all_turns=True)
                kw["reasoning"].pop("context")
                if not kw["reasoning"]:
                    kw.pop("reasoning")
        # 以實際獲接受的參數比對前綴，避免把 context 降級誤判為下一次的參數變更。
        cachediag.record(kw["model"], system, kw.get("tools"), inp,
                         {k: v for k, v in kw.items() if k not in ("instructions", "input", "tools", "stream")}, scope=request_scope)
        _keep_line(resp)
        # 官方 GPT 可能整段想完才把內容一次送來：伺服器一回聲就當作在想，每寫完一項也可能又接著想
        thinks = _openai_responses(model) and (kw.get("reasoning") or {}).get("effort") != "none"
        alive, writing = 0.0, Writing()
        try:
            async for ev in resp:
                if time.monotonic() - alive > 1:   # 有資料在流（含工具參數這種不會變成字的）：讓上層的卡住偵測知道還活著
                    alive = time.monotonic()
                    yield writing.event()
                kind = _get(ev, "type", "")
                if kind == "response.output_text.delta":
                    d = _get(ev, "delta") or ""
                    iid = _get(ev, "item_id") or "message"
                    it = items.setdefault(iid, {"type": "message"})
                    it["text"] = it.get("text", "") + d
                    yield {"type": "text_delta", "text": d}
                elif kind in ("response.reasoning_summary_text.delta", "response.reasoning_text.delta"):
                    d = _get(ev, "delta") or ""
                    if d:
                        if kind == "response.reasoning_text.delta":   # 思考原文有傳回來：打斷也能交還
                            yield {"type": "alive", "hidden": False}
                        key = "summary_delta" if kind == "response.reasoning_summary_text.delta" else "content_delta"
                        iid = _get(ev, "item_id") or "reasoning"
                        it = items.setdefault(iid, {"type": "reasoning"})
                        it[key] = it.get(key, "") + d
                        yield {"type": "thinking_delta", "text": d}
                elif kind in ("response.output_item.added", "response.output_item.done"):
                    if kind.endswith(".added") and _get(_get(ev, "item"), "type") == "reasoning":
                        yield {"type": "alive", "hidden": True}   # 開始想了，只會給摘要：打斷就白想了
                    _merge_response_item(items, _as_dict(_get(ev, "item")), _get(ev, "output_index", len(items)))
                    if thinks and kind.endswith(".done"):
                        yield {"type": "alive", "hidden": True}
                elif kind == "response.created" and thinks:
                    yield {"type": "alive", "hidden": True}
                elif kind in ("response.function_call_arguments.delta", "response.function_call_arguments.done"):
                    it = items.get(_get(ev, "item_id") or "")
                    if it is not None:
                        if kind.endswith(".delta"):
                            it["arguments"] = it.get("arguments", "") + (_get(ev, "delta") or "")
                            if writing.feed(_get(ev, "item_id"), it.get("name") or "", _get(ev, "delta") or ""):
                                yield writing.event()
                        elif _get(ev, "arguments") is not None:
                            it["arguments"] = _get(ev, "arguments")
                elif kind in ("response.completed", "response.incomplete"):
                    completed = True
                    r = _as_dict(_get(ev, "response"))
                    usage = _get(r, "usage") or usage
                    order = [_merge_response_item(items, _as_dict(raw), i) for i, raw in enumerate(_get(r, "output") or [])]
                    if order and set(items).issubset(order):
                        items = {iid: items[iid] for iid in order if iid in items}
                    udet = _as_dict(_get(usage, "input_tokens_details"))
                    trans = _get(r, "input_transformations")
                    if isinstance(trans, list):
                        trans = [_as_dict(x) for x in trans]
                    cachediag.observe(
                        response_id=_get(r, "id") or "",
                        response_completed=kind == "response.completed" and _get(r, "status") in (None, "completed"),
                        comparison_requested=bool(comparison),
                        response_model=_get(r, "model") or "",
                        service_tier=_get(r, "service_tier") or "",
                        prompt_cache_diagnostics=_as_dict(_get(r, "prompt_cache_diagnostics")) or None,
                        input_transformations=trans,
                        cache_write_reported=("cache_write_tokens" in udet) if usage else None,
                    )
                    if _get(r, "status") == "incomplete":
                        reason = _get(_as_dict(_get(r, "incomplete_details")), "reason") or ""
                        if reason in ("max_output_tokens", "max_tokens"):
                            stop = "max_tokens"
                        elif reason in refusal.FINISH:
                            stop = "refusal"
                elif kind in ("response.failed", "error"):
                    obj = _get(ev, "response") or ev
                    eobj = _as_dict(_get(obj, "error")) or _as_dict(obj)
                    msg = _get(eobj, "message") or "Responses API 回報錯誤"
                    failed = RuntimeError(str(msg))
                    failed.code = _get(eobj, "code")
                    hit = refusal.of_error(failed)
                    if hit:
                        raise refusal.RefusedError(hit)
                    if chatgpt:   # 額度用完這類錯誤可能在串流開始後才以 response.failed 回來
                        err = _chatgpt_error(_norm_code(_get(eobj, "code")), " ".join(str(msg).split())[:160])
                        if err is not None:
                            raise err
                    raise RuntimeError(f"Responses API 錯誤：{' '.join(str(msg).split())[:200]}")
        finally:
            await _close(resp)   # 中途收掉（插話、停止）時關掉連線，伺服器那邊才會停下，不會在背景繼續生成
        if chatgpt and not completed:   # 官方要求：沒收到 response.completed 不算成功
            raise ChatGPTPlanError("ChatGPT 方案：回應串流在 response.completed 之前斷了", "stream_incomplete", retry=True)

        content = _response_blocks(items, _response_scope(model))
        thinking = any(b["type"] == "thinking" and b["text"] for b in content)
        if usage:
            det = _as_dict(_get(usage, "input_tokens_details"))
            out_det = _as_dict(_get(usage, "output_tokens_details"))
            yield {"type": "usage", "input_tokens": _get(usage, "input_tokens"),
                   "output_tokens": _get(usage, "output_tokens"), "reasoning_tokens": out_det.get("reasoning_tokens"),
                   "cache_read": det.get("cached_tokens"), "cache_write": det.get("cache_write_tokens")}
        meta = {"stop_reason": stop} if stop else {}
        refused = "".join(p.get("refusal") or "" for it in items.values() if it["type"] == "message"
                          for p in map(_as_dict, it.get("content") or []) if p.get("type") == "refusal")
        if refused or stop == "refusal":
            meta = refusal.meta("content_filter" if stop == "refusal" else "", refused)
        # 有算思考 token 卻只回摘要、沒內容時，畫面標「有思考、沒回傳內容」（跟 Chat Completions 一樣）
        if usage and not thinking and out_det.get("reasoning_tokens"):
            meta["hidden_reasoning"] = int(out_det["reasoning_tokens"])
        yield {"type": "message", "content": content, "meta": meta}


def _reasoning_parts_text(parts) -> str:
    if not isinstance(parts, list):
        return ""
    out = []
    for raw in parts:
        p = _as_dict(raw)
        if p.get("type") in ("summary_text", "reasoning_text", "text") and isinstance(p.get("text"), str):
            out.append(p["text"])
    return "".join(out)


def _merge_response_item(items: dict, item: dict, index: int) -> str | None:
    kind = item.get("type")
    if kind not in ("message", "reasoning", "function_call"):
        return None
    iid = item.get("id") or f"item_{index}"
    it = items.setdefault(iid, {})
    for k, v in item.items():
        if v is not None and (v or k not in it):
            it[k] = v
    return iid


def _response_blocks(items: dict, scope: str) -> list[dict]:
    """依 Responses 輸出順序保存；結尾事件優先，缺項時採用串流內容。"""
    blocks = []
    for it in items.values():
        if it["type"] == "reasoning":
            d = {k: it[k] for k in ("type", "id", "encrypted_content") if it.get(k)}
            for key, part in (("summary", "summary_text"), ("content", "reasoning_text")):
                if it.get(key):
                    d[key] = [_as_dict(p) for p in it[key]]
                elif it.get(key + "_delta"):
                    d[key] = [{"type": part, "text": it[key + "_delta"]}]
            text = _reasoning_parts_text(d.get("summary")) or _reasoning_parts_text(d.get("content"))
            blocks.append({"type": "thinking", "text": text, "details": [d], "responses_scope": scope})
        elif it["type"] == "message":
            text = "".join(p.get("text") or "" for p in it.get("content") or []
                           if p.get("type") == "output_text") or it.get("text")
            if text:
                block = {"type": "text", "text": text}
                if it.get("phase") in ("commentary", "final_answer"):
                    block["phase"] = it["phase"]
                blocks.append(block)
        elif it["type"] == "function_call":
            raw = it.get("arguments") or ""
            try:
                args = json.loads(raw) if raw.strip() else {}
            except json.JSONDecodeError:
                args = {"_raw": raw}
            call = {"type": "tool_call", "id": it.get("call_id") or new_call_id(), "name": it.get("name") or "",
                    "args": args, "item_id": it.get("id")}
            if raw and raw != json.dumps(args, ensure_ascii=False):
                call["arguments_json"] = raw
            if it.get("namespace"):
                call["namespace"] = it["namespace"]
            blocks.append(call)
    return blocks


def register(woof):
    woof.add_provider("openai_compat", OpenAICompat(woof))
