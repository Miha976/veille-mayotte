import json

import httpx
import pytest
from fastapi.testclient import TestClient

from atelier import corpus, ia, serveur, stockage, web

CODE = "mangue-lagon-976"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ATELIER_DB", str(tmp_path / "a.db"))
    monkeypatch.setenv("ATELIER_CODE", CODE)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(corpus, "publics", lambda: [{"id": "abc", "url": "https://j.yt/eau", "titre": "Crise de l'eau à Sada", "resume": "Coupures",
                                                     "date": "2026-12-20T00:00:00+00:00", "source": "JDM", "theme": None, "sur": False}])
    with TestClient(serveur.app) as c:
        yield c


@pytest.fixture
def dedans(client):
    assert client.post("/api/entrer", json={"code": CODE}).status_code == 200
    return client


def faux_flux(texte):
    def f(jeton, messages, modele=None, maxi=0):
        f.messages = messages
        ia.verifier()
        stockage.depense(ia.mois(), 0.5)
        yield from (texte[:5], texte[5:])
    return f


def lignes(r):
    return [json.loads(x) for x in r.text.splitlines()]


def test_acces_ferme(client):
    routes = [(m, r.path.replace("{genre}", "document").replace("{ident}", "x")) for r in serveur.app.routes if getattr(r, "methods", None)
              for m in r.methods - {"HEAD"} if r.path.startswith("/api/") and r.path not in ("/api/service", "/api/entrer", "/api/sortir", "/api/programme")]
    assert len(routes) == 16
    for m, p in routes:
        assert client.request(m, p, json={}).status_code == 401, (m, p)
    client.cookies.set("atelier", "99999999999.faux")
    assert client.get("/api/tout").status_code == 401


def test_code_limite_et_origine(client):
    assert client.post("/api/entrer", json={"code": CODE}, headers={"origin": "https://pirate.example"}).status_code == 403
    r = [client.post("/api/entrer", json={"code": "non"}).status_code for _ in range(11)]
    assert r[0] == 403 and r[-1] == 429
    assert client.post("/api/entrer", json={"code": CODE}).status_code == 429


def test_code_trop_court(client, monkeypatch):
    monkeypatch.setenv("ATELIER_CODE", "1234")
    assert client.get("/api/service").json()["code"] is False
    assert client.post("/api/entrer", json={"code": "1234"}).status_code == 503


def test_document_versions_conflit_corbeille(dedans):
    d = dedans.post("/api/documents", json={"titre": "A", "texte": "un"}).json()
    ok = dedans.put(f"/api/documents/{d['id']}", json={"titre": "A", "texte": "deux", "maj": d["maj"]})
    assert ok.status_code == 200
    assert dedans.put(f"/api/documents/{d['id']}", json={"titre": "A", "texte": "trois", "maj": d["maj"]}).status_code == 409
    lu = dedans.get(f"/api/documents/{d['id']}").json()
    assert lu["texte"] == "deux" and lu["versions"][0]["texte"] == "un"
    dedans.put(f"/api/document/{d['id']}/etat", json={"supprime": True})
    assert dedans.get(f"/api/documents/{d['id']}").status_code == 404
    assert dedans.get("/api/corbeille").json()[0]["nom"] == "A"
    dedans.put(f"/api/document/{d['id']}/etat", json={"supprime": False})
    assert dedans.get(f"/api/documents/{d['id']}").status_code == 200


def test_ia_discussion_rapport_et_liens(dedans, monkeypatch):
    f = faux_flux("Voir [eau](https://j.yt/eau) et [faux](https://invente.fr/x).")
    monkeypatch.setattr(ia, "flux", f)
    fin = lignes(dedans.post("/api/ia", json={"action": "question", "texte": "Que dire de l'eau ?", "auteur": "Zaïna"}))[-1]["fin"]
    assert "https://j.yt/eau) et" in fin["texte"] and "invente.fr/x) (lien à vérifier)" in fin["texte"]
    assert "https://j.yt/eau" in f.messages[0]["content"]
    dedans.post("/api/ia", json={"action": "question", "texte": "Et ensuite ?", "discussion": fin["discussion"]})
    assert [m["role"] for m in f.messages] == ["system", "user", "assistant", "user"]
    assert len(dedans.get(f"/api/discussions/{fin['discussion']}").json()) == 4
    monkeypatch.setattr(ia, "flux", faux_flux("# Titre IA\n\nTexte"))
    doc = lignes(dedans.post("/api/ia", json={"action": "rapport", "theme": "eau"}))[-1]["fin"]["document"]
    assert dedans.get(f"/api/documents/{doc}").json()["titre"] == "Titre IA"
    assert lignes(dedans.post("/api/ia", json={"action": "ameliorer", "document": doc, "texte": "plus court"}))[-1]["fin"]["document"] == doc
    assert dedans.get(f"/api/documents/{doc}").json()["sorte"] == "rapport"
    assert dedans.post("/api/ia", json={"action": "rapport", "theme": "rien"}).status_code == 422


def test_plafond_et_ia_absente(dedans):
    r = lignes(dedans.post("/api/ia", json={"action": "question", "texte": "Bonjour ?"}))
    assert "pas encore activée" in r[-1]["erreur"]
    stockage.depense(ia.mois(), 20)
    assert dedans.post("/api/ia", json={"action": "question", "texte": "Bonjour ?"}).status_code == 503


def test_passerelle_decompte(client, monkeypatch):
    sse = b'data: {"choices":[{"delta":{"content":"Bon"}}]}\n\ndata: {"choices":[{"delta":{"content":"jour"}}]}\n\ndata: {"choices":[],"usage":{"prompt_tokens":1000,"completion_tokens":100}}\n\ndata: [DONE]\n\n'
    vrai = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(200, content=sse) if q.headers["authorization"] == "Bearer j" else httpx.Response(402)))
    monkeypatch.setattr(ia.httpx, "stream", vrai.stream)
    assert "".join(ia.flux("j", [{"role": "user", "content": "x"}])) == "Bonjour"
    assert stockage.depense(ia.mois()) == pytest.approx(0.003)
    with pytest.raises(ia.Indisponible, match="crédit"):
        list(ia.flux("k", [{"role": "user", "content": "x"}]))


def test_etiquettes_et_suggestion(dedans, monkeypatch):
    monkeypatch.setattr(ia, "flux", faux_flux('Voici : [{"id":"abc","theme":"eau","etiquettes":["Sada"],"raison":"parle d eau"},{"id":"autre","theme":"eau"}]'))
    assert dedans.post("/api/suggerer", json={"ids": ["abc"]}).json() == {"abc": {"theme": "eau", "etiquettes": ["Sada"], "raison": "parle d eau"}}
    assert dedans.put("/api/etiquettes/abc", json={"theme": "eau", "etiquettes": ["Sada", "Sada", " "]}).status_code == 200
    a = dedans.get("/api/tout").json()["articles"][0]
    assert a["theme"] == "eau" and a["sur"] and a["etiquettes"] == ["Sada"]
    assert dedans.put("/api/etiquettes/abc", json={"theme": "x"}).status_code == 422


def test_ajout_article_flux_et_adresses_internes(dedans, monkeypatch):
    for u in ("http://127.0.0.1/", "http://169.254.169.254/latest", "http://localhost/", "file:///etc/passwd", "http://[::1]/"):
        assert dedans.post("/api/analyser", json={"url": u}).status_code == 422, u
    rss = b'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title><item><title>Peche a Mayotte</title><link>https://s.fr/1</link></item></channel></rss>'
    page = '<html><head><title>T</title><meta property="og:title" content="L&#39;école"><link rel="alternate" type="application/rss+xml" href="/feed"></head>'.encode()
    monkeypatch.setattr(web, "verifier_hote", lambda u: None)
    faux = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(200, content=rss if q.url.path == "/feed" else page)))
    vrai = web.telecharger
    monkeypatch.setattr(web, "telecharger", lambda u, c=None: vrai(u, faux))
    a = dedans.post("/api/analyser", json={"url": "s.fr/article"}).json()
    assert (a["titre"], a["flux"], a["connu"]) == ("L'école", "https://s.fr/feed", False)
    r = dedans.post("/api/ajouter", json={"genre": "flux", "url": a["flux"], "titre": "Site"}).json()
    assert r["nouveaux"] == 1
    art = dedans.post("/api/ajouter", json={"genre": "article", "url": "https://s.fr/2", "titre": "Le chômage", "date": "2026-01-02"}).json()["id"]
    assert {x["titre"] for x in dedans.get("/api/tout").json()["articles"]} >= {"Peche a Mayotte", "Le chômage"}
    dedans.put(f"/api/article/{art}/etat", json={"supprime": True})
    assert "Le chômage" not in {x["titre"] for x in dedans.get("/api/tout").json()["articles"]}


def test_redirection_interne_refusee(monkeypatch):
    c = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})))
    monkeypatch.setattr(web.socket, "getaddrinfo", lambda h, p: [(0, 0, 0, "", ("127.0.0.1" if h == "127.0.0.1" else "93.184.216.34", 0))])
    with pytest.raises(web.Illisible, match="pas accessible"):
        web.telecharger("https://site.fr/", c)


def test_releve_automatique(dedans, monkeypatch):
    rss = lambda n: f'<?xml version="1.0"?><rss version="2.0"><channel><title>x</title><item><title>Article {n}</title><link>https://s.fr/{n}</link></item><item><title>Connu</title><link>https://j.yt/eau</link></item></channel></rss>'.encode()
    hal = json.dumps({"response": {"docs": [{"title_s": ["Le lagon de Mayotte"], "uri_s": "https://hal.science/hal-9", "producedDate_s": "2020"}]}}).encode()
    vus = []

    def faux(url, client=None):
        vus.append(url)
        if "mayottehebdo" in url:
            raise web.Illisible("Le site ne répond pas pour le moment.")
        if "ars.sante" in url:
            return url, b"User-agent: *\nDisallow: /admin" if url.endswith("robots.txt") else b'<nav><a href="/x">Un lien de navigation assez long</a></nav><a href="/eau-robinet"><h3>Eau du robinet : nouvelles consignes</h3></a><span>07/12/2026</span>'
        return url, hal if "archives-ouvertes" in url else rss(url.split("/")[2])
    monkeypatch.setattr(web, "telecharger", faux)
    monkeypatch.setattr(corpus, "publics", lambda: [{"id": corpus.cle("https://j.yt/eau"), "url": "https://j.yt/eau", "titre": "Connu", "resume": "", "date": None, "source": "JDM", "theme": None, "sur": False}])
    assert dedans.post("/api/relever").json() == {"nouveaux": 4, "fait": True}
    t = dedans.get("/api/tout").json()
    assert len(vus) == 6 and list(t["releve"]["erreurs"]) == ["Mayotte Hebdo"] and len(t["articles"]) == 5
    assert next(a for a in t["articles"] if "robinet" in a["titre"])["date"].startswith("2026-12-07")
    assert next(a for a in t["articles"] if "lagon" in a["titre"])["date"].startswith("2020-01-01")
    # Trop tôt : personne ne relance, ni l'ouverture, ni la tâche programmée, ni le bouton.
    for appel in (lambda: dedans.post("/api/relever"), lambda: dedans.get("/api/programme"), lambda: dedans.post("/api/relever?force=true")):
        assert appel().status_code == 200 and len(vus) == 6
    # Trois heures plus tard, la tâche programmée passe, sans doublon, et un article supprimé ne revient pas.
    ident = corpus.cle("https://hal.science/hal-9")
    dedans.put(f"/api/article/{ident}/etat", json={"supprime": True})
    with stockage.connexion() as sql:
        sql("UPDATE objets SET maj=? WHERE genre='etat'", ("2020-01-01T00:00:00.000000+00:00",))
    dedans.cookies.clear()
    assert dedans.get("/api/programme").json() == {"ok": True} and len(vus) == 12
    assert len(corpus.tous()) == 4
    monkeypatch.setenv("CRON_SECRET", "secret-de-test")
    assert dedans.get("/api/programme").status_code == 401
    assert dedans.get("/api/programme", headers={"authorization": "Bearer secret-de-test"}).status_code == 200


def test_liste_allegee_et_dossier_equilibre(dedans, monkeypatch):
    t = dedans.get("/api/tout").json()
    assert t["articles"] and dedans.get("/api/tout", params={"connu": t["empreinte"]}).json()["articles"] is None
    dedans.put("/api/etiquettes/abc", json={"theme": "eau", "etiquettes": ["Sada"]})
    assert dedans.get("/api/tout", params={"connu": t["empreinte"]}).json()["articles"]
    art = lambda i, s: {"id": f"{s}{i}", "url": f"https://x.fr/{s}{i}", "titre": f"Eau potable {i}", "resume": "", "date": "2026-01-01", "source": s, "theme": "eau", "sur": True}
    monkeypatch.setattr(corpus, "publics", lambda: [art(i, "HAL") for i in range(50)] + [art(i, "Kwezi") for i in range(3)])
    d = corpus.dossier("eau potable", limite=18)
    assert d.count("/Kwezi") == 3 and d.count("/HAL") == 15


def test_temoignages(dedans, monkeypatch):
    bon = {"texte": "On remplit les bidons à cinq heures du matin, l'eau ne revient que le soir.", "commune": "Sada", "qui": "Parent", "mois": "2026-12", "accord": True}
    assert dedans.post("/api/temoignages", json={**bon, "accord": False}).status_code == 422
    for fuite in ("Appelez le 06 39 12 34 56 pour l'eau", "Écrire à a.b@exemple.fr pour l'eau", "Mme Abdou n'a plus d'eau du tout", "Je m'appelle Zaïna et je manque d'eau"):
        assert "Enlève-le" in dedans.post("/api/temoignages", json={**bon, "texte": fuite}).json()["detail"], fuite
    r = dedans.post("/api/temoignages", json=bon).json()
    assert r["theme"] == "eau"
    d = corpus.dossier("problèmes d'eau")
    assert "Témoignage recueilli à Sada, décembre 2026, Parent" in d
    dedans.put(f"/api/temoignage/{r['id']}/etat", json={"supprime": True})
    assert "Sada, décembre" not in corpus.dossier("problèmes d'eau")
    assert dedans.delete(f"/api/temoignages/{r['id']}").status_code == 200
    assert dedans.get("/api/corbeille").json() == [] and dedans.delete(f"/api/temoignages/{r['id']}").status_code == 404


def test_lecture_etude(dedans, monkeypatch):
    monkeypatch.setattr(corpus, "publics", lambda: [{"id": "e1", "url": "https://hal.science/1", "titre": "Étude", "resume": "", "date": "2012-01-01", "source": "HAL", "theme": "eau", "sur": True, "nature": "Thèse", "fichier": "https://hal.science/1/f.pdf"},
                                                    {"id": "e2", "url": "https://hal.science/2", "titre": "Sans texte", "resume": "", "date": None, "source": "HAL", "theme": None, "sur": False}])
    monkeypatch.setattr(web, "telecharger", lambda u, c=None, maxi=0: (u, b"<html>pas un pdf"))
    assert dedans.post("/api/ia", json={"action": "etude", "article": "e1"}).status_code == 422
    assert dedans.post("/api/ia", json={"action": "etude", "article": "e2"}).status_code == 422
    monkeypatch.setattr(web, "texte_pdf", lambda u: "Texte intégral de l'étude")
    monkeypatch.setattr(ia, "flux", faux_flux("L'eau manque surtout en saison sèche.\n\n## Ce qu'ils ont étudié\n\nLe réseau."))
    assert lignes(dedans.post("/api/ia", json={"action": "etude", "article": "e1"}))[-1]["fin"]["article"] == "e1"
    a = next(x for x in dedans.get("/api/tout").json()["articles"] if x["id"] == "e1")
    assert a["resume"] == "Lu par l'IA : L'eau manque surtout en saison sèche." and a["lu_ia"] and a["pdf"]
    assert "Le réseau" in dedans.get("/api/lectures/e1").json()["texte"]


def test_pdf_illisible(monkeypatch):
    import io
    from pypdf import PdfWriter
    w = PdfWriter()
    w.add_blank_page(200, 200)
    b = io.BytesIO()
    w.write(b)
    for corps, mot in ((b.getvalue(), "images de pages"), (b"%PDF-1.4 casse", "abîmé"), (b"<html>", "pas disponible")):
        monkeypatch.setattr(web, "telecharger", lambda u, maxi=0: (u, corps))
        with pytest.raises(web.Illisible, match=mot):
            web.texte_pdf("https://hal.science/x.pdf")


def test_auteurs(dedans, monkeypatch):
    base = {"resume": "", "date": "2020-01-01", "theme": "eau", "sur": True}
    monkeypatch.setattr(corpus, "publics", lambda: [{**base, "id": "a", "url": "https://h.fr/a", "titre": "Eau", "source": "HAL", "auteurs": "Fabien Liénard, Sami Zlitni"},
                                                    {**base, "id": "b", "url": "https://h.fr/b", "titre": "Eau", "source": "Kwezi", "auteurs": "Rédaction"}])
    a = {x["id"]: x for x in dedans.get("/api/tout").json()["articles"]}
    assert a["a"]["auteurs"] == "Fabien Liénard, Sami Zlitni"
    d = corpus.dossier("eau")
    assert "Fabien Liénard et Sami Zlitni, HAL" in d and "Rédaction" not in d
