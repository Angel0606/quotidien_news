"""Récupération des flux RSS / Atom."""

from __future__ import annotations

import html
import random
import re
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any

import feedparser
import requests

USER_AGENT = "Mozilla/5.0 (compatible; quotidien-news/1.0; RSS reader)"
SUMMARY_MAX = 400

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def clean_text(value: str | None) -> str:
    """Retire le HTML, décode les entités et normalise les espaces."""
    if not value:
        return ""
    return _WS_RE.sub(" ", html.unescape(_TAG_RE.sub(" ", value))).strip()


def truncate(text: str, limit: int = SUMMARY_MAX) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.") + "…"


def entry_datetime(entry: Any, fallback: datetime) -> datetime:
    for key in ("published_parsed", "updated_parsed"):
        parsed = entry.get(key)
        if parsed:
            return datetime(*parsed[:6], tzinfo=timezone.utc)
    return fallback


def parse_feed(
    content: bytes,
    source: dict[str, Any],
    now: datetime,
    max_age_days: int,
    ai_filter: Callable[[str], bool] | None = None,
) -> list[dict[str, Any]]:
    """Transforme le contenu d'un flux en liste d'articles."""
    feed = feedparser.parse(content)
    cutoff = now - timedelta(days=max_age_days)
    items = []
    for entry in feed.entries:
        title = clean_text(entry.get("title"))
        link = (entry.get("link") or "").strip()
        # Sécurité : on n'accepte que des liens web classiques (pas de « javascript: », « data: »…)
        if not title or not link.lower().startswith(("https://", "http://")):
            continue

        published = entry_datetime(entry, now)
        if published < cutoff:
            continue
        if published > now:
            published = now

        # Google News indique le vrai média dans <source> et l'ajoute au titre.
        publisher = clean_text((entry.get("source") or {}).get("title")) or source["name"]
        suffix = " - " + publisher
        if publisher != source["name"] and title.endswith(suffix):
            title = title[: -len(suffix)].rstrip()

        summary = ""
        if source.get("summary", True):
            summary = clean_text(entry.get("summary") or entry.get("description"))
            if summary.startswith(title):
                summary = summary[len(title):].strip()
            summary = truncate(summary)

        if source.get("filter") == "ai" and ai_filter and not ai_filter(f"{title} {summary}"):
            continue

        items.append(
            {
                "title": title,
                "link": link,
                "summary": summary,
                "published": published.isoformat(timespec="seconds"),
                "source": source["name"],
                "publisher": publisher,
                "category": source["category"],
                "weight": source["weight"],
            }
        )
    return items


def fetch_source(
    source: dict[str, Any],
    session: requests.Session,
    now: datetime,
    max_age_days: int,
    ai_filter: Callable[[str], bool] | None = None,
    timeout: int = 20,
) -> list[dict[str, Any]]:
    response = session.get(source["url"], timeout=timeout)
    if response.status_code == 429:  # Google News : trop de demandes d'un coup
        time.sleep(random.uniform(4, 10))
        response = session.get(source["url"], timeout=timeout)
    response.raise_for_status()
    return parse_feed(response.content, source, now, max_age_days, ai_filter)


def fetch_all(
    sources: list[dict[str, Any]],
    now: datetime,
    max_age_days: int = 14,
    ai_filter: Callable[[str], bool] | None = None,
    workers: int = 8,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Récupère toutes les sources en parallèle.

    Une source en panne ne bloque pas les autres : elle est signalée dans le rapport.
    """
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT

    def run(source: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        try:
            items = fetch_source(source, session, now, max_age_days, ai_filter)
            return items, {"name": source["name"], "ok": True, "count": len(items), "error": ""}
        except Exception as exc:  # noqa: BLE001 - on veut continuer quoi qu'il arrive
            return [], {"name": source["name"], "ok": False, "count": 0, "error": f"{type(exc).__name__}: {exc}"[:200]}

    items: list[dict[str, Any]] = []
    report: list[dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for source_items, source_report in pool.map(run, sources):
            items.extend(source_items)
            report.append(source_report)
    return items, report
