# -*- coding: utf-8 -*-
"""七平台 store 层不得回流脱敏（todolist3-25 §5 不变量 1/2、§10 用例 5）。

上游 9f4f8bf（教学版）曾在 store/model 层打码昵称、哈希 user_id；本仓库以 revert
方式摘除。这些测试喂入含原文 user_id / nickname / avatar / ip_location 的数据，
断言落盘 dict 原样保留——将来任何一次升级或补丁重放把脱敏改回来，这里立刻红。

No I/O: each platform's store factory is replaced with a capturing fake.
"""
import asyncio
from typing import Dict, List

import pytest


def _run(coro):
    return asyncio.run(coro)


def _capture(monkeypatch, module, factory_name):
    saved: List[Dict] = []

    class _FakeStore:
        async def store_content(self, content_item, **kwargs):
            saved.append(content_item)

        async def store_comment(self, comment_item, **kwargs):
            saved.append(comment_item)

        async def store_creator(self, creator, **kwargs):
            saved.append(creator)

    monkeypatch.setattr(
        getattr(module, factory_name), "create_store", staticmethod(lambda: _FakeStore())
    )
    return saved


def _assert_no_masking(d: Dict, label: str):
    """统一兜底：任何字符串值都不得带打码星号，不得出现哈希列。"""
    assert "creator_hash" not in d, f"[{label}] 出现 creator_hash"
    for k, v in d.items():
        if isinstance(v, str):
            assert "***" not in v, f"[{label}] {k} 含打码值: {v}"


# --------------------------------------------------------------------------- #
# 小红书
# --------------------------------------------------------------------------- #


def test_xhs_note_keeps_raw_user_fields(monkeypatch):
    import store.xhs as xs

    saved = _capture(monkeypatch, xs, "XhsStoreFactory")
    _run(xs.update_xhs_note({
        "note_id": "n1", "type": "normal", "title": "t", "desc": "d",
        "time": 1, "last_update_time": 0,
        "user": {"user_id": "u123", "nickname": "小红同学", "avatar": "http://x/a.jpg"},
        "ip_location": "上海",
    }))
    item = saved[0]
    assert item["user_id"] == "u123"
    assert item["nickname"] == "小红同学"
    assert item["avatar"] == "http://x/a.jpg"
    assert item["ip_location"] == "上海"
    _assert_no_masking(item, "xhs note")


def test_xhs_comment_keeps_raw_user_fields(monkeypatch):
    import store.xhs as xs

    saved = _capture(monkeypatch, xs, "XhsStoreFactory")
    _run(xs.update_xhs_note_comment("n1", {
        "id": "c1", "create_time": 1, "content": "hi", "ip_location": "北京",
        "user_info": {"user_id": "u456", "nickname": "评论同学", "image": "http://x/b.jpg"},
        "pictures": [], "target_comment": {},
    }))
    item = saved[0]
    assert item["user_id"] == "u456"
    assert item["nickname"] == "评论同学"
    assert item["avatar"] == "http://x/b.jpg"
    assert item["ip_location"] == "北京"
    _assert_no_masking(item, "xhs comment")


# --------------------------------------------------------------------------- #
# 抖音
# --------------------------------------------------------------------------- #


def test_douyin_aweme_keeps_raw_user_fields(monkeypatch):
    import store.douyin as dy

    saved = _capture(monkeypatch, dy, "DouyinStoreFactory")
    _run(dy.update_douyin_aweme({
        "aweme_id": "a1", "aweme_type": 0, "desc": "t", "create_time": 1,
        "author": {
            "uid": "u1", "sec_uid": "s1", "short_id": "sh", "unique_id": "uniq",
            "signature": "sig", "nickname": "抖音同学",
            "avatar_thumb": {"url_list": ["http://x/a.jpg"]},
        },
        "ip_label": "广东",
        "statistics": {},
    }))
    item = saved[0]
    assert item["user_id"] == "u1"
    assert item["nickname"] == "抖音同学"
    assert item["avatar"] == "http://x/a.jpg"
    assert item["ip_location"] == "广东"
    _assert_no_masking(item, "douyin aweme")


def test_douyin_creator_keeps_raw_user_fields(monkeypatch):
    import store.douyin as dy

    saved = _capture(monkeypatch, dy, "DouyinStoreFactory")
    _run(dy.save_creator("u1", {
        "user": {
            "nickname": "抖音作者", "gender": 1, "signature": "bio",
            "ip_location": "浙江",
            "avatar_300x300": {"uri": "img/xyz"},
            "following_count": 3, "max_follower_count": 9, "total_favorited": 99,
            "aweme_count": 7,
        },
    }))
    item = saved[0]
    assert item["user_id"] == "u1"
    assert item["nickname"] == "抖音作者"
    assert item["ip_location"] == "浙江"
    assert "img/xyz" in item["avatar"]
    _assert_no_masking(item, "douyin creator")


# --------------------------------------------------------------------------- #
# 快手（save_creator 是 §5 不变量 2 的关键路径）
# --------------------------------------------------------------------------- #


def test_kuaishou_video_keeps_raw_user_fields(monkeypatch):
    import store.kuaishou as ks

    saved = _capture(monkeypatch, ks, "KuaishouStoreFactory")
    _run(ks.update_kuaishou_video({
        "photo": {"id": "p1", "caption": "t", "timestamp": 1,
                  "likeCount": 5, "viewCount": 6},
        "author": {"id": "u1", "name": "快手同学", "headerUrl": "http://x/h.jpg"},
    }))
    item = saved[0]
    assert item["user_id"] == "u1"
    assert item["nickname"] == "快手同学"
    assert item["avatar"] == "http://x/h.jpg"
    _assert_no_masking(item, "kuaishou video")


def test_kuaishou_save_creator_still_persists(monkeypatch):
    """§5 不变量 2：save_creator 不得变回空实现/只打日志。"""
    import store.kuaishou as ks

    saved = _capture(monkeypatch, ks, "KuaishouStoreFactory")
    _run(ks.save_creator("u1", {
        "profile": {"user_name": "快手作者", "headurl": "http://x/h2.jpg",
                    "user_text": "bio", "gender": "F"},
        "ownerCount": {"fan": "1.1万", "follow": 5, "photo_public": 20},
    }))
    assert len(saved) == 1, "save_creator 必须真实落库（creators jsonl 的来源）"
    item = saved[0]
    assert item["user_id"] == "u1"
    assert item["nickname"] == "快手作者"
    assert item["avatar"] == "http://x/h2.jpg"
    _assert_no_masking(item, "kuaishou creator")


# --------------------------------------------------------------------------- #
# 微博
# --------------------------------------------------------------------------- #


def test_weibo_note_keeps_raw_user_fields(monkeypatch):
    import store.weibo as wb

    saved = _capture(monkeypatch, wb, "WeibostoreFactory")
    _run(wb.update_weibo_note({
        "mblog": {
            "id": "w1", "text": "t", "created_at": "Wed Jan 01 08:00:00 +0800 2025",
            "region_name": "发布于 上海",
            "user": {"id": 12345, "screen_name": "微博同学",
                     "profile_image_url": "http://x/p.jpg", "gender": "f"},
        },
    }))
    item = saved[0]
    assert item["user_id"] == "12345"
    assert item["nickname"] == "微博同学"
    assert item["avatar"] == "http://x/p.jpg"
    assert item["ip_location"] == "上海"
    _assert_no_masking(item, "weibo note")


def test_weibo_comment_keeps_raw_user_fields(monkeypatch):
    import store.weibo as wb

    saved = _capture(monkeypatch, wb, "WeibostoreFactory")
    _run(wb.update_weibo_note_comment("w1", {
        "id": "c1", "created_at": "Wed Jan 01 08:00:00 +0800 2025",
        "text": "hi", "source": "来自上海",
        "user": {"id": 67890, "screen_name": "评论同学",
                 "profile_image_url": "http://x/q.jpg"},
    }))
    item = saved[0]
    assert item["user_id"] == "67890"
    assert item["nickname"] == "评论同学"
    _assert_no_masking(item, "weibo comment")


# --------------------------------------------------------------------------- #
# B站
# --------------------------------------------------------------------------- #


def test_bilibili_video_keeps_raw_user_fields(monkeypatch):
    import store.bilibili as bili

    saved = _capture(monkeypatch, bili, "BiliStoreFactory")
    _run(bili.update_bilibili_video({
        "View": {
            "aid": 111, "title": "t", "desc": "d", "pubdate": 1,
            "owner": {"mid": 222, "name": "B站同学", "face": "http://x/f.jpg"},
            "stat": {"like": 1, "dislike": 0, "view": 9},
        },
    }))
    item = saved[0]
    assert item["user_id"] == "222"
    assert item["nickname"] == "B站同学"
    assert item["avatar"] == "http://x/f.jpg"
    _assert_no_masking(item, "bilibili video")


# --------------------------------------------------------------------------- #
# 贴吧 / 知乎（用户信息在 model 层，脱敏若回流会发生在 m_*.py）
# --------------------------------------------------------------------------- #


def test_tieba_note_keeps_raw_user_fields(monkeypatch):
    from model.m_baidu_tieba import TiebaNote
    import store.tieba as tb

    saved = _capture(monkeypatch, tb, "TieBaStoreFactory")
    note = TiebaNote(
        note_id="t1", title="t", note_url="http://tieba/t1",
        tieba_name="吧", tieba_link="http://tieba/b",
        user_nickname="贴吧同学", user_avatar="http://x/t.jpg", ip_location="四川",
    )
    _run(tb.update_tieba_note(note))
    item = saved[0]
    if not isinstance(item, dict):
        item = item.model_dump()
    assert item["user_nickname"] == "贴吧同学"
    assert item["user_avatar"] == "http://x/t.jpg"
    assert item["ip_location"] == "四川"
    _assert_no_masking(item, "tieba note")


def test_zhihu_content_keeps_raw_user_fields(monkeypatch):
    from model.m_zhihu import ZhihuContent
    import store.zhihu as zh

    saved = _capture(monkeypatch, zh, "ZhihuStoreFactory")
    content = ZhihuContent(
        content_id="z1", content_type="answer", title="t",
        user_id="u1", user_nickname="知乎同学", user_avatar="http://x/z.jpg",
    )
    _run(zh.update_zhihu_content(content))
    item = saved[0]
    if not isinstance(item, dict):
        item = item.model_dump()
    assert item["user_id"] == "u1"
    assert item["user_nickname"] == "知乎同学"
    assert item["user_avatar"] == "http://x/z.jpg"
    _assert_no_masking(item, "zhihu content")
