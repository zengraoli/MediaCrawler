# -*- coding: utf-8 -*-
"""Browser-sign (playwright ``__NS_hxfalcon``) request mechanics for Kuaishou.

Upstream 2e558f1 moved signing into the page; 071c8c0 added rate-limit backoff.
These tests pin (todolist3-25 §10):

* case 1 — the signed URL shape and the playwright sign call arguments
* case 2 — sign-acquisition failure → identifiable DataFetchError, no retry (§4)
* case 4 — rate-limit result:2 → bounded exponential backoff, re-signed per attempt
* case 3  — empty-feeds pagination stop coexisting with the local max_count cap
* case 11 — get_creator_info unwrapping keeps save_creator reachable

No network access: both the playwright sign helper and the HTTP client are stubbed.
"""
import asyncio
import json

import pytest

from media_platform.kuaishou import client as ks_client_mod
from media_platform.kuaishou.exception import DataFetchError


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload
        self.status_code = 200

    def json(self):
        return self._payload


def _make(monkeypatch, responses, sign="SIGN", sign_error=None):
    """Fake the playwright sign helper and the HTTP client; record everything."""
    if not isinstance(responses, list):
        responses = [responses]
    queue = list(responses)
    captured = {"requests": [], "signs": [], "sleeps": []}

    async def fake_sign(page, uri, query, body):
        captured["signs"].append({"uri": uri, "query": query, "body": body})
        if sign_error is not None:
            raise sign_error
        return sign

    class _FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, **kwargs):
            captured["requests"].append({"method": method, "url": url, "data": kwargs.get("data")})
            return _FakeResponse(queue.pop(0) if queue else {"result": 1, "feeds": [], "pcursor": "no_more"})

    monkeypatch.setattr(ks_client_mod, "get_ks_sign_from_playwright", fake_sign)
    monkeypatch.setattr(ks_client_mod, "make_async_client", lambda **kw: _FakeAsyncClient())

    async def fake_sleep(seconds):
        captured["sleeps"].append(seconds)

    # ks_client_mod.asyncio 即全局模块；monkeypatch 负责测试后恢复。
    # fake 里绝不能再调 asyncio.sleep（会无限递归）。
    monkeypatch.setattr(ks_client_mod.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(ks_client_mod.random, "uniform", lambda a, b: 0.0)

    client = ks_client_mod.KuaiShouClient(
        headers={"Cookie": "kwfv1=V", "User-Agent": "ua"},
        playwright_page=object(),
        cookie_dict={},
    )
    return client, captured


def _run(coro):
    return asyncio.run(coro)


def test_signed_url_shape_and_sign_arguments(monkeypatch):
    """Case 1: 签名进 URL query；page 以 (uri, caver, body) 参与签名。"""
    client, captured = _make(monkeypatch, {"result": 1, "feeds": [], "pcursor": "no_more"})

    res = _run(client.request_rest_v2_signed("/rest/v/search/feed", {"k": "v"}))

    assert res["result"] == 1
    assert "/rest/v/search/feed?__NS_hxfalcon=SIGN&caver=2" in captured["requests"][0]["url"]
    sign_call = captured["signs"][0]
    assert sign_call["uri"] == "/rest/v/search/feed"
    assert sign_call["query"] == {"caver": 2}
    assert sign_call["body"] == {"k": "v"}
    # 请求体与被签名的 JSON 逐字节一致（HTTP 客户端不得重新序列化）
    assert captured["requests"][0]["data"] == json.dumps(
        {"k": "v"}, separators=(",", ":"), ensure_ascii=False
    )


def test_sign_failure_is_identifiable_and_not_retried(monkeypatch):
    """Case 2 (§4): 签名获取失败必须立即失败、错误可指认，不进退避重试。"""
    client, captured = _make(
        monkeypatch,
        [{"result": 1}] * 3,
        sign_error=TimeoutError("page.wait_for_function timed out"),
    )

    with pytest.raises(DataFetchError) as excinfo:
        _run(client.request_rest_v2_signed("/rest/v/search/feed", {"k": "v"}))

    assert "快手签名获取失败" in str(excinfo.value)
    assert "wait_for_function" in str(excinfo.value)
    assert captured["signs"], "签名必须被尝试过"
    assert captured["requests"] == [], "拿不到签名不得发出 HTTP 请求"
    assert captured["sleeps"] == [], "签名失败不得进入退避路径"


def test_rate_limit_result_2_backs_off_and_resigns(monkeypatch):
    """Case 4: result:2 → 指数退避 ≤3 次，每次重新签名（签名绑定时间窗口）。"""
    client, captured = _make(monkeypatch, [{"result": 2}] * 4)

    with pytest.raises(DataFetchError):
        _run(client.request_rest_v2_signed("/rest/v/profile/feed", {"user_id": "u"}))

    assert len(captured["signs"]) == 3, "每次尝试都必须重新签名"
    assert len(captured["requests"]) == 3
    # random.uniform 钉为 0 后，退避序列恰为 5 * 2**attempt
    assert captured["sleeps"] == [5 * 2**i for i in range(3)]


def test_empty_feed_stops_and_max_count_caps(monkeypatch):
    """Case 3: feeds=[] → 置 no_more 停止；与本地 max_count 截断共存。

    max_count=35（一页 30 装不满）：第一页整页回调，第二页空 feeds 结束翻页。
    """
    page1 = {
        "result": 1,
        "pcursor": "cursor-1",
        "feeds": [{"photo": {"id": f"p{i}"}} for i in range(30)],
    }
    page2 = {"result": 1, "pcursor": "no_more", "feeds": []}
    client, captured = _make(monkeypatch, [page1, page2])
    batches = []

    async def callback(videos):
        batches.append(len(videos))

    result = _run(client.get_all_videos_by_creator(
        user_id="u", crawl_interval=0, callback=callback, max_count=35,
    ))

    assert len(result) == 30
    assert batches == [30]
    assert len(captured["requests"]) == 2, "第二页空 feeds 后必须停止翻页"


def test_max_count_cap_breaks_before_next_page(monkeypatch):
    """max_count=25（一页 30 会溢出）：先裁剪到 25 再回调，达标即停——
    空 feeds 停止与 cap 停止是两条独立路径，这里钉住后者。"""
    page1 = {
        "result": 1,
        "pcursor": "cursor-1",
        "feeds": [{"photo": {"id": f"p{i}"}} for i in range(30)],
    }
    client, captured = _make(monkeypatch, [page1])
    batches = []

    async def callback(videos):
        batches.append(len(videos))

    result = _run(client.get_all_videos_by_creator(
        user_id="u", crawl_interval=0, callback=callback, max_count=25,
    ))

    assert len(result) == 25
    assert batches == [25], "整页必须先裁剪到配额再交给回调"
    assert len(captured["requests"]) == 1, "达标后不得再请求下一页"


def test_get_creator_info_unwrap_reaches_save_creator(monkeypatch):
    """Case 11: get_creator_profile 返回 GraphQL data 对象，解包错误会让
    creators jsonl 静默变空（§5 不变量 2）——上游旧写法此处恒 None。"""
    client, _ = _make(monkeypatch, {})

    async def fake_profile(user_id):
        return {"visionProfile": {"userProfile": {"profile": {"user_name": "someone"}}}}

    monkeypatch.setattr(client, "get_creator_profile", fake_profile)

    info = _run(client.get_creator_info("u1"))
    assert info == {"profile": {"user_name": "someone"}}
