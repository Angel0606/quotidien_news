"""Classement des modèles d'IA (API gratuite d'Artificial Analysis).

Une requête par jour suffit (l'offre gratuite en permet 100). La dernière réponse
est gardée dans data/models/latest.json : si l'API ne répond pas, la page garde
le classement précédent. Quand un modèle entre dans le top, un événement est
enregistré (data/models/events.json) et peut déclencher une alerte.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

API_URL = "https://artificialanalysis.ai/api/v2/language/models/free"
SOURCE_URL = "https://artificialanalysis.ai/"
MAX_PAGES = 20
EVENTS_DAYS = 120
PARIS = ZoneInfo("Europe/Paris")
HISTORY_FIELDS = ("name", "creator", "rank", "index")


class ModelsError(Exception):
    pass


def fetch(api_key: str, session: requests.Session | None = None, timeout: int = 30) -> dict[str, Any]:
    """Toutes les pages de la liste gratuite des modèles."""
    session = session or requests.Session()
    headers = {"x-api-key": api_key, "Accept": "application/json"}
    models: list[dict[str, Any]] = []
    version = None
    for page in range(1, MAX_PAGES + 1):
        try:
            response = session.get(API_URL, headers=headers, params={"page": page}, timeout=timeout)
        except requests.RequestException as exc:
            raise ModelsError(f"réseau : {type(exc).__name__}") from exc
        if response.status_code != 200:
            raise ModelsError(f"HTTP {response.status_code} : {response.text[:200]}")
        body = response.json()
        version = body.get("intelligence_index_version", version)
        models.extend(body.get("data") or [])
        if not (body.get("pagination") or {}).get("has_more"):
            break
    if not models:
        raise ModelsError("liste vide")
    return {"version": version, "data": models}


# --- Mise en forme ---------------------------------------------------------------

_VARIANT_RE = re.compile(r"\s*\(([^)]*)\)\s*$")


def split_name(name: str) -> tuple[str, str]:
    """« Claude Fable 5.2 (high) » → (« Claude Fable 5.2 », « high »)."""
    match = _VARIANT_RE.search(name)
    if not match:
        return name.strip(), ""
    return name[: match.start()].strip(), match.group(1).strip()


def _contains_any(text: str, patterns: list[str]) -> bool:
    text = text.lower()
    return any(p.lower() in text for p in patterns)


def access_for(creator: str, cfg: dict[str, Any]) -> dict[str, Any] | None:
    lowered = creator.lower()
    for key, info in (cfg.get("access") or {}).items():
        if key.lower() in lowered:
            return info
    return None


def normalize(raw: list[dict[str, Any]], cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """Un modèle par nom de base (meilleure variante), trié du plus au moins performant."""
    domains = cfg.get("domains") or {}
    best: dict[str, dict[str, Any]] = {}
    for m in raw:
        evals = m.get("evaluations") or {}
        index = evals.get("artificial_analysis_intelligence_index")
        if index is None:
            continue
        base, variant = split_name(m.get("name") or m.get("slug") or "?")
        creator = (m.get("model_creator") or {}).get("name") or "?"
        pricing = m.get("pricing") or {}
        perf = m.get("performance_v3") or {}
        cost = (m.get("artificial_analysis_intelligence_index_cost") or {}).get("cost_per_task") or {}
        name_l = base.lower()
        item = {
            "id": m.get("id"),
            "slug": m.get("slug"),
            "name": base,
            "variant": variant,
            "creator": creator,
            "color": (m.get("model_creator") or {}).get("color"),
            "release_date": m.get("release_date"),
            "index": round(float(index), 1),
            "domains": {label: round(float(evals[key]), 1) for key, label in domains.items() if evals.get(key) is not None},
            "price_in": pricing.get("price_1m_input_tokens"),
            "price_out": pricing.get("price_1m_output_tokens"),
            "cost_per_task": cost.get("total_cost"),
            "speed": perf.get("mean_output_tokens_per_second"),
            "open_weights": _contains_any(name_l, cfg.get("open_weight_patterns") or [])
            and not _contains_any(name_l, cfg.get("closed_patterns") or []),
        }
        key = f"{creator}|{base}".lower()
        if key not in best or item["index"] > best[key]["index"]:
            best[key] = item
    ranked = sorted(best.values(), key=lambda x: (-x["index"], x["name"]))
    for rank, item in enumerate(ranked, 1):
        item["rank"] = rank
    return ranked


def load_snapshot(directory: Path) -> dict[str, Any] | None:
    path = directory / "latest.json"
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")


def load_events(directory: Path) -> list[dict[str, Any]]:
    path = directory / "events.json"
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_history(directory: Path, snapshot: dict[str, Any], now: datetime) -> Path:
    """Copie datée du classement (une par jour, heure de Paris), pour mesurer les évolutions."""
    path = directory / "historique" / f"{now.astimezone(PARIS):%Y-%m-%d}.json"
    _write(path, {
        "index_version": snapshot["index_version"],
        "models": [{field: m[field] for field in HISTORY_FIELDS} for m in snapshot["models"]],
    })
    return path


def compare(before: dict[str, Any], after: dict[str, Any]) -> list[dict[str, Any]]:
    """Évolutions entre deux copies. Aucune si l'indice a changé de version : les notes ne se comparent pas."""
    if before.get("index_version") != after.get("index_version"):
        return []
    old = {(m["creator"], m["name"]): m for m in before["models"]}
    changes = []
    for m in after["models"]:
        o = old.get((m["creator"], m["name"]))
        if o is None or (o["rank"], o["index"]) != (m["rank"], m["index"]):
            changes.append({
                "name": m["name"],
                "creator": m["creator"],
                "rank": m["rank"],
                "index": m["index"],
                "rank_before": o and o["rank"],
                "index_before": o and o["index"],
            })
    return changes


def new_entrants(previous: list[dict[str, Any]], current: list[dict[str, Any]], top: int) -> list[dict[str, Any]]:
    """Modèles présents dans le top `top` actuel mais absents de l'ancien classement complet."""
    known = {f"{m['creator']}|{m['name']}".lower() for m in previous}
    return [m for m in current[:top] if f"{m['creator']}|{m['name']}".lower() not in known]


def update(
    directory: Path,
    now: datetime,
    cfg: dict[str, Any],
    api_key: str | None,
    session: requests.Session | None = None,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Met à jour le classement. Renvoie (instantané, nouveaux événements)."""
    previous = load_snapshot(directory)
    if not api_key:
        return previous, []
    try:
        raw = fetch(api_key, session)
        ranking = normalize(raw["data"], cfg)
    except (ModelsError, ValueError, TypeError, KeyError, AttributeError) as exc:
        # Réponse illisible comprise : le podcast, fait ensuite, ne doit pas en dépendre.
        print(f"  ! Artificial Analysis indisponible : {exc}")
        return previous, []
    if not ranking:
        print("  ! Artificial Analysis : aucun modèle noté.")
        return previous, []

    snapshot = {
        "fetched_at": now.isoformat(timespec="seconds"),
        "index_version": raw["version"],
        "source": SOURCE_URL,
        "models": ranking,
    }

    events: list[dict[str, Any]] = []
    if previous:  # pas d'événement au tout premier relevé
        for m in new_entrants(previous["models"], ranking, int(cfg.get("alert_top", 10))):
            events.append(
                {
                    "date": now.isoformat(timespec="seconds"),
                    "name": m["name"],
                    "creator": m["creator"],
                    "rank": m["rank"],
                    "index": m["index"],
                    "notified": None,
                }
            )

    all_events = events + load_events(directory)
    cutoff = now - timedelta(days=EVENTS_DAYS)
    all_events = [e for e in all_events if datetime.fromisoformat(e["date"]) >= cutoff]
    _write(directory / "latest.json", snapshot)
    _write(directory / "events.json", all_events)
    save_history(directory, snapshot, now)
    return snapshot, events


def views(snapshot: dict[str, Any] | None, events: list[dict[str, Any]], cfg: dict[str, Any]) -> dict[str, Any]:
    """Données de la page « Quel modèle ? »."""
    if not snapshot:
        return {"available": False}
    models = snapshot["models"]
    for m in models:
        m["access"] = access_for(m["creator"], cfg)

    top = models[: int(cfg.get("top_count", 15))]
    open_models = [m for m in models if m["open_weights"]][:8]

    # Meilleur rapport qualité-prix : parmi les modèles à au moins 75 % de l'indice du meilleur.
    floor = models[0]["index"] * 0.75 if models else 0
    priced = [m for m in models if m.get("cost_per_task") and m["index"] >= floor]
    value = sorted(priced, key=lambda m: m["index"] / m["cost_per_task"], reverse=True)[:6]

    fast = sorted((m for m in models[:30] if m.get("speed")), key=lambda m: m["speed"], reverse=True)[:6]

    # Rang de chaque modèle sur chaque type de tâche (1 + nombre de modèles strictement meilleurs),
    # et ses points forts : les types où son rang est le meilleur.
    labels = list((cfg.get("domains") or {}).values())
    short = cfg.get("domain_short") or {}
    for label in labels:
        scores = [m["domains"][label] for m in models if label in m["domains"]]
        for m in models:
            if label in m["domains"]:
                m.setdefault("domain_ranks", {})[label] = 1 + sum(1 for v in scores if v > m["domains"][label])
    for m in models:
        ranks = m.get("domain_ranks") or {}
        best = min(ranks.values()) if ranks else None
        m["strengths"] = [
            {"label": label, "short": short.get(label, label), "rank": best}
            for label in labels if ranks.get(label) == best
        ] if best is not None else []
    task_columns = [
        {"label": label, "short": short.get(label, label), "what": (cfg.get("domain_notes") or {}).get(label),
         "hint": (cfg.get("domain_hint") or {}).get(label),
         "best": max((m["domains"][label] for m in top if label in m["domains"]), default=None)}
        for label in labels
    ]

    domain_leaders = []
    for label in labels:
        scored = sorted((m for m in models if label in m["domains"]), key=lambda m: m["domains"][label], reverse=True)
        if scored:
            domain_leaders.append({"label": label, "models": scored[:3], "what": (cfg.get("domain_notes") or {}).get(label)})

    return {
        "available": True,
        "fetched_at": snapshot["fetched_at"],
        "index_version": snapshot.get("index_version"),
        "count": len(models),
        "top": top,
        "open_models": open_models,
        "value": value,
        "fast": fast,
        "domain_leaders": domain_leaders,
        "events": events[:10],
        "explained": cfg.get("index_explained") or {},
        "task_columns": task_columns,
    }


def save_events(directory: Path, events: list[dict[str, Any]]) -> None:
    _write(directory / "events.json", events)
