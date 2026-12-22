import json

import pytest
from conftest import make_linear_dng, make_scan
from PIL import Image

from app.atelier import Atelier, Group, PartialDate
from app.atelier.files import photo_id
from app.atelier.inbox import lot_id
from app.atelier.previews import sneak_peek

LOT = "2026-11-28 14:05"


@pytest.fixture
def lot(paths, settings):
    d = paths.atelier / LOT
    d.mkdir(parents=True)
    make_scan(d / "a.jpg", size=(600, 450))
    make_linear_dng(d / "a.dng")
    make_scan(d / "b.jpg")  # taille par défaut : le tirage est dans l'image (détection)
    make_scan(d / "c.jpg", size=(600, 450))
    (d / "c.json").write_text(json.dumps({"version": 1, "state": "checked", "tags": [{"name": "noël"}]}))
    return d


def pid(stem):
    return photo_id(f"{LOT}/{stem}")


def test_lots_progress(client, lot):
    (lot / "b.json").write_text("{")  # illisible : signalé, compté à vérifier
    body = client.get("/api/atelier/lots").json()
    assert body["plan_error"] is None
    (summary,) = body["lots"]
    assert summary["id"] == lot_id(LOT) and summary["name"] == LOT
    assert (summary["total"], summary["checked"], summary["todo"], summary["errors"]) == (3, 1, 2, 1)
    assert summary["next"] == 0 and [c["id"] for c in summary["cover"]] == [pid("a"), pid("b"), pid("c")]


def test_lot_photos(client, lot):
    body = client.get(f"/api/atelier/lots/{lot_id(LOT)}").json()
    a, b, c = body["photos"]
    assert a["id"] == pid("a") and a["files"] == ["a.dng", "a.jpg"] and a["has_raw"] and a["has_jpeg"]
    assert a["state"] == "todo" and a["corners"] is None and a["crop_ratio"] is None and a["group"]["start"]
    assert c["state"] == "checked" and c["tags"] == [{"category": "theme", "name": "noël"}]
    assert client.get("/api/atelier/lots/inconnu").status_code == 404


def test_patch_photo(client, lot):
    r = client.patch(
        f"/api/atelier/photos/{pid('a')}",
        json={
            "state": "checked",
            "rotate": 90,
            "bw": True,
            "corners": [[0.1, 0.1], [0.9, 0.1], [0.9, 0.9], [0.1, 0.9]],
        },
    )
    assert r.status_code == 200, r.text
    saved = json.loads((lot / "a.json").read_text())
    assert saved["state"] == "checked" and saved["rotate"] == 90 and saved["bw"] is True
    # Champs absents : inchangés ; corners à null : image entière.
    r = client.patch(f"/api/atelier/photos/{pid('a')}", json={"corners": None, "description": "  Noël  "})
    saved = json.loads((lot / "a.json").read_text())
    assert saved["corners"] is None and saved["rotate"] == 90 and saved["description"] == "Noël"


def test_patch_crop_ratio(client, lot):
    r = client.patch(f"/api/atelier/photos/{pid('a')}", json={"crop_ratio": "3:2"})
    assert r.status_code == 200 and r.json()["crop_ratio"] == "3:2"
    saved = json.loads((lot / "a.json").read_text())
    assert saved["crop_ratio"] == "3:2"
    r = client.patch(f"/api/atelier/photos/{pid('a')}", json={"crop_ratio": "orig"})  # proportion du fichier (#478)
    assert r.status_code == 200 and r.json()["crop_ratio"] == "orig"
    r = client.patch(f"/api/atelier/photos/{pid('a')}", json={"crop_ratio": None})
    assert r.status_code == 200 and r.json()["crop_ratio"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"rotate": 45},
        {"crop_ratio": "2:1"},
        {"state": None},
        {"corners": [[0, 0]]},
        {"date": "1987-02-30"},
        {"inconnu": 1},
        {"detect_mode": "x"},
    ],
)
def test_patch_invalid(client, lot, body):
    assert client.patch(f"/api/atelier/photos/{pid('a')}", json=body).status_code == 422
    assert not (lot / "a.json").exists()


def test_patch_unreadable_json_is_kept(client, lot):
    (lot / "b.json").write_text("{")
    assert client.patch(f"/api/atelier/photos/{pid('b')}", json={"bw": True}).status_code == 409
    assert (lot / "b.json").read_text() == "{"
    assert client.patch("/api/atelier/photos/0123456789abcdef", json={"bw": True}).status_code == 404


def test_discard_removes_from_group_and_group_values(paths, client, lot, settings):
    atelier = Atelier(paths.atelier)
    g = Group(date=PartialDate(year=1987, month=12), label="Noël", place="Bourges", photos=[f"{LOT}/a", f"{LOT}/b"])
    atelier.write_plan(atelier.read_plan().model_copy(update={"groups": [g]}))
    # Date et lieu égaux à ceux du groupe : non répétés dans le JSON.
    r = client.patch(f"/api/atelier/photos/{pid('a')}", json={"date": "1987-12", "place": "Tours"}).json()
    assert r["date"] is None and r["place"] == "Tours" and r["group"]["name"] == "1987-12-xx - Noël"
    r = client.patch(f"/api/atelier/photos/{pid('a')}", json={"state": "discarded"}).json()
    assert r["group"] is None
    assert atelier.read_plan().groups[0].photos == [f"{LOT}/b"]


def test_thumb_image_detect(paths, client, lot, settings):
    r = client.get(f"/api/atelier/photos/{pid('b')}/thumb")
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    r = client.get(f"/api/atelier/photos/{pid('b')}/image")
    assert r.status_code == 200 and r.headers["x-galadriel-source"] == "image"
    assert list((paths.state / "atelier-previews").rglob("*.jpg"))
    corners = client.post(f"/api/atelier/photos/{pid('b')}/detect?mode=paper").json()["corners"]
    assert corners and len(corners) == 4 and all(0 <= c <= 1 for pt in corners for c in pt)
    assert client.post(f"/api/atelier/photos/{pid('b')}/detect?mode=x").status_code == 422


def test_thumb_version_and_cache(client, lot):
    """Vignette versionnée (homelab#479) : gardée par le navigateur ; la version suit l'image source."""
    a = client.get(f"/api/atelier/photos/{pid('a')}").json()
    assert a["v"] and client.get("/api/atelier/lots").json()["lots"][0]["cover"][0] == {"id": pid("a"), "v": a["v"]}
    r = client.get(f"/api/atelier/photos/{pid('a')}/thumb?v={a['v']}")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    assert client.get(f"/api/atelier/photos/{pid('a')}/thumb").headers["cache-control"] == "no-cache"
    raw = client.patch(f"/api/atelier/photos/{pid('a')}", json={"source": "raw"}).json()
    assert raw["v"] != a["v"]  # autre fichier source : autre vignette


def test_rendered_follows_saved_settings(client, lot):
    import io

    from PIL import Image

    url = f"/api/atelier/photos/{pid('b')}"
    full = Image.open(io.BytesIO(client.get(f"{url}/rendered").content))
    client.patch(url, json={"corners": [[0.1, 0.1], [0.6, 0.1], [0.6, 0.5], [0.1, 0.5]], "rotate": 90})
    r = client.get(f"{url}/rendered")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    crop = Image.open(io.BytesIO(r.content))
    assert crop.size[0] < full.size[0] and crop.size[1] < full.size[1]
    assert crop.size[1] > crop.size[0] * 0.5  # tourné d'un quart de tour : hauteur et largeur permutées


def test_raw_source(client, lot):
    client.patch(f"/api/atelier/photos/{pid('a')}", json={"source": "raw"})
    r = client.get(f"/api/atelier/photos/{pid('a')}/image")
    assert r.status_code == 200 and r.headers["x-galadriel-source"] == "raw-jxl"


def test_tags(client, lot):
    client.patch(
        f"/api/atelier/photos/{pid('a')}", json={"tags": [{"name": "noël"}, {"name": "Mamie", "category": "person"}]}
    )
    assert client.get("/api/atelier/tags").json() == [
        {"name": "noël", "category": "theme", "count": 2},
        {"name": "Mamie", "category": "person", "count": 1},
    ]


def test_plan_unreadable(paths, client, lot, settings):
    (paths.atelier / "plan.json").write_text("{")
    assert client.get("/api/atelier/lots").json()["plan_error"]
    assert client.patch(f"/api/atelier/photos/{pid('a')}", json={"bw": True}).status_code == 200
    assert client.patch(f"/api/atelier/photos/{pid('a')}", json={"state": "discarded"}).status_code == 409
    assert (paths.atelier / "plan.json").read_text() == "{"


# --- développement RAW (homelab#388) ----------------------------------------------------------------------------------


def test_patch_raw_settings_are_validated_and_defaults_dropped(client, lot):
    url = f"/api/atelier/photos/{pid('a')}"
    r = client.patch(url, json={"raw": {"wb": "auto", "exposure": 0.5}})
    assert r.status_code == 200 and r.json()["raw"] == {"wb": "auto", "exposure": 0.5}
    r = client.patch(url, json={"raw": {"wb": "camera", "exposure": 0}})
    assert r.json()["raw"] == {}  # les valeurs par défaut ne sont pas gardées
    for bad in ({"wb": "tungstène"}, {"exposure": 4}, {"exposure": "x"}, {"exposure": True}, {"contraste": 1}):
        assert client.patch(url, json={"raw": bad}).status_code == 422, bad


def test_preview_follows_the_raw_settings(client, lot):
    url = f"/api/atelier/photos/{pid('a')}"
    # a.dng a un JPEG de même nom : le JPEG est la source ; on force le RAW
    client.patch(url, json={"source": "raw"})
    plain = client.get(f"{url}/image")
    assert plain.headers["X-Galadriel-Source"] == "raw-jxl"
    client.patch(url, json={"raw": {"exposure": 1.5}})
    bright = client.get(f"{url}/image")
    from io import BytesIO

    from PIL import Image

    def lum(resp):
        return Image.open(BytesIO(resp.content)).convert("L").resize((1, 1)).getpixel((0, 0))

    assert lum(bright) > lum(plain)
    # revenir aux réglages d'origine retrouve l'aperçu d'origine, sans le recalculer
    client.patch(url, json={"raw": {}})
    assert client.get(f"{url}/image").content == plain.content


def test_preview_can_try_settings_before_they_are_saved(client, lot):
    url = f"/api/atelier/photos/{pid('a')}"
    client.patch(url, json={"source": "raw"})
    plain = client.get(f"{url}/image")
    tried = client.get(f"{url}/image", params={"exposure": 1.5, "wb": "auto"})
    assert tried.status_code == 200 and tried.content != plain.content
    assert client.get(f"{url}/image").content == plain.content
    assert client.get(f"{url}/image", params={"exposure": 9}).status_code == 422
    assert client.get(f"{url}/image", params={"wb": "xx"}).status_code == 422


def test_sneak_peek(tmp_path):
    good, bad = tmp_path / "a.jpg", tmp_path / "b.jpg"
    Image.new("RGB", (800, 600), "red").save(good)
    bad.write_bytes(b"not an image")
    assert sneak_peek(good).startswith("data:image/jpeg;base64,")
    assert sneak_peek(bad) is None
