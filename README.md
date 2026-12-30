# Quotidien IA

Un site d'actu sur les **agents IA**, mis à jour automatiquement chaque matin et hébergé gratuitement sur GitHub Pages.

- 🆕 **Lancements d'agents** repérés automatiquement, avec une alerte sur le téléphone pour chaque nouvel agent
- 📰 **Actu IA** des dernières 48 h, les plus importantes d'abord
- 🧭 **Quel agent pour quel usage ?** : un tableau appuyé sur les sondages (Stack Overflow, JetBrains…)
- 📊 **Sondages et classements** à suivre
- Archives par semaine et flux RSS des lancements (`feed.xml`)

## Fonctionnement

Chaque jour à 6 h UTC (7 h à Paris en hiver), GitHub Actions lance `python -m quotidien run`, qui :

1. lit les flux de `config/sources.yaml` ;
2. regroupe une même info reprise par plusieurs sites ;
3. calcule un score et repère les lancements d'agents (`config/keywords.yaml`) ;
4. envoie une alerte [ntfy](https://ntfy.sh) pour chaque **nouvel agent** et ouvre un ticket GitHub « À valider » ;
5. enregistre l'historique dans `data/articles.json` (90 jours) ;
6. génère le site dans `site/` et le publie sur GitHub Pages.

## En local

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows (sous Linux/Mac : source .venv/bin/activate)
pip install -r requirements.txt

python -m quotidien check-sources   # vérifier que chaque flux répond
python -m quotidien run --no-notify # tout faire, sans alerte
python -m quotidien build           # régénérer le site depuis l'historique
python -m pytest                    # tests
```

Ouvrez ensuite `site/index.html` dans le navigateur.

## Entretien

| Je veux… | Fichier |
|---|---|
| ajouter ou retirer une source | `config/sources.yaml` |
| moins de fausses alertes | `config/keywords.yaml` : `exclude_terms`, `launch_threshold` |
| ajouter un agent au tableau | `config/agents.yaml` : rubrique `agents` |
| ne plus signaler un agent comme nouveau | `config/agents.yaml` : `known_names` |
| mettre à jour les sondages | `config/agents.yaml` : `surveys` |

Toute modification de ces fichiers poussée sur GitHub régénère le site, sans renvoyer d'alerte.

**Calendrier des sondages :** Stanford AI Index (avril), JetBrains State of Developer Ecosystem (fin d'année), Stack Overflow Developer Survey (second semestre).

## Alertes sur le téléphone

1. Installez l'appli **ntfy** (Android / iOS) et abonnez-vous au canal dont le nom est enregistré dans le secret `NTFY_TOPIC` du dépôt.
2. Ce nom est secret : sur ntfy, quiconque le connaît peut lire les alertes. Ne le publiez pas.
