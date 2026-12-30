"""Client minimal pour une API de chat compatible OpenAI (Gemini, Groq, OpenRouter…)."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import requests

RETRY_STATUS = {429, 500, 502, 503, 504}


class LLMError(Exception):
    pass


def parse_json(text: str) -> dict[str, Any]:
    """Extrait l'objet JSON d'une réponse, même entourée de ```json … ``` ou de texte."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        raise LLMError("pas d'objet JSON dans la réponse")
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"JSON invalide : {exc}") from exc
    if not isinstance(data, dict):
        raise LLMError("la réponse n'est pas un objet JSON")
    return data


class LLM:
    def __init__(self, cfg: dict[str, Any], api_key: str, session: requests.Session | None = None):
        self.cfg = cfg
        models = cfg.get("models") or [cfg["model"]]
        self.models = [m for m in models if m]
        self.model = self.models[0]  # modèle qui a répondu en dernier
        self.url = cfg["base_url"].rstrip("/") + "/chat/completions"
        # Temps total accordé à la rédaction par passage : au-delà, le passage suivant réessaiera.
        self.deadline = time.monotonic() + float(cfg.get("budget", 720))
        self.exhausted: set[str] = set()  # quota du jour épuisé : inutile d'insister
        self.session = session or requests.Session()
        self.session.headers.update({"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"})

    def chat_json(self, system: str, user: str, retries: int = 2, wait: float = 20.0) -> dict[str, Any]:
        """Essaie chaque modèle de la liste à tour de rôle (les offres gratuites sont souvent saturées)."""
        errors = []
        for model in [m for m in self.models if m not in self.exhausted]:
            try:
                result = self._chat_model(model, system, user, retries, wait)
            except LLMError as exc:
                errors.append(f"{model} : {exc}")
                print(f"  ! {model} indisponible ({str(exc)[:120]})")
                continue
            self.model = model
            return result
        raise LLMError(" | ".join(errors)[:600] or "quota du jour épuisé pour tous les modèles")

    def _chat_model(self, model: str, system: str, user: str, retries: int, wait: float) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "temperature": float(self.cfg.get("temperature", 0.4)),
            "max_tokens": int(self.cfg.get("max_tokens", 12000)),
            "response_format": {"type": "json_object"},
            **(self.cfg.get("extra") or {}),
        }
        last_error = ""
        for attempt in range(retries + 1):
            pause = wait * attempt
            left = self.deadline - time.monotonic() - pause
            if left < 10:
                raise LLMError(last_error or "temps imparti épuisé")
            if pause:
                time.sleep(pause)
            try:
                response = self.session.post(self.url, json=payload, timeout=min(left, float(self.cfg.get("timeout", 180))))
            except requests.Timeout as exc:
                raise LLMError("trop lent") from exc  # réessayer coûterait encore autant : modèle suivant
            except requests.RequestException as exc:
                last_error = f"réseau : {type(exc).__name__}"
                continue

            if response.status_code == 400 and "response_format" in payload:
                payload.pop("response_format")  # certaines API ne connaissent pas ce paramètre
                last_error = "HTTP 400"
                continue
            if response.status_code == 429 and re.search(r"per\s?day", response.text, re.IGNORECASE):
                self.exhausted.add(model)
                raise LLMError("quota du jour épuisé")
            if response.status_code in RETRY_STATUS:
                last_error = f"HTTP {response.status_code}"
                continue
            if response.status_code >= 400:
                raise LLMError(f"HTTP {response.status_code} : {response.text[:200]}")

            try:
                content = response.json()["choices"][0]["message"]["content"] or ""
            except (KeyError, IndexError, ValueError):
                last_error = f"réponse inattendue : {response.text[:150]}"
                continue
            try:
                return parse_json(content)
            except LLMError as exc:
                last_error = str(exc)
                continue
        raise LLMError(last_error or "échec")


def from_env(cfg: dict[str, Any]) -> LLM | None:
    """Client configuré si la clé LLM_API_KEY est présente, sinon None."""
    key = os.environ.get("LLM_API_KEY", "").strip()
    return LLM(cfg, key) if key else None
