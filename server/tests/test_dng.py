import pytest
from conftest import make_linear_dng
from PIL import Image

from app import dng, images


@pytest.fixture
def jxl_dng(paths, settings):
    lot = paths.atelier / "2026-11-28 14:05"
    lot.mkdir(parents=True, exist_ok=True)
    return make_linear_dng(lot / "s25.dng")


def test_linear_dng_detected(jxl_dng, tmp_path):
    assert dng.is_linear_dng(jxl_dng)
    other = tmp_path / "x.jpg"
    Image.new("RGB", (4, 4)).save(other)
    assert not dng.is_linear_dng(other)


def test_develop_balances_neutral(jxl_dng):
    img = dng.develop_linear_dng(jxl_dng)
    assert img.size == (160, 120)
    r, g, b = img.getpixel((2, 2))  # fond : exactement la couleur du neutre de prise de vue
    assert max(r, g, b) - min(r, g, b) < 12  # gris, malgré un brut très bleuté
    assert sum(img.getpixel((80, 60))) > sum(img.getpixel((2, 2)))  # le rectangle central reste plus clair


def test_load_image_ex_falls_back_to_jxl_decoder(jxl_dng):
    img, source = images.load_image_ex(jxl_dng)
    assert source == "raw-jxl" and img.size == (160, 120)


def test_falls_back_to_embedded_preview(jxl_dng, monkeypatch):
    def boom(*_):
        raise dng.DngUnsupported("pas de décodeur JPEG XL")

    monkeypatch.setattr(dng, "develop_linear_dng", boom)
    monkeypatch.setattr(dng, "embedded_preview", lambda _: Image.new("RGB", (8, 6)))
    img, source = images.load_image_ex(jxl_dng)
    assert source == "preview" and img.size == (8, 6)


def test_unreadable_raw_is_an_error(jxl_dng, monkeypatch):
    monkeypatch.setattr(dng, "develop_linear_dng", lambda *_: (_ for _ in ()).throw(dng.DngUnsupported("x")))
    monkeypatch.setattr(dng, "embedded_preview", lambda _: None)
    with pytest.raises(RuntimeError):
        images.load_image_ex(jxl_dng)


def test_api_reports_source(client, jxl_dng):
    from app.atelier.files import photo_id

    r = client.get(f"/api/atelier/photos/{photo_id('2026-11-28 14:05/s25')}/image")
    assert r.status_code == 200 and r.headers["X-Galadriel-Source"] == "raw-jxl"


# --- réglages du développement RAW : balance des blancs, exposition (homelab#388) ------------------------------------


def mean_rgb(img):
    px = img.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
    return px


def test_exposure_is_applied_in_linear_light(jxl_dng):
    base, _ = images.load_image_ex(jxl_dng)
    up, _ = images.load_image_ex(jxl_dng, {"exposure": 1})
    down, _ = images.load_image_ex(jxl_dng, {"exposure": -1})
    assert sum(mean_rgb(up)) > sum(mean_rgb(base)) > sum(mean_rgb(down))
    assert images.load_image_ex(jxl_dng, {"exposure": 0})[0].tobytes() == base.tobytes()
    # +1 EV : la lumière linéaire double ; un gris moyen (sRGB 119 ≈ 18 % de lumière) passe à ≈ 36 % (sRGB 163)
    grey = Image.new("RGB", (2, 2), (119, 119, 119))
    assert abs(images.apply_exposure(grey, 1).getpixel((0, 0))[0] - 160) <= 4


def test_white_balance_changes_the_cast(jxl_dng):
    cam, _ = images.load_image_ex(jxl_dng, {"wb": "camera"})
    day, _ = images.load_image_ex(jxl_dng, {"wb": "daylight"})
    auto, _ = images.load_image_ex(jxl_dng, {"wb": "auto"})
    r, g, b = mean_rgb(cam)
    assert abs(r - b) < 25  # neutre de la prise de vue : fond gris
    rd, _, bd = mean_rgb(day)
    assert abs(rd - bd) > abs(r - b)  # sans correction, le brut bleuté reste coloré
    ra, ga, ba = mean_rgb(auto)
    assert max(ra, ga, ba) - min(ra, ga, ba) < 30  # moyenne grise : canaux voisins


def test_raw_settings_do_not_touch_an_ordinary_image(tmp_path):
    p = tmp_path / "x.jpg"
    Image.new("RGB", (8, 8), (50, 60, 70)).save(p)
    assert images.load_image_ex(p, {"exposure": 2, "wb": "auto"})[0].getpixel((1, 1)) == images.load_image_ex(p)[
        0
    ].getpixel((1, 1))
