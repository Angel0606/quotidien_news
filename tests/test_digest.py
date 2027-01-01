import json
from datetime import datetime, timedelta, timezone

import feedparser
import pytest

from quotidien import build, detect, digest, store
from quotidien.config import load_yaml
from quotidien.llm import LLM, LLMError, parse_json

NOW = datetime(2026, 12, 30, 6, 0, tzinfo=timezone.utc)


def make_data(now=NOW, first_seen=None):
    rules = detect.load_rules(load_yaml("keywords.yaml"), load_yaml("agents.yaml"))
    data = store.empty_store()
    titles = [
        ("OpenAI launches Nova, a new AI agent for spreadsheets", 3, "officiel"),
        ("Survey: 70% of developers use AI agents daily", 2, "actu"),
        ("Google DeepMind publishes a robotics paper", 3, "officiel"),
        ("Meta reorganises its AI team", 2, "actu"),
        ("Nvidia unveils new chips for AI training", 2, "actu"),
        ("A long read about AI regulation in Europe", 1, "actu"),
    ]
    items = [
        {
            "title": t,
            "link": f"https://ex.com/{i}",
            "summary": "",
            "published": (now - timedelta(hours=2 + i)).isoformat(timespec="seconds"),
            "source": f"S{i}",
            "publisher": f"Média {i}",
            "category": cat,
            "weight": w,
        }
        for i, (t, w, cat) in enumerate(titles)
    ]
    store.merge(data, items, first_seen or now)
    detect.analyse_all(data, rules)
    return data


class FakeLLM:
    model = "faux-modele"

    def __init__(self, answer=None, fail=False):
        self.answer, self.fail, self.prompts = answer, fail, []

    def chat_json(self, system, user):
        self.prompts.append(user)
        if self.fail:
            raise LLMError("HTTP 503")
        return self.answer(user) if callable(self.answer) else self.answer


def ids_in(prompt):
    return [json.loads(line)["id"] for line in prompt.splitlines() if line.startswith('{"id"')]


def good_digest(prompt):
    ids = ids_in(prompt)
    return {
        "titre": "OpenAI lance Nova",
        "chapo": "Une journée chargée.",
        "aujourdhui": [{"emoji": "🆕", "texte": "Nova arrive"}],
        "rubriques": [
            {
                "id": "agents",
                "sujets": [
                    {
                        "titre": "Nova, l'agent tableur",
                        "articles": [ids[0], "id-invente"],
                        "resume": "Résumé.",
                        "points": [{"label": "Prix", "texte": "Inconnu."}],
                        "pourquoi": "Utile.",
                    },
                    {"titre": "Sujet sans source", "articles": ["id-invente"], "resume": "x"},
                ],
            },
            {"id": "rubrique-inconnue", "sujets": [{"titre": "Divers", "articles": [ids[1]], "resume": "y", "points": [{"label": "a", "texte": "b"}]}]},
        ],
        "a_surveiller": ["Une date"],
    }


def test_parse_json_tolerates_fences():
    assert parse_json('```json\n{"a": 1}\n```') == {"a": 1}
    assert parse_json('Voici : {"a": {"b": 2}} fin') == {"a": {"b": 2}}
    with pytest.raises(LLMError):
        parse_json("pas de json")


def test_digest_with_llm_keeps_only_real_articles(tmp_path):
    data = make_data()
    edition = digest.make_digest(data, NOW, tmp_path, FakeLLM(good_digest))
    assert edition["llm"] is True and edition["model"] == "faux-modele"
    rubriques = {r["id"]: r for r in edition["content"]["rubriques"]}
    assert list(rubriques) == ["agents", "bref"]  # rubrique inconnue → « bref »
    (sujet,) = rubriques["agents"]["sujets"]  # le sujet sans vraie source est écarté
    assert "id-invente" not in sujet["articles"]
    assert rubriques["bref"]["sujets"][0]["points"] == []  # pas de points en bref
    assert all(i in edition["articles"] for i in sujet["articles"])
    assert (tmp_path / "2026-12-30.json").exists()


def test_launches_are_sent_first(tmp_path):
    llm = FakeLLM(good_digest)
    digest.make_digest(make_data(), NOW, tmp_path, llm)
    first = json.loads(next(line for line in llm.prompts[0].splitlines() if line.startswith('{"id"')))
    assert "Nova" in first["titre"] and first["lancement_agent"].startswith("nouvel agent")


def test_fallback_then_replaced_by_llm(tmp_path):
    data = make_data()
    auto = digest.make_digest(data, NOW, tmp_path, FakeLLM(fail=True))
    assert auto["llm"] is False
    assert auto["content"]["rubriques"][0]["id"] == "agents"
    # Sans clé, on ne touche pas à l'édition automatique…
    assert digest.make_digest(data, NOW + timedelta(hours=4), tmp_path, None) is None
    # … mais avec l'IA disponible, elle est remplacée.
    redone = digest.make_digest(data, NOW + timedelta(hours=4), tmp_path, FakeLLM(good_digest))
    assert redone["llm"] is True
    # Et une édition rédigée n'est plus réécrite.
    assert digest.make_digest(data, NOW + timedelta(hours=8), tmp_path, FakeLLM(good_digest)) is None


def test_invalid_llm_answer_falls_back(tmp_path):
    edition = digest.make_digest(make_data(), NOW, tmp_path, FakeLLM({"titre": "", "rubriques": []}))
    assert edition["llm"] is False


def test_next_day_only_takes_new_articles(tmp_path):
    data = make_data()
    digest.make_digest(data, NOW, tmp_path, None)
    tomorrow = NOW + timedelta(days=1)
    # Rien de nouveau collecté depuis : pas d'édition.
    assert digest.make_digest(data, tomorrow, tmp_path, None) is None
    store.merge(
        data,
        [{"title": "Brand new agent launches today for everyone", "link": "https://ex.com/new", "summary": "",
          "published": (tomorrow - timedelta(hours=1)).isoformat(), "source": "S", "publisher": "P",
          "category": "actu", "weight": 2}],
        tomorrow,
    )
    edition = digest.make_digest(data, tomorrow, tmp_path, None)
    assert list(edition["articles"]) == [store.article_id("https://ex.com/new")]


def test_review_covers_previous_week(tmp_path):
    week_start = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)
    data = make_data(now=week_start + timedelta(days=3))
    review = digest.make_review(data, NOW, tmp_path, None)
    assert review["key"] == "2026-S52"
    assert review["week_start"] == "2026-12-21" and review["week_end"] == "2026-12-27"
    assert review["content"]["faits"]
    assert digest.make_review(data, NOW, tmp_path, None) is None  # déjà faite


def test_site_with_editions(tmp_path):
    data = make_data()
    d = digest.make_digest(data, NOW, tmp_path / "d", FakeLLM(good_digest))
    out = tmp_path / "site"
    build.build_site(data, load_yaml("agents.yaml"), load_yaml("site.yaml"), out, NOW, digests=[d], reviews=[])
    page = (out / "digest-2026-12-30.html").read_text(encoding="utf-8")
    assert "Nova, l&#39;agent tableur" in page
    assert "Les points essentiels" in page and "Pourquoi ça compte" in page
    assert "https://ex.com/0" in page  # le lien vient de nos données
    assert (out / "digest.html").read_text(encoding="utf-8") == page
    assert "OpenAI lance Nova" in (out / "index.html").read_text(encoding="utf-8")
    feed = feedparser.parse((out / "feed.xml").read_bytes())
    assert not feed.bozo and "OpenAI lance Nova" in feed.entries[0].title


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


class _Session:
    def __init__(self, responses):
        self.responses, self.headers, self.models = list(responses), {}, []

    def post(self, url, json=None, timeout=None):
        self.models.append(json["model"])
        return self.responses.pop(0)


def test_llm_switches_model_when_overloaded():
    ok = _Resp(200, {"choices": [{"message": {"content": '{"ok": true}'}}]})
    session = _Session([_Resp(503, {}), _Resp(503, {}), ok])
    client = LLM({"models": ["a", "b"], "base_url": "https://x"}, "k", session)
    assert client.chat_json("s", "u", retries=1, wait=0) == {"ok": True}
    assert session.models == ["a", "a", "b"] and client.model == "b"


def test_llm_stops_when_time_is_up():
    class Never:
        headers = {}

        def post(self, *args, **kwargs):
            raise AssertionError("aucun appel attendu")

    llm = LLM({"base_url": "https://x", "models": ["a", "b"], "budget": 5}, "cle", Never())
    with pytest.raises(LLMError, match="temps imparti"):
        llm.chat_json("s", "u")


def test_late_launch_articles_stay_out_of_digest():
    data = make_data()
    items = list(data["articles"].values())
    items[0]["stale"] = True
    assert items[0]["id"] not in {a["id"] for a in digest.select(items, 30)}


def test_forced_digest_keeps_existing_when_ai_fails(tmp_path):
    first = digest.make_digest(make_data(), NOW, tmp_path, FakeLLM(good_digest))
    assert digest.make_digest(make_data(), NOW, tmp_path, FakeLLM(fail=True), force=True) is None
    assert digest.load_editions(tmp_path) == [first]


def test_each_theme_has_reserved_places():
    def art(i, theme, score):
        return {"id": str(i), "title": f"Titre {i}", "publisher": f"m{i}", "source": f"s{i}", "weight": 1, "score": score, "published": NOW.isoformat(), "theme": theme}

    items = [art(i, None, 9) for i in range(50)] + [art(50, "loi", 1), art(51, "cyber", 1), art(52, "bio", 1)]
    assert {"50", "51", "52"} <= {a["id"] for a in digest.select(items, 20)}


def test_llm_skips_model_whose_daily_quota_is_spent():
    class Session:
        headers = {}
        calls = []

        def post(self, url, json=None, timeout=None):
            self.calls.append(json["model"])
            spent = json["model"] == "a"

            class R:
                status_code = 429 if spent else 200
                text = '"quotaId": "GenerateRequestsPerDayPerProjectPerModel-FreeTier"'

                def json(self):
                    return {"choices": [{"message": {"content": '{"ok": 1}'}}]}

            return R()

    llm = LLM({"base_url": "https://x", "models": ["a", "b"]}, "cle", Session())
    assert llm.chat_json("s", "u") == llm.chat_json("s", "u") == {"ok": 1}
    assert Session.calls == ["a", "b", "b"]
