# -*- coding: utf-8 -*-
"""Basic mode for creator feeds: no per-item detail requests.

Fetching a detail page for every post exists mainly to obtain a media download
URL, which this deployment does not want; it multiplies request volume and the
associated risk-control exposure. Measured on Kuaishou: 50 posts went from 137s
(50 detail requests) to 20s (0 detail requests).

These tests pin, per platform, that basic mode stores straight from the feed and
that the advanced tier still goes through the detail path.
"""
import asyncio
from typing import Dict, List

import pytest

import config
from tools import basic_search_mode


def _run(coro):
    return asyncio.run(coro)


class _Recorder:
    """Captures what the store received, standing in for the real backend."""

    def __init__(self):
        self.items: List[Dict] = []

    async def __call__(self, *args, **kwargs):
        self.items.append(kwargs.get("aweme_item") or (args[0] if args else kwargs))


@pytest.fixture
def basic_mode(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_SEARCH_BASIC_MODE", True, raising=False)
    monkeypatch.setattr(config, "MAX_CONCURRENCY_NUM", 1, raising=False)


@pytest.fixture
def advanced_mode(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_SEARCH_BASIC_MODE", False, raising=False)
    monkeypatch.setattr(config, "MAX_CONCURRENCY_NUM", 1, raising=False)


# --------------------------------------------------------------------------- #
# Kuaishou
# --------------------------------------------------------------------------- #


def _ks_feed_item(pid="p1"):
    return {
        "photo": {"id": pid, "caption": "t", "timestamp": 123, "likeCount": 7,
                  "viewCount": 9, "collectCount": 3},
        "author": {"id": "u", "name": "n"},
        "type": 1,
    }


def test_kuaishou_basic_stores_without_detail(monkeypatch, basic_mode):
    from media_platform.kuaishou.core import KuaishouCrawler
    import store.kuaishou as ks_store

    recorder = _Recorder()
    monkeypatch.setattr(ks_store, "update_kuaishou_video", recorder)

    crawler = KuaishouCrawler()
    called = []
    monkeypatch.setattr(
        crawler, "get_video_info_task",
        lambda *a, **k: called.append(a) or asyncio.sleep(0),
    )

    _run(crawler.fetch_creator_video_detail([_ks_feed_item("a"), _ks_feed_item("b")]))

    assert called == [], "basic mode must not request per-post details"
    assert len(recorder.items) == 2
    assert recorder.items[0]["photo"]["id"] == "a"


def test_kuaishou_advanced_still_uses_detail(monkeypatch, advanced_mode):
    from media_platform.kuaishou.core import KuaishouCrawler
    import store.kuaishou as ks_store

    monkeypatch.setattr(ks_store, "update_kuaishou_video", _Recorder())

    crawler = KuaishouCrawler()
    called = []

    async def fake_task(video_id, semaphore):
        called.append(video_id)
        return None

    monkeypatch.setattr(crawler, "get_video_info_task", fake_task)
    _run(crawler.fetch_creator_video_detail([_ks_feed_item("a")]))

    assert called == ["a"]


# --------------------------------------------------------------------------- #
# Douyin
# --------------------------------------------------------------------------- #


def test_douyin_basic_stores_without_detail(monkeypatch, basic_mode):
    from media_platform.douyin.core import DouYinCrawler
    import store.douyin as dy_store

    recorder = _Recorder()
    monkeypatch.setattr(dy_store, "update_douyin_aweme", recorder)

    crawler = DouYinCrawler()
    called = []

    async def fake_detail(aweme_id, semaphore):
        called.append(aweme_id)
        return None

    monkeypatch.setattr(crawler, "get_aweme_detail", fake_detail)

    _run(crawler.fetch_creator_video_detail([{"aweme_id": "x", "desc": "d"}]))

    assert called == []
    assert len(recorder.items) == 1


def test_douyin_advanced_still_uses_detail(monkeypatch, advanced_mode):
    from media_platform.douyin.core import DouYinCrawler
    import store.douyin as dy_store

    monkeypatch.setattr(dy_store, "update_douyin_aweme", _Recorder())

    crawler = DouYinCrawler()
    called = []

    async def fake_detail(aweme_id, semaphore):
        called.append(aweme_id)
        return None

    monkeypatch.setattr(crawler, "get_aweme_detail", fake_detail)
    _run(crawler.fetch_creator_video_detail([{"aweme_id": "x"}]))

    assert called == ["x"]


# --------------------------------------------------------------------------- #
# Bilibili vlist mapping
# --------------------------------------------------------------------------- #


def _bili_vlist_item():
    return {
        "aid": 116882300472696,
        "bvid": "BV11VMq6qEFA",
        "title": "「灵犀X2」会说话你就多说点！",
        "description": "desc",
        "created": 1783482583,
        "author": "稚晖君",
        "mid": 20259914,
        "play": 89760,
        "comment": 417,
        "video_review": 12,
        "pic": "//i1.hdslb.com/bfs/archive/x.jpg",
    }


def test_bili_vlist_mapping_keeps_link_fields():
    mapped = basic_search_mode.bili_vlist_item_to_video(_bili_vlist_item())
    view = mapped["View"]

    # the landing-page link is built from aid, which the feed always carries
    assert view["aid"] == 116882300472696
    assert view["title"].startswith("「灵犀X2」")
    assert view["pubdate"] == 1783482583
    assert view["owner"]["name"] == "稚晖君"
    assert view["stat"]["view"] == 89760
    assert view["stat"]["reply"] == 417


def test_bili_vlist_mapping_leaves_detail_only_stats_empty():
    """like/favorite/coin/share live in the detail response and are advanced-tier only."""
    stat = basic_search_mode.bili_vlist_item_to_video(_bili_vlist_item())["View"]["stat"]
    assert stat["like"] == ""
    assert stat["favorite"] == ""
    assert stat["coin"] == ""
    assert stat["share"] == ""


def test_bili_vlist_mapping_fixes_protocol_relative_cover():
    pic = basic_search_mode.bili_vlist_item_to_video(_bili_vlist_item())["View"]["pic"]
    assert pic.startswith("https://")


def test_bili_vlist_skips_invalid():
    assert basic_search_mode.bili_vlist_item_to_video({}) is None
    assert basic_search_mode.bili_vlist_to_videos([{}, {"aid": 0}]) == []


# --------------------------------------------------------------------------- #
# Xiaohongshu creator mapping
# --------------------------------------------------------------------------- #


def _xhs_creator_item():
    return {
        "note_id": "6a69d7d9000000000f004a67",
        "type": "video",
        "display_title": "扬州大学宿舍爆改自由度拉满了",
        "user": {"user_id": "u1", "nickname": "七七酱摸娱", "avatar": "http://a.jpg"},
        "interact_info": {"liked_count": "8.7万"},
        "xsec_token": "ABtoken",
    }


def test_xhs_creator_mapping_keeps_link_fields():
    note = basic_search_mode.xhs_creator_note_to_note(_xhs_creator_item())

    assert note["note_id"] == "6a69d7d9000000000f004a67"
    assert note["xsec_token"] == "ABtoken"  # required to build a usable note URL
    assert note["title"].startswith("扬州大学")
    assert note["user"]["nickname"] == "七七酱摸娱"


def test_xhs_creator_mapping_has_no_publish_time():
    """The creator feed carries no timestamp at all — not even the approximate corner
    tag the search feed has. Deriving one from note_id was tested and rejected:
    only 28% of 64 samples matched, worst case off by 17 hours."""
    note = basic_search_mode.xhs_creator_note_to_note(_xhs_creator_item())
    assert note["time"] == ""


def test_xhs_creator_mapping_keeps_formatted_like_count():
    note = basic_search_mode.xhs_creator_note_to_note(_xhs_creator_item())
    assert note["interact_info"]["liked_count"] == "8.7万"


def test_xhs_creator_mapping_skips_invalid():
    assert basic_search_mode.xhs_creator_note_to_note({}) is None


# --------------------------------------------------------------------------- #
# "Specified post" mode is out of scope for basic mode
# --------------------------------------------------------------------------- #


def test_specified_mode_still_fetches_detail_under_basic_mode(monkeypatch, basic_mode):
    """Basic mode removes *per-item* detail requests behind a list; it must not touch
    the specified-post mode, where the detail response IS the only data source."""
    from media_platform.douyin.core import DouYinCrawler
    import store.douyin as dy_store

    monkeypatch.setattr(
        config, "DY_SPECIFIED_ID_LIST",
        ["https://www.douyin.com/video/7525000000000000000"], raising=False,
    )
    monkeypatch.setattr(dy_store, "update_douyin_aweme", _Recorder())

    crawler = DouYinCrawler()
    fetched = []

    async def fake_detail(aweme_id, semaphore):
        fetched.append(aweme_id)
        return {"aweme_id": aweme_id}

    async def noop(*a, **k):
        return None

    monkeypatch.setattr(crawler, "get_aweme_detail", fake_detail)
    monkeypatch.setattr(crawler, "get_aweme_media", noop)
    monkeypatch.setattr(crawler, "batch_get_note_comments", noop)

    _run(crawler.get_specified_awemes())

    assert fetched == ["7525000000000000000"]


def test_media_download_stays_off_by_default():
    """Basic mode exists to avoid detail requests, not to enable media downloads —
    the download switch must remain off so no direct video URL is ever fetched."""
    assert config.ENABLE_GET_MEIDAS is False


# --------------------------------------------------------------------------- #
# Xiaohongshu / Bilibili core branches (mapping alone does not prove the request
# count; these drive the real core methods)
# --------------------------------------------------------------------------- #


def test_xhs_basic_stores_without_detail(monkeypatch, basic_mode):
    from media_platform.xhs.core import XiaoHongShuCrawler
    import store.xhs as xhs_store

    recorder = _Recorder()
    monkeypatch.setattr(xhs_store, "update_xhs_note", recorder)

    crawler = XiaoHongShuCrawler()
    called = []

    async def fake_task(**kwargs):
        called.append(kwargs.get("note_id"))
        return None

    monkeypatch.setattr(crawler, "get_note_detail_async_task", fake_task)
    _run(crawler.fetch_creator_notes_detail([_xhs_creator_item()]))

    assert called == []
    assert len(recorder.items) == 1
    assert recorder.items[0]["note_id"] == "6a69d7d9000000000f004a67"


def test_xhs_advanced_still_uses_detail(monkeypatch, advanced_mode):
    from media_platform.xhs.core import XiaoHongShuCrawler
    import store.xhs as xhs_store

    monkeypatch.setattr(xhs_store, "update_xhs_note", _Recorder())

    crawler = XiaoHongShuCrawler()
    called = []

    async def fake_task(**kwargs):
        called.append(kwargs.get("note_id"))
        return None

    monkeypatch.setattr(crawler, "get_note_detail_async_task", fake_task)
    _run(crawler.fetch_creator_notes_detail([_xhs_creator_item()]))

    assert called == ["6a69d7d9000000000f004a67"]


class _FakeBiliClient:
    """Serves one page of the creator feed, then reports the list exhausted."""

    def __init__(self, vlist):
        self._vlist = vlist

    async def get_creator_videos(self, creator_id, pn, ps):
        return {"list": {"vlist": self._vlist}, "page": {"count": len(self._vlist)}}


def test_bili_basic_creator_stores_without_detail(monkeypatch, basic_mode):
    from media_platform.bilibili.core import BilibiliCrawler
    import store.bilibili as bili_store

    recorder = _Recorder()
    monkeypatch.setattr(bili_store, "update_bilibili_video", recorder)

    crawler = BilibiliCrawler()
    crawler.bili_client = _FakeBiliClient([_bili_vlist_item()])
    detail_calls = []

    async def fake_specified(video_url_list):
        detail_calls.append(video_url_list)

    async def fake_comments(video_id_list):
        return None

    monkeypatch.setattr(crawler, "get_specified_videos", fake_specified)
    monkeypatch.setattr(crawler, "batch_get_video_comments", fake_comments)

    _run(crawler.get_creator_videos(20259914))

    assert detail_calls == [], "basic mode must not route the feed through the detail path"
    assert len(recorder.items) == 1
    assert recorder.items[0]["View"]["aid"] == 116882300472696


def test_bili_advanced_creator_still_uses_detail(monkeypatch, advanced_mode):
    """Advanced tier keeps the upstream path: only bvid is taken from the feed and every
    video is re-fetched through get_specified_videos."""
    from media_platform.bilibili.core import BilibiliCrawler
    import store.bilibili as bili_store

    recorder = _Recorder()
    monkeypatch.setattr(bili_store, "update_bilibili_video", recorder)

    crawler = BilibiliCrawler()
    crawler.bili_client = _FakeBiliClient([_bili_vlist_item()])
    detail_calls = []

    async def fake_specified(video_url_list):
        detail_calls.append(video_url_list)

    monkeypatch.setattr(crawler, "get_specified_videos", fake_specified)
    _run(crawler.get_creator_videos(20259914))

    assert detail_calls == [["BV11VMq6qEFA"]]
    assert recorder.items == [], "advanced tier stores from the detail response, not the feed"


def test_bili_basic_creator_still_drives_comments(monkeypatch, basic_mode):
    """Bilibili is the only platform that hangs comment collection off the detail path.
    If the basic branch does not drive it explicitly, turning the field tier down would
    silently turn comment crawling off with it."""
    from media_platform.bilibili.core import BilibiliCrawler
    import store.bilibili as bili_store

    monkeypatch.setattr(bili_store, "update_bilibili_video", _Recorder())

    crawler = BilibiliCrawler()
    crawler.bili_client = _FakeBiliClient([_bili_vlist_item()])
    comment_ids = []

    async def fake_specified(video_url_list):
        return None

    async def fake_comments(video_id_list):
        comment_ids.extend(video_id_list)

    monkeypatch.setattr(crawler, "get_specified_videos", fake_specified)
    monkeypatch.setattr(crawler, "batch_get_video_comments", fake_comments)

    _run(crawler.get_creator_videos(20259914))

    assert comment_ids == [116882300472696]


# --------------------------------------------------------------------------- #
# Stored payload: no media direct links, and Kuaishou's list-only favourite count
# --------------------------------------------------------------------------- #


def _dy_feed_item():
    """Trimmed real creator-feed item — the douyin list embeds playable URLs, so
    skipping the detail request is not by itself enough to keep them out."""
    return {
        "aweme_id": "7530000000000000000",
        "desc": "d",
        "create_time": 1783482583,
        "author": {"uid": "u", "nickname": "n"},
        "statistics": {"digg_count": 84006, "collect_count": 12, "comment_count": 3,
                       "share_count": 4},
        "video": {
            # real payloads list several CDN mirrors; the extractor requires >= 2 and
            # takes the last one
            "play_addr": {"url_list": [
                "https://v3-web.douyinvod.com/play/?video_id=v02",
                "https://www.douyin.com/aweme/v1/play/?video_id=v02",
            ]},
            "cover": {"url_list": ["https://p3.douyinpic.com/cover.jpeg"]},
        },
        "music": {"play_url": {"uri": "https://sf.douyinstatic.com/obj/ies-music/1.mp3"}},
    }


def _store_douyin(monkeypatch, item):
    import store.douyin as dy_store

    stored = {}

    class _Store:
        async def store_content(self, content_item):
            stored.update(content_item)

    monkeypatch.setattr(dy_store.DouyinStoreFactory, "create_store", staticmethod(lambda: _Store()))
    _run(dy_store.update_douyin_aweme(item))
    return stored


@pytest.mark.parametrize("field_tier", ["basic", "advanced"])
def test_douyin_drops_media_direct_links_in_every_mode(monkeypatch, field_tier):
    """The download columns are tied to the downloader switch, not to the field tier.

    The requirement is "no media direct links, in search, creator or specified alike",
    and the specified-post mode is always advanced — tying this to the tier would have
    let the links back in through exactly the mode that fetches the richest payload.
    """
    monkeypatch.setattr(config, "ENABLE_GET_MEIDAS", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_SEARCH_BASIC_MODE", field_tier == "basic", raising=False)

    stored = _store_douyin(monkeypatch, _dy_feed_item())

    assert stored["video_download_url"] == ""
    assert stored["music_download_url"] == ""
    assert stored["note_download_url"] == ""
    # the landing page is the thing we actually want, and it must survive
    assert stored["aweme_url"] == "https://www.douyin.com/video/7530000000000000000"
    assert stored["liked_count"] == "84006"


def test_douyin_keeps_media_urls_when_downloading_is_on(monkeypatch):
    """Upstream behaviour is preserved for anyone who actually turns downloads on."""
    monkeypatch.setattr(config, "ENABLE_GET_MEIDAS", True, raising=False)
    stored = _store_douyin(monkeypatch, _dy_feed_item())
    assert stored["video_download_url"].startswith("https://")


def _store_kuaishou(monkeypatch, item):
    import store.kuaishou as ks_store

    stored = {}

    class _Store:
        async def store_content(self, content_item):
            stored.update(content_item)

    monkeypatch.setattr(ks_store.KuaishouStoreFactory, "create_store", staticmethod(lambda: _Store()))
    _run(ks_store.update_kuaishou_video(item))
    return stored


def _store_xhs(monkeypatch, note):
    import store.xhs as xhs_store

    stored = {}

    class _Store:
        async def store_content(self, content_item):
            stored.update(content_item)

    monkeypatch.setattr(xhs_store.XhsStoreFactory, "create_store", staticmethod(lambda: _Store()))
    _run(xhs_store.update_xhs_note(note))
    return stored


@pytest.mark.parametrize("field_tier", ["basic", "advanced"])
def test_kuaishou_drops_play_url_in_every_mode(monkeypatch, field_tier):
    monkeypatch.setattr(config, "ENABLE_GET_MEIDAS", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_SEARCH_BASIC_MODE", field_tier == "basic", raising=False)

    item = _ks_feed_item("k1")
    item["photo"]["photoUrl"] = "https://v.kuaishou.com/play.mp4"
    item["photo"]["coverUrl"] = "https://p.kuaishou.com/cover.jpg"
    stored = _store_kuaishou(monkeypatch, item)

    assert stored["video_play_url"] == ""
    # landing page and thumbnail survive — they are not media downloads
    assert stored["video_url"] == "https://www.kuaishou.com/short-video/k1"
    assert stored["video_cover_url"] == "https://p.kuaishou.com/cover.jpg"


def test_kuaishou_keeps_play_url_when_downloading_is_on(monkeypatch):
    monkeypatch.setattr(config, "ENABLE_GET_MEIDAS", True, raising=False)
    item = _ks_feed_item("k1")
    item["photo"]["photoUrl"] = "https://v.kuaishou.com/play.mp4"
    assert _store_kuaishou(monkeypatch, item)["video_play_url"].endswith(".mp4")


@pytest.mark.parametrize("field_tier", ["basic", "advanced"])
def test_xhs_drops_media_urls_in_every_mode(monkeypatch, field_tier):
    monkeypatch.setattr(config, "ENABLE_GET_MEIDAS", False, raising=False)
    monkeypatch.setattr(config, "ENABLE_SEARCH_BASIC_MODE", field_tier == "basic", raising=False)

    note = {
        "note_id": "n1", "type": "video", "title": "t", "desc": "d", "time": 1,
        "user": {"user_id": "u", "nickname": "nick"},
        "interact_info": {"liked_count": "1"},
        "image_list": [{"url_default": "https://sns.xhscdn.com/full.jpg"}],
        "video": {"media": {"stream": {"h264": [{"master_url": "https://sns.xhscdn.com/v.mp4"}]}}},
        "xsec_token": "tok",
    }
    stored = _store_xhs(monkeypatch, note)

    assert stored["video_url"] == ""
    assert stored["image_list"] == ""
    # the landing page is the whole point of collecting — it must survive
    assert stored["note_url"].startswith("https://www.xiaohongshu.com/explore/n1")


def test_stored_payloads_match_the_orm_columns(monkeypatch):
    """The DB / SQLite stores do `Model(**content_item)`, so any key a mapping invents
    that the table lacks becomes a TypeError at insert time — completely invisible to the
    JSONL backend this project actually runs on.

    Adding `collected_count` to the kuaishou mapping broke exactly this. Rather than
    re-asserting that one field, drive the real store functions and check every key they
    emit against the real table, so the next mapping edit is caught the same way.
    """
    from database.models import KuaishouVideo, DouyinAweme, XhsNote

    monkeypatch.setattr(config, "ENABLE_GET_MEIDAS", False, raising=False)
    cases = [
        (KuaishouVideo, _store_kuaishou(monkeypatch, _ks_feed_item("k1"))),
        (DouyinAweme, _store_douyin(monkeypatch, _dy_feed_item())),
        (XhsNote, _store_xhs(monkeypatch, {
            "note_id": "n1", "type": "normal", "title": "t", "desc": "d", "time": 1,
            "user": {"user_id": "u", "nickname": "nick"},
            "interact_info": {"liked_count": "1"}, "xsec_token": "tok",
        })),
    ]
    for model, payload in cases:
        columns = {c.name for c in model.__table__.columns}
        extra = set(payload) - columns
        assert not extra, f"{model.__name__} 落盘了表里没有的列：{extra}"
        model(**payload)  # must not raise
