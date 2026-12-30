"""Génération du site statique (HTML + flux RSS)."""

from __future__ import annotations

import hashlib
import shutil
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from jinja2 import Environment, FileSystemLoader

from . import store as store_mod
from .config import STATIC_DIR, TEMPLATES_DIR

PARIS = ZoneInfo("Europe/Paris")
MONTHS = ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."]
MONTHS_FULL = ["janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre", "novembre", "décembre"]
DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]

LAUNCH_DAYS = 7
NEWS_HOURS = 48
SURVEY_DAYS = 30
NEWS_LIMIT = 60
NEWS_PER_SOURCE = 8  # variété : pas plus de N articles d'une même source
LAUNCH_LIMIT = 30
SURVEY_LIMIT = 15
FEED_LIMIT = 30
PROMPTING_DAYS = 30
THEME_DAYS = 7
THEME_LIMIT = 25  # articles d'origine, dans la liste repliée
SELECTION_DAYS = 2  # au-delà, on revient aux titres d'origine
THEME_LABELS = {"loi": "⚖️ Lois", "cyber": "🔐 Cyber", "bio": "🧬 Santé et bio"}
PROMPTING_LIMIT = 30
WORDS_PER_MINUTE = 220


# --- Dates en français ----------------------------------------------------------

def _dt(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def date_fr(iso: str) -> str:
    d = _dt(iso).astimezone(PARIS)
    return f"{d.day} {MONTHS[d.month - 1]} {d:%H:%M}"


def day_fr(d: date) -> str:
    return f"{DAYS[d.weekday()]} {d.day} {MONTHS_FULL[d.month - 1]} {d.year}"


def short_day_fr(d: date) -> str:
    return f"{d.day} {MONTHS_FULL[d.month - 1]} {d.year}"


def ago(iso: str, now: datetime) -> str:
    hours = int((now - _dt(iso)).total_seconds() // 3600)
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
    start = f"{monday.day} {MONTHS_FULL[monday.month - 1]}" if monday.month != sunday.month else f"{monday.day}"
    return f"Semaine {int(week)} · du {start} au {sunday.day} {MONTHS_FULL[sunday.month - 1]} {sunday.year}"


# --- Éditions -------------------------------------------------------------------

def _words(value: Any) -> int:
    if isinstance(value, str):
        return len(value.split())
    if isinstance(value, dict):
        return sum(_words(v) for k, v in value.items() if k not in ("articles", "id", "emoji"))
    if isinstance(value, list):
        return sum(_words(v) for v in value)
    return 0


def _used_ids(content: Any) -> list[str]:
    """Identifiants d'articles cités, dans l'ordre d'apparition."""
    found: list[str] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                if k == "articles" and isinstance(v, list):
                    found.extend(i for i in v if i not in found)
                else:
                    walk(v)
        elif isinstance(value, list):
            for v in value:
                walk(v)

    walk(content)
    return found


def edition_view(edition: dict[str, Any]) -> dict[str, Any]:
    """Ajoute à une édition ce qu'il faut pour l'afficher."""
    view = dict(edition)
    if edition["kind"] == "digest":
        d = date.fromisoformat(edition["key"])
        view["url"] = f"digest-{edition['key']}.html"
        view["label"] = day_fr(d)
        view["short_label"] = short_day_fr(d)
        view["tiny_label"] = f"{d.day} {MONTHS[d.month - 1]}"
        view["kind_label"] = "Digest IA"
    elif edition["kind"] == "prompting":
        view["url"] = f"prompting-{edition['key']}.html"
        view["label"] = week_label(edition["key"])
        view["short_label"] = view["label"]
        view["kind_label"] = "Fiche prompting"
    else:
        view["url"] = f"revue-{edition['key']}.html"
        view["label"] = week_label(edition["key"])
        view["short_label"] = view["label"]
        view["kind_label"] = "Revue de la semaine"
    view["minutes"] = max(1, round(_words(edition["content"]) / WORDS_PER_MINUTE))
    view["sources"] = [edition["articles"][i] | {"id": i} for i in _used_ids(edition["content"]) if i in edition["articles"]]
    return view


def episode_view(episode: dict[str, Any]) -> dict[str, Any]:
    minutes, seconds = divmod(int(episode["duration"]), 60)
    return episode | {
        "label": day_fr(date.fromisoformat(episode["key"])),
        "length": f"{minutes} min {seconds:02d}",
        "audio_url": f"podcast/{episode['key']}.mp3",
        "digest_url": f"digest-{episode['key']}.html",
    }


def _month_label(key: str) -> str:
    d = date.fromisoformat(key[:10]) if "-S" not in key else datetime.fromisocalendar(int(key[:4]), int(key[6:]), 7).date()
    return f"{MONTHS_FULL[d.month - 1].capitalize()} {d.year}"


# --- Veille en direct -----------------------------------------------------------

def _recent(articles: list[dict[str, Any]], now: datetime, delta: timedelta) -> list[dict[str, Any]]:
    return [a for a in articles if now - _dt(a["published"]) <= delta]


def views(store: dict[str, Any], agents_cfg: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Prépare les données des pages « veille », « agents » et des archives brutes."""
    articles = list(store["articles"].values())

    launches = [a for a in _recent(articles, now, timedelta(days=LAUNCH_DAYS)) if a.get("launch")]
    launches.sort(key=lambda a: (a.get("new_agent", False), a["published"], a.get("score", 0)), reverse=True)

    news = store_mod.ranked(_recent(articles, now, timedelta(hours=NEWS_HOURS)), NEWS_PER_SOURCE)

    survey_news = [a for a in _recent(articles, now, timedelta(days=SURVEY_DAYS)) if a.get("survey")]
    survey_news.sort(key=lambda a: a["published"], reverse=True)

    prompting_news = store_mod.ranked(
        [a for a in _recent(articles, now, timedelta(days=PROMPTING_DAYS)) if a.get("prompting")], 6
    )

    themes = []
    for theme, label in THEME_LABELS.items():
        found = [a for a in _recent(articles, now, timedelta(days=THEME_DAYS)) if a.get("theme") == theme]
        themes.append(
            {"id": theme, "label": label, "total": len(found), "articles": store_mod.ranked(found, 5)[:THEME_LIMIT]}
        )

    by_usage: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for agent in agents_cfg.get("agents", []):
        by_usage[agent["usage"]].append(agent)
    table = [
        {"label": u["label"], "examples": u.get("examples"), "agents": by_usage[u["id"]]}
        for u in agents_cfg.get("usages", [])
        if by_usage.get(u["id"])
    ]

    weeks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in articles:
        weeks[week_key(a["published"])].append(a)

    return {
        "launches": launches[:LAUNCH_LIMIT],
        "news": news[:NEWS_LIMIT],
        "news_total": len(news),
        "survey_news": survey_news[:SURVEY_LIMIT],
        "prompting_news": prompting_news[:PROMPTING_LIMIT],
        "table": table,
        "themes": themes,
        "weeks": dict(sorted(weeks.items(), reverse=True)),
    }


def _group_by_day(articles: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
    days: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for a in articles:
        days[_dt(a["published"]).astimezone(PARIS).date().isoformat()].append(a)
    return [(day_fr(date.fromisoformat(day)), store_mod.ranked(items, 10_000)) for day, items in sorted(days.items(), reverse=True)]


# --- Écriture du site -----------------------------------------------------------

def num_fr(value: Any, decimals: int = 1) -> str:
    """12.5 → « 12,5 » (format français)."""
    if value is None:
        return "—"
    text = f"{float(value):.{decimals}f}".rstrip("0").rstrip(".") if decimals else f"{float(value):.0f}"
    return text.replace(".", ",")


def usd(value: Any) -> str:
    if value is None:
        return "—"
    v = float(value)
    return (f"{v:.2f}" if v < 10 and v != int(v) else f"{v:.0f}").replace(".", ",") + " $"


def date_short(iso: str | None) -> str:
    if not iso:
        return ""
    d = date.fromisoformat(iso[:10])
    return f"{d.day} {MONTHS[d.month - 1]} {d.year}"


def _environment() -> Environment:
    env = Environment(loader=FileSystemLoader(TEMPLATES_DIR), autoescape=True, trim_blocks=True, lstrip_blocks=True)
    env.filters["date_fr"] = date_fr
    env.filters["num"] = num_fr
    env.filters["usd"] = usd
    env.filters["date_short"] = date_short
    env.filters["rfc822"] = rfc822
    env.filters["week_label"] = week_label
    # Empreinte des fichiers statiques : le navigateur recharge style.css et site.js dès qu'ils changent.
    env.globals["asset_version"] = {
        name: hashlib.sha1((STATIC_DIR / name).read_bytes()).hexdigest()[:10] for name in ("style.css", "site.js")
    }
    return env


def _feed_items(editions: list[dict], site_url: str) -> list[dict[str, Any]]:
    items = []
    for e in editions:
        items.append(
            {
                "title": f"{e['kind_label']} · {e['short_label']} : {e['content']['titre']}",
                "link": site_url + e["url"],
                "guid": f"{e['kind']}-{e['key']}",
                "published": e["generated_at"],
                "description": e["content"].get("chapo", ""),
            }
        )
    return sorted(items, key=lambda i: i["published"], reverse=True)[:FEED_LIMIT]


def filter_counts(launches: list[dict[str, Any]], news: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filtres de la page Veille : clé (reprise dans data-f des lignes), libellé, nombre d'articles."""
    items = {a["id"]: a for a in launches + news}.values()
    counts: Counter[str] = Counter()
    for a in items:
        if a.get("launch"):
            counts["launch"] += 1
            counts["new" if a.get("new_agent") else "update"] += 1
        if a.get("category") == "officiel":
            counts["official"] += 1
        for tag in a.get("tags", []):
            counts["t-" + tag.replace(" ", "-")] += 1
    labels = {"launch": "Lancements", "new": "Nouveaux agents", "update": "Agents connus", "official": "Sources officielles ✓"}
    fixed = [{"key": k, "label": v, "count": counts[k]} for k, v in labels.items() if counts[k]]
    tags = sorted((k for k in counts if k.startswith("t-")), key=lambda k: (-counts[k], k))
    return fixed[:3] + [{"key": k, "label": k[2:].replace("-", " ").capitalize(), "count": counts[k]} for k in tags] + fixed[3:]


def build_site(
    store: dict[str, Any],
    agents_cfg: dict[str, Any],
    site_cfg: dict[str, Any],
    out_dir: Path,
    now: datetime,
    source_count: int = 0,
    digests: list[dict[str, Any]] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    sheets: list[dict[str, Any]] | None = None,
    models_view: dict[str, Any] | None = None,
    prompting_cfg: dict[str, Any] | None = None,
    episodes: list[dict[str, Any]] | None = None,
    podcast_cfg: dict[str, Any] | None = None,
    audio_dir: Path | None = None,
    selections: list[dict[str, Any]] | None = None,
) -> Path:
    """Écrit le site complet dans `out_dir` (vidé au préalable). Renvoie le chemin de index.html."""
    v = views(store, agents_cfg, now)
    digests = [edition_view(e) for e in digests or []]
    reviews = [edition_view(e) for e in reviews or []]
    sheets = [edition_view(e) for e in sheets or []]
    models_view = models_view or {"available": False}
    episodes = [episode_view(e) for e in episodes or []]
    episode_of = {e["key"]: e for e in episodes}
    env = _environment()
    common = {
        "site": site_cfg,
        "now": now,
        "updated": date_fr(now.isoformat()),
        "source_count": source_count,
        "agents_updated": agents_cfg.get("updated"),
        "ago": lambda iso: ago(iso, now),
        "has_review": bool(reviews),
        "has_digest": bool(digests),
    }

    if out_dir.exists():
        shutil.rmtree(out_dir)
    (out_dir / "archives").mkdir(parents=True)

    def write(name: str, template: str, **ctx: Any) -> None:
        root = "../" if "/" in name else ""
        (out_dir / name).write_text(env.get_template(template).render(**common, root=root, **ctx), encoding="utf-8")

    write(
        "index.html",
        "home.html.j2",
        page="accueil",
        digest=digests[0] if digests else None,
        episode=episode_of.get(digests[0]["key"]) if digests else None,
        review=reviews[0] if reviews else None,
        previous=digests[1:6],
        launches=v["launches"][:5],
        launches_total=len(v["launches"]),
        sheet=sheets[0] if sheets else None,
        models=models_view,
        guide=prompting_cfg or {},
    )

    for i, e in enumerate(digests):
        ctx = {
            "page": "digest",
            "edition": e,
            "episode": episode_of.get(e["key"]),
            "newer": digests[i - 1] if i > 0 else None,
            "older": digests[i + 1] if i + 1 < len(digests) else None,
        }
        write(e["url"], "digest.html.j2", **ctx)
        if i == 0:
            write("digest.html", "digest.html.j2", **ctx)

    for i, e in enumerate(reviews):
        ctx = {
            "page": "revue",
            "edition": e,
            "newer": reviews[i - 1] if i > 0 else None,
            "older": reviews[i + 1] if i + 1 < len(reviews) else None,
        }
        write(e["url"], "review.html.j2", **ctx)
        if i == 0:
            write("revue.html", "review.html.j2", **ctx)

    for i, e in enumerate(sheets):
        ctx = {
            "page": "prompting",
            "edition": e,
            "newer": sheets[i - 1] if i > 0 else None,
            "older": sheets[i + 1] if i + 1 < len(sheets) else None,
        }
        write(e["url"], "prompting_sheet.html.j2", **ctx)

    write(
        "modeles.html",
        "models.html.j2",
        page="modeles",
        models=models_view,
        table=v["table"],
        surveys=agents_cfg.get("surveys", []),
        leaderboards=agents_cfg.get("leaderboards", []),
        survey_news=v["survey_news"],
    )
    write("agents.html", "redirect.html.j2", page="modeles", target="modeles.html#agents")
    write(
        "prompting.html",
        "prompting.html.j2",
        page="prompting",
        sheet=sheets[0] if sheets else None,
        sheets=sheets,
        news=v["prompting_news"],
        guide=prompting_cfg or {},
    )
    write(
        "veille.html",
        "veille.html.j2",
        page="veille",
        launches=v["launches"],
        news=v["news"],
        news_total=v["news_total"],
        filters=filter_counts(v["launches"], v["news"]),
        filter_total=len({a["id"] for a in v["launches"] + v["news"]}),
    )

    selection = selections[0] if selections else None
    if selection and now - _dt(selection["generated_at"]) > timedelta(days=SELECTION_DAYS):
        selection = None
    if selection:
        selection = selection | {"label": day_fr(date.fromisoformat(selection["key"]))}
    write("thematiques.html", "themes.html.j2", page="thematiques", themes=v["themes"], selection=selection, episode=episode_of.get(selection["key"]) if selection else None)

    by_month: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for e in digests:
        by_month[_month_label(e["key"])].append(e)
    write(
        "archives.html",
        "editions.html.j2",
        page="archives",
        digest_months=list(by_month.items()),
        reviews=reviews,
        sheets=sheets,
        counts={
            "total": len(digests) + len(reviews) + len(sheets),
            "digests": len(digests),
            "reviews": len(reviews),
            "sheets": len(sheets),
        },
    )

    for key, items in v["weeks"].items():
        write(f"archives/{key}.html", "week.html.j2", page="archives", key=key, days=_group_by_day(items), count=len(items))
    write(
        "archives/index.html",
        "weeks.html.j2",
        page="archives",
        weeks=[(key, len(items), sum(1 for a in items if a.get("launch"))) for key, items in v["weeks"].items()],
    )

    site_url = site_cfg.get("url", "")
    write("feed.xml", "feed.xml.j2", feed_title=f"{site_cfg['title']} : digests et revues", items=_feed_items(digests + reviews + sheets, site_url))
    launch_items = [
        {
            "title": ("[Nouvel agent] " if a.get("new_agent") else "") + a["title"],
            "link": a["link"],
            "guid": a["id"],
            "published": a["published"],
            "description": a.get("summary", ""),
        }
        for a in v["launches"]
    ]
    write("lancements.xml", "feed.xml.j2", feed_title=f"{site_cfg['title']} : lancements d'agents", items=launch_items)

    write("podcast.html", "podcast.html.j2", page="podcast", episodes=episodes)
    write("podcast.xml", "podcast.xml.j2", podcast=podcast_cfg or {}, episodes=episodes)
    if episodes and audio_dir:
        (out_dir / "podcast").mkdir()
        for e in episodes:
            shutil.copy(audio_dir / f"{e['key']}.mp3", out_dir / e["audio_url"])

    for asset in ("style.css", "site.js", "podcast.png"):
        shutil.copy(STATIC_DIR / asset, out_dir / asset)
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    return out_dir / "index.html"
