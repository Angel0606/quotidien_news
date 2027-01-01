"""Éditions rédigées : le digest du jour et la revue de la semaine.

L'IA reçoit uniquement les articles collectés et répond en JSON. Les liens et les
sources affichés viennent toujours de nos données, jamais du texte de l'IA :
elle ne peut donc pas inventer d'URL. Sans clé (ou si l'IA échoue), une édition
automatique est produite à partir des titres et résumés d'origine, puis
remplacée par une édition rédigée au passage suivant.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from . import affaires
from . import store as store_mod
from .llm import LLM, LLMError

PARIS = ZoneInfo("Europe/Paris")

RUBRIQUES = {
    "agents": ("🆕", "Agents : lancements et mises à jour"),
    "choisir": ("🧭", "Quel agent choisir ? Sondages, études, classements"),
    "acteurs": ("🏢", "Les grands acteurs"),
    "lois": ("⚖️", "Lois et régulation"),
    "securite": ("🔐", "Cybersécurité et dérives"),
    "recherche": ("🧬", "Santé, biologie et recherche"),
    "prompts": ("✍️", "Mieux utiliser l'IA : prompts et méthodes"),
    "bref": ("🗞", "En bref"),
}

MAX_TEXT = 900
PER_SOURCE = 6
THEMES = {"loi": "lois", "cyber": "securite", "bio": "recherche"}  # thème d'un article -> rubrique
PER_THEME = 4  # places réservées à chaque thème dans les articles transmis à l'IA


# --- Outils ---------------------------------------------------------------------

def paris_now(now: datetime) -> datetime:
    return now.astimezone(PARIS)


def week_key_of(d: date) -> str:
    year, week, _ = d.isocalendar()
    return f"{year}-S{week:02d}"


def week_bounds(key: str) -> tuple[datetime, datetime]:
    """Lundi 0 h et lundi suivant 0 h (heure de Paris) d'une semaine « 2026-S52 »."""
    year, week = key.split("-S")
    monday = datetime.fromisocalendar(int(year), int(week), 1).replace(tzinfo=PARIS)
    return monday, monday + timedelta(days=7)


def _text(value: Any, limit: int = MAX_TEXT) -> str:
    if not isinstance(value, str):
        return ""
    value = " ".join(value.split())
    return value if len(value) <= limit else value[: limit - 1].rstrip() + "…"


def _ids(value: Any, valid: set[str]) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for v in value:
        v = str(v).strip()
        if v in valid and v not in result:
            result.append(v)
    return result


def load_editions(directory: Path) -> list[dict[str, Any]]:
    """Toutes les éditions d'un dossier, la plus récente d'abord."""
    if not directory.exists():
        return []
    editions = []
    for path in sorted(directory.glob("*.json"), reverse=True):
        with open(path, encoding="utf-8") as f:
            editions.append(json.load(f))
    return editions


def save_edition(edition: dict[str, Any], directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{edition['key']}.json"
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(edition, f, ensure_ascii=False, indent=1)
        f.write("\n")
    return path


def _snapshot(articles: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Copie des infos d'articles utiles à l'affichage (l'historique est purgé après 90 jours)."""
    return {
        a["id"]: {
            "title": a["title"],
            "link": a["link"],
            "publisher": a["publisher"],
            "published": a["published"],
            "category": a.get("category", "actu"),
            "summary": a.get("summary", ""),
            "launch": a.get("launch", False),
            "new_agent": a.get("new_agent", False),
            "survey": a.get("survey", False),
            "medias": a.get("medias", 0),  # grande affaire : nombre de médias (voir affaires.py)
        }
        for a in articles
    }


def _payload(a: dict[str, Any]) -> dict[str, Any]:
    d = datetime.fromisoformat(a["published"]).astimezone(PARIS)
    item = {
        "id": a["id"],
        "titre": a["title"],
        "source": a["publisher"],
        "date": f"{d:%d/%m %H:%M}",
        "officiel": a.get("category") == "officiel",
    }
    if a.get("summary"):
        item["resume"] = a["summary"][:300]
    if a.get("launch"):
        item["lancement_agent"] = (
            "nouvel agent, d'après le titre"
            if a.get("new_agent")
            else f"mise à jour de {a.get('known')}" if a.get("update") else f"sortie récente de {a.get('known')}"
        )
    if a.get("known"):
        item["agent_deja_connu"] = a["known"] + (f", sorti en {a['released']}" if a.get("released") else "")
    if a.get("survey"):
        item["sondage_ou_classement"] = True
    if a.get("prompting"):
        item["prompting"] = True
    if a.get("theme"):
        item["rubrique_conseillee"] = THEMES[a["theme"]]
    if a.get("also"):
        item["repris_par"] = len(a["also"])
    if a.get("medias"):
        item["affaire_suivie_par"] = f"{a['medias']} médias"
    return item


def select(articles: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    """Grandes affaires, lancements et sondages d'abord, puis le reste par importance."""
    articles = [a for a in articles if not a.get("stale")]  # « lancement » d'un agent sorti depuis longtemps
    launches = sorted((a for a in articles if a.get("launch")), key=lambda a: a.get("score", 0), reverse=True)
    surveys = [a for a in store_mod.ranked([a for a in articles if a.get("survey")], PER_SOURCE)]
    themed = [
        a for theme in THEMES for a in store_mod.ranked([a for a in articles if a.get("theme") == theme], 2)[:PER_THEME]
    ]
    chosen: dict[str, dict[str, Any]] = {}
    for a in affaires.major(articles) + launches[:12] + surveys[:6] + themed + store_mod.ranked(articles, PER_SOURCE):
        if len(chosen) >= limit:
            break
        chosen.setdefault(a["id"], a)
    return list(chosen.values())


# --- Consignes données à l'IA ---------------------------------------------------

SYSTEM = """Tu es le rédacteur en chef de « Quotidien IA », une lettre en français sur l'intelligence artificielle, centrée sur les agents IA.
Ton lecteur est curieux mais pas spécialiste. Il veut savoir quels agents sortent, ce qu'ils font, et lequel utiliser pour quoi.

Règles impératives :
1. N'utilise QUE les informations des articles fournis. N'invente aucun fait, chiffre, nom, date ni citation.
2. Si une information ne repose que sur une source peu connue, ou ressemble à une rumeur, dis-le (« à confirmer »).
3. Écris en français clair : phrases courtes, sans jargon, termes techniques expliqués en quelques mots. Traduis les titres anglais.
4. Désigne les articles uniquement par leur champ "id".
5. Ne recopie pas les titres : reformule et explique.
6. La date d'un article n'est PAS la date de sortie du produit. Un agent marqué "agent_deja_connu" est déjà sorti : n'écris jamais qu'il est lancé, déployé ou nouveau. Dis seulement ce qui est nouveau à son sujet, en rappelant depuis quand il existe si la date est donnée. S'il n'y a rien de neuf, n'en parle pas.
7. Ne parle de « mise à jour » ou de « nouvelle version » que si l'article l'annonce explicitement.
8. Un article sans "resume" ne te donne que son titre : n'ajoute aucun détail, reste bref.
9. Réponds uniquement par un objet JSON valide, sans texte autour."""

DIGEST_FORMAT = """Format de réponse (JSON) :
{
  "titre": "le fait marquant du jour, 80 caractères maximum",
  "chapo": "2 phrases qui résument la journée",
  "aujourdhui": [{"emoji": "un emoji", "texte": "une phrase courte"}],
  "rubriques": [
    {
      "id": "agents | choisir | acteurs | lois | securite | recherche | prompts | bref",
      "sujets": [
        {
          "titre": "titre en français",
          "articles": ["id", "..."],
          "resume": "2 à 4 phrases",
          "points": [{"label": "2 à 3 mots", "texte": "une phrase"}],
          "pourquoi": "1 à 2 phrases : pourquoi ça compte pour le lecteur"
        }
      ]
    }
  ],
  "a_surveiller": ["une phrase"]
}

Consignes :
- 4 à 6 éléments dans "aujourdhui".
- 8 à 12 sujets au total. Regroupe dans un même sujet les articles qui parlent de la même chose.
- Rubriques : "agents" = lancements et mises à jour d'agents (la plus importante, en premier) ; "choisir" = sondages, études, comparatifs, classements qui aident à choisir un agent ; "acteurs" = stratégie des grandes entreprises ; "lois" = lois, règlements, procès et décisions des autorités sur l'IA (précise le pays et si le texte est proposé, voté ou en vigueur) ; "securite" = cyberattaques, failles, atteintes à la vie privée et dérives liées à l'IA (vente, partage volontaire, erreur et vol de données sont des choses différentes : reprends le mot de l'article) ; "recherche" = santé et biologie d'abord (médicaments, protéines, diagnostic, génétique), puis les autres travaux scientifiques ; une étude sur les failles des agents va dans "securite" (précise si c'est une étude préliminaire ou testée sur des patients, si l'article le dit) ; "prompts" = conseils et méthodes pour mieux écrire ses prompts et mieux utiliser l'IA ; "bref" = le reste (dans "bref" : seulement "titre", "articles" et un "resume" d'une phrase).
- "affaire_suivie_par" : beaucoup de médias en parlent. Traite les affaires les plus suivies qui concernent l'IA, même sans lancement d'agent, sauf la bourse et les sujets déjà traités sans fait nouveau. Ne mélange pas deux affaires différentes visant la même entreprise.
- "points" : 2 à 4 points, sauf dans "bref". Mets au moins un sujet dans "lois", "securite" et "recherche" quand un article sérieux le permet. Omets les rubriques vides.
- "a_surveiller" : 0 à 3 choses annoncées pour les jours ou semaines à venir, seulement si les articles en parlent."""

REVIEW_FORMAT = """Format de réponse (JSON) :
{
  "titre": "le grand fait de la semaine, 80 caractères maximum",
  "chapo": "3 phrases qui résument la semaine",
  "faits": [{"titre": "titre en français", "texte": "3 à 5 phrases", "articles": ["id"]}],
  "agents": [{"nom": "nom de l'agent", "texte": "ce qu'il fait, pour qui, prix si connu", "articles": ["id"]}],
  "sondages": [{"texte": "ce que montre l'étude ou le classement", "articles": ["id"]}],
  "tendance": "un paragraphe de 4 à 6 phrases sur la tendance de fond de la semaine"
}

Consignes :
- "faits" : les 5 faits marquants, du plus important au moins important.
- "agents" : tous les agents lancés ou mis à jour cette semaine (vide s'il n'y en a pas).
- "sondages" : sondages, études et classements de la semaine (vide s'il n'y en a pas)."""


PROMPTING_FORMAT = """Format de réponse (JSON) :
{
  "titre": "l'enseignement principal de la semaine, 80 caractères maximum",
  "chapo": "2 phrases : ce qui a bougé cette semaine dans la façon de bien utiliser l'IA",
  "nouveautes": [{"titre": "titre en français", "texte": "2 à 3 phrases", "articles": ["id"]}],
  "techniques": [
    {
      "nom": "nom court de la technique",
      "quand": "quand l'utiliser, en une phrase",
      "exemple": "un exemple de prompt en français, prêt à copier",
      "pourquoi": "pourquoi ça marche, en une phrase",
      "articles": ["id"]
    }
  ],
  "a_eviter": [{"texte": "une erreur courante et comment l'éviter", "articles": ["id"]}]
}

Consignes :
- "nouveautes" : 2 à 5 nouveautés (nouveaux guides, études sur ce qui marche, changements de comportement des modèles).
- "techniques" : 2 à 4 techniques tirées des articles. L'exemple de prompt est une illustration que tu écris toi-même, concrète et utile à un non-spécialiste.
- "a_eviter" : 0 à 3 erreurs, seulement si les articles en parlent.
- Ignore les articles sans conseil concret (publicités, listes de « 100 prompts magiques »)."""


def prompting_prompt(articles: list[dict[str, Any]], key: str) -> str:
    lines = "\n".join(json.dumps(_payload(a), ensure_ascii=False) for a in articles)
    return f"Fiche prompting de la semaine {key}. Articles de la semaine sur l'art de bien utiliser l'IA :\n{lines}\n\n{PROMPTING_FORMAT}"


def digest_prompt(articles: list[dict[str, Any]], day: date, already: list[str] | None = None) -> str:
    from . import memoire  # ici : memoire importe ce module

    lines = "\n".join(json.dumps(_payload(a), ensure_ascii=False) for a in articles)
    return f"Édition du {day:%d/%m/%Y}. Articles collectés depuis l'édition précédente :\n{lines}{memoire.block(already or [])}\n\n{DIGEST_FORMAT}"


def review_prompt(articles: list[dict[str, Any]], key: str) -> str:
    lines = "\n".join(json.dumps(_payload(a), ensure_ascii=False) for a in articles)
    return f"Revue de la semaine {key}. Articles les plus importants de la semaine :\n{lines}\n\n{REVIEW_FORMAT}"


# --- Vérification des réponses de l'IA ------------------------------------------

def normalize_digest(raw: dict[str, Any], valid: set[str]) -> dict[str, Any]:
    rubriques: dict[str, list[dict[str, Any]]] = {}
    for rub in raw.get("rubriques") or []:
        if not isinstance(rub, dict):
            continue
        rid = rub.get("id") if rub.get("id") in RUBRIQUES else "bref"
        for sujet in rub.get("sujets") or []:
            if not isinstance(sujet, dict):
                continue
            ids = _ids(sujet.get("articles"), valid)
            titre = _text(sujet.get("titre"), 160)
            if not ids or not titre:
                continue  # un sujet doit s'appuyer sur au moins un vrai article
            points = [
                {"label": _text(p.get("label"), 40), "texte": _text(p.get("texte"), 300)}
                for p in (sujet.get("points") or [])
                if isinstance(p, dict) and _text(p.get("texte"))
            ][:4]
            rubriques.setdefault(rid, []).append(
                {
                    "titre": titre,
                    "articles": ids,
                    "resume": _text(sujet.get("resume")),
                    "points": points if rid != "bref" else [],
                    "pourquoi": _text(sujet.get("pourquoi"), 400) if rid != "bref" else "",
                }
            )
    content = {
        "titre": _text(raw.get("titre"), 120),
        "chapo": _text(raw.get("chapo"), 500),
        "aujourdhui": [
            {"emoji": _text(i.get("emoji"), 8) or "•", "texte": _text(i.get("texte"), 200)}
            for i in (raw.get("aujourdhui") or [])
            if isinstance(i, dict) and _text(i.get("texte"))
        ][:6],
        "rubriques": [
            {"id": rid, "emoji": RUBRIQUES[rid][0], "label": RUBRIQUES[rid][1], "sujets": rubriques[rid]}
            for rid in RUBRIQUES
            if rid in rubriques
        ],
        "a_surveiller": [_text(t, 300) for t in (raw.get("a_surveiller") or []) if _text(t)][:3],
    }
    if not content["titre"] or not content["rubriques"]:
        raise LLMError("édition incomplète (titre ou sujets manquants)")
    return content


def normalize_review(raw: dict[str, Any], valid: set[str]) -> dict[str, Any]:
    def entries(name: str, title_field: str | None) -> list[dict[str, Any]]:
        result = []
        for e in raw.get(name) or []:
            if not isinstance(e, dict):
                continue
            ids = _ids(e.get("articles"), valid)
            texte = _text(e.get("texte"))
            if not ids or not texte:
                continue
            item = {"texte": texte, "articles": ids}
            if title_field:
                item[title_field] = _text(e.get(title_field), 160)
            result.append(item)
        return result

    content = {
        "titre": _text(raw.get("titre"), 120),
        "chapo": _text(raw.get("chapo"), 700),
        "faits": entries("faits", "titre")[:5],
        "agents": entries("agents", "nom")[:12],
        "sondages": entries("sondages", None)[:6],
        "tendance": _text(raw.get("tendance"), 1500),
    }
    if not content["titre"] or not content["faits"]:
        raise LLMError("revue incomplète (titre ou faits manquants)")
    return content


def normalize_prompting(raw: dict[str, Any], valid: set[str]) -> dict[str, Any]:
    def grounded(name: str) -> list[dict[str, Any]]:
        return [e for e in (raw.get(name) or []) if isinstance(e, dict) and _ids(e.get("articles"), valid)]

    content = {
        "titre": _text(raw.get("titre"), 120),
        "chapo": _text(raw.get("chapo"), 500),
        "nouveautes": [
            {"titre": _text(e.get("titre"), 160), "texte": _text(e.get("texte")), "articles": _ids(e.get("articles"), valid)}
            for e in grounded("nouveautes")
            if _text(e.get("titre"))
        ][:5],
        "techniques": [
            {
                "nom": _text(e.get("nom"), 100),
                "quand": _text(e.get("quand"), 300),
                "exemple": _text(e.get("exemple"), 1200),
                "pourquoi": _text(e.get("pourquoi"), 300),
                "articles": _ids(e.get("articles"), valid),
            }
            for e in grounded("techniques")
            if _text(e.get("nom"))
        ][:4],
        "a_eviter": [
            {"texte": _text(e.get("texte"), 400), "articles": _ids(e.get("articles"), valid)}
            for e in grounded("a_eviter")
            if _text(e.get("texte"))
        ][:3],
    }
    if not content["titre"] or not (content["nouveautes"] or content["techniques"]):
        raise LLMError("fiche incomplète")
    return content


# --- Éditions automatiques (sans IA) --------------------------------------------

def fallback_digest(articles: list[dict[str, Any]]) -> dict[str, Any]:
    def sujet(a: dict[str, Any]) -> dict[str, Any]:
        return {"titre": a["title"], "articles": [a["id"]], "resume": a.get("summary", ""), "points": [], "pourquoi": ""}

    groups = {
        "agents": [a for a in articles if a.get("launch")][:8],
        "choisir": [a for a in articles if a.get("survey") and not a.get("launch")][:5],
    }
    for theme, rid in THEMES.items():
        groups[rid] = [a for a in articles if a.get("theme") == theme and not a.get("launch") and not a.get("survey")][:4]
    used = {a["id"] for g in groups.values() for a in g}
    groups["bref"] = [a for a in articles if a["id"] not in used][:12]
    top = (groups["agents"] or groups["bref"] or articles)[:1]
    return {
        "titre": top[0]["title"] if top else "Pas d'actualité marquante",
        "chapo": "Édition automatique : les titres et résumés d'origine, en attendant la version rédigée.",
        "aujourdhui": [{"emoji": "🆕" if a.get("launch") else "•", "texte": a["title"]} for a in articles[:5]],
        "rubriques": [
            {"id": rid, "emoji": RUBRIQUES[rid][0], "label": RUBRIQUES[rid][1], "sujets": [sujet(a) for a in items]}
            for rid, items in groups.items()
            if items
        ],
        "a_surveiller": [],
    }


def fallback_review(articles: list[dict[str, Any]]) -> dict[str, Any]:
    launches = [a for a in articles if a.get("launch")]
    return {
        "titre": (launches or articles)[0]["title"] if articles else "Semaine calme",
        "chapo": "Revue automatique : les articles les plus importants de la semaine, en attendant la version rédigée.",
        "faits": [{"titre": a["title"], "texte": a.get("summary") or a["publisher"], "articles": [a["id"]]} for a in articles[:5]],
        "agents": [{"nom": a["title"], "texte": a["publisher"], "articles": [a["id"]]} for a in launches[:12]],
        "sondages": [{"texte": a["title"], "articles": [a["id"]]} for a in articles if a.get("survey")][:6],
        "tendance": "",
    }


def fallback_prompting(articles: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "titre": articles[0]["title"] if articles else "Semaine calme",
        "chapo": "Fiche automatique : les articles de la semaine sur le prompting, en attendant la version rédigée.",
        "nouveautes": [{"titre": a["title"], "texte": a.get("summary") or a["publisher"], "articles": [a["id"]]} for a in articles[:8]],
        "techniques": [],
        "a_eviter": [],
    }


# --- Création des éditions ------------------------------------------------------

def _needs_edition(directory: Path, key: str, llm: LLM | None, force: bool) -> bool:
    path = directory / f"{key}.json"
    if force or not path.exists():
        return True
    with open(path, encoding="utf-8") as f:
        existing = json.load(f)
    return llm is not None and not existing.get("llm")  # remplacer une édition automatique


def make_digest(
    data: dict[str, Any],
    now: datetime,
    directory: Path,
    llm: LLM | None,
    limit: int = 30,
    force: bool = False,
    already: list[str] | None = None,
) -> dict[str, Any] | None:
    """Crée (ou complète) l'édition du jour. Renvoie l'édition, ou None si elle existe déjà."""
    day = paris_now(now).date()
    key = day.isoformat()
    if not _needs_edition(directory, key, llm, force):
        return None

    # Fenêtre : depuis l'édition précédente (au plus 36 h), sinon les dernières 24 h.
    previous = [e for e in load_editions(directory) if e["key"] < key]
    since = now - timedelta(hours=24)
    if previous:
        since = max(datetime.fromisoformat(previous[0]["window_end"]), now - timedelta(hours=36))
    pool = [
        a
        for a in data["articles"].values()
        if datetime.fromisoformat(a["published"]) >= now - timedelta(hours=36)
        # strict : les articles collectés au passage de l'édition précédente y figurent déjà
        and datetime.fromisoformat(a["first_seen"]) > since
    ]
    articles = select(pool, limit)
    if not articles:
        return None

    content, model, error = None, None, ""
    if llm:
        try:
            content = normalize_digest(llm.chat_json(SYSTEM, digest_prompt(articles, day, already)), {a["id"] for a in articles})
            model = llm.model
        except LLMError as exc:
            error = str(exc)
            print(f"  ! IA indisponible pour le digest : {error}")
    if force and content is None and (directory / f"{key}.json").exists():
        return None  # l'IA n'a pas répondu : garder l'édition existante
    edition = {
        "kind": "digest",
        "key": key,
        "generated_at": now.isoformat(timespec="seconds"),
        "window_start": since.isoformat(timespec="seconds"),
        "window_end": now.isoformat(timespec="seconds"),
        "llm": content is not None,
        "model": model,
        "content": content or fallback_digest(articles),
        "articles": _snapshot(articles),
    }
    save_edition(edition, directory)
    return edition


WEEKLY = {
    "review": ("revue", review_prompt, normalize_review, fallback_review, lambda a: True, 5),
    "prompting": ("fiche prompting", prompting_prompt, normalize_prompting, fallback_prompting, lambda a: a.get("prompting"), 3),
}


def make_weekly(
    kind: str,
    data: dict[str, Any],
    now: datetime,
    directory: Path,
    llm: LLM | None,
    limit: int = 40,
    force: bool = False,
) -> dict[str, Any] | None:
    """Crée l'édition hebdomadaire (`review` ou `prompting`) de la dernière semaine complète."""
    label, make_prompt, normalize, fallback, keep, minimum = WEEKLY[kind]
    key = week_key_of(paris_now(now).date() - timedelta(days=7))
    if not _needs_edition(directory, key, llm, force):
        return None

    start, end = week_bounds(key)
    pool = [a for a in data["articles"].values() if keep(a) and start <= datetime.fromisoformat(a["published"]) < end]
    articles = select(pool, limit)
    if len(articles) < minimum:
        return None

    content, model = None, None
    if llm:
        try:
            content = normalize(llm.chat_json(SYSTEM, make_prompt(articles, key)), {a["id"] for a in articles})
            model = llm.model
        except LLMError as exc:
            print(f"  ! IA indisponible pour la {label} : {exc}")
    edition = {
        "kind": kind,
        "key": key,
        "generated_at": now.isoformat(timespec="seconds"),
        "week_start": start.date().isoformat(),
        "week_end": (end - timedelta(days=1)).date().isoformat(),
        "llm": content is not None,
        "model": model,
        "content": content or fallback(articles),
        "articles": _snapshot(articles),
    }
    save_edition(edition, directory)
    return edition


def make_review(data, now, directory, llm, limit=40, force=False):
    """Revue de la dernière semaine complète (lundi → dimanche)."""
    return make_weekly("review", data, now, directory, llm, limit, force)


def make_prompting(data, now, directory, llm, limit=30, force=False):
    """Fiche prompting de la dernière semaine complète."""
    return make_weekly("prompting", data, now, directory, llm, limit, force)
