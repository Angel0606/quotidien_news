from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser

import feedparser

from quotidien import build, detect, fetch, notify, store
from quotidien.config import load_yaml

NOW = datetime(2026, 12, 30, 6, 0, tzinfo=timezone.utc)

RSS = b"""<?xml version="1.0"?>
<rss version="2.0"><channel><title>t</title>
<item><title>Acme unveils Nova, an autonomous coding agent - The Paper</title>
  <link>https://news.example/nova</link><source url="https://paper.example">The Paper</source>
  <pubDate>Wed, 30 Dec 2026 04:00:00 GMT</pubDate>
  <description>&lt;p&gt;Nova writes &amp;amp; tests code.&lt;/p&gt;</description></item>
<item><title>Very old story</title><link>https://news.example/old</link>
  <pubDate>Mon, 01 Jun 2026 04:00:00 GMT</pubDate></item>
<item><title>Survey: 70% of developers use AI agents daily</title><link>https://news.example/survey</link>
  <pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate></item>
</channel></rss>"""

SOURCE = {"name": "Google News test", "category": "actu", "weight": 2, "summary": True, "filter": None}


def make_store():
    rules = detect.load_rules(load_yaml("keywords.yaml"), load_yaml("agents.yaml"))
    items = fetch.parse_feed(RSS, SOURCE, NOW, max_age_days=14)
    data = store.empty_store()
    store.merge(data, items, NOW)
    detect.analyse_all(data, rules)
    return data


def test_parse_feed_cleans_and_filters():
    items = fetch.parse_feed(RSS, SOURCE, NOW, max_age_days=14)
    assert [i["title"] for i in items] == [
        "Acme unveils Nova, an autonomous coding agent",
        "Survey: 70% of developers use AI agents daily",
    ]
    assert items[0]["publisher"] == "The Paper"
    assert items[0]["summary"] == "Nova writes & tests code."


def test_parse_feed_rejects_non_web_links():
    rss = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>T</title>
    <item><title>Piege</title><link>javascript:alert(1)</link><pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate></item>
    <item><title>Correct</title><link>https://example.com/a</link><pubDate>Tue, 29 Dec 2026 10:00:00 GMT</pubDate></item>
    </channel></rss>"""
    items = fetch.parse_feed(rss, SOURCE, NOW, max_age_days=14)
    assert [i["link"] for i in items] == ["https://example.com/a"]


def test_pages_have_security_policy(tmp_path):
    out = tmp_path / "site"
    index = build.build_site(make_store(), load_yaml("agents.yaml"), load_yaml("site.yaml"), out, NOW)
    html = index.read_text(encoding="utf-8")
    assert "Content-Security-Policy" in html and "script-src 'self'" in html
    assert "<script>" not in html  # aucun script écrit dans la page


class _Checker(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text = []

    def handle_data(self, data):
        self.text.append(data)


def test_build_site(tmp_path):
    data = make_store()
    out = tmp_path / "site"
    index = build.build_site(data, load_yaml("agents.yaml"), load_yaml("site.yaml"), out, NOW, source_count=3)

    html = index.read_text(encoding="utf-8")
    checker = _Checker()
    checker.feed(html)
    text = " ".join(checker.text)
    assert "premier digest" in text  # pas encore d'édition

    veille = (out / "veille.html").read_text(encoding="utf-8")
    assert "Acme unveils Nova" in veille
    assert "Nouvel agent" in veille
    assert "Lois et régulation" in (out / "thematiques.html").read_text(encoding="utf-8")
    page = (out / "modeles.html").read_text(encoding="utf-8")
    assert "Claude Code" in page  # tableau des agents, en bas de la page des modèles
    assert "Stack Overflow Developer Survey 2026" in page
    assert "modeles.html#agents" in (out / "agents.html").read_text(encoding="utf-8")  # ancienne adresse

    for name in ["style.css", "archives.html", "archives/index.html", "archives/2026-S53.html", "prompting.html"]:
        assert (out / name).exists(), name

    feed = feedparser.parse((out / "lancements.xml").read_bytes())
    assert not feed.bozo
    assert feed.entries[0].title.startswith("[Nouvel agent]")


class FakeSession:
    def __init__(self):
        self.calls = []

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json))

        class R:
            def raise_for_status(self):
                pass

            def json(self):
                return {"number": 42}

        return R()


CFG = {"max_per_run": 5, "max_issues_per_run": 3, "max_age_hours": 48, "notify_updates": False}


def test_ntfy_sends_once_per_article():
    data = make_store()
    session = FakeSession()
    assert notify.send_ntfy(data, NOW, CFG, "mon-canal", session) == 1
    url, payload = session.calls[0]
    assert payload["topic"] == "mon-canal"
    assert payload["click"] == "https://news.example/nova"
    # Deuxième passage : déjà notifié.
    assert notify.send_ntfy(data, NOW, CFG, "mon-canal", session) == 0


def test_no_alert_for_old_news():
    data = make_store()
    assert notify.send_ntfy(data, NOW + timedelta(days=3), CFG, "mon-canal", FakeSession()) == 0


def test_issue_opened_for_new_agent():
    data = make_store()
    session = FakeSession()
    assert notify.open_issues(data, NOW, CFG, "token", "user/repo", session) == 1
    url, payload = session.calls[0]
    assert url == "https://api.github.com/repos/user/repo/issues"
    assert payload["title"].startswith("À valider : Acme unveils Nova")
    nova = next(a for a in data["articles"].values() if "Nova" in a["title"])
    assert nova["issue"] == 42
