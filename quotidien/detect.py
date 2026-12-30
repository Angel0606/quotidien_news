"""Analyse des articles : score, lancement d'agent, nouvel agent, étiquettes."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


def terms_pattern(terms: list[str]) -> re.Pattern[str]:
    """Expression qui trouve un des termes en mot entier, sans tenir compte de la casse."""
    cleaned = sorted({t.strip() for t in terms if t and t.strip()}, key=len, reverse=True)
    if not cleaned:
        return re.compile(r"(?!x)x")  # ne trouve jamais rien
    body = "|".join(re.escape(t).replace(r"\ ", r"\s+") for t in cleaned)
    return re.compile(rf"(?<!\w)(?:{body})(?!\w)", re.IGNORECASE)


RECENT_DAYS = 30  # au-delà, un agent connu n'est plus une nouveauté
VERSION = re.compile(r"(?<![\w.])v?\d+\.\d+(?![\w.])", re.IGNORECASE)
# « Meta launches Muse AI agent… », « Meta lance l'agent Muse : … » : l'article annonce la sortie de
# l'agent lui-même, et non un produit autour (« launches a plugin for Muse », « launches Codex Security »).
_BEFORE = r"(?:\s+(?:its|the|an?|new|son|sa|le|la|une?|ai|ia|agent|assistant|personal|personnel))*\s+(?:l['’]\s*)?(?:agent\s+(?:ia\s+)?)?"
_AFTER = r"(?=\s*(?:$|[,:;.!?|–—-])|\s+(?:ai|ia|agent|assistant|an?|une?|to|that|which|qui|despite|malgré|amid)(?!\w))"


@dataclass
class Rules:
    launch: re.Pattern[str]
    agent: re.Pattern[str]
    exclude: re.Pattern[str]
    survey: re.Pattern[str]
    ai: re.Pattern[str]
    major: re.Pattern[str]
    prompting: re.Pattern[str]
    prompting_exclude: re.Pattern[str]
    prompting_weak: re.Pattern[str]
    tags: dict[str, re.Pattern[str]]
    themes: dict[str, re.Pattern[str]]
    theme_exclude: re.Pattern[str]
    known: re.Pattern[str]
    known_names: dict[str, str]  # nom en minuscules -> nom affiché
    scoring: dict[str, int]
    update: re.Pattern[str]
    announces_known: re.Pattern[str]
    released: dict[str, str] = field(default_factory=dict)  # nom affiché -> date de sortie

    def is_ai(self, text: str) -> bool:
        return bool(self.ai.search(text))


def load_rules(keywords: dict[str, Any], agents: dict[str, Any]) -> Rules:
    known_names: dict[str, str] = {}
    for agent in agents.get("agents", []):
        for name in [agent["name"], *agent.get("aliases", [])]:
            known_names[name.lower()] = agent["name"]
    for name in agents.get("known_names", []):
        known_names.setdefault(name.lower(), name)

    return Rules(
        launch=terms_pattern(keywords.get("launch_terms", [])),
        agent=terms_pattern(keywords.get("agent_terms", [])),
        exclude=terms_pattern(keywords.get("exclude_terms", [])),
        survey=terms_pattern(keywords.get("survey_terms", [])),
        ai=terms_pattern(keywords.get("ai_terms", [])),
        major=terms_pattern(keywords.get("major_players", [])),
        prompting=terms_pattern(keywords.get("prompting_terms", [])),
        prompting_exclude=terms_pattern(keywords.get("prompting_exclude", [])),
        prompting_weak=terms_pattern(keywords.get("prompting_weak_terms", [])),
        tags={tag: terms_pattern(words) for tag, words in (keywords.get("tags") or {}).items()},
        themes={theme: terms_pattern(words) for theme, words in (keywords.get("themes") or {}).items()},
        theme_exclude=terms_pattern(keywords.get("theme_exclude", [])),
        known=terms_pattern(list(known_names)),
        known_names=known_names,
        scoring={k: int(v) for k, v in (keywords.get("scoring") or {}).items()},
        update=terms_pattern(keywords.get("update_terms", [])),
        announces_known=re.compile(
            terms_pattern(keywords.get("launch_terms", [])).pattern + _BEFORE + terms_pattern(list(known_names)).pattern + _AFTER,
            re.IGNORECASE,
        ),
        released={a["name"]: str(a["released"]) for a in agents.get("agents", []) if a.get("released")},
    )


def _known_name(rules: Rules, title: str) -> str | None:
    match = rules.known.search(title)
    if not match:
        return None
    key = re.sub(r"\s+", " ", match.group(0)).lower()
    return rules.known_names.get(key, match.group(0))


def _recent_release(rules: Rules, known: str, published: str | None) -> bool:
    """L'agent est-il sorti dans le mois qui précède l'article ? (date au jour près nécessaire)"""
    released = rules.released.get(known, "")
    if len(released) != 10 or not published:
        return False
    age = datetime.fromisoformat(published).date() - datetime.fromisoformat(released).date()
    return age.days <= RECENT_DAYS


def _is_prompting(article: dict[str, Any], rules: Rules, text: str) -> bool:
    """Conseils pour bien écrire ses prompts (pas les attaques par prompt)."""
    if rules.prompting_exclude.search(text):
        return False
    title = article["title"]
    if rules.prompting.search(title):
        return True
    if article.get("category") != "prompting":
        return False
    # Source spécialisée : une source fiable (poids > 0) suffit, sinon il faut au moins un mot du domaine.
    return article.get("weight", 1) > 0 or bool(rules.prompting_weak.search(title))


def _theme(article: dict[str, Any], rules: Rules, text: str) -> str | None:
    """Thème de la page « Lois · Cyber · Bio », ou None."""
    if not rules.is_ai(text):
        return None
    title = rules.theme_exclude.sub(" ", article["title"])
    for theme, pattern in rules.themes.items():
        if pattern.search(title):
            return theme
    # Source spécialisée sans mot du thème dans le titre : on la croit, sauf les recherches Google News.
    category = article.get("category")
    return category if category in rules.themes and article.get("weight", 1) > 0 else None


def analyse(article: dict[str, Any], rules: Rules) -> dict[str, Any]:
    title = article["title"]
    summary = article.get("summary", "")
    text = f"{title} {summary}"
    s = rules.scoring

    launch_title = bool(rules.launch.search(title))
    launch_summary = not launch_title and bool(rules.launch.search(summary))
    agent_title = bool(rules.agent.search(title))
    agent_summary = not agent_title and bool(rules.agent.search(summary))
    excluded = bool(rules.exclude.search(title))
    major = bool(rules.major.search(title))
    extra_sources = min(len(article.get("also", [])), s.get("max_extra_sources", 3))

    score = (
        article.get("weight", 1)
        + s.get("launch_in_title", 3) * launch_title
        + s.get("launch_in_summary", 1) * launch_summary
        + s.get("agent_in_title", 3) * agent_title
        + s.get("agent_in_summary", 1) * agent_summary
        + s.get("major_player_in_title", 2) * major
        + s.get("per_extra_source", 1) * extra_sources
    )

    launch = (
        (launch_title or launch_summary)
        and (agent_title or agent_summary)
        and not excluded
        and score >= s.get("launch_threshold", 7)
    )
    known = _known_name(rules, title)
    update = stale = False
    if known:
        # Un article récent peut « lancer » un agent sorti il y a des mois : on ne le suit pas.
        update = launch and bool(rules.update.search(title) or VERSION.search(title))
        recent = _recent_release(rules, known, article.get("published"))
        stale = not update and not recent and bool(rules.announces_known.search(title))
        launch = launch and (update or recent)

    theme = _theme(article, rules, text)

    return {
        "score": score,
        "theme": theme,
        "launch": launch,
        "new_agent": launch and known is None,
        "known": known,
        "released": rules.released.get(known) if known else None,
        "update": update,
        "stale": stale,
        "survey": bool(rules.survey.search(title)) and rules.is_ai(text),
        "prompting": _is_prompting(article, rules, text),
        "tags": [tag for tag, pattern in rules.tags.items() if pattern.search(text)] + ([theme] if theme else []),
    }


def analyse_all(store: dict[str, Any], rules: Rules, sources: list[dict[str, Any]] | None = None) -> None:
    """(Re)calcule l'analyse de tous les articles : un changement de règles
    ou de poids des sources s'applique à tout l'historique."""
    current = {src["name"]: src for src in sources or []}
    for article in store["articles"].values():
        src = current.get(article["source"])
        if src:
            article["weight"] = src["weight"]
            article["category"] = src["category"]
        article.update(analyse(article, rules))
