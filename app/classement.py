"""Organisation automatique : classement par axe/thème et regroupement en dossiers.

Volontairement explicable : chaque classement conserve les mots qui l'ont produit,
et la taxonomie se modifie dans taxonomie.json sans toucher au code.
"""
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

TAXONOMIE = json.loads((Path(__file__).parent / "taxonomie.json").read_text("utf-8"))
POIDS = {"titre": 3, "categories": 2, "resume": 1}
SEUIL_DOSSIER = 0.24
FENETRE_JOURS = 4


def plier(texte: str) -> str:
    """Minuscules, sans accents, apostrophes et espaces normalisés."""
    t = unicodedata.normalize("NFKD", (texte or "").replace("œ", "oe").replace("’", "'"))
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    return re.sub(r"\s+", " ", t)


def _motif(mot: str) -> re.Pattern:
    corps = re.escape(plier(mot.rstrip("*")))
    return re.compile(r"(?<![a-z0-9])" + corps + ("" if mot.endswith("*") else r"[sx]?(?![a-z0-9])"))


_MOTIFS = [(axe, theme, mot.rstrip("*"), _motif(mot))
           for axe, a in TAXONOMIE.items()
           for theme, t in a["themes"].items() for mot in t["mots"]]


def classer(titre: str, resume: str = "", categories: str = "") -> dict:
    champs = {"titre": plier(titre), "categories": plier(categories), "resume": plier(resume)}
    themes, indices = Counter(), defaultdict(list)
    for axe, theme, mot, motif in _MOTIFS:
        points = sum(POIDS[c] for c, texte in champs.items() if motif.search(texte))
        if points:
            themes[(axe, theme)] += points
            indices[(axe, theme)].append(mot)
    if not themes:
        return {"axe": None, "theme": None, "secondaires": [], "indices": [], "confiance": 0}
    axes = Counter()
    for (axe, _), points in themes.items():
        axes[axe] += points
    # À égalité d'axes, le thème le plus net l'emporte.
    meilleur = {axe: max(p for (a, _), p in themes.items() if a == axe) for axe in axes}
    axe = max(axes, key=lambda a: (axes[a], meilleur[a]))
    theme = max((k for k in themes if k[0] == axe), key=lambda k: themes[k])
    return {
        "axe": axe, "theme": theme[1],
        "secondaires": [a for a, p in axes.most_common() if a != axe and p >= 3 and p >= axes[axe] / 2],
        "indices": indices[theme],
        "confiance": round(axes[axe] / sum(axes.values()), 2),
    }


_VIDES = set("""les des une est sur par aux que qui son ses ces mais lui nos vos ans fin pas chaque peu avait crise mille millions euros mayotte mahorais mahoraise mahoraises apres avant cette dans pour avec sans leur leurs plus
tout tous toute toutes entre depuis comme etre sont elle elles ileur comment quand trois deux dune dont
decembre janvier annee annees jour jours face vers selon chez pres encore toujours nouveau nouvelle
local locale locaux habitants societe actualites lance ligne faire fait""".split())


def _jetons(texte: str) -> list[str]:
    return [m[:7] for m in re.findall(r"[a-z]{3,}", plier(texte)) if m not in _VIDES]


def grouper(articles: list[dict]) -> dict[int, int]:
    """Rapproche les articles sur un même sujet (TF-IDF + cosinus, fenêtre glissante).

    Renvoie {id_article: id_dossier}. Un article n'est comparé qu'aux centres des
    dossiers, ce qui évite les regroupements en chaîne.
    """
    dates = [a for a in articles if a.get("date")]
    dates.sort(key=lambda a: (a["date"], a["id"]))
    comptes = {a["id"]: Counter(_jetons(a["titre"]) * 2 + _jetons(a["resume"])) for a in dates}
    df = Counter(j for c in comptes.values() for j in c)
    n = len(dates)

    def norme(v):
        d = math.sqrt(sum(x * x for x in v.values())) or 1
        return {k: x / d for k, x in v.items()}

    dossiers, resultat = [], {}
    for a in dates:
        v = norme({j: (1 + math.log(c)) * math.log((n + 1) / df[j]) for j, c in comptes[a["id"]].items()})
        quand = datetime.fromisoformat(a["date"])
        dossiers = [d for d in dossiers if (quand - d["vu"]).total_seconds() <= FENETRE_JOURS * 86400]
        choix, score = None, SEUIL_DOSSIER
        for d in dossiers:
            s = sum(x * d["centre"].get(j, 0) for j, x in v.items())
            if s >= score:
                choix, score = d, s
        if choix is None:
            choix = {"id": a["id"], "somme": Counter(), "vu": quand}
            dossiers.append(choix)
        for j, x in v.items():
            choix["somme"][j] += x
        choix["centre"], choix["vu"] = norme(choix["somme"]), quand
        resultat[a["id"]] = choix["id"]
    return resultat
