"""路徑與設定載入。

設定分多組（profile）：「預設」就是專案本來的 config.toml、keys.toml 與 data 目錄；其他每組放在
data/profiles/<id>/，有自己的 config.toml、keys.toml 與 data（對話、記憶、排程都在裡面）。
後端啟動時用環境變數 WOOF_PROFILE 指定，切換設定組會重啟後端（資料路徑在啟動時就決定了）。
"""
from __future__ import annotations

import hmac
import json
import os
import re
import tomllib
from pathlib import Path

import tomli_w

ROOT = Path(__file__).resolve().parent.parent
PLUGINS = ROOT / "plugins"
WEB_DIST = ROOT / "web" / "dist"

# 測試用暫存資料夾：一給設定，資料與設定檔就都放到那裡，不碰真正的 data\、config.toml、keys.toml
TEST_DATA = Path(os.environ["WOOF_DATA"]) if os.environ.get("WOOF_DATA") else None
BASE_DATA = TEST_DATA or ROOT / "data"   # profiles\ 與 profiles.json 放這裡（所有設定組共用）
BASE_CFG = TEST_DATA or ROOT             # 「預設」這組的設定檔
PROFILES_DIR = BASE_DATA / "profiles"
REGISTRY = BASE_DATA / "profiles.json"
PROFILE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,39}$")

_want = (os.environ.get("WOOF_PROFILE") or "").strip()
PROFILE = _want if _want != "default" and PROFILE_ID.match(_want) and (PROFILES_DIR / _want).is_dir() else "default"
PROFILE_DIR = BASE_CFG if PROFILE == "default" else PROFILES_DIR / PROFILE
CONFIG_PATH = PROFILE_DIR / "config.toml"
KEYS_PATH = PROFILE_DIR / "keys.toml"
DATA = BASE_DATA if PROFILE == "default" else PROFILE_DIR / "data"

PROFILE_DIR.mkdir(parents=True, exist_ok=True)
DATA.mkdir(parents=True, exist_ok=True)

HOME = Path(os.path.expanduser("~"))

DEFAULT_CONFIG: dict = {
    "workdir": str(HOME / "WOOF-files"),
    "allowed_dirs": [str(HOME / "WOOF-files")],
    "models": [],
}


def _read_toml(path: Path) -> dict:
    if not path.exists():
        return {}
    with path.open("rb") as f:
        return tomllib.load(f)


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(_read_toml(CONFIG_PATH))
    return cfg


KEY_ERRORS: dict[str, str] = {}   # "池/標籤" → 解不開的原因（設定頁顯示「請重新貼 key」）


def load_keys() -> dict[str, list[dict]]:
    """keys.toml：每個服務一個陣列，元素含 key 與 label。

    key 用 Windows DPAPI 加密存（dpapi:…，woof/dpapi.py）；讀到還沒加密的明文 key 會自動改存成加密的。
    """
    from . import dpapi

    raw = _read_toml(KEYS_PATH)
    out: dict[str, list[dict]] = {}
    plain = False
    KEY_ERRORS.clear()
    for name, entries in raw.items():
        if not isinstance(entries, list):
            continue
        for e in entries:
            if not (isinstance(e, dict) and e.get("key")):
                continue
            k = str(e["key"])
            if k.startswith(dpapi.PREFIX):
                try:
                    k = dpapi.decrypt(k)
                except Exception as ex:  # 換了電腦或 Windows 帳號
                    KEY_ERRORS[f"{name}/{e.get('label') or ''}"] = f"解不開（{ex}），請重新貼 key"
                    continue
            else:
                plain = True
            out.setdefault(name, []).append({**e, "key": k})
    if plain and not KEY_ERRORS and dpapi.available():
        try:
            save_keys(out)
        except Exception:
            pass
    return out


def save_config(cfg: dict) -> None:
    """整份寫回目前這組的 config.toml。呼叫端負責保留未改的欄位。"""
    tmp = CONFIG_PATH.with_suffix(".toml.tmp")
    tmp.write_text(tomli_w.dumps(cfg), encoding="utf-8")
    tmp.replace(CONFIG_PATH)


def _enc(key: str) -> str:
    from . import dpapi

    return key if key.startswith(dpapi.PREFIX) else dpapi.encrypt(key)


def settings_keys(rows: list[dict]) -> dict[str, list[dict]]:
    """標籤改名沿用送出當下的舊標籤。先把整份金鑰對好，再一起寫入。"""
    raw = _read_toml(KEYS_PATH)
    pools: dict[str, list[dict]] = {}
    used, labels = set(), set()
    for item in rows:
        pool = (item.get("pool") or "").strip()
        key, old = item.get("key") or "", item.get("orig_label") or ""
        if not pool:
            if key or old:
                raise ValueError("請填寫金鑰池名稱")
            continue
        label = item.get("label") or "主要"
        if not key and not old and item.get("new"):
            continue
        if not key:
            want = old or label
            matches = [e for e in raw.get(pool, []) if isinstance(e, dict) and (e.get("label") or "主要") == want and e.get("key")]
            if len(matches) != 1 or (pool, want) in used:
                raise ValueError(f"請重新載入金鑰清單，確認 {pool} 的「{want}」")
            used.add((pool, want))
            key = matches[0]["key"]
        if (pool, label) in labels:
            raise ValueError(f"{pool} 裡有兩把金鑰都叫「{label}」，請分別命名")
        labels.add((pool, label))
        pools.setdefault(pool, []).append({"label": label, "key": key})
    return pools


# 每個池各自比對開啟設定時的版本。同名金鑰依當時的位置區分。
_KEY_SALT = os.urandom(32)


def _pool_version(pool: str, entries: list) -> str:
    if not entries:
        return ""
    raw = json.dumps([pool, entries], sort_keys=True, default=str).encode()
    return hmac.digest(_KEY_SALT, raw, "sha256").hex()


def key_editor() -> tuple[list, dict]:
    """照檔案順序列出遮罩，讓每一列都能對回自己的金鑰。"""
    from . import dpapi

    rows, versions = [], {}
    for pool, entries in _read_toml(KEYS_PATH).items():
        if not isinstance(entries, list):
            continue
        versions[pool] = _pool_version(pool, entries)
        for slot, e in enumerate(entries):
            if not isinstance(e, dict) or not e.get("key"):
                continue
            row = {"pool": pool, "slot": slot, "label": e.get("label") or "主要", "hint": ""}
            k = str(e["key"])
            try:
                if k.startswith(dpapi.PREFIX):
                    k = dpapi.decrypt(k)
                row["hint"] = k[:6] + "…" + k[-4:] if len(k) > 12 else "…"
            except Exception:
                row["error"] = "請在這台電腦重新貼上金鑰"
            rows.append(row)
    return rows, versions


def apply_key_changes(changes: list[dict]) -> dict:
    """只更新畫面上動過的池。整批核對完成才寫入，回傳各池的新版本。"""
    raw, versions = plan_key_changes(changes)
    if raw is not None:
        _write_key_file(raw)
    return versions


def plan_key_changes(changes: list[dict]) -> tuple[dict | None, dict]:
    """先核對要改的池並產生新檔內容；全部通過才由呼叫端一起寫入。"""
    if not changes:
        return None, {}
    raw = _read_toml(KEYS_PATH)
    versions = {}
    for change in changes:
        pool = change.get("pool")
        rows = change.get("rows")
        if not isinstance(pool, str) or not pool.strip() or pool in versions or not isinstance(rows, list):
            raise ValueError("請確認金鑰池名稱和清單")
        before = raw.get(pool, [])
        if change.get("version") != _pool_version(pool, before):
            raise ValueError(f"「{pool}」的金鑰已在其他地方改過，請重新載入後再編輯這一池")
        updated, used = [], set()
        for row in rows:
            slot = row.get("slot")
            item = {}
            if slot is not None:
                if type(slot) is not int or not 0 <= slot < len(before) or slot in used:
                    raise ValueError(f"請確認「{pool}」的金鑰順序")
                used.add(slot)
                item = dict(before[slot])
            if row.get("key"):
                item["key"] = _enc(row["key"])
            if not item.get("key"):
                raise ValueError(f"請填寫「{pool}」的新金鑰")
            item["label"] = row.get("label") or "主要"
            updated.append(item)
        if updated:
            raw[pool] = updated
        else:
            raw.pop(pool, None)
        versions[pool] = _pool_version(pool, updated)
    return raw, versions


def save_keys(pools: dict[str, list[dict]]) -> None:
    _write_key_file({pool: [{**e, "key": _enc(e["key"])} for e in entries if e.get("key")]
                     for pool, entries in pools.items()})


def _write_key_file(raw: dict) -> None:
    header = "# WOOF 金鑰：用 Windows 帳號加密（DPAPI），只有這台電腦的這個帳號解得開。要改請到「設定 → API 金鑰」"
    text = header + chr(10) + tomli_w.dumps(raw)
    tmp = KEYS_PATH.with_suffix(".toml.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(KEYS_PATH)  # 先寫暫存檔再換掉，寫到一半當掉也不會弄壞原檔
