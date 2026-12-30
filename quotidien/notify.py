"""Alertes : notification téléphone (ntfy.sh) et ticket GitHub « À valider »."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import requests

PARIS = ZoneInfo("Europe/Paris")
NTFY_URL = "https://ntfy.sh/"
GITHUB_API = "https://api.github.com"
QUIET_UNTIL = 7  # heure de Paris


def _hold(payload: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Avant 7 h (heure de Paris), ntfy garde l'alerte et la délivre à 7 h."""
    local = now.astimezone(PARIS)
    morning = local.replace(hour=QUIET_UNTIL, minute=0, second=0, microsecond=0)
    # ntfy refuse les délais trop courts ; le passage dure aussi quelques minutes.
    if morning - local > timedelta(minutes=5):
        payload["delay"] = str(int(morning.timestamp()))
    return payload


def candidates(
    store: dict[str, Any], now: datetime, cfg: dict[str, Any], done_field: str
) -> list[dict[str, Any]]:
    """Articles à signaler : lancements récents pas encore traités, les meilleurs d'abord."""
    max_age = timedelta(hours=int(cfg.get("max_age_hours", 48)))
    include_updates = bool(cfg.get("notify_updates", False))
    result = [
        a
        for a in store["articles"].values()
        if a.get("launch")
        and (a.get("new_agent") or include_updates)
        and not a.get(done_field)
        and now - datetime.fromisoformat(a["published"]) <= max_age
    ]
    result.sort(key=lambda a: (a.get("new_agent", False), a.get("score", 0), a["published"]), reverse=True)
    return result


def send_ntfy(
    store: dict[str, Any],
    now: datetime,
    cfg: dict[str, Any],
    topic: str,
    session: requests.Session | None = None,
) -> int:
    """Envoie une notification par nouvel agent. Renvoie le nombre d'envois réussis."""
    session = session or requests.Session()
    sent = 0
    for article in candidates(store, now, cfg, "notified")[: int(cfg.get("max_per_run", 5))]:
        title = "Nouvel agent IA" if article.get("new_agent") else f"Mise à jour : {article.get('known')}"
        payload = {
            "topic": topic,
            "title": title,
            "message": f"{article['title']}\n— {article['publisher']}",
            "click": article["link"],
            "tags": ["robot"],
            "priority": 4,
        }
        try:
            response = session.post(NTFY_URL, json=_hold(payload, now), timeout=15)
            response.raise_for_status()
        except requests.RequestException as exc:
            print(f"  ! ntfy : échec pour « {article['title'][:60]} » ({exc})")
            continue
        article["notified"] = now.isoformat(timespec="seconds")
        sent += 1
    return sent


def issue_body(article: dict[str, Any]) -> str:
    return (
        f"**Article :** [{article['title']}]({article['link']})\n"
        f"**Source :** {article['publisher']} · score {article.get('score')} · {article['published'][:10]}\n\n"
        "**À faire :**\n"
        "- Si c'est bien un nouvel agent, ajoute-le dans `config/agents.yaml` "
        "(rubrique `agents` pour le tableau, ou `known_names` pour simplement ne plus le signaler), puis ferme ce ticket.\n"
        "- Sinon, ferme ce ticket. Si les fausses alertes se répètent, ajuste `config/keywords.yaml`.\n"
    )


def open_issues(
    store: dict[str, Any],
    now: datetime,
    cfg: dict[str, Any],
    token: str,
    repo: str,
    session: requests.Session | None = None,
) -> int:
    """Ouvre un ticket GitHub par nouvel agent détecté. Renvoie le nombre de tickets créés."""
    session = session or requests.Session()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    opened = 0
    new_agents = [a for a in candidates(store, now, cfg, "issue") if a.get("new_agent")]
    for article in new_agents[: int(cfg.get("max_issues_per_run", 3))]:
        try:
            response = session.post(
                f"{GITHUB_API}/repos/{repo}/issues",
                headers=headers,
                json={"title": f"À valider : {article['title'][:200]}", "body": issue_body(article)},
                timeout=15,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            print(f"  ! GitHub : ticket non créé pour « {article['title'][:60]} » ({exc})")
            continue
        article["issue"] = response.json().get("number")
        opened += 1
    return opened


def send_model_alerts(
    events: list[dict[str, Any]],
    now: datetime,
    topic: str,
    max_alerts: int = 2,
    site_url: str = "",
    session: requests.Session | None = None,
) -> int:
    """Alerte pour chaque modèle entré dans le top. Marque les événements envoyés."""
    session = session or requests.Session()
    sent = 0
    recent = [e for e in events if not e.get("notified") and now - datetime.fromisoformat(e["date"]) <= timedelta(hours=48)]
    for event in recent[:max_alerts]:
        payload = {
            "topic": topic,
            "title": "Nouveau modèle dans le top 10",
            "message": f"{event['name']} ({event['creator']}) entre {event['rank']}e avec un indice de {event['index']}.",
            "click": f"{site_url}modeles.html",
            "tags": ["trophy"],
            "priority": 4,
        }
        try:
            session.post(NTFY_URL, json=_hold(payload, now), timeout=15).raise_for_status()
        except requests.RequestException as exc:
            print(f"  ! ntfy : échec pour {event['name']} ({exc})")
            continue
        event["notified"] = now.isoformat(timespec="seconds")
        sent += 1
    return sent
