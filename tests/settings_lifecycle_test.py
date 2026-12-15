"""用臨時金鑰檔與模擬回呼，驗證設定和登入的操作順序。"""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with_root = tempfile.TemporaryDirectory(dir=os.environ.get('WOOF_DATA'))
os.environ['WOOF_DATA'] = with_root.name
from woof import codex_quota as quota, config, openai_oauth as plan


class SettingsTests(unittest.TestCase):
    def test_修改標籤沿用原本的金鑰(self):
        with patch.object(config, '_enc', lambda v: v):
            config.save_keys({'pool': [{'label': '甲', 'key': 'test'}]})
            with self.assertRaises(ValueError):
                config.settings_keys([{'pool': 'pool', 'label': '乙', 'orig_label': '乙'}])
            updated = config.settings_keys([{'pool': 'pool', 'label': '乙', 'orig_label': '甲'}])
            config.save_keys(updated)
            self.assertEqual(config._read_toml(config.KEYS_PATH)['pool'], [{'label': '乙', 'key': 'test'}])
            self.assertEqual(config.settings_keys([]), {})

    def test_額度快照依帳號與工作區區分(self):
        a = {'subject': 'same', 'email': 'test', 'account_id': 'a'}
        b = {**a, 'account_id': 'b'}
        self.assertNotEqual(quota._owner(a), quota._owner(b))
        self.assertEqual(quota._owner(a), quota._result({'account': a}, live=True)['owner'])

    def test_持有中的鎖不因檔案時間而釋放(self):
        for mod in (plan, quota):
            with mod._lock():
                old = time.time() - 500
                os.utime(mod.LOCK_FILE, (old, old))
                with self.assertRaises(TimeoutError):
                    with mod._lock(.02):
                        self.fail('兩個寫入同時進入')
            with mod._lock(.02):
                pass

    def _attempt(self, mod):
        a = mod.LoginAttempt.__new__(mod.LoginAttempt)
        a.state = a.verifier = a.nonce = a.redirect_uri = 'mock'
        a.reuse = 'B'
        a.commit = threading.RLock()
        a.done = threading.Event()
        return a

    def test_取消登入後保留原帳號(self):
        a = self._attempt(plan)
        def exchange(*args, **kwargs):
            a.cancel()
            return {'access_token': 'test', 'scope': plan.PLAN_SCOPE}
        with patch.object(plan, '_post_form', exchange), patch.object(plan, '_verify_id_token', return_value={'sub':'B'}), \
             patch.object(plan, '_save_store') as save:
            ok, _ = a._on_callback({'state': 'mock', 'code': 'test'})
            self.assertFalse(ok)
            save.assert_not_called()

    def test_中斷額度後忽略尚未完成的回呼(self):
        a = self._attempt(quota)
        def exchange(*args):
            quota.logout()
            return {'tok': {}, 'info': {}}
        with patch.object(quota, '_ATTEMPT', a), patch.object(quota, '_exchange', exchange), \
             patch.object(quota, '_account_record', return_value={'email': 'B', 'plan_type': 'test'}):
            ok, _ = a._on_callback({'state': 'mock', 'code': 'test'})
            self.assertFalse(ok)
            self.assertEqual(quota._load_store()['account'], {})


if __name__ == '__main__':
    unittest.main(verbosity=2)
