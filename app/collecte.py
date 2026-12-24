"""Relevé des flux RSS/Atom et de l'API HAL."""
import asyncio
import calendar
import html
import re
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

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


LOCAL = r"mayotte|mahorais|maore|kibushi"
HAL = "https://api.archives-ouvertes.fr/search/"
HAL_PAGE, HAL_MAXI = 500, 12000
HAL_QUESTION = "title_t:(Mayotte OR mahorais OR mahoraise OR shimaore OR kibushi) OR keyword_t:Mayotte OR abstract_t:Mayotte"
HAL_CHAMPS = "title_s,uri_s,abstract_s,fr_abstract_s,keyword_s,docType_s,fileMain_s,producedDate_s,authFullName_s"
NATURES = {"ART": "Article", "COMM": "Communication", "COUV": "Chapitre de livre", "OUV": "Livre", "DOUV": "Ouvrage collectif", "THESE": "Thèse",
           "HDR": "Habilitation", "MEM": "Mémoire", "REPORT": "Rapport", "POSTER": "Poster", "UNDEFINED": "Prépublication", "LECTURE": "Cours"}
HAL_EXCLUS = {"IMG", "VIDEO", "SON"}


def _parle_de_mayotte(titre: str, mots: str, resumes: list[str]) -> bool:
    """Le titre ou les mots-clés suffisent ; sinon il faut au moins deux mentions dans le résumé."""
    return bool(re.search(LOCAL, plier(titre + " " + mots))) or any(len(re.findall(LOCAL, plier(r))) >= 2 for r in resumes)


def lire_hal(donnees: dict) -> list[dict]:
    un = lambda v: (v[0] if v else "") if isinstance(v, list) else (v or "")
    sortie = []
    for d in donnees["response"]["docs"]:
        titre, resume, mots = un(d.get("title_s")), un(d.get("fr_abstract_s")) or un(d.get("abstract_s")), ", ".join(d.get("keyword_s") or [])
        if d.get("docType_s") in HAL_EXCLUS or not _parle_de_mayotte(titre, mots, d.get("abstract_s") or [resume]):
            continue
        j = d.get("producedDate_s") or ""
        # HAL donne parfois seulement l'année ou le mois.
        j = j + "-01-01"[3 * (j.count("-")):] if re.fullmatch(r"\d{4}(-\d\d){0,2}", j) else None
        fichier = d.get("fileMain_s") or ""
        sortie.append({"url": d.get("uri_s", ""), "titre": texte(titre, 400),
                       # Sans résumé, les mots-clés donnent au moins le sujet.
                       "resume": texte(resume) or (texte("Mots-clés : " + mots, 220) if mots else ""),
                       "auteurs": ", ".join(d.get("authFullName_s") or []), "categories": texte(mots, 160),
                       "nature": NATURES.get(d.get("docType_s"), ""), "fichier": fichier if fichier.startswith("https://") else "",
                       "date": j and j + "T00:00:00+00:00"})
    return sortie


def lire_page(contenu: bytes, url: str) -> list[dict]:
    """Actualités d'une page sans flux : les liens du même site dont le texte ressemble à un titre."""
    page = re.sub(r"<(script|style|nav|header|footer)\b.*?</\1>", " ", contenu.decode("utf-8", "replace"), flags=re.S | re.I)
    hote, retenus = urlsplit(url).netloc, {}
    liens = list(re.finditer(r"""<a\b[^>]*?href\s*=\s*["']([^"'#]+)["'][^>]*>(.*?)</a>""", page, re.S | re.I))
    for m in liens:
        cible, titre = urljoin(url, html.unescape(m[1])), texte(m[2], 300)
        if urlsplit(cible).netloc == hote and len(titre) >= 25 and " " in titre and cible != url and cible not in retenus:
            retenus[cible] = (m, titre)

    def date_dans(z: str) -> str | None:
        d = re.search(r"\b(\d\d)/(\d\d)/(20\d\d)\b", re.sub(r"<[^>]+>", " ", z))
        try:
            return datetime(int(d[3]), int(d[2]), int(d[1]), tzinfo=timezone.utc).isoformat() if d else None
        except ValueError:
            return None

    # Une page place toujours ses dates du même côté du titre : on le déduit du premier, pour ne pas prendre celle du voisin.
    suite = list(retenus.values())
    avant = bool(suite) and date_dans(page[max(0, suite[0][0].start() - 300):suite[0][0].start()]) is not None
    vus = {}
    for n, (cible, (m, titre)) in enumerate(retenus.items()):
        debut = suite[n - 1][0].end() if n else max(0, m.start() - 300)
        fin = suite[n + 1][0].start() if n + 1 < len(suite) else m.end() + 600
        quand = date_dans(m[0]) or date_dans(page[debut:m.start()] if avant else page[m.end():fin])
        vus[cible] = {"url": cible, "titre": re.sub(r"^\d\d/\d\d/20\d\d\s*", "", titre), "resume": "", "categories": "", "auteurs": "", "date": quand}
    if not vus:
        raise ValueError("Aucune actualité reconnue sur cette page")
    return list(vus.values())[:40]


def robots_permet(robots: str, url: str) -> bool:
    r = RobotFileParser()
    r.parse(robots.splitlines())
    return r.can_fetch(ENTETES["User-Agent"], url)


async def hal_complet(client: httpx.AsyncClient | None = None, pause: float = 1) -> tuple[list[dict], int]:
    """Toutes les publications HAL qui portent sur Mayotte, sans limite de date.

    Lu page par page, avec une pause entre deux demandes. Lève une erreur si une page manque :
    mieux vaut garder l'ancienne archive qu'en écrire une incomplète.
    """
    propre = client or httpx.AsyncClient(headers=ENTETES, timeout=40, follow_redirects=True)
    vus, debut, total = {}, 0, None
    try:
        while total is None or debut < min(total, HAL_MAXI):
            if debut:
                await asyncio.sleep(pause)
            r = await propre.get(HAL, params={"q": HAL_QUESTION, "sort": "docid asc",
                                              "rows": HAL_PAGE, "start": debut, "wt": "json",
                                              "fl": HAL_CHAMPS})
            r.raise_for_status()
            d = r.json()
            total = d["response"]["numFound"]
            if not d["response"]["docs"] and debut < total:
                raise ValueError("HAL a renvoyé une page vide")
            for a in lire_hal(d):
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
        if s["type"] == "page":  # une page n'est pas un flux : on suit les consignes du site pour les robots
            p = urlsplit(s["url"])
            rob = await client.get(f"{p.scheme}://{p.netloc}/robots.txt")
            if rob.status_code < 400 and not robots_permet(rob.text, s["url"]):
                raise ValueError("Le site demande aux robots de ne pas lire cette page")
        r = await client.get(s["url"], headers=entetes)
        if r.status_code == 304:
            return {"s": s, "articles": [], "etag": s["etag"], "modifie": s["modifie"]}
        r.raise_for_status()
        if len(r.content) > TAILLE_MAX:
            raise ValueError("Flux trop volumineux")
        articles = lire_hal(r.json()) if s["type"] == "hal" else lire_page(r.content, s["url"]) if s["type"] == "page" else lire_flux(r.content)
        if not s["local"] and s["type"] != "hal":  # source généraliste : on ne garde que ce qui parle de Mayotte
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
