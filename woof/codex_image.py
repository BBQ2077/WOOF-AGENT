"""用 Codex 訂閱授權呼叫 GPT Image 生圖。"""
from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import threading
import uuid
from pathlib import Path

import httpx
from PIL import Image

from . import codex_quota, media, store

URL = "https://chatgpt.com/backend-api/codex/images/generations"
MODEL = "gpt-image-2"
SIZES = ("auto", "1024x1024", "1536x1024", "1024x1536")
QUALITIES = ("auto", "low", "medium", "high")
MAX_IMAGE = 32 * 1024 * 1024
MAX_BODY = 4 * ((MAX_IMAGE + 2) // 3) + 1024 * 1024
MAX_PROMPT = 12_000
_FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}
_QUOTA_LOCK = threading.Lock()


class ImageGenerationError(RuntimeError):
    """生圖失敗時回傳給工具的錯誤。"""


def _as_count(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def quota_info(sid: str) -> dict:
    """這個對話的 GPT 生圖上限與已生張數；limit=0 表示不限制。"""
    with _QUOTA_LOCK:
        state = (store.get_session(sid) or {}).get("engine_state") or {}
    limit = _as_count(state.get("gpt_image_limit"))
    used = _as_count(state.get("gpt_image_used"))
    return {"limit": limit, "used": used, "remaining": max(0, limit - used) if limit else None}


def _reserve(sid: str) -> int | None:
    with _QUOTA_LOCK:
        session = store.get_session(sid)
        if session is None:
            return None
        state = dict(session.get("engine_state") or {})
        limit = _as_count(state.get("gpt_image_limit"))
        used = _as_count(state.get("gpt_image_used"))
        if limit and used >= limit:
            raise ImageGenerationError(f"這個對話的 GPT 生圖上限是 {limit} 張，已生 {used} 張。")
        used += 1
        state["gpt_image_used"] = used
        store.update_session(sid, engine_state=state)
        return used


def _release(sid: str) -> None:
    with _QUOTA_LOCK:
        session = store.get_session(sid)
        if session is None:
            return
        state = dict(session.get("engine_state") or {})
        used = _as_count(state.get("gpt_image_used"))
        if used:
            state["gpt_image_used"] = used - 1
            store.update_session(sid, engine_state=state)


def _request_body(prompt: str, size: str, quality: str) -> dict:
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > MAX_PROMPT:
        raise ImageGenerationError("請提供非空白的畫面描述（最多 12,000 字）。")
    if size not in SIZES or quality not in QUALITIES:
        raise ImageGenerationError("不支援這個尺寸或畫質。")
    return {"model": MODEL, "prompt": prompt.strip(), "size": size, "quality": quality, "n": 1}


def _status_error(status: int) -> ImageGenerationError:
    messages = {
        400: "GPT 生圖無法處理這筆請求，請檢查提示詞或生圖參數。",
        401: "ChatGPT 授權未被接受，請重新連接 Codex 額度授權。",
        402: "ChatGPT 訂閱的生圖額度不足。",
        403: "目前的 ChatGPT 帳號或工作區未開通這個生圖端點。",
        404: "目前的 ChatGPT 訂閱或服務端未提供 Codex 生圖端點。",
        429: "GPT 生圖已達用量上限或暫時限流，請稍後再試。",
    }
    return ImageGenerationError(f"{messages.get(status, 'GPT 生圖服務未成功回應。')}（HTTP {status}）")


def _parse(data: bytearray) -> tuple[bytes, str]:
    try:
        images = json.loads(data)["data"]
        if not isinstance(images, list) or len(images) != 1:
            raise ValueError("圖片數量不符")
        encoded = images[0]["b64_json"]
        if not isinstance(encoded, str) or len(encoded) > 4 * ((MAX_IMAGE + 2) // 3):
            raise ValueError("圖片資料大小不符")
        raw = base64.b64decode(encoded, validate=True)
        if not raw or len(raw) > MAX_IMAGE:
            raise ValueError("圖片大小不符")
        with Image.open(io.BytesIO(raw)) as im:
            ext = _FORMATS.get(im.format)
            if not ext or im.width * im.height > 20_000_000 or getattr(im, "n_frames", 1) != 1:
                raise ValueError("不支援的圖片格式")
            im.verify()
        return raw, ext
    except (KeyError, TypeError, ValueError, OSError, binascii.Error, Image.DecompressionBombError) as exc:
        raise ImageGenerationError("GPT 回應沒有可用的圖片。") from exc


async def generate(prompt: str, *, session_id: str, size: str = "auto",
                   quality: str = "auto", still_enabled=lambda: True,
                   quota_session_id: str | None = None) -> Path:
    payload = _request_body(prompt, size, quality)
    if not still_enabled():
        raise ImageGenerationError("這個對話的 image_generate2-GPT 已關閉，可在「上下文 → 本回合工具」開啟。")
    try:
        access, account = await asyncio.to_thread(codex_quota.credentials_for_image)
    except codex_quota.ReloginRequired as exc:
        raise ImageGenerationError("請先到「設定 → 模型商 → ChatGPT 方案」連接 Codex 額度授權。") from exc
    except Exception as exc:
        raise ImageGenerationError("讀取 ChatGPT 授權失敗，請重新連接 Codex 額度授權。") from exc
    if not still_enabled():     # 等待授權期間，工具可能已在其他分頁被關閉。
        raise ImageGenerationError("這個對話的 image_generate2-GPT 已關閉，可在「上下文 → 本回合工具」開啟。")

    quota_sid = quota_session_id or session_id
    reserved = _reserve(quota_sid)
    done = False
    try:
        headers = {"Authorization": f"Bearer {access}", "ChatGPT-Account-Id": account,
                   "Accept": "application/json", "User-Agent": "codex-cli",
                   "originator": codex_quota.ORIGINATOR, "x-codex-image-turn-id": str(uuid.uuid4())}
        body = bytearray()
        try:
            async with asyncio.timeout(240):
                async with httpx.AsyncClient(timeout=httpx.Timeout(220, connect=15), follow_redirects=False,
                                             transport=httpx.AsyncHTTPTransport(retries=0)) as client:
                    async with client.stream("POST", URL, headers=headers, json=payload) as response:
                        if response.status_code != 200:
                            raise _status_error(response.status_code)
                        async for chunk in response.aiter_bytes(chunk_size=65_536):
                            body.extend(chunk)
                            if len(body) > MAX_BODY:
                                raise ImageGenerationError("GPT 生圖的回傳大小超出上限。")
        except (httpx.RequestError, TimeoutError) as exc:
            raise ImageGenerationError("GPT 生圖連線中斷或逾時，請稍後再試。") from exc
        raw, ext = await asyncio.to_thread(_parse, body)
        path = media._out(ext, session_id)
        try:
            path.write_bytes(raw)
        except OSError as exc:
            path.unlink(missing_ok=True)
            raise ImageGenerationError("GPT 已回傳圖片，但無法存到這個對話。") from exc
        done = True
        return path
    finally:
        if reserved is not None and not done:
            _release(quota_sid)
