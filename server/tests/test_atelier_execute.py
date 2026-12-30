import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest
from conftest import authed, inst, make_scan, make_slide
from PIL import Image
from sqlalchemy import select

from app.atelier import execute
from app.atelier.files import photo_id
from app.atelier.groups import PRESETS
from app.db import Database
from app.db.models import DatePrecision, Photo
from app.library import Scanner
from app.library.writer import write_lock
from app.main import create_app
from app.metadata import exiftool_available

pytestmark = pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")

LOT = "2026-11-28 14h05"
SCANS = PRESETS["scans"].model_dump()
CORNERS = [[0.125, 0.122], [0.875, 0.122], [0.875, 0.878], [0.125, 0.878]]  # cadre de make_slide


def put(paths, lot, name, maker=make_scan, **data):
    d = paths.atelier / lot
    d.mkdir(parents=True, exist_ok=True)
    maker(d / f"{name}.jpg")
    if data:
        (d / f"{name}.json").write_text(json.dumps({"version": 1, **data}))
    return photo_id(f"{lot}/{name}")


def group(client, ids, **kw):
    g = client.post(
        "/api/atelier/groups", json={"date": "1987-07-xx", "label": "Vacances", "options": SCANS, **kw}
    ).json()
    if ids:
        r = client.post(f"/api/atelier/groups/{g['id']}/photos", json={"ids": ids})
        assert r.status_code == 200, r.text
    return g


def named(client):
    """Groupes du plan, sans ceux de départ."""
    return [g for g in client.get("/api/atelier/plan").json()["groups"] if not g["start"]]


def run(client, groups=None):
    r = client.post("/api/atelier/execute", json={"groups": groups})
    assert r.status_code == 202, r.text
    inst(client.app).plan_run.wait(60)
    st = client.get("/api/atelier/execute").json()
    assert st["running"] is False and st["status"]["error"] is None, st
    return st["status"]


def meta(path):
    out = subprocess.run(["exiftool", "-json", "-G", "-a", str(path)], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)[0]


def test_export_group(paths, client, settings):
    a = put(
        paths, LOT, "a", make_slide, state="checked", corners=CORNERS, rotate=90, bw=True, description="Sur la jetée"
    )
    b = put(
        paths,
        LOT,
        "b",
        state="checked",
        date={"year": 1987, "month": 7, "day": 14},
        place="Quiberon",
        tags=[{"category": "person", "name": "Paul"}, {"category": "theme", "name": "plage"}],
    )
    c = put(paths, LOT, "c")  # à vérifier : reste dans l'atelier et dans le groupe
    put(paths, LOT, "d")  # hors groupe
    g = group(
        client,
        [b, a, c],
        place="Bretagne",
        geo={"lat": 47.48, "lon": -3.12, "id": 2979683},
        tags=[{"category": "theme", "name": "vacances"}, {"name": "Plage"}],
    )

    pre = client.get("/api/atelier/execute/preview", params={"group": g["id"]}).json()
    assert pre["ready"] == []  # une photo à vérifier : le groupe n'est pas prêt
    [pg] = pre["groups"]
    assert [f["file"] for f in pg["files"]] == ["1987-07-xx - Vacances - 001.jpg", "1987-07-xx - Vacances - 002.jpg"]
    assert pg["files"][0]["date"] == "1987-07-14" and pg["files"][0]["place"] == "Quiberon"
    assert pg["files"][1]["date"] == "1987-07-xx" and pg["files"][1]["place"] == "Bretagne"
    assert pg["skipped"] == [{"id": c, "name": "c", "reason": "à vérifier"}]

    st = run(client, [g["id"]])
    [res] = st["groups"]
    assert [x["file"] for x in res["exported"]] == [
        "1987-07-xx - Vacances - 001.jpg",
        "1987-07-xx - Vacances - 002.jpg",
    ]
    assert res["failed"] == [] and st["warnings"] == []

    folder = paths.library / "1987" / "1987-07-xx - Vacances"
    first, second = folder / "1987-07-xx - Vacances - 001.jpg", folder / "1987-07-xx - Vacances - 002.jpg"
    m = meta(first)
    assert "EXIF:Model" not in m  # EXIF du téléphone effacé
    assert m["XMP:DateCreated"] in ("1987:07:14", "1987-07-14")
    assert m["XMP:Location"] == "Quiberon"
    # Tags du groupe puis de la photo, sans doublon (« Plage » du groupe l'emporte sur « plage »).
    assert set(m["XMP:Subject"]) == {"vacances", "Plage", "Paul"} and "Personnes|Paul" in m["XMP:HierarchicalSubject"]
    assert "Composite:GPSLatitude" not in m  # lieu propre à la photo, sans coordonnées : pas de GPS
    m = meta(second)
    assert str(m["XMP:DateCreated"]) in ("1987:07", "1987-07") and m["XMP:Location"] == "Bretagne"
    gps = subprocess.run(
        ["exiftool", "-n", "-s3", "-GPSLatitude", "-GPSLongitude", str(second)], capture_output=True, text=True
    ).stdout.split()
    assert [round(float(v), 4) for v in gps] == [47.48, -3.12]  # coordonnées du lieu du groupe
    assert m["XMP:Description"] == "Sur la jetée"
    with Image.open(second) as img:  # recadrée, pivotée (portrait), noir et blanc
        assert img.mode == "L" and img.height > img.width and img.height < 1200

    # Index à jour sans scan.
    db: Database = inst(client.app).db
    with db.session() as s:
        rows = list(s.scalars(select(Photo).order_by(Photo.rel_path)))
        assert [p.rel_path.rsplit("/", 1)[1] for p in rows] == [first.name, second.name]
        assert rows[1].date_precision == DatePrecision.MONTH and rows[0].place == "Quiberon"
        assert {t.name for t in rows[0].tags} == {"vacances", "Plage", "Paul"}
        assert {t.name for t in rows[1].tags} == {"vacances", "Plage"}
        assert (round(rows[1].lat, 4), round(rows[1].lon, 4)) == (47.48, -3.12) and rows[0].lat is None
    assert (paths.thumbs / rows[0].uid[:2] / f"{rows[0].uid}-320.webp").is_file()

    # Archive : originaux et JSON ; l'atelier garde la photo à vérifier et celle hors groupe.
    assert sorted(p.name for p in run_dir(paths, LOT).iterdir()) == ["a.jpg", "a.json", "b.jpg", "b.json"]
    assert sorted(p.name for p in (paths.atelier / LOT).iterdir()) == ["c.jpg", "d.jpg"]
    plan = named(client)
    assert len(plan) == 1 and plan[0]["photos"] == [c] and plan[0]["first"] == 3


def test_a_photo_set_aside_leaves_the_plan_with_its_lot(paths, client, settings):
    """Photo mise de côté en retouche, puis groupe exporté : elle part à l'archive avec le lot et ne reste pas dans
    `aside` de plan.json, son groupe ayant disparu."""
    a = put(paths, LOT, "a", state="checked")
    b = put(paths, LOT, "b", state="checked")
    g = group(client, [a, b])
    assert client.patch(f"/api/atelier/photos/{b}", json={"state": "discarded"}).status_code == 200
    plan = json.loads((paths.atelier / "plan.json").read_text(encoding="utf-8"))
    assert plan["aside"] == [{"photo": f"{LOT}/b", "group": g["id"]}]

    run(client, [g["id"]])
    assert sorted(p.name for p in run_dir(paths, LOT).iterdir()) == ["a.jpg", "a.json", "b.jpg", "b.json"]
    assert not (paths.atelier / LOT).exists()
    plan = json.loads((paths.atelier / "plan.json").read_text(encoding="utf-8"))
    assert plan["aside"] == [] and all(gr["id"] != g["id"] for gr in plan["groups"])


def run_dir(paths, lot: str) -> Path:
    """Le dossier de l'unique exécution qui a archivé dans `archive/<lot>/` (homelab#507)."""
    (only,) = (paths.archive / lot).iterdir()
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}h\d{2}m\d{2}", only.name), only.name
    return only


def ordered(db):
    """Noms des fichiers dans l'ordre de la chronologie (date, puis identifiant)."""
    with db.session() as s:
        return [p.rel_path.rsplit(" - ", 1)[1] for p in s.scalars(select(Photo).order_by(Photo.taken_at, Photo.id))]


def test_same_date_order_follows_file_name(paths, client, settings, tmp_path):
    ids = [put(paths, LOT, n, state="checked") for n in ("z", "y", "x")]
    g = group(client, ids)
    run(client, [g["id"]])
    assert ordered(inst(client.app).db) == ["001.jpg", "002.jpg", "003.jpg"]  # index mis à jour directement
    db = Database(f"sqlite:///{tmp_path / 'fresh.db'}")
    db.upgrade()
    Scanner(db, paths.library, tmp_path / "thumbs", make_thumbs=False).scan()
    assert ordered(db) == ["001.jpg", "002.jpg", "003.jpg"]  # index reconstruit


def test_numbering_continues(paths, client, settings):
    folder = paths.library / "1987" / "1987-07-xx - Vacances"
    folder.mkdir(parents=True)
    make_scan(folder / "1987-07-xx - Vacances - 004.jpg")
    make_scan(folder / "autre.jpg")
    g = group(client, [put(paths, LOT, "a", state="checked")])
    pre = client.get("/api/atelier/execute/preview").json()
    assert pre["ready"] == [g["id"]] and pre["groups"][0]["exists"] is True and pre["groups"][0]["first"] == 5
    st = run(client)
    assert st["groups"][0]["exported"][0]["file"] == "1987-07-xx - Vacances - 005.jpg"
    assert client.get("/api/atelier/plan").json()["groups"] == []  # groupe exporté : retiré du plan


def test_ready_groups_and_discarded(paths, client, settings):
    a = put(paths, LOT, "a", state="checked")
    put(paths, LOT, "x", state="discarded")
    other = "2026-11-29 09h00"
    b = put(paths, other, "b", state="checked")
    put(paths, other, "y", state="discarded")
    put(paths, other, "t")  # lot pas fini : ses écartées restent
    (paths.atelier / LOT / "notes.txt").write_text("non pris en charge")
    from app.atelier.inbox import lot_id

    ids = [p["id"] for p in client.get(f"/api/atelier/lots/{lot_id(LOT)}").json()["photos"]]
    assert client.put(f"/api/atelier/lots/{lot_id(LOT)}/order", json={"ids": ids[::-1]}).status_code == 200
    g1 = group(client, [a])
    g2 = group(client, [b], label="Autre")
    client.post("/api/atelier/groups", json={"date": "1990", "label": "Vide", "options": SCANS})

    pre = client.get("/api/atelier/execute/preview").json()
    assert sorted(pre["ready"]) == sorted([g1["id"], g2["id"]])
    assert pre["discarded"] == [{"lot": LOT, "count": 1}] and pre["total"] == 2
    st = run(client)
    assert st["discarded"] == 1 and st["lots_removed"] == [LOT]
    assert not (paths.atelier / LOT).exists()
    assert sorted(p.name for p in run_dir(paths, LOT).iterdir()) == [
        "a.jpg",
        "a.json",
        "notes.txt",
        "x.jpg",
        "x.json",
    ]
    assert sorted(p.name for p in (paths.atelier / other).iterdir()) == ["t.jpg", "y.jpg", "y.json"]
    assert [g["label"] for g in named(client)] == ["Vide"]
    assert LOT not in json.loads((paths.atelier / "plan.json").read_text())["lots"]  # ordre du lot retiré


def test_failed_photo_stays(paths, client, settings, monkeypatch):
    a = put(paths, LOT, "a", state="checked")
    b = put(paths, LOT, "b", state="checked")
    g = group(client, [a, b])
    real = execute.render

    def render(entry):
        if entry.stem == "a":
            raise OSError("image tronquée")
        return real(entry)

    monkeypatch.setattr(execute, "render", render)
    st = run(client, [g["id"]])
    assert st["groups"][0]["failed"] == [{"id": a, "name": "a", "error": "image tronquée"}]
    assert st["groups"][0]["exported"][0]["file"] == "1987-07-xx - Vacances - 001.jpg"
    assert (paths.atelier / LOT / "a.jpg").is_file() and (paths.atelier / LOT / "a.json").is_file()
    assert client.get(f"/api/atelier/groups/{g['id']}").json()["group"]["photos"] == [a]
    assert not list((paths.library / "1987" / "1987-07-xx - Vacances").glob(".*"))  # pas de fichier temporaire


def test_never_overwrites(tmp_path):
    tmp, dest = tmp_path / ".t.jpg", tmp_path / "d.jpg"
    tmp.write_bytes(b"new")
    dest.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        execute.place_file(tmp, dest)
    assert dest.read_bytes() == b"old"


def test_refusals(paths, client, settings):
    assert client.post("/api/atelier/execute", json={"groups": None}).status_code == 422  # rien à exporter
    assert client.post("/api/atelier/execute", json={"groups": ["inconnu0"]}).status_code == 404
    g = group(client, [put(paths, LOT, "a", state="checked")])
    with write_lock(paths.library):  # scan ou écriture en cours
        assert client.post("/api/atelier/execute", json={"groups": [g["id"]]}).status_code == 409
    (paths.atelier / "plan.json").write_text("{")
    assert client.get("/api/atelier/execute/preview").status_code == 409


def test_status_before_any_run(settings):
    client = authed(create_app(settings))
    assert client.get("/api/atelier/execute").json() == {"running": False, "status": None}


def test_render_flip(paths, settings):
    """Miroir horizontal appliqué après la rotation : un coin rouge en haut à gauche passe en haut à droite."""
    from app.atelier import Atelier

    lot = paths.atelier / LOT
    lot.mkdir(parents=True)
    img = Image.new("RGB", (40, 20), (0, 0, 0))
    img.putpixel((0, 0), (255, 0, 0))
    img.save(lot / "f.png")
    (lot / "f.json").write_text(json.dumps({"version": 1, "flip": True}))
    out = execute.render(Atelier(paths.atelier).photo(f"{LOT}/f"))
    assert out.getpixel((39, 0)) == (255, 0, 0) and out.getpixel((0, 0)) == (0, 0, 0)
    (lot / "f.json").write_text(json.dumps({"version": 1, "flip": True, "rotate": 180}))  # miroir vertical
    out = execute.render(Atelier(paths.atelier).photo(f"{LOT}/f"))
    assert out.getpixel((0, 19)) == (255, 0, 0)


def test_export_develops_the_raw_with_its_settings(paths, settings):
    from conftest import make_linear_dng

    from app.atelier import Atelier

    d = paths.atelier / LOT
    d.mkdir(parents=True, exist_ok=True)
    make_linear_dng(d / "r.dng")
    (d / "r.json").write_text(json.dumps({"version": 1, "state": "checked", "raw": {"exposure": 1.5}}))
    plain, _ = execute.load_image_ex(d / "r.dng")
    (entry,) = Atelier(paths.atelier).photos(LOT)
    lit = execute.render(entry)
    assert lit.convert("L").resize((1, 1)).getpixel((0, 0)) > plain.convert("L").resize((1, 1)).getpixel((0, 0))


def test_archive_lot(paths, client, settings):
    a = put(paths, LOT, "a", state="checked")
    put(paths, LOT, "b")
    group(client, [a])
    lid = client.get("/api/atelier/lots").json()["lots"][0]["id"]
    r = client.post(f"/api/atelier/lots/{lid}/archive")
    assert r.status_code == 200
    assert r.json() == {"archived": 2, "warnings": []}
    assert client.get("/api/atelier/lots").json()["lots"] == []
    assert not (paths.atelier / LOT).exists()
    assert {p.name for p in run_dir(paths, LOT).iterdir()} == {
        "a.jpg",
        "a.json",
        "b.jpg",
    }  # b : jamais modifiée, pas de JSON
    assert client.get("/api/atelier/plan").json()["groups"] == []
    assert client.post(f"/api/atelier/lots/{lid}/archive").status_code == 404


# --- référence à l'original (homelab#521) ----------------------------------------------------------------------------


def reference(path):
    m = meta(path)
    return m.get("XMP:DerivedFromFilePath"), m.get("XMP:DerivedFromDocumentID")


def expected(paths, archived: Path):
    sha = hashlib.sha256(archived.read_bytes()).hexdigest()
    return archived.relative_to(paths.archive).as_posix(), f"sha256:{sha}"


@pytest.mark.parametrize(
    "exif, data",
    [("erase", {}), ("keep", {"corners": CORNERS}), ("keep", {})],
    ids=["effacé", "gardé et rendu", "copié tel quel"],
)
def test_the_export_points_to_its_original(paths, client, exif, data):
    lot = "2019 › Noël, [chez] {Zoé}"  # séparateurs des structures d'exiftool, accents
    a = put(paths, lot, "a", make_slide, state="checked", **data)
    source = paths.atelier / lot / "a.jpg"
    other = "-XMP-xmpMM:DerivedFrom={DocumentID=autre,InstanceID=autre,FilePath=C:/ailleurs.psd}"
    subprocess.run(["exiftool", "-overwrite_original", other, str(source)], check=True, capture_output=True)
    run(client, [group(client, [a], options={**SCANS, "exif": exif})["id"]])
    (out,) = (paths.library / "1987").rglob("*.jpg")
    assert reference(out) == expected(paths, run_dir(paths, lot) / "a.jpg")
    assert "XMP:DerivedFromInstanceID" not in meta(out)  # rien de la référence d'un autre logiciel

    # Gardée quand on modifie ensuite la photo (un renommage ne touche pas au contenu).
    before = reference(out)
    [photo] = client.get("/api/library/photos").json()["items"]
    r = client.patch(f"/api/library/photos/{photo['uid']}", json={"description": "Au salon", "rotate": 90})
    assert r.status_code == 200, r.text
    assert meta(out)["XMP:Description"] == "Au salon" and reference(out) == before


SAMSUNG = b"\x00\x00\xe0\x08\x12\x00\x00\x00" + b"Panorama_Shot_Info" * 2
SAMSUNG += b"SEFH" + b"".join(n.to_bytes(4, "little") for n in (107, 1, 0x08E00000, 44, 44, 24)) + b"SEFT"


def test_a_jpeg_without_end_marker_is_copied_with_one(paths, client):
    """Panorama Samsung sans EOI : exiftool refuse d'y écrire. Pixels et original inchangés."""
    a = put(paths, LOT, "a", make_slide, state="checked")
    source = paths.atelier / LOT / "a.jpg"
    whole = source.read_bytes()
    assert whole.endswith(b"\xff\xd9")
    source.write_bytes(whole[:-2] + SAMSUNG)
    with Image.open(source) as img:
        pixels = img.convert("RGB").tobytes()
    run(client, [group(client, [a], options={**SCANS, "exif": "keep"})["id"]])
    (out,) = (paths.library / "1987").rglob("*.jpg")
    archived = run_dir(paths, LOT) / "a.jpg"
    assert reference(out) == expected(paths, archived)
    assert archived.read_bytes() == whole[:-2] + SAMSUNG
    assert out.read_bytes().endswith(b"\xff\xd9" + SAMSUNG)
    with Image.open(out) as img:
        assert img.convert("RGB").tobytes() == pixels


def test_a_truncated_jpeg_is_not_exported(paths, client):
    a = put(paths, LOT, "a", make_slide, state="checked")
    source = paths.atelier / LOT / "a.jpg"
    source.write_bytes(source.read_bytes()[: source.stat().st_size // 2])
    state = run(client, [group(client, [a], options={**SCANS, "exif": "keep"})["id"]])
    assert "JPEG incomplet" in json.dumps(state, ensure_ascii=False)
    assert source.is_file() and not list(paths.library.rglob("*.jpg"))


def test_the_reference_has_the_name_given_in_the_archive(paths, client):
    """Nom déjà pris dans l'archive, puis libéré pendant l'export (GalWin envoie et retire l'archive) : le nom écrit
    dans la photo reste celui de l'original."""
    put(paths, LOT, "a", state="checked")
    stamp = "2026-12-27 10h00m00"
    taken = paths.archive / LOT / stamp / "A.jpg"
    entry = inst(client.app).plan_run.atelier.photo(f"{LOT}/a")
    taken.parent.mkdir(parents=True)
    taken.write_bytes(b"x")
    names = execute.archive_names(entry, paths.archive, stamp)
    assert names == {"a.jpg": "a (2).jpg", "a.json": "a (2).json"}
    ref = execute.reference_for(entry, stamp, names)
    taken.unlink()
    execute.archive_photo(entry, paths.archive, stamp, names)
    assert (ref.path, ref.document_id) == expected(paths, taken.with_name("a (2).jpg"))
