"""Codex app-server 的唯讀 ChatGPT 方案時窗。由 Codex 管理自己的登入。"""
from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import subprocess
import time
from pathlib import Path

from . import openai_oauth, procs

_lock = asyncio.Lock()
_last = None


def windows(result: dict) -> list[dict]:
    buckets = result.get('rateLimitsByLimitId') or {}
    bucket = buckets.get('codex') or result.get('rateLimits') or {}
    if bucket.get('limitId') not in (None, 'codex'):
        return []
    out = []
    for key in ('primary', 'secondary'):
        w = bucket.get(key) or {}
        mins, used, reset = (w.get(k) for k in ('windowDurationMins', 'usedPercent', 'resetsAt'))
        if type(mins) is not int or mins <= 0 or type(used) not in (int, float) or not math.isfinite(used):
            continue
        out.append({'minutes': mins, 'remaining': max(0, min(100, 100 - used)),
                    'reset': reset if type(reset) is int and 0 < reset < 100000000000 else None})
    return sorted(out, key=lambda w: w['minutes'])


def _command():
    # 不從目前專案載入同名啟動檔。npm 在 Windows 預設為 .cmd。
    paths = [d for d in os.get_exec_path() if os.path.isabs(d) and Path(d).resolve() != Path.cwd()]
    if os.name == 'nt' and os.getenv('APPDATA'):
        paths.append(str(Path(os.environ['APPDATA']) / 'npm'))
    for d in paths:
        for name in (('codex.exe', 'codex.cmd') if os.name == 'nt' else ('codex',)):
            exe = shutil.which(str(Path(d) / name))
            if exe:
                return [exe, 'app-server', '--listen', 'stdio://']
    return None


async def _read(cmd, email):
    p = await asyncio.create_subprocess_exec(*cmd, cwd=Path.home(), stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, limit=1024*1024,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0), start_new_session=os.name != 'nt')
    async def rpc(method, number=None, params=None):
        req = {'method': method}
        if number is not None:
            req['id'] = number
        if params is not None:
            req['params'] = params
        p.stdin.write(json.dumps(req).encode() + b'\n')
        await p.stdin.drain()
        while number is not None:
            line = await p.stdout.readline()
            if not line:
                raise EOFError
            ev = json.loads(line)
            if ev.get('id') == number and 'method' not in ev:
                if 'error' in ev:
                    raise ValueError('RPC')
                return ev['result']
    try:
        await rpc('initialize', 1, {'clientInfo': {'name': 'woof', 'title': 'WOOF', 'version': '0.4.0'}})
        await rpc('initialized')
        account = (await rpc('account/read', 2, {'refreshToken': False})).get('account') or {}
        if account.get('type') != 'chatgpt':
            return {'error': '請先在 Codex 以 ChatGPT 登入'}
        if not email or (account.get('email') or '').casefold() != email.casefold():
            return {'error': 'Codex 與 WOOF 帳號不符或無法核對'}
        rows = windows(await rpc('account/rateLimits/read', 3))
        if not rows:
            return {'error': 'Codex 未提供方案時窗'}
        return {'windows': rows, 'at': int(time.time()), 'source': 'Codex'}
    finally:
        p.stdin.close()
        try:
            await asyncio.wait_for(p.wait(), 1)
        except asyncio.TimeoutError:
            if p.returncode is None:
                await asyncio.to_thread(procs.kill_tree, p.pid)


async def query(force=False):
    global _last
    async with _lock:
        from . import codex_quota
        if codex_quota.status().get('logged_in'):
            return await asyncio.to_thread(codex_quota.fetch_usage, bool(force))
        a = openai_oauth.status().get('active') or {}
        if not a.get('logged_in') or not a.get('plan_granted'):
            return {'error': '請先登入並授權 ChatGPT 方案'}
        cid = a['client_id']
        if _last and _last[0] == cid and time.monotonic() - _last[1] < (5 if force else 60):
            return _last[2]
        cmd = _command()
        if not cmd:
            return {'error': '未偵測到 Codex CLI，可貼上方案限制'}
        try:
            result = await asyncio.wait_for(_read(cmd, a['email']), 12)
        except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError, asyncio.TimeoutError):
            result = {'error': '無法讀取 Codex 額度，請確認版本與登入狀態'}
        if openai_oauth.active_client_id() != cid:
            return {'error': '帳號已切換，請重新整理'}
        result['client_id'] = cid
        _last = (cid, time.monotonic(), result)
        return result
