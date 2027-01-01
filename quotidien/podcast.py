"""Podcast : l'épisode du jour, écrit puis lu par l'IA à partir du digest rédigé.

Le script et les infos de l'épisode vont dans `data/podcast/` (dans le dépôt).
Le MP3 va dans `audio/` (hors dépôt, pour ne pas l'alourdir) : le workflow le
conserve dans la release GitHub « podcast » et le recopie dans le site.
"""

from __future__ import annotations

import base64
import io
import json
import re
import wave
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import requests

from . import digest, memoire, models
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
1. Utilise UNIQUEMENT les faits du digest et des blocs fournis avec lui. N'invente rien, n'exagère rien. Garde les réserves (« à confirmer », « selon une étude »). Ne présente comme nouveau, lancé ou mis à jour que ce que le digest présente ainsi.
2. Texte destiné à l'oreille : phrases courtes, transitions naturelles, aucun emoji, aucune liste, aucun lien, aucun titre. Écris les nombres en toutes lettres.
3. {plan}
4. {length} mots au total : c'est important, un texte plus court est refusé.
5. {main} raconte : pour chaque sujet, 3 à 5 phrases complètes (50 à 70 mots) qui disent ce qui se passe, comment ça marche et pour qui. {second} complète en 1 ou 2 phrases courtes (15 à 25 mots) : elle apporte une précision, un chiffre, une réserve ou ce que ça change pour l'auditeur, tirés du digest eux aussi. Pas de bavardage, pas de « absolument » ni de « tout à fait », et ils ne s'appellent jamais par leur nom.
6. Une réplique de {main} puis une de {second} par sujet. {main} dit au moins les deux tiers du texte.
7. N'écris ni bonjour, ni date, ni au revoir : ils sont ajoutés automatiquement.
8. "partie" indique de quoi parle la réplique : "agents", "affaire", "modele", "loi", "cyber" ou "bio". "articles" reprend les identifiants d'articles du sujet raconté, tels que fournis (liste vide s'il n'y en a pas).
9. Réponds uniquement en JSON : {"repliques": [{"voix": "{main}", "partie": "agents", "articles": ["id"], "texte": "..."}, {"voix": "{second}", "partie": "agents", "articles": ["id"], "texte": "..."}]}"""

PLAN_SIMPLE = (
    "5 à 6 sujets, les agents IA d'abord, puis un sujet de loi, un de cybersécurité et un de santé ou recherche "
    "si le digest en contient : ce qui sort, ce que ça fait, ce que ça change pour l'auditeur."
)
PLAN_THEMES = (
    "Deux parties. D'abord 3 sujets du digest sur les agents IA et les grands acteurs : ce qui sort, ce que ça fait, "
    "ce que ça change. Ensuite la séquence « Lois, cyber et santé », annoncée en une courte phrase, avec exactement un sujet "
    "par thème dans l'ordre loi, cyber, bio, tiré de \"sequence_themes\" : {main} présente le sujet, {second} donne ce qu'il faut "
    "retenir. Ces sujets sont imposés : ne les remplace par aucun autre, même s'ils prolongent un sujet déjà traité. Si un thème est vide, {main} dit en une phrase qu'il n'y a rien de marquant. Ne traite pas deux fois le même sujet."
)
# Grandes affaires : sujets en plus les jours chargés, l'épisode s'allonge d'autant.
BIG_STORIES, BIG_MEDIAS = 2, 6  # au plus 2, suivies chacune par au moins 6 médias
BIG_WORDS = (80, 95)  # mots ajoutés par affaire (minimum, maximum)
BIG_RULES = (
    " En plus des sujets ci-dessus, et sans en retirer aucun, raconte au début de l'épisode chaque sujet de "
    "\"grandes_affaires\" : une réplique de {main} puis une de {second} par affaire, avec \"partie\": \"affaire\". "
    "Ces affaires ne comptent pas parmi les sujets du digest demandés : choisis-en d'autres."
)
THEME_PARTS = {"loi", "cyber", "bio"}
# Séquence « Nouveaux modèles »
RECENT_MODEL_DAYS = 14  # un modèle sorti depuis moins longtemps est présenté comme nouveau
USE_DAYS, USE_ARTICLES = 7, 5  # sinon : articles récents montrant un modèle du classement à l'œuvre
MODEL_RULES = (
    "Séquence « Nouveaux modèles » : une réplique de {main} puis une de {second}, avec \"partie\": \"modele\", "
    "placées juste avant la séquence « Lois, cyber et santé » (à la fin s'il n'y en a pas). "
    "Parle des tâches où le modèle est bon, pas seulement de son rang. N'appelle pas « succès » un simple bon score. "
    "Toute affirmation d'un éditeur est attribuée à cet éditeur."
)
MODEL_NEW = (
    " Le sujet est la fiche \"nouveau_modele\" : n'ajoute rien qui n'y figure pas. Dis sa date de sortie et "
    "cite Artificial Analysis pour son rang. Les prix sont en dollars par million de jetons. "
    "\"ou_l_essayer\" décrit l'appli de l'éditeur : ne dis pas que ce modèle précis y est gratuit."
)
MODEL_USE = (
    " Choisis dans \"usages_modeles\" au plus un article montrant un usage ou un succès concret d'un modèle, "
    "et mets son identifiant dans \"articles\" de ces deux répliques. Si aucun ne convient, ne fais pas "
    "de séquence, sans le signaler."
)
# Avant cette heure (Paris), on attend le passage suivant plutôt que de faire un épisode sans la séquence.
WAIT_THEMES_UNTIL = (6, 30)

MIN_WORDS, MAX_WORDS = 150, 1200
# Visé : si le premier jet est trop court ou si la seconde voix domine, on en demande un autre.
GOOD_WORDS, GOOD_SHARE = 360, 0.6
# Débit de parole plausible (mots par minute) : en dehors, l'audio est tronqué ou défectueux.
MIN_PACE, MAX_PACE = 100, 270


class PodcastError(Exception):
    pass


def spoken_date(day: date) -> str:
    number = "premier" if day.day == 1 else str(day.day)
    return f"{DAYS[day.weekday()]} {number} {MONTHS[day.month - 1]} {day.year}"


def _cites(text: str, name: str) -> bool:
    """Le nom exact du modèle : « Claude Opus 5 » ne doit pas attraper « Claude Opus 5.6 »."""
    return bool(re.search(rf"(?<![\w.-]){re.escape(name)}(?![\w-]|\.\d)", text, re.IGNORECASE))


def _fiche(model: dict[str, Any], ranking: list[dict[str, Any]], cfg: dict[str, Any]) -> dict[str, Any]:
    """Ce que l'IA a le droit de dire d'un nouveau modèle."""
    ranks = {
        label: 1 + sum(1 for m in ranking if m["domains"].get(label, -1) > score)
        for label, score in model["domains"].items()
    }
    ordered = sorted(ranks.items(), key=lambda kv: kv[1])
    # Les trois meilleurs domaines, et tous les ex æquo s'il est premier (ou au même rang) partout.
    strengths = [kv for i, kv in enumerate(ordered) if i < 3 or kv[1] == ordered[0][1]]
    access = models.access_for(model["creator"], cfg)
    fiche = {
        "nom": model["name"],
        "editeur": model["creator"],
        "date_de_sortie": spoken_date(date.fromisoformat(model["release_date"])),
        "rang_artificial_analysis": f"{model['rank']} sur {len(ranking)}",
        "meilleurs_domaines": [{"tache": label, "rang": rank} for label, rank in strengths],
        "prix_dollars_par_million_de_jetons": (
            {"entree": model["price_in"], "sortie": model["price_out"]} if model.get("price_in") is not None else None
        ),
        "ou_l_essayer": {"appli": access["app"], "acces": access["free"]} if access else None,
    }
    return {k: v for k, v in fiche.items() if v}


def pick_model(
    ranking: dict[str, Any] | None,
    cfg: dict[str, Any],
    articles: list[dict[str, Any]],
    episodes: list[dict[str, Any]],
    now: datetime,
) -> dict[str, Any] | None:
    """Sujet de la séquence « Nouveaux modèles » : un nouveau modèle, sinon des usages, sinon rien.

    `episodes` : ceux des jours précédents, pour ne pas présenter deux fois la même chose.
    """
    if not ranking:
        return None
    told = [e["modele_presente"] for e in episodes if e.get("modele_presente")]
    presented = {(m.get("editeur"), m.get("nom")) for m in told if m["cas"] == "nouveau"}
    today = digest.paris_now(now).date()
    listed = ranking["models"]
    # Seuls les premiers du classement intéressent le podcast (nouveauté comme usage).
    top = sorted((m for m in listed if m["rank"] <= int(cfg.get("podcast_top", 20))), key=lambda m: m["rank"])
    for model in top:
        released = model.get("release_date")
        if not released or not 0 <= (today - date.fromisoformat(released)).days <= RECENT_MODEL_DAYS:
            continue
        if (model["creator"], model["name"]) not in presented:
            return {"cas": "nouveau", "model": model, "fiche": _fiche(model, listed, cfg)}

    used = {i for m in told for i in m.get("articles", [])}
    since = now - timedelta(days=USE_DAYS)
    found = [
        a for a in articles
        if a["id"] not in used
        and a.get("summary")
        and not a.get("stale")
        and a.get("theme") not in ("loi", "cyber")
        and datetime.fromisoformat(a["published"]) >= since
        and any(_cites(a["title"], m["name"]) for m in top)
    ]
    found.sort(key=lambda a: a["published"], reverse=True)
    return {"cas": "usage", "articles": found[:USE_ARTICLES]} if found else None


def _check_model_lines(raw: dict[str, Any], subject: dict[str, Any] | None) -> dict[str, Any]:
    """Retire la séquence « modèle » si elle n'a pas lieu d'être ou cite un article inventé."""
    lines = raw.get("repliques")
    if not isinstance(lines, list):
        return raw
    offered = {a["id"] for a in (subject or {}).get("articles", [])}

    def keep(line: Any) -> bool:
        if not isinstance(line, dict) or line.get("partie") != "modele":
            return True
        if not subject:
            return False
        if subject["cas"] == "nouveau":
            return True
        cited = line.get("articles")
        return isinstance(cited, list) and bool(cited) and all(str(i) in offered for i in cited)

    kept = [line for line in lines if keep(line)]
    # Une seule des deux voix refusée : on retire les deux, pour ne pas garder une réponse sans sa question.
    if len(kept) < len(lines):
        kept = [line for line in kept if not (isinstance(line, dict) and line.get("partie") == "modele")]
    return raw | {"repliques": kept}


def _told(
    raw: dict[str, Any], edition: dict[str, Any], selection: dict[str, Any] | None, subject: dict[str, Any] | None
) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    """Ce que l'épisode raconte vraiment : sujets (pour les jours suivants) et modèle présenté."""
    lines = [line for line in raw.get("repliques") or [] if isinstance(line, dict) and line.get("texte")]
    cited = {str(i) for line in lines if isinstance(line.get("articles"), list) for i in line["articles"]}
    known = [s for r in edition["content"]["rubriques"] for s in r["sujets"]]
    if selection:
        known += [t for topics in selection["content"].values() for t in topics]
    told = [{"titre": s["titre"], "articles": s["articles"]} for s in known if cited & set(s.get("articles", []))]

    model_lines = [line for line in lines if line.get("partie") == "modele"]
    if not subject or not model_lines:
        return told, None
    if subject["cas"] == "nouveau":
        model = subject["model"]
        presented = {"cas": "nouveau", "nom": model["name"], "editeur": model["creator"], "articles": []}
        told.append({"titre": f"Nouveau modèle : {model['name']}", "articles": []})
    else:
        chosen = {str(i) for line in model_lines for i in line.get("articles", [])}
        picked = [a for a in subject["articles"] if a["id"] in chosen]
        presented = {"cas": "usage", "articles": [a["id"] for a in picked]}
        told += [{"titre": a["title"], "articles": [a["id"]]} for a in picked]
    return told, presented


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


def _missing_parts(raw: dict[str, Any], expected: set[str]) -> list[str]:
    """Parties attendues dont aucune réplique ne parle."""
    lines = raw.get("repliques") or []
    return sorted(expected - {line.get("partie") for line in lines if isinstance(line, dict) and line.get("texte")})


def _missing_subjects(raw: dict[str, Any], required: list[dict[str, Any]]) -> list[str]:
    """Sujets imposés dont aucune réplique ne cite un article : l'IA les a oubliés ou remplacés."""
    lines = [line for line in raw.get("repliques") or [] if isinstance(line, dict) and line.get("texte")]
    cited = {str(i) for line in lines if isinstance(line.get("articles"), list) for i in line["articles"]}
    return [s["titre"] for s in required if not cited & set(s["articles"])]


def _balance(body: list[tuple[str, str]], main: str) -> tuple[int, float]:
    """Nombre de mots, et part dite par la voix principale."""
    words = sum(len(text.split()) for _, text in body)
    return words, sum(len(text.split()) for voice, text in body if voice == main) / words


def _is_good(body: list[tuple[str, str]], main: str) -> bool:
    words, share = _balance(body, main)
    return words >= GOOD_WORDS and share >= GOOD_SHARE


def big_stories(edition: dict[str, Any], selection: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Sujets du digest suivis par beaucoup de médias, hors ceux déjà racontés dans la séquence des thèmes."""
    leads = {i for topics in (selection or {"content": {}})["content"].values() for t in topics[:1] for i in t["articles"]}
    snapshot = edition.get("articles", {})
    found = []
    for rubrique in edition["content"]["rubriques"]:
        for s in rubrique["sujets"]:
            medias = max((snapshot.get(i, {}).get("medias", 0) for i in s["articles"]), default=0)
            if medias >= BIG_MEDIAS and not leads & set(s["articles"]):
                found.append((medias, s))
    return [s for _, s in sorted(found, key=lambda f: f[0], reverse=True)[:BIG_STORIES]]


def make_script(
    edition: dict[str, Any],
    llm: LLM,
    voices: list[str],
    selection: dict[str, Any] | None = None,
    subject: dict[str, Any] | None = None,
    already: list[str] | None = None,
) -> tuple[list[dict[str, str]], list[dict[str, Any]], dict[str, Any] | None]:
    """Répliques de l'épisode, sujets racontés et modèle présenté.

    L'ouverture et la fin sont fixes : la date est donc toujours juste.
    """
    main, second = voices
    new_model = bool(subject) and subject["cas"] == "nouveau"
    big = big_stories(edition, selection)

    def words_range(low: int, high: int) -> str:
        return f"{low + BIG_WORDS[0] * len(big)} à {high + BIG_WORDS[1] * len(big)}"

    length = words_range(550, 700) if selection else words_range(450, 600)
    longer = words_range(620, 780) if selection else words_range(520, 680)
    if new_model:
        length = longer
    elif subject:
        length = f"{length} (ou {longer} avec la séquence « Nouveaux modèles »)"
    plan = (PLAN_THEMES if selection else PLAN_SIMPLE) + (BIG_RULES if big else "")
    if subject:
        plan += " " + MODEL_RULES + (MODEL_NEW if new_model else MODEL_USE)
    system = (
        SCRIPT_SYSTEM.replace("{plan}", plan)
        .replace("{length}", length)
        .replace("{main}", main)
        .replace("{second}", second)
    )
    request = "Digest du jour :\n" + json.dumps(edition["content"], ensure_ascii=False)
    if selection:
        leads = {
            theme: {k: topics[0][k] for k in ("etiquette", "titre", "resume", "retenir", "articles")} if topics else None
            for theme, topics in selection["content"].items()
        }
        request += "\n\nsequence_themes :\n" + json.dumps(leads, ensure_ascii=False)
    if big:
        request += "\n\ngrandes_affaires :\n" + json.dumps(big, ensure_ascii=False)
    if new_model:
        request += "\n\nnouveau_modele :\n" + json.dumps(subject["fiche"], ensure_ascii=False)
    elif subject:
        request += "\n\nusages_modeles :\n" + "\n".join(
            json.dumps(digest._payload(a), ensure_ascii=False) for a in subject["articles"]
        )
    request += memoire.block(already or [])
    expected = (THEME_PARTS if selection else set()) | ({"modele"} if new_model else set()) | ({"affaire"} if big else set())

    required = big + [topics[0] for topics in (selection["content"].values() if selection else []) if topics]

    raw = _check_model_lines(llm.chat_json(system, request), subject)
    body = _body(raw, main, second)
    missing = _missing_parts(raw, expected)
    forgotten = _missing_subjects(raw, required)
    if missing or forgotten or not _is_good(body, main):
        words, share = _balance(body, main)
        print(f"  Script à reprendre : {words} mots, {main} {share:.0%}, parties manquantes : {', '.join(missing) or 'aucune'}, sujets oubliés : {' ; '.join(forgotten) or 'aucun'}.")
        request += (
            f"\n\nTon premier essai faisait {words} mots, dont {share:.0%} pour {main}. "
            f"Il faut {length} mots, dont au moins 66 % pour {main} : développe ses répliques avec les faits fournis."
        )
        if missing:
            request += f" Il manquait la séquence sur : {', '.join(missing)}. Ces séquences sont obligatoires."
        if forgotten:
            request += (
                f" Ces sujets imposés manquaient : {' ; '.join(forgotten)}. Raconte-les à la place de ceux que tu avais "
                "choisis pour leur partie, et indique leurs identifiants dans \"articles\"."
            )
        try:
            second_raw = _check_model_lines(llm.chat_json(system, request), subject)
            retry = _body(second_raw, main, second)
            still = _missing_parts(second_raw, expected) + _missing_subjects(second_raw, required)
            before = len(missing) + len(forgotten)
            if still:
                print(f"  ! Manque encore dans le podcast : {' ; '.join(still)}.")
            better = _is_good(retry, main) or _balance(retry, main) > _balance(body, main)
            if len(still) < before or (len(still) == before and better):
                raw, body = second_raw, retry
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
    return script, *_told(raw, edition, selection, subject)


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
    ranking: dict[str, Any] | None = None,
    models_cfg: dict[str, Any] | None = None,
    articles: list[dict[str, Any]] | None = None,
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
        previous = [e for e in digest.load_editions(directory) if e["key"] < key]
        subject = pick_model(ranking, models_cfg or {}, articles or [], previous, now)
        already = memoire.titles(memoire.subjects(key, podcast=directory))
        script, told, presented = make_script(edition, llm, cfg["voices"], selection, subject, already)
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
        "sujets": told,
        "modele_presente": presented,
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
