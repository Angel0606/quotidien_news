from datetime import timedelta

from quotidien import build, detect, store, themes
from quotidien.config import load_yaml
from test_digest import NOW, FakeLLM


def make_data():
    data = store.empty_store()
    titles = ["China submits draft AI law", "Hackers steal AI model code", "AI chatbots and medical advice"]
    items = [
        {"title": t, "link": f"https://ex.com/{i}", "summary": "", "published": (NOW - timedelta(hours=3)).isoformat(),
         "source": f"S{i}", "publisher": f"Média {i}", "category": "actu", "weight": 2}
        for i, t in enumerate(titles)
    ]
    store.merge(data, items, NOW)
    detect.analyse_all(data, detect.load_rules(load_yaml("keywords.yaml"), load_yaml("agents.yaml")))
    return data


def answer(data):
    ids = {a["theme"]: a["id"] for a in data["articles"].values()}
    topic = {"etiquette": "Projet de loi · Chine", "titre": "La Chine étudie sa loi", "resume": "R.", "retenir": "Pas encore voté."}
    return {
        "loi": [topic | {"articles": [ids["loi"], "invente"]}, topic | {"articles": ["invente"]}],
        "cyber": [topic | {"titre": "Vol de code", "articles": [ids["loi"]]}],  # article d'un autre thème : refusé
        "bio": "n'importe quoi",
    }


def test_selection_is_grounded_and_made_once(tmp_path):
    data = make_data()
    llm = FakeLLM(answer(data))
    edition = themes.make(data, NOW, tmp_path, llm)
    assert [len(edition["content"][t]) for t in ("loi", "cyber", "bio")] == [1, 0, 0]
    assert len(edition["content"]["loi"][0]["articles"]) == 1
    assert themes.make(data, NOW, tmp_path, llm) is None and len(llm.prompts) == 1
    # Le lendemain, l'IA sait ce qui a déjà été mis en avant.
    themes.make(data, NOW + timedelta(days=1), tmp_path, llm)
    assert "La Chine étudie sa loi" in llm.prompts[1]


def test_nothing_saved_when_ai_fails(tmp_path):
    assert themes.make(make_data(), NOW, tmp_path, FakeLLM(fail=True)) is None
    assert list(tmp_path.iterdir()) == []


def test_theme_page(tmp_path):
    data = make_data()
    selection = themes.make(data, NOW, tmp_path / "t", FakeLLM(answer(data)))

    def page(now, selections):
        build.build_site(data, load_yaml("agents.yaml"), load_yaml("site.yaml"), tmp_path / "s", now, selections=selections)
        return (tmp_path / "s/thematiques.html").read_text(encoding="utf-8")

    html = page(NOW, [selection])
    assert "La Chine étudie sa loi" in html and "Pas encore voté." in html and "Rien de marquant" in html
    assert "Titres d'origine" not in html
    assert "Titres d'origine" in page(NOW, []) and "Titres d'origine" in page(NOW + timedelta(days=3), [selection])
