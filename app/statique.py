"""Version sans serveur, pour GitHub Pages : relève les flux et écrit site/index.html.

    python -m app.statique

L'historique est conservé dans donnees/archive.json, versionné avec le dépôt.
Les documents ajoutés à la main se déclarent dans donnees/documents.json.
"""
import asyncio
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

RACINE = Path(__file__).parent.parent
ARCHIVE = RACINE / "donnees" / "archive.json"
DOCUMENTS = RACINE / "donnees" / "documents.json"
SUIVI_HAL = RACINE / "donnees" / "hal.json"
HAL_JOURS = 7
HAL_VERSION = 2  # à augmenter quand la question posée à HAL ou les champs gardés changent
CHAMPS = ("source", "url", "titre", "resume", "categories", "auteurs", "date", "nature", "fichier")
GARDER_JOURS = 365


def charger(chemin: Path) -> list[dict]:
    return json.loads(chemin.read_text("utf-8")) if chemin.exists() else []


def ecrire_page(donnees: dict, gabarit: Path, sortie: Path):
    # « < » est échappé : un titre de flux ne peut pas fermer la balise <script>.
    js = json.dumps(donnees, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page, marque = gabarit.read_text("utf-8"), "<!--DONNEES-->"
    assert marque in page
    sortie.parent.mkdir(parents=True, exist_ok=True)
    sortie.write_text(page.replace(marque, f"<script>window.DEMO={js}</script>"), "utf-8")


def etudes_completes(client=None) -> tuple[list[dict], str | None]:
    """Relit tout HAL la première fois, puis une fois par semaine."""
    from . import collecte
    suivi = json.loads(SUIVI_HAL.read_text("utf-8")) if SUIVI_HAL.exists() else {}
    maintenant = datetime.now(timezone.utc)
    if suivi.get("version") == HAL_VERSION and maintenant - datetime.fromisoformat(suivi["complet_le"]) < timedelta(days=HAL_JOURS):
        return [], None
    try:
        etudes, total = asyncio.run(collecte.hal_complet(client() if client else None, 0 if client else 1))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        return [], f"Lecture complète impossible ({type(e).__name__}), nouvel essai au prochain relevé"
    SUIVI_HAL.parent.mkdir(exist_ok=True)
    SUIVI_HAL.write_text(json.dumps({"complet_le": maintenant.isoformat(timespec="seconds"), "trouvees": total, "gardees": len(etudes), "version": HAL_VERSION}) + "\n", "utf-8")
    return etudes, None


def generer(client=None, sortie: Path = RACINE / "site" / "index.html", client_hal=None) -> dict:
    from . import base, collecte
    with tempfile.TemporaryDirectory() as tmp:
        base.CHEMIN = Path(tmp) / "statique.db"
        base.initialiser()
        etudes, souci = etudes_completes(client_hal)
        with base.connexion() as c:
            connues = {r["id"] for r in c.execute("SELECT id FROM sources")}
            documents = {d["url"] for d in charger(DOCUMENTS)}
            for a in charger(DOCUMENTS) + charger(ARCHIVE):
                # Une relecture complète remplace les anciennes fiches HAL : corrections et retraits compris.
                if a["source"] in connues and not (etudes and a["source"] == "hal"):
                    base.inserer(c, a["source"], a)
        avant = {a["url"] for a in charger(ARCHIVE)}
        with base.connexion() as c:
            ajoutees = sum(base.inserer(c, "hal", a) and a["url"] not in avant for a in etudes)
        bilan = asyncio.run(collecte.relever_tout(client))
        bilan["nouveaux"] += ajoutees
        if souci:
            bilan["erreurs"]["HAL (historique)"] = souci
        with base.connexion() as c:
            donnees = base.etat(c, limite=8000)
            tout = base.lire(c, limite=100000)
        donnees["releve"], donnees["mode"] = base.maintenant(), "site"
    # Les publications scientifiques anciennes restent ; la presse est gardée un an.
    limite = (datetime.now(timezone.utc) - timedelta(days=GARDER_JOURS)).isoformat()
    garder = [{k: a[k] for k in CHAMPS if a[k] or k not in ("nature", "fichier")} for a in tout if a["url"] not in documents
              and (a["source"] == "hal" or not a["date"] or a["date"] >= limite)]
    garder.sort(key=lambda a: (a["date"] or "", a["url"]))
    ARCHIVE.parent.mkdir(exist_ok=True)
    ARCHIVE.write_text(json.dumps(garder, ensure_ascii=False, indent=1) + "\n", "utf-8")
    ecrire_page(donnees, RACINE / "web" / "index.html", sortie)
    return {**bilan, "total": len(donnees["articles"])}


if __name__ == "__main__":
    b = generer()
    print(f"{b['nouveaux']} nouveaux, {b['total']} publiés")
    for nom, e in b["erreurs"].items():
        # Affiché comme avertissement dans l'onglet Actions.
        print(f"::warning::{nom} : {e}" if os.environ.get("CI") else f"{nom} : {e}")
    if not b["total"]:
        sys.exit("Aucun article : la page n'est pas publiée")
