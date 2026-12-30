"""Podcast : l'épisode du jour, écrit puis lu par l'IA à partir du digest rédigé.

Le script et les infos de l'épisode vont dans `data/podcast/` (dans le dépôt).
Le MP3 va dans `audio/` (hors dépôt, pour ne pas l'alourdir) : le workflow le
conserve dans la release GitHub « podcast » et le recopie dans le site.
"""

from __future__ import annotations

import base64
import io
import json
import wave
from datetime import date, datetime
from pathlib import Path
from typing import Any

import requests

from . import digest
from .llm import LLM, LLMError

GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
SAMPLE_RATE = 24000

DAYS = ["lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche"]
MONTHS = [
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
]

SCRIPT_SYSTEM = """Tu écris l'épisode du jour du podcast « Quotidien IA », en français, pour un auditeur curieux mais non spécialiste.
Flash info chaleureux à deux voix : {main} présente et mène l'épisode, {second} intervient.

Règles impératives :
1. Utilise UNIQUEMENT les faits du digest fourni. N'invente rien, n'exagère rien. Garde les réserves (« à confirmer », « selon une étude »). Ne présente comme nouveau, lancé ou mis à jour que ce que le digest présente ainsi.
2. Texte destiné à l'oreille : phrases courtes, transitions naturelles, aucun emoji, aucune liste, aucun lien, aucun titre. Écris les nombres en toutes lettres.
3. {plan}
4. {length} mots au total : c'est important, un texte plus court est refusé.
5. {main} raconte : pour chaque sujet, 3 à 5 phrases complètes (50 à 70 mots) qui disent ce qui se passe, comment ça marche et pour qui. {second} complète en 1 ou 2 phrases courtes (15 à 25 mots) : elle apporte une précision, un chiffre, une réserve ou ce que ça change pour l'auditeur, tirés du digest eux aussi. Pas de bavardage, pas de « absolument » ni de « tout à fait », et ils ne s'appellent jamais par leur nom.
6. Une réplique de {main} puis une de {second} par sujet. {main} dit au moins les deux tiers du texte.
7. N'écris ni bonjour, ni date, ni au revoir : ils sont ajoutés automatiquement.
8. "partie" indique de quoi parle la réplique : "agents", "loi", "cyber" ou "bio".
9. Réponds uniquement en JSON : {"repliques": [{"voix": "{main}", "partie": "agents", "texte": "..."}, {"voix": "{second}", "partie": "agents", "texte": "..."}]}"""

PLAN_SIMPLE = (
    "5 à 6 sujets, les agents IA d'abord, puis un sujet de loi, un de cybersécurité et un de santé ou recherche "
    "si le digest en contient : ce qui sort, ce que ça fait, ce que ça change pour l'auditeur."
)
PLAN_THEMES = (
    "Deux parties. D'abord 3 sujets du digest sur les agents IA et les grands acteurs : ce qui sort, ce que ça fait, "
    "ce que ça change. Ensuite la séquence « Lois, cyber et santé », annoncée en une courte phrase, avec exactement un sujet "
    "par thème dans l'ordre loi, cyber, bio, tiré de \"sequence_themes\" : {main} présente le sujet, {second} donne ce qu'il faut "
    "retenir. Si un thème est vide, {main} dit en une phrase qu'il n'y a rien de marquant. Ne traite pas deux fois le même sujet."
)
THEME_PARTS = {"loi", "cyber", "bio"}
# Avant cette heure (Paris), on attend le passage suivant plutôt que de faire un épisode sans la séquence.
WAIT_THEMES_UNTIL = (6, 30)

MIN_WORDS, MAX_WORDS = 150, 1000
# Visé : si le premier jet est trop court ou si la seconde voix domine, on en demande un autre.
GOOD_WORDS, GOOD_SHARE = 360, 0.6
# Débit de parole plausible (mots par minute) : en dehors, l'audio est tronqué ou défectueux.
MIN_PACE, MAX_PACE = 100, 270


class PodcastError(Exception):
    pass


def spoken_date(day: date) -> str:
    number = "premier" if day.day == 1 else str(day.day)
    return f"{DAYS[day.weekday()]} {number} {MONTHS[day.month - 1]} {day.year}"


def _body(raw: dict[str, Any], main: str, second: str) -> list[tuple[str, str]]:
    """Répliques (voix, texte) de la réponse de l'IA, vérifiées."""
    lines = raw.get("repliques")
    if not isinstance(lines, list):
        raise PodcastError("script sans répliques")
    body = [
        (second if line.get("voix") == second else main, " ".join(line["texte"].split()))
        for line in lines
        if isinstance(line, dict) and isinstance(line.get("texte"), str) and line["texte"].strip()
    ]
    words = sum(len(text.split()) for _, text in body)
    if not MIN_WORDS <= words <= MAX_WORDS:
        raise PodcastError(f"script de {words} mots")
    return body


def _missing_parts(raw: dict[str, Any]) -> list[str]:
    """Thèmes dont aucune réplique ne parle."""
    lines = raw.get("repliques") or []
    return sorted(THEME_PARTS - {line.get("partie") for line in lines if isinstance(line, dict) and line.get("texte")})


def _balance(body: list[tuple[str, str]], main: str) -> tuple[int, float]:
    """Nombre de mots, et part dite par la voix principale."""
    words = sum(len(text.split()) for _, text in body)
    return words, sum(len(text.split()) for voice, text in body if voice == main) / words


def _is_good(body: list[tuple[str, str]], main: str) -> bool:
    words, share = _balance(body, main)
    return words >= GOOD_WORDS and share >= GOOD_SHARE


def make_script(edition: dict[str, Any], llm: LLM, voices: list[str], selection: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """Répliques de l'épisode. L'ouverture et la fin sont fixes : la date est donc toujours juste."""
    main, second = voices
    length = "550 à 700" if selection else "450 à 600"
    system = (
        SCRIPT_SYSTEM.replace("{plan}", PLAN_THEMES if selection else PLAN_SIMPLE)
        .replace("{length}", length)
        .replace("{main}", main)
        .replace("{second}", second)
    )
    request = "Digest du jour :\n" + json.dumps(edition["content"], ensure_ascii=False)
    if selection:
        leads = {
            theme: {k: topics[0][k] for k in ("etiquette", "titre", "resume", "retenir")} if topics else None
            for theme, topics in selection["content"].items()
        }
        request += "\n\nsequence_themes :\n" + json.dumps(leads, ensure_ascii=False)
    raw = llm.chat_json(system, request)
    body = _body(raw, main, second)
    missing = _missing_parts(raw) if selection else []
    if missing or not _is_good(body, main):
        words, share = _balance(body, main)
        print(f"  Script à reprendre : {words} mots, {main} {share:.0%}, thèmes manquants : {', '.join(missing) or 'aucun'}.")
        request += (
            f"\n\nTon premier essai faisait {words} mots, dont {share:.0%} pour {main}. "
            f"Il faut {length} mots, dont au moins 66 % pour {main} : développe ses répliques avec les faits du digest."
        )
        if missing:
            request += f" Il manquait la séquence sur : {', '.join(missing)}. Les trois thèmes sont obligatoires."
        try:
            raw = llm.chat_json(system, request)
            retry = _body(raw, main, second)
            still = _missing_parts(raw) if selection else []
            better = _is_good(retry, main) or _balance(retry, main) > _balance(body, main)
            if len(still) < len(missing) or (len(still) == len(missing) and better):
                body = retry
        except (PodcastError, LLMError) as exc:
            print(f"  ! Seconde version du script impossible ({exc}) : on garde la première.")
    day = date.fromisoformat(edition["key"])
    intro = (
        f"Bonjour, et bienvenue dans Quotidien IA. Nous sommes le {spoken_date(day)}. "
        "Le texte et les voix de cet épisode sont générés par une intelligence artificielle."
    )
    script: list[dict[str, str]] = []
    for voice, text in [
        (main, intro),
        *body,
        (second, "Toutes les sources sont sur le site."),
        (main, "C'était Quotidien IA. Bonne journée, et à demain !"),
    ]:
        if script and script[-1]["voice"] == voice:
            script[-1]["text"] += " " + text  # même voix deux fois de suite : une seule réplique
        else:
            script.append({"voice": voice, "text": text})
    return script


def _pcm(response: dict[str, Any]) -> tuple[bytes, int, int]:
    """Son brut (16 bits), fréquence et nombre de canaux, que Gemini réponde en WAV ou en PCM."""
    try:
        candidate = response["candidates"][0]
        parts = [p["inlineData"] for p in candidate["content"]["parts"] if "inlineData" in p]
        raw = b"".join(base64.b64decode(p["data"]) for p in parts)
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise PodcastError("réponse sans audio") from exc
    if candidate.get("finishReason") not in (None, "STOP"):
        raise PodcastError(f"audio interrompu ({candidate['finishReason']})")
    if not raw:
        raise PodcastError("réponse sans audio")
    if raw[:4] == b"RIFF":
        try:
            with wave.open(io.BytesIO(raw)) as w:
                if w.getsampwidth() != 2:
                    raise PodcastError("format audio inattendu")
                return w.readframes(w.getnframes()), w.getframerate(), w.getnchannels()
        except (wave.Error, EOFError) as exc:
            raise PodcastError("WAV illisible") from exc
    return raw, SAMPLE_RATE, 1


def _speech_request(turns: list[dict[str, str]], voices: list[str], model: str) -> dict[str, Any]:
    if "gemini-3.1" in model:  # ancien format : les noms sont écrits dans le texte
        parts = [{"text": "\n".join(f"{t['voice']}: {t['text']}" for t in turns)}]
    else:
        parts = [{"text": t["text"], "speechMetadata": {"speaker": t["voice"]}} for t in turns]
    speakers = [{"speaker": v, "voiceConfig": {"prebuiltVoiceConfig": {"voiceName": v}}} for v in voices]
    return {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "speechConfig": {"multiSpeakerVoiceConfig": {"speakerVoiceConfigs": speakers}},
        },
    }


def speak(turns: list[dict[str, str]], cfg: dict[str, Any], api_key: str, session: requests.Session | None = None) -> tuple[bytes, int, int, str]:
    """Fait lire les répliques. Un essai par modèle : le quota gratuit est petit, le passage suivant réessaiera."""
    session = session or requests.Session()
    words = sum(len(t["text"].split()) for t in turns)
    errors = []
    for model in cfg["tts_models"]:
        try:
            response = session.post(
                GEMINI_URL.format(model=model),
                json=_speech_request(turns, cfg["voices"], model),
                headers={"x-goog-api-key": api_key},
                timeout=int(cfg.get("timeout", 120)),
            )
            if response.status_code != 200:
                raise PodcastError(f"HTTP {response.status_code}")
            pcm, rate, channels = _pcm(response.json())
            pace = words / (len(pcm) / 2 / channels / rate / 60)
            if not MIN_PACE <= pace <= MAX_PACE:
                raise PodcastError(f"durée anormale ({pace:.0f} mots par minute)")
            return pcm, rate, channels, model
        except (PodcastError, requests.RequestException, ValueError, ZeroDivisionError) as exc:
            reason = str(exc) if isinstance(exc, PodcastError) else type(exc).__name__
            print(f"  ! voix {model} indisponible ({reason})")
            errors.append(f"{model} : {reason}")
    raise PodcastError(" | ".join(errors))


def to_mp3(pcm: bytes, rate: int, channels: int, bitrate: int) -> bytes:
    import lameenc

    encoder = lameenc.Encoder()
    encoder.set_bit_rate(bitrate)
    encoder.set_in_sample_rate(rate)
    encoder.set_channels(channels)
    encoder.set_quality(2)
    encoder.silence()
    return bytes(encoder.encode(pcm) + encoder.flush())


def load_episodes(directory: Path, audio_dir: Path) -> list[dict[str, Any]]:
    """Épisodes dont le MP3 est disponible, le plus récent d'abord."""
    return [e for e in digest.load_editions(directory) if (audio_dir / f"{e['key']}.mp3").exists()]


def make_episode(
    edition: dict[str, Any] | None,
    selection: dict[str, Any] | None,
    now: datetime,
    directory: Path,
    audio_dir: Path,
    cfg: dict[str, Any],
    llm: LLM | None,
    api_key: str,
    session: requests.Session | None = None,
) -> dict[str, Any] | None:
    """Crée l'épisode du jour s'il manque. Renvoie l'épisode créé, sinon None (le passage suivant réessaiera)."""
    if not cfg.get("enabled") or not llm or not api_key or not edition or not edition.get("llm"):
        return None
    key = edition["key"]
    if key != digest.paris_now(now).date().isoformat():
        return None
    mp3_path = audio_dir / f"{key}.mp3"
    info_path = directory / f"{key}.json"
    if mp3_path.exists() and info_path.exists():
        done = json.loads(info_path.read_text(encoding="utf-8"))
        if done.get("digest_at") == edition["generated_at"] and done.get("voices") == cfg["voices"]:
            return None  # déjà fait ; refait si le digest a été réécrit ou si les voix ont changé
    if selection and selection["key"] != key:
        selection = None  # sélection de la veille
    local = digest.paris_now(now)
    if not selection and (local.hour, local.minute) < WAIT_THEMES_UNTIL:
        print("  Podcast : la sélection Lois · Cyber · Bio manque encore, on attend le passage suivant.")
        return None
    try:
        script = make_script(edition, llm, cfg["voices"], selection)
        pcm, rate, channels, model = speak(script, cfg, api_key, session)
        mp3 = to_mp3(pcm, rate, channels, int(cfg.get("bitrate", 96)))
    except (PodcastError, LLMError) as exc:
        print(f"  ! Pas d'épisode pour l'instant : {exc}")
        return None
    audio_dir.mkdir(parents=True, exist_ok=True)
    mp3_path.write_bytes(mp3)
    episode = {
        "kind": "podcast",
        "key": key,
        "generated_at": now.isoformat(timespec="seconds"),
        "digest_at": edition["generated_at"],
        "title": edition["content"]["titre"],
        "description": edition["content"].get("chapo", ""),
        "voices": cfg["voices"],
        "turns": script,
        "themes_at": selection["generated_at"] if selection else None,
        "duration": round(len(pcm) / 2 / channels / rate),
        "size": len(mp3),
        "model": llm.model,
        "voice_model": model,
    }
    digest.save_edition(episode, directory)
    return episode


def prune(directory: Path, audio_dir: Path, keep: int) -> int:
    """Supprime les épisodes au-delà des `keep` plus récents (infos et MP3)."""
    keys = sorted({p.stem for p in [*directory.glob("*.json"), *audio_dir.glob("*.mp3")]}, reverse=True)
    for key in keys[max(1, keep):]:
        (directory / f"{key}.json").unlink(missing_ok=True)
        (audio_dir / f"{key}.mp3").unlink(missing_ok=True)
    return len(keys[max(1, keep):])
