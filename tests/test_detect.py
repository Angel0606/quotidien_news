import pytest

from quotidien import detect
from quotidien.config import load_yaml


@pytest.fixture(scope="module")
def rules():
    return detect.load_rules(load_yaml("keywords.yaml"), load_yaml("agents.yaml"))


def article(title, weight=2, summary="", also=0):
    return {"title": title, "summary": summary, "weight": weight, "also": [{"publisher": f"p{i}"} for i in range(also)]}


@pytest.mark.parametrize(
    "title",
    [
        "Acme unveils Nova, an autonomous coding agent",
        "Startup launches Pilot, a new AI agent for spreadsheets",
        "Mistral lance un nouvel agent IA pour les entreprises",
        "Samsung Electronics Introduces In-House AI Agent \"SPICA\"",
    ],
)
def test_new_agent_detected(rules, title):
    result = detect.analyse(article(title), rules)
    assert result["launch"] is True
    assert result["new_agent"] is True


@pytest.mark.parametrize(
    ("title", "known"),
    [
        ("OpenAI rolls out Dots agents in Europe", "OpenAI Dots"),
        ("Google unveils Antigravity 3.0, its coding agent", "Google Antigravity"),
        ("Anthropic releases a new version of the Claude Code agent", "Claude Code"),
    ],
)
def test_known_agent_is_update(rules, title, known):
    result = detect.analyse(article(title), rules)
    assert result["launch"] is True
    assert result["new_agent"] is False
    assert result["known"] == known
    assert result["update"] is True and result["stale"] is False


@pytest.mark.parametrize(
    "title",
    [
        "Meta lance Muse : Cet agent IA réserve vos rendez-vous, fait vos courses",
        "Meta launches Muse AI agent despite internal privacy concerns",
        "Meta lance l'agent Muse",
        "OpenAI launches Dots, always-on agents inside ChatGPT",
    ],
)
def test_late_article_is_not_a_launch(rules, title):
    late = article(title) | {"published": "2026-12-29T10:00:00+00:00"}
    result = detect.analyse(late, rules)
    assert result["stale"] is True and result["launch"] is False


def test_real_release_day_is_a_launch(rules):
    result = detect.analyse(article("Meta launches Muse AI agent") | {"published": "2026-09-09T10:00:00+00:00"}, rules)
    assert result["launch"] is True and result["stale"] is False and result["update"] is False


@pytest.mark.parametrize(
    "title",
    [
        "Smartsheet Launches Plugin for Google Cloud's Gemini Agent",
        "OpenAI launches Codex Security for agents",
        "Meta's AI agent Muse imposes 'unfair' terms, German consumer group warns",
    ],
)
def test_news_about_known_agent_is_kept(rules, title):
    result = detect.analyse(article(title) | {"published": "2026-12-29T10:00:00+00:00"}, rules)
    assert result["stale"] is False and result["launch"] is False

@pytest.mark.parametrize(
    "title",
    [
        "Startup raises $50M to build AI agents",  # levée de fonds
        "How I use Claude Code every day",  # pas un lancement
        "OpenAI launches a new image model",  # pas un agent
        "Agency launches new marketing campaign",  # « agency » n'est pas « agent »
        "Investigation released into rogue AI agents",  # exclu
    ],
)
def test_not_a_launch(rules, title):
    assert detect.analyse(article(title), rules)["launch"] is False


def test_minor_outlet_needs_more_signal(rules):
    """Une petite annonce trouvée via Google News (poids 0) ne suffit pas…"""
    title = "Local bank launches AI agent pilot for account transfers"
    assert detect.analyse(article(title, weight=0), rules)["launch"] is False
    # … sauf si plusieurs médias la reprennent.
    assert detect.analyse(article(title, weight=0, also=2), rules)["launch"] is True


def test_launch_in_summary_counts(rules):
    result = detect.analyse(
        article("Introducing Atlas", weight=3, summary="Atlas is an agent that browses the web for you."), rules
    )
    assert result["launch"] is True


def test_survey_and_tags(rules):
    result = detect.analyse(article("Survey: 59% of developers use coding agents in the terminal"), rules)
    assert result["survey"] is True
    assert "code" in result["tags"]


def test_survey_must_be_about_ai(rules):
    assert detect.analyse(article("Survey: most people prefer tea to coffee"), rules)["survey"] is False


def test_multiword_terms_match_across_spaces(rules):
    assert rules.launch.search("now  available")
    assert rules.agent.search("a computer-use model")


def test_analyse_all_uses_current_source_weight(rules):
    store = {"articles": {"a": {"title": "Something", "summary": "", "source": "S", "weight": 3, "category": "actu", "also": []}}}
    detect.analyse_all(store, rules, [{"name": "S", "weight": 0, "category": "officiel"}])
    assert store["articles"]["a"]["weight"] == 0
    assert store["articles"]["a"]["category"] == "officiel"


@pytest.mark.parametrize(
    ("title", "category", "weight", "theme"),
    [
        ("EU lawmakers delay AI Act rules", "actu", 2, "loi"),
        ("Google says hackers stole Gemini AI code", "actu", 2, "cyber"),
        ("MetaMask Agent Wallet Lets AI Act on Crypto", "loi", 0, None),
        ("Muse manages to make Meta's AI bill fade from view", "loi", 0, None),
        ("AI finds new protein structures", "actu", 2, "bio"),
        ("Physics-inspired AI for graph colouring", "bio", 2, "bio"),  # source spécialisée
        ("Wall Street mise sur l'IA", "cyber", 0, None),  # recherche Google News hors sujet
        ("Hospital hit by ransomware", "cyber", 2, None),  # pas d'IA
    ],
)
def test_theme(rules, title, category, weight, theme):
    assert detect.analyse(article(title, weight=weight) | {"category": category}, rules)["theme"] == theme
