import json

import pytest
from conftest import choose, make_scan, validate

from app.atelier import Atelier
from app.atelier.files import photo_id

LOT_A = "2026-11-26 10h12"
LOT_B = "2026-11-28 14h05"


@pytest.fixture
def photos(paths, settings):
    """Deux lots : a1, a2, a3 (vérifiées sauf a3) et b1 (vérifiée)."""
    for lot, names in ((LOT_A, ("a1", "a2", "a3")), (LOT_B, ("b1",))):
        d = paths.atelier / lot
        d.mkdir(parents=True)
        for n in names:
            make_scan(d / f"{n}.jpg", size=(120, 90))
            if n != "a3":
                (d / f"{n}.json").write_text(json.dumps({"version": 1, "state": "checked"}))
    return {n: photo_id(f"{lot}/{n}") for lot, n in ((LOT_A, "a1"), (LOT_A, "a2"), (LOT_A, "a3"), (LOT_B, "b1"))}


def new_group(client, **kw):
    r = client.post("/api/atelier/groups", json={"date": "1987-12-24", "label": "Noël", **kw})
    assert r.status_code == 201, r.text
    return r.json()


def test_create_and_list(paths, client, photos, settings):
    g = new_group(client, place="Bourges")
    assert g["name"] == "1987-12-24 - Noël" and g["path"] == "1987/1987-12-24 - Noël" and g["place"] == "Bourges"
    assert g["photos"] == [] and g["exists"] is False
    (paths.library / g["path"]).mkdir(parents=True, exist_ok=True)
    new_group(client, date="1965", label="Mariage")
    body = client.get("/api/atelier/plan").json()
    assert [x["path"] for x in body["groups"]] == ["1965/1965-xx-xx - Mariage", "1987/1987-12-24 - Noël", None, None]
    assert body["groups"][1]["exists"] is True


@pytest.mark.parametrize(
    ("body", "status"),
    [({"date": "87", "label": "x"}, 422), ({"date": "1987", "label": "a/b"}, 422)],
)
def test_create_invalid(client, photos, body, status):
    assert client.post("/api/atelier/groups", json=body).status_code == status


def test_same_folder_conflict(client, photos):
    first = new_group(client)
    empty = new_group(client, label="noël")  # vide, aucun des deux ne gêne l'autre
    ids = [photos["b1"]]
    add = f"/api/atelier/groups/{first['id']}/photos"
    assert client.post(add, json={"ids": ids}).status_code == 200
    body = {"date": "1987-12-24", "label": "noël", "photos": [photos["a3"]]}
    r = client.post("/api/atelier/groups", json=body)
    assert r.status_code == 409 and "s'appelle déjà" in r.json()["detail"]
    assert client.post(f"/api/atelier/groups/{empty['id']}/photos", json={"ids": [photos["a3"]]}).status_code == 409
    other = new_group(client, label="Réveillon", photos=[photos["a3"]])
    r = client.patch(f"/api/atelier/groups/{other['id']}", json={"label": "noël"})
    assert r.status_code == 409 and "même dossier" in r.json()["detail"]


def test_add_move_remove_order(client, photos):
    g1, g2 = new_group(client), new_group(client, label="Réveillon")
    r = client.post(f"/api/atelier/groups/{g1['id']}/photos", json={"ids": [photos["b1"], photos["a1"]]}).json()
    assert r["photos"] == [photos["b1"], photos["a1"]] and r["lots"] == 2
    # Affectée à un autre groupe : retirée du premier.
    client.post(f"/api/atelier/groups/{g2['id']}/photos", json={"ids": [photos["a1"]]})
    assert client.get(f"/api/atelier/groups/{g1['id']}").json()["group"]["photos"] == [photos["b1"]]
    # Une photo pas encore retouchée se groupe aussi ; une photo mise de côté est reprise.
    r = client.post(f"/api/atelier/groups/{g2['id']}/photos", json={"ids": [photos["a3"]]})
    assert r.status_code == 200 and r.json()["unchecked"] == 1
    client.patch(f"/api/atelier/photos/{photos['a3']}", json={"state": "discarded"})
    r = client.post(f"/api/atelier/groups/{g1['id']}/photos", json={"ids": [photos["a3"]]})
    assert r.status_code == 200 and photos["a3"] in r.json()["photos"]
    client.post(f"/api/atelier/groups/{g2['id']}/photos", json={"ids": [photos["a3"]]})
    # Ordre : exactement les photos du groupe.
    client.post(f"/api/atelier/groups/{g1['id']}/photos", json={"ids": [photos["a2"]]})
    r = client.put(f"/api/atelier/groups/{g1['id']}/order", json={"ids": [photos["a2"], photos["b1"]]})
    assert r.json()["photos"] == [photos["a2"], photos["b1"]]
    assert client.put(f"/api/atelier/groups/{g1['id']}/order", json={"ids": [photos["a2"]]}).status_code == 409
    r = client.post(f"/api/atelier/groups/{g1['id']}/photos/remove", json={"ids": [photos["a2"]]}).json()
    assert r["photos"] == [photos["b1"]]


def test_group_detail_and_photo_rank(client, photos):
    g = new_group(client)
    client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": [photos["a2"], photos["b1"]]})
    body = client.get(f"/api/atelier/groups/{g['id']}").json()
    a2, b1 = body["photos"]
    assert (a2["rank"], a2["lot_name"], b1["rank"]) == (1, LOT_A, 0)
    assert a2["group"]["id"] == g["id"]
    checked = client.get("/api/atelier/photos?state=checked").json()["photos"]
    assert [p["name"] for p in checked] == ["a1", "a2", "b1"]
    assert client.get("/api/atelier/groups/inconnu").status_code == 404


def test_edit_and_delete(paths, client, photos, settings):
    g = new_group(client)
    client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": [photos["a1"]]})
    r = client.patch(f"/api/atelier/groups/{g['id']}", json={"date": "1987-12-xx", "place": "Tours", "options": {}})
    assert r.status_code == 200 and r.json()["name"] == "1987-12-xx - Noël" and r.json()["place"] == "Tours"
    r = client.patch(f"/api/atelier/groups/{g['id']}", json={"label": ""}).json()
    assert (r["label"], r["name"], r["path"], r["blocked"]) == (None, "Groupe 1", None, ["nom manquant"])
    assert client.delete(f"/api/atelier/groups/{g['id']}").status_code == 409  # validé (homelab#490)
    client.post(f"/api/atelier/groups/{g['id']}/reset")
    assert client.delete(f"/api/atelier/groups/{g['id']}").status_code == 204
    assert all(x.start for x in Atelier(paths.atelier).read_plan().groups)
    assert client.delete(f"/api/atelier/groups/{g['id']}").status_code == 404


def test_missing_photo_and_unreadable_plan(paths, client, photos, settings):
    g = new_group(client)
    client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": [photos["a1"], photos["a2"]]})
    (paths.atelier / LOT_A / "a2.jpg").unlink()
    (paths.atelier / LOT_A / "a2.json").unlink()
    body = client.get("/api/atelier/plan").json()["groups"][0]
    assert body["photos"] == [photos["a1"]] and body["missing"] == [f"{LOT_A}/a2"]
    (paths.atelier / "plan.json").write_text("{")
    assert client.get("/api/atelier/plan").json()["plan_error"]
    assert client.post("/api/atelier/groups", json={"date": "1990", "label": "X"}).status_code == 409
    assert (paths.atelier / "plan.json").read_text() == "{"


def test_lot_order(paths, client, photos, settings):
    from app.atelier.inbox import lot_id

    lid = lot_id(LOT_A)
    r = client.put(f"/api/atelier/lots/{lid}/order", json={"ids": [photos["a3"], photos["a1"], photos["a2"]]})
    assert r.status_code == 200, r.text
    assert [p["name"] for p in r.json()["photos"]] == ["a3", "a1", "a2"]
    assert json.loads((paths.atelier / "plan.json").read_text())["lots"] == {LOT_A: ["a3", "a1", "a2"]}
    assert client.get(f"/api/atelier/photos/{photos['a1']}").json()["rank"] == 1
    # Ordre repris partout : photos vérifiées de tous les lots (Regrouper).
    names = [p["name"] for p in client.get("/api/atelier/photos?state=checked").json()["photos"]]
    assert names == ["a1", "a2", "b1"]
    # Photo arrivée après le tri : à la fin.
    make_scan(paths.atelier / LOT_A / "a0.jpg", size=(120, 90))
    assert [p["name"] for p in client.get(f"/api/atelier/lots/{lid}").json()["photos"]] == ["a3", "a1", "a2", "a0"]
    # Exactement les photos du lot.
    assert client.put(f"/api/atelier/lots/{lid}/order", json={"ids": [photos["a1"]]}).status_code == 409
    assert client.put(f"/api/atelier/lots/{lot_id(LOT_B)}/order", json={"ids": [photos["a1"]]}).status_code == 409
    assert client.put("/api/atelier/lots/inconnu/order", json={"ids": [photos["a1"]]}).status_code == 404


def test_check_group(paths, client, photos, settings):
    from app.atelier.inbox import lot_id

    (paths.atelier / LOT_A / "a2.json").write_text(json.dumps({"version": 1, "state": "discarded"}))
    (g,) = client.get(f"/api/atelier/lots/{lot_id(LOT_A)}").json()["groups"]
    url = f"/api/atelier/groups/{g['id']}/check"
    assert client.post(url).status_code == 409  # options du groupe pas encore choisies (homelab#487)
    choose(client, lot_id(LOT_A), "scans")
    assert client.post(url).json() == {"updated": 1, "failed": []}  # a3 ; a1 déjà vérifiée, a2 écartée inchangées
    assert validate(client, lot_id(LOT_A)) == 0
    assert client.post("/api/atelier/groups/000000000000/check").status_code == 404
    states = {p["name"]: p["state"] for p in client.get(f"/api/atelier/lots/{lot_id(LOT_A)}").json()["photos"]}
    assert states == {"a1": "checked", "a2": "discarded", "a3": "checked"}


def test_plan_lots_validated(settings):
    from app.atelier.groups import Plan

    with pytest.raises(ValueError):
        Plan.model_validate({"lots": {LOT_A: ["a1", "a1"]}})
    with pytest.raises(ValueError):
        Plan.model_validate({"lots": {"..": ["a1"]}})
    p = Plan.model_validate({"lots": {LOT_A: ["a2", "a1"]}})
    assert p.ordered(LOT_A, ["a1", "a3", "a2", "a0"]) == ["a2", "a1", "a0", "a3"]
    p.forget(f"{LOT_A}/a2")
    p.forget(f"{LOT_A}/a1")
    assert p.lots == {}


def test_group_tags_and_place(client, photos):
    g = new_group(
        client, place="Bourges", tags=[{"category": "person", "name": "Paul"}, {"name": "paul"}, {"name": "Noël"}]
    )
    assert g["tags"] == [{"category": "person", "name": "Paul"}, {"category": "theme", "name": "Noël"}]  # sans doublon
    client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": [photos["a1"]]})
    r = client.patch(f"/api/atelier/groups/{g['id']}", json={"tags": [{"category": "place", "name": "Berry"}]}).json()
    assert r["tags"] == [{"category": "place", "name": "Berry"}] and r["place"] == "Bourges"
    p = client.get(f"/api/atelier/photos/{photos['a1']}").json()
    assert (
        p["group"]["tags"] == [{"category": "place", "name": "Berry"}] and p["tags"] == []
    )  # rien d'écrit dans la photo
    assert client.patch(f"/api/atelier/groups/{g['id']}", json={"tags": [{"name": ""}]}).status_code == 422


def test_invalid_group_message_is_readable(client, photos):
    r = client.post(
        "/api/atelier/groups",
        json={"date": "1972", "label": "A", "tags": [{"name": "Ninette", "category": "person", "count": 3}]},
    )
    assert r.status_code == 422 and r.json()["detail"] == "tags.0.count : champ inconnu"


def test_duplicate(paths, client, photos):
    g = new_group(client, photos=[photos["a1"], photos["a2"]])
    original = paths.atelier / LOT_A / "a1.jpg"
    before = original.read_bytes()
    r = client.post(f"/api/atelier/photos/{photos['a1']}/duplicate")
    assert r.status_code == 201, r.text
    copy = r.json()
    assert copy["name"] == "a1-copie" and copy["state"] == "todo" and copy["group"]["id"] == g["id"]
    assert client.get(f"/api/atelier/groups/{g['id']}").json()["group"]["photos"] == [
        photos["a1"],
        copy["id"],
        photos["a2"],
    ]
    assert (paths.atelier / LOT_A / "a1-copie.jpg").read_bytes() == before == original.read_bytes()
    again = client.post(f"/api/atelier/photos/{photos['a1']}/duplicate").json()
    assert again["name"] == "a1-copie2"


def test_duplicate_refused_when_aside(client, photos):
    client.patch(f"/api/atelier/photos/{photos['a3']}", json={"state": "discarded"})
    assert client.post(f"/api/atelier/photos/{photos['a3']}/duplicate").status_code == 409


def test_start_develops_raw(paths, client, photos):
    (paths.atelier / LOT_A / "a1.dng").write_bytes(b"raw")
    g = new_group(client, photos=[photos["a1"], photos["a2"]])
    client.post(f"/api/atelier/groups/{g['id']}/reset")
    assert client.get(f"/api/atelier/groups/{g['id']}").json()["group"]["raw"] == 1
    options = {"exif": "erase", "write_date": True, "gps": "replace", "crop": "fixed", "ratio": None, "detect": True}
    body = {"options": options, "develop": {"source": "raw", "wb": "auto"}}
    r = client.post(f"/api/atelier/groups/{g['id']}/start", json=body)
    assert r.status_code == 200, r.text
    a1 = client.get(f"/api/atelier/photos/{photos['a1']}").json()
    a2 = client.get(f"/api/atelier/photos/{photos['a2']}").json()
    assert a1["source"] == "raw" and a1["raw"] == {"wb": "auto"}
    assert a2["source"] is None and a2["raw"] == {}


def test_a_photo_set_aside_during_retouch_stays_in_its_group_and_comes_back_in_place(paths, client, photos):
    """Étape Retoucher : mise de côté, la photo sort du groupe mais y reste visible (`aside`), à sa place ; reprise,
    elle y revient au même rang, et non dans le groupe de départ de son lot."""
    from app.atelier.groups import PRESETS

    g = new_group(client, photos=[photos["a1"], photos["a2"], photos["a3"]])
    body = {"options": PRESETS["scans"].model_dump(), "preset": "scans"}
    assert client.post(f"/api/atelier/groups/{g['id']}/start", json=body).status_code == 200
    assert client.patch(f"/api/atelier/photos/{photos['a2']}", json={"state": "discarded"}).status_code == 200

    def names(aside: bool = False):
        r = client.get(f"/api/atelier/groups/{g['id']}", params={"aside": aside} if aside else None).json()
        return [(p["name"], p["state"]) for p in r["photos"]]

    assert names() == [("a1", "checked"), ("a3", "todo")]
    assert names(aside=True) == [("a1", "checked"), ("a2", "discarded"), ("a3", "todo")]
    assert client.patch(f"/api/atelier/photos/{photos['a2']}", json={"state": "checked"}).status_code == 200
    assert names() == [("a1", "checked"), ("a2", "checked"), ("a3", "todo")]
    assert json.loads((paths.atelier / "plan.json").read_text(encoding="utf-8"))["aside"] == []  # reprise : oubliée


def test_a_photo_set_aside_before_retouch_goes_back_to_the_start_group(client, photos):
    """Avant la retouche (étape Trier), rien ne change : reprise, elle retourne au groupe de départ de son lot."""
    g = new_group(client, photos=[photos["a1"], photos["a2"]])
    client.patch(f"/api/atelier/photos/{photos['a2']}", json={"state": "discarded"})
    client.patch(f"/api/atelier/photos/{photos['a2']}", json={"state": "todo"})
    group = client.get(f"/api/atelier/groups/{g['id']}").json()
    assert [p["name"] for p in group["photos"]] == ["a1"]
