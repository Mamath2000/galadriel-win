import errno
import os
import subprocess
import time
from datetime import datetime

import pytest
from conftest import make_linear_dng, make_scan
from test_video import clip

from app.atelier import Atelier
from app.atelier.groups import PartialDate
from app.atelier.inbox import Inbox, lot_id, path_hint, raw_pairs
from app.metadata import exiftool_available

LOT = "2026-11-28 14h05"
LATER = 120  # secondes après la création des fichiers : stables
NOV = datetime(2026, 11, 28, 14, 5).timestamp()  # date des fichiers créés par `fill`, sans EXIF de date
DEST = f"2026-11 - {LOT}"  # lot du mois dans l'atelier (homelab#480)


@pytest.fixture
def dirs(tmp_path):
    (tmp_path / "inbox").mkdir()
    return tmp_path / "inbox", Atelier(tmp_path / "atelier")


def inbox_at(dirs, offset=LATER):
    root, atelier = dirs
    return Inbox(root, atelier, stable_seconds=30, clock=lambda: time.time() + offset)


def fill(d, *names, when=NOV):
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        if n.endswith(".jpg"):
            make_scan(d / n, size=(300, 200))
        elif n.endswith(".dng"):
            make_linear_dng(d / n)
        elif n.endswith(".mov"):
            clip(d / n)  # incomplète, elle attendrait dans la boîte d'arrivée
        else:
            (d / n).write_text("x")
        os.utime(d / n, (when, when))
    return d


def test_lots_listing(dirs):
    root, _ = dirs
    fill(root / LOT, "a.jpg", "a.dng", "b.jpg", "notes.txt", "meta.json")
    (root / LOT / "sous-dossier").mkdir()
    (root / LOT / ".syncthing.c.jpg.tmp").write_text("x")
    (root / ".stfolder").mkdir()
    fill(root, "racine.jpg")
    lots = {lot.name: lot for lot in inbox_at(dirs).lots()}
    assert list(lots) == ["", LOT]
    lot = lots[LOT].to_dict()
    assert lot["photos"] == 2 and lot["files"] == 4  # a (JPEG + RAW), b, notes.txt
    assert lot["unsupported"] == ["meta.json", "notes.txt"]
    assert lot["subfolders"] == ["sous-dossier"]
    assert lot["pending"] == [{"name": ".syncthing.c.jpg.tmp", "reason": "réception Syncthing en cours"}]
    assert lots[""].to_dict()["name"] is None and lots[""].photos == 1


def test_recent_files_are_pending(dirs):
    root, _ = dirs
    fill(root / LOT, "a.jpg")
    lot = inbox_at(dirs, offset=0).lots()[0]
    assert lot.photos == 0 and lot.pending[0].reason == "en cours d'écriture"
    with pytest.raises(ValueError, match="rien à ouvrir"):
        inbox_at(dirs, offset=0).open(lot.id)
    assert (root / LOT / "a.jpg").exists()


def test_open_moves_lot(dirs):
    root, atelier = dirs
    fill(root / LOT, "a.jpg", "a.dng", "b.jpg", "notes.txt")
    res = inbox_at(dirs).open(lot_id(LOT)).to_dict()
    assert res["lots"] == [{"lot": DEST, "merged": False, "moved": 4, "photos": 2}]
    assert res["moved"] == 4 and res["photos"] == 2
    assert not (root / LOT).exists()
    assert sorted(p.name for p in (atelier.root / DEST).iterdir()) == ["a.dng", "a.jpg", "b.jpg", "notes.txt"]
    photos = atelier.photos(DEST)
    assert [p.stem for p in photos] == ["a", "b"] and len(photos[0].images) == 2


def test_open_leaves_incomplete_files(dirs):
    root, atelier = dirs
    d = fill(root / LOT, "a.jpg", "b.jpg", "c.dng")
    data = (d / "b.jpg").read_bytes()
    (d / "b.jpg").write_bytes(data[: len(data) // 2])  # JPEG tronqué
    raw = (d / "c.dng").read_bytes()
    (d / "c.dng").write_bytes(raw[:-40])  # données RAW incomplètes
    res = inbox_at(dirs).open(lot_id(LOT)).to_dict()
    assert res["moved"] == 1
    assert {p["name"] for p in res["pending"]} == {"b.jpg", "c.dng"}
    assert (d / "b.jpg").exists() and (atelier.root / DEST / "a.jpg").exists()


def test_reopen_merges_and_renames_conflicts(dirs):
    root, atelier = dirs
    fill(root / LOT, "a.jpg", "b.jpg")
    inbox_at(dirs).open(lot_id(LOT))
    # arrivés ensuite : le RAW de a (même photo), une autre photo « b » (même nom), une nouvelle photo
    fill(root / LOT, "a.dng", "b.jpg", "b.dng", "c.jpg")
    res = inbox_at(dirs).open(lot_id(LOT))
    assert res.lots[0].merged and res.renamed == {"b.jpg": "b (2).jpg", "b.dng": "b (2).dng"}
    assert set(res.lots[0].new) == {"b (2)", "c"}  # le RAW de a rejoint une photo déjà là : pas une nouvelle
    names = sorted(p.name for p in (atelier.root / DEST).iterdir())
    assert names == ["a.dng", "a.jpg", "b (2).dng", "b (2).jpg", "b.jpg", "c.jpg"]
    assert {p.stem: len(p.images) for p in atelier.photos(DEST)} == {"a": 2, "b": 1, "b (2)": 2, "c": 1}


def test_root_files_go_to_the_lot_of_their_month(dirs):
    root, atelier = dirs
    fill(root, "x.jpg")
    inbox = inbox_at(dirs)
    (lot,) = inbox.lots()
    res = inbox.open(lot.id)
    assert [o.lot for o in res.lots] == ["2026-11"]
    assert (atelier.root / "2026-11" / "x.jpg").exists() and root.is_dir()
    assert inbox.lots() == []


def test_one_lot_per_month_of_shooting(dirs):
    """Chaque photo va dans le lot de son mois (date du fichier sans EXIF) ; ses fichiers restent ensemble, même si le
    RAW est d'un autre jour ; la boîte d'arrivée n'a qu'une ligne pour le dossier (homelab#480)."""
    root, atelier = dirs
    oct_ = datetime(2026, 10, 31, 23, 0).timestamp()
    fill(root / "tel", "a.jpg", "b.jpg", "b.mov")
    fill(root / "tel", "b.dng", "c.jpg", "c.txt", "seul.txt", when=oct_)
    inbox = inbox_at(dirs)
    (lot,) = inbox.lots()
    res = inbox.open(lot.id)
    assert [(o.lot, o.photos, sorted(o.moved)) for o in res.lots] == [
        ("2026-10 - tel", 1, ["c.jpg", "c.txt", "seul.txt"]),
        ("2026-11 - tel", 2, ["a.jpg", "b.dng", "b.jpg", "b.mov"]),
    ]
    assert res.lots[1].new == {"a": datetime.fromtimestamp(NOV), "b": datetime.fromtimestamp(NOV)}
    assert res.to_dict()["photos"] == 3 and res.to_dict()["moved"] == 7
    assert {p.stem: len(p.images) for p in atelier.photos("2026-11 - tel")} == {"a": 1, "b": 2}


@pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")
def test_exif_date_prevails_over_the_file_date(dirs):
    root, _ = dirs
    d = fill(root / "tel", "a.jpg", "b.jpg")
    subprocess.run(
        ["exiftool", "-overwrite_original", "-DateTimeOriginal=2025:07:14 10:00:00", str(d / "a.jpg")],
        check=True,
        capture_output=True,
    )
    os.utime(d / "a.jpg", (NOV, NOV))
    res = inbox_at(dirs).open(lot_id("tel"))
    assert [o.lot for o in res.lots] == ["2025-07 - tel", "2026-11 - tel"]
    assert res.lots[0].new == {"a": datetime(2025, 7, 14, 10, 0)}


def test_open_across_filesystems(dirs, monkeypatch):
    root, atelier = dirs
    fill(root / LOT, "a.jpg")
    before = (root / LOT / "a.jpg").read_bytes()

    def no_link(*a):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(os, "link", no_link)
    inbox_at(dirs).open(lot_id(LOT))
    assert (atelier.root / DEST / "a.jpg").read_bytes() == before and not (root / LOT).exists()


def test_failed_copy_keeps_original(dirs, monkeypatch):
    root, atelier = dirs
    fill(root / LOT, "a.jpg")
    monkeypatch.setattr(os, "link", lambda *a: (_ for _ in ()).throw(OSError(errno.EXDEV, "x")))
    monkeypatch.setattr(os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(errno.ENOSPC, "disque plein")))
    with pytest.raises(OSError):
        inbox_at(dirs).open(lot_id(LOT))
    assert (root / LOT / "a.jpg").exists() and not (atelier.root / DEST / "a.jpg").exists()


def test_unknown_lot(dirs):
    with pytest.raises(FileNotFoundError):
        inbox_at(dirs).open("0123456789abcdef")


def test_api(paths, client, settings):
    d = fill(paths.inbox / LOT, "a.jpg")
    old = time.time() - LATER
    os.utime(d / "a.jpg", (old, old))
    lots = client.get("/api/atelier/inbox").json()
    # ctime récent (création du fichier) : en attente, l'API utilise l'horloge réelle
    assert lots[0]["name"] == LOT and lots[0]["pending"][0]["reason"] == "en cours d'écriture"
    assert client.post("/api/atelier/inbox/analyze").status_code == 409  # rien de prêt


def test_a_phone_folder_stays_and_hides_once_empty(dirs):
    """Le dossier d'un téléphone (homelab#471) porte le marqueur de Syncthing : vidé par l'ouverture, il reste en place
    (Syncthing en a besoin) et disparaît de la liste des lots jusqu'aux prochains scans."""
    root, _ = dirs
    phone = fill(root / "alice - Scans", "a.jpg")
    (phone / ".stfolder").mkdir()
    inbox = inbox_at(dirs)
    (lot,) = inbox.lots()
    assert lot.name == "alice - Scans" and lot.photos == 1
    inbox.open(lot.id)
    assert phone.is_dir() and inbox.lots() == []
    fill(phone, "b.jpg")
    assert [x.photos for x in inbox.lots()] == [1]


# --- ouverture en tâche de fond, progression (homelab#475) -----------------------------------------------------------


def test_open_reports_progress_and_reads_only_the_opened_lot(dirs, monkeypatch):
    import app.atelier.inbox as inbox_mod

    root, _ = dirs
    fill(root / LOT, "a.jpg", "b.jpg")
    fill(root / "autre", "c.jpg")
    read: list[str] = []
    real = inbox_mod.readable
    monkeypatch.setattr(inbox_mod, "readable", lambda p: read.append(p.name) or real(p))
    steps: list[tuple[str, int, int]] = []
    inbox_at(dirs).open(lot_id(LOT), lambda *s: steps.append(s))
    assert sorted(read) == ["a.jpg", "b.jpg"]  # l'autre lot n'est pas lu
    assert [s for s in steps if s[0] != "dates"] == [("check", 1, 2), ("check", 2, 2), ("move", 1, 2), ("move", 2, 2)]
    if exiftool_available():
        assert steps[2] == ("dates", 2, 2)  # EXIF lu entre la vérification et le déplacement


def test_open_job_moves_the_lot_then_prepares_thumbnails(paths, client, settings):
    from conftest import inst, open_lot

    fill(paths.inbox / LOT, "a.jpg", "b.jpg")
    inst(client.app).inbox.stable_seconds = 0
    lid = client.get("/api/atelier/inbox").json()[0]["id"]
    job = open_lot(client, lid)
    assert job["phase"] == "done" and job["error"] is None and job["failed"] == 0
    assert job["result"]["photos"] == 2 and job["atelier_lot"] == lot_id(DEST) and job["atelier_lots"] == [lot_id(DEST)]
    assert (job["done"], job["total"]) == (2, 2)  # dernière étape : les vignettes
    assert len(list(inst(client.app).previews.root.rglob("*-320.webp"))) == 2
    assert client.get("/api/atelier/inbox").json() == []


def test_a_failed_open_is_reported_in_the_job(paths, client, settings, monkeypatch):
    from conftest import inst, open_lot

    fill(paths.inbox / LOT, "a.jpg")
    i = inst(client.app)
    i.inbox.stable_seconds = 0
    lid = client.get("/api/atelier/inbox").json()[0]["id"]

    def boom(*_a, **_k):
        raise OSError("disque plein")

    monkeypatch.setattr(i.inbox, "open", boom)
    job = open_lot(client, lid)
    assert job["phase"] == "error" and job["error"] == "disque plein" and job["running"] is False


def test_the_same_lot_cannot_be_opened_twice_at_once():
    import threading

    from app.atelier.jobs import Jobs

    jobs, gate = Jobs(), threading.Event()
    jobs.start("x", "lot", lambda job: gate.wait(5))
    with pytest.raises(ValueError):
        jobs.start("x", "lot", lambda job: None)
    gate.set()


def test_scans_without_exif_are_placed_by_file_date(paths, client, settings):
    """Sans EXIF de date, la date du fichier place les photos, à l'ouverture comme à l'arrivée suivante (#480)."""
    from conftest import inst, open_lot

    inst(client.app).inbox.stable_seconds = 0
    fill(paths.inbox / "scans", "z.jpg", when=datetime(2026, 11, 10).timestamp())
    fill(paths.inbox / "scans", "y.jpg", when=datetime(2026, 11, 20).timestamp())
    lid = lot_id("2026-11 - scans")
    assert open_lot(client, lot_id("scans"))["atelier_lots"] == [lid]
    assert [p["name"] for p in client.get(f"/api/atelier/lots/{lid}").json()["photos"]] == ["z", "y"]
    fill(paths.inbox / "scans", "x.jpg", when=datetime(2026, 11, 15).timestamp())
    assert open_lot(client, lot_id("scans"))["phase"] == "done"
    assert [p["name"] for p in client.get(f"/api/atelier/lots/{lid}").json()["photos"]] == ["z", "x", "y"]


def test_analysis_pairs_a_raw_with_the_jpeg_of_another_folder_of_the_same_account(dirs):
    """RAW et JPEG arrivent par deux dossiers du téléphone : une seule photo, dans le lot du JPEG (homelab#481)."""
    root, atelier = dirs
    day = datetime(2026, 11, 10).timestamp()
    fill(root / "alice - Photos", "a.jpg", when=day)
    fill(root / "alice - RAW", "a.dng", "seul.dng", when=day)
    fill(root / "bob - RAW", "a.dng", when=day)  # autre compte : pas la même photo
    inbox = inbox_at(dirs)
    assert raw_pairs(inbox.lots()) == {"alice - Photos": 0, "alice - RAW": 1, "bob - RAW": 0}
    res = inbox.open()
    assert [o.lot for o in res.lots] == ["2026-11 - alice - Photos", "2026-11 - alice - RAW", "2026-11 - bob - RAW"]
    assert sorted(p.name for p in (atelier.root / "2026-11 - alice - Photos").iterdir()) == ["a.dng", "a.jpg"]
    assert res.to_dict()["photos"] == 3


@pytest.mark.parametrize("first,second", [("RAW/a.dng", "Photos/a.jpg"), ("Photos/a.jpg", "RAW/a.dng")])
def test_the_late_half_of_a_photo_joins_it(dirs, first, second):
    root, atelier = dirs
    day = datetime(2026, 11, 10).timestamp()
    for path in (first, second):
        folder, name = path.split("/")
        fill(root / f"alice - {folder}", name, when=day)
        inbox_at(dirs).open()
    lot = atelier.root / f"2026-11 - alice - {first.split('/')[0]}"
    assert sorted(p.name for p in lot.iterdir()) == ["a.dng", "a.jpg"]
    assert [d.name for d in atelier.root.iterdir() if d.is_dir()] == [lot.name]


def test_folders_at_any_depth_are_lots_named_by_their_path(dirs):
    """`<année>/<événement>/` (et plus profond) : chaque dossier qui contient des fichiers est un lot, nommé
    `2019 › Noël` ; un dossier qui ne contient que des lots n'en est pas un, un dossier vide reste signalé."""
    root, _ = dirs
    fill(root / "2019", "b.jpg")
    fill(root / "2019" / "Noël", "a.jpg")
    fill(root / "2019" / "Vacances" / "Jour 1", "c.jpg")
    (root / "2019" / "vide").mkdir()
    fill(root / "2020" / "Pâques", "d.jpg")
    lots = {lot.name: lot for lot in inbox_at(dirs).lots()}
    assert list(lots) == ["2019", "2019 › Noël", "2019 › Vacances › Jour 1", "2020 › Pâques"]
    assert lots["2019"].subfolders == ["vide"]
    assert all(not lot.error for lot in lots.values())


def test_a_dated_path_dates_scans_and_names_the_proposed_group(dirs):
    """Photo sans EXIF de date sous `2019/Noël/` : datée de 2019 (pas du jour du scan), lot `2019 › Noël`,
    groupe proposé 2019 / Noël ; les dossiers vidés sont retirés, parents compris, jamais la racine."""
    root, atelier = dirs
    fill(root / "2019" / "Noël", "a.jpg", "b.jpg")
    result = inbox_at(dirs).open()
    [o] = result.lots
    assert o.lot == "2019 › Noël"
    assert o.hint is not None and (o.hint.date, o.hint.label) == (PartialDate(year=2019), "Noël")
    assert {d.year for d in o.new.values()} == {2019}
    assert sorted(p.name for p in (atelier.root / o.lot).iterdir()) == ["a.jpg", "b.jpg"]
    assert not (root / "2019").exists() and root.is_dir()


def test_a_year_folder_alone_gives_the_year_without_a_name(dirs):
    root, _ = dirs
    fill(root / "1987", "a.jpg")
    [o] = inbox_at(dirs).open().lots
    assert o.lot == "1987" and (o.hint.date, o.hint.label) == (PartialDate(year=1987), None)


@pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")
def test_a_real_shooting_date_wins_over_the_year_of_the_path(dirs):
    """EXIF de date présent : il place la photo, et le groupe proposé garde le nom sans imposer l'année."""
    root, _ = dirs
    d = fill(root / "2019" / "Noël", "a.jpg")
    subprocess.run(
        ["exiftool", "-overwrite_original", "-DateTimeOriginal=2018:12:25 10:00:00", str(d / "a.jpg")], check=True
    )
    os.utime(d / "a.jpg", (NOV, NOV))
    [o] = inbox_at(dirs).open().lots
    assert o.lot == "2019 › Noël"  # un seul lot, malgré la date EXIF
    assert (o.hint.date, o.hint.label) == (None, "Noël")


def test_the_proposed_group_reaches_the_plan(paths, client, settings):
    from conftest import inst, open_lot

    inst(client.app).inbox.stable_seconds = 0
    fill(paths.inbox / "2019" / "Noël", "a.jpg")
    assert open_lot(client, "")["phase"] == "done"
    [g] = client.get("/api/atelier/plan").json()["groups"]
    assert g["label"] == "Noël" and g["date"].startswith("2019") and not g["start"]


@pytest.mark.parametrize(
    ("folder", "date", "label"),
    [
        ("2019 › 2019-12-25 - Noël", PartialDate(year=2019, month=12, day=25), "Noël"),
        ("2019-12-xx - Noël", PartialDate(year=2019, month=12), "Noël"),
        ("2019 › 2018-xx-xx - Avant", PartialDate(year=2018), "Avant"),
        ("2019-12", PartialDate(year=2019, month=12), None),
        ("2019 › Noël", PartialDate(year=2019), "Noël"),
        ("2019 › 2019-02-30 - Noël", PartialDate(year=2019), "Noël"),
        ("2026-11-28 14h05", None, None),
        ("mamath - Camera", None, None),
    ],
)
def test_the_date_and_name_read_from_the_path(folder, date, label):
    assert path_hint(folder)[:2] == (date, label)


def test_a_folder_named_like_a_group_gives_its_date(dirs):
    """`2019/2019-12-25 - Noël/` : date explicite du dossier, au jour près, pour les scans comme pour le groupe."""
    root, _ = dirs
    fill(root / "2019" / "2019-12-25 - Noël", "a.jpg")
    [o] = inbox_at(dirs).open().lots
    assert o.lot == "2019-12-25 - Noël"
    assert (o.hint.date, o.hint.label) == (PartialDate(year=2019, month=12, day=25), "Noël")
    assert {d.date().isoformat() for d in o.new.values()} == {"2019-12-25"}


def test_a_dated_folder_is_one_lot_across_months(dirs):
    """Photos d'un dossier daté prises sur deux mois : un seul lot (la découpe par mois reste aux dossiers de
    téléphone)."""
    root, _ = dirs
    d = root / "2025" / "2025-02-02 - Tableau"
    fill(d, "a.jpg", when=datetime(2025, 2, 2).timestamp())
    fill(d, "b.jpg", when=datetime(2025, 3, 5).timestamp())
    assert [o.lot for o in inbox_at(dirs).open().lots] == ["2025-02-02 - Tableau"]
