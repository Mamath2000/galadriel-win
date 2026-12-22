import pytest
from conftest import make_scan, make_slide
from PIL import Image

from app.images import _small_gray, detect_corners, looks_like_slide, rotate_image


def test_slide_detected_in_black_frame(tmp_path):
    img = Image.open(make_slide(tmp_path / "s.jpg"))
    assert looks_like_slide(_small_gray(img))
    for mode in ("auto", "slide"):
        c = detect_corners(img, mode)
        assert c is not None
        (x0, y0), (x1, _), (_, y2), (_, _) = c
        assert abs(x0 - 150 / 1200) < 0.02 and abs(y0 - 110 / 900) < 0.02
        assert abs(x1 - 1050 / 1200) < 0.02 and abs(y2 - 790 / 900) < 0.02  # le bas sombre est inclus


def test_paper_scan_is_not_a_slide(tmp_path):
    img = Image.open(make_scan(tmp_path / "p.jpg"))
    assert detect_corners(img, "paper") is not None


def test_uniform_image_finds_nothing():
    assert detect_corners(Image.new("RGB", (400, 300), (30, 30, 30)), "slide") is None


def test_unknown_mode_rejected():
    with pytest.raises(ValueError):
        detect_corners(Image.new("RGB", (10, 10)), "magie")


def test_rotate_image():
    img = Image.new("RGB", (40, 20), (0, 0, 0))
    img.putpixel((0, 0), (255, 0, 0))
    r = rotate_image(img, 90)  # sens horaire : le coin haut-gauche passe en haut à droite
    assert r.size == (20, 40) and r.getpixel((19, 0)) == (255, 0, 0)
    assert rotate_image(img, 180).size == (40, 20) and rotate_image(img, 0) is img
    with pytest.raises(ValueError):
        rotate_image(img, 45)


def test_slide_detection_is_an_upright_rectangle(tmp_path):
    img = Image.open(make_slide(tmp_path / "s.jpg"))
    (x0, y0), (x1, y1), (x2, y2), (x3, y3) = detect_corners(img, "slide")
    assert x0 == x3 and x1 == x2 and y0 == y1 and y2 == y3  # pas de perspective sur un support


def test_upright_rectangle_is_a_plain_crop(tmp_path):
    from app.images import warp_quad

    img = Image.new("RGB", (200, 100), (10, 20, 30))
    out = warp_quad(img, [(0.1, 0.2), (0.9, 0.2), (0.9, 0.8), (0.1, 0.8)])
    assert out.size == (160, 60) and out.getpixel((5, 5)) == (10, 20, 30)


def test_warp_tilted_frame_straightens():
    """Cadre incliné (Maj + molette) : redressé à l'export, à la taille du cadre."""
    import math

    from app.images import warp_quad

    img = Image.new("RGB", (1200, 900), (0, 0, 0))
    cx, cy, w, h, a = 600, 450, 600, 400, math.radians(5)
    c, s = math.cos(a), math.sin(a)
    pts = [
        (cx + x * c - y * s, cy + x * s + y * c)
        for x, y in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))
    ]
    from PIL import ImageDraw

    ImageDraw.Draw(img).polygon(pts, fill=(200, 200, 200))
    out = warp_quad(img, [(x / 1200, y / 900) for x, y in pts])
    assert abs(out.width - w) <= 2 and abs(out.height - h) <= 2
    # Redressé : les bords du résultat sont dans le rectangle clair (pas de noir dans les coins).
    for x, y in ((5, 5), (out.width - 6, 5), (5, out.height - 6), (out.width - 6, out.height - 6)):
        assert sum(out.getpixel((x, y))) > 400
