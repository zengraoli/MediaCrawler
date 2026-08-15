# -*- coding: utf-8 -*-
"""Tests for the signed Kuaishou keyword search (REST ``/rest/v/search/feed``).

The platform now rejects the old GraphQL ``visionSearchPhoto`` operation with
``result=50`` ("签名验证失败"). These tests pin the behaviour of the replacement:

* request body shape and ``searchSessionId`` echoing (pagination correctness)
* error classification, so a broken signature can never look like "no results"
* store mapping stays compatible with both the old and the new feed shape

No network access: the HTTP client is replaced with a stub.
"""
import asyncio
import json

import pytest

from media_platform.kuaishou import client as ks_client_mod
from media_platform.kuaishou.exception import DataFetchError


class _FakeResponse:
    def __init__(self, payload, status_code=200, raw=None):
        self._payload = payload
        self.status_code = status_code
        self._raw = raw

    def json(self):
        if self._raw is not None:
            raise ValueError("not json")
        return self._payload


def _make_client(monkeypatch, response):
    captured = {}

    class _FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, **kwargs):
            captured["method"] = method
            captured["url"] = url
            captured["params"] = kwargs.get("params")
            captured["data"] = kwargs.get("data")
            captured["headers"] = kwargs.get("headers")
            return response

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

    _run(client.search_info_by_keyword_v2(keyword="蛋白粉"))

    assert captured["url"].endswith("/rest/v/search/feed")
    body = json.loads(captured["data"])
    assert body == {"keyword": "蛋白粉", "page": "search", "webPageArea": "", "pcursor": ""}
    assert "searchSessionId" not in body  # not sent on the first page


def test_search_echoes_session_id(monkeypatch):
    """Without echoing searchSessionId the server re-runs the search and pages
    overlap: measured 3 pages -> 60 items but only 24 unique."""
    resp = _FakeResponse({"result": 1, "feeds": [], "pcursor": "2", "searchSessionId": "s1"})
    client, captured = _make_client(monkeypatch, resp)

    _run(client.search_info_by_keyword_v2(keyword="蛋白粉", pcursor="1", search_session_id="s1"))

    body = json.loads(captured["data"])
    assert body["pcursor"] == "1"
    assert body["searchSessionId"] == "s1"


def test_search_sends_signature_and_kww(monkeypatch):
    resp = _FakeResponse({"result": 1, "feeds": [], "pcursor": "", "searchSessionId": ""})
    client, captured = _make_client(monkeypatch, resp)

    _run(client.search_info_by_keyword_v2(keyword="x"))

    assert "__NS_hxfalcon" in captured["params"]
    assert captured["params"]["caver"] == "2"
    assert captured["headers"]["kww"] == "TESTVALUE"


def test_body_sent_verbatim(monkeypatch):
    """The signed string and the transmitted bytes must be identical; letting the
    HTTP client re-serialize the dict would invalidate the signature."""
    resp = _FakeResponse({"result": 1, "feeds": [], "pcursor": "", "searchSessionId": ""})
    client, captured = _make_client(monkeypatch, resp)

    _run(client.search_info_by_keyword_v2(keyword="蛋白粉"))

    sent = captured["data"]
    assert isinstance(sent, str)
    assert ", " not in sent  # compact separators
    assert "蛋白粉" in sent  # ensure_ascii=False


# --------------------------------------------------------------------------- #
# error classification
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({"result": 50, "error_msg": "签名验证失败"}, "signature rejected"),
        ({"result": 109, "error_msg": "登录失效"}, "login state is invalid"),
        ({"result": 987, "error_msg": "whatever"}, "result=987"),
    ],
)
def test_error_classification(monkeypatch, payload, expected):
    client, _ = _make_client(monkeypatch, _FakeResponse(payload))

    with pytest.raises(DataFetchError) as excinfo:
        _run(client.search_info_by_keyword_v2(keyword="x"))
    assert expected in str(excinfo.value)


def test_unknown_code_is_not_downgraded_to_empty(monkeypatch):
    """An unknown business code must surface, not masquerade as "no results"."""
    client, _ = _make_client(monkeypatch, _FakeResponse({"result": 42}))

    with pytest.raises(DataFetchError) as excinfo:
        _run(client.search_info_by_keyword_v2(keyword="x"))
    assert "result=42" in str(excinfo.value)


def test_non_json_response(monkeypatch):
    client, _ = _make_client(monkeypatch, _FakeResponse(None, status_code=502, raw="<html>"))

    with pytest.raises(DataFetchError) as excinfo:
        _run(client.search_info_by_keyword_v2(keyword="x"))
    assert "non-JSON" in str(excinfo.value)
    assert "502" in str(excinfo.value)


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
# START_PAGE guard
# --------------------------------------------------------------------------- #


def test_start_page_above_one_is_rejected_before_any_request(monkeypatch):
    """The REST cursor is session-bound, so a start page cannot be synthesised.
    START_PAGE accepts values up to 10000 — silently pre-fetching and discarding
    that many pages would be a hidden request amplification."""
    import config
    from media_platform.kuaishou.core import KuaishouCrawler

    monkeypatch.setattr(config, "START_PAGE", 3, raising=False)
    monkeypatch.setattr(config, "KEYWORDS", "x", raising=False)
    monkeypatch.setattr(config, "CRAWLER_MAX_NOTES_COUNT", 20, raising=False)

    crawler = KuaishouCrawler()
    called = []

    class _Boom:
        async def search_info_by_keyword_v2(self, **kwargs):  # pragma: no cover
            called.append(kwargs)
            raise AssertionError("no request may be sent when START_PAGE > 1")

    crawler.ks_client = _Boom()

    with pytest.raises(DataFetchError) as excinfo:
        _run(crawler.search())

    assert "START_PAGE" in str(excinfo.value)
    assert called == []
