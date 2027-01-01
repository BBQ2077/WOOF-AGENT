"""ChatGPT 方案額度（Sign in with ChatGPT，開源／本機工具的動態註冊）。

照 OpenAI 官方文件 https://developers.openai.com/siwc/token-sharing-open-source ：

1. 每台電腦一個固定的 ``ext_agent_host_id``（``urn:uuid:…``），第一次登入前產生並保存。
2. 第一次登入用 ``client_id=dynamic_agent_client`` + ``agent_name_hint=WOOF``，回呼帶回這個帳號專屬的
   ``client_id``（``oaiapp_…``），之後重新登入、刷新都用它。不需要 client secret。
3. 回呼只用 ``http://127.0.0.1:<port>/auth/callback``（只有埠可以變）。
4. 換 token、刷新都打 ``https://auth.openai.com/api/accounts/oauth/token``，帶 ``resource``。
5. ID token 驗簽（JWKS）、iss、aud（＝核發的 client_id）、exp、nonce；授權範圍要有
   ``chatgpt.tokens.use.direct`` 才能用方案額度。
6. 推論打 ``https://api.openai.com/v1/responses``，``store=false``、``stream=true``。

憑證存 ``data/openai_oauth.json``；access／refresh／id token 用 DPAPI 加密，原子寫入，刷新時跨行程上鎖
（refresh token 每次輪替，兩個行程同時刷會互踢）。
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import http.server
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Optional

from woof import dpapi
from woof.config import DATA

ISSUER = "https://auth.openai.com"
AUTHORIZE_URL = ISSUER + "/api/accounts/authorize"
TOKEN_URL = ISSUER + "/api/accounts/oauth/token"
OIDC_CONFIG_URL = ISSUER + "/.well-known/openid-configuration"
RESOURCE = "https://api.openai.com/v1"
API_BASE = RESOURCE
DYNAMIC_CLIENT = "dynamic_agent_client"
AGENT_NAME = "WOOF"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
PLAN_SCOPE = "chatgpt.tokens.use.direct"
CALLBACK_PATH = "/auth/callback"
DEFAULT_PORT = 1455
USAGE_URL = "https://chatgpt.com/settings/usage"
DEAD_CODES = frozenset({"invalid_grant", "invalid_refresh_token", "token_expired",
                        "refresh_token_invalidated", "refresh_token_reused"})
REFRESH_MARGIN_S = 120
LOCK_TIMEOUT_S = 90.0
LOGIN_TIMEOUT_S = 900
LIMIT_RETRY_S = 1800   # 額度用完、又查不到重置時間（沒連額度授權）的帳號：隔這麼久才再試（被拒的請求不花額度）

STORE_FILE = DATA / "openai_oauth.json"
LOCK_FILE = DATA / "openai_oauth.lock"
_SECRET_FIELDS = ("access_token", "refresh_token", "id_token")


class OpenAIOAuthError(ValueError):
    """token／授權端點拒絕請求。``code`` 是回應裡的 error 欄位。"""

    def __init__(self, status: int, code: str, description: str = "", *, what: str = "", request_id: str = "") -> None:
        self.status = status
        self.code = code
        self.request_id = request_id
        detail = f"（{description}）" if description else ""
        rid = f" request-id {request_id}" if request_id else ""
        super().__init__(f"ChatGPT 登入 {what or '請求'}失敗：HTTP {status} {code or 'error'}{detail}{rid}")

    @property
    def relogin_required(self) -> bool:
        return self.code in DEAD_CODES


class ReloginRequired(RuntimeError):
    """授權已失效，要重新用 ChatGPT 登入。"""


class PlanNotGranted(RuntimeError):
    """登入成功，但沒有授權使用 ChatGPT 方案額度（使用者拒絕或帳號不適用）。"""


# ── 檔案 ────────────────────────────────────────────────────────────────────

def _atomic_write(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    data = json.dumps(payload, ensure_ascii=False, indent=1).encode("utf-8")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
    except Exception:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise
    os.replace(tmp, path)


def _load_store() -> dict:
    try:
        data = json.loads(STORE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    data.setdefault("accounts", {})
    return data


def _save_store(store: dict) -> None:
    _atomic_write(STORE_FILE, store)


def _enc(v: str) -> str:
    return dpapi.encrypt(v) if v else ""


def _dec(v: str) -> str:
    return dpapi.decrypt(v) if v else ""


def _lock(timeout: float = LOCK_TIMEOUT_S):
    from .oauth_lock import exclusive
    return exclusive(LOCK_FILE, timeout)


def host_id() -> str:
    """這台電腦的 ext_agent_host_id：第一次用時產生，之後一直沿用。"""
    store = _load_store()
    hid = store.get("host_id")
    if not hid:
        hid = f"urn:uuid:{uuid.uuid4()}"
        store["host_id"] = hid
        _save_store(store)
    return hid


def accounts() -> dict:
    return _load_store()["accounts"]


def active_client_id() -> str:
    store = _load_store()
    cid = store.get("active") or ""
    if cid in store["accounts"]:
        return cid
    return next(iter(store["accounts"]), "")


def set_active(client_id: str) -> None:
    with _lock():
        store = _load_store()
        if client_id in store["accounts"]:
            store["active"] = client_id
            store["accounts"][client_id].pop("limited_until", None)
            _save_store(store)


def _usable(rec: Any) -> bool:
    """這個帳號登入還有效，而且有授權使用方案額度。"""
    return (isinstance(rec, dict) and bool(rec.get("refresh_token")) and not rec.get("dead")
            and PLAN_SCOPE in (rec.get("scopes") or []))


def account_label(client_id: str) -> str:
    rec = accounts().get(client_id) or {}
    return f"{rec.get('email') or rec.get('name') or '未命名帳號'} · {client_id[-8:]}"


def _quota_windows(client_id: str, force: bool = False) -> list[dict]:
    """同一信箱有好幾個工作區時分不出是誰的，不查。"""
    from . import codex_quota
    emails = {k: str(r.get("email") or "").strip().casefold() for k, r in accounts().items()}
    email = emails.get(client_id) or ""
    if not email or list(emails.values()).count(email) != 1:
        return []
    try:
        return codex_quota.exhausted_windows(email, force)
    except Exception:   # 額度查詢出錯不能擋到換帳號
        return []


def note_limited(client_id: str) -> list[dict]:
    """同一次查詢用來顯示各時窗，並記到最後一個時窗重置。"""
    windows = _quota_windows(client_id, True)
    reset = max((w["reset"] for w in windows), default=0)
    with _lock():
        store = _load_store()
        if client_id in store["accounts"]:
            store["accounts"][client_id]["limited_until"] = reset or int(time.time()) + LIMIT_RETRY_S
            _save_store(store)
    return windows


def next_account(used: str, tried: Any = ()) -> str:
    """used 不能用了，換到另一個能用的帳號並設成目前使用；回傳它的 client_id，沒得換回 ""。
    別的對話已經先換好就跟著用同一個，不交叉使用；要先確定拿得到 token 才換過去。"""
    act, accs, now = active_client_id(), accounts(), time.time()
    for cid in [act] + [k for k in accs if k != act]:
        rec = accs.get(cid)
        if cid == used or cid in tried or not _usable(rec) or (rec.get("limited_until") or 0) > now:
            continue
        if _quota_windows(cid):   # 額度授權查到它也用完了
            continue
        try:
            ensure_token(cid)
        except Exception:
            continue
        if cid != act:
            set_active(cid)
        return cid
    return ""


def _record(client_id: str = "") -> dict:
    store = _load_store()
    cid = client_id or store.get("active") or next(iter(store["accounts"]), "")
    rec = store["accounts"].get(cid)
    if not rec:
        raise ReloginRequired("還沒用 ChatGPT 登入（設定 → 模型商 → ChatGPT 方案 → 用 ChatGPT 登入）")
    return rec


# ── HTTP ────────────────────────────────────────────────────────────────────

def _post_form(url: str, fields: dict, *, what: str) -> dict:
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(url, data=data, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as exc:
        code = desc = ""
        rid = exc.headers.get("x-request-id", "") if exc.headers else ""
        with contextlib.suppress(Exception):
            payload = json.loads(exc.read().decode() or "{}")
            err = payload.get("error")
            if isinstance(err, dict):
                code, desc = str(err.get("code") or err.get("type") or ""), str(err.get("message") or "")
            else:
                code, desc = str(err or ""), str(payload.get("error_description") or "")
        exc.close()
        raise OpenAIOAuthError(int(exc.code), code, desc, what=what, request_id=rid) from None


def _get_json(url: str, token: str = "", timeout: float = 20) -> dict:
    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = ""
        with contextlib.suppress(Exception):
            body = exc.read().decode("utf-8", "replace")[:500]
        raise RuntimeError(f"HTTP {exc.code}：{body}") from None


_OIDC: dict = {}


def _oidc_config() -> dict:
    if not _OIDC:
        _OIDC.update(_get_json(OIDC_CONFIG_URL))
    return _OIDC


# ── ID token ───────────────────────────────────────────────────────────────

def _verify_id_token(id_token: str, client_id: str, nonce: str) -> dict:
    """驗簽（OpenAI 公開的 JWKS）＋ iss／aud／exp／nonce。"""
    import jwt  # PyJWT（含 cryptography）

    jwks_uri = _oidc_config().get("jwks_uri") or ISSUER + "/.well-known/jwks.json"
    key = jwt.PyJWKClient(jwks_uri, cache_keys=True).get_signing_key_from_jwt(id_token).key
    claims = jwt.decode(id_token, key, algorithms=["RS256", "ES256"], audience=client_id,
                        issuer=ISSUER, leeway=60)
    if nonce and claims.get("nonce") != nonce:
        raise ValueError("ID token 的 nonce 不符，已中止")
    if not claims.get("sub"):
        raise ValueError("ID token 沒有 sub")
    return claims


# ── 登入 ────────────────────────────────────────────────────────────────────

def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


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
        body = _DONE_HTML.format(title="登入完成" if ok else "登入沒有完成", msg=msg).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):  # 不把網址（含 code）印到日誌
        pass


class LoginAttempt:
    """一次登入：開本機回呼、產生授權網址，收到回呼後換 token、驗證、存檔。"""

    def __init__(self, client_id: str = "") -> None:
        self.reuse = client_id
        self.state = secrets.token_urlsafe(32)
        self.nonce = secrets.token_urlsafe(32)
        self.verifier, challenge = _pkce()
        self.commit = threading.RLock()
        self.done = threading.Event()
        self.result: dict | None = None
        self.error: str = ""
        self.created = time.time()
        self._server = self._listen()
        port = self._server.server_address[1]
        self.redirect_uri = f"http://127.0.0.1:{port}{CALLBACK_PATH}"
        q: dict = {
            "client_id": client_id or DYNAMIC_CLIENT,
            "response_type": "code",
            "redirect_uri": self.redirect_uri,
            "scope": SCOPES,
            "resource": RESOURCE,
            "state": self.state,
            "nonce": self.nonce,
            "code_challenge_method": "S256",
            "code_challenge": challenge,
        }
        q["ext_agent_host_id"] = host_id()
        if client_id:
            # 不放 id_token_hint：網址會經過瀏覽器和開啟程式的參數（官方 devkit 也拿掉了），改用 login_hint
            rec = accounts().get(client_id) or {}
            if rec.get("email"):
                q["login_hint"] = rec["email"]
        else:
            q["agent_name_hint"] = AGENT_NAME
        self.url = AUTHORIZE_URL + "?" + urllib.parse.urlencode(q, quote_via=urllib.parse.quote)
        threading.Thread(target=self._serve, daemon=True).start()

    def _listen(self) -> http.server.HTTPServer:
        last: Exception | None = None
        for port in (DEFAULT_PORT, 0):
            try:
                srv = http.server.HTTPServer(("127.0.0.1", port), _Callback)
                srv.attempt = self  # type: ignore[attr-defined]
                srv.timeout = 1
                return srv
            except OSError as e:
                last = e
        raise RuntimeError(f"開不了本機登入回呼：{last}")

    def _serve(self) -> None:
        deadline = self.created + LOGIN_TIMEOUT_S
        try:
            while not self.done.is_set() and time.time() < deadline:
                self._server.handle_request()
            if not self.done.is_set():
                self.error = "登入逾時（15 分鐘），請重新開始"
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
            return False, "這次登入已經結束"
        if p.get("state") != self.state:
            return False, "state 不符，這不是 WOOF 剛發出的登入（已忽略）"
        try:
            if "3p_login_workspace_scope_denied" in (p.get("error"), p.get("error_code")):
                raise RuntimeError("此註冊限原工作區。請選原帳號與工作區，或在 WOOF 選「新增帳號或工作區」（3p_login_workspace_scope_denied）")
            if p.get("error"):
                if p["error"] == "access_denied":
                    raise PlanNotGranted("你在 ChatGPT 取消了授權")
                raise RuntimeError(f"ChatGPT 回報錯誤：{p['error']} {p.get('error_description', '')}".strip())
            code = p.get("code") or ""
            if not code:
                raise RuntimeError("回呼沒有授權碼")
            cid = self.reuse
            got = p.get("client_id") or ""
            if cid:
                if got and got != cid:
                    raise RuntimeError("回呼的 client_id 跟這個帳號登記的不同，已拒絕")
            else:
                if not got or got == DYNAMIC_CLIENT:
                    raise RuntimeError("註冊沒有完成（回呼沒有核發 client_id）")
                cid = got
                _remember_registration(cid)   # 一次性授權碼可能換失敗：先記住核發的 client_id，重新登入沿用，不再註冊一個新的
            self.result = _finish(cid, code, self.verifier, self.redirect_uri, self.nonce, self)
            self.done.set()
            return True, f"WOOF 已連上 {self.result.get('email') or 'ChatGPT'} 的方案額度"
        except Exception as e:
            self.error = str(e)
            self.done.set()
            return False, str(e)

    def wait(self, timeout: float | None = None) -> dict:
        self.done.wait(timeout)
        if not self.done.is_set():
            raise TimeoutError("還在等瀏覽器完成登入")
        if self.error:
            raise RuntimeError(self.error)
        return self.result or {}


def _remember_registration(client_id: str) -> None:
    with _lock():
        store = _load_store()
        if client_id not in store["accounts"]:
            store["accounts"][client_id] = {"client_id": client_id, "ext_agent_host_id": store.get("host_id") or "",
                                            "scopes": [], "dead": True, "pending": True, "saved_at": int(time.time())}
            store.setdefault("active", client_id)
            _save_store(store)


def _finish(client_id: str, code: str, verifier: str, redirect_uri: str, nonce: str, attempt: LoginAttempt) -> dict:
    tok = _post_form(TOKEN_URL, {
        "grant_type": "authorization_code", "client_id": client_id, "code": code,
        "code_verifier": verifier, "redirect_uri": redirect_uri, "resource": RESOURCE,
    }, what="換 token ")
    if not tok.get("access_token"):
        raise RuntimeError("token 回應沒有 access_token")
    claims = _verify_id_token(tok.get("id_token") or "", client_id, nonce)
    scopes = sorted(str(tok.get("scope") or "").split())
    with _lock(), attempt.commit:
        if attempt.done.is_set():
            raise RuntimeError("已取消")
        store = _load_store()
        old = store["accounts"].get(client_id)
        if old and old.get("subject") and old["subject"] != claims["sub"]:
            raise RuntimeError("登入的 ChatGPT 帳號跟這組登記的帳號不同，已拒絕（要加別的帳號請用「新增帳號」）")
        rec = _token_record(tok, client_id, claims, scopes, store.get("host_id") or host_id())
        store = _load_store()
        # 目前的帳號還能用：新登入的先當備用，正在跑的對話才不會整段重算快取
        if not _usable(store["accounts"].get(store.get("active") or "")):
            store["active"] = client_id
        store["accounts"][client_id] = rec
        _save_store(store)
        attempt.result = public(rec)
        if PLAN_SCOPE not in scopes:
            attempt.error = "請在登入時允許使用 ChatGPT 方案"
        attempt.done.set()
    if PLAN_SCOPE not in scopes:
        raise PlanNotGranted("登入成功，但沒有授權 WOOF 使用 ChatGPT 方案額度（授權頁要勾「Use your ChatGPT plan」）")
    return public(rec)


def _token_record(tok: dict, client_id: str, claims: dict, scopes: list[str], hid: str) -> dict:
    now = time.time()
    return {
        "email": claims.get("email") or "",
        "name": claims.get("name") or "",
        "issuer": ISSUER,
        "subject": claims.get("sub") or "",
        "client_id": client_id,
        "ext_agent_host_id": hid,
        "id_token": _enc(tok.get("id_token") or ""),
        "access_token": _enc(tok.get("access_token") or ""),
        "refresh_token": _enc(tok.get("refresh_token") or ""),
        "token_type": tok.get("token_type") or "Bearer",
        "expires_at": int(now + int(tok.get("expires_in") or 3600)),
        "earliest_refresh_at": _num(tok.get("earliest_refresh_at")),
        "scopes": scopes,
        "saved_at": int(now),
        "dead": False,
    }


def _num(v: Any) -> int:
    try:
        return int(v or 0)
    except (TypeError, ValueError):
        return 0


_ATTEMPT: dict[str, LoginAttempt] = {}
_LOGIN_LOCK = threading.RLock()


def start_login(client_id: str = "") -> LoginAttempt:
    """開始登入（同時只留一個）。client_id 空白＝新增帳號（動態註冊）。"""
    if client_id and client_id not in accounts():
        raise ValueError("找不到這筆 ChatGPT 註冊，請選「新增帳號或工作區」")
    with _LOGIN_LOCK:
        for a in _ATTEMPT.values():
            a.cancel()
        _ATTEMPT.clear()
        a = LoginAttempt(client_id)
        _ATTEMPT["current"] = a
        return a


def current_attempt() -> Optional[LoginAttempt]:
    return _ATTEMPT.get("current")


# ── 刷新與取用 ──────────────────────────────────────────────────────────────

def _refresh_locked(client_id: str) -> dict:
    store = _load_store()
    rec = store["accounts"].get(client_id)
    if not rec:
        raise ReloginRequired("這個 ChatGPT 帳號已經登出")
    if rec.get("dead"):
        raise ReloginRequired("ChatGPT 授權已失效，請重新登入")
    if rec.get("expires_at", 0) - time.time() > REFRESH_MARGIN_S:
        return rec   # 別的行程剛刷新過
    refresh_token = _dec(rec.get("refresh_token", ""))
    if not refresh_token:
        rec["dead"] = True
        _save_store(store)
        raise ReloginRequired("沒有 refresh token，請重新用 ChatGPT 登入")
    try:
        tok = _post_form(TOKEN_URL, {
            "grant_type": "refresh_token", "client_id": client_id,
            "refresh_token": refresh_token, "resource": RESOURCE,
        }, what="刷新 ")
    except OpenAIOAuthError as e:
        if e.relogin_required:
            rec["dead"] = True
            _save_store(store)
            raise ReloginRequired(f"ChatGPT 授權已失效（{e.code}），請重新登入") from e
        raise
    if not tok.get("access_token"):
        raise RuntimeError("刷新回應沒有 access_token")
    now = time.time()
    rec["access_token"] = _enc(tok["access_token"])
    if tok.get("refresh_token"):
        rec["refresh_token"] = _enc(tok["refresh_token"])
    if tok.get("id_token"):
        rec["id_token"] = _enc(tok["id_token"])
    rec["expires_at"] = int(now + int(tok.get("expires_in") or 3600))
    rec["earliest_refresh_at"] = _num(tok.get("earliest_refresh_at"))
    if tok.get("scope"):
        rec["scopes"] = sorted(str(tok["scope"]).split())
    rec["saved_at"] = int(now)
    store["accounts"][client_id] = rec
    _save_store(store)   # 寫回失敗就丟例外：舊的 refresh token 已經被換掉，不能假裝成功
    return rec


def ensure_token(client_id: str = "") -> str:
    """拿可用的 access token；快過期就刷新（跨行程上鎖）。"""
    rec = _record(client_id)
    cid = rec["client_id"]
    if rec.get("dead"):
        raise ReloginRequired("ChatGPT 授權已失效，請重新登入")
    if PLAN_SCOPE not in (rec.get("scopes") or []):
        raise PlanNotGranted("這個 ChatGPT 登入沒有授權使用方案額度，請重新登入並允許「Use your ChatGPT plan」")
    left = rec.get("expires_at", 0) - time.time()
    early = rec.get("earliest_refresh_at") or 0
    if left <= REFRESH_MARGIN_S and (left <= 0 or time.time() >= early):
        with _lock():
            rec = _refresh_locked(cid)
    return _dec(rec["access_token"])


def force_refresh(client_id: str = "") -> None:
    """API 回 401 時用：不管到期時間，先刷新一次（別的行程剛刷過就沿用）。"""
    rec = _record(client_id)
    cid = rec["client_id"]
    with _lock():
        store = _load_store()
        cur = store["accounts"].get(cid) or {}
        if cur.get("saved_at", 0) > rec.get("saved_at", 0):
            return   # 別的行程在這之後換過 token
        cur["expires_at"] = 0
        store["accounts"][cid] = cur
        _save_store(store)
        _refresh_locked(cid)


def mark_dead(client_id: str = "") -> None:
    with _lock():
        store = _load_store()
        cid = client_id or store.get("active") or ""
        if cid in store["accounts"]:
            store["accounts"][cid]["dead"] = True
            _save_store(store)


def logout(client_id: str = "") -> dict:
    """撤銷 refresh token 再清掉本機 token；保留帳號與 client_id 對應和 host id，之後重新登入沿用。"""
    with _LOGIN_LOCK:
        a = current_attempt()
        if a and (not client_id or not a.reuse or a.reuse == client_id):
            a.cancel()
    with _lock():
        store = _load_store()
        cid = client_id or store.get("active") or ""
        rec = store["accounts"].get(cid)
        if not rec:
            return {"ok": True, "revoked": False}
        rt = ""
        with contextlib.suppress(Exception):
            rt = _dec(rec.get("refresh_token", ""))
        rec["access_token"] = rec["refresh_token"] = ""   # email、client_id 留著，重新登入沿用同一個註冊
        rec["dead"] = True
        rec["expires_at"] = 0
        store["accounts"][cid] = rec
        _save_store(store)
    revoked = False
    if rt:
        url = ""
        with contextlib.suppress(Exception):
            url = _oidc_config().get("revocation_endpoint") or ""
        for delay in (0, 2, 5):
            if not url:
                break
            time.sleep(delay)
            try:
                _post_form(url, {"token": rt, "token_type_hint": "refresh_token", "client_id": cid}, what="撤銷 ")
                revoked = True
                break
            except OpenAIOAuthError as e:
                if e.status < 500:
                    revoked = True   # 4xx：token 本來就無效，當成已撤銷
                    break
            except Exception:
                continue
    return {"ok": True, "revoked": revoked}


# ── 查詢 ────────────────────────────────────────────────────────────────────

def public(rec: dict) -> dict:
    left = int(rec.get("expires_at", 0) - time.time())
    return {
        "client_id": rec.get("client_id", ""),
        "email": rec.get("email", ""),
        "name": rec.get("name", ""),
        "plan_granted": PLAN_SCOPE in (rec.get("scopes") or []),
        "logged_in": bool(rec.get("refresh_token")) and not rec.get("dead"),
        "pending": bool(rec.get("pending")),
        "expires_in": max(0, left),
        "limited": (rec.get("limited_until") or 0) > time.time(),
    }


def status() -> dict:
    store = _load_store()
    accs = [public(r) for r in store["accounts"].values()]
    act = active_client_id()
    cur = next((a for a in accs if a["client_id"] == act), None)
    att = current_attempt()
    return {
        "logged_in": bool(cur and cur["logged_in"]),
        "plan_granted": bool(cur and cur["plan_granted"]),
        "active": cur,
        "accounts": accs,
        "usage_url": USAGE_URL,
        "login_pending": bool(att and not att.done.is_set()),
        "login_error": att.error if att and att.done.is_set() and att.error != "已取消" else "",
    }


def list_models(client_id: str = "") -> list[dict]:
    """這個帳號能用的模型（visibility == "list"，照伺服器順序）。"""
    data = _get_json(API_BASE + "/models", ensure_token(client_id))
    out = []
    for m in data.get("models") or data.get("data") or []:
        if not isinstance(m, dict):
            continue
        if m.get("visibility", "list") != "list":
            continue
        slug = m.get("slug") or m.get("id")
        if slug:
            out.append({"id": slug, "label": m.get("display_name") or slug, "raw": m})
    return out


# ── 命令列（測試用） ───────────────────────────────────────────────────────

def _cli(argv: list[str]) -> int:
    cmd = argv[0] if argv else "status"
    if cmd == "login":
        a = start_login(argv[1] if len(argv) > 1 else "")
        print("在瀏覽器打開這個網址，用 ChatGPT 帳號登入並允許 WOOF 使用方案額度：\n", flush=True)
        print(a.url, "\n", flush=True)
        try:
            r = a.wait(LOGIN_TIMEOUT_S)
            print("登入完成：", json.dumps(r, ensure_ascii=False), flush=True)
            return 0
        except Exception as e:
            print("登入失敗：", e, flush=True)
            return 1
    if cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=1))
        return 0
    if cmd == "models":
        for m in list_models():
            print(m["id"], "|", m["label"])
        return 0
    if cmd == "test":
        from openai import OpenAI
        model = argv[1] if len(argv) > 1 else list_models()[0]["id"]
        client = OpenAI(api_key=ensure_token(), base_url=API_BASE, max_retries=0)
        done = False
        with client.responses.create(model=model, input=[{"role": "user", "content": "Say exactly: Hello, world!"}],
                                     store=False, stream=True) as stream:
            for ev in stream:
                if ev.type == "response.output_text.delta":
                    print(ev.delta, end="", flush=True)
                elif ev.type == "response.failed":
                    err = ev.response.error
                    print("\nresponse.failed：", getattr(err, "code", None), getattr(err, "message", None))
                    return 1
                elif ev.type == "response.completed":
                    done = True
                    u = ev.response.usage
                    print(f"\n[completed] model={model} usage={u.model_dump() if u else None}")
        return 0 if done else 1
    if cmd == "logout":
        print(logout())
        return 0
    print("用法：python -m woof.openai_oauth login|status|models|test [model]|logout")
    return 2


if __name__ == "__main__":
    import sys
    raise SystemExit(_cli(sys.argv[1:]))
