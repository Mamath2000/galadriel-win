"""Ce que l'Historique montre de chaque opération : photos retrouvées, dossiers, valeurs avant et après."""

import pytest
from conftest import authed
from test_library_ops import MONT, PLAGE, folder_id, lib, ops, uid  # noqa: F401 - `lib` est la bibliothèque de test

from app.library.ops import Request
from app.metadata import exiftool_available

pytestmark = pytest.mark.skipif(not exiftool_available(), reason="exiftool absent")

VRAC = "vrac/a.jpg"


def cards(app) -> list[dict]:
    r = authed(app).get("/api/library/ops")
    assert r.status_code == 200, r.text
    return [op["detail"] for op in r.json()]


def test_an_edit_shows_its_values_before_and_after(lib):  # noqa: F811
    c = authed(lib)
    u = uid(lib, VRAC)
    first = {"date": "1985-06", "place": "Royan", "lat": 45.62, "lon": -1.03}
    assert c.patch(f"/api/library/photos/{u}", json=first).status_code == 200
    assert c.patch(f"/api/library/photos/{u}", json={"date": "1987", "rotate": 90}).status_code == 200
    second, before = cards(lib)
    assert second["thumbs"] == [{"uid": u, "rel": VRAC, "video": False}]
    assert (second["from"], second["to"]) == (["vrac"], None)
    changes = {x["field"]: (x["before"], x["after"]) for x in second["changes"]}
    assert changes["date"] == (
        {"taken_at": "1985-06-01T00:00:00", "precision": "month"},
        {"taken_at": "1987-01-01T00:00:00", "precision": "year"},
    )
    assert changes["orientation"] == ("1", "6")
    changes = {x["field"]: (x["before"], x["after"]) for x in before["changes"]}
    assert changes == {
        "date": (None, {"taken_at": "1985-06-01T00:00:00", "precision": "month"}),
        "place": (None, "Royan"),
        "gps": (None, "45.62000, -1.03000"),
    }


def test_different_values_are_counted_and_tags_are_listed(lib):  # noqa: F811
    c = authed(lib)
    c.patch(f"/api/library/photos/{uid(lib, VRAC)}", json={"place": "Brest"})
    ids = [uid(lib, VRAC), uid(lib, f"{MONT}/1987-08 - Montagne - 001.jpg")]
    c.post("/api/library/edit", json={"uids": ids, "place": "Vannes"})
    c.post("/api/library/tags/apply", json={"uids": ids, "add": [{"name": "été", "category": "theme"}]})
    c.post("/api/library/tags/apply", json={"uids": ids, "remove": [{"name": "été", "category": "theme"}]})
    removed, added, place, _ = cards(lib)
    assert place["changes"] == [
        {"field": "place", "before": None, "before_count": 2, "after": "Vannes", "after_count": 1}
    ]
    assert sorted(place["from"]) == [MONT, "vrac"]
    assert (added["added"], added["removed"], added["changes"]) == (["été"], [], [])
    assert (removed["added"], removed["removed"]) == ([], ["été"])


def test_a_photo_is_found_again_after_moves_undo_and_deletion(lib):  # noqa: F811
    c = authed(lib)
    c.patch(f"/api/library/photos/{uid(lib, VRAC)}", json={"place": "Brest"})
    moved = ops(lib).run(Request("move_photos", uids=[uid(lib, VRAC)], into=folder_id(lib, MONT)), "alice")
    rename = ops(lib).run(Request("rename_folder", folder=folder_id(lib, MONT), name="Alpes"), "alice")
    now = "1987/Alpes/a.jpg"  # hors convention : garde son nom
    ren, mov, edit = cards(lib)
    assert mov["thumbs"][0]["rel"] == edit["thumbs"][0]["rel"] == now
    assert (mov["from"], mov["to"]) == (["vrac"], MONT)
    assert (ren["from"], ren["to"]) == ([MONT], "1987/Alpes")

    ops(lib).undo(rename["id"], "alice")
    ops(lib).undo(moved["id"], "alice")
    assert {c["thumbs"][0]["rel"] for c in (cards(lib)[-1], cards(lib)[-2])} == {VRAC}

    u = uid(lib, VRAC)
    gone = ops(lib).run(Request("delete_folder", folder=folder_id(lib, "vrac")), "alice")
    found = cards(lib)
    assert found[0]["thumbs"] == found[-1]["thumbs"] == [{"trash": gone["id"], "uid": u}]
    assert found[0]["from"] == ["vrac"]
    ops(lib).empty_trash([gone["id"]])
    assert cards(lib)[-1]["thumbs"] == [{"uid": None}]


def test_photos_that_swapped_names_are_not_mixed_up(lib):  # noqa: F811
    c = authed(lib)
    names = [f"{PLAGE}/1987-07-14 - Plage - 001.jpg", f"{PLAGE}/1987-07-14 - Plage - 002.jpg"]
    one, two = (uid(lib, n) for n in names)
    c.patch(f"/api/library/photos/{two}", json={"place": "Brest"})
    order = [two, one, uid(lib, f"{PLAGE}/IMG_9.jpg")]
    ops(lib).run(Request("reorder", folder=folder_id(lib, PLAGE), uids=order), "alice")
    reorder, edit = cards(lib)
    assert edit["thumbs"][0]["rel"] == names[0]  # la 002 est devenue la 001
    assert [t["rel"] for t in reorder["thumbs"][:2]] == names
    assert reorder["from"] == [PLAGE]
