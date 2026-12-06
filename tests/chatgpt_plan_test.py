"""ChatGPT 方案額度（woof/openai_oauth.py ＋ openai_compat 的 auth="chatgpt_plan"）：全部打本機假伺服器，不連網。

假伺服器扮演 auth.openai.com（OIDC 設定、JWKS、token、revoke）和 api.openai.com/v1（models、responses），
ID token 用測試產生的 RSA 金鑰簽。用暫存資料夾當 data（WOOF_DATA）。執行：
  .venv/Scripts/python tests/chatgpt_plan_test.py
"""
import asyncio
import json
import os
import sys
import tempfile
import threading
import time
import types
import unittest
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TMP = os.environ.get("WOOF_DATA") or tempfile.mkdtemp(prefix="woof_cgpt_test_")
os.environ["WOOF_DATA"] = TMP
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import jwt  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

from woof import openai_oauth as oo  # noqa: E402

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "test-kid"
ISSUED = "oaiapp_test123"
PLAN_SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"


def _jwk() -> dict:
    d = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
    d.update(kid=KID, alg="RS256", use="sig")
    return d


class Fake:
    """假的 OpenAI：記下收到的請求，照 plan 回應。"""

    def __init__(self) -> None:
        self.seen: list[dict] = []
        self.nonce = ""
        self.sub = "user-1"
        self.email = "me@example.com"
        self.scope = PLAN_SCOPES
        self.code_ok = "good-code"
        self.n = 0
        self.access = ""
        self.refresh = ""
        self.token_error: tuple[int, dict] | None = None
        self.responses: list = []   # 每個元素：("sse", [events]) 或 ("status", code, body)
        self.refresh_delay = 0.0
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def _json(self, code: int, obj: dict) -> None:
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("x-request-id", "req-test")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def _bearer_ok(self) -> bool:
                return self.headers.get("Authorization") == f"Bearer {outer.access}"

            def do_GET(self):  # noqa: N802
                base = f"http://127.0.0.1:{self.server.server_address[1]}"
                outer.seen.append({"method": "GET", "path": self.path, "auth": self.headers.get("Authorization")})
                if self.path == "/.well-known/openid-configuration":
                    return self._json(200, {"issuer": oo.ISSUER, "jwks_uri": base + "/jwks",
                                            "revocation_endpoint": base + "/oauth/revoke"})
                if self.path == "/jwks":
                    return self._json(200, {"keys": [_jwk()]})
                if self.path == "/v1/models":
                    if not self._bearer_ok():
                        return self._json(401, {"error": {"code": "invalid_token", "message": "bad token"}})
                    return self._json(200, {"models": [
                        {"slug": "gpt-5.5", "display_name": "GPT-5.5", "visibility": "list"},
                        {"slug": "internal-x", "display_name": "X", "visibility": "hide"},
                    ]})
                self._json(404, {})

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n)
                if self.path in ("/token", "/oauth/revoke"):
                    form = {k: v[0] for k, v in urllib.parse.parse_qs(raw.decode()).items()}
                    outer.seen.append({"method": "POST", "path": self.path, "form": form})
                    if self.path == "/oauth/revoke":
                        return self._json(200, {})
                    return outer.token(self, form)
                if self.path == "/v1/responses":
                    body = json.loads(raw or b"{}")
                    outer.seen.append({"method": "POST", "path": self.path, "body": body,
                                       "auth": self.headers.get("Authorization")})
                    if not self._bearer_ok():
                        return self._json(401, {"error": {"code": "invalid_token", "message": "expired"}})
                    plan = outer.responses.pop(0) if outer.responses else ("sse", [])
                    if plan[0] == "status":
                        return self._json(plan[1], plan[2])
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    for ev in plan[1]:
                        self.wfile.write(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode())
                        self.wfile.flush()
                    return
                self._json(404, {})

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()

    def _issue(self, client_id: str, with_id: bool) -> dict:
        self.n += 1
        self.access = f"at-{self.n}"
        self.refresh = f"rt-{self.n}"
        tok = {"access_token": self.access, "refresh_token": self.refresh, "token_type": "Bearer",
               "expires_in": 3600, "scope": self.scope}
        if with_id:
            now = int(time.time())
            tok["id_token"] = jwt.encode({"iss": oo.ISSUER, "aud": client_id, "sub": self.sub, "email": self.email,
                                          "nonce": self.nonce, "iat": now, "exp": now + 3600},
                                         KEY, algorithm="RS256", headers={"kid": KID})
        return tok

    def token(self, h, form: dict) -> None:
        if self.token_error:
            return h._json(*self.token_error)
        if form.get("grant_type") == "authorization_code":
            if form.get("code") != self.code_ok or not form.get("code_verifier"):
                return h._json(400, {"error": "invalid_grant"})
            return h._json(200, self._issue(form["client_id"], True))
        if form.get("grant_type") == "refresh_token":
            time.sleep(self.refresh_delay)
            if form.get("refresh_token") != self.refresh:
                return h._json(400, {"error": "refresh_token_reused"})
            return h._json(200, self._issue(form["client_id"], False))
        h._json(400, {"error": "unsupported_grant_type"})

    def posts(self, path: str) -> list[dict]:
        return [s for s in self.seen if s["method"] == "POST" and s["path"] == path]


class Base(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        d = Path(tempfile.mkdtemp(dir=TMP))
        self._orig = {k: getattr(oo, k) for k in ("STORE_FILE", "LOCK_FILE", "TOKEN_URL", "OIDC_CONFIG_URL",
                                                  "API_BASE", "DEFAULT_PORT")}
        oo.STORE_FILE, oo.LOCK_FILE = d / "openai_oauth.json", d / "openai_oauth.lock"
        oo.TOKEN_URL = self.fake.base + "/token"
        oo.OIDC_CONFIG_URL = self.fake.base + "/.well-known/openid-configuration"
        oo.API_BASE = self.fake.base + "/v1"
        oo.DEFAULT_PORT = 0
        oo._OIDC.clear()
        self.addCleanup(self._restore)

    def _restore(self):
        for a in list(oo._ATTEMPT.values()):
            a.cancel()
        oo._ATTEMPT.clear()
        for k, v in self._orig.items():
            setattr(oo, k, v)
        oo._OIDC.clear()

    def browser(self, a: "oo.LoginAttempt", **params) -> str:
        """模擬瀏覽器被 ChatGPT 導回 WOOF 的本機回呼。"""
        q = {"code": self.fake.code_ok, "state": a.state, **params}
        q = {k: v for k, v in q.items() if v is not None}
        with urllib.request.urlopen(a.redirect_uri + "?" + urllib.parse.urlencode(q), timeout=20) as r:
            html = r.read().decode("utf-8")
        a.done.wait(20)
        return html

    def login(self, client_id: str = "", issued: str = ISSUED, **params) -> "oo.LoginAttempt":
        a = oo.start_login(client_id)
        self.fake.nonce = a.nonce
        self.browser(a, client_id=issued, **params)
        return a


class Login(Base):
    def test_authorize_url(self):
        a = oo.start_login()
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(a.url).query))
        self.assertTrue(a.url.startswith(oo.AUTHORIZE_URL + "?"))
        self.assertEqual(q["client_id"], "dynamic_agent_client")
        self.assertEqual(q["agent_name_hint"], "WOOF")
        self.assertEqual(q["scope"], PLAN_SCOPES)
        self.assertEqual(q["resource"], "https://api.openai.com/v1")
        self.assertEqual(q["code_challenge_method"], "S256")
        self.assertRegex(q["redirect_uri"], r"^http://127\.0\.0\.1:\d+/auth/callback$")
        self.assertNotIn("id_token_hint", q)
        self.assertNotIn("ext_agent_host_id", q)
        self.assertTrue(oo.host_id().startswith("urn:uuid:"))
        a.cancel()

    def test_new_registration(self):
        a = self.login()
        self.assertEqual(a.error, "")
        st = oo.status()
        self.assertTrue(st["logged_in"] and st["plan_granted"])
        self.assertEqual(st["active"]["client_id"], ISSUED)
        self.assertEqual(st["active"]["email"], "me@example.com")
        form = self.fake.posts("/token")[0]["form"]
        self.assertEqual(form["client_id"], ISSUED)
        self.assertEqual(form["redirect_uri"], a.redirect_uri)
        self.assertEqual(form["resource"], "https://api.openai.com/v1")
        self.assertEqual(oo.ensure_token(), "at-1")
        raw = oo.STORE_FILE.read_text(encoding="utf-8")
        self.assertNotIn("at-1", raw)   # token 加密存放
        self.assertNotIn("rt-1", raw)

    def test_failed_exchange_keeps_registration_and_reuses_it(self):
        a = self.login(code="bad")
        self.assertIn("invalid_grant", a.error)
        self.assertIn("request-id req-test", a.error)
        st = oo.status()
        self.assertFalse(st["logged_in"])
        self.assertTrue(st["active"]["pending"])
        b = oo.start_login()   # 沒指定帳號：沿用剛才核發的 client_id，不再註冊新的
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(b.url).query))
        self.assertEqual(q["client_id"], ISSUED)
        self.assertNotIn("agent_name_hint", q)
        self.fake.nonce = b.nonce
        self.browser(b, client_id=ISSUED)
        self.assertEqual(b.error, "")
        self.assertTrue(oo.status()["logged_in"])
        self.assertFalse(oo.status()["active"]["pending"])

    def test_state_mismatch_ignored(self):
        a = oo.start_login()
        with urllib.request.urlopen(a.redirect_uri + "?code=x&state=evil&client_id=" + ISSUED, timeout=20) as r:
            self.assertIn("state", r.read().decode("utf-8"))
        self.assertFalse(a.done.is_set())
        self.assertEqual(self.fake.posts("/token"), [])
        a.cancel()

    def test_missing_issued_client_id(self):
        a = self.login(issued=None)
        self.assertIn("client_id", a.error)
        self.assertEqual(self.fake.posts("/token"), [])

    def test_relogin_client_id_mismatch(self):
        self.login()
        a = oo.start_login(ISSUED)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(a.url).query))
        self.assertEqual(q.get("login_hint"), "me@example.com")
        self.fake.nonce = a.nonce
        self.browser(a, client_id="oaiapp_other")
        self.assertIn("client_id", a.error)

    def test_other_account_on_same_client_rejected(self):
        self.login()
        self.fake.sub = "someone-else"
        a = self.login(ISSUED)
        self.assertIn("帳號跟這組登記的帳號不同", a.error)

    def test_bad_nonce_rejected(self):
        a = oo.start_login()
        self.fake.nonce = "wrong"
        self.browser(a, client_id=ISSUED)
        self.assertIn("nonce", a.error)
        self.assertFalse(oo.status()["logged_in"])

    def test_plan_scope_missing(self):
        self.fake.scope = "openid profile email offline_access resource.invoke"
        a = self.login()
        self.assertIn("方案額度", a.error)
        st = oo.status()
        self.assertTrue(st["logged_in"])
        self.assertFalse(st["plan_granted"])
        with self.assertRaises(oo.PlanNotGranted):
            oo.ensure_token()

    def test_access_denied(self):
        a = oo.start_login()
        self.browser(a, code=None, error="access_denied")
        self.assertIn("取消", a.error)


class Refresh(Base):
    def _expire(self):
        s = oo._load_store()
        s["accounts"][ISSUED]["expires_at"] = int(time.time()) + 10
        oo._save_store(s)

    def test_refresh_rotates(self):
        self.login()
        self._expire()
        self.assertEqual(oo.ensure_token(), "at-2")
        form = self.fake.posts("/token")[-1]["form"]
        self.assertEqual(form, {"grant_type": "refresh_token", "client_id": ISSUED, "refresh_token": "rt-1",
                                "resource": "https://api.openai.com/v1"})
        self.assertEqual(oo.ensure_token(), "at-2")   # 沒到期就不再刷新
        self.assertEqual(len(self.fake.posts("/token")), 2)

    def test_earliest_refresh_at_respected(self):
        self.login()
        s = oo._load_store()
        s["accounts"][ISSUED].update(expires_at=int(time.time()) + 60, earliest_refresh_at=int(time.time()) + 50)
        oo._save_store(s)
        self.assertEqual(oo.ensure_token(), "at-1")
        self.assertEqual(len(self.fake.posts("/token")), 1)

    def test_concurrent_refresh_serialized(self):
        self.login()
        self._expire()
        self.fake.refresh_delay = 0.3
        out, errs = [], []

        def run():
            try:
                out.append(oo.ensure_token())
            except Exception as e:  # noqa: BLE001
                errs.append(e)

        ts = [threading.Thread(target=run) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        self.assertEqual(errs, [])
        self.assertEqual(set(out), {"at-2"})
        self.assertEqual(len([p for p in self.fake.posts("/token") if p["form"]["grant_type"] == "refresh_token"]), 1)

    def test_dead_refresh_marks_relogin(self):
        self.login()
        self._expire()
        self.fake.token_error = (400, {"error": "invalid_grant"})
        with self.assertRaises(oo.ReloginRequired):
            oo.ensure_token()
        self.assertFalse(oo.status()["logged_in"])
        with self.assertRaises(oo.ReloginRequired):
            oo.ensure_token()

    def test_force_refresh(self):
        self.login()
        oo.force_refresh()
        self.assertEqual(oo.ensure_token(), "at-2")

    def test_logout_revokes(self):
        self.login()
        r = oo.logout()
        self.assertTrue(r["revoked"])
        form = self.fake.posts("/oauth/revoke")[0]["form"]
        self.assertEqual(form, {"token": "rt-1", "token_type_hint": "refresh_token", "client_id": ISSUED})
        st = oo.status()
        self.assertFalse(st["logged_in"])
        self.assertEqual(st["active"]["client_id"], ISSUED)   # 帳號對應留著，重新登入沿用

    def test_list_models_visible_only(self):
        self.login()
        self.assertEqual([m["id"] for m in oo.list_models()], ["gpt-5.5"])


def _plugin():
    import importlib.util
    spec = importlib.util.spec_from_file_location("oa_plugin_cgpt", ROOT / "plugins" / "openai_compat" / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _done(text="好"):
    return [
        {"type": "response.created", "response": {"id": "r1", "status": "in_progress"}},
        {"type": "response.output_text.delta", "item_id": "m1", "output_index": 0, "content_index": 0, "delta": text},
        {"type": "response.completed", "response": {"id": "r1", "status": "completed",
                                                    "usage": {"input_tokens": 5, "output_tokens": 1}}},
    ]


class Provider(Base):
    TOOLS = [{"name": "read_file", "description": "讀檔", "schema": {"type": "object", "properties": {"path": {"type": "string"}}}}]

    def setUp(self):
        super().setUp()
        self.login()
        self.mod = _plugin()
        self.prov = self.mod.OpenAICompat(types.SimpleNamespace(settings={}, keys=lambda *a: None))

    def model(self, **kw):
        return {"id": f"cgpt-test-{self._testMethodName}", "provider": "openai_compat", "model": "gpt-5.5",
                "label": "GPT-5.5", "base_url": self.fake.base + "/v1", "auth": "chatgpt_plan",
                "effort_style": "openai", "vision": False, **kw}

    def run_stream(self, messages, tools=None, effort=None, **kw):
        async def go():
            return [ev async for ev in self.prov.stream(self.model(**kw), "你是 WOOF", messages, tools or [], effort)]
        return asyncio.run(go())

    def bodies(self):
        return [p["body"] for p in self.fake.posts("/v1/responses")]

    def test_request_shape_and_namespace_roundtrip(self):
        self.fake.responses = [("sse", [
            {"type": "response.output_item.added", "output_index": 0,
             "item": {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "read_file",
                      "namespace": "woof", "arguments": ""}},
            {"type": "response.function_call_arguments.delta", "item_id": "fc_1", "output_index": 0,
             "delta": "{\"path\": \"a.txt\"}"},
            {"type": "response.output_item.done", "output_index": 0,
             "item": {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "read_file",
                      "namespace": "woof", "arguments": "{\"path\": \"a.txt\"}"}},
            {"type": "response.completed", "response": {"id": "r1", "status": "completed"}},
        ])]
        evs = self.run_stream([{"role": "user", "content": [{"type": "text", "text": "讀 a.txt"}]}], self.TOOLS)
        body = self.bodies()[0]
        self.assertIs(body["store"], False)
        self.assertIs(body["stream"], True)
        self.assertEqual(body["instructions"], "你是 WOOF")
        for k in ("max_output_tokens", "temperature", "top_p", "previous_response_id", "metadata", "user"):
            self.assertNotIn(k, body)
        self.assertFalse(any(i.get("role") == "system" for i in body["input"]))
        self.assertEqual(body["tools"][0]["type"], "namespace")
        self.assertEqual(body["tools"][0]["name"], "woof")
        self.assertEqual(body["tools"][0]["tools"][0]["name"], "read_file")
        self.assertEqual(self.fake.posts("/v1/responses")[0]["auth"], "Bearer at-1")
        msg = [e for e in evs if e["type"] == "message"][-1]
        call = [b for b in msg["content"] if b["type"] == "tool_call"][0]
        self.assertEqual((call["name"], call["args"], call["namespace"]), ("read_file", {"path": "a.txt"}, "woof"))

        # 下一輪把工具呼叫和結果送回去：function_call 要帶 namespace
        self.fake.responses = [("sse", _done())]
        history = [{"role": "user", "content": [{"type": "text", "text": "讀 a.txt"}]},
                   {"role": "assistant", "content": msg["content"]},
                   {"role": "tool", "content": [{"type": "tool_result", "id": "call_1", "output": "內容"}]}]
        self.run_stream(history, self.TOOLS)
        sent = self.bodies()[1]["input"]
        fc = [i for i in sent if i.get("type") == "function_call"][0]
        self.assertEqual(fc["namespace"], "woof")
        self.assertTrue(any(i.get("type") == "function_call_output" and i.get("call_id") == "call_1" for i in sent))

    def test_401_refreshes_once(self):
        self.fake.access = "rotated-elsewhere"   # 伺服器端 token 已失效
        # 刷新會發新的 at-2；之後的請求就過
        self.fake.responses = [("sse", _done("OK"))]
        evs = self.run_stream([{"role": "user", "content": [{"type": "text", "text": "hi"}]}])
        self.assertEqual("".join(e["text"] for e in evs if e["type"] == "text_delta"), "OK")
        auths = [p["auth"] for p in self.fake.posts("/v1/responses")]
        self.assertEqual(auths, ["Bearer at-1", "Bearer at-2"])

    def test_usage_limit_in_stream_not_retryable(self):
        from woof.agent.loop import is_transient_error
        self.fake.responses = [("sse", [
            {"type": "response.created", "response": {"id": "r1", "status": "in_progress"}},
            {"type": "response.failed", "response": {"id": "r1", "status": "failed", "error": {
                "code": "subscription_sharing_usage_limit_exceeded", "message": "limit"}}},
        ])]
        with self.assertRaises(self.mod.ChatGPTPlanError) as cm:
            self.run_stream([{"role": "user", "content": [{"type": "text", "text": "hi"}]}])
        self.assertIn("chatgpt.com/settings/usage", str(cm.exception))
        self.assertFalse(is_transient_error(cm.exception))

    def test_usage_unavailable_retryable(self):
        from woof.agent.loop import is_transient_error
        self.fake.responses = [("status", 503, {"error": {"code": "subscription_sharing_usage_unavailable",
                                                          "message": "unavailable"}})]
        with self.assertRaises(self.mod.ChatGPTPlanError) as cm:
            self.run_stream([{"role": "user", "content": [{"type": "text", "text": "hi"}]}])
        self.assertTrue(is_transient_error(cm.exception))
        self.assertEqual(len(self.bodies()), 1)   # SDK 自己不重試，交給上層

    def test_not_eligible_legacy_code(self):
        from woof.agent.loop import is_transient_error
        self.fake.responses = [("status", 403, {"error": {"code": "subscription_sharing_v2_user_not_eligible",
                                                          "message": "no"}})]
        with self.assertRaises(self.mod.ChatGPTPlanError) as cm:
            self.run_stream([{"role": "user", "content": [{"type": "text", "text": "hi"}]}])
        self.assertEqual(cm.exception.code, "subscription_sharing_user_not_eligible")
        self.assertFalse(is_transient_error(cm.exception))

    def test_unsupported_effort_drops_reasoning(self):
        from woof import caps
        self.fake.responses = [
            ("status", 400, {"error": {"code": "subscription_sharing_unsupported_capability", "message": "effort"}}),
            ("sse", _done()),
        ]
        evs = self.run_stream([{"role": "user", "content": [{"type": "text", "text": "hi"}]}], effort="high")
        b1, b2 = self.bodies()
        self.assertEqual(b1["reasoning"]["effort"], "high")
        self.assertNotIn("reasoning", b2)
        self.assertTrue(any(e["type"] == "notice" for e in evs))
        self.assertTrue(caps.learned(self.model()["id"]).get("no_effort"))

    def test_stream_without_completed_is_error(self):
        self.fake.responses = [("sse", _done()[:2])]
        with self.assertRaises(self.mod.ChatGPTPlanError) as cm:
            self.run_stream([{"role": "user", "content": [{"type": "text", "text": "hi"}]}])
        self.assertEqual(cm.exception.code, "stream_incomplete")

    def test_not_logged_in(self):
        oo.logout()
        with self.assertRaises(self.mod.ChatGPTPlanError) as cm:
            self.run_stream([{"role": "user", "content": [{"type": "text", "text": "hi"}]}])
        self.assertIn("重新登入", str(cm.exception))


class Discover(Base):
    def test_fetch_and_has_key(self):
        from woof import discover
        v = {"id": "chatgpt", "provider": "openai_compat", "auth": "chatgpt_plan"}
        self.assertFalse(discover.has_key(v))
        self.login()
        self.assertTrue(discover.has_key(v))
        got = asyncio.run(discover.fetch(v))
        self.assertEqual([m["model"] for m in got], ["gpt-5.5"])
        self.assertEqual(got[0]["label"], "GPT-5.5")


if __name__ == "__main__":
    unittest.main(verbosity=2)
