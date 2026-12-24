"""Articles de la veille, enrichis des ajouts et des étiquettes de l'Atelier."""
import hashlib
import json
import re
import time
from pathlib import Path

import httpx

from app.classement import TAXONOMIE, classer, plier

from . import stockage

RACINE = Path(__file__).parent.parent
DEPOT = "https://raw.githubusercontent.com/Miha976/veille-mayotte/main/donnees/"
THEMES = {t: (axe, v["nom"]) for axe, a in TAXONOMIE.items() for t, v in a["themes"].items()}
_classes: dict[str, dict] = {}
_cache = {"quand": 0.0, "articles": []}


def cle(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:20]


def _fichier(nom: str) -> list[dict]:
    p = RACINE / "donnees" / nom
    return json.loads(p.read_text("utf-8")) if p.exists() else []


def rapports() -> list[dict]:
    return _fichier("rapports.json")


def sources_de_base() -> list[dict]:
    """Journaux et HAL : les mêmes sources que le site public, lues ici directement."""
    return [s for s in json.loads((RACINE / "app" / "sources.json").read_text("utf-8")) if s["actif"] and s["type"] != "manuel"]


def noms_sources() -> dict:
    return {s["id"]: s["nom"] for s in json.loads((RACINE / "app" / "sources.json").read_text("utf-8"))}


def publics() -> list[dict]:
    """Archive relevée par GitHub toutes les 3 heures ; à défaut, la copie livrée avec l'application."""
    if time.time() - _cache["quand"] > 600:
        lots = []
        for nom in ("archive.json", "documents.json"):
            try:
                lots += httpx.get(DEPOT + nom, timeout=8).raise_for_status().json()
            except (httpx.HTTPError, ValueError):
                lots += _fichier(nom)
        sources, vus, propres = noms_sources(), set(), []
        for a in lots:
            if a["url"] not in vus:
                vus.add(a["url"])
                k = _classes.get(a["url"]) or _classes.setdefault(a["url"], classer(a["titre"], a["resume"], a["categories"]))
                propres.append({"id": cle(a["url"]), "url": a["url"], "titre": a["titre"], "resume": a["resume"], "date": a["date"],
                                "source": sources.get(a["source"], a["source"]), "theme": k["theme"], "sur": k["confiance"] >= .5, "nature": a.get("nature", ""), "fichier": a.get("fichier", ""), "auteurs": a.get("auteurs", "")})
        _cache.update(quand=time.time(), articles=propres)
    return _cache["articles"]


def tous() -> list[dict]:
    notes = {e["id"]: e for e in stockage.lister("etiquette")}
    ajoutes = stockage.lister("article")
    lectures = {r["id"]: r["court"] for r in stockage.lister("lecture")}
    vus, sortie = set(), []
    for a in ajoutes + publics():
        if a["id"] in vus:
            continue
        vus.add(a["id"])
        n = notes.get(a["id"], {})
        sortie.append({**{k: a.get(k) for k in ("id", "url", "titre", "resume", "date", "source", "theme", "sur", "nature")},
                       "pdf": bool(a.get("fichier")), "auteurs": a.get("auteurs") or "", "lu_ia": a["id"] in lectures, **({"resume": lectures[a["id"]]} if a["id"] in lectures else {}),
                       "ajoute": bool(a.get("ajoute")), "etiquettes": n.get("etiquettes", []),
                       **({"theme": n["theme"], "sur": True} if n.get("theme") else {})})
    return sorted(sortie, key=lambda a: a["date"] or "", reverse=True)


def trouver(ident: str) -> dict | None:
    return stockage.lire("article", ident) or next((a for a in publics() if a["id"] == ident), None)


def preparer(a: dict, source: str, auteur: str = "", ajoute: bool = True) -> dict:
    k = classer(a["titre"], a.get("resume", ""), a.get("categories", ""))
    return {"url": a["url"], "titre": a["titre"], "resume": a.get("resume", ""), "date": a.get("date"), "source": source,
            "theme": k["theme"], "sur": k["confiance"] >= .5, "ajoute": ajoute, "auteur": auteur, "nature": a.get("nature", ""), "fichier": a.get("fichier", ""), "auteurs": a.get("auteurs", "")}


_VIDES = set("les des une est sur par aux que qui son ses pour dans avec mayotte comment pourquoi quoi quel quelle quelles quels sont etre faire peut peux veux fait plus moins ile habitants solution solutions numerique".split())


def paroles(mots: set[str], themes: list[str], limite: int = 8) -> list[str]:
    notes = []
    for t in stockage.lister("temoignage"):
        s = len(mots & {m[:7] for m in re.findall(r"[a-z]{3,}", plier(t["texte"]))}) + (3 if t.get("theme") in themes else 0)
        if s:
            notes.append((s, t["maj"], f"- Témoignage recueilli à {t['commune']}, {t['mois']}, {t['qui'] or 'personne non précisée'} : « {t['texte'][:600]} »"))
    return [x[2] for x in sorted(notes, reverse=True)[:limite]]


def signature(a: dict) -> str:
    noms = [n for n in (a.get("auteurs") or "").split(", ") if n]
    return "" if not noms or not est_etude(a) else noms[0] + (" et al., " if len(noms) > 2 else f" et {noms[1]}, " if len(noms) == 2 else ", ")


def est_etude(a: dict) -> bool:
    return bool(re.match(r"HAL|Insee|Ajouts manuels", a["source"] or ""))


def dossier(question: str, theme: str | None = None, limite: int = 18) -> str:
    """Rassemble ce que l'IA doit lire : analyses rédigées et articles les plus proches."""
    themes = [theme] if theme else [t for t in {classer(question)["theme"]} if t]
    mots = {m[:7] for m in re.findall(r"[a-z]{3,}", plier(question)) if m not in _VIDES}
    notes = []
    for a in tous():
        def racines(x):
            return {m[:7] for m in re.findall(r"[a-z]{3,}", plier(x))}
        s = 2 * len(mots & racines(a["titre"] + " " + " ".join(a["etiquettes"]))) + len(mots & racines(a["resume"] or "")) + (3 if a["theme"] in themes else 0)
        if s >= 2:
            notes.append((s, a["date"] or "", a))
    notes.sort(key=lambda x: x[:2], reverse=True)
    bouts = []
    for r in rapports():
        if r["theme"] in themes:
            src = r["sources"]
            bouts.append(f"ANALYSE DU SITE, thème {THEMES[r['theme']][1]} : {r['probleme']}. {r['constat']}\nChiffres :\n"
                         + "\n".join(f"- {c['v']} {c['t']} [{src[c['s'] - 1]['t']}]({src[c['s'] - 1]['u']})" for c in r["chiffres"])
                         + "\nPistes déjà proposées : " + " ; ".join(f"{s['nom']} ({s['principe']})" for s in r["solutions"])
                         + f"\nLimite : {r['limite']}")
    # Presse et études à parts égales ; si l'une manque, l'autre prend la place.
    etudes = [n for n in notes if est_etude(n[2])]
    presse = [n for n in notes if not est_etude(n[2])]
    moitie = limite // 2
    ne = min(len(etudes), max(moitie, limite - len(presse)))
    choix = presse[:limite - ne] + etudes[:ne]
    if choix:
        bouts.append("ARTICLES ET ÉTUDES :\n" + "\n".join(
            f"- [{a['titre']}]({a['url']}), {signature(a)}{a['source']}, {a.get('nature') or ''} {(a['date'] or 'sans date')[:10]}. {(a['resume'] or '')[:700]}" for _, _, a in choix))
    dits = paroles(mots, themes)
    if dits:
        bouts.append("PAROLES D'HABITANTS, notées par les utilisateurs (des vécus, pas des statistiques) :\n" + "\n".join(dits))
    return "\n\n".join(bouts) or "(Le site n'a aucun document sur ce sujet.)"
