"""La page de l'interface n'est jamais resservie d'un cache sans être vérifiée (homelab#419)."""

from fastapi.testclient import TestClient

from app.main import create_app


def test_the_page_is_always_revalidated(settings, tmp_path, monkeypatch):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<title>Galadriel</title>")
    (static / "assets" / "a.js").write_text("1")
    monkeypatch.setenv("GALADRIEL_STATIC", str(static))
    anonymous = TestClient(create_app(settings))

    page = anonymous.get("/?v=1.2.3")  # l'adresse qu'ouvre GalWin
    assert "Galadriel" in page.text and page.headers["cache-control"] == "no-cache"
    again = anonymous.get("/", headers={"If-None-Match": page.headers["etag"]})
    assert again.status_code == 304 and again.headers["cache-control"] == "no-cache"
    assert "cache-control" not in anonymous.get("/assets/a.js").headers
