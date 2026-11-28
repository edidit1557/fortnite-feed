"""Fortnite news (fortnite.com/news) for the Steam feed: title, image, date and the first
lines of each article.

fortnite.com is a React Router app. Its HTML pages sit behind a bot check, but the same
loader data is served as `<path>.data` (React Router "single fetch", turbo-stream format)
and robots.txt allows /news. Only the news list (once per run) and articles not seen
before are requested.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

log = logging.getLogger(__name__)

SITE = "https://www.fortnite.com"
LANG = "ko"
USER_AGENT = "FortniteGameplayFeed/3.0 (GitHub Actions; gameplay RSS)"
MAX_SITE_NEWS = 20
EXCERPT_LINES = 4
KST = timezone(timedelta(hours=9))

# turbo-stream constants for values that are not stored in the flat array.
_SPECIAL = {-1: None, -2: float("nan"), -3: float("-inf"), -4: -0.0, -5: None, -6: float("inf"), -7: None}


class NewsFormatError(ValueError):
    pass


def decode_turbo_stream(text: str) -> Any:
    """Decode React Router's single-fetch payload (turbo-stream): a flat JSON array where
    objects map "_<key index>" to value indices and arrays hold value indices."""
    try:
        flat = json.loads(text.split("\n", 1)[0])
    except ValueError as exc:
        raise NewsFormatError(f"not a turbo-stream payload: {exc}") from exc
    if not isinstance(flat, list) or not flat:
        raise NewsFormatError("empty turbo-stream payload")
    memo: dict[int, Any] = {}

    def value(index: int) -> Any:
        if index < 0:
            return _SPECIAL.get(index)
        if index in memo:
            return memo[index]
        raw = flat[index]
        if isinstance(raw, dict):
            obj: dict[str, Any] = {}
            memo[index] = obj
            for key, ref in raw.items():
                obj[str(flat[int(key[1:])])] = value(ref)
            return obj
        if isinstance(raw, list):
            if raw and isinstance(raw[0], str):  # typed value (date, promise, …): not used here
                return {"$type": raw[0], "args": raw[1:]}
            arr: list[Any] = []
            memo[index] = arr
            arr.extend(value(ref) for ref in raw)
            return arr
        return raw

    return value(0)


def route_data(payload: Any, route: str) -> dict[str, Any]:
    data = ((payload or {}).get(route) or {}).get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise NewsFormatError(f"no loader data for {route}")
    return data


def _get(session: Any, path: str) -> str:
    import requests

    resp = (session or requests).get(f"{SITE}{path}.data", params={"lang": LANG}, timeout=30,
                                     headers={"User-Agent": USER_AGENT})
    resp.raise_for_status()
    resp.encoding = "utf-8"
    return resp.text


def parse_news_list(payload: Any) -> list[dict[str, Any]]:
    """The news page's first page in page order (featured cards, then recent ones)."""
    data = route_data(payload, "routes/news._index")
    entries = list(data.get("featuredNewsItems") or [])
    if data.get("heroNewsItem"):
        entries.insert(0, data["heroNewsItem"])
    entries += (data.get("recentNewsItems") or {}).get("newsItems") or []
    listed, seen = [], set()
    for entry in entries:
        slug = entry.get("slug") or entry.get("link") or ""
        if entry.get("external") or not slug.startswith("/news/") or slug in seen:
            continue
        seen.add(slug)
        listed.append({"slug": slug, "title": " ".join(str(entry.get("heading") or "").split()),
                       "image": entry.get("imgSrc")})
    if not listed:
        raise NewsFormatError("news list is empty")
    return listed


def _text(node: Any) -> str:
    if isinstance(node, dict):
        if "text" in node and not node.get("children"):
            return str(node.get("text") or "")
        return "".join(_text(child) for child in node.get("children") or [])
    return ""


def _blocks(node: Any, bullet: bool = False):
    """Lines of a rich-text tree: each paragraph/heading is one line; list items get "- "."""
    if not isinstance(node, dict):
        return
    kind = str(node.get("type") or "")
    if kind == "list-item":
        bullet = True
    if kind in ("paragraph", "block-quote") or kind.startswith("heading"):  # inline content only
        line = " ".join(_text(node).split())
        if line:
            yield ("- " + line) if bullet else line
        return
    for child in node.get("children") or []:
        yield from _blocks(child, bullet)


def article_lines(sections: list[Any], limit: int = EXCERPT_LINES) -> list[str]:
    lines: list[str] = []
    for section in sections or []:
        if not isinstance(section, dict) or section.get("__typename") != "ElementRichText":
            continue
        raw = ((section.get("text") or {}).get("raw")) or {}
        for line in _blocks(raw):
            lines.append(line)
            if len(lines) >= limit:
                return lines
    return lines


def parse_article(payload: Any) -> dict[str, Any]:
    article = route_data(payload, "routes/news.$").get("newsArticle")
    if not isinstance(article, dict):
        raise NewsFormatError("no newsArticle")
    lines = article_lines(article.get("sections") or [])
    if not lines and (article.get("seo") or {}).get("description"):
        lines = [str(article["seo"]["description"]).strip()]
    return {"date": article.get("publishedDate"), "title": " ".join(str(article.get("title") or "").split()),
            "image": (article.get("asset") or {}).get("url"), "lines": lines}


def fetch_news_list(session: Any = None) -> list[dict[str, Any]] | None:
    try:
        return parse_news_list(decode_turbo_stream(_get(session, "/news")))
    except Exception as exc:
        log.warning("Could not read the fortnite.com news list; keeping the previous news: %s", exc)
        return None


def fetch_article(slug: str, session: Any = None) -> dict[str, Any] | None:
    try:
        return parse_article(decode_turbo_stream(_get(session, slug)))
    except Exception as exc:
        log.warning("Could not read news article %s (retried next run): %s", slug, exc)
        return None


def published_time(date: str | None, now: datetime, index: int) -> str:
    """Article date at noon KST (never later than now), one second earlier per page position
    so readers that sort by time keep the page's order within a day."""
    moment = now
    try:
        day = datetime.strptime(str(date), "%Y-%m-%d")
        moment = min(now, day.replace(hour=12, tzinfo=KST).astimezone(timezone.utc))
    except ValueError:
        pass
    return (moment - timedelta(seconds=index)).isoformat().replace("+00:00", "Z")


def update_site_news(known: dict[str, dict[str, Any]], listed: list[dict[str, Any]] | None, now: str,
                     fetch: Callable[[str], dict[str, Any] | None]) -> dict[str, dict[str, Any]]:
    """Add articles new on the news page (one article request each); keep the newest MAX_SITE_NEWS.

    Articles stay after they leave the first page; a failed list read changes nothing."""
    if listed is None:
        return known
    current = datetime.fromisoformat(now.replace("Z", "+00:00"))
    news = dict(known)
    for index, entry in enumerate(listed):
        if entry["slug"] in news:
            continue
        article = fetch(entry["slug"])
        if article is None:
            continue
        news[entry["slug"]] = {
            "title": entry["title"] or article["title"],
            "image": article.get("image") or entry.get("image"),
            "published": published_time(article.get("date"), current, index),
            "excerpt": article["lines"],
        }
    newest = sorted(news.items(), key=lambda kv: (kv[1]["published"], kv[0]), reverse=True)[:MAX_SITE_NEWS]
    return dict(sorted(newest))


def site_news_items(news: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Feed-only items (never on the site pages): title, image, date and the article's first lines."""
    return [{
        "guid": "fortnite-news-" + slug.rsplit("/", 1)[-1],
        "kind": "news",
        "title": entry["title"],
        "published": entry["published"],
        "description": "\n".join(entry.get("excerpt") or []),
        "image": entry.get("image"),
        "link": f"{SITE}{slug}?lang={LANG}",
    } for slug, entry in news.items()]
