"""用臨時金鑰檔與模擬回呼，驗證設定和登入的操作順序。"""
import asyncio
import atexit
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

    def test_新增另一家只寫新池且不重載插件(self):
        from woof import server, keypool, dpapi
        from woof import store as _store
        from unittest.mock import AsyncMock

        atexit.register(lambda: _store._db.close())

        old = [{'label': '主要', 'key': 'dpapi:a'}, {'label': '主要', 'key': 'dpapi:b'}]
        with (patch.object(config, 'KEYS_PATH', Path(with_root.name) / 'vendor-keys.toml'),
              patch.object(config, 'CONFIG_PATH', Path(with_root.name) / 'vendor.toml'),
              patch.object(server.REG, 'config', {}), patch.object(keypool, 'POOLS', {}),
              patch.object(server, 'broadcast', AsyncMock()), patch.object(server.REG, 'load_all') as reload_all,
              patch.object(dpapi, 'decrypt', lambda k: k.split(':')[1]),
              patch.object(dpapi, 'encrypt', lambda k: 'dpapi:' + k)):
            config.save_keys({'agnes': old})
            first = asyncio.run(server.get_settings())
            self.assertEqual([k['slot'] for k in first['keys']], [0, 1])
            self.assertTrue(all('key' not in k for k in first['keys']))
            vendor = {'id': 'other', 'provider': 'openai_compat', 'key_pool': 'other'}
            body = {'vendors': [vendor], 'models': [{'id': 'm', 'vendor': 'other'}]}
            with patch.object(config, '_write_key_file') as write:
                asyncio.run(server.put_settings(body))
                write.assert_not_called()
            body['key_changes'] = [{'pool': 'other', 'version': '', 'rows': [{'key': 'sample'}]}]
            live = server.REG.config
            reply = asyncio.run(server.put_settings(body))
            self.assertIs(live, server.REG.config)
            self.assertEqual(live['models'][0]['key_pool'], 'other')
            self.assertEqual(keypool.pool('other').get().key, 'sample')
            self.assertEqual(config._read_toml(config.KEYS_PATH)['agnes'], old)
            self.assertEqual(config.load_config()['vendors'], [vendor])
            again = asyncio.run(server.get_settings())
            self.assertEqual(again['key_versions']['agnes'], first['key_versions']['agnes'])
            self.assertEqual(again['key_versions']['other'], reply['key_versions']['other'])
            reload_all.assert_not_called()

    def test_同名金鑰各自改名刪除並保存其餘金鑰(self):
        with (patch.object(config, 'KEYS_PATH', Path(with_root.name) / 'same.toml'),
              patch.object(config, '_enc', lambda k: k)):
            config.save_keys({'p': [{'label': '主要', 'key': 'a'}, {'label': '主要', 'key': 'b'}]})
            _, versions = config.key_editor()
            def save(v, rows):
                return config.apply_key_changes([{'pool': 'p', 'version': v['p'], 'rows': rows}])
            new = save(versions, [{'slot': 1, 'label': '乙'}])
            before = config.KEYS_PATH.read_bytes()
            with self.assertRaises(ValueError):
                save(versions, [])
            self.assertEqual(config.KEYS_PATH.read_bytes(), before)
            self.assertEqual(config._read_toml(config.KEYS_PATH)['p'], [{'label': '乙', 'key': 'b'}])
            self.assertEqual(save(new, []), {'p': ''})
            self.assertEqual(config._read_toml(config.KEYS_PATH), {})

    def test_刪除預設模型會清除指派且不擋其他設定(self):
        from woof import server
        from unittest.mock import AsyncMock
        from fastapi import HTTPException

        with (patch.object(config, 'CONFIG_PATH', Path(with_root.name) / 'del-default.toml'),
              patch.object(config, 'KEYS_PATH', Path(with_root.name) / 'del-default-keys.toml'),
              patch.object(server.REG, 'config', {}), patch.object(server, 'broadcast', AsyncMock())):
            vendor = {'id': 'p', 'provider': 'openai_compat'}
            model = {'id': 'm1', 'vendor': 'p', 'label': '舊模型', 'model': 'old'}
            config.save_config({'vendors': [vendor], 'models': [model], 'default_model': 'm1'})
            reply = asyncio.run(server.put_settings({'vendors': [vendor], 'models': [], 'default_model': 'm1'}))
            saved = config.load_config()
            self.assertEqual(reply['dropped_default'], 'm1')
            self.assertNotIn('default_model', saved)
            self.assertEqual(saved['models'], [])
            self.assertEqual(server.REG.config.get('models'), [])
            # 金鑰池版本不合時整次拒絕，設定檔與金鑰都保持原樣
            config.save_config({'vendors': [vendor], 'models': [model], 'default_model': 'm1'})
            snapshot = config.CONFIG_PATH.read_bytes()
            with self.assertRaises(HTTPException) as err:
                asyncio.run(server.put_settings({'models': [], 'key_changes': [{'pool': 'agnes', 'version': '舊版本', 'rows': []}]}))
            self.assertEqual(err.exception.status_code, 409)
            self.assertEqual(config.CONFIG_PATH.read_bytes(), snapshot)
            self.assertEqual(len(config.load_config()['models']), 1)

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
