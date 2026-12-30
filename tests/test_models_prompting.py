from datetime import datetime, timedelta, timezone

import pytest

from quotidien import build, detect, digest, models, notify, store
from quotidien.config import load_yaml

NOW = datetime(2026, 12, 30, 6, 0, tzinfo=timezone.utc)


def raw_model(name, creator, index, price=(1.0, 5.0), cost=2.0, speed=100.0, legal=None):
    return {
        "id": name,
        "name": name,
        "slug": name.lower().replace(" ", "-"),
        "release_date": "2026-12-01",
        "model_creator": {"id": creator, "name": creator, "color": "#123456"},
        "evaluations": {
            "artificial_analysis_intelligence_index": index,
            "artificial_analysis_legal_index": legal,
        },
        "artificial_analysis_intelligence_index_cost": {"total_cost": 10, "cost_per_task": {"total_cost": cost}},
        "pricing": {"price_1m_input_tokens": price[0], "price_1m_output_tokens": price[1]},
        "performance": {},
        "performance_v3": {"mean_output_tokens_per_second": speed},
    }


RAW = [
    raw_model("Claude Opus 5.6 (Max)", "Anthropic", 65.0, (4, 20), 11.5, 120, legal=69),
    raw_model("Claude Opus 5.6 (Low)", "Anthropic", 58.0),
    raw_model("GPT-6.3 Astra (Max)", "OpenAI", 61.0, (8, 40), 8.7, 54, legal=60),
    raw_model("Kimi K3.2 Flash (Max)", "Kimi", 44.0, (0.3, 1.2), 1.6, 142),
    raw_model("Qwen4 Max", "Alibaba", 39.0),
    raw_model("Sans score", "X", None),
]


@pytest.fixture(scope="module")
def cfg():
    return load_yaml("models.yaml")


def test_normalize_keeps_best_variant_and_ranks(cfg):
    ranked = models.normalize(RAW, cfg)
    assert [m["name"] for m in ranked] == ["Claude Opus 5.6", "GPT-6.3 Astra", "Kimi K3.2 Flash", "Qwen4 Max"]
    opus = ranked[0]
    assert opus["rank"] == 1 and opus["variant"] == "Max" and opus["index"] == 65.0
    assert opus["domains"] == {"Droit": 69.0}
    assert {m["name"]: m["open_weights"] for m in ranked} == {
        "Claude Opus 5.6": False,
        "GPT-6.3 Astra": False,
        "Kimi K3.2 Flash": True,
        "Qwen4 Max": False,  # exception : Qwen « Max » n'est pas ouvert
    }


def test_access_links(cfg):
    assert models.access_for("Anthropic", cfg)["app"] == "Claude"
    assert models.access_for("Z.ai", cfg)["app"] == "Z.ai Chat"
    assert models.access_for("SpaceXAI", cfg)["app"] == "Grok"
    assert models.access_for("Inconnu", cfg) is None


class FakeSession:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url, headers=None, params=None, timeout=None):
        page = params["page"]

        class R:
            status_code = 200
            text = ""

            def json(self_inner):
                return {
                    "tier": "free",
                    "intelligence_index_version": 5.1,
                    "pagination": {"page": page, "has_more": page < len(self.pages)},
                    "data": self.pages[page - 1],
                }

        return R()


def test_update_detects_new_entrant(tmp_path, cfg):
    snap, events = models.update(tmp_path, NOW, cfg, "k", FakeSession([RAW[:3], RAW[3:]]))
    assert len(snap["models"]) == 4 and events == []  # premier relevé : pas d'alerte

    newcomer = raw_model("Gemini 5 (High)", "Google", 70.0)
    later = NOW + timedelta(days=1)
    snap, events = models.update(tmp_path, later, cfg, "k", FakeSession([[newcomer] + RAW]))
    assert [(e["name"], e["rank"]) for e in events] == [("Gemini 5", 1)]
    assert models.load_events(tmp_path)[0]["name"] == "Gemini 5"

    sent = []

    class Post:
        def post(self, url, json=None, timeout=None):
            sent.append(json)

            class R:
                def raise_for_status(self):
                    pass

            return R()

    stored = models.load_events(tmp_path)
    assert notify.send_model_alerts(stored, later, "canal", session=Post()) == 1
    assert notify.send_model_alerts(stored, later, "canal", session=Post()) == 0  # déjà envoyée
    assert "Gemini 5" in sent[0]["message"]


def test_update_without_key_keeps_previous(tmp_path, cfg):
    models.update(tmp_path, NOW, cfg, "k", FakeSession([RAW]))
    snap, events = models.update(tmp_path, NOW, cfg, None)
    assert snap["models"][0]["name"] == "Claude Opus 5.6" and events == []


def test_views(tmp_path, cfg):
    snap, _ = models.update(tmp_path, NOW, cfg, "k", FakeSession([RAW]))
    v = models.views(snap, [], cfg)
    assert v["top"][0]["access"]["app"] == "Claude"
    assert [m["name"] for m in v["open_models"]] == ["Kimi K3.2 Flash"]
    assert v["domain_leaders"][0]["models"][0]["name"] == "Claude Opus 5.6"
    assert models.views(None, [], cfg) == {"available": False}


def test_french_number_filters():
    assert build.num_fr(65.0) == "65" and build.num_fr(12.5) == "12,5"
    assert build.usd(0.3) == "0,30 $" and build.usd(20) == "20 $" and build.usd(None) == "—"


# --- Prompting ------------------------------------------------------------------

@pytest.fixture(scope="module")
def rules():
    return detect.load_rules(load_yaml("keywords.yaml"), load_yaml("agents.yaml"))


@pytest.mark.parametrize(
    ("title", "category", "weight", "expected"),
    [
        ("10 AI Prompting Tips That Improve ChatGPT Results", "actu", 2, True),
        ("UK judge suggests better prompts", "actu", 2, True),
        ("AI agents that act without prompts", "actu", 2, False),  # « prompt » seul hors source dédiée
        ("New prompt injection attack hits agents", "prompting", 2, False),  # attaque, pas conseil
        ("Youth ministry launches training program", "prompting", 0, False),  # bruit de recherche
        ("5 prompts ChatGPT pour mieux s'organiser", "prompting", 0, True),
        ("Anything from a trusted prompting blog", "prompting", 2, True),
    ],
)
def test_prompting_detection(rules, title, category, weight, expected):
    article = {"title": title, "summary": "", "category": category, "weight": weight, "also": []}
    assert detect.analyse(article, rules)["prompting"] is expected


class FakeLLM:
    model = "faux"

    def __init__(self, answer):
        self.answer = answer

    def chat_json(self, system, user):
        import json

        ids = [json.loads(line)["id"] for line in user.splitlines() if line.startswith('{"id"')]
        return self.answer(ids)


def test_prompting_sheet(tmp_path, rules):
    data = store.empty_store()
    week = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)
    titles = [
        "Prompt engineering: give the model context first",
        "Why few-shot examples beat long instructions",
        "A guide to system prompts for coding agents",
        "Better prompts for meeting summaries at work",
    ]
    items = [
        {"title": t, "link": f"https://ex.com/{i}", "summary": "",
         "published": (week + timedelta(hours=i)).isoformat(), "source": "S", "publisher": f"P{i}",
         "category": "actu", "weight": 1}
        for i, t in enumerate(titles)
    ]
    store.merge(data, items, week)
    detect.analyse_all(data, rules)

    def answer(ids):
        return {
            "titre": "Soyez précis",
            "chapo": "c",
            "nouveautes": [{"titre": "n", "texte": "t", "articles": [ids[0]]}],
            "techniques": [
                {"nom": "Exemples", "quand": "q", "exemple": "Écris…", "pourquoi": "p", "articles": [ids[1]]},
                {"nom": "Sans source", "quand": "q", "exemple": "e", "pourquoi": "p", "articles": ["faux"]},
            ],
            "a_eviter": [],
        }

    sheet = digest.make_prompting(data, NOW, tmp_path, FakeLLM(answer))
    assert sheet["key"] == "2026-S52" and sheet["llm"] is True
    assert [t["nom"] for t in sheet["content"]["techniques"]] == ["Exemples"]  # sans vraie source : écartée

    out = tmp_path / "site"
    build.build_site(
        data, load_yaml("agents.yaml"), load_yaml("site.yaml"), out, NOW,
        sheets=[sheet], prompting_cfg=load_yaml("prompting.yaml"),
    )
    page = (out / "prompting.html").read_text(encoding="utf-8")
    assert "Soyez précis" in page and "Les bases qui marchent" in page and "Guides officiels" in page
    assert "Exemple à copier" in (out / "prompting-2026-S52.html").read_text(encoding="utf-8")
