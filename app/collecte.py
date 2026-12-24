"""Relevé des flux RSS/Atom et de l'API HAL."""
import asyncio
import calendar
import html
import re
from datetime import datetime, timezone

import feedparser
import httpx

from . import base
from .classement import plier

ENTETES = {"User-Agent": "VeilleMayotte/1.0 (agregateur personnel de recherche)"}
TAILLE_MAX = 8_000_000


def texte(brut: str, maxi: int = 320) -> str:
    t = re.sub(r"<(script|style).*?</\1>", " ", brut or "", flags=re.S | re.I)
    t = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t))).strip()
    t = re.sub(r"\s*L’article .{0,300} est apparu en premier sur .*$", "", t)
    return t if len(t) <= maxi else t[:maxi].rsplit(" ", 1)[0] + "…"


def lire_flux(contenu: bytes) -> list[dict]:
    f = feedparser.parse(contenu)
    if f.bozo and not f.entries:
        raise ValueError("La réponse n'est pas un flux RSS ou Atom lisible")
    sortie = []
    for e in f.entries:
        quand = e.get("published_parsed") or e.get("updated_parsed")
        sortie.append({
            "url": e.get("link", ""), "titre": texte(e.get("title", ""), 400), "resume": texte(e.get("summary", "")),
            "categories": ", ".join(t.get("term") or "" for t in e.get("tags", [])),
            "auteurs": e.get("author", ""),
            "date": datetime.fromtimestamp(calendar.timegm(quand), timezone.utc).isoformat() if quand else None})
    return sortie


def lire_hal(donnees: dict) -> list[dict]:
    un = lambda v: (v[0] if v else "") if isinstance(v, list) else (v or "")
    sortie = []
    for d in donnees["response"]["docs"]:
        j = d.get("producedDate_s") or ""
        # HAL donne parfois seulement l'année ou le mois.
        j = j + "-01-01"[3 * (j.count("-")):] if re.fullmatch(r"\d{4}(-\d\d){0,2}", j) else None
        sortie.append({"url": d.get("uri_s", ""), "titre": texte(un(d.get("title_s")), 400),
                       "resume": texte(un(d.get("abstract_s"))), "auteurs": ", ".join(d.get("authFullName_s") or []),
                       "categories": "", "date": j and j + "T00:00:00+00:00"})
    return sortie


LOCAL = r"mayotte|mahorais|maore|kibushi"
HAL = "https://api.archives-ouvertes.fr/search/"
HAL_PAGE, HAL_MAXI = 500, 6000


async def hal_complet(client: httpx.AsyncClient | None = None, pause: float = 1) -> tuple[list[dict], int]:
    """Toutes les publications HAL dont le titre parle de Mayotte, sans limite de date.

    Lu page par page, avec une pause entre deux demandes. Lève une erreur si une page manque :
    mieux vaut garder l'ancienne archive qu'en écrire une incomplète.
    """
    propre = client or httpx.AsyncClient(headers=ENTETES, timeout=40, follow_redirects=True)
    vus, debut, total = {}, 0, None
    try:
        while total is None or debut < min(total, HAL_MAXI):
            if debut:
                await asyncio.sleep(pause)
            r = await propre.get(HAL, params={"q": "title_t:(Mayotte OR mahorais OR mahoraise OR shimaore OR kibushi)", "sort": "docid asc",
                                              "rows": HAL_PAGE, "start": debut, "wt": "json",
                                              "fl": "title_s,uri_s,abstract_s,producedDate_s,authFullName_s"})
            r.raise_for_status()
            d = r.json()
            total = d["response"]["numFound"]
            if not d["response"]["docs"] and debut < total:
                raise ValueError("HAL a renvoyé une page vide")
            for a in lire_hal(d):
                if re.search(LOCAL, plier(a["titre"] + " " + a["resume"])):
                    vus[a["url"]] = a
            debut += HAL_PAGE
    finally:
        if client is None:
            await propre.aclose()
    return list(vus.values()), total


async def _relever(client: httpx.AsyncClient, s: dict) -> dict:
    entetes = {}
    if s["etag"]:
        entetes["If-None-Match"] = s["etag"]
    if s["modifie"]:
        entetes["If-Modified-Since"] = s["modifie"]
    try:
        r = await client.get(s["url"], headers=entetes)
        if r.status_code == 304:
            return {"s": s, "articles": [], "etag": s["etag"], "modifie": s["modifie"]}
        r.raise_for_status()
        if len(r.content) > TAILLE_MAX:
            raise ValueError("Flux trop volumineux")
        articles = lire_hal(r.json()) if s["type"] == "hal" else lire_flux(r.content)
        if not s["local"]:  # source généraliste : on ne garde que ce qui parle de Mayotte
            articles = [a for a in articles if re.search(LOCAL, plier(a["titre"] + " " + a["resume"]))]
        return {"s": s, "articles": articles, "etag": r.headers.get("etag"), "modifie": r.headers.get("last-modified")}
    except httpx.HTTPStatusError as e:
        return {"s": s, "erreur": f"Le site répond {e.response.status_code}"}
    except httpx.HTTPError as e:
        return {"s": s, "erreur": f"Site injoignable ({type(e).__name__})"}
    except (ValueError, KeyError, TypeError) as e:
        return {"s": s, "erreur": str(e)[:200]}


_verrou = asyncio.Lock()


async def relever_tout(client: httpx.AsyncClient | None = None) -> dict:
    """Une source en panne n'empêche jamais les autres d'être relevées."""
    async with _verrou:
        with base.connexion() as c:
            sources = [dict(r) for r in c.execute("SELECT * FROM sources WHERE actif=1 AND type<>'manuel'")]
        propre = client or httpx.AsyncClient(headers=ENTETES, timeout=25, follow_redirects=True)
        try:
            resultats = await asyncio.gather(*(_relever(propre, s) for s in sources))
        finally:
            if client is None:
                await propre.aclose()
        nouveaux, erreurs = 0, {}
        with base.connexion() as c:
            for r in resultats:
                s = r["s"]
                if "erreur" in r:
                    erreurs[s["nom"]] = r["erreur"]
                    c.execute("UPDATE sources SET erreur=? WHERE id=?", (r["erreur"], s["id"]))
                    continue
                nouveaux += sum(base.inserer(c, s["id"], a) for a in r["articles"])
                c.execute("UPDATE sources SET erreur=NULL,releve=?,etag=?,modifie=? WHERE id=?",
                          (base.maintenant(), r["etag"], r["modifie"], s["id"]))
            base.regrouper(c)
        return {"nouveaux": nouveaux, "erreurs": erreurs}
