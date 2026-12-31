"""Mémoire des sujets déjà traités, pour ne pas les répéter d'un jour à l'autre.

Aucun fichier de plus : tout se déduit des éditions déjà enregistrées (digests,
thèmes, épisodes). Seuls les jours précédents comptent : le même jour, le digest,
la page thématique et le podcast ont le droit de traiter le même sujet.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import digest

DAYS = 14
CONSIGNE = (
    "Ces sujets ont déjà été traités les jours précédents. N'y reviens que si un nouvel article "
    "apporte un fait nouveau, et présente-le alors comme une suite."
)


def _recent(directory: Path, day: str) -> list[dict[str, Any]]:
    since = (date.fromisoformat(day) - timedelta(days=DAYS)).isoformat()
    return [e for e in digest.load_editions(directory) if since <= e["key"] < day]


def _digest_subjects(edition: dict[str, Any]) -> list[dict[str, Any]]:
    return [s for r in edition["content"].get("rubriques", []) for s in r.get("sujets", [])]


def _theme_subjects(edition: dict[str, Any]) -> list[dict[str, Any]]:
    return [t for topics in edition["content"].values() for t in topics]


def _episode_subjects(episode: dict[str, Any]) -> list[dict[str, Any]]:
    # Les épisodes créés avant le champ « sujets » n'ont que leur titre.
    return episode.get("sujets") or [{"titre": episode.get("title", ""), "articles": []}]


READERS = {"digest": _digest_subjects, "themes": _theme_subjects, "podcast": _episode_subjects}


def subjects(day: str, **directories: Path) -> list[dict[str, Any]]:
    """Sujets des jours précédant `day` (« AAAA-MM-JJ »), les plus récents d'abord.

    `directories` : un ou plusieurs de `digest=`, `themes=`, `podcast=`.
    """
    found = [
        {"date": e["key"], "origine": origin, "titre": s.get("titre", ""), "articles": list(s.get("articles", []))}
        for origin, directory in directories.items()
        for e in _recent(directory, day)
        for s in READERS[origin](e)
    ]
    return sorted(found, key=lambda s: s["date"], reverse=True)


def titles(found: list[dict[str, Any]]) -> list[str]:
    return list(dict.fromkeys(s["titre"] for s in found if s["titre"]))


def article_ids(found: list[dict[str, Any]]) -> set[str]:
    return {i for s in found for i in s["articles"]}


def block(already: list[str]) -> str:
    """Paragraphe à ajouter à une demande faite à l'IA (vide s'il n'y a rien)."""
    if not already:
        return ""
    return f"\n\nDéjà traités ces derniers jours. {CONSIGNE}\n" + "\n".join(f"- {t}" for t in already)
