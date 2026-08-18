# -*- coding: utf-8 -*-
"""douyin 搜索分页补丁单测（agent-scraping todolist3-28 根因 A，v2）。

依据（两轮 CDP 探针：开发机 11 页、目标机 13 页，见 todolist3-28 §8.2/§10）：
- count=10、offset 步进 10：网页真实值；上游 count=15 与步进 10 窗口错位 → 跨页重复
  （8-17 实测 45 行/41 唯一，修复后 39/39）——count 修复的留存依据。
- search_id：网页是会话起点自造、全程恒定的 logid 形态 cursor（14 位时间戳 + 20 位
  大写十六进制）；上游每页轮换响应 logid 与网页行为不符，改为自造常量。
  注：深页空页终局归因为会话风险标记（与 cursor 策略无关，见 §10 终局判定），
  cursor 改动的留存依据是网页行为对齐。
"""

import re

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


# ---------------- core 级：自造常量 cursor / 不采响应 logid / 空页 ----------------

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
async def test_search_uses_constant_generated_cursor(monkeypatch):
    """cursor 自造于会话起点：首页即携带、全程恒定、logid 形态（两轮探针实测格式）。"""
    monkeypatch.setattr(config, "CRAWLER_MAX_NOTES_COUNT", 30)  # 3 页 × 10
    crawler, fake = _prepared_crawler(
        monkeypatch, [_page_body("L1"), _page_body("L2"), _page_body("L3"), _page_body("L4")]
    )

    await crawler.search()

    assert [c["offset"] for c in fake.calls] == [0, 10, 20]   # 步进 10
    ids = [c["search_id"] for c in fake.calls]
    assert ids[0] and ids[0] == ids[1] == ids[2]              # 全程恒定，首页即携带
    assert re.fullmatch(r"\d{14}[0-9A-F]{20}", ids[0])        # 14 位时间戳 + 20 位大写十六进制


@pytest.mark.asyncio
async def test_search_never_adopts_response_logid(monkeypatch):
    """每页响应 extra.logid 各不相同——v2 一律不采用（v1 的教训：其深度配额随会话信任浮动）。"""
    monkeypatch.setattr(config, "CRAWLER_MAX_NOTES_COUNT", 20)  # 2 页 × 10
    crawler, fake = _prepared_crawler(monkeypatch, [_page_body("L1"), _page_body("L2")])

    await crawler.search()

    assert len(fake.calls) == 2
    assert fake.calls[0]["search_id"] == fake.calls[1]["search_id"]
    assert fake.calls[0]["search_id"] not in ("L1", "L2")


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
    assert fake.calls[1]["search_id"] == fake.calls[0]["search_id"]
