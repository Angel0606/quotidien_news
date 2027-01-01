"""Grandes affaires : une même info racontée par plusieurs médias avec des titres différents.

`store.merge` ne réunit que les titres presque identiques. Ici, on rapproche les titres
qui partagent des mots rares (« Sift », « Wang »…), les mots courants comptant peu.
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

from .store import normalize_title

MIN_PUBLISHERS = 4  # nombre de médias à partir duquel une info est une « affaire »
THRESHOLD = 0.15  # ressemblance moyenne minimale avec les articles du groupe
STOPWORDS = frozenset(
    "the an and or of to in on for with by from at as is are was were be it its this that after over amid how why "
    "what new says say said will can has have not no but more than up out into your you ai ia le la les un une des du "
    "de et en dans pour sur avec par au aux ce qui que son ses est sont plus intelligence artificial artificielle".split()
)


def _words(title: str) -> frozenset[str]:
    return frozenset(w for w in normalize_title(title).split() if len(w) > 1 and w not in STOPWORDS)


def _publishers(group: list[dict[str, Any]]) -> set[str]:
    return {a["publisher"] for a in group} | {o["publisher"] for a in group for o in a.get("also", [])}


def major(articles: list[dict[str, Any]], limit: int = 8, per_story: int = 2) -> list[dict[str, Any]]:
    """Articles représentatifs des affaires les plus reprises, la plus reprise d'abord.

    Ce sont des copies, avec en plus `medias` : le nombre de médias qui en parlent.
    """
    words = {a["id"]: _words(a["title"]) for a in articles}
    frequency = Counter(w for ws in words.values() for w in ws)
    weight = {w: math.log((len(articles) + 1) / n) ** 2 for w, n in frequency.items()}
    norm = {aid: math.sqrt(sum(weight[w] for w in ws)) for aid, ws in words.items()}

    def similarity(a: dict[str, Any], b: dict[str, Any]) -> float:
        common = words[a["id"]] & words[b["id"]]
        if len(common) < 2:  # un seul mot commun (« Anthropic ») ne suffit pas
            return 0.0
        return sum(weight[w] for w in common) / (norm[a["id"]] * norm[b["id"]] or 1)

    def closeness(a: dict[str, Any], group: list[dict[str, Any]]) -> float:
        return sum(similarity(a, b) for b in group) / len(group)

    groups: list[list[dict[str, Any]]] = []
    for a in sorted(articles, key=lambda a: a["published"]):
        best = max(groups, key=lambda g: closeness(a, g), default=None)
        if best is not None and closeness(a, best) >= THRESHOLD:
            best.append(a)
        else:
            groups.append([a])

    # L'ordre d'arrivée peut couper une affaire en deux : réunir les groupes proches.
    merged: list[list[dict[str, Any]]] = []
    for group in sorted(groups, key=len, reverse=True):
        best = max(merged, key=lambda g: sum(closeness(a, g) for a in group), default=None)
        if best is not None and sum(closeness(a, best) for a in group) / len(group) >= THRESHOLD * 0.7:
            best.extend(group)
        else:
            merged.append(list(group))

    stories = [(len(_publishers(g)), g) for g in merged]
    stories = sorted((s for s in stories if s[0] >= MIN_PUBLISHERS), key=lambda s: s[0], reverse=True)[:limit]
    return [
        {**a, "medias": count}
        for count, group in stories
        # Les médias fiables d'abord, puis les titres les plus typiques de l'affaire.
        for a in sorted(group, key=lambda a: (a.get("weight", 1), closeness(a, group)), reverse=True)[:per_story]
    ]
