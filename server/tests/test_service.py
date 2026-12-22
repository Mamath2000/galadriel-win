def test_safe_group_rejects_names_windows_cannot_store():
    import pytest

    from app.service import safe_group

    for bad in ("1985/Vacances.", "1985/con", "1985/NUL.txt", "1985/Com1", "1985/lpt9.x"):
        with pytest.raises(ValueError):
            safe_group(bad)
    assert safe_group("1985/Console").as_posix() == "1985/Console"
    assert safe_group("1985/Été 1985 - Annecy").as_posix() == "1985/Été 1985 - Annecy"
