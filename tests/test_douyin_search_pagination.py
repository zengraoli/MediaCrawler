# -*- coding: utf-8 -*-
"""douyin 搜索分页补丁单测（agent-scraping todolist3-28 根因 A）。

依据（2026-08-18 CDP 探针，11 页实测，见 todolist3-28 §8.2）：网页真实前端的
search_id 是会话起点签发、全程恒定的 cursor；每页响应的 extra.logid 各不相同、
从不是下一页的 cursor；count=10、offset 步进 10。上游错在 count=15（窗口错位）
+ 每页轮换 extra.logid（cursor 漂移 → 深页空页）。
"""

import pytest

import config
from media_platform.douyin.client import DouYinClient
from media_platform.douyin.core import DouYinCrawler
from store import douyin as douyin_store


class DummyPage:
    url = "https://www.douyin.com/"


def _page_body(logid, n_items=2):
    return {
        "status_code": 0,
        "has_more": 1,
        "data": [
            {"aweme_info": {"aweme_id": f"aid-{logid}-{i}", "aweme_type": 0}}
            for i in range(n_items)
        ],
        "extra": {"logid": logid},
    }


# ---------------- client 级：请求参数 ----------------

@pytest.mark.asyncio
async def test_search_request_params_match_web_frontend():
    """count 必须是网页真实值 10（上游错写 15）；search_id 原样透传，复用逻辑归 core。"""
    client = DouYinClient(
        headers={"User-Agent": "ua"}, playwright_page=DummyPage(), cookie_dict={}
    )
    captured = {}

    async def fake_get(uri, params=None, headers=None):
        captured["uri"] = uri
        captured["params"] = dict(params)
        return _page_body("L0")

    client.get = fake_get
    await client.search_info_by_keyword(keyword="瑞幸", offset=0, search_id="sid-x")

    assert captured["uri"].endswith("/aweme/v1/web/general/search/single/")
    assert captured["params"]["count"] == "10"
    assert captured["params"]["offset"] == 0
    assert captured["params"]["search_id"] == "sid-x"


# ---------------- core 级：cursor 复用 / 无 cursor / 空页 ----------------

class FakeClient:
    """按调用次序出队响应的假 dy_client，记录每次请求的 offset / search_id。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def search_info_by_keyword(self, keyword, offset, publish_time, search_id):
        self.calls.append({"offset": offset, "search_id": search_id})
        return self.responses[min(len(self.calls) - 1, len(self.responses) - 1)]


def _prepared_crawler(monkeypatch, responses) -> tuple[DouYinCrawler, FakeClient]:
    monkeypatch.setattr(config, "KEYWORDS", "瑞幸")
    monkeypatch.setattr(config, "START_PAGE", 1)
    monkeypatch.setattr(config, "CRAWLER_MAX_SLEEP_SEC", 0)

    async def noop(*args, **kwargs):
        return None

    monkeypatch.setattr(douyin_store, "update_douyin_aweme", noop)
    crawler = DouYinCrawler()
    crawler.get_aweme_media = noop
    crawler.batch_get_note_comments = noop
    fake = FakeClient(responses)
    crawler.dy_client = fake
    return crawler, fake


@pytest.mark.asyncio
async def test_search_freezes_first_session_cursor(monkeypatch):
    """会话 cursor 只在首页捕获、全程复用——不再每页轮换 extra.logid（每页 logid 各不相同）。"""
    monkeypatch.setattr(config, "CRAWLER_MAX_NOTES_COUNT", 30)  # 3 页 × 10
    crawler, fake = _prepared_crawler(
        monkeypatch, [_page_body("L1"), _page_body("L2"), _page_body("L3"), _page_body("L4")]
    )

    await crawler.search()

    assert [c["offset"] for c in fake.calls] == [0, 10, 20]   # 步进 10
    assert fake.calls[0]["search_id"] == ""                   # 首页空 cursor（上游原状）
    assert fake.calls[1]["search_id"] == "L1"                 # 复用首页响应携带的 cursor
    assert fake.calls[2]["search_id"] == "L1"                 # 不轮换成第 2 页的 L2


@pytest.mark.asyncio
async def test_search_without_logid_keeps_empty_cursor(monkeypatch):
    """响应不带 extra.logid 时，search_id 全程保持 ""——与上游首页行为一致，照常翻页。"""
    monkeypatch.setattr(config, "CRAWLER_MAX_NOTES_COUNT", 20)  # 2 页 × 10
    no_cursor = {"status_code": 0, "has_more": 1,
                 "data": [{"aweme_info": {"aweme_id": "a", "aweme_type": 0}}]}
    crawler, fake = _prepared_crawler(monkeypatch, [no_cursor, no_cursor])

    await crawler.search()

    assert len(fake.calls) == 2
    assert all(c["search_id"] == "" for c in fake.calls)


@pytest.mark.asyncio
async def test_search_stops_on_empty_page(monkeypatch):
    """空页（data=None）即停：额度 50 允许 5 页，但第 2 页空后不得再发第 3 页。"""
    monkeypatch.setattr(config, "CRAWLER_MAX_NOTES_COUNT", 50)
    crawler, fake = _prepared_crawler(
        monkeypatch,
        [_page_body("L1"), {"status_code": 0, "data": None, "extra": {"logid": "L2"}}],
    )

    await crawler.search()

    assert len(fake.calls) == 2
    assert fake.calls[1]["search_id"] == "L1"
