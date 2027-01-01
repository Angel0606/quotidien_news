import base64
import io
import wave
from datetime import date, datetime, timedelta, timezone

import feedparser

from quotidien import build, digest, notify, podcast
from quotidien.config import load_yaml
from test_digest import FakeLLM, good_digest, make_data

NOW = datetime(2026, 12, 30, 4, 13, tzinfo=timezone.utc)  # 5 h 13 à Paris
CFG = {"enabled": True, "voices": ["Achird", "Aoede"], "tts_models": ["a", "b"], "bitrate": 96}
SCRIPT = {"repliques": [
    {"voix": "Aoede", "partie": "loi", "texte": "mot " * 200},
    {"voix": "Achird", "partie": "cyber", "texte": "mot " * 100},
    {"voix": "Inconnu", "partie": "bio", "texte": "mot " * 100},
]}


def tone(seconds):
    return b"\x10\x00\xf0\xff" * int(seconds * 24000 / 2)


def wav(pcm):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(pcm)
    return buffer.getvalue()


class Voice:
    """Fausse API : une réponse (statut, audio) par appel."""

    def __init__(self, *answers):
        self.answers, self.urls = list(answers), []

    def post(self, url, json=None, headers=None, timeout=None):
        self.urls.append(url)
        status, audio = self.answers.pop(0)

        class R:
            status_code = status

            def json(self):
                part = {"inlineData": {"mimeType": "audio", "data": base64.b64encode(audio).decode()}}
                return {"candidates": [{"finishReason": "STOP", "content": {"parts": [part]}}]}

        return R()


def edition(tmp_path, now=NOW):
    return digest.make_digest(make_data(now), now, tmp_path / "digests", FakeLLM(good_digest))


def selection(now=NOW):
    topic = {"etiquette": "Étude", "titre": "T", "resume": "R", "retenir": "K", "articles": ["x"]}
    return {"key": digest.paris_now(now).date().isoformat(), "generated_at": now.isoformat(), "content": {"loi": [topic], "cyber": [topic], "bio": []}}


def make(tmp_path, session, ed=None, now=NOW, llm=None):
    return podcast.make_episode(
        ed or edition(tmp_path), selection(now), now, tmp_path / "podcast", tmp_path / "audio", CFG, llm or FakeLLM(SCRIPT), "cle", session
    )


def test_spoken_date():
    assert podcast.spoken_date(date(2026, 12, 30)) == "mercredi 30 décembre 2026"
    assert podcast.spoken_date(date(2027, 1, 1)) == "vendredi premier janvier 2027"


def test_episode_made_once(tmp_path):
    ed = edition(tmp_path)
    episode = make(tmp_path, Voice((200, wav(tone(150)))), ed)
    assert episode["duration"] == 150
    assert [t["voice"] for t in episode["turns"]] == ["Achird", "Aoede", "Achird", "Aoede", "Achird"]
    assert "mercredi 30 décembre 2026" in episode["turns"][0]["text"]
    assert "générés par une intelligence artificielle" in episode["turns"][0]["text"]
    assert (tmp_path / "audio/2026-12-30.mp3").stat().st_size == episode["size"] > 100_000
    assert make(tmp_path, Voice(), ed) is None  # déjà fait : aucun appel


def test_next_voice_when_busy_or_truncated(tmp_path):
    session = Voice((429, b""), (200, tone(150)))  # le second répond en PCM brut
    assert make(tmp_path, session)["voice_model"] == "b"
    session = Voice((200, tone(20)), (503, b""))  # 400 mots en 20 s : audio tronqué
    assert make(tmp_path / "x", session) is None
    assert not (tmp_path / "x/audio").exists()


def test_no_episode_without_written_digest(tmp_path):
    auto = digest.make_digest(make_data(NOW), NOW, tmp_path / "d", None)
    assert make(tmp_path, Voice(), auto) is None
    assert make(tmp_path, Voice(), now=NOW + timedelta(days=1), ed=edition(tmp_path)) is None  # digest de la veille
    assert make(tmp_path, Voice(), llm=FakeLLM({"repliques": [{"voix": "Achird", "texte": "trop court"}]})) is None
    assert make(tmp_path, Voice(), llm=FakeLLM(fail=True)) is None


def test_script_rewritten_when_unbalanced(tmp_path):
    ed = edition(tmp_path)
    good = {"repliques": [{"voix": "Achird", "texte": "long " * 300}, {"voix": "Aoede", "texte": "bref " * 100}]}
    bad = {"repliques": [{"voix": "Achird", "texte": "a " * 80}, {"voix": "Aoede", "texte": "b " * 100}]}
    answers = [bad, good]
    llm = FakeLLM(lambda prompt: answers.pop(0))
    script, _, _ = podcast.make_script(ed, llm, CFG["voices"])
    assert len(llm.prompts) == 2 and "180 mots" in llm.prompts[1]
    assert sum(len(t["text"].split()) for t in script) > 400


def test_script_must_cover_the_three_themes(tmp_path):
    def lines(*parts):
        return {"repliques": [{"voix": "Achird", "partie": p, "texte": "mot " * 150} for p in parts]}

    answers = [lines("agents", "loi", "cyber"), lines("agents", "loi", "cyber", "bio")]
    llm = FakeLLM(lambda prompt: answers.pop(0))
    podcast.make_script(edition(tmp_path), llm, CFG["voices"], selection())
    assert len(llm.prompts) == 2 and "Il manquait la séquence sur : bio" in llm.prompts[1]
    assert "sequence_themes" in llm.prompts[0]


def test_episode_waits_for_themes_early_only(tmp_path):
    ed = edition(tmp_path)

    def attempt(now):
        voice = Voice((200, tone(150)))
        return podcast.make_episode(ed, None, now, tmp_path / "p", tmp_path / "a", CFG, FakeLLM(SCRIPT), "cle", voice)

    assert attempt(NOW) is None  # 5 h 13 : le passage suivant réessaiera
    assert attempt(NOW.replace(hour=5, minute=43)) is not None  # 6 h 43 : on n'attend plus


def test_speech_request_formats():
    turns = [{"voice": "Achird", "text": "Bonjour."}, {"voice": "Aoede", "text": "Salut."}]
    voices = ["Achird", "Aoede"]
    recent = podcast._speech_request(turns, voices, "gemini-3.8-flash-tts")
    assert recent["contents"][0]["parts"][1] == {"text": "Salut.", "speechMetadata": {"speaker": "Aoede"}}
    old = podcast._speech_request(turns, voices, "gemini-3.1-flash-tts-preview")
    assert old["contents"][0]["parts"] == [{"text": "Achird: Bonjour.\nAoede: Salut."}]


def test_prune_keeps_latest(tmp_path):
    info, audio = tmp_path / "i", tmp_path / "a"
    info.mkdir(), audio.mkdir()
    for day in range(1, 6):
        (info / f"2026-12-0{day}.json").write_text("{}")
        (audio / f"2026-12-0{day}.mp3").write_bytes(b"x")
    assert podcast.prune(info, audio, 2) == 3
    assert sorted(p.stem for p in audio.iterdir()) == ["2026-12-04", "2026-12-05"]


def test_podcast_pages_and_feed(tmp_path):
    ed = edition(tmp_path)
    make(tmp_path, Voice((200, tone(150))), ed)
    audio = tmp_path / "audio"
    episodes = podcast.load_episodes(tmp_path / "podcast", audio)
    out = tmp_path / "site"
    site = load_yaml("site.yaml")
    build.build_site(
        make_data(NOW), load_yaml("agents.yaml"), site, out, NOW, digests=[ed],
        episodes=episodes, podcast_cfg=load_yaml("podcast.yaml"), audio_dir=audio,
    )
    assert (out / "podcast/2026-12-30.mp3").exists() and (out / "podcast.png").exists()
    for page in ("index.html", "podcast.html"):
        assert 'src="podcast/2026-12-30.mp3"' in (out / page).read_text(encoding="utf-8")
    for page in ("digest.html", "digest-2026-12-30.html"):  # pas de lecteur en double dans le digest
        assert "<audio" not in (out / page).read_text(encoding="utf-8")
    feed = feedparser.parse((out / "podcast.xml").read_bytes())
    assert not feed.bozo
    enclosure = feed.entries[0].enclosures[0]
    assert enclosure.href == site["url"] + "podcast/2026-12-30.mp3"
    assert enclosure.type == "audio/mpeg" and int(enclosure.length) == episodes[0]["size"]
    (audio / "2026-12-30.mp3").unlink()  # MP3 absent : épisode non affiché
    assert podcast.load_episodes(tmp_path / "podcast", audio) == []


def test_early_alerts_wait_until_seven():
    held = notify._hold({}, NOW)
    assert datetime.fromtimestamp(int(held["delay"]), timezone.utc).hour == 6  # 7 h à Paris en hiver
    assert notify._hold({}, NOW.replace(hour=6)) == {}
    summer = notify._hold({}, datetime(2027, 7, 1, 3, 13, tzinfo=timezone.utc))
    assert datetime.fromtimestamp(int(summer["delay"]), timezone.utc).hour == 5


def test_episode_redone_when_digest_rewritten(tmp_path):
    ed = edition(tmp_path)
    make(tmp_path, Voice((200, tone(150))), ed)
    rewritten = ed | {"generated_at": "2026-12-30T10:00:00+00:00"}
    assert make(tmp_path, Voice((200, tone(150))), rewritten) is not None
    before = CFG["voices"]
    try:
        CFG["voices"] = ["Charon", "Aoede"]
        assert make(tmp_path, Voice((200, tone(150))), rewritten) is not None  # voix changée
    finally:
        CFG["voices"] = before


def test_busy_days_add_subjects_and_length(tmp_path):
    ed = edition(tmp_path)
    parts = ("affaire", "agents", "loi", "cyber", "bio")
    answer = {"repliques": [{"voix": "Achird", "partie": p, "texte": "mot " * 150} for p in parts]}

    def prompts(ed, chosen):
        llm = FakeLLM(answer)
        seen = []
        chat = llm.chat_json
        llm.chat_json = lambda system, user: seen.append(system) or chat(system, user)
        podcast.make_script(ed, llm, CFG["voices"], chosen)
        return seen[0], llm.prompts[0]

    system, request = prompts(ed, selection())
    assert "550 à 700 mots" in system and "grandes_affaires" not in system + request  # jour calme

    story = ed["content"]["rubriques"][0]["sujets"][0]
    ed["articles"][story["articles"][0]]["medias"] = 9
    system, request = prompts(ed, selection())
    assert "630 à 795 mots" in system and "{main}" not in system
    assert story["titre"] in request.split("grandes_affaires :")[1]

    # Déjà racontée dans la séquence Lois, cyber et santé : pas deux fois.
    chosen = selection()
    chosen["content"]["cyber"][0]["articles"] = story["articles"]
    assert podcast.big_stories(ed, chosen) == []


def test_digest_keeps_the_number_of_medias():
    article = make_data()["articles"]
    a = next(iter(article.values()))
    assert digest._snapshot([a | {"medias": 7}])[a["id"]]["medias"] == 7


def test_imposed_subject_cannot_be_replaced(tmp_path):
    def lines(article):
        return {"repliques": [{"voix": "Achird", "partie": p, "articles": [article], "texte": f"{article} " * 150} for p in ("agents", "loi", "cyber", "bio")]}

    answers = [lines("autre"), lines("x")]
    llm = FakeLLM(lambda prompt: answers.pop(0))
    script, _, _ = podcast.make_script(edition(tmp_path), llm, CFG["voices"], selection())
    assert "Ces sujets imposés manquaient : T" in llm.prompts[1]
    assert "autre" not in script[0]["text"]

    llm = FakeLLM(lines("x"))
    podcast.make_script(edition(tmp_path / "b"), llm, CFG["voices"], selection())
    assert len(llm.prompts) == 1
