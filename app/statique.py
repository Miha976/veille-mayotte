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

RACINE = Path(__file__).parent.parent
ARCHIVE = RACINE / "donnees" / "archive.json"
DOCUMENTS = RACINE / "donnees" / "documents.json"
CHAMPS = ("source", "url", "titre", "resume", "categories", "auteurs", "date")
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


def generer(client=None, sortie: Path = RACINE / "site" / "index.html") -> dict:
    from . import base, collecte
    with tempfile.TemporaryDirectory() as tmp:
        base.CHEMIN = Path(tmp) / "statique.db"
        base.initialiser()
        with base.connexion() as c:
            connues = {r["id"] for r in c.execute("SELECT id FROM sources")}
            documents = {d["url"] for d in charger(DOCUMENTS)}
            for a in charger(DOCUMENTS) + charger(ARCHIVE):
                if a["source"] in connues:
                    base.inserer(c, a["source"], a)
        bilan = asyncio.run(collecte.relever_tout(client))
        with base.connexion() as c:
            donnees = base.etat(c, limite=1500)
            tout = base.lire(c, limite=100000)
        donnees["releve"], donnees["mode"] = base.maintenant(), "site"
    # Les publications scientifiques anciennes restent ; la presse est gardée un an.
    limite = (datetime.now(timezone.utc) - timedelta(days=GARDER_JOURS)).isoformat()
    garder = [{k: a[k] for k in CHAMPS} for a in tout if a["url"] not in documents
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
