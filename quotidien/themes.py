"""Page « Lois · Cyber · Bio » : chaque matin, l'IA choisit et explique en français
les sujets importants de chaque thème. Le premier de chaque thème passe aussi dans le podcast."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import digest, memoire
from . import store as store_mod
from .llm import LLM, LLMError

THEMES = {"loi": "lois et régulation de l'IA", "cyber": "cybersécurité et IA", "bio": "santé, biologie et recherche avec l'IA"}
DAYS = 7
PER_THEME = 14  # articles transmis à l'IA par thème
MAX_TOPICS = 4  # sujets affichés par thème, le premier étant développé

FORMAT = """Format de réponse (JSON) :
{
  "loi": [
    {
      "etiquette": "2 à 4 mots",
      "titre": "titre en français, 90 caractères maximum",
      "articles": ["id", "..."],
      "resume": "2 phrases courtes",
      "retenir": "1 phrase : ce que ça change concrètement pour le lecteur, ou ce qu'on ne sait pas encore"
    }
  ],
  "cyber": [...],
  "bio": [...]
}

Consignes :
- Pour chaque thème : 4 sujets différents, du plus important au moins important. Moins s'il n'y a pas assez d'articles sérieux, et une liste vide si aucun ne l'est. Regroupe les articles qui parlent de la même chose.
- Le premier sujet est mis en avant : choisis-le de préférence parmi les articles marqués "recent", et pas parmi les sujets déjà traités.
- Écarte la publicité, la bourse, les articles hors sujet et ceux où l'IA est secondaire.
- "loi" : lois, règlements, procès et décisions d'autorités sur l'IA. L'étiquette donne le stade et le pays ou la région : « Projet de loi · Chine », « En vigueur · UE », « Procès · États-Unis ». N'écris jamais qu'un texte est voté ou en vigueur si l'article ne le dit pas.
- "cyber" : attaques, failles et protections liées à l'IA. Étiquette : « Piratage », « Faille exploitée », « Arnaque », « Protection »…
- "bio" : santé, biologie, puis autres sciences. Étiquette : « Étude », « Essai clinique », « Médicament », « Hôpitaux »… Précise si le résultat est préliminaire quand l'article le dit. Une étude sur les défauts des agents n'est pas un sujet de santé."""


def _pool(data: dict[str, Any], now: datetime, theme: str, used: set[str]) -> list[dict[str, Any]]:
    """Articles proposés à l'IA, sans ceux déjà retenus par une sélection d'un jour précédent."""
    since = now - timedelta(days=DAYS)
    found = [
        a for a in data["articles"].values()
        if a.get("theme") == theme and a["id"] not in used and not a.get("stale") and datetime.fromisoformat(a["published"]) >= since
    ]
    fresh = [a for a in found if datetime.fromisoformat(a["published"]) >= now - timedelta(hours=36)]
    chosen = {a["id"]: a for a in store_mod.ranked(fresh, 3)[: PER_THEME // 2] + store_mod.ranked(found, 4)}
    return list(chosen.values())[:PER_THEME]


def _prompt(pools: dict[str, list[dict[str, Any]]], now: datetime, already: list[str]) -> str:
    parts = [f"Sujets importants au {digest.paris_now(now):%d/%m/%Y}, par thème."]
    for theme, articles in pools.items():
        parts.append(f'\nThème "{theme}" ({THEMES[theme]}) :')
        for a in articles:
            item = digest._payload(a)
            item.pop("rubrique_conseillee", None)
            if datetime.fromisoformat(a["published"]) >= now - timedelta(hours=36):
                item["recent"] = True
            parts.append(json.dumps(item, ensure_ascii=False))
    return "\n".join(parts) + memoire.block(already) + "\n\n" + FORMAT


def normalize(raw: dict[str, Any], pools: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    content: dict[str, list[dict[str, Any]]] = {}
    for theme, articles in pools.items():
        valid, used = {a["id"] for a in articles}, set()
        topics = []
        for t in raw.get(theme) if isinstance(raw.get(theme), list) else []:
            if not isinstance(t, dict):
                continue
            ids = [i for i in digest._ids(t.get("articles"), valid) if i not in used]
            title = digest._text(t.get("titre"), 140)
            if not ids or not title:
                continue
            used.update(ids)
            topics.append({
                "etiquette": digest._text(t.get("etiquette"), 45),
                "titre": title,
                "articles": ids,
                "resume": digest._text(t.get("resume"), 450),
                "retenir": digest._text(t.get("retenir"), 260),
            })
        content[theme] = topics[:MAX_TOPICS]
    if not any(content.values()):
        raise LLMError("aucun sujet exploitable")
    return content


def make(
    data: dict[str, Any],
    now: datetime,
    directory: Path,
    llm: LLM | None,
    force: bool = False,
    already: list[str] | None = None,
) -> dict[str, Any] | None:
    """Crée la sélection du jour. Rien n'est enregistré si l'IA échoue : le passage suivant réessaiera."""
    key = digest.paris_now(now).date().isoformat()
    if llm is None or ((directory / f"{key}.json").exists() and not force):
        return None
    previous = memoire.subjects(key, themes=directory)
    pools = {theme: _pool(data, now, theme, memoire.article_ids(previous)) for theme in THEMES}
    if not any(pools.values()):
        return None
    if already is None:
        already = memoire.titles(previous)
    try:
        content = normalize(llm.chat_json(digest.SYSTEM, _prompt(pools, now, already)), pools)
    except LLMError as exc:
        print(f"  ! IA indisponible pour Lois · Cyber · Bio : {exc}")
        return None
    used = {i for topics in content.values() for t in topics for i in t["articles"]}
    edition = {
        "kind": "themes",
        "key": key,
        "generated_at": now.isoformat(timespec="seconds"),
        "model": llm.model,
        "content": content,
        "articles": digest._snapshot([a for pool in pools.values() for a in pool if a["id"] in used]),
    }
    digest.save_edition(edition, directory)
    return edition
