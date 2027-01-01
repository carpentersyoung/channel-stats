#!/usr/bin/env python3
"""Collect public YouTube/Tistory metrics and overwrite local JSON + Markdown outputs.

Public-only: no cookies, credentials, sign-in, YouTube Studio, or API endpoints.
Each HTTP request is spaced at least 2.2 seconds from the previous request.
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import time
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterator
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from xml.etree import ElementTree
from zoneinfo import ZoneInfo

SCHEMA_VERSION = 2
TIMEZONE = "Asia/Seoul"
MIN_REQUEST_SPACING_SECONDS = 2.2
USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

CHANNELS = [
    {
        "handle": "@justagewell",
        "channel_id": "UC6xKPvjR7-uIy9ytn8Doy9g",
        "topic": "은퇴·노후·생활",
    },
    {
        "handle": "@돈이닿는곳",
        "channel_id": "UCfAfzPqMG2fpIgaMrquvIRQ",
        "topic": "세계경제·생활비·기업·투자",
    },
    {
        "handle": "@세상돌아가는꼴tv",
        "channel_id": "UChKcIZCzFQ1b30tJJ-POH0g",
        "topic": "연예·사회 이슈·사건사고",
    },
    {
        'handle': '@조선야사실록tv',
        'channel_id': 'UCERSq_G_ki3qPkCRmlyGgmw',
        'topic': '조선 역사·야사',
    },
    {
        'handle': '@따라하며배우는AI',
        'channel_id': 'UCRodZBDw5wgkvKDhZpFjTDA',
        'topic': 'AI 활용·실전',
    },
]

TISTORY_SHOPS = [
    {"shop_number": 1, "title": "나미꼬의 실전 노트", "topic": "임대·세금·지원금·자동차·생활비", "url": "https://namikko-note.tistory.com/"},
    {"shop_number": 2, "title": "나미꼬의 AI 실전노트", "topic": "AI", "url": "https://namikko-ai.tistory.com/"},
    {"shop_number": 3, "title": "나미꼬의 고정비 노트", "topic": "고정비", "url": "https://namikko-save.tistory.com/"},
    {"shop_number": 4, "title": "나미꼬의 은퇴 노트", "topic": "은퇴·노후", "url": "https://namikko-senior.tistory.com/"},
    {"shop_number": 5, "title": "나미꼬의 자동차 노트", "topic": "자동차", "url": "https://namikko-car.tistory.com/"},
]

NAVER_BLOG_ID = "3yearsold_cafe"
NAVER_RSS_URL = f"https://rss.blog.naver.com/{NAVER_BLOG_ID}.xml"
NAVER_POST_LIMIT = 5

ATOM_NS = "{http://www.w3.org/2005/Atom}"
YT_NS = "{http://www.youtube.com/xml/schemas/2015}"


class SiteBlocked(Exception):
    def __init__(self, domain: str, reason: str, status_code: int | None = None):
        super().__init__(reason)
        self.domain = domain
        self.reason = reason
        self.status_code = status_code


class PublicFetcher:
    """A one-request-at-a-time fetcher with a minimum interval and no cookie jar."""
    def __init__(self, spacing_seconds: float = MIN_REQUEST_SPACING_SECONDS):
        self.spacing_seconds = max(2.0, min(3.0, spacing_seconds))
        self.last_started: float | None = None
        self.blocked_domains: set[str] = set()
        self.http_errors: list[dict[str, Any]] = []
        self.request_counts: dict[str, int] = {}
        self.last_http_status: dict[str, int] = {}

    @staticmethod
    def domain_key(url: str) -> str:
        host = (urlparse(url).hostname or "").lower()
        if host.endswith("youtube.com"):
            return "youtube.com"
        if host.endswith("tistory.com"):
            return "tistory.com"
        return host

    @staticmethod
    def request_kind(url: str) -> str:
        path = urlparse(url).path.lower()
        domain = PublicFetcher.domain_key(url)
        if domain == "youtube.com":
            if path.startswith("/feeds/videos.xml"):
                return "atom_feed"
            if path.startswith("/shorts/"):
                return "shorts_page"
            if path.startswith("/channel/") or path.startswith("/@"):
                return "channel_page"
        if domain == "tistory.com":
            if path.rstrip("/").endswith("/rss"):
                return "tistory_rss"
            return "tistory_page"
        return "public_page"

    def get(self, url: str) -> tuple[str, str]:
        domain = self.domain_key(url)
        request_kind = self.request_kind(url)
        attempts = 0
        while True:
            if domain in self.blocked_domains:
                raise SiteBlocked(domain, "requests stopped after a rate limit or challenge", self.last_http_status.get(domain))
            self.request_counts[request_kind] = self.request_counts.get(request_kind, 0) + 1
            if self.last_started is not None:
                wait = self.spacing_seconds - (time.monotonic() - self.last_started)
                if wait > 0:
                    time.sleep(wait)
            self.last_started = time.monotonic()
            request = Request(
                url,
                headers={
                    "User-Agent": USER_AGENT,
                    "Accept-Language": "en-US,en;q=0.9,ko;q=0.8",
                    "Accept": "text/html,application/atom+xml,application/xml;q=0.9,*/*;q=0.8",
                },
                method="GET",
            )
            try:
                with urlopen(request, timeout=25) as response:
                    raw = response.read()
                    final_url = response.geturl()
                    charset = response.headers.get_content_charset() or "utf-8"
                    return final_url, raw.decode(charset, errors="replace")
            except HTTPError as exc:
                self.http_errors.append({"domain": domain, "request_type": request_kind, "status_code": exc.code})
                self.last_http_status[domain] = exc.code
                if exc.code in (403, 429):
                    self.blocked_domains.add(domain)
                    raise SiteBlocked(domain, f"HTTP {exc.code}", status_code=exc.code) from exc
                if exc.code == 503 and attempts == 0:
                    attempts += 1
                    time.sleep(30)
                    continue
                raise
            except URLError as exc:
                raise RuntimeError(f"request failed for {domain}: {type(exc.reason).__name__}") from exc


class VisibleText(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hidden = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style", "noscript"}:
            self.hidden += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript"} and self.hidden:
            self.hidden -= 1

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def visible_text(html: str) -> str:
    parser = VisibleText()
    parser.feed(html)
    return " ".join(" ".join(parser.parts).split())


def is_visible_challenge(html: str) -> bool:
    text = visible_text(html)
    return bool(re.search(
        r"verify (?:that )?you are not a robot|unusual traffic|automated queries|too many requests|access denied|before you continue|captcha challenge",
        text,
        re.I,
    ))


def extract_assignment(html: str, name: str) -> dict[str, Any] | None:
    match = re.search(re.escape(name) + r"\s*=\s*", html)
    if not match:
        return None
    try:
        value, _ = json.JSONDecoder().raw_decode(html[match.end():])
    except (json.JSONDecodeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def as_count(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str):
        clean = value.replace(",", "").strip()
        if clean.isdigit():
            return int(clean)
    return None


def fetch_feed(fetcher: PublicFetcher, channel_id: str) -> list[dict[str, Any]]:
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    _, xml_text = fetcher.get(url)
    if is_visible_challenge(xml_text):
        fetcher.blocked_domains.add("youtube.com")
        raise SiteBlocked("youtube.com", "a public feed challenge appeared")
    root = ElementTree.fromstring(xml_text)
    actual_channel_id = root.findtext(YT_NS + "channelId", default="")
    expected_ids = {channel_id}
    if channel_id.startswith("UC"):
        expected_ids.add(channel_id[2:])
    if actual_channel_id not in expected_ids:
        raise RuntimeError("public feed channel ID did not match the requested channel")
    videos: list[dict[str, Any]] = []
    for entry in root.findall(ATOM_NS + "entry"):
        video_id = entry.findtext(YT_NS + "videoId", default="").strip()
        title = entry.findtext(ATOM_NS + "title", default="").strip()
        published_at = entry.findtext(ATOM_NS + "published", default="").strip() or None
        if video_id and title:
            videos.append({"video_id": video_id, "title": title, "published_at": published_at})
    return videos


def collect_subscribers(fetcher: PublicFetcher, channel_id: str) -> tuple[int | None, str]:
    url = f"https://www.youtube.com/channel/{channel_id}"
    try:
        final_url, html = fetcher.get(url)
    except SiteBlocked:
        return None, "public_page_blocked"
    except Exception as exc:
        return None, "public_header_unavailable"
    if channel_id not in html:
        if is_visible_challenge(html):
            fetcher.blocked_domains.add("youtube.com")
            return None, "public_page_blocked"
        return None, "public_header_unavailable"
    text = visible_text(html)
    match = re.search(r"([\d,]+)\s+subscribers?\b", text, re.I)
    if not match:
        match = re.search(r"구독자\s*([\d,]+)\s*명", text)
    if not match:
        match = re.search(r"([\d,]+)\s+subscribers?\b", html, re.I)
    value = as_count(match.group(1)) if match else None
    return (value, "ok") if value is not None else (None, "public_count_not_shown")


def collect_video_metrics(fetcher: PublicFetcher, video_id: str, expected_channel_id: str) -> dict[str, Any]:
    url = f"https://www.youtube.com/shorts/{video_id}"
    base: dict[str, Any] = {"views": None, "likes": None, "verified_title": None, "format": None, "format_status": "public_format_unavailable", "status": "public_metric_unavailable", "note": ""}
    try:
        final_url, html = fetcher.get(url)
    except SiteBlocked as exc:
        result = {**base, "status": "public_page_blocked", "note": exc.reason}
        if exc.status_code is not None:
            result["http_status_code"] = exc.status_code
        return result
    except HTTPError as exc:
        return {**base, "note": f"Public page request failed (HTTP {exc.code}).", "http_status_code": exc.code}
    except Exception as exc:
        return {**base, "note": f"Public page request failed ({type(exc).__name__})."}

    player = extract_assignment(html, "ytInitialPlayerResponse")
    if not player:
        if is_visible_challenge(html):
            fetcher.blocked_domains.add("youtube.com")
            return {**base, "status": "public_page_blocked", "note": "A public challenge page appeared; further YouTube requests stopped."}
        return {**base, "status": "public_metadata_unavailable", "note": "Expected public video metadata was not present."}

    details = player.get("videoDetails", {})
    micro = player.get("microformat", {}).get("playerMicroformatRenderer", {})
    shorts_eligible = micro.get("isShortsEligible")
    # Prefer YouTube's public format signal; never infer from duration alone.
    if isinstance(shorts_eligible, bool):
        base["format"] = "shorts" if shorts_eligible else "long"
        base["format_status"] = "ok"
    if details.get("videoId") != video_id or micro.get("externalVideoId") != video_id:
        if is_visible_challenge(html):
            fetcher.blocked_domains.add("youtube.com")
            return {**base, "status": "public_page_blocked", "note": "The page did not return the requested video; further YouTube requests stopped."}
        return {**base, "status": "public_metadata_mismatch", "note": "The public page did not match the requested video ID."}
    if details.get("channelId") != expected_channel_id:
        return {**base, "status": "public_metadata_mismatch", "note": "The public page channel ID did not match the feed."}
    canonical = micro.get("canonicalUrl", "")
    if video_id not in canonical:
        return {**base, "status": "public_metadata_mismatch", "note": "The public canonical URL did not match the video ID."}

    page_title = details.get("title")
    if not isinstance(page_title, str) or not page_title.strip():
        page_title = None
    views = as_count(micro.get("viewCount"))
    likes = as_count(micro.get("likeCount"))
    if (views is None or likes is None) and is_visible_challenge(html):
        fetcher.blocked_domains.add("youtube.com")
        return {**base, "status": "public_page_blocked", "note": "A public challenge appeared before both counts loaded; further YouTube requests stopped."}
    if views is None or likes is None:
        return {**base, "views": views, "likes": likes, "verified_title": page_title, "status": "public_metric_unavailable", "note": "One or more counts were not exposed in public page metadata."}
    return {**base, "views": views, "likes": likes, "verified_title": page_title, "status": "ok", "note": ""}


class VisitorCounterParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, set[str]]] = []
        self.capture: str | None = None
        self.capture_depth = 0
        self.parts: list[str] = []
        self.totals: list[str] = []
        self.items: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = dict(attrs)
        classes = set((attr.get("class") or "").split())
        inside_box = any("box-visit" in names for _, names in self.stack) or "box-visit" in classes
        self.stack.append((tag.lower(), classes))
        if inside_box and "text-total" in classes:
            self.capture, self.capture_depth, self.parts = "total", len(self.stack), []
        elif inside_box and "item-visit" in classes:
            self.capture, self.capture_depth, self.parts = "item", len(self.stack), []

    def handle_data(self, data: str) -> None:
        if self.capture:
            self.parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.capture and len(self.stack) == self.capture_depth and self.stack and self.stack[-1][0] == tag:
            value = " ".join("".join(self.parts).split())
            (self.totals if self.capture == "total" else self.items).append(value)
            self.capture, self.parts = None, []
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                self.stack = self.stack[:index]
                break


def parse_visitor_counts(html: str) -> tuple[int | None, int | None]:
    parser = VisitorCounterParser()
    parser.feed(html)
    total_text = " ".join(parser.totals)
    items_text = " ".join(parser.items)
    total_match = re.search(r"[\d,]+", total_text)
    today_match = re.search(r"Today\s*[:：]\s*([\d,]+)", items_text, re.I)
    if not today_match:
        today_match = re.search(r"오늘\s*[:：]\s*([\d,]+)", items_text)
    total = as_count(total_match.group(0)) if total_match else None
    today = as_count(today_match.group(1)) if today_match else None
    return today, total


def is_tistory_login(final_url: str, html: str) -> bool:
    host = (urlparse(final_url).hostname or "").lower()
    path = urlparse(final_url).path.lower()
    return (
        host.startswith("accounts.kakao.com")
        or any(token in path for token in ("login", "approval", "auth"))
    )


def collect_tistory(fetcher: PublicFetcher) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    for blog in TISTORY_SHOPS:
        row: dict[str, Any] = {
            "shop_number": blog["shop_number"],
            "title": blog["title"],
            "topic": blog["topic"],
            "today_visitors": None,
            "total_visitors": None,
            "status": "session_waiting",
        }
        try:
            final_url, html = fetcher.get(blog["url"])
            if is_tistory_login(final_url, html):
                results.append(row)
                continue
            if is_visible_challenge(html):
                fetcher.blocked_domains.add("tistory.com")
                row["status"] = "public_page_blocked"
                results.append(row)
                for remaining in TISTORY_SHOPS[blog["shop_number"]:]:
                    results.append({
                        "shop_number": remaining["shop_number"],
                        "title": remaining["title"],
                        "topic": remaining["topic"],
                        "today_visitors": None,
                        "total_visitors": None,
                        "status": "public_page_blocked",
                    })
                break
            today, total = parse_visitor_counts(html)
            row["today_visitors"], row["total_visitors"] = today, total
            if today is not None and total is not None:
                row["status"] = "ok"
        except SiteBlocked:
            # Do not retry or continue requests to a Tistory site after a block.
            row["status"] = "public_page_blocked"
            for remaining in TISTORY_SHOPS[blog["shop_number"] - 1:]:
                if remaining["shop_number"] == blog["shop_number"]:
                    results.append(row)
                else:
                    results.append({
                        "shop_number": remaining["shop_number"],
                        "title": remaining["title"],
                        "topic": remaining["topic"],
                        "today_visitors": None,
                        "total_visitors": None,
                        "status": "public_page_blocked",
                    })
            break
        except Exception:
            pass
        results.append(row)
    return results


def collect_posts(
    fetcher: PublicFetcher,
) -> tuple[list[dict[str, Any]], dict[int, list[dict[str, Any]]]]:
    """Read current RSS/Atom items; return the latest rows and trusted feed lists."""
    results: list[dict[str, Any]] = []
    fresh_posts_by_shop: dict[int, list[dict[str, Any]]] = {}
    for index, blog in enumerate(TISTORY_SHOPS):
        row: dict[str, Any] = {
            "shop_number": blog["shop_number"],
            "shop_title": blog["title"],
            "title": None,
            "url": None,
            "pub_date": None,
            "status": "public_feed_unavailable",
        }
        if "tistory.com" in fetcher.blocked_domains:
            row["status"] = "public_feed_blocked"
            results.append(row)
            continue
        try:
            feed_url = blog["url"].rstrip("/") + "/rss"
            final_url, body = fetcher.get(feed_url)
            if is_tistory_login(final_url, body):
                row["status"] = "session_waiting"
                results.append(row)
                continue
            if is_visible_challenge(body):
                fetcher.blocked_domains.add("tistory.com")
                row["status"] = "public_feed_blocked"
                results.append(row)
                for remaining in TISTORY_SHOPS[index + 1:]:
                    results.append({
                        "shop_number": remaining["shop_number"],
                        "shop_title": remaining["title"],
                        "title": None,
                        "url": None,
                        "pub_date": None,
                        "status": "public_feed_blocked",
                    })
                break

            root = ElementTree.fromstring(body)
            rss_items = root.findall("./channel/item")
            if not rss_items:
                rss_items = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1] == "item"]
            atom_items = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1] == "entry"]
            items = rss_items or atom_items
            if not items:
                row["status"] = "empty_feed"
                fresh_posts_by_shop[blog["shop_number"]] = []
                results.append(row)
                continue

            candidates: list[tuple[float, dict[str, Any]]] = []
            for item in items:
                fields: dict[str, str] = {}
                for child in list(item):
                    name = child.tag.rsplit("}", 1)[-1].lower()
                    if name == "link":
                        value = (child.attrib.get("href") or "".join(child.itertext())).strip()
                    else:
                        value = " ".join("".join(child.itertext()).split())
                    fields[name] = value
                raw_date = fields.get("pubdate") or fields.get("published") or fields.get("updated") or ""
                timestamp = float("-inf")
                if raw_date:
                    try:
                        parsed = parsedate_to_datetime(raw_date)
                        if parsed is not None:
                            timestamp = parsed.timestamp()
                    except (TypeError, ValueError, OverflowError):
                        try:
                            parsed = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                            if parsed.tzinfo is None:
                                parsed = parsed.replace(tzinfo=ZoneInfo(TIMEZONE))
                            timestamp = parsed.timestamp()
                        except (TypeError, ValueError, OverflowError):
                            pass
                candidate = {
                    "title": html.unescape(fields.get("title", "")).strip() or None,
                    "url": fields.get("link", "").strip() or None,
                    "pub_date": raw_date or None,
                }
                candidates.append((timestamp, candidate))

            ordered_candidates = sorted(candidates, key=lambda item: item[0], reverse=True)
            latest = ordered_candidates[0][1]
            row.update(latest)
            expected_host = (urlparse(blog["url"]).hostname or "").lower()
            parsed_link = urlparse(row["url"] or "")
            if parsed_link.scheme != "https" or (parsed_link.hostname or "").lower() != expected_host:
                row["url"] = None
                row["status"] = "feed_link_untrusted"
            elif row["title"] and row["pub_date"]:
                row["status"] = "ok"
                fresh_items = []
                for _, candidate in ordered_candidates:
                    candidate_url = urlparse(candidate.get("url") or "")
                    if (
                        candidate.get("title")
                        and candidate.get("pub_date")
                        and candidate_url.scheme == "https"
                        and (candidate_url.hostname or "").lower() == expected_host
                    ):
                        fresh_items.append(candidate)
                fresh_posts_by_shop[blog["shop_number"]] = fresh_items
            else:
                row["status"] = "feed_item_incomplete"
        except SiteBlocked:
            row["status"] = "public_feed_blocked"
            results.append(row)
            for remaining in TISTORY_SHOPS[index + 1:]:
                results.append({
                    "shop_number": remaining["shop_number"],
                    "shop_title": remaining["title"],
                    "title": None,
                    "url": None,
                    "pub_date": None,
                    "status": "public_feed_blocked",
                })
            break
        except Exception:
            row["status"] = "public_feed_unavailable"
        results.append(row)
    return results, fresh_posts_by_shop


def collect_naver(fetcher: PublicFetcher) -> dict[str, Any]:
    """Read the public Naver RSS feed, keep its five newest valid posts."""
    result: dict[str, Any] = {
        "blog_id": NAVER_BLOG_ID,
        "name": "세살다방",
        "url": f"https://blog.naver.com/{NAVER_BLOG_ID}",
        "status": "public_feed_unavailable",
        "today_visitors": None,
        "total_visitors": None,
        "note": "학교 PC 통계 연동 전 · RSS 최신 글",
        "posts": [],
    }
    domain = "rss.blog.naver.com"
    if domain in fetcher.blocked_domains:
        result["status"] = "public_feed_blocked"
        return result
    try:
        final_url, body = fetcher.get(NAVER_RSS_URL)
        if is_visible_challenge(body):
            fetcher.blocked_domains.add(domain)
            result["status"] = "public_feed_blocked"
            return result
        root = ElementTree.fromstring(body)
        items = [node for node in root.iter() if node.tag.rsplit("}", 1)[-1] in ("item", "entry")]
        if not items:
            result["status"] = "empty_feed"
            return result

        candidates: list[tuple[float, dict[str, str]]] = []
        for item in items:
            fields: dict[str, str] = {}
            for child in list(item):
                name = child.tag.rsplit("}", 1)[-1].lower()
                if name == "link":
                    value = child.attrib.get("href") or "".join(child.itertext())
                else:
                    value = " ".join("".join(child.itertext()).split())
                fields[name] = value.strip()
            raw_date = fields.get("pubdate") or fields.get("published") or fields.get("updated") or ""
            timestamp = float("-inf")
            if raw_date:
                try:
                    parsed = parsedate_to_datetime(raw_date)
                    if parsed is not None:
                        timestamp = parsed.timestamp()
                except (TypeError, ValueError, OverflowError):
                    try:
                        parsed = datetime.fromisoformat(raw_date.replace("Z", "+00:00"))
                        if parsed.tzinfo is None:
                            parsed = parsed.replace(tzinfo=ZoneInfo(TIMEZONE))
                        timestamp = parsed.timestamp()
                    except (TypeError, ValueError, OverflowError):
                        pass
            parsed_link = urlparse(fields.get("link", ""))
            path_match = re.fullmatch(rf"/{re.escape(NAVER_BLOG_ID)}/(\d+)", parsed_link.path)
            if parsed_link.scheme != "https" or parsed_link.hostname != "blog.naver.com" or not path_match:
                continue
            title = html.unescape(fields.get("title", "")).strip()
            if not title or timestamp == float("-inf"):
                continue
            canonical_url = parsed_link._replace(query="", fragment="").geturl()
            candidates.append((timestamp, {
                "title": title,
                "url": canonical_url,
                "pub_date": raw_date,
            }))

        if not candidates:
            result["status"] = "feed_item_incomplete"
            return result
        candidates.sort(key=lambda pair: pair[0], reverse=True)
        result["posts"] = [post for _, post in candidates[:NAVER_POST_LIMIT]]
        result["status"] = "rss"
        result["rss_checked_at"] = datetime.now(ZoneInfo(TIMEZONE)).isoformat(timespec="seconds")
        return result
    except SiteBlocked:
        result["status"] = "public_feed_blocked"
        return result
    except Exception as exc:
        result["status"] = "public_feed_unavailable"
        result["note"] = f"학교 PC 통계 연동 전 · RSS 확인 불가 ({type(exc).__name__})"
        return result


def collect_data(
    spacing_seconds: float,
    skip_youtube_pages: bool = False,
    page_check_interval_minutes: int = 60,
    consecutive_429_cycles: int = 0,
) -> dict[str, Any]:
    fetcher = PublicFetcher(spacing_seconds)
    channel_rows: list[dict[str, Any]] = []

    feeds: dict[str, list[dict[str, str]]] = {}
    feed_errors: dict[str, str] = {}
    feed_warnings: dict[str, str] = {}
    for channel in CHANNELS:
        cid = channel["channel_id"]
        try:
            feeds[cid] = fetch_feed(fetcher, cid)
            if len(feeds[cid]) == 15:
                feed_warnings[cid] = "Public feed lists only its newest 15 uploads; older videos may be omitted."
        except SiteBlocked as exc:
            fetcher.blocked_domains.add("youtube.com")
            feed_errors[cid] = exc.reason
        except Exception as exc:
            feed_errors[cid] = f"Public feed unavailable ({type(exc).__name__})."

    subscribers: dict[str, tuple[int | None, str]] = {}
    for channel in CHANNELS:
        cid = channel["channel_id"]
        if skip_youtube_pages:
            subscribers[cid] = (None, "public_page_skipped")
        elif "youtube.com" in fetcher.blocked_domains:
            subscribers[cid] = (None, "public_page_blocked")
        else:
            subscribers[cid] = collect_subscribers(fetcher, cid)

    for channel in CHANNELS:
        cid = channel["channel_id"]
        sub_count, sub_status = subscribers.get(cid, (None, "public_header_unavailable"))
        video_rows: list[dict[str, Any]] = []
        video_list = feeds.get(cid, [])
        for item in video_list:
            vid = item["video_id"]
            if skip_youtube_pages:
                metrics = {
                    "views": None,
                    "likes": None,
                    "verified_title": None,
                    "format": None,
                    "format_status": "public_format_unavailable",
                    "status": "public_page_skipped",
                    "note": "Skipped under the reduced YouTube page-check cadence after three consecutive HTTP 429 page cycles.",
                }
            elif "youtube.com" in fetcher.blocked_domains:
                code = fetcher.last_http_status.get("youtube.com")
                blocked_note = f"Further YouTube page checks skipped after HTTP {code}." if code is not None else "Further YouTube requests stopped after a challenge or block."
                metrics = {
                    "views": None,
                    "likes": None,
                    "verified_title": None,
                    "format": None,
                    "format_status": "public_format_unavailable",
                    "status": "public_page_blocked",
                    "note": blocked_note,
                }
                if code is not None:
                    metrics["http_status_code"] = code
            else:
                metrics = collect_video_metrics(fetcher, vid, cid)
            verified_title = metrics.pop("verified_title", None)
            note = metrics.get("note", "")
            if verified_title:
                title = verified_title
                if verified_title != item["title"]:
                    note = f"{note} Public Shorts title differed from feed; page title used.".strip()
            else:
                title = item["title"]
                note = f"{note} Title is from the public feed; Shorts page title unavailable.".strip()
            metrics["note"] = note
            video_rows.append({
                "video_id": vid,
                "title": title,
                "published_at": item.get("published_at"),
                "published_at_status": "ok" if item.get("published_at") else "public_timestamp_unavailable",
                **metrics,
            })
        if len(video_list) == 15 and video_rows:
            warning = feed_warnings.get(cid, "Public feed lists only its newest 15 uploads; older videos may be omitted.")
            first_note = video_rows[0].get("note", "")
            video_rows[0]["note"] = f"{first_note} {warning}".strip()
        channel_status = "public_feed_unavailable" if cid in feed_errors else sub_status
        channel_rows.append({
            "handle": channel["handle"],
            "topic": channel["topic"],
            "subscribers": sub_count,
            "status": channel_status,
            "videos": video_rows,
        })

    posts, fresh_posts_by_shop = collect_posts(fetcher)
    tistory_shops = collect_tistory(fetcher)
    naver_blog = collect_naver(fetcher)
    post_status_by_shop = {post["shop_number"]: post["status"] for post in posts}
    for shop in tistory_shops:
        shop_number = shop["shop_number"]
        shop["post_feed_status"] = post_status_by_shop.get(shop_number, "public_feed_unavailable")
        if shop_number in fresh_posts_by_shop:
            shop["posts"] = fresh_posts_by_shop[shop_number]
    return {
        "schema_version": SCHEMA_VERSION,
        "measured_at": datetime.now(ZoneInfo(TIMEZONE)).isoformat(timespec="seconds"),
        "timezone": TIMEZONE,
        "channels": channel_rows,
        "tistory_shops": tistory_shops,
        "posts": posts,
        "naver_blog": naver_blog,
        "collector_diagnostics": {
            "http_errors": fetcher.http_errors,
            "request_counts": fetcher.request_counts,
            "youtube_page_checks_skipped_by_interval": skip_youtube_pages,
            "youtube_page_check_interval_minutes": page_check_interval_minutes,
            "consecutive_youtube_429_page_cycles": consecutive_429_cycles,
        },
    }


def markdown_cell(value: Any) -> str:
    if value is None:
        return ""
    return str(value).replace("|", "\\|").replace("\n", " ").replace("`", "\\`").replace("<", "&lt;").replace(">", "&gt;")


def display_status(status: str) -> str:
    labels = {
        "ok": "확인",
        "session_waiting": "세션대기",
        "public_count_not_shown": "공개 페이지에 수치 없음",
        "public_page_blocked": "공개 페이지 제한",
        "public_header_unavailable": "구독자 확인 불가",
        "public_feed_unavailable": "YouTube 공개 피드 확인 불가",
        "public_metadata_unavailable": "공개 메타데이터 없음",
        "public_metadata_mismatch": "공개 데이터 불일치",
        "public_metric_unavailable": "공개 수치 없음",
        "public_page_skipped": "공개 페이지 확인 주기 조정으로 이번 회차 건너뜀",
        "public_format_unavailable": "영상 형식 확인 불가",
        "public_feed_blocked": "공개 피드 제한",
        "empty_feed": "RSS 글 없음",
        "feed_item_incomplete": "RSS 항목 정보 부족",
        "feed_link_untrusted": "RSS 링크 확인 필요",
    }
    return labels.get(status, status)


def metric_cell(value: Any, status: str) -> str:
    if value is None:
        return "세션대기" if status == "session_waiting" else "확인 필요"
    return str(value)


def render_board(data: dict[str, Any]) -> str:
    day = datetime.fromisoformat(data["measured_at"]).strftime("%Y-%m-%d")
    lines = [
        f"# 실시간 채널·블로그 통계 | {day}",
        "",
        f"측정 시각: {data['measured_at']} ({TIMEZONE}). YouTube 조회수·좋아요는 공개 Shorts 페이지 메타데이터에서, 구독자는 공개 채널 헤더에서 확인합니다. Tistory 방문자 수는 공개 홈 페이지에서 확인하며, 로그인 없이 읽을 수 없으면 `세션대기`로 표시합니다.",
        "",
        "| 유형 | 채널/호점 | 주제 | 영상명 (ID) | 형식 | 조회수 | 좋아요 | 구독자 | 오늘 방문자 | 누적 방문자 | 상태 / 메모 |",
        "| --- | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]
    for channel in data["channels"]:
        handle = markdown_cell(channel["handle"])
        topic = markdown_cell(channel["topic"])
        sub = metric_cell(channel.get("subscribers"), channel.get("status", "public_header_unavailable"))
        videos = channel.get("videos", [])
        if not videos:
            status = display_status(channel.get("status", "public_feed_unavailable"))
            empty_label = "YouTube 공개 피드 확인 불가" if channel.get("status") == "public_feed_unavailable" else "공개 영상 없음"
            lines.append(f"| YouTube | {handle} | {topic} | {empty_label} | - | - | - | {sub} | - | - | {status} |")
            continue
        for video in videos:
            title = markdown_cell(video.get("title", "제목 없음"))
            video_id = markdown_cell(video.get("video_id", ""))
            label = f"{title} (`{video_id}`)"
            video_format = {"shorts": "쇼츠", "long": "일반 영상"}.get(video.get("format"), "확인 필요")
            views = metric_cell(video.get("views"), video.get("status", "public_metric_unavailable"))
            likes = metric_cell(video.get("likes"), video.get("status", "public_metric_unavailable"))
            status = display_status(video.get("status", "public_metric_unavailable"))
            note = markdown_cell(video.get("note", ""))
            if channel.get("status") not in (None, "ok"):
                status += f"; 구독자 {display_status(channel['status'])}"
            if "subscribers" in channel.get("retained_metrics", []):
                status += "; 구독자 이전 값 유지"
            if "format" in video.get("retained_metrics", []):
                status += "; 이전 형식 유지"
            elif video.get("format_status") != "ok":
                status += "; 형식 확인 필요"
            retained = video.get("retained_metrics", [])
            if retained:
                labels = {"views": "조회수", "likes": "좋아요", "format": "형식"}
                kept = ", ".join(labels.get(key, key) for key in retained)
                status += f"; 이전 값 유지: {kept}"
            if note:
                status += f": {note}"
            lines.append(f"| YouTube | {handle} | {topic} | {label} | {video_format} | {views} | {likes} | {sub} | - | - | {status} |")
    for shop in sorted(data["tistory_shops"], key=lambda item: item["shop_number"]):
        status = display_status(shop.get("status", "session_waiting"))
        if shop.get("retained_metrics"):
            status += "; 이전 방문자 수 유지"
        today = metric_cell(shop.get("today_visitors"), shop.get("status", "session_waiting"))
        total = metric_cell(shop.get("total_visitors"), shop.get("status", "session_waiting"))
        lines.append(
            f"| Tistory | {shop['shop_number']}호점: {markdown_cell(shop['title'])} | {markdown_cell(shop['topic'])} | - | - | - | - | - | {today} | {total} | {status} |"
        )
    diagnostics = data.get("collector_diagnostics", {})
    http_errors = diagnostics.get("http_errors", [])
    if http_errors or diagnostics.get("youtube_page_checks_skipped_by_interval"):
        lines.extend(["", "## 공개 페이지 확인 상태", ""])
        for error in http_errors:
            lines.append(f"- {markdown_cell(error.get('domain'))} {markdown_cell(error.get('request_type'))}: HTTP {markdown_cell(error.get('status_code'))}")
        interval = diagnostics.get("youtube_page_check_interval_minutes", 60)
        if interval == 120:
            lines.append("- 연속 HTTP 429에 따라 이후 YouTube HTML 페이지 확인 간격을 120분으로 낮춤")
        if diagnostics.get("youtube_page_checks_skipped_by_interval"):
            lines.append(f"- 이번 회차 YouTube HTML 페이지 확인 건너뜀 (현재 간격 {interval}분)")
        streak = diagnostics.get("consecutive_youtube_429_page_cycles", 0)
        if streak:
            lines.append(f"- 연속 HTTP 429 페이지 확인 회차: {streak}")
    lines.extend([
        "",
        "## Tistory 최신 공개 글 (RSS)",
        "",
        "| 호점 | 제목 | URL | pub_date | 상태 |",
        "| ---: | --- | --- | --- | --- |",
    ])
    for post in sorted(data.get("posts", []), key=lambda item: item["shop_number"]):
        title = markdown_cell(post.get("title") or "최신 글 없음")
        url = markdown_cell(post.get("url") or "")
        pub_date = markdown_cell(post.get("pub_date") or "")
        status = display_status(post.get("status", "public_feed_unavailable"))
        lines.append(f"| {post['shop_number']}호점 | {title} | {url} | {pub_date} | {status} |")
    return "\n".join(lines) + "\n"


def validate(data: dict[str, Any]) -> None:
    if data.get("schema_version") != SCHEMA_VERSION or data.get("timezone") != TIMEZONE:
        raise ValueError("Schema version or timezone is invalid")
    measured_at = datetime.fromisoformat(data["measured_at"])
    if measured_at.utcoffset() is None:
        raise ValueError("measured_at must include the Asia/Seoul offset")
    if len(data.get("channels", [])) != 5:
        raise ValueError("Expected all five YouTube channels")
    for channel in data["channels"]:
        for key in ("subscribers",):
            value = channel.get(key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ValueError(f"Invalid {key} value")
        for video in channel.get("videos", []):
            for key in ("views", "likes"):
                value = video.get(key)
                if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                    raise ValueError(f"Invalid video {key} value")
            if video.get("format") not in (None, "shorts", "long"):
                raise ValueError("Invalid video format")
            if video.get("format_status") not in ("ok", "public_format_unavailable", "previous_value_retained"):
                raise ValueError("Invalid video format status")
            if video.get("format") is None and video.get("format_status") == "ok":
                raise ValueError("Missing video format cannot have format_status=ok")
            if video.get("format") is not None and video.get("format_status") not in ("ok", "previous_value_retained"):
                raise ValueError("Available video format must be marked ok or previous_value_retained")
            if video.get("format_status") == "previous_value_retained" and "format" not in video.get("retained_metrics", []):
                raise ValueError("Retained video format must be named in retained_metrics")
            published_at = video.get("published_at")
            published_at_status = video.get("published_at_status")
            if published_at_status not in ("ok", "previous_value_retained", "public_timestamp_unavailable"):
                raise ValueError("Invalid published_at status")
            if published_at is None:
                if published_at_status != "public_timestamp_unavailable":
                    raise ValueError("Missing published_at requires an unavailable status")
            elif not isinstance(published_at, str) or published_at_status not in ("ok", "previous_value_retained"):
                raise ValueError("Available published_at requires an ok or retained status")
            else:
                try:
                    published_dt = datetime.fromisoformat(published_at.replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ValueError("Invalid published_at timestamp") from exc
                if published_dt.utcoffset() is None:
                    raise ValueError("published_at must include a timezone")
            if (video.get("views") is None or video.get("likes") is None) and video.get("status") == "ok":
                raise ValueError("Missing video metrics cannot have status=ok")
            http_status_code = video.get("http_status_code")
            if http_status_code is not None and (
                isinstance(http_status_code, bool)
                or not isinstance(http_status_code, int)
                or not 100 <= http_status_code <= 599
            ):
                raise ValueError("Invalid video HTTP status code")
    shops = data.get("tistory_shops", [])
    if [shop.get("shop_number") for shop in sorted(shops, key=lambda x: x.get("shop_number", 0))] != [1, 2, 3, 4, 5]:
        raise ValueError("Expected Tistory shops 1 through 5 exactly once")
    for shop in shops:
        for key in ("today_visitors", "total_visitors"):
            value = shop.get(key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < 0):
                raise ValueError(f"Invalid Tistory {key} value")
        if (shop.get("today_visitors") is None or shop.get("total_visitors") is None) and shop.get("status") not in ("session_waiting", "public_page_blocked"):
            raise ValueError("Missing Tistory visitor metrics require an unavailable status")
    posts = data.get("posts", [])
    if [post.get("shop_number") for post in sorted(posts, key=lambda x: x.get("shop_number", 0))] != [1, 2, 3, 4, 5]:
        raise ValueError("Expected one RSS post row for each Tistory shop")
    for post in posts:
        for key in ("title", "url", "pub_date"):
            value = post.get(key)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"Invalid RSS {key} value")
        if post.get("status") == "ok" and not all(post.get(key) for key in ("title", "url", "pub_date")):
            raise ValueError("Complete RSS post requires title, url, and pub_date")
        if post.get("status") == "empty_feed" and any(post.get(key) is not None for key in ("title", "url", "pub_date")):
            raise ValueError("Empty RSS feed must not invent post fields")
    diagnostics = data.get("collector_diagnostics")
    if diagnostics is not None:
        if not isinstance(diagnostics, dict):
            raise ValueError("collector_diagnostics must be an object")
        errors = diagnostics.get("http_errors", [])
        if not isinstance(errors, list):
            raise ValueError("collector_diagnostics.http_errors must be a list")
        for error in errors:
            code = error.get("status_code") if isinstance(error, dict) else None
            if (
                not isinstance(error, dict)
                or not isinstance(error.get("domain"), str)
                or not isinstance(error.get("request_type"), str)
                or isinstance(code, bool)
                or not isinstance(code, int)
                or not 100 <= code <= 599
            ):
                raise ValueError("Invalid HTTP error diagnostic")
        for key in ("youtube_page_checks_skipped_by_interval", "http_429_throttle_activated_this_cycle"):
            value = diagnostics.get(key)
            if value is not None and not isinstance(value, bool):
                raise ValueError(f"Invalid collector diagnostic flag: {key}")
        interval = diagnostics.get("youtube_page_check_interval_minutes")
        if interval is not None and interval not in (60, 120):
            raise ValueError("Invalid YouTube page-check interval")
        streak = diagnostics.get("consecutive_youtube_429_page_cycles")
        if streak is not None and (isinstance(streak, bool) or not isinstance(streak, int) or streak < 0):
            raise ValueError("Invalid YouTube HTTP 429 streak")


def merge_preserving_unavailable(
    current: dict[str, Any], prior_snapshots: list[dict[str, Any]]
) -> dict[str, Any]:
    """Merge the latest prior metrics wherever this cycle returned null.

    The snapshots are newest first. Fresh non-null values win; null metrics retain
    the newest earlier non-null value and record that carry-forward. Unavailable
    feeds also keep their last-known video or post rows while retaining current
    feed statuses. Unreported top-level fields survive unchanged.
    """
    import copy

    merged: dict[str, Any] = {}
    for snapshot in reversed(prior_snapshots):
        merged.update(copy.deepcopy(snapshot))
    merged.update(copy.deepcopy(current))

    def prior_rows(section: str, key: str, value: Any) -> Iterator[dict[str, Any]]:
        for snapshot in prior_snapshots:
            rows = snapshot.get(section)
            if isinstance(rows, list):
                for row in rows:
                    if isinstance(row, dict) and row.get(key) == value:
                        yield row

    def retain_non_null_metrics(
        row: dict[str, Any], old_rows: list[dict[str, Any]], metric_keys: tuple[str, ...]
    ) -> list[str]:
        """Use the newest prior non-null metric when this cycle did not return one."""
        retained: list[str] = []
        row.pop("retained_metrics", None)
        for key in metric_keys:
            if row.get(key) is not None:
                continue
            for old in old_rows:
                value = old.get(key)
                if value is not None:
                    row[key] = copy.deepcopy(value)
                    retained.append(key)
                    if key == "format":
                        row["format_status"] = "previous_value_retained"
                    break
        if retained:
            row["retained_metrics"] = retained
        return retained

    merged_channels: list[dict[str, Any]] = []
    for fresh in current.get("channels", []):
        row = copy.deepcopy(fresh)
        old_rows = list(prior_rows("channels", "handle", row.get("handle")))
        for old in old_rows:
            for key, value in old.items():
                row.setdefault(key, copy.deepcopy(value))
        retain_non_null_metrics(row, old_rows, ("subscribers",))
        feed_unavailable = row.get("status") == "public_feed_unavailable"
        if feed_unavailable and not row.get("videos"):
            for old in old_rows:
                if isinstance(old.get("videos"), list) and old["videos"]:
                    row["videos"] = copy.deepcopy(old["videos"])
                    break
        video_rows_by_id: dict[str, list[dict[str, Any]]] = {}
        for old in old_rows:
            for old_video in old.get("videos", []):
                video_rows_by_id.setdefault(old_video.get("video_id", ""), []).append(old_video)
        for video in row.get("videos", []):
            old_video_rows = video_rows_by_id.get(video.get("video_id", ""), [])
            retain_non_null_metrics(video, old_video_rows, ("views", "likes", "format"))
            current_published_at = video.get("published_at")
            if current_published_at is None:
                for old_video in old_video_rows:
                    prior_published_at = old_video.get("published_at")
                    if prior_published_at is not None:
                        video["published_at"] = copy.deepcopy(prior_published_at)
                        break
            if video.get("published_at") is None:
                video["published_at"] = None
                video["published_at_status"] = "public_timestamp_unavailable"
            elif feed_unavailable or current_published_at is None:
                video["published_at_status"] = "previous_value_retained"
            else:
                video["published_at_status"] = "ok"
            if feed_unavailable:
                video["status"] = "public_feed_unavailable"
                retained = [key for key in ("views", "likes", "format") if video.get(key) is not None]
                if retained:
                    video["retained_metrics"] = retained
                else:
                    video.pop("retained_metrics", None)
                video["format_status"] = (
                    "previous_value_retained" if video.get("format") is not None
                    else "public_format_unavailable"
                )
        merged_channels.append(row)
    if "channels" in current:
        merged["channels"] = merged_channels

    merged_shops: list[dict[str, Any]] = []
    for fresh in current.get("tistory_shops", []):
        row = copy.deepcopy(fresh)
        old_rows = list(prior_rows("tistory_shops", "shop_number", row.get("shop_number")))
        for old in old_rows:
            for key, value in old.items():
                row.setdefault(key, copy.deepcopy(value))
        retain_non_null_metrics(row, old_rows, ("today_visitors", "total_visitors"))
        merged_shops.append(row)
    if "tistory_shops" in current:
        merged["tistory_shops"] = merged_shops

    if isinstance(current.get("naver_blog"), dict):
        blog = copy.deepcopy(current["naver_blog"])
        old_blogs = [snapshot["naver_blog"] for snapshot in prior_snapshots if isinstance(snapshot.get("naver_blog"), dict)]
        for old in old_blogs:
            for key, value in old.items():
                blog.setdefault(key, copy.deepcopy(value))
        retain_non_null_metrics(blog, old_blogs, ("today_visitors", "total_visitors"))
        if blog.get("status") == "rss":
            blog["posts_status"] = "ok"
        elif blog.get("status") in ("public_feed_unavailable", "public_feed_blocked", "session_waiting", "feed_item_incomplete"):
            for old in old_blogs:
                old_posts = old.get("posts")
                if isinstance(old_posts, list) and old_posts:
                    blog["posts"] = copy.deepcopy(old_posts)
                    blog["posts_status"] = "previous_value_retained"
                    blog["posts_note"] = "RSS 확인 불가 · 이전 글 목록 유지"
                    break
        merged["naver_blog"] = blog

    merged_posts: list[dict[str, Any]] = []
    for fresh in current.get("posts", []):
        row = copy.deepcopy(fresh)
        old_rows = list(prior_rows("posts", "shop_number", row.get("shop_number")))
        for old in old_rows:
            for key, value in old.items():
                row.setdefault(key, copy.deepcopy(value))
        if row.get("status") == "public_feed_unavailable":
            for key in ("title", "url", "pub_date"):
                if not row.get(key):
                    for old in old_rows:
                        if old.get(key):
                            row[key] = copy.deepcopy(old[key])
                            break
        merged_posts.append(row)
    if "posts" in current:
        merged["posts"] = merged_posts
    return merged


def load_prior_snapshots(paths: list[Path]) -> list[dict[str, Any]]:
    snapshots: list[dict[str, Any]] = []
    seen: set[Path] = set()
    for path in paths:
        resolved = path.resolve()
        if resolved in seen or not resolved.is_file():
            continue
        seen.add(resolved)
        with resolved.open(encoding="utf-8") as handle:
            value = json.load(handle)
        if isinstance(value, dict):
            snapshots.append(value)
    snapshots.sort(key=lambda item: item.get("measured_at", ""), reverse=True)
    return snapshots


def load_monitor_state(state_path: Path) -> dict[str, Any]:
    default = {
        "version": 1,
        "consecutive_youtube_429_page_cycles": 0,
        "youtube_page_check_interval_minutes": 60,
        "last_youtube_page_check_at": None,
    }
    if not state_path.exists():
        return default
    with state_path.open(encoding="utf-8") as handle:
        state = json.load(handle)
    if not isinstance(state, dict) or state.get("version") != 1:
        raise ValueError("Invalid YouTube page-check monitor state")
    count = state.get("consecutive_youtube_429_page_cycles")
    interval = state.get("youtube_page_check_interval_minutes")
    last_check = state.get("last_youtube_page_check_at")
    if not isinstance(count, int) or count < 0 or interval not in (60, 120):
        raise ValueError("Invalid YouTube page-check monitor counters")
    if last_check is not None:
        parsed = datetime.fromisoformat(last_check)
        if parsed.utcoffset() is None:
            raise ValueError("last_youtube_page_check_at must include a timezone")
    return {
        "version": 1,
        "consecutive_youtube_429_page_cycles": count,
        "youtube_page_check_interval_minutes": interval,
        "last_youtube_page_check_at": last_check,
    }


def should_skip_youtube_pages(state: dict[str, Any], now: datetime) -> bool:
    if state.get("youtube_page_check_interval_minutes") != 120:
        return False
    last_check = state.get("last_youtube_page_check_at")
    if not last_check:
        return False
    previous = datetime.fromisoformat(last_check)
    return now < previous + timedelta(minutes=120)


def update_monitor_state(
    state: dict[str, Any],
    cycle_started_at: datetime,
    page_check_attempted: bool,
    page_http_429: bool,
) -> tuple[dict[str, Any], bool]:
    updated = dict(state)
    old_count = int(state.get("consecutive_youtube_429_page_cycles", 0))
    if not page_check_attempted:
        return updated, False
    new_count = old_count + 1 if page_http_429 else 0
    interval = 120 if new_count >= 3 else 60
    updated.update({
        "version": 1,
        "consecutive_youtube_429_page_cycles": new_count,
        "youtube_page_check_interval_minutes": interval,
        "last_youtube_page_check_at": cycle_started_at.isoformat(timespec="seconds"),
    })
    return updated, old_count < 3 <= new_count


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(path.name + ".tmp")
    temp_path.write_text(text, encoding="utf-8")
    os.replace(temp_path, path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--board", default="/downloads/live_stats_board.md")
    parser.add_argument("--json-output", default="/downloads/live_stats.json")
    parser.add_argument("--spacing", type=float, default=MIN_REQUEST_SPACING_SECONDS)
    parser.add_argument(
        "--prior-json", type=Path, action="append", default=[],
        help="Additional prior snapshot to consult when a feed or metric is unavailable; may be repeated.",
    )
    args = parser.parse_args()

    board_path = Path(args.board)
    json_path = Path(args.json_output)
    state_path = Path(__file__).resolve().parent / ".live_stats_collection_state.json"
    monitor_state = load_monitor_state(state_path)
    cycle_started_at = datetime.now(ZoneInfo(TIMEZONE))
    skip_youtube_pages = should_skip_youtube_pages(monitor_state, cycle_started_at)

    prior_paths = list(args.prior_json)
    if json_path.is_file():
        prior_paths.append(json_path)
    persistent_prior = Path(__file__).resolve().parent / "channel-stats" / "live_stats.json"
    if persistent_prior.is_file():
        prior_paths.append(persistent_prior)
    prior_snapshots = load_prior_snapshots(prior_paths)

    data = collect_data(
        args.spacing,
        skip_youtube_pages=skip_youtube_pages,
        page_check_interval_minutes=monitor_state["youtube_page_check_interval_minutes"],
        consecutive_429_cycles=monitor_state["consecutive_youtube_429_page_cycles"],
    )
    data = merge_preserving_unavailable(data, prior_snapshots)
    diagnostics = data.get("collector_diagnostics", {})
    request_counts = diagnostics.get("request_counts", {})
    page_check_attempted = not skip_youtube_pages and any(
        request_counts.get(kind, 0) > 0 for kind in ("channel_page", "shorts_page")
    )
    page_http_429 = any(
        error.get("domain") == "youtube.com"
        and error.get("request_type") in ("channel_page", "shorts_page")
        and error.get("status_code") == 429
        for error in diagnostics.get("http_errors", [])
    )
    monitor_state, notify_main_due_to_429_streak = update_monitor_state(
        monitor_state, cycle_started_at, page_check_attempted, page_http_429
    )
    diagnostics.update({
        "youtube_page_checks_skipped_by_interval": skip_youtube_pages,
        "youtube_page_check_interval_minutes": monitor_state["youtube_page_check_interval_minutes"],
        "consecutive_youtube_429_page_cycles": monitor_state["consecutive_youtube_429_page_cycles"],
        "http_429_throttle_activated_this_cycle": notify_main_due_to_429_streak,
    })
    data["collector_diagnostics"] = diagnostics
    validate(data)
    board_text = render_board(data)
    json_text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    atomic_write(board_path, board_text)
    atomic_write(json_path, json_text)
    atomic_write(state_path, json.dumps(monitor_state, ensure_ascii=False, indent=2) + "\n")

    print(f"measured_at={data['measured_at']}")
    print(f"channels={len(data['channels'])} videos={sum(len(c['videos']) for c in data['channels'])}")
    print(f"tistory_shops={len(data['tistory_shops'])}")
    print(f"latest_posts={len(data['posts'])}")
    print(f"youtube_page_check_interval_minutes={monitor_state['youtube_page_check_interval_minutes']}")
    print(f"consecutive_youtube_429_page_cycles={monitor_state['consecutive_youtube_429_page_cycles']}")
    print(f"notify_main_due_to_429_streak={str(notify_main_due_to_429_streak).lower()}")
    print(f"wrote={board_path}")
    print(f"wrote={json_path}")
    for channel in data["channels"]:
        print(f"{channel['handle']}: subscribers={channel['subscribers']} status={channel['status']} videos={len(channel['videos'])}")
    for shop in data["tistory_shops"]:
        print(f"shop{shop['shop_number']}: today={shop['today_visitors']} total={shop['total_visitors']} status={shop['status']}")
    for post in data["posts"]:
        print(f"post shop{post['shop_number']}: pub_date={post['pub_date']} status={post['status']}")


if __name__ == "__main__":
    main()
