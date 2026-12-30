"""Génération du site statique (HTML + flux RSS)."""

from __future__ import annotations

import shutil
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader

from .config import STATIC_DIR, TEMPLATES_DIR

PARIS = ZoneInfo("Europe/Paris")
MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]
DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]

LAUNCH_DAYS = 7
NEWS_HOURS = 48
SURVEY_DAYS = 30
NEWS_LIMIT = 60
NEWS_PER_SOURCE = 8  # variété : pas plus de N articles d'une même source
LAUNCH_LIMIT = 30
SURVEY_LIMIT = 15
FEED_DAYS = 30


def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def date_fr(iso: str) -> str:
    d = _dt(iso).astimezone(PARIS)
    return f"{d.day} {MONTHS[d.month - 1]} {d:%H:%M}"


def day_fr(d: datetime) -> str:
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS[d.month - 1]} {d.year}"


def ago(iso: str, now: datetime) -> str:
    delta = now - _dt(iso)
    hours = int(delta.total_seconds() // 3600)
    if hours < 1:
        return "à l'instant"
    if hours < 24:
        return f"il y a {hours} h"
    days = hours // 24
    return "hier" if days == 1 else f"il y a {days} j"


def rfc822(iso: str) -> str:
    return _dt(iso).strftime("%a, %d %b %Y %H:%M:%S %z")


def week_key(iso: str) -> str:
    year, week, _ = _dt(iso).astimezone(PARIS).isocalendar()
    return f"{year}-S{week:02d}"


def week_label(key: str) -> str:
    year, week = key.split("-S")
    monday = datetime.fromisocalendar(int(year), int(week), 1)
    sunday = monday + timedelta(days=6)
    return f"Semaine {int(week)} · du {monday.day} {MONTHS[monday.month - 1]} au {sunday.day} {MONTHS[sunday.month - 1]} {sunday.year}"


def _by_score(articles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(articles, key=lambda a: (a.get("score", 0), a["published"]), reverse=True)


def _diverse(articles: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Garde au plus NEWS_PER_SOURCE articles par source. Les recherches Google News
    (poids 0, médias très variés) ne passent qu'après les sources fiables."""
    counts: dict[str, int] = defaultdict(int)
    kept, fallback = [], []
    for a in articles:
        if counts[a["source"]] >= NEWS_PER_SOURCE:
            continue
        counts[a["source"]] += 1
        (kept if a.get("weight", 1) > 0 else fallback).append(a)
    return kept + fallback


def _recent(articles: list[dict[str, Any]], now: datetime, delta: timedelta) -> list[dict[str, Any]]:
    return [a for a in articles if now - _dt(a["published"]) <= delta]


def views(store: dict[str, Any], agents_cfg: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Prépare les données de chaque partie du site."""
    articles = list(store["articles"].values())

    launches = [a for a in _recent(articles, now, timedelta(days=LAUNCH_DAYS)) if a.get("launch")]
    launches.sort(key=lambda a: (a.get("new_agent", False), a["published"], a.get("score", 0)), reverse=True)

    news = _diverse(_by_score(_recent(articles, now, timedelta(hours=NEWS_HOURS))))

    survey_news = [a for a in _recent(articles, now, timedelta(days=SURVEY_DAYS)) if a.get("survey")]
    survey_news.sort(key=lambda a: a["published"], reverse=True)

    usages = agents_cfg.get("usages", [])
    by_usage: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for agent in agents_cfg.get("agents", []):
        by_usage[agent["usage"]].append(agent)
    table = [{"label": u["label"], "agents": by_usage.get(u["id"], [])} for u in usages if by_usage.get(u["id"])]

    weeks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in articles:
        weeks[week_key(a["published"])].append(a)

    feed_items = [a for a in _recent(articles, now, timedelta(days=FEED_DAYS)) if a.get("launch")]
    feed_items.sort(key=lambda a: a["published"], reverse=True)

    return {
        "launches": launches[:LAUNCH_LIMIT],
        "news": news[:NEWS_LIMIT],
        "news_total": len(news),
        "survey_news": survey_news[:SURVEY_LIMIT],
        "table": table,
        "weeks": dict(sorted(weeks.items(), reverse=True)),
        "feed_items": feed_items,
    }


def _environment() -> Environment:
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR), autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.filters["date_fr"] = date_fr
    env.filters["rfc822"] = rfc822
    env.filters["week_label"] = week_label
    return env


def _group_by_day(articles: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    days: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in articles:
        days[_dt(a["published"]).astimezone(PARIS).date().isoformat()].append(a)
    return [
        (day_fr(datetime.fromisoformat(day)), _by_score(items))
        for day, items in sorted(days.items(), reverse=True)
    ]


def build_site(
    store: dict[str, Any],
    agents_cfg: dict[str, Any],
    site_cfg: dict[str, Any],
    out_dir: Path,
    now: datetime,
    source_count: int = 0,
) -> Path:
    """Écrit le site complet dans `out_dir` (vidé au préalable). Renvoie le chemin de index.html."""
    v = views(store, agents_cfg, now)
    env = _environment()
    common = {
        "site": site_cfg,
        "now": now,
        "updated": date_fr(now.isoformat()),
        "source_count": source_count,
        "agents_updated": agents_cfg.get("updated"),
        "ago": lambda iso: ago(iso, now),
    }

    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "archives").mkdir(parents=True)

    def write(path: Path, template: str, **ctx: Any) -> None:
        path.write_text(env.get_template(template).render(**common, **ctx), encoding="utf-8")

    write(
        out_dir / "index.html",
        "index.html.j2",
        root="",
        launches=v["launches"],
        news=v["news"],
        news_total=v["news_total"],
        survey_news=v["survey_news"],
        table=v["table"],
        surveys=agents_cfg.get("surveys", []),
        leaderboards=agents_cfg.get("leaderboards", []),
    )
    for key, items in v["weeks"].items():
        write(out_dir / "archives" / f"{key}.html", "week.html.j2", root="../", key=key, days=_group_by_day(items), count=len(items))
    write(
        out_dir / "archives" / "index.html",
        "archives.html.j2",
        root="../",
        weeks=[(key, len(items), sum(1 for a in items if a.get("launch"))) for key, items in v["weeks"].items()],
    )
    write(out_dir / "feed.xml", "feed.xml.j2", items=v["feed_items"])

    shutil.copy(STATIC_DIR / "style.css", out_dir / "style.css")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    return out_dir / "index.html"
