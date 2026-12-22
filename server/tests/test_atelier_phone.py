"""Photos du téléphone dans l'atelier (homelab#415) : nature du lot, ordre par date de prise de vue, EXIF d'origine
gardé, GPS de la photo prioritaire, export sans ré-encodage, rotation par l'orientation seule."""

import json
import subprocess
from pathlib import Path

import numpy as np
import pytest
from conftest import choose, inst, make_linear_dng, make_scan, open_lot, validate
from PIL import Image, ImageOps

from app.atelier.exif import describe
from app.atelier.files import photo_id
from app.atelier.inbox import lot_id
from app.images import orientation_for
from app.metadata import exiftool_available

pytestmark = pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")

LOT = "tel"
CORNERS = [[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8]]


def exif(path: Path, *tags: str) -> dict:
    out = subprocess.run(["exiftool", "-json", "-n", *tags, str(path)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)[0]


def phone_jpeg(path: Path, when: str | None, gps: bool = True, orientation: int = 1, size=(800, 600)) -> Path:
    """JPEG de téléphone : un dégradé asymétrique (une rotation se voit), EXIF d'appareil, date, GPS."""
    path.parent.mkdir(parents=True, exist_ok=True)
    a = np.zeros((size[1], size[0], 3), np.uint8)
    a[..., 0] = np.linspace(0, 255, size[0], dtype=np.uint8)[None, :]
    a[..., 1] = np.linspace(0, 255, size[1], dtype=np.uint8)[:, None]
    Image.fromarray(a).save(path, "JPEG", quality=90)
    args = ["-overwrite_original", "-Make=Samsung", "-Model=SM-S931B", "-FNumber=1.8", "-ISO=100"]
    if when:
        args.append(f"-DateTimeOriginal={when}")
    if gps:
        args += ["-GPSLatitude=47.48", "-GPSLatitudeRef=N", "-GPSLongitude=3.1", "-GPSLongitudeRef=W"]
    if orientation != 1:
        args.append(f"-Orientation#={orientation}")
    subprocess.run(["exiftool", *args, str(path)], check=True, capture_output=True)
    return path


def pid(stem: str) -> str:
    return photo_id(f"{LOT}/{stem}")


@pytest.fixture
def lot(paths, settings):
    d = paths.atelier / LOT
    phone_jpeg(d / "c.jpg", "2026:11:21 18:03:00")
    phone_jpeg(d / "a.jpg", "2026:11:20 10:15:00")
    phone_jpeg(d / "b.jpg", "2026:11:20 10:42:10", gps=False)
    phone_jpeg(d / "z.jpg", None, gps=False)  # sans date de prise de vue
    return d


def set_kind(client, kind="phone"):
    choose(client, lot_id(LOT), kind)


def check(paths, *stems, **extra):
    for s in stems:
        p = paths.atelier / LOT / f"{s}.json"
        data = json.loads(p.read_text()) if p.exists() else {"version": 1}
        p.write_text(json.dumps({**data, "state": "checked", **extra}))


def make_group(client, stems, **kw):
    g = client.post("/api/atelier/groups", json={"date": "2026-11-xx", "label": "Week-end", **kw}).json()
    r = client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": [pid(s) for s in stems]})
    assert r.status_code == 200, r.text
    return g


def run(client):
    assert client.post("/api/atelier/execute", json={"groups": None}).status_code == 202
    inst(client.app).plan_run.wait(60)
    st = client.get("/api/atelier/execute").json()
    assert st["running"] is False and st["status"]["error"] is None, st
    return st["status"]


def exported(paths) -> dict[str, Path]:
    return {p.name: p for p in sorted((paths.library / "2026").rglob("*.jpg"))}


# --- nature du lot, ordre par date de prise de vue ------------------------------------------------------------------


def test_the_options_of_a_group_tell_if_the_exif_is_kept(client, lot):
    def read() -> tuple[str | None, set[str]]:
        body = client.get(f"/api/atelier/lots/{lot_id(LOT)}").json()
        return body["lot"]["preset"], {p["kind"] for p in body["photos"]}

    assert read()[0] is None
    for preset in ("phone", "scans"):
        set_kind(client, preset)
        assert read() == (preset, {preset})


def test_photos_report_their_shot_in_phone_lots_only(client, lot):
    photos = {p["name"]: p for p in client.get(f"/api/atelier/lots/{lot_id(LOT)}").json()["photos"]}
    assert photos["a"]["taken"] is None and photos["a"]["gps"] is None  # lot de scans : EXIF non lu
    set_kind(client)
    photos = {p["name"]: p for p in client.get(f"/api/atelier/lots/{lot_id(LOT)}").json()["photos"]}
    assert photos["a"]["taken"] == "2026-11-20T10:15" and photos["a"]["gps"] is True
    assert photos["b"]["gps"] is False and photos["z"]["taken"] is None
    assert photos["a"]["exif"] == {"lat": 47.48, "lon": -3.1, "camera": "Samsung SM-S931B", "width": 800, "height": 600}
    assert photos["b"]["exif"]["lat"] is None  # affiché en lecture seule (homelab#477)


def test_sort_by_date_puts_undated_photos_last(client, lot):
    set_kind(client)
    r = client.post(f"/api/atelier/lots/{lot_id(LOT)}/sort-by-date")
    assert r.status_code == 200
    assert [p["name"] for p in r.json()["photos"]] == ["a", "b", "c", "z"]
    assert [p["rank"] for p in r.json()["photos"]] == [0, 1, 2, 3]


def test_opening_a_phone_lot_orders_it_by_date(paths, client, settings):
    inbox = paths.inbox / "vacances"
    phone_jpeg(inbox / "x.jpg", "2026:11:22 09:00:00")
    phone_jpeg(inbox / "y.jpg", "2026:11:20 09:00:00")
    inst(client.app).inbox.stable_seconds = 0  # fichiers déposés à l'instant : déjà stables
    lid = next(lot["id"] for lot in client.get("/api/atelier/inbox").json())
    job = open_lot(client, lid, {"kind": "phone"})
    assert job["phase"] == "done" and job["result"]["photos"] == 2 and job["total"] == 2  # vignettes faites
    body = client.get(f"/api/atelier/lots/{lot_id('2026-11 - vacances')}").json()
    assert body["lot"]["preset"] == "phone" and [p["name"] for p in body["photos"]] == ["y", "x"]


def test_new_photos_join_their_month_at_their_date_without_resorting(paths, client, settings):
    """Le lot du mois reste ouvert (homelab#480) : les photos arrivées ensuite s'y ajoutent « à vérifier », chacune
    avant la première photo datée après elle ; l'ordre réglé à la main est gardé. Nature appliquée à chaque mois."""
    inbox = paths.inbox / "tel"
    inst(client.app).inbox.stable_seconds = 0
    for stem, when in (("a", "09:00"), ("c", "11:00"), ("e", "13:00")):
        phone_jpeg(inbox / f"{stem}.jpg", f"2026:11:20 {when}:00")
    first = open_lot(client, lot_id("tel"), {"kind": "phone"})
    lid = lot_id("2026-11 - tel")
    assert first["atelier_lots"] == [lid]
    ids = {p["name"]: p["id"] for p in client.get(f"/api/atelier/lots/{lid}").json()["photos"]}
    order = client.put(f"/api/atelier/lots/{lid}/order", json={"ids": [ids[s] for s in "cae"]})  # c et a inversés
    assert order.status_code == 200
    assert validate(client, lid) == 3
    phone_jpeg(inbox / "d.jpg", "2026:11:20 12:00:00")
    phone_jpeg(inbox / "f.jpg", "2026:11:20 14:00:00")
    phone_jpeg(inbox / "b.jpg", "2026:11:20 10:00:00")
    phone_jpeg(inbox / "dec.jpg", "2026:12:01 08:00:00")
    job = open_lot(client, lot_id("tel"), {"kind": "phone"})
    assert job["phase"] == "done" and job["atelier_lots"] == [lid, lot_id("2026-12 - tel")]
    assert job["atelier_lot"] == lot_id("2026-12 - tel")  # le mois le plus récent
    assert [(o["lot"], o["merged"], o["photos"]) for o in job["result"]["lots"]] == [
        ("2026-11 - tel", True, 3),
        ("2026-12 - tel", False, 1),
    ]
    photos = client.get(f"/api/atelier/lots/{lid}").json()["photos"]
    assert [p["name"] for p in photos] == ["b", "c", "a", "d", "e", "f"]
    assert {p["name"]: p["state"] for p in photos} == {
        "a": "checked", "b": "todo", "c": "checked", "d": "todo", "e": "checked", "f": "todo"
    }  # fmt: skip
    assert client.get(f"/api/atelier/lots/{lot_id('2026-12 - tel')}").json()["lot"]["preset"] == "phone"


def test_the_options_of_a_new_lot_are_still_to_choose(paths, client, settings):
    inbox = paths.inbox / "scans"
    inbox.mkdir(parents=True)
    make_scan(inbox / "s.jpg", size=(300, 200))
    inst(client.app).inbox.stable_seconds = 0
    lid = next(lot["id"] for lot in client.get("/api/atelier/inbox").json())
    job = open_lot(client, lid)
    assert job["phase"] == "done"
    body = client.get(f"/api/atelier/lots/{job['atelier_lot']}").json()
    assert body["lot"]["preset"] is None and body["groups"][0]["options"] is None


# --- export : EXIF gardé, sans ré-encodage --------------------------------------------------------------------------


def test_untouched_phone_jpeg_is_copied_with_its_exif(paths, client, settings, lot):
    src = lot / "a.jpg"
    before = exif(src, "-Make", "-Model", "-FNumber", "-ISO", "-DateTimeOriginal", "-GPSLatitude", "-GPSLongitude")
    pixels = np.asarray(Image.open(src))
    set_kind(client)
    make_group(client, ["a", "b"], tags=[{"category": "theme", "name": "week-end"}], place="Quiberon")
    check(paths, "a", "b")
    run(client)
    out = exported(paths)
    assert len(out) == 2
    f = next(p for p in out.values() if p.name.endswith("001.jpg"))
    after = exif(f, "-Make", "-Model", "-FNumber", "-ISO", "-DateTimeOriginal", "-GPSLatitude", "-GPSLongitude")
    assert after == {**before, "SourceFile": str(f)}  # EXIF d'origine identique, date et GPS compris
    assert np.array_equal(np.asarray(Image.open(f)), pixels)  # pixels intacts : pas de ré-encodage
    assert exif(f, "-XMP-iptcCore:Location")["Location"] == "Quiberon"  # ce qu'on saisit s'ajoute
    assert "week-end" in str(exif(f, "-XMP-dc:Subject"))


def test_photo_gps_prevails_over_the_group_place(paths, client, settings, lot):
    set_kind(client)
    make_group(client, ["a", "b"], place="Paris", geo={"lat": 48.85, "lon": 2.35, "id": 2988507})
    check(paths, "a", "b")
    run(client)
    files = exported(paths)
    a, b = (files[n] for n in sorted(files))
    ga = exif(a, "-GPSLatitude", "-GPSLongitude")
    assert (round(ga["GPSLatitude"], 2), round(ga["GPSLongitude"], 2)) == (47.48, -3.1)  # la photo a ses coordonnées
    gb = exif(b, "-GPSLatitude", "-GPSLongitude")
    assert (round(gb["GPSLatitude"], 2), round(gb["GPSLongitude"], 2)) == (48.85, 2.35)  # sans GPS : celui du groupe
    assert exif(a, "-XMP-iptcCore:Location")["Location"] == "Paris"


def test_coordinates_typed_for_the_photo_replace_its_gps(paths, client, settings, lot):
    """« Modifier » (homelab#477) : ce qui est saisi pour la photo remplace son EXIF ; le lieu du groupe, lui, non."""
    set_kind(client)
    make_group(client, ["a"], place="Paris", geo={"lat": 48.85, "lon": 2.35, "id": 2988507})
    check(paths, "a", place="Lyon", geo={"lat": 45.76, "lon": 4.84})
    run(client)
    (f,) = exported(paths).values()
    g = exif(f, "-GPSLatitude", "-GPSLongitude")
    assert (round(g["GPSLatitude"], 2), round(g["GPSLongitude"], 2)) == (45.76, 4.84)
    assert exif(f, "-XMP-iptcCore:Location")["Location"] == "Lyon"


def test_exif_date_is_kept_but_a_photo_without_one_gets_the_group_date(paths, client, settings, lot):
    set_kind(client)
    make_group(client, ["a", "z"])
    check(paths, "a", "z")
    run(client)
    a, z = (exported(paths)[n] for n in sorted(exported(paths)))
    assert exif(a, "-DateTimeOriginal")["DateTimeOriginal"] == "2026:11:20 10:15:00"
    assert str(exif(z, "-DateTimeOriginal")["DateTimeOriginal"]).startswith("2026:11:01")  # date du groupe, mois seul


def test_a_photo_with_its_own_date_overrides_the_exif_date(paths, client, settings, lot):
    set_kind(client)
    make_group(client, ["a"], date="1987-07-xx")
    check(paths, "a", date={"year": 1987, "month": 7, "day": 14})
    run(client)
    (f,) = (paths.library / "1987").rglob("*.jpg")
    assert str(exif(f, "-DateTimeOriginal")["DateTimeOriginal"]).startswith("1987:07:14")


def test_scan_lots_still_lose_their_exif(paths, client, settings, lot):
    set_kind(client, "scans")
    make_group(client, ["a"])
    check(paths, "a")
    run(client)
    (f,) = exported(paths).values()
    assert "Make" not in exif(f, "-Make")


# --- rotation par l'orientation, recadrage ---------------------------------------------------------------------------


def test_rotation_only_changes_the_orientation_not_the_pixels(paths, client, settings, lot):
    src = lot / "a.jpg"
    pixels = np.asarray(Image.open(src))
    set_kind(client)
    make_group(client, ["a"])
    check(paths, "a", rotate=90)
    run(client)
    (f,) = exported(paths).values()
    assert np.array_equal(np.asarray(Image.open(f)), pixels)  # pixels intacts
    assert exif(f, "-Orientation")["Orientation"] == 6
    assert ImageOps.exif_transpose(Image.open(f)).size == (600, 800)  # affichée en portrait


@pytest.mark.parametrize("base", [1, 3, 6, 8])
@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
@pytest.mark.parametrize("flip", [False, True])
def test_orientation_for_matches_a_real_rotation(base, rotate, flip):
    probe = Image.new("L", (3, 2))
    probe.putdata([10, 20, 30, 40, 50, 60])
    from app.dng import _apply_orientation
    from app.images import rotate_image

    want = rotate_image(_apply_orientation(probe, base), rotate)
    if flip:
        want = ImageOps.mirror(want)
    got = _apply_orientation(probe, orientation_for(base, rotate, flip))
    assert got.size == want.size and got.tobytes() == want.tobytes()


def test_rotation_follows_an_existing_exif_orientation(paths, client, settings):
    d = paths.atelier / LOT
    src = phone_jpeg(d / "p.jpg", "2026:11:20 10:00:00", orientation=6)  # prise en portrait, stockée couchée
    expected = ImageOps.exif_transpose(Image.open(src)).transpose(Image.Transpose.ROTATE_180)  # avant l'archivage
    set_kind(client)
    make_group(client, ["p"])
    check(paths, "p", rotate=180)
    run(client)
    (f,) = exported(paths).values()
    # affichage final = affichage d'origine tourné de 180°
    assert np.array_equal(np.asarray(ImageOps.exif_transpose(Image.open(f))), np.asarray(expected))


def test_cropped_phone_photo_is_reencoded_but_keeps_its_exif(paths, client, settings, lot):
    set_kind(client)
    make_group(client, ["a"])
    check(paths, "a", corners=CORNERS)
    run(client)
    (f,) = exported(paths).values()
    e = exif(f, "-Make", "-Model", "-DateTimeOriginal", "-GPSLatitude", "-Orientation", "-ExifImageWidth")
    assert e["Make"] == "Samsung" and e["DateTimeOriginal"] == "2026:11:20 10:15:00"
    assert round(e["GPSLatitude"], 2) == 47.48 and e["Orientation"] == 1
    assert Image.open(f).size == (480, 360)  # 60 % de l'image
    assert "ExifImageWidth" not in e  # taille d'origine non recopiée


def test_black_and_white_phone_photo_is_reencoded(paths, client, settings, lot):
    set_kind(client)
    make_group(client, ["a"])
    check(paths, "a", bw=True)
    run(client)
    (f,) = exported(paths).values()
    assert Image.open(f).mode == "L" and exif(f, "-Make")["Make"] == "Samsung"


def test_export_summary_tells_what_is_kept(paths, client, settings, lot):
    set_kind(client)
    g = make_group(client, ["a", "b"])
    check(paths, "a", "b", corners=None)
    check(paths, "b", corners=CORNERS)
    files = {
        f["name"]: f for f in client.get(f"/api/atelier/execute/preview?group={g['id']}").json()["groups"][0]["files"]
    }
    assert files["a"]["phone"] and files["a"]["copied"]
    assert files["b"]["phone"] and not files["b"]["copied"]


# --- toutes les données EXIF, en lecture seule (homelab#489) --------------------------------------------------------


def exif_rows(client, stem: str) -> tuple[dict, dict[str, dict[str, str]], dict[str, str]]:
    r = client.get(f"/api/atelier/photos/{pid(stem)}/exif")
    assert r.status_code == 200, r.text
    body = r.json()
    sections = {s["title"]: {x["name"]: x["value"] for x in s["rows"]} for s in body["sections"]}
    return body, sections, {x["name"]: x["value"] for s in body["others"] for x in s["rows"]}


def test_all_the_exif_is_shown_by_section(client, lot):
    f = lot / "a.jpg"
    tags = ["-ExposureTime=1/1250", "-FocalLength=6.81", "-FocalLengthIn35mmFormat=24", "-GPSAltitude=6",
            "-GPSAltitudeRef=0", "-OffsetTimeOriginal=+02:00", "-UserComment=à la plage"]  # fmt: skip
    subprocess.run(["exiftool", "-overwrite_original", *tags, str(f)], check=True, capture_output=True)
    before = f.read_bytes()
    body, sections, others = exif_rows(client, "a")
    assert body["file"] == "a.jpg" and list(sections) == ["Prise de vue", "Appareil", "Position", "Fichier"]
    assert sections["Prise de vue"] == {
        "Date et heure": "2026:11:20 10:15:00 +02:00",
        "Temps de pose": "1/1250 s",
        "Ouverture": "f/1,8",
        "Sensibilité": "ISO 100",
        "Focale": "6,81 mm (24 mm équiv.)",
    }
    assert sections["Appareil"] == {"Marque": "Samsung", "Modèle": "SM-S931B"}
    assert sections["Position"] == {"Latitude": "47,48 N", "Longitude": "3,1 O", "Altitude": "6 m"}
    assert sections["Fichier"]["Dimensions"] == "800 × 600 px" and sections["Fichier"]["Format"] == "JPEG"
    assert "à la plage" in others.values()
    assert f.read_bytes() == before and not (lot / "a.json").exists()  # lecture seule


def test_the_exif_never_tells_where_the_file_is_on_the_server(client, lot, paths):
    text = client.get(f"/api/atelier/photos/{pid('a')}/exif").text
    assert str(paths.atelier) not in text and "rw-" not in text and "inode" not in text


def test_the_exif_is_shown_even_if_the_export_erases_it(client, lot):
    set_kind(client, "scans")
    assert exif_rows(client, "a")[1]["Appareil"]["Modèle"] == "SM-S931B"
    assert exif_rows(client, "z")[1]["Position"] == {}  # rien à montrer : section vide


def test_the_exif_is_the_one_the_export_copies(client, lot):
    """RAW et JPEG : l'export recopie l'EXIF du JPEG, même si c'est le RAW qui est développé."""
    make_linear_dng(lot / "a.dng")
    assert client.patch(f"/api/atelier/photos/{pid('a')}", json={"source": "raw"}).json()["source"] == "raw"
    assert exif_rows(client, "a")[0]["file"] == "a.jpg"


def test_an_unreadable_photo_has_no_exif(client, lot):
    (lot / "a.jpg").write_bytes(b"pas une image")
    assert client.get(f"/api/atelier/photos/{pid('a')}/exif").status_code == 422
    assert client.get("/api/atelier/photos/inconnue/exif").status_code == 404


def test_long_and_binary_values_are_cut():
    meta = {
        "IFD1:ThumbnailImage": {"desc": "Vignette", "val": "(Binary data 63815 bytes, use -b option to extract)"},
        "XMP-x:History": {"desc": "Historique", "val": "x" * 5000},
        "XMP-dc:Subject": {"val": ["Léa", "Paul"]},
    }
    rows = [x for s in describe(meta)["others"] for x in s["rows"]]
    assert rows[0] == {"name": "Vignette", "value": "Données binaires (63 815 octets)"}
    assert len(rows[1]["value"]) == 2001 and rows[2] == {"name": "Subject", "value": "Léa, Paul"}
