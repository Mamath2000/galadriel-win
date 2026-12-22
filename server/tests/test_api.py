import pytest

from app.metadata import exif_datetime
from app.service import safe_group


def test_exif_datetime_partial():
    assert exif_datetime("1985") == "1985:01:01 12:00:00"
    assert exif_datetime("1985-07") == "1985:07:01 12:00:00"
    assert exif_datetime("1985-07-14 08:30") == "1985:07:14 08:30:00"


@pytest.mark.parametrize("bad", ["", "..", "a/../b", "a:b", "x/\x00"])
def test_safe_group_rejects(bad):
    with pytest.raises(ValueError):
        safe_group(bad)


def test_safe_group_absolute_stays_relative():
    assert safe_group("/etc").as_posix() == "etc"


def test_safe_group_ok():
    assert safe_group("1985/Vacances d'été").as_posix() == "1985/Vacances d'été"
