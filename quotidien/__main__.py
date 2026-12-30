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

from . import build, detect, digest, fetch, llm, notify, store
from .config import DATA_FILE, DIGEST_DIR, REVIEW_DIR, SITE_DIR, load_sources, load_yaml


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

    if not args.no_editions:
        llm_cfg = load_yaml("llm.yaml")
        client = None if args.no_llm else llm.from_env(llm_cfg)
        if client is None and not args.no_llm:
            print("LLM_API_KEY absente : éditions automatiques, sans rédaction.")
        edition = digest.make_digest(
            data, now, DIGEST_DIR, client, int(llm_cfg.get("max_articles_digest", 30)), force=args.force_digest
        )
        if edition:
            print(f"Digest du {edition['key']} : {'rédigé par ' + str(edition['model']) if edition['llm'] else 'automatique'}.")
        review = digest.make_review(data, now, REVIEW_DIR, client, int(llm_cfg.get("max_articles_review", 40)))
        if review:
            print(f"Revue {review['key']} : {'rédigée par ' + str(review['model']) if review['llm'] else 'automatique'}.")

    index = build.build_site(
        data,
        agents,
        site,
        SITE_DIR,
        now,
        source_count=len(sources),
        digests=digest.load_editions(DIGEST_DIR),
        reviews=digest.load_editions(REVIEW_DIR),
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
