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
        ("OpenAI launches Dots, always-on agents inside ChatGPT", "OpenAI Dots"),
        ("Meta lance Muse : cet agent IA réserve vos rendez-vous", "Meta Muse"),
        ("Anthropic releases a new version of the Claude Code agent", "Claude Code"),
    ],
)
def test_known_agent_is_update(rules, title, known):
    result = detect.analyse(article(title), rules)
    assert result["launch"] is True
    assert result["new_agent"] is False
    assert result["known"] == known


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
