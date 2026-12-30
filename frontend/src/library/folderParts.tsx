/** Morceaux de l'écran des dossiers, communs à la bibliothèque et à la galerie de partage (homelab#428). */
import { useEffect, useMemo, useState } from "react";
import { formatDate, photos, type FolderDetail, type FolderInfo } from "./api";
import { useSource } from "./source";
import { Tile } from "./Tile";

export const SIZES = [96, 120, 136, 168, 208];
export const store = {
  get: (k: string) => {
    try {
      return localStorage.getItem(k);
    } catch {
      return null;
    }
  },
  set: (k: string, v: string) => {
    try {
      localStorage.setItem(k, v);
    } catch {
      /* stockage indisponible : réglage non mémorisé */
    }
  },
};

export type FolderSort = "name" | "date";

/**
 * Tri des photos d'un dossier, commun à la bibliothèque et aux galeries. Par défaut l'ordre du dossier : les noms de
 * fichiers, que l'atelier et « Modifier le dossier » numérotent dans l'ordre choisi. Clé distincte de l'ancien
 * `gal.sort`, dont la valeur « date » n'était que l'ancien défaut.
 */
export function useFolderSort(): [FolderSort, (v: FolderSort) => void] {
  const [sort, setSort] = useState<FolderSort>(() => (store.get("gal.folder-sort") === "date" ? "date" : "name"));
  const change = (v: FolderSort) => {
    setSort(v);
    store.set("gal.folder-sort", v);
  };
  return [sort, change];
}

export function FolderSortSelect(p: { value: FolderSort; onChange: (v: FolderSort) => void }) {
  return (
    <select value={p.value} onChange={(e) => p.onChange(e.target.value === "date" ? "date" : "name")}>
      <option value="name">Tri : ordre du dossier</option>
      <option value="date">Tri : date</option>
    </select>
  );
}

export function dateRange(d: FolderDetail): string {
  if (!d.first || !d.last) return "";
  const a = formatDate({ ...d.first, uid: "", width: null, height: null, folder_id: 0, folder: "" });
  const b = formatDate({ ...d.last, uid: "", width: null, height: null, folder_id: 0, folder: "" });
  return a === b ? a : `${a} – ${b}`;
}

/** Date en tête d'un nom de dossier (« 1977 », « 1977-07-xx - Été »), en clé de tri ; `xx` ou absent : début de la période. */
function dateKey(name: string): string | null {
  const m = /^(\d{4})(?:-(\d\d|xx))?(?:-(\d\d|xx))?(?!\d)/i.exec(name);
  return m && [m[1], m[2] ?? "00", m[3] ?? "00"].join("").replace(/x/gi, "0");
}

/** Dossiers datés du plus récent au plus ancien, puis les autres par ordre alphabétique. */
export function recentFirst(a: { name: string }, b: { name: string }): number {
  const [x, y] = [dateKey(a.name), dateKey(b.name)];
  if (x !== y) return x === null ? 1 : y === null ? -1 : y.localeCompare(x);
  return a.name.localeCompare(b.name, "fr", { numeric: true });
}

/** Arborescence repliable, dossiers récents en premier ; les parents du dossier courant sont dépliés. */
export function Tree({ folders, root, current }: { folders: FolderInfo[]; root: number; current?: number }) {
  const { links } = useSource();
  const kids = useMemo(() => {
    const m = new Map<number, FolderInfo[]>();
    for (const f of folders) if (f.parent_id !== null) m.set(f.parent_id, [...(m.get(f.parent_id) ?? []), f]);
    for (const list of m.values()) list.sort(recentFirst);
    return m;
  }, [folders]);
  const [open, setOpen] = useState<Set<number>>(() => new Set(JSON.parse(store.get("gal.tree") ?? "[]") as number[]));

  useEffect(() => {
    const byId = new Map(folders.map((f) => [f.id, f]));
    let cur = current !== undefined ? byId.get(current)?.parent_id : undefined;
    const add: number[] = [];
    while (cur !== undefined && cur !== null) {
      add.push(cur);
      cur = byId.get(cur)?.parent_id;
    }
    if (add.length) setOpen((prev) => new Set([...prev, ...add]));
  }, [folders, current]);

  const flip = (fid: number) =>
    setOpen((prev) => {
      const next = new Set(prev);
      if (next.has(fid)) next.delete(fid);
      else next.add(fid);
      store.set("gal.tree", JSON.stringify([...next]));
      return next;
    });

  const rows = (parent: number, depth: number): JSX.Element[] =>
    (kids.get(parent) ?? []).flatMap((f) => {
      const has = (kids.get(f.id)?.length ?? 0) > 0;
      const isOpen = open.has(f.id);
      return [
        <li key={f.id} className={f.id === current ? "on" : ""} style={{ paddingLeft: 4 + depth * 16 }}>
          <button
            className="chev"
            onClick={() => flip(f.id)}
            aria-label={`${isOpen ? "Replier" : "Déplier"} ${f.name}`}
            aria-expanded={isOpen}
            style={{ visibility: has ? "visible" : "hidden" }}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" style={{ transform: isOpen ? "rotate(90deg)" : undefined }}>
              <path d="M9 6l6 6-6 6" />
            </svg>
          </button>
          <a href={links.folder(f.id)} aria-current={f.id === current ? "page" : undefined}>
            {f.name}
          </a>
          <span className="n">{f.total.toLocaleString("fr-FR")}</span>
        </li>,
        ...(has && isOpen ? rows(f.id, depth + 1) : []),
      ];
    });

  return <ul className="tree">{rows(root, 0)}</ul>;
}

/** Sous-dossiers en cartes (4 photos), récents en premier. */
export function Subfolders({ folders }: { folders: FolderDetail["children"] }) {
  const { links } = useSource();
  if (!folders.length) return null;
  return (
    <div className="subfolders">
      {[...folders].sort(recentFirst).map((c) => (
        <a key={c.id} className="subfolder" href={links.folder(c.id)}>
          <div className="sf-cover">
            {[0, 1, 2, 3].map((i) => (
              <Tile key={i} uid={c.cover[i]} />
            ))}
          </div>
          <div className="sf-meta">
            <span className="sf-name">{c.name}</span>
            <span className="n">{photos(c.total)}</span>
          </div>
        </a>
      ))}
    </div>
  );
}
