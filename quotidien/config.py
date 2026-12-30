"""Chemins du projet et lecture des fichiers de configuration."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"
DATA_FILE = DATA_DIR / "articles.json"
DIGEST_DIR = DATA_DIR / "digests"
REVIEW_DIR = DATA_DIR / "reviews"
PROMPTING_DIR = DATA_DIR / "prompting"
MODELS_DIR = DATA_DIR / "models"
PODCAST_DIR = DATA_DIR / "podcast"
THEMES_DIR = DATA_DIR / "themes"
AUDIO_DIR = ROOT / "audio"  # MP3 du podcast, hors dépôt
SITE_DIR = ROOT / "site"
TEMPLATES_DIR = ROOT / "templates"
STATIC_DIR = ROOT / "static"


def load_yaml(name: str, config_dir: Path = CONFIG_DIR) -> dict[str, Any]:
    with open(config_dir / name, encoding="utf-8") as f:
        return yaml.safe_load(f) or {}


def load_sources(config_dir: Path = CONFIG_DIR) -> list[dict[str, Any]]:
    """Sources avec leurs valeurs par défaut appliquées."""
    sources = load_yaml("sources.yaml", config_dir).get("sources", [])
    result = []
    for src in sources:
        result.append(
            {
                "name": src["name"],
                "url": src["url"],
                "category": src.get("category", "actu"),
                "weight": int(src.get("weight", 1)),
                "filter": src.get("filter"),
                "summary": bool(src.get("summary", True)),
            }
        )
    return result
