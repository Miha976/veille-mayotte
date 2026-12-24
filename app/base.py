"""Stockage SQLite."""
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from .classement import TAXONOMIE, classer, grouper, plier

CHEMIN = Path(os.environ.get("VEILLE_DB", Path(__file__).parent.parent / "data" / "veille.db"))
SCHEMA = """
CREATE TABLE IF NOT EXISTS sources(
  id TEXT PRIMARY KEY, nom TEXT NOT NULL, type TEXT NOT NULL, url TEXT NOT NULL, famille TEXT,
  local INTEGER, actif INTEGER, note TEXT, etag TEXT, modifie TEXT, releve TEXT, erreur TEXT);
CREATE TABLE IF NOT EXISTS articles(
  id INTEGER PRIMARY KEY, url TEXT UNIQUE NOT NULL, titre TEXT NOT NULL, resume TEXT DEFAULT '',
  categories TEXT DEFAULT '', auteurs TEXT DEFAULT '', date TEXT, ajoute TEXT NOT NULL,
  source TEXT NOT NULL REFERENCES sources(id), axe TEXT, theme TEXT, secondaires TEXT, indices TEXT,
  confiance REAL, corrige INTEGER DEFAULT 0, dossier INTEGER, favori INTEGER DEFAULT 0,
  lu INTEGER DEFAULT 0, note TEXT DEFAULT '', recherche TEXT, nature TEXT DEFAULT '', fichier TEXT DEFAULT '');
CREATE INDEX IF NOT EXISTS i_date ON articles(date);
"""


def maintenant() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connexion():
    CHEMIN.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(CHEMIN, timeout=15)
    c.row_factory = sqlite3.Row
    try:
        with c:
            yield c
    finally:
        c.close()


def initialiser():
    with connexion() as c:
        c.executescript(SCHEMA)
        presentes = {r[1] for r in c.execute("PRAGMA table_info(articles)")}
        for nom in {"nature", "fichier"} - presentes:  # base créée par une version précédente
            c.execute(f"ALTER TABLE articles ADD COLUMN {nom} TEXT DEFAULT ''")
        for s in json.loads((Path(__file__).parent / "sources.json").read_text("utf-8")):
            c.execute("""INSERT OR IGNORE INTO sources(id,nom,type,url,famille,local,actif,note)
                         VALUES(:id,:nom,:type,:url,:famille,:local,:actif,:note)""", s)


def url_canonique(url: str) -> str:
    """Retire ancres et paramètres de suivi, pour ne pas stocker deux fois un article."""
    p = urlsplit((url or "").strip())
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError("Adresse web invalide")
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
         if not re.match(r"utm_|fbclid$|gclid$|mc_", k)]
    return urlunsplit((p.scheme, p.netloc.lower(), p.path, urlencode(q), ""))


def inserer(c, source: str, a: dict) -> bool:
    try:
        url = url_canonique(a["url"])
    except ValueError:
        return False
    if not a.get("titre"):
        return False
    k = classer(a["titre"], a.get("resume", ""), a.get("categories", ""))
    cur = c.execute(
        """INSERT OR IGNORE INTO articles(url,titre,resume,categories,auteurs,date,ajoute,source,
           axe,theme,secondaires,indices,confiance,recherche,nature,fichier) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (url, a["titre"], a.get("resume", ""), a.get("categories", ""), a.get("auteurs", ""), a.get("date"),
         maintenant(), source, k["axe"], k["theme"], json.dumps(k["secondaires"]), json.dumps(k["indices"]),
         k["confiance"], plier(" ".join([a["titre"], a.get("resume", ""), a.get("categories", ""), a.get("auteurs", "")])), a.get("nature", ""), a.get("fichier", "")))
    return cur.rowcount == 1


def regrouper(c, jours: int = 60):
    limite = (datetime.now(timezone.utc) - timedelta(days=jours)).isoformat()
    lignes = [dict(r) for r in c.execute("SELECT id,titre,resume,date FROM articles WHERE date>=?", (limite,))]
    c.executemany("UPDATE articles SET dossier=? WHERE id=?", [(d, i) for i, d in grouper(lignes).items()])


def reclasser(c) -> int:
    """Réapplique la taxonomie, sans toucher aux corrections manuelles."""
    lignes = c.execute("SELECT id,titre,resume,categories FROM articles WHERE corrige=0").fetchall()
    for r in lignes:
        k = classer(r["titre"], r["resume"], r["categories"])
        c.execute("UPDATE articles SET axe=?,theme=?,secondaires=?,indices=?,confiance=? WHERE id=?",
                  (k["axe"], k["theme"], json.dumps(k["secondaires"]), json.dumps(k["indices"]), k["confiance"], r["id"]))
    return len(lignes)


def lire(c, jours: int | None = None, q: str = "", limite: int = 1500) -> list[dict]:
    ou, p = ["1=1"], []
    if jours:
        ou.append("(date IS NULL OR date>=? OR favori=1)")
        p.append((datetime.now(timezone.utc) - timedelta(days=jours)).isoformat())
    for mot in plier(q).split():
        ou.append("instr(recherche || ' ' || lower(note), ?)>0")
        p.append(mot)
    lignes = c.execute(f"""SELECT id,url,titre,resume,categories,auteurs,date,source,axe,theme,secondaires,indices,
        confiance,corrige,dossier,favori,lu,note,nature,fichier FROM articles WHERE {' AND '.join(ou)}
        ORDER BY date IS NULL, date DESC LIMIT ?""", (*p, limite)).fetchall()
    return [{**dict(r), "secondaires": json.loads(r["secondaires"] or "[]"),
             "indices": json.loads(r["indices"] or "[]")} for r in lignes]


RAPPORTS = Path(__file__).parent.parent / "donnees" / "rapports.json"


def etat(c, **filtres) -> dict:
    return {"rapports": json.loads(RAPPORTS.read_text("utf-8")) if RAPPORTS.exists() else [],
            "articles": lire(c, **filtres), "taxonomie": TAXONOMIE,
            "sources": [dict(r) for r in c.execute(
                """SELECT s.id,s.nom,s.type,s.url,s.famille,s.actif,s.note,s.releve,s.erreur,count(a.id) total
                   FROM sources s LEFT JOIN articles a ON a.source=s.id GROUP BY s.id ORDER BY s.famille,s.nom""")]}
