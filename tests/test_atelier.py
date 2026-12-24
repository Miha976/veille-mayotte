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
              for m in r.methods - {"HEAD"} if r.path.startswith("/api/") and r.path not in ("/api/service", "/api/entrer", "/api/sortir")]
    assert len(routes) == 13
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
    assert r["nouveaux"] == 1 and dedans.post("/api/relever").json()["nouveaux"] == 0
    art = dedans.post("/api/ajouter", json={"genre": "article", "url": "https://s.fr/2", "titre": "Le chômage", "date": "2026-01-02"}).json()["id"]
    assert {x["titre"] for x in dedans.get("/api/tout").json()["articles"]} >= {"Peche a Mayotte", "Le chômage"}
    dedans.put(f"/api/article/{art}/etat", json={"supprime": True})
    assert "Le chômage" not in {x["titre"] for x in dedans.get("/api/tout").json()["articles"]}


def test_redirection_interne_refusee(monkeypatch):
    c = httpx.Client(transport=httpx.MockTransport(lambda q: httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})))
    monkeypatch.setattr(web.socket, "getaddrinfo", lambda h, p: [(0, 0, 0, "", ("127.0.0.1" if h == "127.0.0.1" else "93.184.216.34", 0))])
    with pytest.raises(web.Illisible, match="pas accessible"):
        web.telecharger("https://site.fr/", c)
