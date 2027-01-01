"""獨立 Codex OAuth 額度：用本機假伺服器測授權、刷新、WHAM 查詢與失敗保留（不連網）。

執行：.venv/Scripts/python tests/codex_quota_test.py
"""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TMP = os.environ.get("WOOF_DATA") or tempfile.mkdtemp(prefix="woof_codex_quota_test_")
os.environ["WOOF_DATA"] = TMP
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import jwt  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa  # noqa: E402

from woof import codex_quota as cq  # noqa: E402
from woof import openai_oauth as oo  # noqa: E402

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
KID = "test-kid"


def _jwk() -> dict:
    d = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key()))
    d.update(kid=KID, alg="RS256", use="sig")
    return d


class Fake:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.n = 0
        self.usage_status = 200
        self.usage_fail_once = False
        self.refresh_error: tuple[int, dict] | None = None
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a):
                pass

            def _json(self, code: int, data: dict):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):  # noqa: N802
                outer.calls.append({"method": "GET", "path": self.path,
                                    "headers": {k.lower(): v for k, v in self.headers.items()}})
                if self.path == "/.well-known/openid-configuration":
                    return self._json(200, {"issuer": oo.ISSUER, "jwks_uri": outer.base + "/jwks",
                                            "authorization_endpoint": oo.ISSUER + "/oauth/authorize",
                                            "token_endpoint": outer.base + "/oauth/token"})
                if self.path == "/jwks":
                    return self._json(200, {"keys": [_jwk()]})
                if self.path == "/wham/usage":
                    if outer.usage_fail_once:
                        outer.usage_fail_once = False
                        return self._json(401, {"error": {"code": "unauthorized", "message": "token expired"}})
                    if outer.usage_status != 200:
                        return self._json(outer.usage_status, {"error": {"code": "temporarily_unavailable"}})
                    return self._json(200, {
                        "plan_type": "plus",
                        "rate_limit": {
                            "allowed": True, "limit_reached": False,
                            "primary_window": {"used_percent": 11, "limit_window_seconds": 18000,
                                               "reset_after_seconds": 100, "reset_at": 1900000000},
                            "secondary_window": {"used_percent": 2, "limit_window_seconds": 604800,
                                                 "reset_after_seconds": 200, "reset_at": 1900500000},
                        },
                    })
                self._json(404, {"error": {"code": "not_found"}})

            def do_POST(self):  # noqa: N802
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length).decode("utf-8", "replace")
                ct = self.headers.get("Content-Type") or ""
                rec = {"method": "POST", "path": self.path, "content_type": ct,
                       "headers": {k.lower(): v for k, v in self.headers.items()}}
                if "json" in ct:
                    rec["json"] = json.loads(raw or "{}")
                    grant = rec["json"].get("grant_type")
                    refresh_token = rec["json"].get("refresh_token")
                else:
                    rec["form"] = {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}
                    grant = rec["form"].get("grant_type")
                    refresh_token = rec["form"].get("refresh_token")
                outer.calls.append(rec)
                if self.path != "/oauth/token":
                    return self._json(404, {"error": {"code": "not_found"}})
                if grant == "authorization_code":
                    if rec.get("form", {}).get("code") != "good-code":
                        return self._json(400, {"error": {"code": "invalid_grant", "message": "bad code"}})
                    outer.n += 1
                    return self._json(200, outer.tokens(outer.n))
                if grant == "refresh_token":
                    if outer.refresh_error:
                        code, body = outer.refresh_error
                        return self._json(code, body)
                    if refresh_token == f"rt-{outer.n}":
                        outer.n += 1
                        return self._json(200, outer.tokens(outer.n))
                    return self._json(400, {"error": {"code": "refresh_token_reused", "message": "reused"}})
                self._json(400, {"error": {"code": "unsupported_grant_type"}})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tokens(self, n: int) -> dict:
        now = int(time.time())
        id_token = jwt.encode({
            "iss": oo.ISSUER, "aud": cq.CLIENT_ID, "sub": "user-1", "email": "me@example.com",
            "exp": now + 3600, "iat": now,
            "https://api.openai.com/auth": {"chatgpt_account_id": "acct-1", "chatgpt_plan_type": "plus"},
        }, KEY, algorithm="RS256", headers={"kid": KID})
        return {"access_token": f"at-{n}", "refresh_token": f"rt-{n}", "id_token": id_token,
                "expires_in": 3600, "token_type": "Bearer", "scope": cq.SCOPES}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class CodexQuota(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.addCleanup(self.fake.close)
        d = Path(tempfile.mkdtemp(dir=TMP))
        self._orig = {k: getattr(cq, k) for k in ("STORE_FILE", "LOCK_FILE", "TOKEN_URL", "USAGE_URL",
                                                  "AUTHORIZE_URL", "DEFAULT_PORT")}
        self._orig_oidc = {k: getattr(oo, k) for k in ("OIDC_CONFIG_URL", "STORE_FILE")}
        cq.STORE_FILE, cq.LOCK_FILE = d / "codex_quota.json", d / "codex_quota.lock"
        cq.TOKEN_URL = self.fake.base + "/oauth/token"
        cq.USAGE_URL = self.fake.base + "/wham/usage"
        cq.AUTHORIZE_URL = self.fake.base + "/oauth/authorize"
        cq.DEFAULT_PORT = 0
        oo.OIDC_CONFIG_URL = self.fake.base + "/.well-known/openid-configuration"
        oo.STORE_FILE = d / "openai_oauth.json"
        oo._OIDC.clear()
        self.addCleanup(self._restore)

    def _restore(self):
        a = cq.current_attempt()
        if a:
            a.cancel()
        cq._ATTEMPT = None
        for k, v in self._orig.items():
            setattr(cq, k, v)
        for k, v in self._orig_oidc.items():
            setattr(oo, k, v)
        oo._OIDC.clear()

    def login(self) -> "cq.LoginAttempt":
        a = cq.start_login()
        q = {"code": "good-code", "state": a.state}
        with urllib.request.urlopen(a.redirect_uri + "?" + urllib.parse.urlencode(q), timeout=20) as r:
            html = r.read().decode("utf-8")
        a.done.wait(20)
        self.assertEqual(a.error, "", html)
        return a

    def posts(self, path="/oauth/token") -> list[dict]:
        return [c for c in self.fake.calls if c["method"] == "POST" and c["path"] == path]

    def usages(self) -> list[dict]:
        return [c for c in self.fake.calls if c["method"] == "GET" and c["path"] == "/wham/usage"]

    def test_authorize_login_and_usage(self):
        a = cq.start_login()
        self.assertTrue(a.url.startswith(cq.AUTHORIZE_URL + "?"))
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(a.url).query))
        self.assertEqual(q["client_id"], cq.CLIENT_ID)
        self.assertEqual(q["response_type"], "code")
        self.assertEqual(q["scope"], cq.SCOPES)
        self.assertEqual(q["state"], a.state)
        self.assertEqual(q["code_challenge_method"], "S256")
        self.assertEqual(q["id_token_add_organizations"], "true")
        self.assertEqual(q["codex_cli_simplified_flow"], "true")
        self.assertEqual(q["originator"], "codex_cli_rs")
        self.assertRegex(q["redirect_uri"], r"^http://127\.0\.0\.1:\d+/auth/callback$")
        a.cancel()
        cq._ATTEMPT = None

        a = self.login()
        form = self.posts()[0]["form"]
        self.assertEqual(form["grant_type"], "authorization_code")
        self.assertEqual(form["client_id"], cq.CLIENT_ID)
        self.assertEqual(form["code"], "good-code")
        self.assertEqual(form["redirect_uri"], a.redirect_uri)
        self.assertEqual(form["code_verifier"], a.verifier)
        self.assertNotIn("resource", form)
        self.assertIn("application/x-www-form-urlencoded", self.posts()[0]["content_type"])

        st = cq.status()
        self.assertTrue(st["logged_in"])
        self.assertEqual((st["email"], st["plan_type"]), ("me@example.com", "plus"))
        self.assertEqual(st["login_error"], "")

        res = cq.fetch_usage(True)
        self.assertEqual(res["source"], "codex_oauth")
        self.assertEqual(res["windows"], [
            {"minutes": 300, "remaining": 89, "reset": 1900000000},
            {"minutes": 10080, "remaining": 98, "reset": 1900500000},
        ])
        self.assertEqual((res["stale"], res["error"], res["plan_type"], res["email"]),
                         (False, "", "plus", "me@example.com"))
        self.assertGreater(res["at"], 0)
        h = self.usages()[0]["headers"]
        self.assertEqual(h["authorization"], "Bearer at-1")
        self.assertEqual(h["chatgpt-account-id"], "acct-1")
        self.assertEqual(h["user-agent"], "codex-cli")
        self.assertEqual(cq.status()["last_success"], res["at"])

        # 60 秒內不重打
        n = len(self.usages())
        self.assertEqual(cq.fetch_usage(False)["windows"], res["windows"])
        self.assertEqual(len(self.usages()), n)

    def test_refresh_uses_json_and_rotates(self):
        self.login()
        with cq._lock():
            store = cq._load_store()
            store["account"]["expires_at"] = 1
            cq._save_store(store)
        res = cq.fetch_usage(True)
        self.assertFalse(res["stale"])
        posts = self.posts()
        self.assertEqual(len(posts), 2)
        refresh = posts[1]
        self.assertIn("application/json", refresh["content_type"])
        self.assertEqual(refresh["json"], {"grant_type": "refresh_token", "client_id": cq.CLIENT_ID,
                                           "refresh_token": "rt-1"})
        self.assertEqual(self.usages()[-1]["headers"]["authorization"], "Bearer at-2")
        with cq._lock():
            rec = cq._load_store()["account"]
        self.assertEqual(cq._dec(rec["refresh_token"]), "rt-2")
        self.assertEqual(cq._dec(rec["access_token"]), "at-2")

    def test_usage_401_refreshes_and_retries(self):
        self.login()
        self.fake.usage_fail_once = True
        res = cq.fetch_usage(True)
        self.assertFalse(res["stale"])
        self.assertEqual(len(self.usages()), 2)
        self.assertEqual([u["headers"]["authorization"] for u in self.usages()], ["Bearer at-1", "Bearer at-2"])
        refresh = self.posts()[1]
        self.assertEqual(refresh["json"]["refresh_token"], "rt-1")

    def test_failure_keeps_last_success(self):
        self.login()
        ok = cq.fetch_usage(True)
        self.fake.usage_status = 503
        bad = cq.fetch_usage(True)
        self.assertEqual(bad["windows"], ok["windows"])
        self.assertEqual(bad["at"], ok["at"])
        self.assertTrue(bad["stale"])
        self.assertIn("HTTP 503", bad["error"])
        self.assertIn("HTTP 503", cq.status()["last_error"])
        self.fake.usage_status = 200
        again = cq.fetch_usage(True)
        self.assertFalse(again["stale"])
        self.assertEqual(again["error"], "")
        self.assertEqual(cq.status()["last_error"], "")

    def test_invalid_refresh_marks_disconnected(self):
        self.login()
        with cq._lock():
            store = cq._load_store()
            store["account"]["expires_at"] = 1
            cq._save_store(store)
        self.fake.refresh_error = (400, {"error": {"code": "refresh_token_reused", "message": "reused"}})
        res = cq.fetch_usage(True)
        self.assertEqual(res["windows"], [])
        self.assertIn("重新連接", res["error"])
        self.assertFalse(cq.status()["logged_in"])
        self.assertIn("重新連接", cq.status()["last_error"])

    def test_bad_state_and_cancel(self):
        a = cq.start_login()
        q = {"code": "good-code", "state": "wrong"}
        with urllib.request.urlopen(a.redirect_uri + "?" + urllib.parse.urlencode(q), timeout=20) as r:
            html = r.read().decode("utf-8")
        self.assertIn("state 不符", html)
        self.assertFalse(a.done.is_set())
        self.assertTrue(cq.status()["login_pending"])
        self.assertIn("state=", cq.status()["login_url"])
        cq.cancel_login()
        self.assertTrue(a.done.wait(5))
        self.assertEqual(cq.status()["login_error"], "")
        self.assertEqual(self.posts(), [])

    def test_logout_clears_tokens_and_snapshot(self):
        self.login()
        cq.fetch_usage(True)
        st = cq.logout()
        self.assertFalse(st["logged_in"])
        self.assertEqual(st["last_success"], 0)
        self.assertEqual(cq.fetch_usage(True)["windows"], [])
        self.assertNotIn("at-1", cq.STORE_FILE.read_text(encoding="utf-8"))

    def test_每個聊天帳號各存一份額度授權(self):
        def use(active, **accs):
            oo._save_store({"active": active, "accounts": {k: {"client_id": k, "email": v} for k, v in accs.items()}})

        def slot(mail, used):
            now = int(time.time())
            return {"account": {"email": mail, "account_id": mail, "refresh_token": "x"}, "last_error": "",
                    "last": {"at": now, "windows": [{"minutes": 300, "remaining": 100 - used, "reset": now + 900}]}}

        def save(mail, used):
            s = slot(mail, used)
            cq._save_store({**cq._login_slot(s["account"]), **s})

        use("a", a="a@x.com", b="b@x.com")
        save("a@x.com", 100)
        self.assertTrue(cq.status()["in_use"])
        save("b@x.com", 10)
        self.assertEqual(cq.status()["email"], "a@x.com")
        self.assertGreater(cq.limit_reset("A@x.com"), time.time())
        self.assertEqual((cq.limit_reset("b@x.com"), cq.limit_reset("none@x.com")), (0, 0))
        use("b", a="a@x.com", b="b@x.com")            # 換帳號：額度卡跟著換
        self.assertEqual((cq.status()["email"], cq.fetch_usage()["windows"][0]["remaining"]), ("b@x.com", 90))
        save("b@x.com", 20)                            # 重新連接同一個：更新原本那份
        self.assertEqual(list(cq._read_all()["more"]), ["b@x.com"])
        cq.logout()                                    # 只中斷目前這份
        st = cq.status()
        self.assertEqual((st["email"], st["in_use"]), ("a@x.com", False))
        save("other@x.com", 0)                         # 聊天沒在用的帳號：照舊換掉目前那份
        self.assertEqual((cq.status()["email"], cq._read_all()["more"]), ("other@x.com", {}))

    def test_wham_windows_shapes(self):
        self.assertEqual(cq.wham_windows({"plan_type": "plus"}), [])
        self.assertEqual(cq.wham_windows({"rate_limit": None}), [])
        self.assertEqual(cq.wham_windows({"rate_limit": {"primary_window": {"used_percent": 5}}}), [])
        self.assertEqual(cq.wham_windows({"rate_limit": {"primary_window": {"used_percent": 5, "limit_window_seconds": 0}}}), [])

    def test_chatgpt_quota_uses_independent_auth(self):
        import asyncio
        self.login()
        from woof import chatgpt_quota
        res = asyncio.run(chatgpt_quota.query(force=True))
        self.assertEqual(res["source"], "codex_oauth")
        self.assertEqual(len(res["windows"]), 2)

    def test_server_status_includes_quota(self):
        self.login()
        # 只驗 server 的組成欄位，不啟動 uvicorn
        from woof import server
        got = __import__("asyncio").run(server.chatgpt_status())
        self.assertIn("quota", got)
        self.assertTrue(got["quota"]["logged_in"])
        self.assertEqual(got["quota"]["email"], "me@example.com")


if __name__ == "__main__":
    unittest.main(verbosity=2)
