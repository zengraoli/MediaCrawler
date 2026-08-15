# -*- coding: utf-8 -*-
"""Tests for the signed Kuaishou keyword search (REST ``/rest/v/search/feed``).

Upstream 2e558f1 signs via the browser page (``__NS_hxfalcon``); these tests pin:

* request body shape and ``searchSessionId`` echoing (pagination correctness)
* error classification, so a business failure can never look like "no results"
* store mapping stays compatible with both feed shapes (likeCount/realLikeCount)
* START_PAGE > 1 skips pages client-side without amplifying requests

No network access: the playwright sign helper and the HTTP client are stubbed.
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


class _RawResponse:
    status_code = 502

    def json(self):
        raise ValueError("not json")


def _make_client(monkeypatch, response):
    captured = {}

    async def fake_sign(page, uri, query, body):
        return "SIGN"

    class _FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["data"] = kwargs.get("data")
            return response

    monkeypatch.setattr(ks_client_mod, "get_ks_sign_from_playwright", fake_sign)
    monkeypatch.setattr(ks_client_mod, "make_async_client", lambda **kw: _FakeAsyncClient())

    client = ks_client_mod.KuaiShouClient(
        headers={"Cookie": "kwfv1=TESTVALUE", "User-Agent": "ua"},
        playwright_page=None,
        cookie_dict={},
    )
    return client, captured


def _run(coro):
    return asyncio.run(coro)


# --------------------------------------------------------------------------- #
# request shape
# --------------------------------------------------------------------------- #


def test_search_request_body_shape(monkeypatch):
    resp = _FakeResponse({"result": 1, "feeds": [], "pcursor": "1", "searchSessionId": "s1"})
    client, captured = _make_client(monkeypatch, resp)

    _run(client.search_info_by_keyword_v2(keyword="蛋白粉", pcursor=""))

    assert captured["url"].endswith("/rest/v/search/feed?__NS_hxfalcon=SIGN&caver=2")
    body = json.loads(captured["data"])
    # 上游实现恒带 searchSessionId 键（首页为空串）
    assert body == {"keyword": "蛋白粉", "pcursor": "", "page": "search", "searchSessionId": ""}


def test_search_echoes_session_id(monkeypatch):
    """Without echoing searchSessionId the server re-runs the search and pages
    overlap: measured 3 pages -> 60 items but only 24 unique."""
    resp = _FakeResponse({"result": 1, "feeds": [], "pcursor": "2", "searchSessionId": "s1"})
    client, captured = _make_client(monkeypatch, resp)

    _run(client.search_info_by_keyword_v2(
        keyword="蛋白粉", pcursor="1", search_session_id="s1",
    ))

    body = json.loads(captured["data"])
    assert body["pcursor"] == "1"
    assert body["searchSessionId"] == "s1"


def test_body_sent_verbatim(monkeypatch):
    """The signed string and the transmitted bytes must be identical; letting the
    HTTP client re-serialize the dict would invalidate the signature."""
    resp = _FakeResponse({"result": 1, "feeds": [], "pcursor": "", "searchSessionId": ""})
    client, captured = _make_client(monkeypatch, resp)

    _run(client.search_info_by_keyword_v2(keyword="蛋白粉", pcursor=""))

    sent = captured["data"]
    assert isinstance(sent, str)
    assert ", " not in sent  # compact separators
    assert "蛋白粉" in sent  # ensure_ascii=False


# --------------------------------------------------------------------------- #
# error classification（上游统一抛 "REST API V2 error: {result}"，
# 不再细分 50/109 —— 本地旧分类已随签名实现一起弃用，见 todolist3-25 §6.3）
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("code", [50, 109, 987])
def test_error_code_surfaces(monkeypatch, code):
    """A business failure must surface with its result code, never masquerade
    as "no results" — that is exactly how a broken search stays undiagnosed."""
    client, _ = _make_client(monkeypatch, _FakeResponse({"result": code, "error_msg": "x"}))

    with pytest.raises(DataFetchError) as excinfo:
        _run(client.search_info_by_keyword_v2(keyword="x", pcursor=""))
    assert f"'result': {code}" in str(excinfo.value)


def test_non_json_response_raises(monkeypatch):
    """上游不包装非 JSON 响应，json 解码错误原样冒泡——但绝不能被当成空结果。"""
    client, _ = _make_client(monkeypatch, _RawResponse())

    with pytest.raises(ValueError):
        _run(client.search_info_by_keyword_v2(keyword="x", pcursor=""))


# --------------------------------------------------------------------------- #
# store mapping stays compatible with both feed shapes
# --------------------------------------------------------------------------- #


def test_like_count_accepts_both_field_names(monkeypatch):
    """REST search returns ``likeCount``; the GraphQL feed returns ``realLikeCount``."""
    import store.kuaishou as ks_module
    from store import kuaishou as ks_store

    saved = []

    class _FakeStore:
        async def store_content(self, content_item):
            saved.append(content_item)

    monkeypatch.setattr(
        ks_module.KuaishouStoreFactory, "create_store", staticmethod(lambda: _FakeStore())
    )

    _run(
        ks_store.update_kuaishou_video(
            {
                "photo": {"id": "p1", "caption": "t", "likeCount": 111, "viewCount": 9},
                "author": {"id": "u", "name": "n"},
            }
        )
    )
    _run(
        ks_store.update_kuaishou_video(
            {
                "photo": {"id": "p2", "caption": "t", "realLikeCount": 222, "viewCount": 9},
                "author": {"id": "u", "name": "n"},
            }
        )
    )

    assert saved[0]["liked_count"] == "111"
    assert saved[1]["liked_count"] == "222"


# --------------------------------------------------------------------------- #
# START_PAGE：上游页码式 pcursor——跳页在客户端完成，零请求放大
# --------------------------------------------------------------------------- #


def test_start_page_above_one_skips_without_requests(monkeypatch):
    """本地旧实现因游标无法跳页而对 START_PAGE>1 直接报错；上游页码式分页下
    START_PAGE>1 恢复可用：小于 START_PAGE 的页在客户端跳过，不发请求。"""
    import config
    from media_platform.kuaishou import core as ks_core_mod
    from media_platform.kuaishou.core import KuaishouCrawler
    import store.kuaishou as ks_store

    monkeypatch.setattr(config, "START_PAGE", 3, raising=False)
    monkeypatch.setattr(config, "KEYWORDS", "x", raising=False)
    monkeypatch.setattr(config, "CRAWLER_MAX_NOTES_COUNT", 20, raising=False)
    monkeypatch.setattr(config, "CRAWLER_MAX_SLEEP_SEC", 0, raising=False)

    async def fake_sleep(seconds):
        pass

    monkeypatch.setattr(ks_core_mod.asyncio, "sleep", fake_sleep)

    crawler = KuaishouCrawler()
    asked = []

    class _FakeClient:
        async def search_info_by_keyword_v2(self, keyword, pcursor, search_session_id=""):
            asked.append(pcursor)
            return {"result": 1, "feeds": [], "pcursor": "", "searchSessionId": ""}

    crawler.ks_client = _FakeClient()

    async def fake_update(video_item):
        return None

    monkeypatch.setattr(ks_store, "update_kuaishou_video", fake_update)

    async def fake_comments(video_id_list):
        return None

    monkeypatch.setattr(crawler, "batch_get_video_comments", fake_comments)

    _run(crawler.search())

    assert asked == ["3"], "小于 START_PAGE 的页必须客户端跳过、不放大请求"
