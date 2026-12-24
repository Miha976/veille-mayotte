import asyncio
import os
import tempfile
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime

os.environ["VEILLE_DB"] = tempfile.mkdtemp() + "/t.db"
os.environ["VEILLE_INTERVALLE_MIN"] = "0"

import httpx
import pytest
from fastapi.testclient import TestClient

from app import base, collecte
from app.classement import classer, grouper
from app.main import app


@pytest.fixture
def client():
    base.CHEMIN.unlink(missing_ok=True)
    with TestClient(app) as c:
        yield c


def rss(*items):
    d = format_datetime(datetime.now(timezone.utc) - timedelta(hours=2))
    corps = "".join(f"<item><title>{t}</title><link>{u}</link><pubDate>{d}</pubDate><description>{r}</description></item>" for t, u, r in items)
    return f'<?xml version="1.0" encoding="UTF-8"?><rss version="2.0"><channel><title>x</title>{corps}</channel></rss>'.encode()


def relever(reponses):
    def rep(req):
        r = reponses.get(req.url.host)
        return r if r else httpx.Response(503)
    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(rep)) as c:
            return await collecte.relever_tout(c)
    return asyncio.run(go())


def test_classement_explicable():
    k = classer("Le taux de chômage recule", "L'emploi progresse")
    assert (k["axe"], k["theme"]) == ("economie", "emploi") and "chomage" in k["indices"]
    assert classer("Bonne année à tous")["axe"] is None
    assert classer("Le bateau arrive")["theme"] != "eau"


def test_regroupement():
    d = "2026-12-22T08:00:00+00:00"
    a = [{"id": i, "titre": t, "resume": "", "date": d} for i, t in enumerate([
        "Le Parc marin redoute un blanchissement du corail", "Risque de blanchissement du corail, alerte du Parc marin",
        "Le stade de Cavani ferme", "Record de consommation électrique"])]
    g = grouper(a)
    assert g[0] == g[1] and len(set(g.values())) == 3


def test_releve_doublons_panne_filtre(client):
    flux = {"lejournaldemayotte.yt": httpx.Response(200, content=rss(
                ("Crise de l'eau", "https://a.yt/1?utm_source=rss", "&lt;p&gt;Pénurie &lt;b&gt;d'eau&lt;/b&gt;&lt;/p&gt;"),
                ("Piège", "javascript:alert(1)", ""))),
            "api.archives-ouvertes.fr": httpx.Response(200, json={"response": {"docs": [
                {"title_s": ["Langues à Mayotte"], "uri_s": "https://hal.science/hal-1", "producedDate_s": "2021", "authFullName_s": ["A. B"]},
                {"title_s": ["Hors sujet"], "uri_s": "https://hal.science/hal-2", "producedDate_s": "2021-05"}]}})}
    r = relever(flux)
    assert r["nouveaux"] == 2 and "Mayotte Hebdo" in r["erreurs"]
    assert relever(flux)["nouveaux"] == 0
    arts = {a["url"]: a for a in client.get("/api/etat").json()["articles"]}
    assert set(arts) == {"https://a.yt/1", "https://hal.science/hal-1"}
    assert arts["https://a.yt/1"]["resume"] == "Pénurie d'eau"
    assert arts["https://hal.science/hal-1"]["date"].startswith("2021-01-01")


def test_correction_conservee_et_recherche(client):
    assert client.post("/api/articles", json={"titre": "=Étude sur l'emploi", "url": "https://x.fr/e", "date": "2026-01-02"}).status_code == 201
    assert client.post("/api/articles", json={"titre": "Doublon", "url": "https://x.fr/e#a"}).status_code == 409
    assert client.post("/api/articles", json={"titre": "Mauvais", "url": "javascript:1"}).status_code == 422
    a = client.get("/api/etat", params={"q": "etude"}).json()["articles"][0]
    assert client.patch(f"/api/articles/{a['id']}", json={"axe": "demographie", "theme": "eau"}).status_code == 422
    assert client.patch(f"/api/articles/{a['id']}", json={"axe": "sociologie", "theme": "education", "note": "à lire"}).status_code == 200
    client.post("/api/reclasser")
    b = client.get("/api/etat").json()["articles"][0]
    assert b["axe"] == "sociologie" and b["note"] == "à lire"
    assert "'=Étude" in client.get("/api/export.csv").text


def test_sources_et_page(client):
    s = {"nom": "Test", "url": "https://t.fr/feed"}
    assert client.post("/api/sources", json=s).status_code == 201
    assert client.post("/api/sources", json=s).status_code == 409
    assert client.patch("/api/sources/gnews", json={"actif": True}).status_code == 200
    assert "Veille Mayotte" in client.get("/").text
    assert client.get("/", headers={"host": "pirate.example"}).status_code == 400


def test_page_statique(tmp_path, monkeypatch):
    from app import statique
    monkeypatch.setattr(base, "CHEMIN", base.CHEMIN)
    monkeypatch.setattr(statique, "ARCHIVE", tmp_path / "d" / "archive.json")
    monkeypatch.setattr(statique, "SUIVI_HAL", tmp_path / "d" / "hal.json")
    hal = lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda q: httpx.Response(503)))
    def go(ok):
        def rep(req):
            if ok and req.url.host == "www.linfokwezi.fr":
                return httpx.Response(200, content=rss(("Eau &lt;/script&gt;&lt;script&gt;", "https://k.fr/1", "")))
            return httpx.Response(503)
        return statique.generer(httpx.AsyncClient(transport=httpx.MockTransport(rep)), tmp_path / "s.html", hal)
    assert go(True)["nouveaux"] == 1
    avant = statique.ARCHIVE.read_text()
    assert "k.fr/1" in avant and "insee.fr" not in avant
    b = go(False)  # toutes les sources en panne : l'historique est conservé
    assert b["total"] == 8 and len(b["erreurs"]) == 6 and statique.ARCHIVE.read_text() == avant
    assert (tmp_path / "s.html").read_text().count("</script>") == 2


def test_rapports_coherents():
    import json
    from app.classement import TAXONOMIE
    themes = {t for a in TAXONOMIE.values() for t in a["themes"]}
    for r in json.loads(base.RAPPORTS.read_text("utf-8")):
        n = len(r["sources"])
        assert r["theme"] in themes and len(r["solutions"]) == 3
        assert all(1 <= c["s"] <= n for c in r["chiffres"])  # chaque chiffre a sa source
        assert all(s["u"].startswith("https://") for s in r["sources"])
        assert all(s["effort"] in (1, 2, 3) and s["effet"] in (1, 2, 3) for s in r["solutions"])


def test_historique_hal(tmp_path, monkeypatch):
    from app import statique
    monkeypatch.setattr(statique, "SUIVI_HAL", tmp_path / "hal.json")
    demandes = []

    def hal(n, coupe=None):
        def rep(q):
            d = int(q.url.params["start"])
            demandes.append(d)
            if d == coupe:
                return httpx.Response(500)
            return httpx.Response(200, json={"response": {"numFound": n, "docs": [
                {"title_s": [f"Mayotte {i}" if i else "Titre sans rapport"], "uri_s": f"https://hal.science/{i}", "producedDate_s": "1998"} for i in range(d, min(n, d + 500))]}})
        return lambda: httpx.AsyncClient(transport=httpx.MockTransport(rep))
    e, souci = statique.etudes_completes(hal(1200, coupe=500))
    assert e == [] and souci and not statique.SUIVI_HAL.exists()  # une page manque : rien n'est gardé
    demandes.clear()
    e, souci = statique.etudes_completes(hal(1200))
    assert souci is None and len(e) == 1199 and demandes == [0, 500, 1000] and e[0]["date"].startswith("1998")
    assert statique.etudes_completes(hal(1200)) == ([], None)  # pas de relecture avant une semaine


def test_hal_natures_mots_cles_et_pertinence():
    doc = lambda **k: {"uri_s": "https://hal.science/1", "producedDate_s": "2020", **k}
    r = collecte.lire_hal({"response": {"docs": [
        doc(title_s=["Mayotte vue du ciel"], docType_s="IMG"),
        doc(title_s=["Un titre général"], keyword_s=["eau", "Mayotte"], docType_s="THESE", fileMain_s="https://hal.science/1/f.pdf"),
        doc(title_s=["Outre-mer"], abstract_s=["Une seule mention de Mayotte."], docType_s="ART"),
        doc(title_s=["Outre-mer"], abstract_s=["x " * 400 + "À Mayotte, puis encore à Mayotte."], docType_s="ART")]}})
    assert [a["nature"] for a in r] == ["Thèse", "Article"]
    assert r[0]["resume"] == "Mots-clés : eau, Mayotte" and r[0]["fichier"].endswith("f.pdf")


def test_page_sans_flux():
    page = """<header><a href="/menu">Un lien de menu suffisamment long</a></header><ul>
      <li><a href="/a?x=1&amp;y=2"><h3>Première actualité importante</h3></a><p>07/03/2025</p></li>
      <li><a href="/b">Deuxième actualité importante</a></li>
      <li><a href="https://ailleurs.fr/c">Un site extérieur à ne pas suivre</a></li><li><a href="/d">Court</a></li></ul>"""
    r = collecte.lire_page(page.encode(), "https://s.fr/liste")
    assert [(a["url"], (a["date"] or "")[:10]) for a in r] == [("https://s.fr/a?x=1&y=2", "2025-03-07"), ("https://s.fr/b", "")]
    dates_avant = '<p>01/02/2026</p><a href="/a">Première actualité importante</a><p>03/02/2026</p><a href="/b">Deuxième actualité importante</a>'
    assert [a["date"][:10] for a in collecte.lire_page(dates_avant.encode(), "https://s.fr/liste")] == ["2026-02-01", "2026-02-03"]
    assert not collecte.robots_permet("User-agent: *\nDisallow: /liste", "https://s.fr/liste")
