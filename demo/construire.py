"""Produit demo/index.html : l'interface avec l'instantané, sans serveur.
Usage : python -m demo.construire"""
import json
import os
import tempfile
from pathlib import Path

os.environ["VEILLE_DB"] = str(Path(tempfile.mkdtemp()) / "demo.db")
from app import base, classement  # noqa: E402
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
js = json.dumps(donnees, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
page = (Path("web/index.html")).read_text("utf-8")
marque = "<!--DONNEES-->"
assert marque in page
Path("demo/index.html").write_text(page.replace(marque, f"<script>window.DEMO={js}</script>"), "utf-8")
if __name__ == "__main__":
    par = {}
    for a in donnees["articles"]:
        print(f"{a['axe'] or '??':12}{a['theme'] or '':15}{a['confiance']:<5}{a['titre'][:70]} {a['indices']} +{a['secondaires']}")
        par.setdefault(a["dossier"], []).append(a["titre"][:60])
    print(*[v for v in par.values() if 1 < len(v) < 20], sep="\n")
