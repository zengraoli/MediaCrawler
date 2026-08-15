# -*- coding: utf-8 -*-
"""Tests for the signed Kuaishou creator feed (REST ``/rest/v/profile/feed``).

The platform rejects the old GraphQL ``visionProfilePhotoList`` operation with
``result=50``, and signing the GraphQL endpoint does not help — only the REST
endpoint accepts the ``__NS_hxfalcon`` signature.

Unlike the keyword search, this endpoint needs no session id: its cursor is
self-contained and consecutive pages do not overlap.

No network access: the HTTP client is replaced with a stub.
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


def _make_client(monkeypatch, responses):
    """responses: a single payload or a list consumed one per request."""
    if not isinstance(responses, list):
        responses = [responses]
    queue = list(responses)
    captured = []

    class _FakeAsyncClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def request(self, method, url, **kwargs):
            captured.append(
                {
                    "url": url,
                    "params": kwargs.get("params"),
                    "data": kwargs.get("data"),
                    "headers": kwargs.get("headers"),
                }
            )
            payload = queue.pop(0) if queue else {"result": 1, "feeds": [], "pcursor": "no_more"}
            return _FakeResponse(payload)

    # 不要 patch asyncio.sleep：ks_client_mod.asyncio 就是全局模块，替换成调用自身的
    # lambda 会无限递归。测试统一传 crawl_interval=0，sleep(0) 本就是瞬时的。
    monkeypatch.setattr(ks_client_mod, "make_async_client", lambda **kw: _FakeAsyncClient())

    client = ks_client_mod.KuaiShouClient(
        headers={"Cookie": "kwfv1=TESTVALUE", "User-Agent": "ua"},
        playwright_page=None,
        cookie_dict={},
    )
    return client, captured


def _run(coro):
    return asyncio.run(coro)


def _page(ids, pcursor):
    return {
        "result": 1,
        "pcursor": pcursor,
        "feeds": [
            {"photo": {"id": i, "caption": "c", "likeCount": 1, "viewCount": 2},
             "author": {"id": "u", "name": "n"}}
            for i in ids
        ],
    }


# --------------------------------------------------------------------------- #
# request shape
# --------------------------------------------------------------------------- #


def test_creator_request_body_shape(monkeypatch):
    client, captured = _make_client(monkeypatch, _page(["a"], "no_more"))

    _run(client.get_video_by_creator_v2(user_id="3xabc"))

    assert captured[0]["url"].endswith("/rest/v/profile/feed")
    body = json.loads(captured[0]["data"])
    assert body == {"user_id": "3xabc", "pcursor": "", "page": "profile"}


def test_creator_request_is_signed(monkeypatch):
    client, captured = _make_client(monkeypatch, _page(["a"], "no_more"))

    _run(client.get_video_by_creator_v2(user_id="3xabc"))

    assert "__NS_hxfalcon" in captured[0]["params"]
    assert captured[0]["params"]["caver"] == "2"
    assert captured[0]["headers"]["kww"] == "TESTVALUE"


# --------------------------------------------------------------------------- #
# pagination
# --------------------------------------------------------------------------- #


def test_pagination_advances_with_cursor(monkeypatch):
    client, captured = _make_client(
        monkeypatch,
        [_page(["a", "b"], "cursor-1"), _page(["c", "d"], "no_more")],
    )

    result = _run(client.get_all_videos_by_creator(user_id="u", crawl_interval=0))

    assert len(result) == 4
    assert json.loads(captured[0]["data"])["pcursor"] == ""
    assert json.loads(captured[1]["data"])["pcursor"] == "cursor-1"


def test_stops_on_no_more(monkeypatch):
    client, captured = _make_client(monkeypatch, [_page(["a"], "no_more"), _page(["b"], "x")])

    result = _run(client.get_all_videos_by_creator(user_id="u", crawl_interval=0))

    assert len(result) == 1
    assert len(captured) == 1  # the second page is never requested


def test_stops_on_empty_cursor(monkeypatch):
    client, captured = _make_client(monkeypatch, [_page(["a"], ""), _page(["b"], "x")])

    result = _run(client.get_all_videos_by_creator(user_id="u", crawl_interval=0))

    assert len(result) == 1
    assert len(captured) == 1


def test_stops_on_empty_feed(monkeypatch):
    client, captured = _make_client(monkeypatch, [_page([], "cursor-1"), _page(["b"], "x")])

    result = _run(client.get_all_videos_by_creator(user_id="u", crawl_interval=0))

    assert result == []
    assert len(captured) == 1


# --------------------------------------------------------------------------- #
# max_count guard
# --------------------------------------------------------------------------- #


def test_max_count_stops_paging(monkeypatch):
    """Without a cap a creator with hundreds of posts would be crawled in full."""
    pages = [_page([f"p{i}"], f"cursor-{i}") for i in range(10)]
    client, captured = _make_client(monkeypatch, pages)

    result = _run(client.get_all_videos_by_creator(user_id="u", crawl_interval=0, max_count=3))

    assert len(result) == 3
    assert len(captured) == 3  # stopped as soon as the cap was reached


def test_max_count_is_a_hard_cap_not_a_page_boundary(monkeypatch):
    """Regression: the cap used to be checked *after* extending, so a whole page slipped
    through — 20 posts per page with max_count=25 yielded 40.

    That is not just extra rows on disk: in the advanced field tier every extra post costs
    a detail request, and they all flow into the caller's comment batch too. The earlier
    tests hid this by building pages of a single item.
    """
    pages = [
        _page([f"a{i}" for i in range(20)], "cursor-1"),
        _page([f"b{i}" for i in range(20)], "no_more"),
    ]
    client, captured = _make_client(monkeypatch, pages)
    batches = []

    async def callback(videos):
        batches.append(len(videos))

    result = _run(client.get_all_videos_by_creator(
        user_id="u", crawl_interval=0, callback=callback, max_count=25,
    ))

    assert len(result) == 25
    # the second page must be trimmed to the remaining quota before the callback sees it,
    # otherwise the store (and the detail/comment work behind it) gets 40 items
    assert batches == [20, 5]
    assert len(captured) == 2  # two pages genuinely needed; no third request


def test_max_count_smaller_than_one_page(monkeypatch):
    """MediaCrawler's own default is 15 while a page holds 20 — the very first page
    overshoots unless it is trimmed."""
    client, captured = _make_client(monkeypatch, [_page([f"a{i}" for i in range(20)], "cursor-1")])
    batches = []

    async def callback(videos):
        batches.append([v["photo"]["id"] for v in videos])

    result = _run(client.get_all_videos_by_creator(
        user_id="u", crawl_interval=0, callback=callback, max_count=5,
    ))

    assert len(result) == 5
    assert batches == [["a0", "a1", "a2", "a3", "a4"]]
    assert len(captured) == 1


def test_no_max_count_keeps_previous_behaviour(monkeypatch):
    client, _ = _make_client(
        monkeypatch, [_page(["a"], "c1"), _page(["b"], "c2"), _page(["c"], "no_more")]
    )

    result = _run(client.get_all_videos_by_creator(user_id="u", crawl_interval=0))

    assert len(result) == 3


def test_callback_receives_each_page(monkeypatch):
    client, _ = _make_client(monkeypatch, [_page(["a", "b"], "c1"), _page(["c"], "no_more")])
    seen = []

    async def callback(videos):
        seen.append([v["photo"]["id"] for v in videos])

    _run(client.get_all_videos_by_creator(user_id="u", crawl_interval=0, callback=callback))

    assert seen == [["a", "b"], ["c"]]


# --------------------------------------------------------------------------- #
# error classification (shared with the search migration)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "payload,expected",
    [
        ({"result": 50, "error_msg": "签名验证失败"}, "signature rejected"),
        ({"result": 109, "error_msg": "登录失效"}, "login state is invalid"),
        ({"result": 777, "error_msg": "x"}, "result=777"),
    ],
)
def test_error_classification(monkeypatch, payload, expected):
    client, _ = _make_client(monkeypatch, payload)

    with pytest.raises(DataFetchError) as excinfo:
        _run(client.get_video_by_creator_v2(user_id="u"))
    assert expected in str(excinfo.value)


def test_old_graphql_method_is_kept():
    """The GraphQL path stays available so we can switch back if the platform flips."""
    assert hasattr(ks_client_mod.KuaiShouClient, "get_video_by_creater")
    assert hasattr(ks_client_mod.KuaiShouClient, "get_creator_profile")


# --------------------------------------------------------------------------- #
# creator profile unwrapping
# --------------------------------------------------------------------------- #


def test_creator_info_unwraps_vision_profile(monkeypatch):
    """Regression: ``get_creator_profile`` returns the GraphQL ``data`` object,
    so ``userProfile`` sits one level deeper. Reading it off the top level always
    returned None and creator profiles were silently never stored."""
    client, _ = _make_client(monkeypatch, {})

    async def fake_profile(user_id):
        return {
            "visionProfile": {
                "result": 1,
                "userProfile": {
                    "profile": {"user_name": "someone"},
                    "ownerCount": {"fan": "1.1万", "follow": 1, "photo_public": 56},
                },
            }
        }

    monkeypatch.setattr(client, "get_creator_profile", fake_profile)

    info = _run(client.get_creator_info("3xabc"))

    assert info is not None, "userProfile must be unwrapped from data.visionProfile"
    assert info["profile"]["user_name"] == "someone"
    assert info["ownerCount"]["fan"] == "1.1万"


def test_creator_info_returns_none_when_absent(monkeypatch):
    client, _ = _make_client(monkeypatch, {})

    async def fake_profile(user_id):
        return {"visionProfile": {"result": 1}}

    monkeypatch.setattr(client, "get_creator_profile", fake_profile)

    assert _run(client.get_creator_info("3xabc")) is None


# --------------------------------------------------------------------------- #
# run-level budget across multiple creators
# --------------------------------------------------------------------------- #


def test_budget_is_shared_across_creators(monkeypatch):
    """Regression: CRAWLER_MAX_NOTES_COUNT is a *run* budget, not a per-creator one.

    Passing the full cap to every creator meant two creators with a cap of 25 could yield
    50 — and in the advanced field tier every surplus post costs a detail request. The
    panel watchdog only polls once a second, so it cannot prevent the overshoot, only
    notice it afterwards.
    """
    import config
    from media_platform.kuaishou.core import KuaishouCrawler

    monkeypatch.setattr(config, "CRAWLER_MAX_NOTES_COUNT", 25, raising=False)
    monkeypatch.setattr(config, "CRAWLER_MAX_SLEEP_SEC", 0, raising=False)
    monkeypatch.setattr(config, "KS_CREATOR_ID_LIST", ["u_a", "u_b", "u_c"], raising=False)
    monkeypatch.setattr(config, "ENABLE_GET_COMMENTS", False, raising=False)

    crawler = KuaishouCrawler()
    asked = []          # max_count each creator was given
    served = {"u_a": 10, "u_b": 20, "u_c": 40}
    stored = []

    class _FakeClient:
        async def get_creator_info(self, user_id):
            return None

        async def get_all_videos_by_creator(self, user_id, crawl_interval, callback, max_count):
            asked.append((user_id, max_count))
            if max_count is not None and max_count <= 0:
                return []
            videos = [{"photo": {"id": f"{user_id}-{i}"}} for i in range(served[user_id])]
            videos = videos[:max_count] if max_count is not None else videos
            await callback(videos)
            return videos

    crawler.ks_client = _FakeClient()

    async def fake_fetch(video_list):
        stored.extend(video_list)

    async def fake_comments(video_id_list):
        return None

    monkeypatch.setattr(crawler, "fetch_creator_video_detail", fake_fetch)
    monkeypatch.setattr(crawler, "batch_get_video_comments", fake_comments)

    _run(crawler.get_creators_and_videos())

    # Quota carried forward: A gets the full 25 but only has 10, so B gets 15 and is
    # trimmed to it. That exhausts the budget, so C is skipped *before* the loop body —
    # no page fetch, not even a profile lookup.
    assert asked == [("u_a", 25), ("u_b", 15)]
    assert len(stored) == 25, "the run total must not exceed the budget"


def test_non_positive_budget_spends_no_request(monkeypatch):
    """With the quota exhausted, the next creator must not cost a page fetch."""
    client, captured = _make_client(monkeypatch, [_page(["a"], "no_more")])

    result = _run(client.get_all_videos_by_creator(user_id="u", crawl_interval=0, max_count=0))

    assert result == []
    assert captured == []
