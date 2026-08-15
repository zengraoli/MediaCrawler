# -*- coding: utf-8 -*-
"""基础模式（免详情）搜索卡 → 落盘结构映射。

【本文件由 agent-scraping 项目补丁新增，非 MediaCrawler 上游文件】
见 agent-scraping/docs/todolists/active/todolist3-17.md；基于上游 commit c9a111b。

背景：xhs / bili 的关键词搜索里，上游对每条结果都会再发一次详情请求（xhs 逐条 note detail、
bili 逐条 View），一页 20 条 = 21 次请求。但实证（2026-07-28 spike）表明，两平台的**搜索卡
本身**就带有标题、作者、链接、发布时间与互动数——只有正文（两平台）与分享数（bili）需要详情。

因此本文件提供「搜索卡 → 上游 store 期望结构」的映射，让开启 ENABLE_SEARCH_BASIC_MODE 时
可以跳过逐条详情，请求量降到每页 1 次。映射后的 dict 直接喂给上游原有的 store 函数，
故 store 层零改动。

补丁面积刻意收在这里：两个 core.py 各只加 1 个 import + 1 个 if 分支，上游更新时易于重放。
"""
import html
import re
from typing import Dict, List, Optional

# 搜索卡标题里的关键词高亮标签：<em class="keyword">蛋白粉</em>
_EM_TAG_RE = re.compile(r"</?em[^>]*>", re.IGNORECASE)


def _clean_title(raw: Optional[str]) -> str:
    """去掉搜索卡标题里的高亮标签并反转义 HTML 实体。"""
    if not raw:
        return ""
    return html.unescape(_EM_TAG_RE.sub("", raw)).strip()


def xhs_card_to_note(post_item: Dict) -> Optional[Dict]:
    """小红书搜索卡 → update_xhs_note() 期望的 note 结构。无 id / note_card 视为无效返回 None。

    与详情结构的差异（基础模式的已知取舍）：
    - desc（正文）为空：搜索卡只有 display_title，正文只有详情接口才给。
    - time 存**展示级日期文本**（如 "07-12" / "2025-12-06" / "5天前"），不是毫秒时间戳——
      搜索卡的 corner_tag_info 只给这个。控制面按文本解析成近似时间（见 media_results）。
    - image_list / tag_list / ip_location 留空：搜索卡不提供。
    互动数四项搜索卡全有（注意分享数在搜索卡里叫 shared_count，详情里叫 share_count）。
    """
    note_card: Dict = post_item.get("note_card") or {}
    note_id = post_item.get("id")
    if not note_id or not note_card:
        return None

    interact: Dict = note_card.get("interact_info") or {}
    publish_text = ""
    for tag in note_card.get("corner_tag_info") or []:
        if tag.get("type") == "publish_time":
            publish_text = tag.get("text") or ""
            break

    return {
        "note_id": note_id,
        "type": note_card.get("type", ""),
        "title": _clean_title(note_card.get("display_title")),
        "desc": "",
        "time": publish_text,
        "last_update_time": 0,
        "user": note_card.get("user") or {},
        "interact_info": {
            "liked_count": interact.get("liked_count"),
            "collected_count": interact.get("collected_count"),
            "comment_count": interact.get("comment_count"),
            "share_count": interact.get("shared_count"),
        },
        "image_list": [],
        "tag_list": [],
        "ip_location": "",
        "xsec_token": post_item.get("xsec_token", ""),
    }


def xhs_creator_note_to_note(item: Dict) -> Optional[Dict]:
    """小红书作者主页的笔记条目 → update_xhs_note() 期望的 note 结构。

    与搜索卡不同：作者列表的字段直接摊在条目上（没有 note_card 包装），
    实测只有 ``cover / display_title / interact_info / note_id / type / user / xsec_token``。

    与详情结构的差异（基础模式的已知取舍）：
    - desc（正文）为空；
    - **无发布时间**——作者列表连搜索卡里的 corner_tag_info 都没有，
      故 ``time`` 留空。曾试过用 note_id 前 8 位十六进制推算，64 条样本仅 28% 吻合、
      最大偏差 17 小时，属于伪造精度，已弃用；
    - 点赞数是 "8.7万" 这类**格式化字符串**，不是精确值；评论/收藏/分享不提供。
    """
    note_id = item.get("note_id")
    if not note_id:
        return None

    interact = item.get("interact_info") or {}
    user = item.get("user") or {}

    return {
        "note_id": note_id,
        "type": item.get("type", ""),
        "title": _clean_title(item.get("display_title")),
        "desc": "",
        "time": "",  # 作者列表不提供发布时间，见 docstring
        "last_update_time": 0,
        "user": {
            "user_id": user.get("user_id"),
            "nickname": user.get("nickname") or user.get("nick_name"),
            "avatar": user.get("avatar"),
        },
        "interact_info": {
            "liked_count": interact.get("liked_count"),
            "collected_count": interact.get("collected_count"),
            "comment_count": interact.get("comment_count"),
            "share_count": interact.get("shared_count") or interact.get("share_count"),
        },
        "image_list": [],
        "tag_list": [],
        "ip_location": "",
        "xsec_token": item.get("xsec_token", ""),
    }


def bili_card_to_video(card: Dict) -> Optional[Dict]:
    """B站搜索卡 → update_bilibili_video() 期望的 {"View": {...}} 结构。无 aid 返回 None。

    与详情结构的差异（基础模式的已知取舍）：
    - desc（简介）常为空串：搜索卡的 description 多数为空。
    - 分享数 / 投币数 / 点踩数留空：搜索卡不提供（落盘为空，控制面归一成 0）。
    - 标题需去 <em> 高亮标签（详情标题是纯文本）。
    发布时间 pubdate 是精确秒级时间戳，与详情一致，无精度损失。
    """
    aid = card.get("aid")
    if not aid:
        return None

    pic = card.get("pic") or ""
    if pic.startswith("//"):
        pic = "https:" + pic

    return {
        "View": {
            "aid": aid,
            "title": _clean_title(card.get("title")),
            "desc": card.get("description") or "",
            "pubdate": card.get("pubdate"),
            "pic": pic,
            "owner": {
                "mid": card.get("mid"),
                "name": card.get("author") or "",
                "face": card.get("upic") or "",
            },
            "stat": {
                "like": card.get("like"),
                "view": card.get("play"),
                "favorite": card.get("favorites"),
                "danmaku": card.get("video_review"),
                "reply": card.get("review"),
                "share": "",
                "coin": "",
                "dislike": "",
            },
        }
    }


def bili_cards_to_videos(cards: List[Dict]) -> List[Dict]:
    """批量映射，过滤掉无效卡。"""
    out: List[Dict] = []
    for card in cards or []:
        mapped = bili_card_to_video(card)
        if mapped:
            out.append(mapped)
    return out


def bili_vlist_item_to_video(item: Dict) -> Optional[Dict]:
    """B站作者空间的 vlist 条目 → update_bilibili_video() 期望的 {"View": {...}} 结构。

    作者模式原本只从 vlist 里取 `bvid`、丢掉其余字段，再拿 bvid 逐条请求详情把数据重新取一遍。
    vlist 其实已带标题、简介、发布时间、作者、播放量、评论数与封面，逐条详情只多出
    点赞/收藏/投币/分享——这些仅在高级档展示。

    与详情结构的差异（基础模式的已知取舍）：
    - `stat` 里 like / favorite / coin / share / dislike 留空（vlist 不提供）；
    - 播放量取 `play`、评论数取 `comment`，与详情的 view / reply 对应。
    作品链接不受影响：`aid` 就在 vlist 里，落盘时照常拼出。
    """
    aid = item.get("aid")
    if not aid:
        return None

    pic = item.get("pic") or ""
    if pic.startswith("//"):
        pic = "https:" + pic

    return {
        "View": {
            "aid": aid,
            "title": _clean_title(item.get("title")),
            "desc": item.get("description") or "",
            "pubdate": item.get("created"),
            "pic": pic,
            "owner": {
                "mid": item.get("mid"),
                "name": item.get("author") or "",
                "face": "",
            },
            "stat": {
                "view": item.get("play"),
                "reply": item.get("comment"),
                "danmaku": item.get("video_review"),
                "like": "",
                "favorite": "",
                "coin": "",
                "share": "",
                "dislike": "",
            },
        }
    }


def bili_vlist_to_videos(vlist: List[Dict]) -> List[Dict]:
    """批量映射作者空间的 vlist。"""
    out: List[Dict] = []
    for item in vlist or []:
        mapped = bili_vlist_item_to_video(item)
        if mapped:
            out.append(mapped)
    return out
