"""Lecture prudente d'adresses données par les utilisateurs."""
import ipaddress
import re
import socket
from urllib.parse import urljoin, urlsplit

import httpx

from app.base import url_canonique
from app.collecte import ENTETES, lire_flux, texte

MAXI = 3_000_000


class Illisible(Exception):
    pass


def verifier_hote(url: str):
    """Refuse les adresses internes : l'application ne doit pas servir de relais vers un réseau privé."""
    p = urlsplit(url)
    if p.scheme not in ("http", "https") or not p.hostname or p.port not in (None, 80, 443):
        raise Illisible("Cette adresse n'est pas un lien web ordinaire.")
    try:
        ips = {i[4][0] for i in socket.getaddrinfo(p.hostname, None)}
    except OSError:
        raise Illisible("Ce site n'existe pas ou ne répond pas. Vérifie le lien.")
    if not ips or any(not ipaddress.ip_address(i.split("%")[0]).is_global for i in ips):
        raise Illisible("Cette adresse n'est pas accessible.")


def telecharger(url: str, client: httpx.Client | None = None) -> tuple[str, bytes]:
    propre = client or httpx.Client(headers=ENTETES, timeout=15)
    try:
        for _ in range(5):
            verifier_hote(url)
            with propre.stream("GET", url) as r:
                if r.is_redirect:
                    url = urljoin(url, r.headers.get("location", ""))
                    continue
                if r.status_code >= 400:
                    raise Illisible(f"Le site refuse la lecture automatique (réponse {r.status_code}).")
                corps = b""
                for bout in r.iter_bytes():
                    corps += bout
                    if len(corps) > MAXI:
                        raise Illisible("Cette page est trop lourde pour être lue.")
                return url, corps
        raise Illisible("Ce lien renvoie sans cesse vers une autre page.")
    except httpx.HTTPError:
        raise Illisible("Le site ne répond pas pour le moment.")
    finally:
        if client is None:
            propre.close()


def _meta(page: str, *noms: str) -> str:
    for nom in noms:
        for balise in re.findall(r"<meta\b[^>]*>", page, re.I):
            if re.search(rf"""(?:property|name)\s*=\s*["']{re.escape(nom)}["']""", balise, re.I):
                m = re.search(r"""content\s*=\s*(?:"([^"]*)"|'([^']*)')""", balise, re.I)
                if m:
                    return texte(m[1] or m[2] or "")
    return ""


def analyser(url: str, client=None) -> dict:
    """Dit si l'adresse est un flux ou une page, et prépare ce qu'il faut enregistrer."""
    if "://" not in url:
        url = "https://" + url.strip()
    try:
        url = url_canonique(url)
    except ValueError:
        raise Illisible("Ce lien n'est pas complet. Il commence en général par https://")
    finale, corps = telecharger(url, client)
    if re.search(rb"<(rss|feed|rdf:RDF)\b", corps[:2000], re.I):
        articles = lire_flux(corps)
        return {"genre": "flux", "url": finale, "exemples": [a["titre"] for a in articles[:3]], "nombre": len(articles)}
    page = corps.decode("utf-8", "replace")
    m = re.search(r"<title[^>]*>(.*?)</title>", page, re.S | re.I)
    flux = ""
    for balise in re.findall(r"<link\b[^>]*>", page, re.I):
        if re.search(r"application/(rss|atom)\+xml", balise, re.I) and not re.search(r"comment", balise, re.I):
            h = re.search(r"""href\s*=\s*["']([^"']+)""", balise, re.I)
            if h:
                flux = urljoin(finale, h[1].replace("&amp;", "&"))
                break
    date = _meta(page, "article:published_time", "date", "citation_publication_date")
    d = re.match(r"(\d{4})[-/](\d\d)[-/](\d\d)", date)
    return {"genre": "article", "url": url_canonique(finale), "titre": _meta(page, "og:title") or texte(m[1] if m else "", 300),
            "resume": _meta(page, "og:description", "description"), "site": _meta(page, "og:site_name") or urlsplit(finale).hostname,
            "date": "-".join(d.groups()) if d else "", "flux": flux}
