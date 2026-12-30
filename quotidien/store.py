"""Historique des articles : chargement, fusion des doublons, nettoyage."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

DUPLICATE_RATIO = 0.88
DUPLICATE_WINDOW = timedelta(days=3)
FUZZY_MIN_LENGTH = 20


def empty_store() -> dict[str, Any]:
    return {"version": 1, "articles": {}, "seen": {}}


def load(path: Path) -> dict[str, Any]:
    if not path.exists():
        return empty_store()
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    store = empty_store()
    store["articles"] = data.get("articles", {})
    store["seen"] = data.get("seen", {})
    return store


def save(store: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "version": 1,
        "articles": dict(sorted(store["articles"].items(), key=lambda kv: kv[1]["published"], reverse=True)),
        "seen": dict(sorted(store["seen"].items())),
    }
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    tmp.replace(path)


def canonical_link(link: str) -> str:
    """Lien sans paramètres de suivi (utm_…) ni ancre."""
    parts = urlsplit(link.strip())
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if not k.lower().startswith("utm_")]
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, urlencode(query), ""))


def article_id(link: str) -> str:
    return hashlib.sha1(canonical_link(link).encode("utf-8")).hexdigest()[:16]


def normalize_title(title: str) -> str:
    text = unicodedata.normalize("NFKD", title.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return text.strip()


def _is_similar(a: str, b: str) -> bool:
    if a == b:
        return True
    if len(a) < FUZZY_MIN_LENGTH or len(b) < FUZZY_MIN_LENGTH:
        return False
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    return (
        matcher.real_quick_ratio() >= DUPLICATE_RATIO
        and matcher.quick_ratio() >= DUPLICATE_RATIO
        and matcher.ratio() >= DUPLICATE_RATIO
    )


def merge(store: dict[str, Any], items: list[dict[str, Any]], now: datetime) -> list[str]:
    """Ajoute les nouveaux articles. Une même info reprise par plusieurs sites
    devient un seul article, avec les autres sites dans `also`.

    Renvoie les identifiants des articles ajoutés.
    """
    articles = store["articles"]
    seen = store["seen"]
    now_iso = now.isoformat(timespec="seconds")

    candidates = [(normalize_title(a["title"]), datetime.fromisoformat(a["published"]), aid) for aid, a in articles.items()]

    added: list[str] = []
    # Les sources officielles d'abord : elles deviennent l'article principal.
    for item in sorted(items, key=lambda i: (-i["weight"], i["published"])):
        aid = article_id(item["link"])
        if aid in seen or aid in articles:
            continue
        seen[aid] = now_iso

        norm = normalize_title(item["title"])
        published = datetime.fromisoformat(item["published"])
        duplicate = next(
            (
                cid
                for cnorm, cdate, cid in candidates
                if abs(cdate - published) <= DUPLICATE_WINDOW and _is_similar(norm, cnorm)
            ),
            None,
        )
        if duplicate:
            main = articles[duplicate]
            publishers = {main["publisher"]} | {o["publisher"] for o in main.get("also", [])}
            if item["publisher"] not in publishers:
                main.setdefault("also", []).append({"publisher": item["publisher"], "link": item["link"]})
            continue

        articles[aid] = {"id": aid, **item, "first_seen": now_iso, "also": []}
        candidates.append((norm, published, aid))
        added.append(aid)
    return added


def prune(store: dict[str, Any], now: datetime, days: int) -> int:
    """Supprime ce qui est plus vieux que `days` jours. Renvoie le nombre d'articles retirés."""
    cutoff = now - timedelta(days=days)
    old = [aid for aid, a in store["articles"].items() if datetime.fromisoformat(a["published"]) < cutoff]
    for aid in old:
        del store["articles"][aid]
    store["seen"] = {k: v for k, v in store["seen"].items() if datetime.fromisoformat(v) >= cutoff}
    return len(old)


def ranked(articles: list[dict[str, Any]], per_source: int) -> list[dict[str, Any]]:
    """Trie par score puis date, garde au plus `per_source` articles par source.
    Les sources de poids 0 (recherches Google News, médias très variés) passent après les autres."""
    ordered = sorted(articles, key=lambda a: (a.get("score", 0), a["published"]), reverse=True)
    counts: dict[str, int] = defaultdict(int)
    kept, fallback = [], []
    for a in ordered:
        if counts[a["source"]] >= per_source:
            continue
        counts[a["source"]] += 1
        (kept if a.get("weight", 1) > 0 else fallback).append(a)
    return kept + fallback
