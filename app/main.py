"""API et interface. Lancement : uvicorn app.main:app"""
import asyncio
import csv
import io
import logging
import os
import uuid
from contextlib import asynccontextmanager
from datetime import date as Jour
from pathlib import Path

from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import base, collecte
from .classement import TAXONOMIE

INTERVALLE = int(os.environ.get("VEILLE_INTERVALLE_MIN", "60"))
HOTES = os.environ.get("VEILLE_HOTES", "localhost,127.0.0.1,testserver").split(",")


async def _boucle():
    while True:
        try:
            await collecte.relever_tout()
        except Exception:
            logging.exception("Relevé interrompu, nouvel essai au prochain passage")
        await asyncio.sleep(INTERVALLE * 60)


@asynccontextmanager
async def cycle(_):
    base.initialiser()
    tache = asyncio.create_task(_boucle()) if INTERVALLE > 0 else None
    yield
    if tache:
        tache.cancel()


app = FastAPI(title="Veille Mayotte", lifespan=cycle)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=HOTES)


class Modif(BaseModel):
    favori: bool | None = None
    lu: bool | None = None
    note: str | None = Field(None, max_length=5000)
    axe: str | None = None
    theme: str | None = None


class NouvelArticle(BaseModel):
    url: str = Field(max_length=2000)
    titre: str = Field(min_length=3, max_length=400)
    resume: str = Field("", max_length=1000)
    date: Jour | None = None


class NouvelleSource(BaseModel):
    nom: str = Field(min_length=2, max_length=100)
    url: str = Field(max_length=2000)
    famille: str = Field("Mes sources", max_length=60)
    local: bool = False


class EtatSource(BaseModel):
    actif: bool


@app.get("/api/etat")
def etat(jours: int | None = None, q: str = ""):
    with base.connexion() as c:
        return base.etat(c, jours=jours, q=q)


@app.post("/api/relever")
async def relever():
    return await collecte.relever_tout()


@app.post("/api/reclasser")
def reclasser():
    with base.connexion() as c:
        return {"reclasses": base.reclasser(c)}


@app.patch("/api/articles/{ident}")
def modifier(ident: int, m: Modif):
    v = m.model_dump(exclude_none=True)
    if "axe" in v or "theme" in v:
        if v.get("theme") not in TAXONOMIE.get(v.get("axe"), {}).get("themes", {}):
            raise HTTPException(422, "Axe ou thème inconnu")
        v |= {"corrige": 1, "confiance": 1, "secondaires": "[]", "indices": "[]"}
    if not v:
        raise HTTPException(422, "Rien à modifier")
    with base.connexion() as c:  # les noms de colonnes viennent du modèle, jamais du client
        n = c.execute(f"UPDATE articles SET {','.join(k + '=?' for k in v)} WHERE id=?", (*v.values(), ident)).rowcount
    if not n:
        raise HTTPException(404, "Article introuvable")
    return {"ok": True}


@app.post("/api/articles", status_code=201)
def ajouter(a: NouvelArticle):
    try:
        base.url_canonique(a.url)
    except ValueError as e:
        raise HTTPException(422, str(e))
    d = a.model_dump()
    d["date"] = f"{a.date}T00:00:00+00:00" if a.date else None
    with base.connexion() as c:
        if not base.inserer(c, "insee" if "insee.fr/" in a.url else "manuel", d):
            raise HTTPException(409, "Ce document est déjà dans la base")
    return {"ok": True}


@app.post("/api/sources", status_code=201)
def ajouter_source(s: NouvelleSource):
    try:
        url = base.url_canonique(s.url)
    except ValueError as e:
        raise HTTPException(422, str(e))
    with base.connexion() as c:
        if c.execute("SELECT 1 FROM sources WHERE url=?", (url,)).fetchone():
            raise HTTPException(409, "Cette source existe déjà")
        c.execute("INSERT INTO sources(id,nom,type,url,famille,local,actif,note) VALUES(?,?,'rss',?,?,?,1,'')",
                  (uuid.uuid4().hex[:8], s.nom, url, s.famille, s.local))
    return {"ok": True}


@app.patch("/api/sources/{ident}")
def activer(ident: str, e: EtatSource):
    with base.connexion() as c:
        if not c.execute("UPDATE sources SET actif=? WHERE id=?", (e.actif, ident)).rowcount:
            raise HTTPException(404, "Source introuvable")
    return {"ok": True}


@app.get("/api/export.csv")
def exporter(jours: int | None = None, q: str = ""):
    # Une cellule qui commence par = + - @ serait exécutée comme formule par un tableur.
    sur = lambda v: "'" + v if isinstance(v, str) and v[:1] in tuple("=+-@\t\r") else v
    colonnes = ["date", "titre", "source", "auteurs", "axe", "theme", "favori", "note", "url"]
    f = io.StringIO()
    w = csv.writer(f, delimiter=";")
    w.writerow(colonnes)
    with base.connexion() as c:
        for a in base.lire(c, jours, q, limite=100000):
            w.writerow([sur(a[k]) for k in colonnes])
    return Response("\ufeff" + f.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": "attachment; filename=veille-mayotte.csv"})


@app.get("/", include_in_schema=False)
def accueil():
    return FileResponse(Path(__file__).parent.parent / "web" / "index.html")
