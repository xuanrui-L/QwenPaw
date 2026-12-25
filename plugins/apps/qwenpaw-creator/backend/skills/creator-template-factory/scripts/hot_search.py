#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Turn one natural-language sentence into a ranked reference shortlist.

Bilibili charts/search need no login: a guest ``buvid3`` cookie is minted
from ``finger/spi``. Douyin exposes no public chart API, so the script
returns ``needsBrowser`` for the agent to drive the Browser skill instead
of pretending a list exists.

The first stage of the template factory: it only *finds* candidates. Any
downloading, measuring or template writing happens in the next scripts.

Usage:
    hot_search.py --query "最近火的 AI 换脸视频"
    hot_search.py --platform douyin
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.bilibili.com"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/122.0.0.0 Safari/537.36"
)
_TAG_STRIP = re.compile(r"</?[a-zA-Z][^>]*>")
_BVID_RE = re.compile(r"BV[0-9A-Za-z]{10}")

# Words that make a chart hit "AI-made" without asking a model. Kept broad
# on purpose: a missed word only costs one candidate, never a wrong pick.
AI_HINTS = (
    "ai",
    "aigc",
    "大模型",
    "可灵",
    "即梦",
    "sora",
    "海螺",
    "vidu",
    "runway",
    "pika",
    "midjourney",
    "mj",
    "stable diffusion",
    "生成",
    "换脸",
    "数字人",
    "seedance",
    "wan",
    "万相",
    "通义",
    "千问",
    "qwen",
    "即创",
    "video",
)
# Douyin has no guest chart endpoint; the Browser skill reads the page.
DOUYIN_HOT_URL = "https://www.douyin.com/hot"
MIN_SECONDS = 15
MAX_SECONDS = 1200
# Content cloning needs something to *tell*: a story, a narrator, dialogue.
# A pure music video or dance cut has rhythm but no content to re-author, so
# it ranks lower even when it is trending harder.
NARRATIVE_HINTS = (
    "短剧",
    "动画",
    "剧情",
    "故事",
    "解说",
    "小剧场",
    "日常",
    "vlog",
    "番剧",
    "cg",
    "电影",
)
MUSIC_HINTS = (
    "mv",
    "打歌",
    "舞蹈",
    "纯音乐",
    "remix",
    "音乐",
    "歌曲",
    "翻唱",
    "谱面",
)
# Beat-synced montage: unrelated shots cut on the music. It is not a story
# and not a music video either — its structure (the beat grid) is fully
# reproducible, so it must not be demoted with the dance/MV rule.
MONTAGE_HINTS = ("卡点", "踩点", "混剪", "踩拍", "燃向")
# Words that name a *content form* rather than a tool. Without them a
# sentence like "找个卡点混剪" only searches "AI" and returns story clips.
FORM_HINTS = (
    "卡点",
    "踩点",
    "混剪",
    "燃向",
    "短剧",
    "解说",
    "小剧场",
    "氛围",
    "唯美",
    "治愈",
    "空镜",
    "风景",
    "情绪",
    "武侠",
    "风光",
    "预告",
)
# Multi-part uploads, compilations and reposts are not a single piece of
# content: there is no one storyline to re-author, and the source clip would
# have to be cut into unrelated pieces.
UNSUITABLE_HINTS = (
    "合集",
    "全集",
    "一口气",
    "直播回放",
    "搬运",
    "切片",
    "盘点",
    "reaction",
)


def _request(url: str, cookie: str = "") -> dict:
    headers = {
        "User-Agent": USER_AGENT,
        "Referer": "https://www.bilibili.com/",
        "Accept": "application/json",
    }
    if cookie:
        headers["Cookie"] = cookie
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read())


def visitor_cookie() -> str:
    """Mint a throwaway guest cookie; nothing here is account-bound."""
    try:
        payload = _request(f"{API}/x/frontend/finger/spi").get("data") or {}
    except (urllib.error.URLError, OSError, ValueError):
        return ""
    parts = []
    if payload.get("b_3"):
        parts.append(f"buvid3={payload['b_3']}")
    if payload.get("b_4"):
        parts.append(f"buvid4={payload['b_4']}")
    return "; ".join(parts)


def _to_int(value) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _duration_seconds(value) -> int:
    """Charts report seconds, search results report "mm:ss" or "h:mm:ss"."""
    if isinstance(value, (int, float)):
        return int(value)
    text = str(value or "").strip()
    if not text:
        return 0
    if ":" not in text:
        return _to_int(text)
    total = 0
    for part in text.split(":"):
        total = total * 60 + _to_int(part)
    return total


def _norm(raw: dict, source: str) -> dict:
    stat = raw.get("stat") or {}
    bvid = str(raw.get("bvid") or "")
    return {
        "bvid": bvid,
        "url": f"https://www.bilibili.com/video/{bvid}" if bvid else "",
        "title": _TAG_STRIP.sub("", str(raw.get("title") or "")).strip(),
        "author": (raw.get("owner") or {}).get("name")
        or raw.get("author")
        or "",
        "category": raw.get("tname") or "",
        "durationSeconds": _duration_seconds(raw.get("duration")),
        "views": _to_int(stat.get("view") or raw.get("play")),
        "likes": _to_int(stat.get("like") or raw.get("like")),
        "published": _to_int(raw.get("pubdate")),
        "source": source,
    }


def fetch_popular(cookie: str, pages: int) -> list:
    rows: list = []
    for page in range(1, pages + 1):
        body = _request(
            f"{API}/x/web-interface/popular?ps=20&pn={page}",
            cookie,
        )
        if body.get("code") != 0:
            break
        rows.extend(
            _norm(item, "popular")
            for item in (body.get("data") or {}).get("list") or []
        )
    return rows


def fetch_ranking(cookie: str) -> list:
    body = _request(f"{API}/x/web-interface/ranking/v2?rid=0&type=all", cookie)
    return [
        _norm(item, "ranking")
        for item in (body.get("data") or {}).get("list") or []
    ]


def fetch_search(cookie: str, keyword: str, pages: int) -> list:
    rows: list = []
    for page in range(1, pages + 1):
        query = urllib.parse.urlencode(
            {
                "search_type": "video",
                "keyword": keyword,
                "page": page,
                "page_size": 25,
                "order": "click",
            },
        )
        body = _request(f"{API}/x/web-interface/search/type?{query}", cookie)
        items = (body.get("data") or {}).get("result") or []
        if body.get("code") != 0 or not items:
            break
        rows.extend(_norm(item, f"search:{keyword}") for item in items)
    return rows


def parse_keywords(query: str, override: str) -> list:
    """Read the topic out of one sentence, without inventing a new one."""
    if override:
        return [word.strip() for word in override.split(",") if word.strip()]
    lowered = (query or "").lower()
    hits = [word for word in AI_HINTS if _hit(lowered, word)]
    # A named content form is as much a part of the request as the tool is.
    hits += [
        word
        for word in FORM_HINTS
        if word in lowered and word not in hits
    ]
    # A sentence that names nothing recognisable still defaults to AI: the
    # whole skill is about AI-made short videos, not about arbitrary clips.
    if hits:
        return hits[:3]
    bvid = _BVID_RE.search(query or "")
    if bvid:
        return []
    return ["AI"]


def _hit(text: str, word: str) -> bool:
    """ASCII words need boundaries, but only against other ASCII letters.

    ``\\b`` treats Chinese characters as word characters, so it would miss
    "AI短剧" (no space) while still matching "ai" inside "EvanKail".
    """
    if not word:
        return False
    if word.isascii():
        pattern = rf"(?<![A-Za-z0-9]){re.escape(word)}(?![A-Za-z0-9])"
        return re.search(pattern, text) is not None
    return word in text


def score_item(item: dict, keywords: list, now: float) -> tuple[float, list]:
    """Rank a candidate: topic first, then reach, then how usable it is."""
    score = 0.0
    reasons: list = []
    title = item["title"].lower()
    extra = f"{item['category']} {item['author']}".lower()
    in_title = [word for word in keywords if _hit(title, word.lower())]
    elsewhere = [
        word
        for word in keywords
        if word not in in_title and _hit(extra, word.lower())
    ]
    # When the user names a content form ("卡点混剪", "短剧"), that form is
    # the request; a clip that only matches the tool word ("AI") is off-topic
    # even when it is trending harder. Without this split an AI contest promo
    # outranks every actual 短剧 hit.
    asked_form = [word for word in keywords if word in FORM_HINTS]
    form_in_title = [word for word in in_title if word in FORM_HINTS]
    # A search hit was matched by the engine against the user's own word, so
    # it is on-topic even when the title never spells the word out (a 短剧
    # titled "当今社会几大狠人" is still a 短剧).
    source = str(item.get("source") or "")
    search_word = (
        source.split(":", 1)[1] if source.startswith("search:") else ""
    )
    if in_title and (not asked_form or form_in_title):
        # An explicit topic match must outrank generic popularity: asking for
        # a 卡点混剪 and being shown four trending story clips is a wrong
        # answer even when those clips score well on views and freshness.
        score += 60
        reasons.append("topic:" + ",".join(in_title[:3]))
    elif search_word and (not asked_form or search_word in FORM_HINTS):
        score += 45
        reasons.append(f"search:{search_word}")
    elif in_title:
        score += 25
        reasons.append("topic_tool_only:" + ",".join(in_title[:3]))
    elif elsewhere:
        # Author/category only is weak evidence: a surname can contain "ai".
        score += 12
        reasons.append("topic_weak:" + ",".join(elsewhere[:3]))
    seconds = int(item["durationSeconds"])
    flags = []
    if any(_hit(title, word) for word in MONTAGE_HINTS):
        score += 10
        flags.append("montage")
    elif any(_hit(title, word) for word in NARRATIVE_HINTS):
        score += 20
        flags.append("narrative")
    elif any(_hit(title, word) for word in MUSIC_HINTS):
        # Rhythm without a story cannot be re-authored as content.
        score -= 30
        flags.append("music_only")
    if any(_hit(title, word) for word in UNSUITABLE_HINTS):
        score -= 25
        flags.append("compilation")
    item["flags"] = flags
    if MIN_SECONDS <= seconds <= 300:
        score += 20
        reasons.append(f"duration:{seconds}s")
    elif seconds <= 600:
        score += 10
        reasons.append(f"duration:{seconds}s")
    elif seconds > MAX_SECONDS or seconds < 6:
        score -= 40
        reasons.append(f"duration_out_of_range:{seconds}s")
    views = int(item["views"])
    if views > 0:
        score += min(30.0, math.log10(views + 1) * 7.5)
        reasons.append(f"views:{views}")
    published = int(item["published"])
    if published:
        days = max(0.0, (now - published) / 86400.0)
        if days <= 7:
            score += 10
            reasons.append(f"fresh:{days:.1f}d")
        elif days > 365:
            # Trending today matters; a 3-year-old hit is not a trend.
            score -= 25
            flags.append("stale")
        elif days > 120:
            score -= 10
            reasons.append(f"stale:{days:.0f}d")
    item["score"] = round(score, 2)
    item["reasons"] = reasons
    return score, reasons


def collect_bilibili(keywords: list, pages: int) -> tuple[list, list]:
    cookie = visitor_cookie()
    rows: list = []
    errors: list = []

    def collect(label, loader) -> None:
        try:
            rows.extend(loader())
        except (urllib.error.URLError, OSError, ValueError) as exc:
            errors.append(f"{label}: {exc}")

    collect("popular", lambda: fetch_popular(cookie, pages))
    collect("ranking", lambda: fetch_ranking(cookie))
    # Search is the only source that reliably returns the topic itself.
    for word in (keywords or ["AI"])[:3]:
        collect(f"search:{word}", lambda w=word: fetch_search(cookie, w, 1))
    return rows, errors


def next_step(item: dict | None) -> dict:
    if not item:
        return {}
    return {
        # Same flags the SKILL's step 2 uses: a 45s budget here would send
        # the agent to a different window than the one it later reads.
        "command": (
            "analyze_reference.py --bvid "
            f"{item['bvid']} --work <工作目录> "
            "--edit-model happywan-prime --max-window 150 --audio-probe"
        ),
        "bvid": item["bvid"],
        "url": item["url"],
    }


def human_duration(seconds: int) -> str:
    if seconds < 60:
        return f"{seconds}s"
    return f"{seconds // 60}m{seconds % 60:02d}s"


def human_views(views: int) -> str:
    if views >= 100000000:
        return f"{views / 100000000:.1f}亿"
    if views >= 10000:
        return f"{views / 10000:.1f}万"
    return str(views)


def human_age(published: int, now: float) -> str:
    if not published:
        return "—"
    days = max(0.0, (now - published) / 86400.0)
    if days < 1:
        return "今天"
    if days < 30:
        return f"{days:.0f}天前"
    if days < 365:
        return f"{days / 30:.0f}个月前"
    return f"{days / 365:.1f}年前"


def render_table(items: list, recommended: dict | None, now: float) -> str:
    """A markdown shortlist the agent can paste to the user verbatim."""
    head = (
        "| # | 标题 | 时长 | 播放 | 发布 | 类型 | 链接 |\n"
        "| --- | --- | --- | --- | --- | --- | --- |"
    )
    rows = [head]
    for index, item in enumerate(items, 1):
        title = str(item["title"]).replace("|", "｜")[:36]
        flags = item.get("flags") or []
        picked = [
            word
            for word in flags
            if word in ("music_only", "compilation", "stale", "montage")
        ]
        if picked:
            kind = "、".join(picked)
        elif "narrative" in flags:
            kind = "叙事"
        else:
            kind = "—"
        mark = ""
        if recommended and item["bvid"] == recommended["bvid"]:
            mark = " ⭐"
        rows.append(
            f"| {index}{mark} | {title} | "
            f"{human_duration(int(item['durationSeconds']))} | "
            f"{human_views(int(item['views']))} | "
            f"{human_age(int(item['published']), now)} | {kind} | "
            f"{item['url']} |",
        )
    return "\n".join(rows)


def main() -> int:
    parser = argparse.ArgumentParser(description="hot reference finder")
    parser.add_argument("--query", default="", help="the user's sentence")
    parser.add_argument(
        "--platform",
        choices=("auto", "bilibili", "douyin"),
        default="auto",
    )
    parser.add_argument(
        "--keyword",
        default="",
        help="comma separated topic override; empty = read from --query",
    )
    parser.add_argument("--limit", type=int, default=8)
    parser.add_argument(
        "--shortlist",
        type=int,
        default=5,
        help="how many rows the pasted table shows",
    )
    parser.add_argument(
        "--min-views",
        type=int,
        default=0,
        help="drop candidates below this view count",
    )
    parser.add_argument(
        "--max-duration",
        type=int,
        default=300,
        help="drop candidates longer than this many seconds",
    )
    parser.add_argument("--pages", type=int, default=2)
    parser.add_argument(
        "--no-auto",
        action="store_true",
        help="do not mark a recommended candidate (ask the user instead)",
    )
    args = parser.parse_args()

    keywords = parse_keywords(args.query, args.keyword)
    platform = args.platform
    if platform == "auto":
        platform = "douyin" if "抖音" in (args.query or "") else "bilibili"

    if platform == "douyin":
        print(
            json.dumps(
                {
                    "ok": False,
                    "platform": "douyin",
                    "needsBrowser": True,
                    "hotUrl": DOUYIN_HOT_URL,
                    "searchUrl": (
                        "https://www.douyin.com/search/"
                        + urllib.parse.quote(args.query or "AI")
                    ),
                    "items": [],
                    "table": "",
                    "note": (
                        "抖音搜索/详情接口需登录或签名（2483 / ArgusSecurityPlugin），"
                        "本脚本列不出视频。三个可用入口：① 用 browser 打开 hotUrl 读热榜；"
                        "② 用 browser 打开 searchUrl 读搜索结果（需登录时 handoff 给用户）；"
                        "③ 用户给分享链接时，取 video source 的 src 再 "
                        "analyze_reference.py --url。"
                    ),
                    "errors": [],
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        return 0

    now = time.time()
    rows, errors = collect_bilibili(keywords, args.pages)
    seen = set()
    scored = []
    for item in rows:
        if not item["bvid"] or item["bvid"] in seen:
            continue
        if item["durationSeconds"] <= 0:
            continue
        score_item(item, keywords, now)
        seen.add(item["bvid"])
        scored.append(item)
    scored.sort(key=lambda row: -row["score"])
    picked = [
        item
        for item in scored
        if item["views"] >= args.min_views
        and MIN_SECONDS <= item["durationSeconds"] <= args.max_duration
    ][: args.limit]

    # A story can be re-authored; a music cut or a compilation cannot.
    # Prefer the first usable narrative candidate and only fall back when
    # every hit is unusable.
    eligible = [
        item
        for item in picked
        if not ({"music_only", "compilation"} & set(item.get("flags") or []))
    ]
    recommended = None
    if not args.no_auto:
        recommended = (
            eligible[0] if eligible else (picked[0] if picked else None)
        )
    table = render_table(picked[: args.shortlist], recommended, now)
    print(
        json.dumps(
            {
                "ok": bool(picked),
                "platform": "bilibili",
                "query": args.query,
                "keywords": keywords,
                "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "count": len(picked),
                "recommended": recommended["bvid"] if recommended else "",
                "recommendedUrl": recommended["url"] if recommended else "",
                "filters": {
                    "minViews": args.min_views,
                    "maxDurationSeconds": args.max_duration,
                    "minDurationSeconds": MIN_SECONDS,
                },
                "table": table,
                "next": next_step(recommended),
                "errors": errors,
                "items": picked,
            },
            ensure_ascii=False,
            indent=2,
        ),
    )
    return 0 if picked else 1


if __name__ == "__main__":
    sys.exit(main())
