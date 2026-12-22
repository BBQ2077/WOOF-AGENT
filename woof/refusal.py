"""模型被安全過濾器擋下：各家的講法不同，在這裡統一成 {"category", "explanation"}。

- Anthropic：HTTP 200，stop_reason="refusal"，stop_details 帶類別和說明（兩者都可能沒有）
- Chat Completions：finish_reason="content_filter"，或 delta.refusal
- Responses API：incomplete_details.reason="content_filter"，或訊息裡的 refusal 內容
- 其他：直接回錯誤（內容政策、內容風險這類代碼或字樣）
"""
from __future__ import annotations

import json
import re

FINISH = {"content_filter", "refusal", "safety", "sensitive", "prohibited_content"}

LABELS = {
    "cyber": "網路安全",
    "bio": "生物相關風險",
    "frontier_llm": "協助開發競爭的 AI 模型",
    "reasoning_extraction": "要求模型吐出內部思考",
    "general_harms": "一般有害內容",
    "cyber_policy": "網路安全",
    "content_filter": "內容過濾",
    "refusal": "模型拒絕回答",
    "safety": "安全過濾",
    "sensitive": "敏感內容",
    "prohibited_content": "禁止的內容",
    "content_policy_violation": "違反內容政策",
    "moderation_blocked": "內容審查",
    "data_inspection_failed": "內容審查",
}

# 只認很明確的代碼和句子：一般的格式錯誤、權限錯誤不能誤判成被擋
_CODES = ("content_filter", "content_policy_violation", "moderation_blocked", "data_inspection_failed", "cyber_policy",
          "responsibleaipolicyviolation", "prohibited_content")
_PAT = re.compile(
    r"content exists risk|blocked by (?:our |the )?content filter|content filtering policy|content management policy"
    r"|flagged as potentially violating|violat\w+ (?:our|the) (?:usage|content|safety) polic"
    r"|rejected (?:by|as a result of) (?:our|the) safety system|requires moderation on|input was flagged", re.I)


class RefusedError(RuntimeError):
    """被安全過濾器擋下。重送、換 key、換模型都不做。"""

    def __init__(self, info: dict) -> None:
        self.info = info
        super().__init__("被安全過濾器擋下：" + reason(info))


def meta(category=None, explanation=None) -> dict:
    return {"stop_reason": "refusal",
            "refusal": {"category": str(category or ""), "explanation": " ".join(str(explanation or "").split())[:600]}}


def of_meta(m: dict | None) -> dict | None:
    m = m or {}
    if m.get("stop_reason") in FINISH:
        return m.get("refusal") or {"category": "", "explanation": ""}
    return None


def _error_code(e, body) -> str:
    err = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else body
    code = (err.get("code") or err.get("type")) if isinstance(err, dict) else None
    return str(code or getattr(e, "code", None) or "")


def of_error(e: BaseException) -> dict | None:
    """錯誤是不是內容被擋；不是就回 None。"""
    if isinstance(e, RefusedError):
        return e.info
    body = getattr(e, "body", None)
    code = _error_code(e, body)
    text = str(getattr(e, "message", "") or e)
    full = text + (" " + json.dumps(body, ensure_ascii=False, default=str) if body else "")
    if code.lower() not in _CODES and not _PAT.search(full):
        return None
    err = body.get("error") if isinstance(body, dict) and isinstance(body.get("error"), dict) else body
    said = str((err.get("message") if isinstance(err, dict) else "") or text)
    return meta(code if code.lower() in _CODES else "", said)["refusal"]


def reason(info: dict) -> str:
    """一行原因：類別＋服務商的原話；都沒有就直說沒給。"""
    cat, said = info.get("category") or "", info.get("explanation") or ""
    label = LABELS.get(cat.lower())
    head = f"{label}（{cat}）" if label else cat
    return "：".join(x for x in (head, said) if x) or "服務商沒有提供原因"


def notice(info: dict, model: str) -> str:
    """存進對話、顯示給使用者看的說明。"""
    cat, said = info.get("category") or "", info.get("explanation") or ""
    label = LABELS.get(cat.lower())
    lines = ["**被安全過濾器擋下，已停止。**", ""]
    if cat:
        lines.append(f"- **封禁類別**：{label}（{cat}）" if label else f"- **封禁類別**：{cat}")
    lines.append(f"- **服務商說明**：{said}" if said else "- **服務商說明**：沒有提供" + ("詳細說明" if cat else "原因"))
    lines += [f"- **模型**：{model}", "", "沒有重送，也沒有換模型。要繼續，可以按那句話旁邊的鉛筆改寫後重送。"]
    return "\n".join(lines)
