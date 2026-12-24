"""剩餘額度：各家回應的解讀、過期與沒訂閱的不列、換 key 後不沿用舊結果。全部用假的回應，不連網。"""
import asyncio
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from woof import config, keypool, quota, server

CC = "https://api.commandcode.ai/alpha"
OLD = {f"{CC}/billing/credits": {"credits": {"monthlyCredits": 0, "purchasedCredits": 0, "freeCredits": 0}},
       f"{CC}/usage/summary": {"totalMonthlyCredits": 33.79}}


class Quota(unittest.TestCase):
    def setUp(self):
        self.reply, self.calls = {}, []
        self.pools = {}
        for p in (patch.object(quota, "_get", self.get), patch.object(quota, "_cache", {}),
                  patch.object(keypool, "pool", lambda n: self.pools.get(n) or keypool.KeyPool(n))):
            p.start()
            self.addCleanup(p.stop)

    def get(self, url, key, timeout=15):
        self.calls.append((url, key))
        r = self.reply.get(url, quota.HTTPFail(404, ""))
        if isinstance(r, Exception):
            raise r
        return r

    def key(self, pool, *entries):
        self.pools[pool] = keypool.KeyPool(pool, [keypool.KeyEntry(*e) for e in entries])

    def ask(self, pool, force=False):
        return asyncio.run(quota.query(pool, force))

    def cards(self, r):
        return [(i["label"], i["value"], None if i.get("pct") is None else round(i["pct"], 1)) for i in r["items"]]

    def test_commandcode_expired_is_gone(self):
        self.key("commandcode", ("k", "主要"))
        for sub in ({"data": None}, quota.HTTPFail(404, ""), {"data": {"planId": "x", "status": "canceled"}},
                    {"data": {"planId": "x", "status": "active", "currentPeriodEnd": "2026-01-01T00:00:00.000Z"}}):
            self.reply = {**OLD, f"{CC}/billing/subscriptions": sub}
            self.assertTrue(self.ask("commandcode", True).get("gone"), sub)

    def test_commandcode_active_but_used_up_stays(self):
        self.key("commandcode", ("k", "主要"))
        self.reply = {**OLD, f"{CC}/billing/subscriptions":
                      {"data": {"planId": "goat", "status": "active", "currentPeriodEnd": "2099-01-01T00:00:00.000Z"}}}
        r = self.ask("commandcode")
        self.assertEqual(self.cards(r), [("本月額度", "剩 0.00 / 33.79", 100.0)])
        self.assertEqual((r.get("gone"), r["plan"]), (None, "goat"))

    def test_commandcode_expired_with_bought_credits(self):
        self.key("commandcode", ("k", "主要"))
        self.reply = {f"{CC}/billing/credits": {"credits": {"monthlyCredits": 0, "purchasedCredits": 5}}}
        self.assertEqual(self.cards(self.ask("commandcode")), [("加購額度", "5.00", None)])

    def test_opencode_without_subscription_is_gone(self):
        self.key("opencode-zen", ("k", "主要"))
        self.reply = {"https://opencode.ai/zen/go/v1/usage": quota.HTTPFail(403, "forbidden")}
        self.assertTrue(self.ask("opencode-zen")["gone"])

    def test_ollama_new_and_legacy_plan(self):
        self.key("ollama", ("k", "主要"))
        url = "https://ollama.com/api/balance"
        self.reply = {url: {"included": {"balance_usd": 72.5, "allowance_usd": 100, "period": {"until": "2026-10-15T09:30:00Z"}},
                            "purchased": {"balance_usd": 25}}}
        self.assertEqual(self.cards(self.ask("ollama")), [("本月額度", "剩 72.50 / 100.00", 27.5), ("加購額度", "25.00", None)])
        self.reply = {url: {"included": {"session": {"remaining_percent": 75}, "weekly": {"remaining_percent": 40}},
                            "purchased": {"balance_usd": 0}}}
        self.assertEqual(self.cards(self.ask("ollama", True)), [("5 小時", "", 25.0), ("每週", "", 60.0)])

    def test_vercel(self):
        self.key("vercel", ("k", "主要"))
        url = "https://ai-gateway.vercel.sh/v1/credits"
        self.reply = {url: {"balance": "95.50", "token_pass": None, "total_used": "4.50"}}
        self.assertEqual(self.cards(self.ask("vercel")), [("餘額", "95.50", None), ("累計已用", "4.50", None)])
        self.reply = {url: {"balance": "0", "total_used": "0", "token_pass": {
            "remaining": "12.34", "window": {"limit": "4.00", "used": "1.00"}}}}
        self.assertEqual(self.cards(self.ask("vercel", True)),
                         [("餘額", "0.00", None), ("5 小時", "已用 1.00 / 4.00", 25.0), ("Token Pass 剩餘", "12.34", None)])

    def test_tools(self):
        self.key("tavily", ("k", "主要"))
        self.key("firecrawl", ("k", "主要"))
        self.reply = {"https://api.tavily.com/usage": {"key": {"usage": 150, "limit": None},
                                                       "account": {"current_plan": "Researcher", "plan_usage": 250, "plan_limit": 1000}},
                      "https://api.firecrawl.dev/v2/team/credit-usage": {"data": {"remainingCredits": 100, "planCredits": 500}}}
        self.assertEqual(self.cards(self.ask("tavily")), [("本月額度", "已用 250 / 1000", 25.0)])
        self.assertEqual(self.cards(self.ask("firecrawl")), [("本月點數", "剩 100 / 500", 80.0)])

    def test_errors(self):
        self.key("deepseek", ("k", "主要"))
        url = "https://api.deepseek.com/user/balance"
        for err, text in ((quota.HTTPFail(401, ""), "key 無效或已過期"), (RuntimeError("連線失敗：x"), "連線失敗：x"),
                          (KeyError("x"), "回應格式看不懂")):
            self.reply = {url: err}
            r = self.ask("deepseek", True)
            self.assertEqual((r["ok"], r["error"]), (False, text))

    def test_key_choice_and_cache(self):
        self.reply = {"https://api.deepseek.com/user/balance": {"balance_infos": []}}
        self.key("deepseek", ("off", "1", "disabled"), ("used-up", "2", "exhausted"))
        self.ask("deepseek")
        self.ask("deepseek")
        self.key("deepseek", ("new", "1"))
        self.ask("deepseek")
        self.assertEqual([k for _, k in self.calls], ["used-up", "new"])

    def test_api_lists_vendors_and_tools_once(self):
        for p in ("nvidia", "deepseek", "tavily"):
            self.key(p, ("k", "主要"))
        self.reply = {"https://api.deepseek.com/user/balance": {"balance_infos": []}, "https://api.tavily.com/usage": {}}
        cfg = {"vendors": [{"id": "n", "label": "NVIDIA", "key_pool": "nvidia", "billing_day": 5}, {"id": "d", "label": "DeepSeek", "key_pool": "deepseek"},
                           {"id": "d2", "key_pool": "deepseek"}, {"id": "o", "key_pool": "ollama"}]}
        with patch.object(config, "load_config", return_value=cfg):
            rows = asyncio.run(server.quota_api())["vendors"]
        self.assertEqual([(r["label"], r["supported"]) for r in rows], [("NVIDIA", False), ("DeepSeek", True), ("Tavily", True)])
        self.assertTrue(rows[0]["next_billing"])


if __name__ == "__main__":
    unittest.main()
