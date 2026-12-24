# Veille Mayotte

Agrégateur de flux web pour la recherche en sciences humaines et sociales sur Mayotte.
FastAPI, SQLite et une page HTML sans étape de build.

## Lancer

    python3 -m venv .venv
    source .venv/bin/activate        # Windows : .venv\Scripts\activate
    pip install -r requirements.txt
    uvicorn app.main:app

Ouvrir http://localhost:8000. Le premier relevé part au démarrage, puis toutes les heures.
La documentation de l'API est sur http://localhost:8000/docs.

## Version en ligne (GitHub Pages)

`.github/workflows/pages.yml` relève les flux toutes les 3 heures, enregistre l'historique dans
`donnees/archive.json` et publie une page statique. À faire une fois : Settings > Pages > Source :
**GitHub Actions**, puis Actions > Publier la veille > Run workflow.

La page est publique. Les étoiles et les notes restent dans le navigateur de chaque visiteur.
Pour ajouter un document, compléter `donnees/documents.json` ; pour un flux, `app/sources.json`.

## L'Atelier (espace privé à deux)

`atelier/` est une seconde application, protégée par un code commun, pour travailler à plusieurs :
discussion avec l'IA, rapports, rédaction, rangement des articles, ajout d'articles et de sites.
Elle reprend l'archive publique et garde le reste (documents, discussions, étiquettes) dans sa base.

En local : `ATELIER_CODE=au-moins-8-caracteres uvicorn atelier.serveur:app`

Sur Vercel, le projet a besoin de :

| Élément | Où |
|---|---|
| Base Postgres (Neon) | Storage > Create Database ; ajoute `DATABASE_URL` toute seule |
| `ATELIER_CODE` | Settings > Environment Variables, 8 caractères ou plus |
| Crédit IA | AI Gateway ; l'accès se fait par le jeton du projet, sans clé à copier |

L'Atelier relève lui-même les journaux, HAL et les sites ajoutés : à l'ouverture si le dernier relevé a plus de
trois heures, et deux fois par jour grâce aux tâches programmées de `vercel.json`. Il ne dépend donc pas de GitHub.
`CRON_SECRET` est facultatif : s'il est défini, Vercel l'envoie et l'adresse `/api/programme` devient privée.

**Témoignages.** Notés avec l'accord de la personne, sans nom, courriel ni numéro (un contrôle simple les refuse, il ne
remplace pas une relecture). Ils restent dans la base privée et peuvent être effacés pour de bon.

**Études.** « Résumer avec l'IA » lit le PDF en accès libre d'une étude HAL et garde un résumé simple pour tous.
**Pages sans flux.** Une source de type `page` lit une liste d'actualités, si le robots.txt du site l'autorise.

Réglages facultatifs : `ATELIER_PLAFOND_DOLLARS` (20), `ATELIER_MODELE`, `ATELIER_MODELE_RANGEMENT`.
Le plafond mensuel est calculé par l'application ; le crédit prépayé de Vercel reste la vraie limite.
Changer `ATELIER_CODE` puis redéployer déconnecte tout le monde.

## Comment l'organisation fonctionne

1. **Classement** (`app/classement.py`) : chaque article reçoit un axe et un thème selon les mots de
   `app/taxonomie.json`. Un mot compte 3 dans le titre, 2 dans les catégories du flux, 1 dans le résumé.
   Les mots reconnus sont affichés sous l'article.
2. **Regroupement** : TF-IDF et similarité cosinus sur 4 jours glissants, pour rapprocher
   les articles de plusieurs médias sur un même événement (`SEUIL_DOSSIER`).
3. **Thème « Autres »** : articles sans thème reconnu, ou dont l'axe pèse moins de la moitié des points.
   Une correction manuelle n'est jamais écrasée.

Après avoir modifié la taxonomie, redémarrer puis utiliser « Réappliquer la taxonomie » dans Sources.
Dans la taxonomie, `migrat*` reconnaît tous les mots qui commencent ainsi ; sans étoile, le mot entier
(et son pluriel simple) est exigé. Les accents sont ignorés.

## Rapports

L'onglet Rapports génère un document par thème : chiffres sourcés, schéma des causes, pistes numériques,
documents collectés et observations personnelles. Export en PDF, en Markdown ou en consigne pour une IA.
Les analyses rédigées sont dans `donnees/rapports.json` (11 thèmes sur 30) ; un test vérifie que chaque
chiffre renvoie à une source. Les autres thèmes affichent seulement les documents collectés.
Chaque rapport a son lien, par exemple `#rapport-eau`.

## Réglages (variables d'environnement)

| Variable | Défaut | Rôle |
|---|---|---|
| `VEILLE_DB` | `data/veille.db` | Fichier SQLite |
| `VEILLE_INTERVALLE_MIN` | `60` | Minutes entre deux relevés, `0` pour désactiver |
| `VEILLE_HOTES` | `localhost,127.0.0.1,testserver` | Noms d'hôte acceptés |

## Limites

- Application prévue pour une seule personne, en local : **il n'y a pas de connexion**. Ajouter une
  authentification avant toute mise en ligne.
- Seuls le titre, le lien et un extrait de 320 caractères sont conservés, pas les articles entiers.
- Un flux ne donne que ses derniers articles : l'historique se constitue à partir du premier lancement.
- La taxonomie est à enrichir avec l'usage : environ une étude sur dix reste sans thème reconnu.

## Tests et démo

    pip install pytest && python -m pytest
    python -m demo.construire        # produit demo/index.html, sans serveur
