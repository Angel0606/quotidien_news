from datetime import datetime, timedelta, timezone

from quotidien import store

NOW = datetime(2026, 12, 30, 6, 0, tzinfo=timezone.utc)


def item(title, link, publisher="Média", weight=1, hours_ago=1):
    return {
        "title": title,
        "link": link,
        "summary": "",
        "published": (NOW - timedelta(hours=hours_ago)).isoformat(timespec="seconds"),
        "source": publisher,
        "publisher": publisher,
        "category": "actu",
        "weight": weight,
    }


def test_canonical_link_drops_tracking():
    a = store.article_id("https://ex.com/post?utm_source=rss&id=3#top")
    b = store.article_id("https://EX.com/post?id=3")
    assert a == b


def test_same_story_from_two_outlets_is_merged():
    data = store.empty_store()
    added = store.merge(
        data,
        [
            item("OpenAI launches Dots, always-on agents", "https://a.com/1", "Média A"),
            item("OpenAI launches Dots, always on agents!", "https://b.com/1", "Média B"),
            item("Something totally different about robots", "https://c.com/1", "Média C"),
        ],
        NOW,
    )
    assert len(added) == 2
    dots = next(a for a in data["articles"].values() if "Dots" in a["title"])
    assert [o["publisher"] for o in dots["also"]] == ["Média B"]


def test_official_source_becomes_main_article():
    data = store.empty_store()
    store.merge(
        data,
        [
            item("Introducing Dots: always-on agents in ChatGPT", "https://news.com/x", "Média", weight=1),
            item("Introducing Dots: always-on agents in ChatGPT", "https://openai.com/x", "OpenAI", weight=3),
        ],
        NOW,
    )
    (main,) = data["articles"].values()
    assert main["publisher"] == "OpenAI"


def test_second_run_adds_nothing():
    data = store.empty_store()
    items = [item("A fairly long title about AI agents", "https://a.com/1")]
    store.merge(data, items, NOW)
    assert store.merge(data, items, NOW + timedelta(days=1)) == []


def test_prune_removes_old_articles():
    data = store.empty_store()
    store.merge(data, [item("Old news about agents and more", "https://a.com/old", hours_ago=24 * 100)], NOW - timedelta(days=100))
    store.merge(data, [item("Fresh news about agents and more", "https://a.com/new")], NOW)
    assert store.prune(data, NOW, days=90) == 1
    assert [a["title"] for a in data["articles"].values()] == ["Fresh news about agents and more"]
    assert len(data["seen"]) == 1


def test_save_and_load_roundtrip(tmp_path):
    data = store.empty_store()
    store.merge(data, [item("Un titre accentué : agent IA", "https://a.com/é")], NOW)
    path = tmp_path / "data" / "articles.json"
    store.save(data, path)
    assert store.load(path)["articles"] == data["articles"]
