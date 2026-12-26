"""Index de la bibliothèque : schéma, migrations, requêtes portables, sauvegarde et reconstruction."""

from datetime import date, datetime
from pathlib import Path

import pytest
from sqlalchemy import func, inspect, select, text
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.exc import IntegrityError
from sqlalchemy.schema import CreateIndex, CreateTable

from app.db import Database, backup, queries, sqlite_url
from app.db.models import (
    Album,
    AlbumMatch,
    Base,
    DatePrecision,
    DateSource,
    Favorite,
    Folder,
    Photo,
    PhotoTag,
    Share,
    Tag,
    TagCategory,
)
from app.service import photo_id


@pytest.fixture
def db(tmp_path):
    d = Database(f"sqlite:///{tmp_path / 'galadriel.db'}")
    d.upgrade()
    yield d
    d.dispose()


def add_photo(s, rel, when=None, precision=None, source=DateSource.EXIF, tags=()):
    folder_path = rel.rsplit("/", 1)[0] if "/" in rel else ""
    folder = s.scalar(select(Folder).where(Folder.rel_path == folder_path))
    if folder is None:
        folder = Folder(rel_path=folder_path, name=folder_path.rsplit("/", 1)[-1])
        s.add(folder)
    p = Photo(uid=photo_id_of(rel), rel_path=rel, folder=folder, size=1, mtime_ns=1)
    p.set_date(when, precision, source)
    p.tags = list(tags)
    s.add(p)
    s.flush()
    return p


def photo_id_of(rel):
    from pathlib import PurePosixPath

    return photo_id(PurePosixPath(rel))


def tag(s, name, category=TagCategory.THEME):
    t = s.scalar(select(Tag).where(Tag.name == name, Tag.category == category))
    if t is None:
        t = Tag(name=name, category=category)
        s.add(t)
    return t


# --- schéma et migrations ------------------------------------------------------------------------------------------


def test_migrations_match_models(db):
    db.check()  # lève si une migration manque


def test_tables_and_indexes(db):
    insp = inspect(db.engine)
    assert set(insp.get_table_names()) >= {"photo", "folder", "tag", "photo_tag", "album", "album_tag", "favorite"}
    photo_ix = {ix["name"]: ix["column_names"] for ix in insp.get_indexes("photo")}
    assert photo_ix["ix_photo_year_month"] == ["year", "month"]
    assert photo_ix["ix_photo_taken_at_id"] == ["taken_at", "id"]
    tag_ix = {ix["name"]: ix["column_names"] for ix in insp.get_indexes("photo_tag")}
    assert tag_ix["ix_photo_tag_tag_id_photo_id"] == ["tag_id", "photo_id"]


def test_reset_recreates_empty_schema(db):
    with db.session() as s:
        add_photo(s, "1970/a.jpg")
    db.reset()
    with db.session() as s:
        assert s.scalar(select(func.count()).select_from(Photo)) == 0
    db.check()


def test_downgrade_then_upgrade(db):
    db.downgrade("base")
    assert set(inspect(db.engine).get_table_names()) == {"alembic_version"}
    db.upgrade()
    db.check()


def test_existing_shares_get_a_public_id_and_keep_their_scope(db):
    """Migration 5c1e7a90b3d2 (homelab#459) : sans recréer la table, ce qui viderait share_scope et share_user."""
    db.downgrade("d0d07b462d07")
    with db.engine.begin() as c:
        for i in (1, 2):
            c.execute(
                text("INSERT INTO share (id, name, created_at) VALUES (:i, 'x', '2026-12-01 00:00:00')").bindparams(i=i)
            )
            c.execute(text("INSERT INTO share_user (share_id, user_id) VALUES (:i, 7)").bindparams(i=i))
    db.upgrade()
    with db.session() as s:
        shares = s.scalars(select(Share)).all()
        assert len({x.uid for x in shares}) == 2 and all(len(x.uid) == 16 for x in shares)
        assert [len(x.people) for x in shares] == [1, 1]


def test_links_made_before_keep_working_without_their_token(db):
    """Migration b693e01248d0 (homelab#520) : l'empreinte et le périmètre restent, le jeton est inconnu."""
    db.downgrade("3b8e5f07c1d4")
    with db.engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO share (id, uid, name, created_at, secret_hash)"
                " VALUES (1, 'aaaa', 'x', '2026-12-01 00:00:00', 'empreinte')"
            )
        )
        c.execute(text("INSERT INTO share_user (share_id, user_id) VALUES (1, 7)"))
    db.upgrade()
    with db.session() as s:
        x = s.scalars(select(Share)).one()
        assert (x.secret_hash, x.secret_token, len(x.people)) == ("empreinte", None, 1)


def test_roles_replace_profiles_without_losing_what_names_an_account(tmp_path):
    """Migration 7b3e02c4d9a1 (homelab#460) : la table des comptes est recréée, leurs sessions restent."""
    core = Database(sqlite_url(tmp_path / "core.db"), "core")
    core.upgrade("142aa63f007a")
    with core.engine.begin() as c:
        c.execute(text("INSERT INTO instance (id, name) VALUES ('famille', 'Famille')"))
        for i, profile in ((1, "admin"), (2, "viewer"), (9, "viewer")):
            c.execute(
                text("INSERT INTO \"user\" (id, username, instance_id, profile) VALUES (:i, :n, 'famille', :p)"),
                {"i": i, "n": f"u{i}", "p": profile},
            )
        c.execute(
            text(
                "INSERT INTO auth_session (id, user_id, created_at, last_seen_at, expires_at, ends_at) "
                "VALUES ('s', 1, :d, :d, :d, :d)"
            ),
            {"d": "2026-12-01 00:00:00"},
        )
        c.execute(text('DELETE FROM "user" WHERE id = 9'))
    core.upgrade()
    core.check()

    def state():
        with core.engine.begin() as c:
            assert c.execute(text("PRAGMA foreign_keys")).scalar() == 1  # rétablies après les migrations
            users = c.execute(text('SELECT id, profile FROM "user" ORDER BY id')).all()
            return [tuple(u) for u in users], c.execute(text("SELECT user_id FROM auth_session")).scalars().all()

    assert state() == ([(1, "owner"), (2, "reader")], [1])
    with core.engine.begin() as c:  # le numéro d'un compte supprimé n'est pas réattribué
        new = "INSERT INTO \"user\" (username, instance_id, profile) VALUES ('op', 'famille', 'operator') RETURNING id"
        assert c.execute(text(new)).scalar() == 10
    with pytest.raises(IntegrityError), core.engine.begin() as c:
        c.execute(text("UPDATE \"user\" SET profile = 'admin'"))
    core.downgrade("142aa63f007a")
    assert state() == ([(1, "admin"), (2, "viewer"), (10, "viewer")], [1])  # opérateur : le profil le moins permissif
    core.upgrade()
    core.downgrade("base")
    core.upgrade()
    core.dispose()


# --- date de prise de vue ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "precision,taken,year,month",
    [
        (DatePrecision.YEAR, datetime(1985, 1, 1), 1985, None),
        (DatePrecision.MONTH, datetime(1985, 7, 1), 1985, 7),
        (DatePrecision.DAY, datetime(1985, 7, 14), 1985, 7),
        (DatePrecision.TIME, datetime(1985, 7, 14, 15, 30, 12), 1985, 7),
    ],
)
def test_set_date_truncates_to_precision(db, precision, taken, year, month):
    with db.session() as s:
        p = add_photo(s, "x.jpg", datetime(1985, 7, 14, 15, 30, 12, 999), precision, DateSource.PATH)
        assert (p.taken_at, p.year, p.month, p.date_precision, p.date_source) == (
            taken,
            year,
            month,
            precision,
            DateSource.PATH,
        )


def test_unknown_date(db):
    with db.session() as s:
        p = add_photo(s, "x.jpg", None, None)
        assert (p.taken_at, p.year, p.month, p.date_precision, p.date_source) == (
            None,
            None,
            None,
            None,
            DateSource.UNKNOWN,
        )


def test_inconsistent_date_rejected(db):
    with pytest.raises(IntegrityError), db.session() as s:
        p = add_photo(s, "x.jpg")
        p.year = 1985  # sans précision ni taken_at
        s.flush()


def test_month_range_checked(db):
    with pytest.raises(IntegrityError), db.session() as s:
        p = add_photo(s, "x.jpg", datetime(1985, 7, 1), DatePrecision.MONTH)
        p.month = 13
        s.flush()


# --- contraintes -----------------------------------------------------------------------------------------------------


def test_uid_and_path_unique(db):
    with pytest.raises(IntegrityError), db.session() as s:
        add_photo(s, "1970/a.jpg")
        add_photo(s, "1970/a.jpg")


def test_tag_unique_per_category(db):
    with db.session() as s:
        s.add_all([Tag(name="Bretagne", category=TagCategory.PLACE), Tag(name="Bretagne", category=TagCategory.THEME)])
    with pytest.raises(IntegrityError), db.session() as s:
        s.add(Tag(name="Bretagne", category=TagCategory.PLACE))


def test_deleting_photo_cascades(db):
    with db.session() as s:
        p = add_photo(s, "1970/a.jpg", tags=[tag(s, "Mariage")])
        s.add(Favorite(photo_id=p.id))
    with db.session() as s:
        # Suppression SQL directe : la cascade vient de la base (clés étrangères actives), pas de l'ORM.
        s.execute(Photo.__table__.delete())
    with db.session() as s:
        assert s.scalar(select(func.count()).select_from(PhotoTag)) == 0
        assert s.scalar(select(func.count()).select_from(Favorite)) == 0
        assert s.scalar(select(func.count()).select_from(Tag)) == 1  # le tag reste


def test_album_period_order_checked(db):
    with pytest.raises(IntegrityError), db.session() as s:
        s.add(Album(name="x", date_from=date(1990, 1, 1), date_to=date(1980, 1, 1)))


# --- comptes ---------------------------------------------------------------------------------------------------------


def seed(s):
    add_photo(s, "1965/a.jpg", datetime(1965, 8, 2), DatePrecision.DAY)
    add_photo(s, "1969/a.jpg", datetime(1969, 1, 1), DatePrecision.YEAR, DateSource.PATH)
    add_photo(s, "1969/b.jpg", datetime(1969, 7, 1), DatePrecision.MONTH)
    add_photo(s, "1969/c.jpg", datetime(1969, 7, 21, 3, 56), DatePrecision.TIME)
    add_photo(s, "1970/a.jpg", datetime(1970, 12, 25), DatePrecision.DAY)
    add_photo(s, "vrac/a.jpg")


def test_counts(db):
    with db.session() as s:
        seed(s)
        assert queries.count_by_year(s) == [(1965, 1), (1969, 3), (1970, 1), (None, 1)]
        assert queries.count_by_month(s, 1969) == [(7, 2), (None, 1)]
        assert queries.count_by_decade(s) == [(1960, 4), (1970, 1)]


# --- albums ----------------------------------------------------------------------------------------------------------


def test_album_rule(db):
    with db.session() as s:
        regis, communion, mariage = tag(s, "Paul", TagCategory.PERSON), tag(s, "Communion"), tag(s, "Mariage")
        add_photo(s, "1977/a.jpg", datetime(1977, 5, 1), DatePrecision.MONTH, tags=[regis, communion])
        add_photo(s, "1977/b.jpg", datetime(1977, 5, 1), DatePrecision.MONTH, tags=[regis])
        add_photo(s, "1976/a.jpg", datetime(1976, 6, 12), DatePrecision.DAY, tags=[mariage])
        add_photo(s, "1980/a.jpg", datetime(1980, 1, 1), DatePrecision.YEAR, tags=[communion])

        def paths(album):
            s.add(album)
            s.flush()
            return [p.rel_path for p in s.scalars(queries.album_photos(album))]

        assert paths(Album(name="tous", match=AlbumMatch.ALL, tags=[regis, communion])) == ["1977/a.jpg"]
        assert paths(Album(name="un", match=AlbumMatch.ANY, tags=[communion, mariage])) == [
            "1976/a.jpg",
            "1977/a.jpg",
            "1980/a.jpg",
        ]
        periode = Album(name="periode", match=AlbumMatch.ANY, tags=[communion], date_to=date(1979, 12, 31))
        assert paths(periode) == ["1977/a.jpg"]

        # L'album suit les tags : une nouvelle photo taguée y entre sans rien toucher à l'album.
        add_photo(s, "1978/a.jpg", datetime(1978, 3, 1), DatePrecision.MONTH, tags=[regis, communion])
        assert paths(s.scalar(select(Album).where(Album.name == "tous"))) == ["1977/a.jpg", "1978/a.jpg"]


# --- sauvegarde et reconstruction ------------------------------------------------------------------------------------


def test_backup_roundtrip_and_rebuild(db, tmp_path):
    with db.session() as s:
        seed(s)
        fav = s.scalar(select(Photo).where(Photo.rel_path == "1969/c.jpg"))
        s.add(Favorite(photo_id=fav.id))
        s.add(Album(name="Lune", match=AlbumMatch.ALL, tags=[tag(s, "Apollo"), tag(s, "Nuit")]))
    with db.session() as s:
        before = backup.export_data(s)
    assert before["favorites"][0]["path"] == "1969/c.jpg"
    assert before["albums"][0]["tags"] == [
        {"category": "theme", "name": "Apollo"},
        {"category": "theme", "name": "Nuit"},
    ]

    def rescan(d):  # remplace le scanner (#393) : réindexe une bibliothèque où vrac/a.jpg a disparu
        with d.session() as s:
            seed(s)
            s.execute(Photo.__table__.delete().where(Photo.rel_path == "vrac/a.jpg"))
        return "ok"

    out = backup.rebuild(db, tmp_path / "backups", rescan)
    assert out["scan"] == "ok" and out["albums"] == 1 and out["favorites"] == 1
    assert list((tmp_path / "backups").glob("backup-*.json")) == [tmp_path / "backups" / Path(out["backup"]).name]
    with db.session() as s:
        after = backup.export_data(s)
        assert s.scalar(select(func.count()).select_from(Photo)) == 5
    assert {k: v for k, v in after.items() if k != "exported_at"} == {
        k: v for k, v in before.items() if k != "exported_at"
    }


def test_import_skips_missing_photos(db):
    data = {"version": 1, "albums": [], "favorites": [{"path": "absent.jpg"}]}
    with db.session() as s:
        assert backup.import_data(s, data) == {"albums": 0, "favorites": 0, "favorites_missing": 1}


def test_import_rejects_unknown_format(db):
    with pytest.raises(ValueError), db.session() as s:
        backup.import_data(s, {"version": 99})


# --- portabilité PostgreSQL ------------------------------------------------------------------------------------------

SQLITE_ONLY = ("strftime", "julianday", "datetime(", "date(", "ifnull", "glob", "pragma", "autoincrement")


def test_schema_compiles_for_postgresql():
    pg = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=pg))
        assert " ENUM" not in ddl.upper()  # énumérations en VARCHAR + CHECK, pas de type natif
        for ix in table.indexes:
            str(CreateIndex(ix).compile(dialect=pg))


def test_queries_use_no_sqlite_specific_function(db):
    album = Album(id=1, name="x", match=AlbumMatch.ALL, date_from=date(1970, 1, 1), date_to=date(1979, 12, 31))
    stmts = [queries.album_photos(album)]
    with db.session() as s:
        # Capture des requêtes de comptes sans les modifier : on compile ce qu'elles exécuteraient.
        from sqlalchemy import event

        seen = []
        event.listen(db.engine, "before_cursor_execute", lambda *a: seen.append(a[2]))
        queries.count_by_year(s)
        queries.count_by_month(s, 1970)
        queries.count_by_decade(s)
    sql = [str(q.compile(dialect=d)) for q in stmts for d in (sqlite.dialect(), postgresql.dialect())] + seen
    assert len(seen) == 3
    for query in sql:
        low = query.lower()
        assert not any(f in low for f in SQLITE_ONLY), query
