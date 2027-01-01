# Quotidien IA

Un magazine en ligne sur les **agents IA**, rédigé automatiquement chaque matin et hébergé gratuitement sur GitHub Pages.

**👉 Lire le site : https://angel0606.github.io/quotidien_news/**

- 📰 **Digest du jour** : une édition rédigée en français (« Aujourd'hui », sommaire, rubriques, « Les points essentiels », « Pourquoi ça compte », sources)
- 🎧 **Podcast** : le digest en flash audio de trois à quatre minutes selon l'actualité, lu par deux voix de synthèse, avec un flux à ajouter dans une appli de podcasts (`podcast.xml`)
- 📅 **Revue de la semaine** : les faits marquants, les agents de la semaine, les sondages, la tendance
- 🏆 **Quel modèle ?** : le classement des modèles d'IA, mis à jour chaque jour d'après [Artificial Analysis](https://artificialanalysis.ai/) (indice d'intelligence, prix, vitesse, meilleurs modèles ouverts, meilleur par domaine), avec une alerte quand un nouveau modèle entre dans le top 10 ; puis le tableau des agents par usage et les sondages
- ✍️ **Prompting** : les bases qui marchent (exemples avant/après), le prompt qui améliore vos prompts, les guides officiels, une fiche rédigée chaque semaine et l'actu des méthodes
- ⚖️ **Lois · Cyber · Bio** : chaque matin, quatre sujets par thème choisis et résumés en français par l'IA, avec une rubrique pour chaque thème dans le digest et le podcast
- 🆕 **Veille en direct** : tous les articles collectés, avec les lancements d'agents détectés, et une alerte sur le téléphone pour chaque nouvel agent
- Archives et flux RSS (`feed.xml` pour les éditions, `lancements.xml` pour les lancements)

## Fonctionnement

Chaque matin (quatre essais entre 5 h 13 et 6 h 43, heure de Paris, car GitHub démarre souvent en retard), GitHub Actions lance `python -m quotidien run`, qui :

1. lit les flux de `config/sources.yaml` ;
2. regroupe une même info reprise par plusieurs sites ;
3. calcule un score et repère les lancements d'agents (`config/keywords.yaml`) ;
4. envoie une alerte [ntfy](https://ntfy.sh) pour chaque **nouvel agent** et ouvre un ticket GitHub « À valider » ;
5. fait rédiger le digest du jour (et le lundi, la revue et la fiche prompting de la semaine) par une IA gratuite (`config/llm.yaml`) ;
6. relève le classement des modèles (API gratuite d'Artificial Analysis, secret `AA_API_KEY`) et alerte si un modèle entre dans le top 10 ;
7. enregistre l'historique dans `data/` : articles (90 jours), `digests/`, `reviews/`, `prompting/`, `themes/`, `models/` ;
8. génère le site dans `site/` et le publie sur GitHub Pages.

**Rédaction par IA.** L'IA ne reçoit que les articles collectés et répond en JSON ; les liens affichés viennent toujours des données collectées, jamais de son texte. Si l'IA gratuite est saturée, une édition automatique (titres et résumés d'origine) est publiée, puis remplacée aux passages suivants (rattrapages à 11 h 07 et 15 h 07). La clé est le secret `LLM_API_KEY` du dépôt (clé gratuite sur https://aistudio.google.com/apikey).

**Podcast.** Quand le digest est rédigé, l'IA en tire un script, puis deux voix Gemini le lisent (même clé `LLM_API_KEY`, réglages dans `config/podcast.yaml`). Si le quota gratuit est épuisé, le passage suivant réessaie. Les MP3 sont conservés dans la release GitHub « podcast » (ne pas la supprimer), et les 60 derniers épisodes sont publiés sur le site. Les alertes créées avant 7 h, dont « Le podcast du jour est prêt », sont délivrées à 7 h.

## En local

Pour la rédaction par IA en local, définissez la variable d'environnement `LLM_API_KEY`.

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows (sous Linux/Mac : source .venv/bin/activate)
pip install -r requirements.txt

python -m quotidien check-sources   # vérifier que chaque flux répond
python -m quotidien run --no-notify # tout faire, sans alerte
python -m quotidien run --no-notify --no-llm   # sans IA (éditions automatiques)
python -m quotidien build           # régénérer le site depuis l'historique
python -m pytest                    # tests
```

Ouvrez ensuite `site/index.html` dans le navigateur.

## Entretien

| Je veux… | Fichier |
|---|---|
| ajouter ou retirer une source | `config/sources.yaml` |
| mots qui classent un article en lois, cyber ou bio | `config/keywords.yaml` : `themes` |
| moins de fausses alertes | `config/keywords.yaml` : `exclude_terms`, `launch_threshold` |
| ajouter un agent au tableau | `config/agents.yaml` : rubrique `agents` |
| date de sortie d'un agent (évite de le présenter comme nouveau) | `config/agents.yaml` : `released` |
| refaire le digest et le podcast du jour | GitHub → Actions → Quotidien IA → Run workflow → cocher « Réécrire » |
| ne plus signaler un agent comme nouveau | `config/agents.yaml` : `known_names` |
| mettre à jour les sondages | `config/agents.yaml` : `surveys` |
| changer d'IA ou de modèle | `config/llm.yaml` |
| liens « où l'essayer », modèles ouverts | `config/models.yaml` |
| les bases du prompting, les guides officiels | `config/prompting.yaml` |
| voix, durée de conservation, e-mail du podcast | `config/podcast.yaml` |
| changer le ton ou les rubriques des éditions | `quotidien/digest.py` (consignes `SYSTEM`, `DIGEST_FORMAT`) |

Toute modification de ces fichiers poussée sur GitHub régénère le site, sans renvoyer d'alerte.

**Calendrier des sondages :** Stanford AI Index (avril), JetBrains State of Developer Ecosystem (fin d'année), Stack Overflow Developer Survey (second semestre).

## Alertes sur le téléphone

1. Installez l'appli **ntfy** (Android / iOS) et abonnez-vous au canal dont le nom est enregistré dans le secret `NTFY_TOPIC` du dépôt.
2. Ce nom est secret : sur ntfy, quiconque le connaît peut lire les alertes. Ne le publiez pas.
