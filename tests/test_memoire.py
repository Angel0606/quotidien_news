"""Anti-répétition, historique du classement et séquence « Nouveaux modèles »."""

from datetime import timedelta

from quotidien import digest, memoire, models, podcast, store, themes
from quotidien.config import load_yaml
from test_digest import NOW, FakeLLM, good_digest, make_data
from test_models_prompting import RAW, FakeSession
from test_podcast import CFG, Voice, tone
from test_themes import answer
from test_themes import make_data as theme_data

TOMORROW = NOW + timedelta(days=1)


def add(data, title, link, now, summary="Un résumé."):
    item = {"title": title, "link": link, "summary": summary, "published": (now - timedelta(hours=2)).isoformat(),
            "source": link, "publisher": "Média", "category": "actu", "weight": 2}
    store.merge(data, [item], now)
    return store.article_id(link)


# --- Mémoire des sujets ----------------------------------------------------------

def test_theme_articles_not_reused_the_next_day(tmp_path):
    data = theme_data()
    llm = FakeLLM(answer(data))
    first = themes.make(data, NOW, tmp_path, llm)
    used = first["content"]["loi"][0]["articles"][0]
    themes.make(data, NOW, tmp_path, llm, force=True)  # le même jour, rien n'est écarté
    assert used in llm.prompts[1]
    fresh = add(data, "China submits draft AI law: parliament opens debate", "https://ex.com/suite", TOMORROW)
    data["articles"][fresh]["theme"] = "loi"
    themes.make(data, TOMORROW, tmp_path, llm)
    assert used not in llm.prompts[2] and fresh in llm.prompts[2]  # la suite de l'histoire reste possible


def test_digest_use_does_not_block_themes(tmp_path):
    data = theme_data()
    ids = [a["id"] for a in data["articles"].values()]
    digest.save_edition({"key": "2026-12-29", "content": {"rubriques": [{"sujets": [{"titre": "Vu au digest", "articles": ids}]}]}}, tmp_path / "d")
    llm = FakeLLM(answer(data))
    themes.make(data, NOW, tmp_path / "t", llm)
    assert all(i in llm.prompts[0] for i in ids)


def test_memory_reads_previous_days_only(tmp_path):
    for key in ("2026-12-10", "2026-12-29", "2026-12-30"):
        digest.save_edition({"key": key, "title": f"Ancien épisode {key}"}, tmp_path)  # sans « sujets »
    found = memoire.subjects("2026-12-30", podcast=tmp_path)
    assert memoire.titles(found) == ["Ancien épisode 2026-12-29"]  # ni le jour même, ni au-delà de 14 jours
    assert memoire.article_ids(found) == set()


def test_digest_is_told_what_was_covered(tmp_path):
    llm = FakeLLM(good_digest)
    digest.make_digest(make_data(NOW), NOW, tmp_path, llm, already=["Sujet d'hier"])
    assert "- Sujet d'hier" in llm.prompts[0] and "fait nouveau" in llm.prompts[0]


# --- Historique du classement ----------------------------------------------------

def test_one_dated_copy_per_day(tmp_path):
    cfg = load_yaml("models.yaml")
    models.update(tmp_path, NOW, cfg, "cle", FakeSession([RAW]))
    models.update(tmp_path, NOW + timedelta(hours=3), cfg, "cle", FakeSession([RAW[2:]]))
    copies = list((tmp_path / "historique").iterdir())
    assert [p.name for p in copies] == ["2026-12-30.json"]
    assert "Claude Opus 5.6" not in copies[0].read_text(encoding="utf-8")  # remplacée


def test_unreadable_answer_keeps_previous_ranking(tmp_path):
    cfg = load_yaml("models.yaml")
    before, _ = models.update(tmp_path / "m", NOW, cfg, "cle", FakeSession([RAW]))

    class Broken:
        def get(self, *args, **kwargs):
            class R:
                status_code = 200

                def json(self):
                    raise ValueError("pas du JSON")

            return R()

    assert models.update(tmp_path / "m", TOMORROW, cfg, "cle", Broken())[0] == before
    assert len(list((tmp_path / "m/historique").iterdir())) == 1  # pas de copie si l'API échoue


def test_compare_refused_when_index_version_changes():
    def copy(version, rank):
        return {"index_version": version, "models": [{"name": "M", "creator": "C", "rank": rank, "index": 40.0}]}

    assert models.compare(copy("5.1", 2), copy("5.1", 1))[0]["rank_before"] == 2
    assert models.compare(copy("5.1", 2), copy("5.2", 1)) == []


# --- Séquence « Nouveaux modèles » -----------------------------------------------

def ranking(release="2026-12-21"):
    return {"models": [
        {"name": name, "creator": "Anthropic", "rank": rank, "release_date": date, "domains": {"Droit": 70.0 - rank},
         "price_in": 4, "price_out": 20}
        for rank, (name, date) in enumerate([("Vieux 1", "2026-10-01"), ("Claude Opus 5", release), ("Neuf 2", release)], 1)
    ]}


def usage_data(now=NOW):
    data = store.empty_store()
    good = add(data, "A bank uses Claude Opus 5 for contracts", "https://ex.com/a", now)
    add(data, "Claude Opus 5.6 is out", "https://ex.com/b", now)  # autre modèle
    add(data, "Claude Opus 5 without summary", "https://ex.com/c", now, summary="")
    return list(data["articles"].values()), good


def pick(episodes=(), release="2026-12-21", articles=()):
    return podcast.pick_model(ranking(release), load_yaml("models.yaml"), list(articles), list(episodes), NOW)


def test_new_model_first_and_never_twice():
    subject = pick()
    assert subject["cas"] == "nouveau" and subject["fiche"]["nom"] == "Claude Opus 5"  # le mieux classé des récents
    assert subject["fiche"]["ou_l_essayer"]["appli"] == "Claude"
    assert subject["fiche"]["meilleurs_domaines"] == [{"tache": "Droit", "rang": 2}]
    told = [{"modele_presente": {"cas": "nouveau", "editeur": "Anthropic", "nom": "Claude Opus 5"}}]
    assert pick(told)["fiche"]["nom"] == "Neuf 2"


def test_then_usage_then_nothing():
    articles, good = usage_data()
    subject = pick(release="2026-11-01", articles=articles)
    assert subject["cas"] == "usage" and [a["id"] for a in subject["articles"]] == [good]
    told = [{"modele_presente": {"cas": "usage", "articles": [good]}}]
    assert pick(told, release="2026-11-01", articles=articles) is None
    assert pick(release="2026-11-01") is None


def script(article):
    lines = [{"voix": v, "partie": "agents", "articles": [], "texte": "mot " * n} for v, n in (("Achird", 300), ("Aoede", 80))]
    lines += [{"voix": v, "partie": "modele", "articles": [article], "texte": "modèle " * n} for v, n in (("Achird", 80), ("Aoede", 20))]
    return {"repliques": lines}


def episode(tmp_path, llm, **kwargs):
    ed = digest.make_digest(make_data(NOW), NOW.replace(hour=6), tmp_path / "d", FakeLLM(good_digest))
    return podcast.make_episode(
        ed, None, NOW.replace(hour=6), tmp_path / "p", tmp_path / "a", CFG, llm, "cle", Voice((200, tone(180))),
        models_cfg=load_yaml("models.yaml"), **kwargs,
    )


def test_episode_records_model_and_subjects(tmp_path):
    llm = FakeLLM(script(""))
    done = episode(tmp_path, llm, ranking=ranking())
    assert "nouveau_modele" in llm.prompts[0]
    assert done["modele_presente"] == {"cas": "nouveau", "nom": "Claude Opus 5", "editeur": "Anthropic", "articles": []}
    assert done["model"] == "faux-modele"  # le nom de l'IA rédactrice reste à sa place
    assert done["sujets"] == [{"titre": "Nouveau modèle : Claude Opus 5", "articles": []}]


def test_invented_article_refused(tmp_path):
    articles, good = usage_data()
    old = ranking("2026-11-01")
    done = episode(tmp_path / "1", FakeLLM(script("invente")), ranking=old, articles=articles)
    assert done["modele_presente"] is None
    assert not any("modèle modèle" in t["text"] for t in done["turns"])
    done = episode(tmp_path / "2", FakeLLM(script(good)), ranking=old, articles=articles)
    assert done["modele_presente"] == {"cas": "usage", "articles": [good]}


def test_only_top_of_the_ranking():
    cfg = load_yaml("models.yaml") | {"podcast_top": 1}
    articles, _ = usage_data()  # ils citent le 2e du classement
    assert podcast.pick_model(ranking(), cfg, articles, [], NOW) is None
