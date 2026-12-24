"""Produit demo/index.html : l'interface avec l'instantané, sans serveur.
Usage : python -m demo.construire"""
import os
import tempfile
from pathlib import Path

os.environ["VEILLE_DB"] = str(Path(tempfile.mkdtemp()) / "demo.db")
from app import base, classement, statique  # noqa: E402
from demo.instantane import ARTICLES  # noqa: E402

base.initialiser()
with base.connexion() as c:
    for s, d, cat, titre, url, resume in ARTICLES:
        assert base.inserer(c, s, {"titre": titre, "url": url, "resume": resume, "categories": cat, "date": d and d + ":00+00:00"}), titre
    lignes = base.lire(c)
    for i, d in classement.grouper(lignes).items():
        c.execute("UPDATE articles SET dossier=? WHERE id=?", (d, i))
    donnees = base.etat(c)
donnees["releve"] = "2026-12-24T12:18:00+00:00"
statique.ecrire_page(donnees, Path("web/index.html"), Path("demo/index.html"))
if __name__ == "__main__":
    par = {}
    for a in donnees["articles"]:
        print(f"{a['axe'] or '??':12}{a['theme'] or '':15}{a['confiance']:<5}{a['titre'][:70]} {a['indices']} +{a['secondaires']}")
        par.setdefault(a["dossier"], []).append(a["titre"][:60])
    print(*[v for v in par.values() if 1 < len(v) < 20], sep="\n")
