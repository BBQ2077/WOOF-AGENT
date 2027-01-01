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
                                       "session": self.headers.get("session-id"),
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


class Quota(unittest.TestCase):
    def test_codex_rpc(self):
        from woof.chatgpt_quota import _read
        fake = """
import json,sys
for key in ('initialize','initialized','account/read','account/rateLimits/read'):
    line = sys.stdin.readline()
    if not line: break
    request = json.loads(line)
    assert request['method'] == key
    if key == 'initialized': continue
    if key == 'account/read': assert not request['params']['refreshToken']
    payload = {'account': {'type': 'chatgpt', 'email':'me@example.com'}} if key == 'account/read' else {
        'rateLimitsByLimitId': {'codex': {
            'primary': {'usedPercent':11, 'windowDurationMins':300, 'resetsAt':1900000000},
            'secondary': {'usedPercent':2, 'windowDurationMins':10080, 'resetsAt':1900500000}}}}
    print(json.dumps({'id': request['id'], 'result': payload}),flush=True)
"""
        cmd = [sys.executable, '-B', '-c', fake]
        data = asyncio.run(_read(cmd, 'me@example.com'))
        self.assertEqual([(w['minutes'], w['remaining']) for w in data['windows']], [(300, 89), (10080, 98)])
        self.assertIn('error', asyncio.run(_read(cmd, 'other@example.com')))

    def test_window_shapes(self):
        from woof.chatgpt_quota import windows
        w = {'usedPercent': 100, 'windowDurationMins': 10080}
        self.assertEqual(windows({'rateLimits': {'primary': w}}), [{'minutes': 10080, 'remaining': 0, 'reset': None}])
        self.assertEqual(windows({'rateLimits': {'primary': w, 'limitId': 'other'}}), [])
        self.assertEqual(windows({'rateLimits': {'primary': {'usedPercent': 10}}}), [])

    def test_reasoning_subset(self):
        from woof import store
        for n in (0, 9, None, 500):
            store.log_usage('scope-test', 'model', {'input_tokens': 120, 'output_tokens': 30, 'reasoning_tokens': n})
        s = store.usage_summary('all', 'scope-test')
        self.assertEqual((s['input_tokens'], s['output_tokens'], s['calls']), (480, 120, 4))
        for r in (s, s['by_model'][0]):
            self.assertEqual((r['reasoning_tokens'], r['reasoning_calls']), (9, 2))


class Login(Base):
    def test_probe_shape(self):
        from woof.server import probe_vendor
        self.login()
        result = asyncio.run(probe_vendor({'auth': 'chatgpt_plan'}))
        self.assertEqual([(m['id'], m['name']) for m in result['models']], [('gpt-5.5', 'GPT-5.5')])
        self.assertNotIn('raw', result['models'][0])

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
        self.assertEqual(q["ext_agent_host_id"], oo.host_id())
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
        fresh = oo.start_login()
        self.assertEqual(dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(fresh.url).query))["client_id"], oo.DYNAMIC_CLIENT)
        b = oo.start_login(ISSUED)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(b.url).query))
        self.assertEqual(q["client_id"], ISSUED)
        self.assertNotIn("agent_name_hint", q)
        self.fake.nonce = b.nonce
        self.browser(b, client_id=ISSUED)
        self.assertEqual(b.error, "")
        self.assertTrue(oo.status()["logged_in"])
        self.assertFalse(oo.status()["active"]["pending"])

    def test_add_workspace_preserves_current(self):
        self.login()
        a = oo.start_login()
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(a.url).query))
        self.assertEqual(q["client_id"], oo.DYNAMIC_CLIENT)
        self.assertNotIn("login_hint", q)
        self.browser(a, error="3p_login_workspace_scope_denied")
        self.assertIn("工作區", a.error)
        self.assertEqual(oo.ensure_token(), "at-1")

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
        self.assertEqual(q["ext_agent_host_id"], oo.host_id())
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


class CacheDiag(Base):
    def test_low_hit_is_unknown_and_diagnostics_logged(self):
        from woof import cachediag
        old = cachediag.LOG
        self.addCleanup(setattr, cachediag, "LOG", old)
        cachediag.LOG = Path(tempfile.mkdtemp(dir=TMP)) / "cache.jsonl"
        sid = "cache-test-low-hit"
        self.addCleanup(cachediag.forget, sid)
        tok = cachediag.SESSION.set(sid)
        self.addCleanup(cachediag.SESSION.reset, tok)
        msgs = [{"role": "user", "content": "x"}]
        cachediag.record("m", "sys", [], msgs, {"store": False})
        cachediag.record("m", "sys", [], msgs, {"store": False})
        cachediag.observe(response_id="resp_1", response_model="gpt-6.3-astra", service_tier="default",
                          prompt_cache_diagnostics={"type": "unavailable"},
                          input_transformations=[{"type": "reasoning_item_removed", "item_id": "rs_1", "reason": "prefix_mismatch"}],
                          cache_write_reported=False)
        cachediag.finish(sid, 20000, 0, 0)
        rec = json.loads(cachediag.LOG.read_text(encoding="utf8").splitlines()[-1])
        self.assertEqual((rec["where"], rec["result"]), ("low_hit", "low_hit"))
        self.assertNotIn("服務商卻沒命中", rec.get("detail", ""))
        self.assertEqual(rec["response_id"], "resp_1")
        self.assertEqual(rec["prompt_cache_diagnostics"], {"type": "unavailable"})
        self.assertEqual(rec["input_transformations"][0]["reason"], "prefix_mismatch")
        self.assertIs(rec["cache_write_reported"], False)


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

    def test_gpt63_developer_and_completed_reasoning(self):
        self.fake.responses = [("sse", [
            {"type": "response.created", "response": {"id": "r2", "status": "in_progress"}},
            {"type": "response.output_text.delta", "item_id": "m1", "output_index": 1, "content_index": 0, "delta": "好"},
            {"type": "response.completed", "response": {
                "id": "r2", "status": "completed", "model": "gpt-6.3-astra", "service_tier": "default",
                "output": [
                    {"type": "reasoning", "id": "rs_final", "summary": [{"type": "summary_text", "text": "最後補回"}],
                     "encrypted_content": "enc_final"},
                    {"type": "message", "id": "m1", "role": "assistant", "content": [{"type": "output_text", "text": "好"}]},
                ],
                "prompt_cache_diagnostics": {"type": "cache_hit"},
                "input_transformations": [{"type": "reasoning_item_removed", "item_id": "rs_old", "reason": "prefix_mismatch"}],
                "usage": {"input_tokens": 20, "output_tokens": 9,
                          "input_tokens_details": {"cached_tokens": 8, "cache_write_tokens": 4},
                          "output_tokens_details": {"reasoning_tokens": 5}},
            }},
        ])]

        async def go():
            return [ev async for ev in self.prov.stream(
                self.model(model="gpt-6.3-astra"), "你是 WOOF",
                [{"role": "user", "content": [{"type": "text", "text": "hi"}]}], self.TOOLS, None)]

        evs = asyncio.run(go())
        body = self.bodies()[0]
        self.assertNotIn("instructions", body)
        self.assertEqual(body["input"][0], {"role": "developer", "content": [{"type": "input_text", "text": "你是 WOOF"}]})
        self.assertEqual(body["input"][1]["role"], "user")
        msg = [e for e in evs if e["type"] == "message"][-1]
        think = [b for b in msg["content"] if b["type"] == "thinking"][0]
        self.assertEqual(think["text"], "最後補回")
        detail = think["details"][0]
        self.assertEqual((detail["id"], detail["encrypted_content"]), ("rs_final", "enc_final"))
        self.assertEqual(detail["summary"], [{"type": "summary_text", "text": "最後補回"}])

        # 串流完全沒送 reasoning 事件，下一輪仍要帶回原樣的 reasoning item 與加密內容
        self.fake.responses = [("sse", _done("OK"))]
        history = [{"role": "user", "content": [{"type": "text", "text": "hi"}]},
                   {"role": "assistant", "content": msg["content"]}]

        async def replay():
            return [ev async for ev in self.prov.stream(self.model(model="gpt-6.3-astra"), "你是 WOOF", history, self.TOOLS, None)]

        asyncio.run(replay())
        sent = self.bodies()[1]["input"]
        r = [i for i in sent if i.get("type") == "reasoning"][0]
        self.assertEqual((r["id"], r["encrypted_content"]), ("rs_final", "enc_final"))
        self.assertEqual(r["summary"], [{"type": "summary_text", "text": "最後補回"}])

    def test_cache_affinity_and_ordered_replay(self):
        from woof import cachediag
        sid = "cache-test-tool-chain"
        self.addCleanup(cachediag.forget, sid)
        self.addCleanup(cachediag.SESSION.reset, cachediag.SESSION.set(sid))
        output = [
            {"type": "reasoning", "id": "rs_1", "encrypted_content": "sealed1", "summary": []},
            {"type": "message", "id": "msg_1", "role": "assistant", "phase": "commentary",
             "content": [{"type": "output_text", "text": "先看檔案"}]},
            {"type": "reasoning", "id": "rs_2", "encrypted_content": "sealed2", "summary": []},
            {"type": "function_call", "id": "fc_1", "namespace": "woof", "call_id": "call_1",
             "name": "read_file", "arguments": '{"path":"a.txt"}'},
        ]
        self.fake.responses = [("sse", [
            {"type": "response.output_item.added", "output_index": 3, "item": output[-1]},
            {"type": "response.completed", "response": {"id": "resp_a", "status": "completed", "output": output}},
        ]), ("sse", _done("完成")), ("sse", _done())]
        history = [{"role": "user", "content": [{"type": "text", "text": "讀檔"}]}]
        for i in range(3):
            evs = self.run_stream(history, self.TOOLS, effort="high", model="gpt-6.3-astra")
            msg = next(e for e in evs if e["type"] == "message")
            history.append({"role": "assistant", "content": msg["content"], "meta": {"model": self.model()["id"]}})
            if i == 0:
                history.append({"role": "tool", "content": [{"type": "tool_result", "id": "call_1", "output": "test"}]})
            else:
                history.append({"role": "user", "content": [{"type": "text", "text": "下一題"}]})
            history = json.loads(json.dumps(history))
        posts = self.fake.posts("/v1/responses")
        key = posts[0]["body"]["prompt_cache_key"]
        self.assertRegex(key, r"^pck_[a-f0-9]{24}$")
        for p in posts:
            self.assertEqual((p["session"], p["body"]["prompt_cache_key"]), (key, key))
            self.assertEqual(p["body"]["reasoning"]["context"], "all_turns")
        first, second, third = (p["body"]["input"] for p in posts)
        self.assertEqual(first, second[:len(first)])
        self.assertEqual(second, third[:len(second)])
        self.assertEqual([x.get("type") for x in second[2:]],
                         ["reasoning", "message", "reasoning", "function_call", "function_call_output"])
        self.assertEqual(second[3]["phase"], "commentary")
        self.assertEqual(second[4]["encrypted_content"], "sealed2")
        self.assertEqual(second[5], output[-1])

    def test_cache_scope_and_manual_overrides(self):
        from woof import cachediag
        self.addCleanup(cachediag.SESSION.reset, cachediag.SESSION.set(None))
        kw = {}
        self.mod._cache_affinity(kw, "sys", True)
        self.assertEqual(kw, {})
        cachediag.SESSION.set("main")
        self.mod._cache_affinity(kw, "sys", False)
        self.assertNotIn("extra_headers", kw)
        for sid, sys, tools in [("child", "sys", []), ("main", "new", []), ("main", "sys", self.TOOLS)]:
            cachediag.SESSION.set(sid)
            other = {"tools": tools}
            self.mod._cache_affinity(other, sys, True)
            self.assertNotEqual(other["prompt_cache_key"], kw["prompt_cache_key"])
        custom = {"extra_body": {"prompt_cache_key": "my-key"}}
        self.mod._cache_affinity(custom, "sys", True)
        self.assertNotIn("prompt_cache_key", custom)
        self.assertEqual(custom["extra_headers"]["session-id"], "my-key")
        self.assertFalse(self.mod._all_turns(self.model(auth="", base_url="https://api.openai.com.example/v1")))
        self.assertTrue(self.mod._all_turns(self.model(auth="", base_url="https://api.openai.com/v1")))

    def test_replay_isolation_and_echo_settings(self):
        model = self.model(model="gpt-6.3-astra", chatgpt_account=ISSUED)
        detail = {"type": "reasoning", "id": "rs_test", "encrypted_content": "opaque", "summary": []}
        thinking = {"type": "thinking", "text": "", "details": [detail], "responses_scope": self.mod._response_scope(model)}
        msgs = [{"role": "assistant", "content": [thinking, {"type": "text", "text": "ok"}], "meta": {"model": model["id"]}},
                {"role": "user", "content": [{"type": "text", "text": "again"}]}]
        self.assertEqual(self.mod._to_responses(msgs, False, "all", model)[0], detail)
        self.assertNotIn("reasoning_details", self.mod._to_chat(msgs, False, "all")[0])
        for changes in ({"chatgpt_account": "b"}, {"model": "gpt-6.2-sol"}, {"id": "other"}):
            self.assertFalse(any(x.get("type") == "reasoning" for x in
                                 self.mod._to_responses(msgs, False, "all", {**model, **changes})))
        self.fake.responses = [("sse", _done()), ("sse", _done())]
        for echo in ("turn", "off"):
            self.run_stream(msgs, model=model["model"], echo_reasoning=echo)
            body = self.bodies()[-1]
            self.assertNotIn("context", body.get("reasoning", {}))
            self.assertEqual("include" in body, echo == "turn")
            self.assertFalse(any(x.get("type") == "reasoning" for x in body["input"]))

    def test_context_rejected_preserves_effort(self):
        self.fake.responses = [
            ("status", 400, {"error": {"code": "subscription_sharing_unsupported_capability",
                                       "param": "reasoning.context", "message": "unsupported reasoning.context"}}),
            ("sse", _done()), ("sse", _done())]
        for _ in range(2):
            self.run_stream([{"role": "user", "content": [{"type": "text", "text": "hi"}]}], effort="high")
        first, retry, later = self.bodies()
        self.assertEqual(first["reasoning"]["context"], "all_turns")
        self.assertEqual(retry["reasoning"], {"effort": "high", "summary": "auto"})
        self.assertEqual(retry, later)

    def test_想很久沒動靜_不砍掉重想_插話也不切斷(self):
        """伺服器只先回一聲，想完才把內容一次送來：超過兩個等待上限也不重送，中途按 Enter 排隊等它。"""
        import socket
        from woof import store
        from woof.agent import loop
        from woof.loader import REG
        started = threading.Event()

        def slow():
            first, *rest = _done("想好了")
            yield first
            started.set()
            time.sleep(3)
            yield {"type": "response.output_item.added", "output_index": 0, "item": {"type": "reasoning", "id": "a", "summary": []}}
            yield {"type": "response.reasoning_summary_text.delta", "item_id": "a", "summary_index": 0, "delta": "概要"}
            yield from rest
        self.fake.responses = [("sse", slow()), ("sse", _done("收到插話"))]
        m, evs, lines = self.model(), [], []
        keep = self.mod._keep_line

        def spy(resp):
            keep(resp)
            s = resp.response.extensions["network_stream"].get_extra_info("socket")
            lines.append((bool(s.getsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE)), resp.response.request.extensions["timeout"]["read"]))
        self.mod._keep_line = spy
        old = REG.config, REG.providers
        REG.config = {"models": [m], "default_model": m["id"], "first_timeout": 1, "idle_timeout": 1, "api_retries": 1, "retry_extra": 0}
        REG.providers = {"openai_compat": self.prov}
        try:
            sid = store.create_session(m["id"], "high", "quiet")["id"]

            async def emit(ev):
                evs.append(ev)

            async def go():
                run = asyncio.create_task(loop.run_turn(sid, [{"type": "text", "text": "想"}], emit))
                await asyncio.to_thread(started.wait, 10)
                await asyncio.sleep(0.5)
                loop.push_steer(sid, [{"type": "text", "text": "插話"}], {"soft": True, "qid": "q"})
                await run
            asyncio.run(go())
        finally:
            REG.config, REG.providers = old
        self.assertEqual([e for e in evs if e.get("retry") and e["type"] == "notice"], [])
        self.assertEqual(len(self.bodies()), 2)   # 想的那次一次，插話之後一次
        said = [b["text"] for x in store.get_messages(sid) if x["role"] == "assistant" for b in x["content"] if b["type"] == "text"]
        self.assertEqual(said, ["想好了", "收到插話"])
        self.assertIn(loop.THINK_WAIT, [e.get("think") for e in evs if e["type"] == "step_data"])
        self.assertEqual(lines[0][0], True)
        self.assertGreater(lines[0][1], loop.THINK_WAIT)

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

    def two_accounts(self):
        """第一個帳號用到一半時，登入第二個當備用。"""
        self.fake.sub, self.fake.email = "user-2", "b@example.com"
        self.login(issued="oaiapp_second")
        self.assertEqual(oo.active_client_id(), ISSUED)   # 新登入的先當備用，不切過去

    def scripted(self, plan):
        """plan：{帳號代號: 要丟的錯誤 或 None（正常回覆）}；回傳實際用過的帳號順序。"""
        sent = []

        async def once(token, model, *a, **k):
            cid = model["chatgpt_account"]
            sent.append(cid)
            yield {"type": "alive"}
            step = plan.get(cid)
            if isinstance(step, tuple):   # 先寫出一點才出錯
                yield {"type": "text_delta", "text": "寫到一半"}
                step = step[0]
            if step:
                raise step
            yield {"type": "text_delta", "text": "ok"}
        self.prov._once_responses = once
        return sent

    HI = [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]

    def limit(self):
        return self.mod._chatgpt_error(self.mod._CHATGPT_LIMIT, "limit")

    def quota(self, **resets):
        """假的額度卡：email 開頭 → 重置時間（0＝還有額度）。"""
        from unittest.mock import patch
        from woof import codex_quota
        def windows(email, force=False):
            reset = resets.get(email.split("@")[0], 0)
            return [{"minutes": 300, "reset": reset}] if reset else []
        p = patch.object(codex_quota, "exhausted_windows", side_effect=windows)
        p.start()
        self.addCleanup(p.stop)

    def test_用完的時窗依同一帳號的額度資料顯示(self):
        from unittest.mock import patch
        from woof import codex_quota as cq
        now = int(time.time())
        self.scripted({ISSUED: self.limit()})
        # 每週也可能只剩幾分鐘重置，不能依離重置還有多久猜。
        for minutes in ([300], [10080], [300, 10080], []):
            rows = [{"minutes": n, "remaining": 0, "reset": now + n} for n in minutes]
            rows += [{"minutes": 300, "remaining": 20, "reset": now + 500},
                     {"minutes": 10080, "remaining": 0, "reset": now - 1}]
            info = {"email": "me@example.com", "windows": rows}
            with (patch.object(cq, "_load_store", return_value={"account": info}),
                  patch.object(cq, "fetch_usage", return_value=info) as fetch,
                  self.assertRaises(self.mod.ChatGPTPlanError) as cm):
                self.run_stream(self.HI, chatgpt_account=ISSUED)
            fetch.assert_called_once_with(True, "me@example.com")
            self.assertEqual("5 小時" in str(cm.exception), 300 in minutes)
            self.assertEqual("每週" in str(cm.exception), 10080 in minutes)
            for n in minutes:
                self.assertIn(time.strftime("%m/%d %H:%M", time.localtime(now+n)), str(cm.exception))
            if minutes:
                self.assertEqual(oo.accounts()[ISSUED]["limited_until"], now+max(minutes))
            with (patch.object(cq, "_load_store", return_value={"account": info}),
                  patch.object(cq, "fetch_usage", return_value={**info, "stale": True})):
                self.assertEqual(cq.exhausted_windows("me@example.com"), [])

    def test_用完才換帳號_換過去就留著(self):
        self.two_accounts()
        self.quota()
        sent = self.scripted({})
        self.run_stream(self.HI)
        self.assertEqual(sent, [ISSUED])            # 還有額度：不換
        sent = self.scripted({ISSUED: self.limit()})
        evs = self.run_stream(self.HI)
        self.assertEqual(sent, [ISSUED, "oaiapp_second"])
        self.assertIn("額度用完", next(e["text"] for e in evs if e["type"] == "notice"))
        self.assertEqual(oo.active_client_id(), "oaiapp_second")
        sent = self.scripted({})
        self.run_stream(self.HI)
        self.assertEqual(sent, ["oaiapp_second"])   # 換過去就留著，不跳回去

    def test_用完時記下額度卡的重置時間(self):
        self.two_accounts()
        reset = int(time.time()) + 5000
        self.quota(me=reset)
        self.scripted({ISSUED: self.limit()})
        self.run_stream(self.HI)
        self.assertEqual(oo.accounts()[ISSUED]["limited_until"], reset)
        # 第二個也用完：第一個還沒重置，不去試它，直接報用完
        sent = self.scripted({"oaiapp_second": self.limit()})
        with self.assertRaises(self.mod.ChatGPTPlanError):
            self.run_stream(self.HI)
        self.assertEqual(sent, ["oaiapp_second"])
        oo.set_active(ISSUED)                        # 手動切過去就清掉記號
        self.assertNotIn("limited_until", oo.accounts()[ISSUED])

    def test_沒連額度授權就隔半小時再試(self):
        self.two_accounts()
        self.quota()
        self.scripted({ISSUED: self.limit()})
        self.run_stream(self.HI)
        left = oo.accounts()[ISSUED]["limited_until"] - time.time()
        self.assertTrue(oo.LIMIT_RETRY_S - 60 < left <= oo.LIMIT_RETRY_S)

    def test_備用帳號也用完或失效就跳過(self):
        self.two_accounts()
        reset = int(time.time()) + 5000
        self.quota(me=reset, b=reset)
        sent = self.scripted({ISSUED: self.limit()})
        with self.assertRaises(self.mod.ChatGPTPlanError) as cm:
            self.run_stream(self.HI)
        self.assertEqual((sent, oo.active_client_id()), ([ISSUED], ISSUED))
        self.assertIn(time.strftime("%m/%d %H:%M", time.localtime(reset)), str(cm.exception))
        self.quota()
        oo.mark_dead("oaiapp_second")
        with self.assertRaises(self.mod.ChatGPTPlanError):
            self.run_stream(self.HI)
        self.assertEqual(oo.active_client_id(), ISSUED)

    def test_登入失效也換_指定帳號不換(self):
        self.two_accounts()
        self.quota()
        oo.mark_dead(ISSUED)
        sent = self.scripted({})
        with self.assertRaises(self.mod.ChatGPTPlanError):
            self.run_stream(self.HI, chatgpt_account=ISSUED)
        self.assertEqual(sent, [])
        self.run_stream(self.HI)
        self.assertEqual((sent, oo.active_client_id()), (["oaiapp_second"], "oaiapp_second"))

    def test_換過去以後出別的錯_不會再當成額度用完(self):
        self.two_accounts()
        self.quota()
        sent = self.scripted({ISSUED: self.limit(), "oaiapp_second": self.mod._chatgpt_error("subscription_sharing_usage_unavailable", "x")})
        with self.assertRaises(self.mod.ChatGPTPlanError) as cm:
            self.run_stream(self.HI)
        self.assertEqual(cm.exception.code, "subscription_sharing_usage_unavailable")
        self.assertEqual(sent, [ISSUED, "oaiapp_second"])
        self.assertFalse(oo.accounts()["oaiapp_second"].get("limited_until"))

    def test_寫到一半才用完_交給上層重送(self):
        from woof.agent.loop import is_transient_error
        self.two_accounts()
        self.quota()
        self.scripted({ISSUED: (self.limit(),)})
        with self.assertRaises(self.mod.ChatGPTPlanError) as cm:
            self.run_stream(self.HI)
        self.assertTrue(is_transient_error(cm.exception))
        self.assertEqual(oo.active_client_id(), "oaiapp_second")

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
