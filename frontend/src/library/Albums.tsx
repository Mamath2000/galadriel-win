import { useEffect, useMemo, useState } from "react";
import { useAuth } from "../auth/AuthProvider";
import { askConfirm } from "../confirm";
import { href } from "../router";
import { library, photos, type AlbumInfo, type AlbumPreview, type TagInfo } from "./api";
import { PhotoGrid } from "./PhotoGrid";
import { Tile } from "./Tile";

const GROUPS: { category: TagInfo["category"]; label: string }[] = [
  { category: "theme", label: "Thèmes" },
  { category: "place", label: "Lieux" },
  { category: "person", label: "Personnes" },
];
const DOTS = ["#d98e73", "#7fb5a1", "#8fa3d9", "#c9a55b", "#b58fd0", "#7fb3c9"];
const dot = (name: string) => DOTS[[...name].reduce((a, c) => (a * 31 + c.charCodeAt(0)) >>> 0, 7) % DOTS.length];
const SORTS = [
  { value: "name", label: "Tri : nom" },
  { value: "count", label: "Tri : nombre de photos" },
  { value: "recent", label: "Tri : plus récents" },
] as const;

function period(a: { year_from: number | null; year_to: number | null; first_year: number | null; last_year: number | null }) {
  const from = a.year_from ?? a.first_year;
  const to = a.year_to ?? a.last_year;
  if (!from && !to) return "";
  if (from === to) return String(from);
  return `${from ?? "…"}–${to ?? "…"}`;
}

/** Écran 5 : tags groupés (à gauche), albums en cartes, panneau de création ou de modification d'un album. */
export function Albums({ edit, version, onChanged }: { edit?: number | "new"; version: number; onChanged: () => void }) {
  const { canEdit } = useAuth(); // un lecteur consulte les albums sans les créer ni les modifier
  const [albums, setAlbums] = useState<AlbumInfo[] | null>(null);
  const [tags, setTags] = useState<TagInfo[]>([]);
  const [sort, setSort] = useState<(typeof SORTS)[number]["value"]>("name");
  const [refresh, setRefresh] = useState(0);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    library.albums(sort).then(setAlbums).catch((e) => setError((e as Error).message));
  }, [sort, version, refresh]);
  useEffect(() => {
    library.tags().then(setTags).catch(() => setTags([]));
  }, [version]);

  const editing = edit === "new" ? null : albums?.find((a) => a.id === edit);
  const close = () => (location.hash = href({ name: "albums" }));

  return (
    <div className="body">
      <TagPanel tags={tags} />
      <main className="page al-main">
        <div className="page-head">
          <div>
            <h1>Albums</h1>
            <div className="sub">
              {albums ? `${albums.length} album${albums.length > 1 ? "s" : ""} · chacun regroupe les photos qui portent ses tags` : " "}
            </div>
          </div>
          <label>
            <span className="sr-only">Tri des albums</span>
            <select className="select" value={sort} onChange={(e) => setSort(e.target.value as typeof sort)}>
              {SORTS.map((s) => (
                <option key={s.value} value={s.value}>
                  {s.label}
                </option>
              ))}
            </select>
          </label>
        </div>
        {error && <p className="error">{error}</p>}
        <div className="albums">
          {albums?.map((a) => (
            <a key={a.id} className={`album ${edit === a.id ? "on" : ""}`} href={href({ name: "album", id: a.id })}>
              <div className="al-cover">
                {[0, 1, 2].map((i) => (
                  <Tile key={i} uid={a.cover[i]} />
                ))}
              </div>
              <div className="al-meta">
                <div className="row">
                  <h2>{a.name}</h2>
                  <span className="n">{photos(a.count)}</span>
                </div>
                <Rule album={a} />
              </div>
            </a>
          ))}
          {canEdit && (
            <a className="album new" href={href({ name: "albums", edit: "new" })}>
              <svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" aria-hidden="true">
                <path d="M12 5v14M5 12h14" />
              </svg>
              Nouvel album
            </a>
          )}
        </div>
      </main>
      {canEdit && (edit === "new" || editing) && (
        <AlbumEditor
          key={edit}
          album={editing ?? null}
          tags={tags}
          onClose={close}
          onSaved={(a) => {
            setRefresh((n) => n + 1);
            onChanged();
            location.hash = href({ name: "album", id: a.id });
          }}
          onDeleted={() => {
            setRefresh((n) => n + 1);
            onChanged();
            close();
          }}
        />
      )}
    </div>
  );
}

function Rule({ album }: { album: AlbumInfo }) {
  const p = period(album);
  return (
    <div className="al-rule">
      {album.tags.map((t, i) => (
        <span key={t.id}>
          {i > 0 && <span className="op">{album.match === "all" ? "et" : "ou"}</span>}
          <span className="rule-tag">{t.name}</span>
        </span>
      ))}
      {p && <span className="per">{p}</span>}
    </div>
  );
}

/** Panneau des tags chargé à part : une page d'album garde le menu de gauche de l'écran Albums. */
export function TagSidebar({ version }: { version: number }) {
  const [tags, setTags] = useState<TagInfo[]>([]);
  useEffect(() => {
    library.tags().then(setTags).catch(() => setTags([]));
  }, [version]);
  return <TagPanel tags={tags} />;
}

function TagPanel({ tags }: { tags: TagInfo[] }) {
  const [filter, setFilter] = useState("");
  const shown = useMemo(() => {
    const f = filter.trim().toLowerCase();
    return f ? tags.filter((t) => t.name.toLowerCase().includes(f)) : tags;
  }, [tags, filter]);
  return (
    <aside className="side al-tags" aria-label="Tags">
      <div className="al-tags-head">
        <h2>Tags</h2>
        <span className="n">
          {tags.length} tag{tags.length > 1 ? "s" : ""}
        </span>
      </div>
      <input className="al-filter" aria-label="Filtrer les tags" placeholder="Filtrer les tags" value={filter} onChange={(e) => setFilter(e.target.value)} />
      {GROUPS.map((g) => {
        const list = shown.filter((t) => t.category === g.category);
        if (!list.length) return null;
        return (
          <div key={g.category} className="al-group">
            <div className="al-group-name">{g.label}</div>
            {list.map((t) => (
              <a key={t.id} className="al-tag" href={href({ name: "tag", id: t.id })}>
                <span className="dot" style={{ background: dot(t.name) }} />
                <span className="name">{t.name}</span>
                <span className="n">{t.count.toLocaleString("fr-FR")}</span>
              </a>
            ))}
          </div>
        );
      })}
      {!tags.length && <div className="side-note">Aucun tag : taguez des photos depuis un dossier ou la visionneuse.</div>}
    </aside>
  );
}

function AlbumEditor(p: {
  album: AlbumInfo | null;
  tags: TagInfo[];
  onClose: () => void;
  onSaved: (a: AlbumInfo) => void;
  onDeleted: () => void;
}) {
  const a = p.album;
  const [name, setName] = useState(a?.name ?? "");
  const [chosen, setChosen] = useState<number[]>(a?.tags.map((t) => t.id) ?? []);
  const [all, setAll] = useState(a ? a.match === "all" : true);
  const [from, setFrom] = useState<number | null>(a?.year_from ?? null);
  const [to, setTo] = useState<number | null>(a?.year_to ?? null);
  const [typed, setTyped] = useState("");
  const [preview, setPreview] = useState<AlbumPreview | null>(null);
  const [years, setYears] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    library.years().then((ys) => setYears(ys.map((y) => y.year)));
    const esc = (e: KeyboardEvent) => e.key === "Escape" && p.onClose();
    addEventListener("keydown", esc);
    return () => removeEventListener("keydown", esc);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const rule = useMemo(() => ({ match: all ? ("all" as const) : ("any" as const), tags: chosen, year_from: from, year_to: to }), [all, chosen, from, to]);

  // Aperçu en direct, une fois la saisie posée.
  useEffect(() => {
    if (!chosen.length) return setPreview(null);
    const t = setTimeout(() => {
      library
        .albumPreview(rule)
        .then((r) => {
          setPreview(r);
          setError(null);
        })
        .catch((e) => setError((e as Error).message));
    }, 250);
    return () => clearTimeout(t);
  }, [rule, chosen.length]);

  const byId = useMemo(() => new Map(p.tags.map((t) => [t.id, t])), [p.tags]);
  const addTyped = () => {
    const hit = p.tags.find((t) => t.name.toLowerCase() === typed.trim().toLowerCase());
    if (!hit) return setError(`Tag inconnu : « ${typed.trim()} ». Taguez d'abord des photos.`);
    if (!chosen.includes(hit.id)) setChosen([...chosen, hit.id]);
    setTyped("");
    setError(null);
  };

  const submit = async () => {
    setBusy(true);
    try {
      p.onSaved(await library.saveAlbum(a?.id ?? null, { name, ...rule }));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const remove = async () => {
    if (!a) return;
    const question = { title: `Supprimer l'album « ${a.name} » ?`, text: "Les photos et leurs tags ne sont pas touchés.", action: "Supprimer l'album", danger: true };
    if (!(await askConfirm(question))) return;
    setBusy(true);
    try {
      await library.deleteAlbum(a.id);
      p.onDeleted();
    } catch (e) {
      setError((e as Error).message);
      setBusy(false);
    }
  };

  const valid = name.trim().length > 0 && chosen.length > 0 && !(from && to && from > to);
  return (
    <aside className="al-editor" aria-label={a ? "Modifier l'album" : "Nouvel album"}>
      <div className="al-ed-head">
        <h2>{a ? "Modifier l'album" : "Nouvel album"}</h2>
        <button className="icon-btn" aria-label="Fermer" onClick={p.onClose}>
          ×
        </button>
      </div>
      <form
        className="al-ed-form"
        onSubmit={(e) => {
          e.preventDefault();
          if (valid && !busy) submit();
        }}
      >
        <label className="field">
          Nom
          <input value={name} onChange={(e) => setName(e.target.value)} maxLength={100} autoFocus={!a} />
        </label>
        <div className="al-note">Un album regroupe les photos qui portent ces tags. Il se remplit tout seul : taguer une photo suffit pour qu'elle y entre.</div>
        <div className="field">
          <span>Tags demandés</span>
          <div className="vw-chips">
            {chosen.map((id) => (
              <span key={id} className="tag">
                {byId.get(id)?.name ?? `#${id}`}
                <button type="button" aria-label={`Retirer le tag ${byId.get(id)?.name ?? id}`} onClick={() => setChosen(chosen.filter((x) => x !== id))}>
                  ×
                </button>
              </span>
            ))}
          </div>
          <div className="al-add">
            <input
              list="album-tags"
              aria-label="Ajouter un tag à la règle"
              placeholder="+ tag (existant)"
              value={typed}
              onChange={(e) => {
                setTyped(e.target.value);
                const hit = p.tags.find((t) => t.name === e.target.value);
                if (hit && !chosen.includes(hit.id)) {
                  setChosen([...chosen, hit.id]);
                  setTyped("");
                }
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter") {
                  e.preventDefault();
                  if (typed.trim()) addTyped();
                }
              }}
            />
            <datalist id="album-tags">
              {p.tags
                .filter((t) => !chosen.includes(t.id))
                .map((t) => (
                  <option key={t.id} value={t.name} />
                ))}
            </datalist>
          </div>
          <label className="check">
            <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} disabled={chosen.length < 2} />
            Les photos doivent avoir tous ces tags
          </label>
        </div>
        <div className="al-period">
          <label className="field">
            De
            <select className="select" value={from ?? ""} onChange={(e) => setFrom(e.target.value ? Number(e.target.value) : null)}>
              <option value="">Toujours</option>
              {years.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            À
            <select className="select" value={to ?? ""} onChange={(e) => setTo(e.target.value ? Number(e.target.value) : null)}>
              <option value="">Aujourd'hui</option>
              {years.map((y) => (
                <option key={y} value={y}>
                  {y}
                </option>
              ))}
            </select>
          </label>
        </div>
        {preview && (
          <div className="al-preview" role="status">
            <div className="t">{preview.count === 0 ? "Aucune photo ne correspond" : `${photos(preview.count)} correspond${preview.count > 1 ? "ent" : ""}`}</div>
            {preview.cover.length > 0 && (
              <div className="strip">
                {preview.cover.map((uid) => (
                  <Tile key={uid} uid={uid} />
                ))}
              </div>
            )}
            {preview.count > 0 && (
              <div className="s">
                {preview.first_year === preview.last_year ? `En ${preview.first_year ?? "?"}` : `De ${preview.first_year} à ${preview.last_year}`}, réparties sur {preview.folders} dossier{preview.folders > 1 ? "s" : ""}.
              </div>
            )}
          </div>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="al-ed-actions">
          {a && (
            <button type="button" className="btn danger" onClick={remove} disabled={busy}>
              Supprimer
            </button>
          )}
          <button type="button" className="btn" onClick={p.onClose}>
            Annuler
          </button>
          <button type="submit" className="btn primary grow" disabled={!valid || busy}>
            {a ? "Enregistrer" : "Créer l'album"}
          </button>
        </div>
      </form>
    </aside>
  );
}

/** Page d'un album : sa règle, puis ses photos. */
export function AlbumPage({ id, version }: { id: number; version: number }) {
  const { canEdit } = useAuth();
  const [a, setA] = useState<AlbumInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    library
      .album(id)
      .then(setA)
      .catch((e) => setError((e as Error).message));
  }, [id, version]);
  if (error) return <p className="error">{error}</p>;
  return (
    <>
      <div className="page-head">
        <div>
          <div className="crumb">
            <a className="btn small" href={href({ name: "albums" })}>
              Albums
            </a>
          </div>
          <h1>{a?.name ?? " "}</h1>
          <div className="sub">{a ? photos(a.count) : " "}</div>
          {a && <Rule album={a} />}
        </div>
        {a && canEdit && (
          <a className="btn" href={href({ name: "albums", edit: a.id })}>
            Modifier la règle
          </a>
        )}
      </div>
      {a && (a.count ? <PhotoGrid filter={{ album: id }} version={version} /> : <div className="notice">Aucune photo ne porte encore ces tags.</div>)}
    </>
  );
}
