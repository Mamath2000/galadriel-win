import io
import shutil
import zipfile

import pytest

from app.db import Database
from app.geo import geonames, normalize, search
from app.geo.job import ImportJob
from app.geo.names import prefix_bounds


def row(gid, name, ascii_name, lat, lon, fclass="P", fcode="PPL", cc="FR", a1="75", a2="86", pop=0, alts=""):
    return "\t".join(
        [
            str(gid),
            name,
            ascii_name,
            alts,
            str(lat),
            str(lon),
            fclass,
            fcode,
            cc,
            "",
            a1,
            a2,
            "",
            "",
            str(pop),
            "",
            "",
            "",
            "",
        ]
    )


@pytest.fixture
def cache(tmp_path):
    """Fichiers GeoNames fictifs, au format des vrais (déjà « téléchargés » : rien ne part sur le réseau)."""
    d = tmp_path / "geonames"
    d.mkdir()
    (d / "admin1CodesASCII.txt").write_text(
        "FR.75\tNouvelle-Aquitaine\tNouvelle-Aquitaine\t11071620\nGB.ENG\tEngland\tEngland\t6269131\n"
    )
    (d / "admin2Codes.txt").write_text(
        "FR.75.86\tDépartement de la Vienne\tDepartement de la Vienne\t3027114\n"
        "FR.84.69\tDépartement du Rhône\tDepartement du Rhone\t2987410\n"
    )
    (d / "countryInfo.txt").write_text(
        "#ISO\tISO3\tISO-Numeric\tfips\tCountry\nFR\tFRA\t250\tFR\tFrance\nGB\tGBR\t826\tUK\tUnited Kingdom\n"
    )
    fr = [
        row(1, "Neuville-de-Poitou", "Neuville-de-Poitou", 46.68, 0.25, pop=5400),
        row(2, "Neuville-sur-Saône", "Neuville-sur-Saone", 45.876, 4.841, a1="84", a2="69", pop=7500),
        row(3, "Neuville", "Neuville", 46.7, 0.3, fcode="PPLX", pop=0),
        row(
            4,
            "Saint-Étienne",
            "Saint-Etienne",
            45.43,
            4.39,
            a1="84",
            a2="42",
            pop=170000,
            alts="Sent-Etiene,Saint-Etienne",
        ),
        row(5, "Forêt de Moulière", "Foret de Mouliere", 46.6, 0.5, fclass="V", fcode="FRST"),  # pas un lieu habité
    ]
    with zipfile.ZipFile(d / "FR.zip", "w") as z:
        z.writestr("FR.txt", "\n".join(fr) + "\n")
        z.writestr("readme.txt", "GeoNames\n")
    cities = [
        row(
            2643743,
            "London",
            "London",
            51.5085,
            -0.1257,
            fcode="PPLC",
            cc="GB",
            a1="ENG",
            a2="GLA",
            pop=8961989,
            alts="Londra,Londres,Londýn",
        ),
        row(1, "Neuville-de-Poitou", "Neuville-de-Poitou", 46.68, 0.25, pop=5400),  # déjà dans FR.zip
    ]
    with zipfile.ZipFile(d / "cities500.zip", "w") as z:
        z.writestr("cities500.txt", "\n".join(cities) + "\n")
    return d


@pytest.fixture
def db(tmp_path, cache):
    database = Database(f"sqlite:///{tmp_path / 'geo.db'}", "geo")
    database.upgrade()
    stats = geonames.load(database, cache, ["FR"], "cities500")
    assert stats.places == 5  # 4 lieux habités de France + Londres, sans doublon
    return database


def test_normalize():
    assert normalize("Neuville-de-Poitou") == "neuville de poitou"
    assert normalize("  Saint-Étienne ") == "saint etienne"
    assert normalize("L'Haÿ-les-Roses") == "l hay les roses"
    assert normalize("Œuilly") == "oeuilly"
    assert prefix_bounds("neuv") == ("neuv", "neuw")


def test_search_ranking_and_labels(db):
    names = [p.label for p in search(db, "Neuville")]
    # Nom exact d'abord, puis les plus peuplés ; département et région pour distinguer les homonymes.
    assert names == [
        "Neuville — Vienne",
        "Neuville-sur-Saône — Rhône",
        "Neuville-de-Poitou — Vienne",
    ]
    assert [p.name for p in search(db, "neuville de p")] == ["Neuville-de-Poitou"]
    assert [p.name for p in search(db, "saint etie")] == ["Saint-Étienne"]
    assert search(db, "Forêt") == []  # seuls les lieux habités du pays
    london = search(db, "Londres")  # variante de nom d'une grande ville
    assert [p.label for p in london] == ["London — England, United Kingdom"]
    assert (london[0].lat, london[0].lon) == (51.5085, -0.1257)
    assert search(db, " - ") == []


def test_reimport_replaces(db, cache):
    with zipfile.ZipFile(cache / "FR.zip", "w") as z:
        z.writestr("FR.txt", row(9, "Poitiers", "Poitiers", 46.58, 0.34, pop=88000) + "\n")
    geonames.load(db, cache, ["FR"], None)
    assert [p.name for p in search(db, "po")] == ["Poitiers"]
    assert search(db, "neuville") == []


def test_places_route(client, settings, cache):
    db = client.app.state.geo  # base GeoNames commune, pas celle de l'instance
    geonames.load(db, cache, ["FR"], "cities500")
    r = client.get("/api/atelier/places", params={"q": "neuville de"}).json()
    assert r["available"] is True
    [p] = r["places"]
    assert p["place"] == "Neuville-de-Poitou" and p["used"] is False
    assert p["geo"] == {"lat": 46.68, "lon": 0.25, "id": 1, "label": "Neuville-de-Poitou — Vienne"}
    # Un lieu déjà choisi pour un groupe est proposé en premier, sous le nom saisi.
    g = client.post(
        "/api/atelier/groups", json={"date": "1987", "label": "Été", "place": "Neuville", "geo": p["geo"]}
    ).json()
    assert g["geo"]["id"] == 1
    first = client.get("/api/atelier/places", params={"q": "neu"}).json()["places"][0]
    assert first["used"] is True and first["place"] == "Neuville" and first["geo"]["id"] == 1


def test_places_without_geonames(client):
    r = client.get("/api/atelier/places", params={"q": "x"}).json()
    assert r == {"available": False, "importing": False, "error": None, "places": []}


def import_places(client, monkeypatch) -> dict:
    """Demande l'import, attend sa fin, et rend la réponse de `GET /places`."""
    started = []
    start = ImportJob.start
    monkeypatch.setattr(ImportJob, "start", lambda self: (started.append(self), start(self))[1])
    assert client.post("/api/atelier/places/import").status_code == 202
    started[0].wait(30)
    return client.get("/api/atelier/places", params={"q": "neuville-de"}).json()


def test_import_from_the_place_field(client, settings, cache, monkeypatch):
    # Hors ligne : l'échec est dit, et l'on peut réessayer.
    r = import_places(client, monkeypatch)
    assert r["available"] is False and r["importing"] is False and "connexion" in r["error"]
    shutil.copytree(cache, settings.geonames, dirs_exist_ok=True)
    r = import_places(client, monkeypatch)
    assert r["available"] is True and r["importing"] is False and r["error"] is None
    assert [p["place"] for p in r["places"]] == ["Neuville-de-Poitou"]


def test_a_truncated_download_is_not_kept(tmp_path, monkeypatch):
    class Cut(io.BytesIO):
        headers = {"Content-Length": "10"}

    monkeypatch.setattr(geonames.urllib.request, "urlopen", lambda *_a, **_k: Cut(b"abc"))
    with pytest.raises(OSError, match="interrompu"):
        geonames.fetch(tmp_path, "FR.zip")
    assert not (tmp_path / "FR.zip").exists()


def test_group_and_photo_geo(paths, client, settings):
    from conftest import make_scan

    from app.atelier.files import photo_id

    geo = {"lat": 46.68, "lon": 0.25, "id": 1}
    assert client.post("/api/atelier/groups", json={"date": "1987", "label": "A", "geo": geo}).status_code == 422
    g = client.post("/api/atelier/groups", json={"date": "1987", "label": "A", "place": "Neuville", "geo": geo}).json()
    # Lieu changé sans coordonnées : les anciennes ne valent plus.
    r = client.patch(f"/api/atelier/groups/{g['id']}", json={"place": "Poitiers"}).json()
    assert r["place"] == "Poitiers" and r["geo"] is None
    r = client.patch(f"/api/atelier/groups/{g['id']}", json={"label": "B"}).json()
    assert r["place"] == "Poitiers"
    lot = paths.atelier / "lot"
    lot.mkdir(parents=True)
    make_scan(lot / "a.jpg", size=(120, 90))
    pid = photo_id("lot/a")
    r = client.patch(f"/api/atelier/photos/{pid}", json={"place": "Neuville", "geo": geo}).json()
    assert r["geo"]["lat"] == 46.68
    assert client.patch(f"/api/atelier/photos/{pid}", json={"place": "Ailleurs"}).json()["geo"] is None
    assert client.patch(f"/api/atelier/photos/{pid}", json={"place": None, "geo": geo}).status_code == 422


def test_recent_places(paths, client, settings, cache):
    import json

    geonames.load(client.app.state.geo, cache, ["FR"], "cities500")
    assert client.get("/api/atelier/places").json()["places"] == []
    poitou = {"lat": 46.68, "lon": 0.25, "id": 1, "label": "Neuville-de-Poitou — Vienne"}
    saone = {"lat": 45.876, "lon": 4.841, "id": 2, "label": "Neuville-sur-Saône — Rhône"}
    g = client.post(
        "/api/atelier/groups", json={"date": "1987", "label": "A", "place": "Chez Mamie", "geo": poitou}
    ).json()
    client.patch(f"/api/atelier/groups/{g['id']}", json={"place": "Lyon nord", "geo": saone})
    client.delete(f"/api/atelier/groups/{g['id']}")  # le groupe disparaît, les lieux choisis restent
    # Champ vide : les lieux récents, le plus récent d'abord.
    r = client.get("/api/atelier/places").json()["places"]
    assert [(p["place"], p["used"]) for p in r] == [("Lyon nord", True), ("Chez Mamie", True)]
    # À la frappe : d'abord les récents qui correspondent (un mot du nom), puis GeoNames, sans doublon.
    r = client.get("/api/atelier/places", params={"q": "mamie"}).json()["places"]
    assert [p["place"] for p in r] == ["Chez Mamie"]
    r = client.get("/api/atelier/places", params={"q": "neuville"}).json()["places"]
    assert "Neuville-de-Poitou" in [p["place"] for p in r] and all(not p["used"] for p in r)
    saved = json.loads((paths.state / "places.json").read_text())
    assert [p["place"] for p in saved] == ["Lyon nord", "Chez Mamie"]


def test_recent_places_unreadable(tmp_path):
    from app.atelier.groups import Geo
    from app.geo.recent import RecentPlaces

    f = tmp_path / "places.json"
    f.write_text("{pas du json")
    r = RecentPlaces(f)
    assert r.list() == []
    r.add("Poitiers", Geo(lat=46.58, lon=0.34))
    r.add("Poitiers", Geo(lat=46.58, lon=0.34))  # sans doublon
    assert [p for p, _ in r.list("poit")] == ["Poitiers"]


def test_reload_last(db, cache):
    assert (cache / "import.json").is_file()
    stats = geonames.reload_last(db, cache)
    assert stats is not None and stats.places == 5
    assert geonames.reload_last(db, cache.parent / "absent") is None


def test_command_line(cache, monkeypatch, capsys):
    from app.geo.__main__ import main

    monkeypatch.setenv("GALADRIEL_CONSOLE_DATA", str(cache.parent))
    assert main(["import"]) == 0
    capsys.readouterr()
    assert main(["search", "poitou"]) == 0
    assert capsys.readouterr().out == ""  # recherche par le début du nom
    assert main(["search", "Neuville-de"]) == 0
    assert "Neuville-de-Poitou" in capsys.readouterr().out
