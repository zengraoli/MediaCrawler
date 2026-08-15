# -*- coding: utf-8 -*-
"""搜索路径的基础档接线（todolist3-25 §10 用例 10）。

test_basic_mode_creator.py 盖住了作者（creator）路径；关键词搜索是面板最常用的
模式，xhs search() 与 bilibili search_by_keywords() 的 basic 分支此前无测试。
Basic 模式必须：搜索卡直接落盘、零详情请求。
"""
import asyncio
from typing import Dict, List

import pytest

import config


def _run(coro):
    return asyncio.run(coro)


class _Recorder:
    """Captures what the store received, standing in for the real backend."""

    def __init__(self):
        self.items: List[Dict] = []

    async def __call__(self, *args, **kwargs):
        self.items.append(kwargs.get("note_item")
                          or kwargs.get("video_item")
                          or (args[0] if args else kwargs))


@pytest.fixture
def basic_mode(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_SEARCH_BASIC_MODE", True, raising=False)
    monkeypatch.setattr(config, "MAX_CONCURRENCY_NUM", 1, raising=False)
    monkeypatch.setattr(config, "KEYWORDS", "蛋白粉", raising=False)
    monkeypatch.setattr(config, "START_PAGE", 1, raising=False)
    monkeypatch.setattr(config, "CRAWLER_MAX_NOTES_COUNT", 20, raising=False)
    monkeypatch.setattr(config, "CRAWLER_MAX_SLEEP_SEC", 0, raising=False)


# --------------------------------------------------------------------------- #
# 小红书：search() 用搜索卡直落
# --------------------------------------------------------------------------- #


def _xhs_card(note_id="note1"):
    """搜索卡最小形状（字段名见 tools/basic_search_mode.py::xhs_card_to_note）。"""
    return {
        "id": note_id,
        "model_type": "note",
        "xsec_token": "tok",
        "note_card": {
            "display_title": "蛋白粉测评",
            "user": {"user_id": "u1", "nickname": "小红同学", "avatar": "http://a/1.jpg"},
            "interact_info": {
                "liked_count": "8.7万", "comment_count": "3",
                "shared_count": "1", "collected_count": "2",
            },
            "corner_tag_info": [{"type": "publish_time", "text": "07-28"}],
        },
    }


def test_xhs_search_basic_stores_without_detail(monkeypatch, basic_mode):
    from media_platform.xhs.core import XiaoHongShuCrawler
    import store.xhs as xhs_store

    class _FakeClient:
        async def get_note_by_keyword(self, keyword, search_id, page, sort):
            # rec_query/hot_query 是搜索建议卡，basic 分支必须过滤
            return {"has_more": True, "items": [_xhs_card(), {"id": "q", "model_type": "rec_query"}]}

    crawler = XiaoHongShuCrawler()
    crawler.xhs_client = _FakeClient()

    recorder = _Recorder()
    monkeypatch.setattr(xhs_store, "update_xhs_note", recorder)

    called = []

    async def fake_detail(**kwargs):
        called.append(kwargs)
        return None

    monkeypatch.setattr(crawler, "get_note_detail_async_task", fake_detail)

    async def fake_comments(*args, **kwargs):
        return None

    monkeypatch.setattr(crawler, "batch_get_note_comments", fake_comments)

    _run(crawler.search())

    assert called == [], "basic 模式下搜索不得发起详情请求"
    assert len(recorder.items) == 1, "rec_query 建议卡必须被过滤"
    note = recorder.items[0]
    assert note["note_id"] == "note1"
    assert note["user"]["nickname"] == "小红同学"
    assert note["title"] == "蛋白粉测评"


# --------------------------------------------------------------------------- #
# B站：search_by_keywords() 用搜索卡直落
# --------------------------------------------------------------------------- #


def _bili_card(aid=111):
    return {
        "aid": aid,
        "title": "蛋白粉<em class=\"keyword\">横评</em>",
        "author": "B站同学",
        "mid": 222,
        "pubdate": 1700000000,
        "like": 1, "review": 2, "favorites": 3, "play": 4,
        "pic": "//i0.hdslb.com/bfs/x.jpg",
    }


def test_bili_search_basic_stores_without_detail(monkeypatch, basic_mode):
    from media_platform.bilibili.core import BilibiliCrawler
    import store.bilibili as bili_store

    class _FakeClient:
        async def search_video_by_keyword(self, keyword, page, page_size, order,
                                          pubtime_begin_s, pubtime_end_s):
            return {"result": [_bili_card()]}

    crawler = BilibiliCrawler()
    crawler.bili_client = _FakeClient()

    recorder = _Recorder()
    monkeypatch.setattr(bili_store, "update_bilibili_video", recorder)

    called = []

    async def fake_task(**kwargs):
        called.append(kwargs)
        return None

    monkeypatch.setattr(crawler, "get_video_info_task", fake_task)

    async def fake_comments(*args, **kwargs):
        return None

    monkeypatch.setattr(crawler, "batch_get_video_comments", fake_comments)

    _run(crawler.search_by_keywords())

    assert called == [], "basic 模式下搜索不得发起 View 详情请求"
    assert len(recorder.items) == 1
    view = recorder.items[0]["View"]
    assert view["aid"] == 111
    assert view["owner"]["name"] == "B站同学"
    assert "<em" not in view["title"], "标题里的高亮标签必须被清理"
