"""ChatGPT 訂閱剩餘額度：WOOF 內建的獨立 Codex OAuth 連接。

流程照 OpenAI 官方 openai/codex 公開的 OAuth 授權與 WHAM usage 端點，不需要安裝 Codex CLI：
- 瀏覽器登入 https://auth.openai.com/oauth/authorize（PKCE S256、本機 127.0.0.1 回呼）
- 授權碼換 token：https://auth.openai.com/oauth/token
- 查額度：GET https://chatgpt.com/backend-api/wham/usage
這條授權跟 WOOF 的 Sign in with ChatGPT 推理登入分開，憑證獨立存在 data/codex_quota.json
（access／refresh／id token 用 DPAPI 加密）；背景刷新額度資料。
「image_generate2-GPT」開啟後，會用這份授權呼叫 GPT Image。
refresh token 會輪替，刷新時用執行緒鎖＋跨行程鎖。查詢失敗時保留上次成功資料。
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import http.server
import json
import math
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from woof import dpapi, openai_oauth
from woof.config import DATA

CLIENT_ID = "app_EMoamEEZ73f0CkXaXp7hrann"
ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = ISSUER + "/oauth/authorize"
TOKEN_URL = ISSUER + "/oauth/token"
USAGE_URL = "https://chatgpt.com/backend-api/wham/usage"
SCOPES = "openid profile email offline_access api.connectors.read api.connectors.invoke"
ORIGINATOR = "codex_cli_rs"
CALLBACK_PATH = "/auth/callback"
DEFAULT_PORT = 1455
REFRESH_MARGIN_S = 120
LOCK_TIMEOUT_S = 90.0
LOGIN_TIMEOUT_S = 900
POLL_INTERVAL_S = 300

STORE_FILE = DATA / "codex_quota.json"
LOCK_FILE = DATA / "codex_quota.lock"
DEAD_CODES = frozenset({"invalid_grant", "invalid_refresh_token", "token_expired",
                        "refresh_token_expired", "refresh_token_invalidated",
                        "refresh_token_reused"})


class ReloginRequired(RuntimeError):
    """獨立額度授權已失效，要重新連接。"""


class _HTTPError(RuntimeError):
    def __init__(self, status: int, code: str = "", description: str = "") -> None:
        self.status = status
        self.code = code
        self.description = description
        detail = f"（{description[:200]}）" if description else ""
        super().__init__(f"HTTP {status} {code or 'error'}{detail}")


# ── 檔案與鎖 ────────────────────────────────────────────────────────────────

# 第一個帳號存在檔案最外層，其他帳號存在 "more"（一個 email 一份）。

def _read_all() -> dict:
    try:
        data = json.loads(STORE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    more = data.get("more")
    data["more"] = {k: v for k, v in more.items() if isinstance(v, dict)} if isinstance(more, dict) else {}
    for slot in (data, *data["more"].values()):
        for k in ("account", "last"):
            if not isinstance(slot.get(k), dict):
                slot[k] = {}
    return data


def _mail(rec: dict) -> str:
    return str(rec.get("email") or "").strip().casefold()


def _active_mail() -> str:
    """目前聊天用的 ChatGPT 帳號。"""
    return _mail(openai_oauth.accounts().get(openai_oauth.active_client_id()) or {})


def _load_store(email: str = "") -> dict:
    """一個帳號的額度授權：指定的 → 目前聊天用的帳號 → 第一個有連接的。"""
    data = _read_all()
    slots = {"": {k: v for k, v in data.items() if k != "more"}, **data["more"]}
    want = email.strip().casefold() or _active_mail()
    linked = [k for k, s in slots.items() if s["account"]]
    key = next((k for k in linked if want and _mail(slots[k]["account"]) == want), linked[0] if linked else "")
    return {**slots[key], "slot": key}


def _save_store(store: dict) -> None:
    data = _read_all()
    key = store.get("slot") or ""
    slot = {k: v for k, v in store.items() if k not in ("slot", "more")}
    if not key:
        data = {**slot, "more": data["more"]}
    elif slot.get("account"):
        data["more"][key] = slot
    else:
        data["more"].pop(key, None)
    openai_oauth._atomic_write(STORE_FILE, data)


def _login_slot(rec: dict) -> dict:
    """新授權存哪裡：同一個帳號更新原本那份；兩邊都是聊天用得到的帳號就各存一份；其他情況換掉目前這份。"""
    mail = _mail(rec)
    cur = _load_store(mail)
    old = _mail(cur["account"])
    chat = {_mail(a) for a in openai_oauth.accounts().values()}
    if not cur["account"] or not mail or old == mail or not {mail, old} <= chat:
        return cur
    return {"slot": mail if _read_all()["account"] else ""}


def _enc(v: str) -> str:
    return dpapi.encrypt(v) if v else ""


def _dec(v: str) -> str:
    return dpapi.decrypt(v) if v else ""


def _lock(timeout: float = LOCK_TIMEOUT_S):
    from .oauth_lock import exclusive
    return exclusive(LOCK_FILE, timeout)


def _call(url: str, *, method: str = "GET", headers: dict | None = None,
          form: dict | None = None, js: dict | None = None, timeout: float = 30) -> dict:
    h = {"Accept": "application/json", **(headers or {})}
    data = None
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        h["Content-Type"] = "application/x-www-form-urlencoded"
    elif js is not None:
        data = json.dumps(js).encode()
        h["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(2_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        code = desc = ""
        with contextlib.suppress(Exception):
            raw = exc.read(100_000).decode("utf-8", "replace")
            payload = json.loads(raw or "{}")
            err = payload.get("error") if isinstance(payload, dict) else ""
            if isinstance(err, dict):
                code = str(err.get("code") or err.get("type") or "")
                desc = str(err.get("message") or "")
            else:
                code = str(err or payload.get("error_code") or "")
                desc = str(payload.get("error_description") or payload.get("message") or "")
        exc.close()
        raise _HTTPError(exc.code, code, desc) from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"連線失敗：{getattr(exc, 'reason', exc)}") from None
    if not raw.strip():
        return {}
    try:
        out = json.loads(raw)
    except json.JSONDecodeError:
        raise RuntimeError("伺服器回應不是 JSON") from None
    if not isinstance(out, dict):
        raise RuntimeError("伺服器回應格式錯誤")
    return out


def _claims_info(claims: dict) -> dict:
    auth = claims.get("https://api.openai.com/auth")
    if not isinstance(auth, dict):
        auth = {}
    account_id = auth.get("chatgpt_account_id") or claims.get("chatgpt_account_id") or ""
    plan_type = auth.get("chatgpt_plan_type") or claims.get("chatgpt_plan_type") or ""
    return {"account_id": str(account_id or ""), "plan_type": str(plan_type or ""),
            "email": str(claims.get("email") or ""), "sub": str(claims.get("sub") or "")}


def wham_windows(data: dict) -> list[dict]:
    """把 WHAM usage 回應轉成 WOOF 的時窗：[{minutes, remaining, reset}]。"""
    limit = data.get("rate_limit")
    if not isinstance(limit, dict):
        outer = data.get("rate_limits")
        if isinstance(outer, dict):
            limit = outer.get("rate_limit") if isinstance(outer.get("rate_limit"), dict) else outer
    if not isinstance(limit, dict):
        return []
    out = []
    for key in ("primary_window", "secondary_window"):
        w = limit.get(key)
        if not isinstance(w, dict):
            continue
        sec, used, reset = (w.get(k) for k in ("limit_window_seconds", "used_percent", "reset_at"))
        if type(sec) not in (int, float) or not math.isfinite(sec) or sec <= 0:
            continue
        if type(used) not in (int, float) or not math.isfinite(used):
            continue
        minutes = int(round(sec / 60))
        if minutes <= 0:
            continue
        reset_at = reset if type(reset) is int and 0 < reset < 100_000_000_000 else None
        out.append({"minutes": minutes, "remaining": max(0, min(100, 100 - used)), "reset": reset_at})
    return sorted(out, key=lambda w: w["minutes"])


# ── 登入 ────────────────────────────────────────────────────────────────────

_DONE_HTML = """<!doctype html><meta charset="utf-8"><title>WOOF</title>
<body style="font-family:system-ui;padding:3em;text-align:center">
<h2>{title}</h2><p>{msg}</p><p>可以關掉這個分頁，回到 WOOF。</p></body>"""


class _Callback(http.server.BaseHTTPRequestHandler):
    attempt: "LoginAttempt"

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != CALLBACK_PATH:
            self.send_response(404)
            self.end_headers()
            return
        params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        ok, msg = self.server.attempt._on_callback(params)  # type: ignore[attr-defined]
        body = _DONE_HTML.format(title="額度授權完成" if ok else "額度授權沒有完成", msg=msg).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # 不把網址（含 code）印到日誌
        pass


def _listen(attempt: "LoginAttempt") -> http.server.HTTPServer:
    last: Exception | None = None
    for port in (DEFAULT_PORT, 0):
        try:
            srv = http.server.HTTPServer(("127.0.0.1", port), _Callback)
            srv.attempt = attempt  # type: ignore[attr-defined]
            srv.timeout = 1
            return srv
        except OSError as e:
            last = e
    raise RuntimeError(f"開不了本機額度授權回呼：{last}")


def _exchange(code: str, verifier: str, redirect_uri: str) -> dict:
    tok = _call(TOKEN_URL, method="POST", form={
        "grant_type": "authorization_code", "client_id": CLIENT_ID, "code": code,
        "redirect_uri": redirect_uri, "code_verifier": verifier,
    }, timeout=45)
    if not tok.get("access_token") or not tok.get("id_token") or not tok.get("refresh_token"):
        raise RuntimeError("授權回應缺少 access_token、id_token 或 refresh_token")
    claims = openai_oauth._verify_id_token(str(tok["id_token"]), CLIENT_ID, "")
    info = _claims_info(claims)
    if not info["account_id"]:
        raise RuntimeError("ID token 沒有 ChatGPT 帳號 ID")
    return {"tok": tok, "claims": claims, "info": info}


def _account_record(tok: dict, info: dict) -> dict:
    now = time.time()
    return {
        "email": info.get("email") or "",
        "subject": info.get("sub") or "",
        "account_id": info.get("account_id") or "",
        "plan_type": info.get("plan_type") or "",
        "access_token": _enc(str(tok.get("access_token") or "")),
        "refresh_token": _enc(str(tok.get("refresh_token") or "")),
        "id_token": _enc(str(tok.get("id_token") or "")),
        "expires_at": int(now + int(tok.get("expires_in") or 3600)),
        "saved_at": int(now),
        "dead": False,
    }


class LoginAttempt:
    """一次獨立額度授權：開本機回呼、產生授權網址，收到回呼後換 token、驗證、存檔。"""

    def __init__(self) -> None:
        self.state = secrets.token_urlsafe(32)
        self.verifier, challenge = openai_oauth._pkce()
        self.commit = threading.RLock()
        self.done = threading.Event()
        self.result: dict | None = None
        self.error = ""
        self.created = time.time()
        self._server = _listen(self)
        port = self._server.server_address[1]
        self.redirect_uri = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
        q = {
            "response_type": "code",
            "client_id": CLIENT_ID,
            "redirect_uri": self.redirect_uri,
            "scope": SCOPES,
            "state": self.state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "id_token_add_organizations": "true",
            "codex_cli_simplified_flow": "true",
            "originator": ORIGINATOR,
        }
        self.url = AUTHORIZE_URL + "?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self) -> None:
        deadline = self.created + LOGIN_TIMEOUT_S
        try:
            while not self.done.is_set() and time.time() < deadline:
                self._server.handle_request()
            if not self.done.is_set():
                self.error = "額度授權逾時（15 分鐘），請重新開始"
                self.done.set()
        finally:
            with contextlib.suppress(Exception):
                self._server.server_close()

    def cancel(self) -> None:
        with self.commit:
            if not self.done.is_set():
                self.error = "已取消"
                self.done.set()

    def _on_callback(self, p: dict) -> tuple[bool, str]:
        if self.done.is_set():
            return False, "這次授權已經結束"
        if p.get("state") != self.state:
            return False, "state 不符，這不是 WOOF 剛發出的授權（已忽略）"
        try:
            if p.get("error"):
                if p["error"] == "access_denied":
                    raise RuntimeError("你在 ChatGPT 取消了授權")
                raise RuntimeError(f"ChatGPT 回報錯誤：{p['error']} {p.get('error_description', '')}".strip())
            code = p.get("code") or ""
            if not code:
                raise RuntimeError("回呼沒有授權碼")
            got = _exchange(code, self.verifier, self.redirect_uri)
            rec = _account_record(got["tok"], got["info"])
            with _lock(), self.commit:
                if self.done.is_set():
                    return False, "這次授權已結束"
                store = _login_slot(rec)
                store["account"] = rec
                store["last"] = {}
                store["last_error"] = ""
                store["last_error_at"] = 0
                _save_store(store)
                self.result = {"email": rec["email"], "plan_type": rec["plan_type"]}
                self.done.set()
            return True, f"WOOF 已連接 {rec['email'] or 'ChatGPT'} 的額度查詢授權"
        except Exception as e:
            self.error = str(e)
            self.done.set()
            return False, str(e)


_ATTEMPT: LoginAttempt | None = None
_ATTEMPT_LOCK = threading.Lock()


def current_attempt() -> LoginAttempt | None:
    return _ATTEMPT


def start_login() -> LoginAttempt:
    global _ATTEMPT
    with _ATTEMPT_LOCK:
        if _ATTEMPT and not _ATTEMPT.done.is_set():
            return _ATTEMPT
        _ATTEMPT = LoginAttempt()
        return _ATTEMPT


def cancel_login() -> None:
    a = _ATTEMPT
    if a:
        a.cancel()


# ── Token 刷新與查詢 ─────────────────────────────────────────────────────────

def _refresh_locked(store: dict, force: bool = False) -> str:
    rec = store.get("account") or {}
    if not rec:
        raise ReloginRequired("尚未連接 ChatGPT 額度授權")
    if rec.get("dead"):
        raise ReloginRequired("ChatGPT 額度授權已失效，請重新連接")
    now = time.time()
    if not force and int(rec.get("expires_at") or 0) - now > REFRESH_MARGIN_S:
        return _dec(str(rec.get("access_token") or ""))
    refresh = _dec(str(rec.get("refresh_token") or ""))
    if not refresh:
        rec["dead"] = True
        _save_store(store)
        raise ReloginRequired("沒有 refresh token，請重新連接 ChatGPT 額度授權")
    try:
        tok = _call(TOKEN_URL, method="POST", js={
            "grant_type": "refresh_token", "client_id": CLIENT_ID, "refresh_token": refresh,
        }, timeout=45)
    except _HTTPError as e:
        if e.status in (400, 401) and (e.code in DEAD_CODES or "invalid_grant" in e.description.lower()):
            rec["dead"] = True
            _save_store(store)
            raise ReloginRequired("ChatGPT 額度授權已失效，請重新連接") from None
        raise
    if not tok.get("access_token"):
        raise RuntimeError("刷新回應沒有 access_token")
    rec["access_token"] = _enc(str(tok["access_token"]))
    if tok.get("refresh_token"):
        rec["refresh_token"] = _enc(str(tok["refresh_token"]))
    if tok.get("id_token"):
        rec["id_token"] = _enc(str(tok["id_token"]))
    rec["expires_at"] = int(time.time() + int(tok.get("expires_in") or 3600))
    rec["saved_at"] = int(time.time())
    store["account"] = rec
    _save_store(store)   # 寫回失敗就丟例外：舊 refresh token 可能已被換掉，不能假裝成功
    return str(tok["access_token"])


def credentials_for_image() -> tuple[str, str]:
    """回傳 GPT 生圖用的 access token 與 ChatGPT 帳號 ID。"""
    with _lock():
        store = _load_store()
        account_id = str(store["account"].get("account_id") or "")
        if not account_id:
            raise ReloginRequired("尚未連接 ChatGPT 帳號，請重新連接 Codex 額度授權")
        access = _refresh_locked(store)
        if not access:
            raise ReloginRequired("ChatGPT 授權不可用，請重新連接")
        return access, account_id


def _usage_request(access: str, account_id: str) -> dict:
    headers = {"Authorization": f"Bearer {access}", "User-Agent": "codex-cli"}
    if account_id:
        headers["ChatGPT-Account-Id"] = account_id
    return _call(USAGE_URL, headers=headers, timeout=20)


def _owner(rec: dict) -> str:
    parts = [rec.get("subject"), rec.get("account_id"), rec.get("email")]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:32] if any(parts) else ""


def _result(store: dict, *, live: bool, error: str = "") -> dict:
    rec = store.get("account") or {}
    last = store.get("last") or {}
    rows = last.get("windows") if isinstance(last.get("windows"), list) else []
    return {
        "source": "codex_oauth",
        "windows": rows,
        "at": int(last.get("at") or 0),
        "plan_type": str(data_plan(last) or rec.get("plan_type") or ""),
        "email": str(rec.get("email") or ""),
        "owner": _owner(rec),
        "stale": bool(rows) and not live,
        "error": error,
    }


def data_plan(last: dict) -> str:
    return str(last.get("plan_type") or "") if isinstance(last, dict) else ""


def status() -> dict:
    store = _load_store()
    rec = store.get("account") or {}
    att = _ATTEMPT
    return {
        "logged_in": bool(rec.get("refresh_token")) and not rec.get("dead"),
        "email": str(rec.get("email") or ""),
        "owner": _owner(rec),
        "in_use": _active_mail() in ("", _mail(rec)),   # 是不是目前聊天用的那個帳號
        "plan_type": str(rec.get("plan_type") or ""),
        "login_pending": bool(att and not att.done.is_set()),
        "login_url": att.url if att and not att.done.is_set() else "",
        "login_error": att.error if att and att.done.is_set() and att.error != "已取消" else "",
        "last_success": int((store.get("last") or {}).get("at") or 0),
        "last_error": str(store.get("last_error") or ""),
    }


def exhausted_windows(email: str, force: bool = False) -> list[dict]:
    """只取對應信箱、確定用完而且還沒重置的時窗。"""
    email = email.strip().casefold()
    if not email or _mail(_load_store(email)["account"]) != email:
        return []
    info = fetch_usage(force, email)
    if info.get("stale") or info.get("error") or _mail(info) != email:
        return []
    now = time.time()
    return [w for w in info["windows"] if w["remaining"] <= 0 and (w.get("reset") or 0) > now]


def limit_reset(email: str, force: bool = False) -> int:
    return max((w["reset"] for w in exhausted_windows(email, force)), default=0)


def fetch_usage(force: bool = False, email: str = "") -> dict:
    with _lock():
        store = _load_store(email)
        rec = store.get("account") or {}
        if not rec or not rec.get("refresh_token") or rec.get("dead"):
            return {"source": "codex_oauth", "windows": [], "at": 0, "stale": False,
                    "error": "尚未連接 ChatGPT 額度授權"}
        last = store.get("last") or {}
        if not force and last.get("windows") and time.time() - int(last.get("at") or 0) < 60:
            error = store.get("last_error") or ""
            return _result(store, live=not error, error=error)
        try:
            access = _refresh_locked(store)
            account_id = str(rec.get("account_id") or "")
            try:
                data = _usage_request(access, account_id)
            except _HTTPError as e:
                if e.status != 401:
                    raise
                access = _refresh_locked(store, force=True)
                data = _usage_request(access, account_id)
            rows = wham_windows(data)
            if not rows:
                raise RuntimeError("ChatGPT 用量回應沒有 5 小時或每週時窗")
            now = int(time.time())
            plan = str(data.get("plan_type") or rec.get("plan_type") or "")
            store["last"] = {"windows": rows, "at": now, "plan_type": plan}
            store["last_error"] = ""
            store["last_error_at"] = 0
            if plan:
                rec["plan_type"] = plan
                store["account"] = rec
            _save_store(store)
            return _result(store, live=True)
        except Exception as e:
            msg = str(e)
            store["last_error"] = msg
            store["last_error_at"] = int(time.time())
            _save_store(store)
            return _result(store, live=False, error=msg)


def logout() -> dict:
    cancel_login()
    with _lock():
        store = _load_store()
        store["account"] = {}
        store["last"] = {}
        store["last_error"] = ""
        store["last_error_at"] = 0
        _save_store(store)
    return status()


async def poll_loop(interval: float = POLL_INTERVAL_S) -> None:
    """背景定期刷新額度（不送模型請求）。未連接授權時什麼都不做。"""
    await asyncio.sleep(5)
    while True:
        try:
            if status().get("logged_in"):
                await asyncio.to_thread(fetch_usage, True)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(interval)
