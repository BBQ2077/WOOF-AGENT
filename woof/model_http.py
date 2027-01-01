"""模型連線：每次請求獨佔一個 HTTP client，串流結束後只重用底層連線。
SDK、授權標頭和重試設定隨請求建立。只在後端的事件迴圈保留閒置連線。
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import os
from contextlib import aclosing, asynccontextmanager
from functools import wraps

IDLE_SECONDS = 60
MAX_IDLE = 24
_PER_SCOPE = 3
_pools = {}


def scope(model, key, protocol, *, subscription=False):
    # 區分授權和端點，索引只放指紋；憑證更新後不會取到舊連線。
    accounts = {k: v for k, v in model.items() if k.endswith('_account')}
    fields = (protocol, subscription, model.get('provider'), model.get('vendor'), model.get('auth'), model.get('base_url'),
              model.get('key_pool'), accounts, model.get('headers'), key,
              *(os.environ.get(k) for k in ('OPENAI_BASE_URL', 'ANTHROPIC_BASE_URL', 'OPENAI_ORG_ID',
                                            'OPENAI_PROJECT_ID', 'HTTPS_PROXY', 'HTTP_PROXY', 'ALL_PROXY', 'NO_PROXY',
                                            'SSL_CERT_FILE', 'SSL_CERT_DIR')))
    return hashlib.sha256(json.dumps(fields, default=str).encode()).digest()


async def _close(client):
    try:
        await client.aclose()
    except Exception as exc:
        logging.getLogger('woof.model_http').warning('回收模型連線：%s', type(exc).__name__)


class Pool:
    def __init__(self):
        self.loop = asyncio.get_running_loop()
        self.idle = {}  # client → (scope, timer)，只放已經讀完回應的連線
        self.closing = set()
        self.closed = False

    def take(self, tag):
        for client in reversed(self.idle):
            key, timer = self.idle[client]
            if tag == key and not client.is_closed and self.loop.time() < timer.when():
                timer.cancel()
                del self.idle[client]
                return client
        return None

    def expire(self, client):
        item = self.idle.pop(client, None)
        if item:
            item[1].cancel()
            task = self.loop.create_task(_close(client), context=contextvars.Context())
            self.closing.add(task)
            task.add_done_callback(self.closing.discard)

    def keep(self, tag, client):
        if self.closed or client.is_closed or sum(k == tag for k, _ in self.idle.values()) >= _PER_SCOPE:
            return False
        client.cookies.clear()
        if len(self.idle) >= MAX_IDLE:
            self.expire(next(iter(self.idle)))
        timer = self.loop.call_later(IDLE_SECONDS, self.expire, client, context=contextvars.Context())
        self.idle[client] = (tag, timer)
        return True

    async def close(self):
        self.closed = True
        for client in list(self.idle):
            self.expire(client)
        if self.closing:
            await asyncio.gather(*self.closing, return_exceptions=True)


def start():
    loop = asyncio.get_running_loop()
    if loop not in _pools:
        _pools[loop] = Pool()


async def shutdown():
    pool = _pools.pop(asyncio.get_running_loop(), None)
    if pool:
        await pool.close()


@asynccontextmanager
async def lease(sdk, tag):
    pool = _pools.get(asyncio.get_running_loop())
    client = pool.take(tag) if pool else None
    if client is None:
        # 沿用各 SDK 的代理、TLS 和 socket 選項，使用該版本對應的 HTTPX 類別。
        limits = getattr(sdk, 'DEFAULT_CONNECTION_LIMITS', None)
        options = {}
        if limits is not None:
            options['limits'] = type(limits)(max_connections=limits.max_connections,
                                             max_keepalive_connections=2, keepalive_expiry=IDLE_SECONDS)
        client = sdk.DefaultAsyncHttpxClient(**options)
    complete = False
    try:
        yield client
        complete = True
    finally:
        if not (complete and pool and pool.keep(tag, client)):
            await _close(client)


def stream(sdk, protocol, *, subscription_flag=None):
    """從建立 SDK 到串流關閉都在同一次借用內。中斷、錯誤的連線直接關閉。"""
    def decorate(fn):
        @wraps(fn)
        async def run(self, key, model, *args, **kwargs):
            tag = scope(model, key, protocol, subscription=bool(kwargs.get(subscription_flag)))
            # 快取跟著帳號走。登入憑證會定期換新，不算換了授權；金鑰不同則可能是不同帳號。
            subscription = bool(kwargs.get(subscription_flag))
            request_scope = (scope(model, None, protocol, subscription=True) if subscription else tag, model.get('id'))
            async with lease(sdk, tag) as client:
                source = fn(self, key, model, *args, http_client=client, request_scope=request_scope, **kwargs)
                async with aclosing(source) as events:
                    async for event in events:
                        yield event
        return run
    return decorate
