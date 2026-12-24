"""Stockage de l'Atelier : Postgres en ligne (DATABASE_URL), SQLite en local et dans les tests.

Tout est rangé dans une seule table d'objets JSON. Supprimer met à la corbeille ; seul un témoignage peut être effacé pour de bon.
"""
import json
import os
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

TABLES = [
    """CREATE TABLE IF NOT EXISTS objets(genre TEXT NOT NULL, id TEXT NOT NULL, contenu TEXT NOT NULL,
       maj TEXT NOT NULL, supprime INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(genre, id))""",
    "CREATE TABLE IF NOT EXISTS depenses(mois TEXT PRIMARY KEY, dollars DOUBLE PRECISION NOT NULL)",
    "CREATE TABLE IF NOT EXISTS essais(cle TEXT PRIMARY KEY, nombre INTEGER NOT NULL)",
]
_pret = set()
_verrou = threading.Lock()


class Conflit(Exception):
    """L'objet a changé depuis que la personne l'a ouvert."""


def adresse() -> str:
    return os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or ""


def disponible() -> bool:
    return bool(adresse()) or not os.environ.get("VERCEL")


@contextmanager
def connexion():
    url = adresse()
    if url:
        import psycopg
        c = psycopg.connect(url, connect_timeout=10, prepare_threshold=None)
    else:
        chemin = os.environ.get("ATELIER_DB", "data/atelier.db")
        Path(chemin).parent.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(chemin, timeout=15)
    lancer = (lambda sql, p=(): c.execute(sql.replace("?", "%s"), p)) if url else (lambda sql, p=(): c.execute(sql, p))
    cle = url or os.environ.get("ATELIER_DB", "")
    try:
        if cle not in _pret:
            with _verrou:
                for t in TABLES:
                    lancer(t)
                c.commit()
                _pret.add(cle)
        yield lancer
        c.commit()
    except BaseException:
        c.rollback()
        raise
    finally:
        c.close()


def maintenant() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def nouvel_id() -> str:
    return uuid.uuid4().hex[:12]


def _objet(r) -> dict:
    return {**json.loads(r[1]), "id": r[0], "maj": r[2]}


def lister(genre: str, supprime: bool = False, prefixe: str = "") -> list[dict]:
    with connexion() as sql:
        return [_objet(r) for r in sql(
            "SELECT id,contenu,maj FROM objets WHERE genre=? AND supprime=? AND substr(id,1,?)=? ORDER BY maj DESC",
            (genre, int(supprime), len(prefixe), prefixe)).fetchall()]


def lire(genre: str, ident: str) -> dict | None:
    with connexion() as sql:
        r = sql("SELECT id,contenu,maj FROM objets WHERE genre=? AND id=? AND supprime=0", (genre, ident)).fetchone()
    return _objet(r) if r else None


def ecrire(genre: str, ident: str, contenu: dict, attendu: str | None = None) -> str:
    """Crée ou remplace. Avec `attendu`, refuse si quelqu'un d'autre a modifié entre-temps."""
    maj, texte = maintenant(), json.dumps({k: v for k, v in contenu.items() if k not in ("id", "maj")}, ensure_ascii=False)
    with connexion() as sql:
        if attendu is not None:
            if sql("UPDATE objets SET contenu=?, maj=? WHERE genre=? AND id=? AND maj=? AND supprime=0",
                   (texte, maj, genre, ident, attendu)).rowcount != 1:
                raise Conflit
        else:
            sql("""INSERT INTO objets(genre,id,contenu,maj) VALUES(?,?,?,?)
                   ON CONFLICT(genre,id) DO UPDATE SET contenu=excluded.contenu, maj=excluded.maj, supprime=0""",
                (genre, ident, texte, maj))
    return maj


def ajouter_lot(genre: str, objets: dict[str, dict]) -> int:
    """Ajoute plusieurs objets d'un coup, sans jamais toucher à ceux qui existent déjà."""
    maj, n = maintenant(), 0
    with connexion() as sql:
        for ident, contenu in objets.items():
            n += sql("INSERT INTO objets(genre,id,contenu,maj) VALUES(?,?,?,?) ON CONFLICT(genre,id) DO NOTHING",
                     (genre, ident, json.dumps(contenu, ensure_ascii=False), maj)).rowcount
    return n


def reserver(genre: str, ident: str, avant: str) -> bool:
    """Vrai pour un seul appelant si l'objet n'a pas été touché depuis `avant` : évite deux relevés simultanés."""
    with connexion() as sql:
        return sql("""INSERT INTO objets(genre,id,contenu,maj) VALUES(?,?,'{}',?)
                      ON CONFLICT(genre,id) DO UPDATE SET maj=excluded.maj WHERE objets.maj<?""",
                   (genre, ident, maintenant(), avant)).rowcount == 1


def effacer(genre: str, ident: str) -> bool:
    with connexion() as sql:
        return sql("DELETE FROM objets WHERE genre=? AND id=?", (genre, ident)).rowcount == 1


def corbeille(genre: str, ident: str, supprime: bool) -> bool:
    with connexion() as sql:
        return sql("UPDATE objets SET supprime=? WHERE genre=? AND id=?", (int(supprime), genre, ident)).rowcount == 1


def depense(mois: str, ajout: float = 0) -> float:
    with connexion() as sql:
        if ajout:
            sql("""INSERT INTO depenses(mois,dollars) VALUES(?,?)
                   ON CONFLICT(mois) DO UPDATE SET dollars=depenses.dollars+excluded.dollars""", (mois, ajout))
        r = sql("SELECT dollars FROM depenses WHERE mois=?", (mois,)).fetchone()
    return float(r[0]) if r else 0.0


def essai(cle: str) -> int:
    """Compte une tentative de code et renvoie le total pour cette fenêtre de temps."""
    with connexion() as sql:
        sql("INSERT INTO essais(cle,nombre) VALUES(?,1) ON CONFLICT(cle) DO UPDATE SET nombre=essais.nombre+1", (cle,))
        return sql("SELECT nombre FROM essais WHERE cle=?", (cle,)).fetchone()[0]
