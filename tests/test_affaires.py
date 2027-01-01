from datetime import timedelta

from quotidien import affaires, detect, digest, store
from quotidien.config import load_yaml
from test_digest import NOW

SIFT = [
    "Anthropic Says It Sent Chat Titles, Other Data To Fraud Vendor Sift",
    "Anthropic acknowledges sending Claude chat titles to fraud-prevention vendor",
    "Anthropic sent Claude chat titles to fraud vendor Sift for two years",
    "Claude chat titles were sent to fraud vendor Sift, Anthropic says",
]


def make_data(story, publishers=None):
    titles = story + [f"OpenAI launches agent number{i} for market{i}" for i in range(60)]
    items = [
        {"title": t, "link": f"https://ex.com/{i}", "summary": "", "published": (NOW - timedelta(hours=3, minutes=i)).isoformat(),
         "source": "Google News", "publisher": (publishers or {}).get(i, f"Média {i}"), "category": "actu", "weight": 0}
        for i, t in enumerate(titles)
    ]
    data = store.empty_store()
    store.merge(data, items, NOW)
    detect.analyse_all(data, detect.load_rules(load_yaml("keywords.yaml"), load_yaml("agents.yaml")))
    return list(data["articles"].values())


def test_story_with_different_titles_reaches_the_digest():
    articles = make_data(SIFT)
    found = [a for a in affaires.major(articles) if a["title"] in SIFT]
    assert len(found) == 2 and found[0]["medias"] == 4
    chosen = [a for a in digest.select(articles, 20) if a["title"] in SIFT]
    assert chosen and digest._payload(chosen[0])["affaire_suivie_par"] == "4 médias"


def test_one_publisher_repeating_itself_is_not_a_story():
    articles = make_data(SIFT, {i: "Le même site" for i in range(4)})
    assert not [a for a in affaires.major(articles) if a["title"] in SIFT]


def test_no_articles():
    assert affaires.major([]) == []


def test_privacy_is_a_theme():
    rules = detect.load_rules(load_yaml("keywords.yaml"), load_yaml("agents.yaml"))

    def theme(title):
        return detect.analyse({"title": title, "published": NOW.isoformat(), "weight": 0}, rules)["theme"]

    assert theme("PlayStation has been training AI on your personal data for months") == "cyber"
    assert theme(SIFT[0].replace("Anthropic", "Claude maker")) == "cyber"
    assert theme("Proton Launches Lumo Desktop, a Privacy-First AI for PC and Mac") is None
