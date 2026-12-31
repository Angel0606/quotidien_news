"""Ligne de commande.

    python -m quotidien run            collecte + détection + alertes + site
    python -m quotidien run --no-notify   sans alertes (tests en local)
    python -m quotidien run --no-llm   sans rédaction par IA (éditions automatiques)
    python -m quotidien run --force-digest   réécrit l'édition du jour
    python -m quotidien build          régénère le site depuis l'historique
    python -m quotidien check-sources  vérifie que chaque flux répond
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone

from . import build, detect, digest, fetch, llm, memoire, models, notify, podcast, store, themes
from .config import (
    AUDIO_DIR,
    DATA_FILE,
    DIGEST_DIR,
    MODELS_DIR,
    PODCAST_DIR,
    PROMPTING_DIR,
    REVIEW_DIR,
    SITE_DIR,
    THEMES_DIR,
    load_sources,
    load_yaml,
)


def _configure_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")


def _print_report(report: list[dict]) -> None:
    for r in report:
        status = f"OK  {r['count']:4d} articles" if r["ok"] else f"ÉCHEC  {r['error']}"
        print(f"  {'✓' if r['ok'] else '✗'} {r['name']:<42} {status}")


def cmd_run(args: argparse.Namespace) -> int:
    now = datetime.now(timezone.utc).replace(microsecond=0)
    keywords = load_yaml("keywords.yaml")
    agents = load_yaml("agents.yaml")
    site = load_yaml("site.yaml")
    sources = load_sources()
    rules = detect.load_rules(keywords, agents)
    podcast_cfg = load_yaml("podcast.yaml")
    data = store.load(DATA_FILE)
    exit_code = 0

    if not args.no_fetch:
        print(f"Collecte de {len(sources)} sources…")
        items, report = fetch.fetch_all(
            sources, now, max_age_days=int(keywords.get("fetch_max_age_days", 14)), ai_filter=rules.is_ai
        )
        _print_report(report)
        failed = [r for r in report if not r["ok"]]
        if len(failed) == len(sources):
            print("Toutes les sources ont échoué : problème de réseau ?")
            exit_code = 1
        added = store.merge(data, items, now)
        print(f"{len(items)} articles lus, {len(added)} nouveaux.")

    detect.analyse_all(data, rules, sources)
    removed = store.prune(data, now, int(keywords.get("retention_days", 90)))
    if removed:
        print(f"{removed} articles de plus de {keywords.get('retention_days', 90)} jours retirés.")

    launches = [a for a in data["articles"].values() if a.get("launch")]
    print(f"Lancements d'agents dans l'historique : {len(launches)} (dont {sum(a['new_agent'] for a in launches)} nouveaux noms).")

    if not args.no_notify:
        notify_cfg = keywords.get("notify") or {}
        topic = os.environ.get("NTFY_TOPIC", "").strip()
        if topic:
            print(f"Alertes téléphone envoyées : {notify.send_ntfy(data, now, notify_cfg, topic)}")
        else:
            print("NTFY_TOPIC absent : pas d'alerte téléphone.")
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
        if token and repo:
            print(f"Tickets GitHub ouverts : {notify.open_issues(data, now, notify_cfg, token, repo)}")

    store.save(data, DATA_FILE)

    # Classement des modèles (Artificial Analysis) : avant le podcast, qui s'en sert.
    models_cfg = load_yaml("models.yaml")
    aa_key = None if args.no_fetch else (os.environ.get("AA_API_KEY", "").strip() or None)
    snapshot, new_events = models.update(MODELS_DIR, now, models_cfg, aa_key)
    if snapshot and aa_key:
        print(f"Classement des modèles : {len(snapshot['models'])} modèles, n°1 {snapshot['models'][0]['name']}.")
        for e in new_events:
            print(f"  Nouveau dans le top : {e['name']} ({e['rank']}e)")
    elif not aa_key and not args.no_fetch:
        print("AA_API_KEY absente : classement des modèles non mis à jour.")

    if not args.no_editions:
        llm_cfg = load_yaml("llm.yaml")
        client = None if args.no_llm else llm.from_env(llm_cfg)
        if client is None and not args.no_llm:
            print("LLM_API_KEY absente : éditions automatiques, sans rédaction.")
        today = digest.paris_now(now).date().isoformat()
        already = memoire.titles(memoire.subjects(today, digest=DIGEST_DIR, themes=THEMES_DIR, podcast=PODCAST_DIR))
        edition = digest.make_digest(
            data,
            now,
            DIGEST_DIR,
            client,
            int(llm_cfg.get("max_articles_digest", 30)),
            force=args.force_digest,
            already=already,
        )
        if edition:
            print(f"Digest du {edition['key']} : {'rédigé par ' + str(edition['model']) if edition['llm'] else 'automatique'}.")
        selection = themes.make(data, now, THEMES_DIR, client, force=args.force_digest, already=already)
        if selection:
            print(f"Lois · Cyber · Bio du {selection['key']} : {sum(map(len, selection['content'].values()))} sujets, rédigés par {selection['model']}.")
        selections = digest.load_editions(THEMES_DIR)
        # Podcast : avant les éditions de la semaine, car il doit être prêt à 7 h.
        digests = digest.load_editions(DIGEST_DIR)
        episode = podcast.make_episode(
            digests[0] if digests else None,
            selections[0] if selections else None,
            now,
            PODCAST_DIR,
            AUDIO_DIR,
            podcast_cfg,
            client,
            os.environ.get("LLM_API_KEY", "").strip(),
            ranking=snapshot,
            models_cfg=models_cfg,
            articles=list(data["articles"].values()),
        )
        if episode:
            print(f"Épisode du {episode['key']} : {episode['duration']} s, voix {episode['voice_model']}.")
            podcast.prune(PODCAST_DIR, AUDIO_DIR, int(podcast_cfg.get("keep_episodes", 60)))
            if output := os.environ.get("GITHUB_OUTPUT"):
                with open(output, "a", encoding="utf-8") as f:
                    f.write(f"episode={episode['key']}\n")
        review = digest.make_review(data, now, REVIEW_DIR, client, int(llm_cfg.get("max_articles_review", 40)))
        if review:
            print(f"Revue {review['key']} : {'rédigée par ' + str(review['model']) if review['llm'] else 'automatique'}.")
        sheet = digest.make_prompting(data, now, PROMPTING_DIR, client, int(llm_cfg.get("max_articles_digest", 30)))
        if sheet:
            print(f"Fiche prompting {sheet['key']} : {'rédigée par ' + str(sheet['model']) if sheet['llm'] else 'automatique'}.")

    events = models.load_events(MODELS_DIR)
    topic = os.environ.get("NTFY_TOPIC", "").strip()
    if topic and not args.no_notify and any(not e.get("notified") for e in events):
        sent = notify.send_model_alerts(events, now, topic, int(models_cfg.get("max_alerts_per_run", 2)), site.get("url", ""))
        models.save_events(MODELS_DIR, events)
        print(f"Alertes « nouveau modèle » envoyées : {sent}")

    index = build.build_site(
        data,
        agents,
        site,
        SITE_DIR,
        now,
        source_count=len(sources),
        digests=digest.load_editions(DIGEST_DIR),
        reviews=digest.load_editions(REVIEW_DIR),
        sheets=digest.load_editions(PROMPTING_DIR),
        models_view=models.views(snapshot, events, models_cfg),
        prompting_cfg=load_yaml("prompting.yaml"),
        episodes=podcast.load_episodes(PODCAST_DIR, AUDIO_DIR),
        podcast_cfg=podcast_cfg,
        audio_dir=AUDIO_DIR,
        selections=digest.load_editions(THEMES_DIR),
    )
    print(f"Site généré : {index}")
    return exit_code


def cmd_build(args: argparse.Namespace) -> int:
    args.no_fetch = True
    args.no_notify = True
    args.no_editions = True
    args.no_llm = True
    args.force_digest = False
    return cmd_run(args)


def cmd_check_sources(args: argparse.Namespace) -> int:
    now = datetime.now(timezone.utc)
    keywords = load_yaml("keywords.yaml")
    rules = detect.load_rules(keywords, load_yaml("agents.yaml"))
    sources = load_sources()
    _, report = fetch.fetch_all(sources, now, max_age_days=int(keywords.get("fetch_max_age_days", 14)), ai_filter=rules.is_ai)
    _print_report(report)
    failed = sum(not r["ok"] for r in report)
    print(f"{len(sources) - failed}/{len(sources)} sources OK.")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    _configure_output()
    parser = argparse.ArgumentParser(prog="quotidien", description="Quotidien IA : actu des agents IA.")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="collecte, détection, alertes et génération du site")
    run.add_argument("--no-notify", action="store_true", help="ne pas envoyer d'alerte ni ouvrir de ticket")
    run.add_argument("--no-fetch", action="store_true", help="ne pas collecter, utiliser l'historique")
    run.add_argument("--no-llm", action="store_true", help="ne pas appeler l'IA (éditions automatiques)")
    run.add_argument("--no-editions", action="store_true", help="ne créer ni digest ni revue")
    run.add_argument("--force-digest", action="store_true", help="réécrire l'édition du jour")
    run.set_defaults(func=cmd_run)

    sub.add_parser("build", help="régénère le site depuis l'historique").set_defaults(func=cmd_build)
    sub.add_parser("check-sources", help="vérifie que chaque flux répond").set_defaults(func=cmd_check_sources)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
