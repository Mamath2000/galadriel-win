"""Modèle de groupe de l'atelier (homelab#485) : groupe de départ, nom et date facultatifs, options portées par le
groupe, valeurs gardées par une photo qui change de groupe, reprise des plans antérieurs."""

import json

import pytest
from conftest import choose, inst, make_scan, open_lot, validate
from test_atelier_phone import exif, exported, phone_jpeg, run

from app.atelier import Atelier, Group, PartialDate, PhotoFile
from app.atelier.files import photo_id
from app.atelier.groups import PRESETS
from app.atelier.inbox import lot_id
from app.atelier.values import moved, regrouped, resolve, started
from app.metadata import exiftool_available

A, B = "2026-11 - tel", "2026-12 - scans"
needs_exiftool = pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")


def pid(key: str) -> str:
    return photo_id(key)


def put(paths, lot, *names, **data):
    d = paths.atelier / lot
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        make_scan(d / f"{n}.jpg", size=(120, 90))
        if data:
            (d / f"{n}.json").write_text(json.dumps({"version": 1, **data}))


def ids(lot, names):
    return [pid(f"{lot}/{n}") for n in names]


def groups(client):
    return {g["name"]: g for g in client.get("/api/atelier/plan").json()["groups"]}


def names(client, group):
    return "".join(p["name"] for p in client.get(f"/api/atelier/groups/{group['id']}").json()["photos"])


def create(client, **body):
    r = client.post("/api/atelier/groups", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def photo(client, key):
    return client.get(f"/api/atelier/photos/{pid(key)}").json()


def stored(paths, key) -> dict:
    p = paths.atelier / f"{key}.json"
    return json.loads(p.read_text()) if p.exists() else {}


# --- groupe de départ -------------------------------------------------------------------------------------------------


def test_every_photo_is_in_the_start_group_of_its_lot(paths, client):
    put(paths, A, "a", "b", "c")
    put(paths, B, "x")
    put(paths, B, "y", state="discarded")
    found = groups(client)
    assert list(found) == [A, B] and all(g["start"] and g["label"] is None for g in found.values())
    assert names(client, found[A]) == "abc" and names(client, found[B]) == "x"  # mise de côté : sans groupe
    assert photo(client, f"{B}/y")["group"] is None
    assert not (paths.atelier / "plan.json").exists()  # consulter n'écrit rien
    create(client, photos=ids(A, "b"))
    assert groups(client)[A]["id"] == found[A]["id"]  # écrit avec le même identifiant


def test_a_new_group_takes_a_number_and_the_emptied_ones_vanish(paths, client):
    put(paths, A, "a", "b", "c")
    put(paths, B, "x")
    g1 = create(client, photos=ids(A, "ca"))
    assert (g1["name"], g1["label"], g1["path"]) == ("Groupe 1", None, None)
    assert names(client, g1) == "ca"  # dans l'ordre donné
    assert create(client, photos=ids(A, "b"))["name"] == "Groupe 2"
    assert create(client, photos=ids(B, "x"))["name"] == "Groupe 1"  # numéros propres au lot
    assert A not in groups(client) and B not in groups(client)  # groupes de départ vidés
    # Un groupe sans rien de saisi disparaît avec sa dernière photo ; un groupe nommé reste.
    noel = create(client, label="Noël", photos=ids(A, "b"))
    assert sorted(g["name"] for g in client.get("/api/atelier/plan").json()["groups"]) == [
        "Groupe 1",
        "Groupe 1",
        "Noël",
    ]
    client.post(f"/api/atelier/groups/{g1['id']}/photos", json={"ids": ids(A, "b")})
    assert groups(client)["Noël"]["id"] == noel["id"] and groups(client)["Noël"]["photos"] == []


def test_photos_without_a_group_come_back_to_the_start_group(paths, client):
    put(paths, A, "a", "b", "c", "d")
    g = create(client, photos=ids(A, "abcd"))
    assert A not in groups(client)
    r = client.post(f"/api/atelier/groups/{g['id']}/photos/remove", json={"ids": ids(A, "d")})
    assert r.status_code == 200 and names(client, groups(client)[A]) == "d"
    client.patch(f"/api/atelier/photos/{pid(f'{A}/b')}", json={"state": "discarded"})
    assert photo(client, f"{A}/b")["group"] is None and names(client, g) == "ac"
    back = client.patch(f"/api/atelier/photos/{pid(f'{A}/b')}", json={"state": "todo"}).json()
    assert back["group"]["start"] and names(client, groups(client)[A]) == "bd"  # à sa place dans l'ordre du lot
    assert client.delete(f"/api/atelier/groups/{g['id']}").status_code == 204
    start = groups(client)[A]
    assert names(client, start) == "abcd"
    assert client.delete(f"/api/atelier/groups/{start['id']}").status_code == 409
    assert client.post(f"/api/atelier/groups/{start['id']}/photos/remove", json={"ids": ids(A, "a")}).status_code == 409


def test_a_named_start_group_is_a_group_like_any_other(paths, client):
    put(paths, A, "a", "b")
    start = groups(client)[A]
    r = client.patch(f"/api/atelier/groups/{start['id']}", json={"label": "Vacances"}).json()
    assert r["start"] is False and r["name"] == "Vacances" and r["blocked"]
    put(paths, A, "c")  # arrivée ensuite : un autre groupe de départ
    assert names(client, r) == "ab" and names(client, groups(client)[A]) == "c"
    assert groups(client)[A]["id"] != start["id"]


def test_the_lot_order_is_followed_by_its_start_group_only(paths, client):
    put(paths, A, "a", "b", "c", "d", "e")
    g = create(client, photos=ids(A, "ab"))
    r = client.put(f"/api/atelier/lots/{lot_id(A)}/order", json={"ids": ids(A, "ebdca")})
    assert r.status_code == 200
    assert names(client, groups(client)[A]) == "edc" and names(client, g) == "ab"


def test_new_photos_join_the_start_group_unless_its_retouch_has_begun(paths, client):
    inst(client.app).inbox.stable_seconds = 0
    inbox = paths.inbox / "tel"

    def arrive(*stems):
        import os
        from datetime import datetime

        inbox.mkdir(parents=True, exist_ok=True)
        for s in stems:
            make_scan(inbox / f"{s}.jpg", size=(120, 90))
            t = datetime(2026, 11, 1 + ord(s) - ord("a")).timestamp()
            os.utime(inbox / f"{s}.jpg", (t, t))
        assert open_lot(client, "")["phase"] == "done"

    arrive("b", "d")
    assert names(client, groups(client)[A]) == "bd"
    plan = json.loads((paths.atelier / "plan.json").read_text())
    assert [g["start"] for g in plan["groups"]] == [A]  # l'analyse l'écrit
    arrive("a", "c")
    assert names(client, groups(client)[A]) == "abcd"  # à leur date
    client.patch(f"/api/atelier/photos/{pid(f'{A}/a')}", json={"state": "checked"})
    arrive("e", "f")
    assert names(client, groups(client)[A]) == "abcd" and names(client, groups(client)["Groupe 1"]) == "ef"


# --- date et nom ------------------------------------------------------------------------------------------------------


@needs_exiftool
def test_the_date_comes_from_the_first_photo_unless_its_exif_is_erased(paths, client):
    d = paths.atelier / A
    phone_jpeg(d / "a.jpg", "2026:11:20 10:15:00")
    phone_jpeg(d / "b.jpg", "2026:11:22 10:15:00")
    phone_jpeg(d / "z.jpg", None)
    g = create(client, label="Week-end", photos=ids(A, "ab"))
    assert (g["date"], g["date_origin"], g["name"]) == ("2026-11-20", "exif", "2026-11-20 - Week-end")
    assert photo(client, f"{A}/b")["group"]["date"] == "2026-11-20"
    url = f"/api/atelier/groups/{g['id']}"
    assert client.put(f"{url}/order", json={"ids": ids(A, "ba")}).json()["date"] == "2026-11-22"  # suit l'ordre
    assert stored(paths, "plan")["groups"][-1]["date"] is None  # jamais figée
    client.patch(f"/api/atelier/photos/{pid(f'{A}/b')}", json={"date": "1987"})
    r = client.get(url).json()["group"]
    assert (r["date"], r["date_origin"]) == ("1987-xx-xx", "photo")
    client.patch(f"/api/atelier/photos/{pid(f'{A}/b')}", json={"date": None})
    # Numérisation : l'EXIF donne le jour du scan.
    choose(client, lot_id(A), "scans")
    r = client.get(url).json()["group"]
    assert (
        r["date"] is None and r["options"]["exif"] == "erase" and r["blocked"] == ["date manquante (l'année au moins)"]
    )
    r = client.patch(url, json={"date": "1990"}).json()
    assert (r["date"], r["date_origin"], r["blocked"]) == ("1990-xx-xx", "group", [])
    assert client.patch(url, json={"date": None}).json()["date"] is None  # redevient héritée
    assert create(client, photos=ids(A, "z"))["date"] is None  # première photo sans date


def test_a_group_without_a_name_or_a_year_is_not_exported(paths, client):
    put(paths, A, "a", "b", state="checked")
    choose(client, lot_id(A), "scans")
    g = create(client, label="Vacances", photos=ids(A, "a"))
    pre = client.get("/api/atelier/execute/preview").json()
    assert pre["ready"] == [] and pre["total"] == 0
    [pg] = client.get("/api/atelier/execute/preview", params={"group": g["id"]}).json()["groups"]
    assert pg["blocked"] == ["date manquante (l'année au moins)"] and pg["files"] == [] and pg["path"] is None
    start = groups(client)[A]["id"]
    assert len(client.get("/api/atelier/execute/preview", params={"group": start}).json()["groups"][0]["blocked"]) == 2
    if exiftool_available():
        r = client.post("/api/atelier/execute", json={"groups": [g["id"]]})
        assert r.status_code == 422 and "date manquante" in r.json()["detail"]
    client.patch(f"/api/atelier/groups/{g['id']}", json={"date": "1987"})
    assert client.get("/api/atelier/execute/preview").json()["ready"] == [g["id"]]


@needs_exiftool
def test_an_inherited_date_can_block_two_groups_for_the_same_folder(paths, client):
    for n in "ab":
        phone_jpeg(paths.atelier / A / f"{n}.jpg", "2026:11:20 10:15:00")
    choose(client, lot_id(A), "phone")
    g1 = create(client, label="Noël", photos=ids(A, "a"))
    g2 = create(client, label="noël", photos=ids(A, "b"))
    validate(client, lot_id(A))
    assert f"(lot {A}) vise le même dossier" in g2["blocked"][0]
    assert client.get("/api/atelier/execute/preview").json()["ready"] == []
    client.patch(f"/api/atelier/groups/{g2['id']}", json={"label": "Réveillon"})
    assert sorted(client.get("/api/atelier/execute/preview").json()["ready"]) == sorted([g1["id"], g2["id"]])


@needs_exiftool
def test_the_inherited_date_is_fixed_when_the_export_starts(paths, client, monkeypatch):
    """La première photo exportée quitte l'atelier : sans cela, celles qui restent viseraient un autre dossier."""
    from app.atelier import execute

    phone_jpeg(paths.atelier / A / "a.jpg", "2026:11:20 10:15:00")
    phone_jpeg(paths.atelier / A / "b.jpg", "2026:11:22 10:15:00")
    choose(client, lot_id(A), "phone")
    g = create(client, label="Week-end", photos=ids(A, "ab"))
    validate(client, lot_id(A))
    real = execute.write_photo

    def write(item, dest, et, ref):
        if item.entry.stem == "b":
            raise OSError("disque plein")
        return real(item, dest, et, ref)

    monkeypatch.setattr(execute, "write_photo", write)
    assert len(run(client)["groups"][0]["failed"]) == 1
    left = client.get(f"/api/atelier/groups/{g['id']}").json()["group"]
    assert left["path"] == "2026/2026-11-20 - Week-end" and left["photos"] == ids(A, "b") and left["first"] == 2


# --- options et priorité des valeurs ----------------------------------------------------------------------------------


@needs_exiftool
def test_group_options_decide_what_replaces_the_exif(paths, client):
    phone_jpeg(paths.atelier / A / "a.jpg", "2026:11:20 10:15:00")
    put_geo = {"place": "Paris", "geo": {"lat": 48.85, "lon": 2.35}}
    client.patch(f"/api/atelier/photos/{pid(f'{A}/a')}", json={"state": "checked"})
    options = {"exif": "keep", "write_date": True, "gps": "replace"}
    g = create(client, label="X", date="2026-12-24", photos=ids(A, "a"), options=options, **put_geo)
    assert g["options"] == {**PRESETS["phone"].model_dump(), **options}
    run(client)
    (f,) = exported(paths).values()
    m = exif(f, "-DateTimeOriginal", "-GPSLatitude", "-Make")
    assert m["DateTimeOriginal"].startswith("2026:12:24") and round(m["GPSLatitude"], 2) == 48.85
    assert m["Make"] == "Samsung"


@needs_exiftool
def test_the_exif_option_follows_each_photo(paths, client):
    """Un scan mis dans un groupe à EXIF gardé garde « EXIF effacé », et inversement."""
    for lot, n in ((A, "a"), (B, "x")):
        phone_jpeg(paths.atelier / lot / f"{n}.jpg", "2026:11:20 10:15:00")
        choose(client, lot_id(lot), "phone" if lot == A else "scans")
    g = create(client, label="Mélange", date="2026-11", photos=ids(A, "a"))
    assert g["options"]["exif"] == "keep"  # un groupe sans options prend celles du groupe d'origine
    client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": ids(B, "x"), "keep": False})
    assert "exif" not in stored(paths, f"{A}/a") and stored(paths, f"{B}/x")["exif"] == "erase"
    assert [p["kind"] for p in client.get(f"/api/atelier/groups/{g['id']}").json()["photos"]] == ["phone", "scans"]
    client.delete(f"/api/atelier/groups/{g['id']}")  # de retour chacune dans son lot, avec son option
    assert photo(client, f"{B}/x")["kind"] == "scans" and photo(client, f"{A}/a")["kind"] == "phone"
    keep = PRESETS["phone"].model_dump()
    g = create(client, label="Mélange", date="2026-11", photos=ids(A, "a") + ids(B, "x"), options=keep)
    validate(client, lot_id(A))
    run(client)
    made = sorted(exported(paths).values())
    assert [("Make" in exif(f, "-Make")) for f in made] == [True, False]


def test_a_photo_keeps_the_values_of_the_group_it_leaves(paths, client):
    put(paths, A, "a", "b", "c")
    g1 = create(
        client,
        label="Noël",
        date="1987-12-24",
        place="Bourges",
        geo={"lat": 47.08, "lon": 2.4},
        tags=[{"name": "fête"}],
        photos=ids(A, "abc"),
    )
    g2 = create(client, label="Été", date="1988-07", place="Carnac", tags=[{"name": "plage"}])
    url = f"/api/atelier/groups/{g2['id']}/photos"
    # Héritées en direct tant que la photo est dans le groupe : rien dans son JSON.
    client.patch(f"/api/atelier/groups/{g1['id']}", json={"date": "1987-12-25"})
    assert photo(client, f"{A}/a")["group"]["date"] == "1987-12-25" and not stored(paths, f"{A}/a")
    client.post(url, json={"ids": ids(A, "a")})
    client.post(url, json={"ids": ids(A, "b"), "keep": False})
    a, b = photo(client, f"{A}/a"), photo(client, f"{A}/b")
    assert a["inherited"] == {
        "date": "1987-12-25",
        "place": "Bourges",
        "geo": {"lat": 47.08, "lon": 2.4, "id": None, "label": None},
        "tags": [{"category": "theme", "name": "fête"}],
    }
    assert a["date"] is None and a["place"] is None  # distinct de ce qui est saisi sur la photo
    assert b["inherited"] is None
    client.patch(f"/api/atelier/groups/{g1['id']}", json={"date": "1999"})
    assert photo(client, f"{A}/a")["inherited"]["date"] == "1987-12-25"  # figé à la sortie
    # Renoncer aux valeurs gardées ne touche pas aux saisies ; de retour dans son groupe, la photo le suit à nouveau.
    client.patch(f"/api/atelier/photos/{pid(f'{A}/a')}", json={"place": "Vannes"})
    client.post(f"/api/atelier/groups/{g1['id']}/photos", json={"ids": ids(A, "a")})
    a = photo(client, f"{A}/a")
    assert a["inherited"] is None and a["place"] == "Vannes" and a["group"]["date"] == "1999-xx-xx"


@needs_exiftool
def test_a_photo_tells_what_will_be_written_and_where_it_comes_from(paths, client):
    """Retoucher affiche ce que l'export fera (homelab#488) : mêmes règles des deux côtés."""
    phone_jpeg(paths.atelier / A / "a.jpg", "2026:11:20 10:15:00")
    phone_jpeg(paths.atelier / A / "b.jpg", None, gps=False)
    geo = {"lat": 48.85, "lon": 2.35}
    g = create(client, label="X", date="2026-12-24", place="Paris", geo=geo, photos=ids(A, "ab"))

    def start(**options):
        r = client.post(f"/api/atelier/groups/{g['id']}/start", json={"options": options})
        assert r.status_code == 200, r.text

    def values(n):
        v = photo(client, f"{A}/{n}")["values"]
        place = round(v["geo"]["lat"], 2) if v["geo"] else None
        return v["date"], v["date_from"], v["place"], v["place_from"], place, v["geo_from"]

    start(exif="keep")
    assert values("a") == ("2026-11-20", "exif", "Paris", "group", 47.48, "exif")
    assert values("b") == ("2026-12-24", "group", "Paris", "group", 48.85, "group")  # l'EXIF n'a rien
    start(exif="keep", write_date=True, gps="replace")
    assert values("a") == ("2026-12-24", "group", "Paris", "group", 48.85, "group")
    start(exif="erase")
    assert values("a") == ("2026-12-24", "group", "Paris", "group", 48.85, "group")
    start(exif="keep")
    r = client.patch(f"/api/atelier/photos/{pid(f'{A}/a')}", json={"place": "Chez Mamie", "geo": None})
    assert r.json()["values"]["place_from"] == "photo"
    assert values("a") == ("2026-11-20", "exif", "Chez Mamie", "photo", 47.48, "exif")  # lieu sans GPS : EXIF gardé
    client.patch(f"/api/atelier/photos/{pid(f'{A}/a')}", json={"date": "1987-07"})
    assert values("a")[:2] == ("1987-07-xx", "photo")
    other = create(client, label="Y", date="1990")
    client.post(f"/api/atelier/groups/{other['id']}/photos", json={"ids": ids(A, "b")})
    assert values("b") == ("2026-12-24", "kept", "Paris", "kept", 48.85, "kept")


def test_starting_again_frames_only_the_photos_never_cropped(paths, client):
    """Les cadres existants ne sont pas recalculés ; une photo entière reprendra le cadre des nouvelles options."""
    put(paths, A, "a", "b", "c", crop_ratio="orig")
    corners = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]
    client.patch(f"/api/atelier/photos/{pid(f'{A}/b')}", json={"corners": corners})
    client.patch(f"/api/atelier/photos/{pid(f'{A}/c')}", json={"state": "checked"})
    choose(client, lot_id(A), "scans")
    assert photo(client, f"{A}/a")["crop_ratio"] is None
    b = photo(client, f"{A}/b")
    assert b["crop_ratio"] == "orig" and b["corners"] == corners
    assert photo(client, f"{A}/c")["crop_ratio"] == "orig"  # déjà validée


def test_value_priorities():
    old = Group(id="aaaaaa", date=PartialDate(year=1987), place="Bourges", options=PRESETS["phone"], label="A")
    new = Group(id="bbbbbb", date=PartialDate(year=1990), place="Carnac", options=PRESETS["scans"], label="B")
    data = moved(PhotoFile(), old, new)
    v = resolve(data, new)
    assert (v.date.year, v.write_date, v.place, v.write_gps) == (1987, False, "Bourges", False) and data.exif == "keep"
    v = resolve(data.model_copy(update={"date": PartialDate(year=1970)}), new)
    assert (v.date.year, v.write_date, v.place) == (1970, True, "Bourges")
    # Ce que l'ancien groupe ne disait pas vient du nouveau, mais ne remplace pas l'EXIF de la photo (homelab#490).
    bare = moved(PhotoFile(), old.model_copy(update={"date": None}), new)
    v = resolve(bare, new)
    assert (v.date.year, v.write_date, v.place) == (1990, False, "Bourges")


def test_a_group_never_replaces_the_exif_of_a_photo_from_elsewhere():
    """Deux groupes à EXIF gardé, celui d'arrivée écrit sa date et son GPS : la photo venue d'ailleurs garde les siens,
    tant qu'on ne lui demande pas de prendre ceux du groupe ou qu'on ne les modifie pas ensuite."""
    plain = Group(id="aaaaaa", options=PRESETS["phone"])
    writes = PRESETS["phone"].model_copy(update={"write_date": True, "gps": "replace"})
    new = Group(id="bbbbbb", date=PartialDate(year=1990), place="Carnac", options=writes)
    kept, taken = moved(PhotoFile(), plain, new), moved(PhotoFile(), plain, new, keep=False)
    assert (resolve(kept, new).write_date, resolve(kept, new).write_gps) == (False, False)
    assert (resolve(taken, new).write_date, resolve(taken, new).write_gps) == (True, True)
    assert resolve(regrouped(kept, new, {"date"}), new).write_date is True
    assert regrouped(kept, new, {"tags"}) == kept
    scans = new.model_copy(update={"options": PRESETS["scans"]})
    phone = moved(PhotoFile(), plain, scans)
    assert regrouped(phone, scans, {"date"}).exif == "keep"  # son option lui reste attachée


# --- reprise des plans de version 1 -----------------------------------------------------------------------------------


def test_a_version_1_plan_is_taken_over_without_loss(paths, client):
    put(paths, A, "a", "b", "c", state="checked")
    put(paths, B, "x", "y", state="checked")
    put(paths, "autre", "n")
    tag = {"category": "person", "name": "Paul"}
    old = {
        "version": 1,
        "groups": [
            {
                "id": "3f9a1c0b2d4e",
                "date": {"year": 1987, "month": 7, "day": None},
                "label": "Vacances",
                "place": "Carnac",
                "geo": {"lat": 47.58, "lon": -3.08, "id": 3028960, "label": "Carnac"},
                "tags": [tag],
                "photos": [f"{A}/b", f"{A}/a"],
            },
            {
                "id": "aaaaaaaaaaaa",
                "date": {"year": 1990, "month": None, "day": None},
                "label": "Mélange",
                "place": None,
                "geo": None,
                "tags": [],
                "photos": [f"{B}/x", f"{A}/c"],
            },
        ],
        "lots": {A: ["c", "b", "a"], B: ["y", "x"]},
        "kinds": {A: "phone", B: "scans"},
    }
    (paths.atelier / "plan.json").write_text(json.dumps(old))
    found = groups(client)
    g = found["1987-07-xx - Vacances"]
    assert (g["id"], g["place"], g["tags"], g["photos"]) == ("3f9a1c0b2d4e", "Carnac", [tag], ids(A, "ba"))
    assert g["options"] == PRESETS["phone"].model_dump()
    # Lots de profils différents, et photos encore au groupe de départ : options à choisir.
    mixed = found["1990-xx-xx - Mélange"]
    assert mixed["options"] is None and "options" in mixed["blocked"][0]
    assert names(client, found[B]) == "y" and found[B]["options"] is None
    lots = {x["name"]: x["preset"] for x in client.get("/api/atelier/lots").json()["lots"]}
    assert lots == {A: "phone", B: "scans", "autre": None}
    assert json.loads((paths.atelier / "plan.json").read_text()) == old  # rien d'écrit en consultation

    create(client, label="Noël", date="1987-12")
    new = json.loads((paths.atelier / "plan.json").read_text())
    assert new["version"] == 2 and new["lots"] == old["lots"] and new["presets"] == old["kinds"]
    assert json.loads((paths.atelier / "plan.v1.json").read_text()) == old  # gardé pour un retour en arrière
    create(client, label="Pâques", date="1988")
    assert json.loads((paths.atelier / "plan.v1.json").read_text()) == old
    assert Atelier(paths.atelier).lots() == sorted([A, B, "autre"])  # la copie n'est pas prise pour un lot


# --- trier et grouper (homelab#486) -----------------------------------------------------------------------------------


def lot(client, name):
    return client.get(f"/api/atelier/lots/{lot_id(name)}").json()


def lot_order(client, name):
    return "".join(p["name"] for p in lot(client, name)["photos"])


def test_a_lot_comes_with_its_groups(paths, client):
    put(paths, A, "a", "b", "c", "d")
    put(paths, B, "x")
    g = create(client, photos=ids(A, "cb"))
    both = create(client, label="Noël", photos=ids(A, "d") + ids(B, "x"))
    found = lot(client, A)["groups"]
    assert [x["name"] for x in found] == [A, "Groupe 1", "Noël"]  # celui de départ d'abord
    assert found[1]["id"] == g["id"] and found[1]["photos"] == ids(A, "cb")  # dans l'ordre du groupe
    assert found[2]["lots"] == 2
    assert [x["id"] for x in lot(client, B)["groups"]] == [both["id"]]


def test_the_lot_follows_the_order_of_its_groups(paths, client):
    put(paths, A, "a", "b", "c", "d", "e", "f")
    client.patch(f"/api/atelier/photos/{pid(f'{A}/c')}", json={"state": "discarded"})
    g = create(client, photos=ids(A, "bdf"))
    assert lot_order(client, A) == "abcdef"
    client.put(f"/api/atelier/groups/{g['id']}/order", json={"ids": ids(A, "fbd")})
    assert lot_order(client, A) == "afcbed"  # b, d et f échangent leurs places, les autres ne bougent pas
    client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": ids(A, "a")})
    assert names(client, g) == "fbda" and lot_order(client, A) == "fbcdea"
    start = groups(client)[A]
    assert names(client, start) == "e"


def test_photos_put_aside_come_back_in_the_chosen_group(paths, client):
    put(paths, A, "a", "b", "c", "d")
    g = create(client, label="Noël", place="Royan", photos=ids(A, "ab"))
    assert client.post("/api/atelier/photos/discard", json={"ids": ids(A, "bc")}).json() == {"discarded": 2}
    assert client.post("/api/atelier/photos/discard", json={"ids": ids(A, "b")}).json() == {"discarded": 0}
    assert names(client, g) == "a" and names(client, groups(client)[A]) == "d"
    b = photo(client, f"{A}/b")
    assert (b["state"], b["group"], b["inherited"]["place"]) == ("discarded", None, "Royan")
    r = client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": ids(A, "cb")})
    assert r.status_code == 200 and names(client, g) == "acb"
    b = photo(client, f"{A}/b")
    assert b["state"] == "todo" and b["inherited"] is None  # revenue dans le groupe quitté
    client.post("/api/atelier/photos/discard", json={"ids": ids(A, "c")})
    assert names(client, create(client, photos=ids(A, "c"))) == "c"
    assert client.post("/api/atelier/photos/discard", json={"ids": ["0" * 16]}).status_code == 404


def test_putting_aside_the_last_photo_removes_a_group_where_nothing_was_typed(paths, client):
    put(paths, A, "a", "b", "c")
    create(client, photos=ids(A, "a"))
    create(client, label="Noël", photos=ids(A, "b"))
    client.post("/api/atelier/photos/discard", json={"ids": ids(A, "ab")})
    assert sorted(groups(client)) == [A, "Noël"]
    create(client, photos=ids(A, "c"))
    client.patch(f"/api/atelier/photos/{pid(f'{A}/c')}", json={"state": "discarded"})
    assert sorted(groups(client)) == ["Noël"]


def test_nothing_is_put_aside_when_one_json_is_unreadable(paths, client):
    put(paths, A, "a", "b")
    (paths.atelier / A / "b.json").write_text("{")
    r = client.post("/api/atelier/photos/discard", json={"ids": ids(A, "ab")})
    assert r.status_code == 409 and photo(client, f"{A}/a")["state"] == "todo"


# --- début et annulation de la retouche (homelab#487) -----------------------------------------------------------------


def begin(client, group, options=None, **body):
    return client.post(f"/api/atelier/groups/{group['id']}/start", json={"options": options or {}, **body})


def test_starting_a_group_sets_its_options_for_all_its_photos(paths, client):
    put(paths, A, "a", "b", "c", "d")
    tags = [{"category": "theme", "name": "fête"}]
    old = create(client, label="Noël", date="1987", place="Bourges", tags=tags, options=PRESETS["phone"].model_dump())
    g = create(client, photos=ids(A, "a"), options=PRESETS["scans"].model_dump())
    client.post(f"/api/atelier/groups/{old['id']}/photos", json={"ids": ids(A, "bcd")})
    client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": ids(A, "bc")})
    assert stored(paths, f"{A}/b")["exif"] == "keep" and stored(paths, f"{A}/b")["inherited"]["place"] == "Bourges"

    r = begin(client, g, PRESETS["scans"].model_dump(), preset="scans", place="Royan", tags=[{"name": "plage"}])
    assert r.status_code == 200 and r.json()["options"]["exif"] == "erase" and r.json()["place"] == "Royan"
    b = photo(client, f"{A}/b")
    assert b["kind"] == "scans"  # l'option du groupe remplace celle attachée à la photo
    # Le lieu saisi passe avant celui de l'ancien groupe, sa date reste ; ses tags sont repris sur la photo.
    assert (b["inherited"]["date"], b["inherited"]["place"], b["inherited"]["tags"]) == ("1987-xx-xx", None, [])
    assert b["tags"] == tags
    assert lot(client, A)["lot"]["preset"] == "scans"  # proposé au groupe suivant


def test_a_photo_already_validated_is_not_changed_by_the_start():
    group = Group(options=PRESETS["scans"], place="Royan")
    old = Group(options=PRESETS["phone"], place="Bourges")
    data = moved(PhotoFile(state="checked"), old, group)
    assert data.exif == "keep" and started(data, group, {"place"}) == data


def test_starting_a_group_is_refused_before_anything_is_written(paths, client):
    put(paths, A, "a", "b")
    create(client, label="Noël", date="1987", photos=ids(A, "a"))
    g = create(client, photos=ids(A, "b"))
    assert begin(client, g, label="noël", date="1987").status_code == 409  # dossier déjà pris
    assert begin(client, g, {"crop": "rond"}).status_code == 422
    assert begin(client, g, preset="autre").status_code == 422
    assert client.post(f"/api/atelier/groups/{g['id']}/start", json={"label": "X"}).status_code == 422  # sans options
    assert begin(client, {"id": "0" * 12}).status_code == 404
    assert client.get(f"/api/atelier/groups/{g['id']}").json()["group"]["options"] is None


def test_a_group_is_started_once_a_photo_is_validated(paths, client):
    put(paths, A, "a", "b")
    g = groups(client)[A]
    assert g["started"] is False and begin(client, g).json()["started"] is False
    client.patch(f"/api/atelier/photos/{pid(f'{A}/a')}", json={"state": "checked"})
    assert groups(client)[A]["started"] is True


def test_cancelling_the_retouch_keeps_the_work_on_the_images(paths, client):
    put(paths, A, "a", "b", "c")
    corners = [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]]
    tag = {"category": "person", "name": "Paul"}
    old = create(client, date="1987", tags=[tag], photos=ids(A, "a"), options=PRESETS["scans"].model_dump())
    g = create(client, photos=ids(A, "b"))
    begin(client, g, label="Plage", date="2026-07", place="Royan", tags=[{"name": "été"}])
    client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": ids(A, "a")})
    assert old["options"]["exif"] == "erase" and stored(paths, f"{A}/a")["exif"] == "erase"
    patch = {"state": "checked", "corners": corners, "rotate": 90, "flip": True, "description": "Paul", "date": "1990"}
    for n in "ab":
        client.patch(f"/api/atelier/photos/{pid(f'{A}/{n}')}", json={**patch, "place": "Vannes"})

    r = client.post(f"/api/atelier/groups/{g['id']}/reset")
    assert r.status_code == 200
    body = r.json()
    assert (body["label"], body["date"], body["place"], body["options"]) == (None, None, None, None)
    assert body["started"] is False and body["unchecked"] == 2 and body["name"].startswith("Groupe ")
    assert [t["name"] for t in body["tags"]] == ["été"] and names(client, g) == "ba"
    for n in "ab":
        p = photo(client, f"{A}/{n}")
        assert (p["state"], p["date"], p["place"], p["inherited"]) == ("todo", None, None, None)
        assert (p["corners"], p["rotate"], p["flip"], p["description"]) == (corners, 90, True, "Paul")
        assert "exif" not in stored(paths, f"{A}/{n}")
    assert photo(client, f"{A}/a")["tags"] == [tag]  # ceux de l'ancien groupe ne sont pas perdus
    assert client.post("/api/atelier/groups/000000000000/reset").status_code == 404


@needs_exiftool
def test_a_group_without_options_is_not_exported(paths, client):
    """Sans ce blocage, l'EXIF serait effacé sans l'avoir demandé."""
    put(paths, A, "a", state="checked")
    g = create(client, label="Noël", date="1987", photos=ids(A, "a"))
    assert g["blocked"] == ["options de retouche à choisir (étape Retoucher)"]
    assert client.post("/api/atelier/execute", json={"groups": [g["id"]]}).status_code == 422
    assert begin(client, g).json()["blocked"] == []


# --- verrou, modification et fusion des groupes validés (homelab#490) -------------------------------------------------


def done(client, names_, preset="phone", lot_=A, **body):
    """Groupe validé : créé avec ces photos, options choisies, toutes ses photos validées."""
    g = create(client, photos=ids(lot_, names_))
    assert begin(client, g, PRESETS[preset].model_dump(), **body).status_code == 200
    assert client.post(f"/api/atelier/groups/{g['id']}/check").json()["updated"] == len(names_)
    return client.get(f"/api/atelier/groups/{g['id']}").json()["group"]


def add(client, group, photo_ids, **body):
    return client.post(f"/api/atelier/groups/{group['id']}/photos", json={"ids": photo_ids, **body})


def merge(client, target, *others, **body):
    return client.post(f"/api/atelier/groups/{target['id']}/merge", json={"groups": [g["id"] for g in others], **body})


def test_photos_do_not_enter_nor_leave_a_group_being_retouched(paths, client):
    put(paths, A, "a", "b", "c", "d", "e")
    busy = create(client, photos=ids(A, "ab"))
    begin(client, busy)
    client.patch(f"/api/atelier/photos/{pid(f'{A}/a')}", json={"state": "checked"})
    for r in (
        add(client, busy, ids(A, "c")),
        add(client, groups(client)[A], ids(A, "a")),
        client.post("/api/atelier/groups", json={"photos": ids(A, "b")}),
    ):
        assert r.status_code == 409 and "en retouche" in r.json()["detail"]
    url = f"/api/atelier/groups/{busy['id']}"
    assert client.post(f"{url}/photos/remove", json={"ids": ids(A, "a")}).status_code == 409
    assert client.delete(url).status_code == 409
    assert begin(client, busy, PRESETS["scans"].model_dump()).status_code == 409
    # Un groupe validé n'échange qu'avec d'autres groupes validés.
    one, two = done(client, "c", label="Un", date="1990"), done(client, "d", label="Deux", date="1991")
    for r in (add(client, one, ids(A, "e")), add(client, groups(client)[A], ids(A, "c"))):
        assert r.status_code == 409 and "validé" in r.json()["detail"]
    client.patch(f"/api/atelier/photos/{pid(f'{A}/e')}", json={"state": "discarded"})
    assert add(client, one, ids(A, "e")).status_code == 409  # mise de côté : pas validée
    assert add(client, one, ids(A, "d")).json()["unchecked"] == 0
    new = create(client, photos=ids(A, "cd"))  # un nouveau groupe de photos validées l'est aussi
    assert new["started"] and new["unchecked"] == 0 and new["options"] == one["options"]
    # Mettre de côté reste possible pendant la retouche.
    assert client.patch(f"/api/atelier/photos/{pid(f'{A}/b')}", json={"state": "discarded"}).status_code == 200
    assert two["name"].endswith("Deux")


def test_the_exif_and_crop_options_are_frozen_once_the_retouch_has_begun(paths, client):
    put(paths, A, "a")
    g = done(client, "a", label="Plage", date="2026-07-20")
    url = f"/api/atelier/groups/{g['id']}"
    for change in ({"exif": "erase"}, {"crop": "free"}, {"ratio": "3:2"}, {"detect": True}):
        r = client.patch(url, json={"options": {**g["options"], **change}})
        assert r.status_code == 409 and "en l'annulant" in r.json()["detail"], change
    assert client.patch(url, json={"options": None}).status_code == 409
    r = client.patch(url, json={"options": {**g["options"], "write_date": True, "gps": "replace"}})
    assert r.status_code == 200 and r.json()["options"]["write_date"] is True
    assert r.json()["unchecked"] == 0


def test_editing_a_group_applies_to_its_photos_except_what_was_typed_on_them(paths, client):
    put(paths, A, "a", "b", "c")
    old = done(client, "ab", "scans", label="Noël", date="1987", place="Bourges", tags=[{"name": "fête"}])
    g = done(client, "c", "scans", label="Plage", date="1990", place="Royan", tags=[{"name": "plage"}])
    client.patch(f"/api/atelier/photos/{pid(f'{A}/b')}", json={"place": "Vannes"})
    assert merge(client, g, old).status_code == 200
    assert photo(client, f"{A}/a")["values"]["date"] == "1987-xx-xx"  # gardée à la fusion
    url = f"/api/atelier/groups/{g['id']}"
    client.patch(url, json={"label": "Plages", "date": "1990", "place": "Royan"})  # mêmes date et lieu
    assert photo(client, f"{A}/a")["values"]["date"] == "1987-xx-xx"
    client.patch(url, json={"date": "1991", "place": "Carnac"})
    a, b = photo(client, f"{A}/a"), photo(client, f"{A}/b")
    assert (a["values"]["date"], a["values"]["place"]) == ("1991-xx-xx", "Carnac")
    assert (b["values"]["date"], b["values"]["place"]) == ("1991-xx-xx", "Vannes")  # saisi sur la photo
    assert [t["name"] for t in a["inherited"]["tags"]] == ["fête"]  # pas modifiés
    client.patch(url, json={"tags": [{"name": "mer"}]})
    a = photo(client, f"{A}/a")
    assert a["inherited"] is None and [t["name"] for t in a["tags"]] == ["fête"]


def test_merging_validated_groups(paths, client):
    put(paths, A, "a", "b", "c", "d")
    put(paths, B, "x", "y")
    g = done(client, "b", label="Plage", date="2026-07-20", place="Royan")
    other = done(client, "a", label="Marché", date="2026-07-24", tags=[{"name": "marché"}])
    scans = done(client, "xy", "scans", lot_=B, label="Noël", date="1987", place="Poitiers")
    r = merge(client, g, scans, other)
    assert r.status_code == 200
    body = r.json()
    assert body["photos"] == ids(A, "b") + ids(B, "xy") + ids(A, "a") and body["lots"] == 2
    assert (body["name"], body["place"], body["options"]) == (g["name"], "Royan", g["options"])
    assert body["unchecked"] == 0 and {x["id"] for x in groups(client).values()}.isdisjoint({scans["id"], other["id"]})
    x, a = photo(client, f"{B}/x"), photo(client, f"{A}/a")
    assert x["kind"] == "scans" and (x["values"]["date"], x["values"]["place"]) == ("1987-xx-xx", "Poitiers")
    assert a["kind"] == "phone" and [t["name"] for t in a["inherited"]["tags"]] == ["marché"]
    # Refus : rien à réunir, groupe inconnu ou pas validé.
    assert merge(client, g, g).status_code == 422
    assert merge(client, g, {"id": "0" * 12}).status_code == 404
    r = merge(client, g, groups(client)[A])
    assert r.status_code == 409 and "pas validé" in r.json()["detail"]


def test_merging_with_the_values_of_the_target(paths, client):
    put(paths, A, "a", "b")
    g = done(client, "a", "scans", label="Plage", date="1990", place="Royan")
    merge(client, g, done(client, "b", "scans", label="Noël", date="1987", place="Poitiers"), keep=False)
    b = photo(client, f"{A}/b")
    assert b["inherited"] is None and (b["values"]["date"], b["values"]["place"]) == ("1990-xx-xx", "Royan")


@needs_exiftool
def test_phone_photos_merged_with_scans_keep_their_exif(paths, client):
    """Sans cela, les photos du téléphone prendraient la date et le GPS des numérisations (homelab#490)."""
    phone_jpeg(paths.atelier / A / "a.jpg", "2026:11:20 10:15:00")
    put(paths, B, "x")
    scans = done(client, "x", "scans", lot_=B, label="Noël", date="1987-12-24", place="Paris")
    client.patch(f"/api/atelier/groups/{scans['id']}", json={"place": "Paris", "geo": {"lat": 48.85, "lon": 2.35}})
    assert merge(client, scans, done(client, "a")).status_code == 200
    v = photo(client, f"{A}/a")["values"]
    assert (v["date"], v["date_from"], v["geo_from"]) == ("2026-11-20", "exif", "exif")
    run(client)
    made = [
        exif(f, "-DateTimeOriginal", "-GPSLatitude", "-Make") for f in sorted((paths.library / "1987").rglob("*.jpg"))
    ]
    assert made[0]["DateTimeOriginal"].startswith("1987") and "Make" not in made[0]
    assert made[1]["DateTimeOriginal"].startswith("2026:11:20 10:15") and round(made[1]["GPSLatitude"], 2) == 47.48


def test_cancelling_the_retouch_of_merged_groups_splits_them_by_lot(paths, client):
    """Trier ne modifie que les groupes d'un seul lot : sans cela, plus rien ne permettrait de le découper."""
    put(paths, A, "a", "b")
    put(paths, B, "x")
    g = done(client, "ab", label="Plage", date="2026", tags=[{"name": "été"}])
    merge(client, g, done(client, "x", lot_=B, label="Noël", date="1987"))
    body = client.post(f"/api/atelier/groups/{g['id']}/reset").json()
    assert body["photos"] == ids(A, "ab") and body["lots"] == 1 and not body["started"]
    (split,) = lot(client, B)["groups"]
    assert split["photos"] == ids(B, "x") and split["options"] is None and split["unchecked"] == 1
    assert [t["name"] for t in split["tags"]] == ["été"] and split["name"].startswith("Groupe ")


# --- zone d'attente (homelab#491) -------------------------------------------------------------------------------------


def wait_(client, photo_ids):
    return client.post("/api/atelier/waiting", json={"ids": photo_ids})


def waiting(client):
    return client.get("/api/atelier/plan").json()["waiting"]


def test_photos_wait_outside_any_group(paths, client):
    put(paths, A, "a", "b", "c", "d")
    g = done(client, "ab", "scans", label="Noël", date="1987", place="Bourges", tags=[{"name": "fête"}])
    assert wait_(client, ids(A, "b")).json() == {"waiting": ids(A, "b")}
    assert wait_(client, ids(A, "ba")).json() == {"waiting": ids(A, "ba")}  # déjà en attente : y reste
    body = groups(client)
    assert body[g["name"]]["photos"] == [] and A in body  # nommé : il reste, vide ; rien au groupe de départ
    assert body[A]["photos"] == ids(A, "cd")
    b = photo(client, f"{A}/b")
    assert b["group"] is None and b["waiting"] == {"group": g["id"], "name": g["name"]} and b["kind"] == "scans"
    assert (b["values"]["date"], b["values"]["place"]) == ("1987-xx-xx", "Bourges")
    # Relu sur le disque, et inchangé dans le JSON de la photo.
    assert [w.photo for w in Atelier(paths.atelier).read_plan().waiting] == [f"{A}/b", f"{A}/a"]
    assert stored(paths, f"{A}/b")["state"] == "checked" and not stored(paths, f"{A}/b").get("exif")
    # Reposées dans un nouveau groupe : il reprend les options de l'ancien, il est validé.
    new = create(client, photos=ids(A, "ab"))
    assert new["started"] and new["unchecked"] == 0 and new["options"] == g["options"] and waiting(client) == []


def test_only_validated_photos_wait(paths, client):
    put(paths, A, "a", "b", "c", "d", "e")
    busy = create(client, photos=ids(A, "ab"))
    begin(client, busy)
    client.patch(f"/api/atelier/photos/{pid(f'{A}/a')}", json={"state": "checked"})
    ok = done(client, "cd", label="Plage", date="1990")
    client.patch(f"/api/atelier/photos/{pid(f'{A}/d')}", json={"state": "discarded"})
    for bad in (ids(A, "a"), ids(A, "e"), ids(A, "d"), ids(A, "ce")):  # en retouche, à trier, mise de côté, mélange
        assert wait_(client, bad).status_code == 409, bad
    assert wait_(client, ["0" * 16]).status_code == 404
    assert waiting(client) == [] and groups(client)[ok["name"]]["photos"] == ids(A, "c")
    assert wait_(client, ids(A, "c")).status_code == 200
    # Elles ne se reposent pas dans un groupe à retoucher, et ne se remettent pas à vérifier.
    for g in (busy, groups(client)[A]):
        assert add(client, g, ids(A, "c")).status_code == 409
    r = client.patch(f"/api/atelier/photos/{pid(f'{A}/c')}", json={"state": "todo"})
    assert r.status_code == 409 and "en attente" in r.json()["detail"]
    assert waiting(client) == ids(A, "c")
    # Une photo reposée dans le groupe qu'on avait vidé.
    assert add(client, ok, ids(A, "c")).json()["unchecked"] == 0 and waiting(client) == []


@needs_exiftool
@pytest.mark.parametrize("keep", [True, False])
@pytest.mark.parametrize("preset", ["phone", "scans"])
def test_waiting_changes_nothing_to_a_move(paths, client, keep, preset):
    """Passer par la zone d'attente donne le même résultat qu'un déplacement direct ; revenir, le même qu'avant."""
    phone_jpeg(paths.atelier / A / "a.jpg", "2026:11:20 10:15:00")
    phone_jpeg(paths.atelier / A / "b.jpg", "2026:11:20 10:15:00")
    put(paths, A, "c", "x", "y")
    source = done(client, "xabc", preset, label="Noël", date="1987", place="Bourges")
    if preset == "phone":
        options = {**source["options"], "write_date": True, "gps": "replace"}
        client.patch(f"/api/atelier/groups/{source['id']}", json={"options": options})
    target = done(client, "y", "phone", label="Plage", date="1990", place="Royan")
    before = stored(paths, f"{A}/c")
    wait_(client, ids(A, "bc"))
    add(client, source, ids(A, "c"))
    assert stored(paths, f"{A}/c") == before
    assert photo(client, f"{A}/c")["values"]["date"] == "1987-xx-xx"
    add(client, target, ids(A, "a"), keep=keep)
    add(client, target, ids(A, "b"), keep=keep)
    assert stored(paths, f"{A}/a") == stored(paths, f"{A}/b")
    assert photo(client, f"{A}/a")["values"] == photo(client, f"{A}/b")["values"]
    assert photo(client, f"{A}/b")["values"]["place"] == ("Bourges" if keep else "Royan")


def test_a_photo_keeps_its_exif_option_when_its_group_was_retouched_again(paths, client):
    put(paths, A, "a", "b")
    g = done(client, "ab", "scans", label="Noël", date="1987")
    wait_(client, ids(A, "b"))
    client.post(f"/api/atelier/groups/{g['id']}/reset")
    assert add(client, g, ids(A, "b")).status_code == 409  # à retoucher de nouveau
    begin(client, g, PRESETS["phone"].model_dump())
    client.post(f"/api/atelier/groups/{g['id']}/check")
    assert add(client, g, ids(A, "b")).status_code == 200
    assert photo(client, f"{A}/b")["kind"] == "scans" and photo(client, f"{A}/a")["kind"] == "phone"


def test_a_waiting_photo_put_aside_keeps_its_values(paths, client):
    put(paths, A, "a", "b", "c")
    done(client, "abc", "scans", label="Noël", date="1987", place="Bourges")
    wait_(client, ids(A, "abc"))
    client.patch(f"/api/atelier/photos/{pid(f'{A}/a')}", json={"state": "discarded"})
    client.post("/api/atelier/photos/discard", json={"ids": ids(A, "b")})
    assert waiting(client) == ids(A, "c")
    for n in "ab":
        data = stored(paths, f"{A}/{n}")
        assert data["exif"] == "erase" and data["inherited"]["place"] == "Bourges"


def test_a_waiting_photo_no_longer_validated_goes_back_to_the_start_group(paths, client):
    """JSON modifié ou fichier retiré à la main : elle serait sinon introuvable à l'écran."""
    put(paths, A, "a", "b")
    done(client, "ab", label="Noël", date="1987")
    wait_(client, ids(A, "ab"))
    (paths.atelier / A / "a.json").unlink()
    (paths.atelier / A / "b.jpg").unlink()
    (paths.atelier / A / "b.json").unlink()
    assert waiting(client) == [] and groups(client)[A]["photos"] == ids(A, "a")


@needs_exiftool
def test_waiting_photos_are_not_exported(paths, client):
    put(paths, A, "a", "b", "c")
    done(client, "abc", "scans", label="Noël", date="1987")
    wait_(client, ids(A, "b"))
    client.post("/api/atelier/photos/discard", json={"ids": ids(A, "c")})
    run(client)
    assert len(list(paths.library.rglob("*.jpg"))) == 1
    assert (paths.atelier / A / "b.jpg").exists() and not (paths.atelier / A / "a.jpg").exists()
    assert waiting(client) == ids(A, "b")  # son groupe, exporté, n'existe plus
    new = create(client, photos=ids(A, "b"), label="Suite", date="1987")
    assert new["options"]["exif"] == "erase" and not new["blocked"]


def test_archiving_a_lot_empties_its_waiting_photos(paths, client):
    put(paths, A, "a", "b")
    done(client, "ab", label="Noël", date="1987")
    wait_(client, ids(A, "a"))
    assert client.post(f"/api/atelier/lots/{lot_id(A)}/archive").status_code == 200
    assert Atelier(paths.atelier).read_plan().waiting == []


@needs_exiftool
def test_an_emptied_group_does_not_block_its_folder(paths, client):
    put(paths, A, "a", "b")
    old = done(client, "ab", "scans", label="Ninette", date="1984-11")
    wait_(client, ids(A, "ab"))
    new = create(client, photos=ids(A, "ab"), label="Ninette")  # date gardée par ses photos, donc même dossier
    assert new["path"] == old["path"] and new["blocked"] == []
    run(client)  # la date héritée est inscrite dans le plan au début de l'export
    assert len(list((paths.library / old["path"]).glob("*.jpg"))) == 2
    assert client.get("/api/atelier/execute").json()["status"]["warnings"] == []
