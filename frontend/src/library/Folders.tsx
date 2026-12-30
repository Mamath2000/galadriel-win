import { useEffect, useRef, useState } from "react";
import { useAuth } from "../auth/AuthProvider";
import { askConfirm } from "../confirm";
import { useSharing } from "./hostWindow";
import { href } from "../router";
import {
  CATEGORIES,
  formatDate,
  library,
  photos,
  type FolderDetail,
  type FolderInfo,
  type PhotoItem,
  type TagRef,
  type TagResult,
} from "./api";
import { batch } from "./batch";
import { FolderEditor } from "./FolderEditor";
import { folderEdit, type SaveResult } from "./folderEdit";
import { OpDialog } from "./OpDialog";
import { type OpInfo, type OpKind } from "./ops";
import "./ops.css";
import { useInfinite, usePager } from "./pager";
import { dateRange, FolderSortSelect, recentFirst, SIZES, store, Subfolders, Tree, useFolderSort } from "./folderParts";
import { TagPicker } from "./TagPicker";
import { people } from "../people/api";
import { Tile } from "./Tile";
import { useViewer } from "./viewer";
import { useSlideshow } from "./Slideshow";
import { SidePanel } from "../SidePanel";

const CAT_LABEL = Object.fromEntries(CATEGORIES.map((c) => [c.value, c.label]));

/** Écran 4 : arborescence, dossier courant (sous-dossiers, tags, photos) et sélection pour taguer. */
export function Folders({ id, version, onChanged }: { id?: number; version: number; onChanged?: () => void }) {
  const sharing = useSharing();
  const { canEdit, staff, isOwner } = useAuth(); // un lecteur ne tague ni ne sélectionne ; le serveur ne modifie rien (homelab#509)
  const canShare = isOwner && sharing;
  const [folders, setFolders] = useState<FolderInfo[] | null>(null);
  const [detail, setDetail] = useState<FolderDetail | null>(null);
  const [refresh, setRefresh] = useState(0); // après une écriture de tags
  const [files, setFiles] = useState(0); // après une opération sur les fichiers ou son annulation : la grille est relue
  const [error, setError] = useState<string | null>(null);
  const [size, setSize] = useState(() => Number(store.get("gal.size") ?? 2));
  const [sort, setSort] = useFolderSort();
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [items, setItems] = useState<PhotoItem[]>([]);
  const [picker, setPicker] = useState(false);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<{ text: string; undo?: () => Promise<unknown> } | null>(null);
  const [editing, setEditing] = useState<number | null>(null); // dossier ouvert dans « Modifier le dossier »
  const [dialog, setDialog] = useState<Exclude<OpKind, "reorder"> | null>(null);
  const menu = useRef<HTMLDetailsElement>(null);
  const anchor = useRef<number | null>(null);
  const slideshow = useSlideshow();

  useEffect(() => {
    library.folders().then(setFolders).catch((e) => setError((e as Error).message));
  }, [version, refresh]);

  const root = folders?.find((f) => f.rel_path === "");
  // Sans dossier demandé (menu « Dossiers ») : le premier de l'arborescence ; la racine reste accessible par le fil d'Ariane.
  const first = root && folders?.filter((f) => f.parent_id === root.id).sort(recentFirst)[0];
  const current = id ?? first?.id ?? root?.id;

  useEffect(() => {
    if (current === undefined) return;
    setError(null);
    library
      .folder(current)
      .then(setDetail)
      .catch((e) => setError((e as Error).message));
  }, [current, version, refresh]);

  useEffect(() => {
    setSelected(new Set());
    anchor.current = null;
  }, [current, sort]);

  const clear = () => {
    anchor.current = null;
    if (selected.size) setSelected(new Set());
  };
  /** Comme dans « Modifier le dossier » : un clic remplace la photo choisie. `add` (Ctrl, case à cocher) l'ajoute ou la
   * retire ; dès deux photos, tout clic le fait aussi. */
  const pick = (uid: string, index: number, shift: boolean, add: boolean) => {
    const many = add || selected.size > 1;
    if (!many && !shift && selected.has(uid)) return;
    const next = new Set(many || shift ? selected : []);
    if (shift && anchor.current !== null) {
      const [a, b] = [anchor.current, index].sort((x, y) => x - y);
      for (const it of items.slice(a, b + 1)) next.add(it.uid);
    } else if (!next.delete(uid)) next.add(uid);
    anchor.current = index;
    setSelected(next);
  };

  const report = (r: TagResult, what: string) => {
    const fail = r.failed.length ? ` ; ${r.failed.length} échec(s) : ${r.failed[0].error}` : "";
    setToast({ text: `${what} : ${photos(r.updated).toLowerCase()} mises à jour${fail}.` });
  };

  const apply = async (target: { uids: string[] } | { folder: number }, add: TagRef[], remove: TagRef[], what: string) => {
    setBusy(true);
    try {
      report(await library.applyTags(target, add, remove), what);
      setPicker(false);
      setSelected(new Set());
      setRefresh((n) => n + 1);
    } catch (e) {
      setToast({ text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  };

  // Après une opération sur les fichiers : notification avec « Annuler », puis le dossier où elle mène.
  const done = (op: OpInfo) => {
    setDialog(null);
    setSelected(new Set());
    setToast({ text: `${op.summary} : fait.`, undo: op.undoable ? () => batch.undoAll([op.id]) : undefined });
    setRefresh((n) => n + 1);
    setFiles((n) => n + 1);
    if (op.kind === "delete_folder" && detail) location.hash = href({ name: "folder", id: detail.parent_id ?? root?.id ?? detail.id });
    else if (op.target_id && op.target_id !== current) location.hash = href({ name: "folder", id: op.target_id });
  };

  // Analyse en tâche de fond, suivie sur l'écran « À vérifier » de ce dossier ; aucune photo n'est modifiée.
  const identify = async (target: { uids: string[] } | { folder: number }) => {
    if (menu.current) menu.current.open = false;
    try {
      await people.analyze(target);
      location.hash = href({ name: "people", view: "review", folder: detail?.id });
    } catch (e) {
      setToast({ text: (e as Error).message });
    }
  };

  // Tout l'enregistrement de « Modifier le dossier » s'annule d'un coup.
  const saved = (r: SaveResult) => {
    setEditing(null);
    setSelected(new Set());
    const what =
      [r.photos ? `${photos(r.photos)} modifiée${r.photos > 1 ? "s" : ""}` : "", r.deleted ? `${photos(r.deleted)} à la corbeille` : ""].filter(Boolean).join(", ") ||
      "Dossier modifié";
    const bad = r.failed.length ? ` ${photos(r.failed.length)} en échec : ${r.failed[0].error}.` : "";
    setToast({ text: `${what}.${bad}`, undo: r.steps.length ? () => folderEdit.undo(r.steps) : undefined });
    setRefresh((n) => n + 1);
    setFiles((n) => n + 1);
    onChanged?.(); // compteur « À dater » du menu
  };

  const undoLast = async (undo: () => Promise<unknown>) => {
    setBusy(true);
    try {
      await undo();
      setToast({ text: "Opération annulée." });
    } catch (e) {
      setToast({ text: (e as Error).message });
    } finally {
      // Relu même en cas d'échec : une partie des opérations a pu être annulée. Les identifiants suivent les noms.
      setSelected(new Set());
      setRefresh((n) => n + 1);
      setFiles((n) => n + 1);
      onChanged?.();
      setBusy(false);
    }
  };

  // Menu burger : fermé par un clic ailleurs ou Échap.
  useEffect(() => {
    const close = (e: Event) => {
      const m = menu.current;
      if (m?.open && (e instanceof KeyboardEvent ? e.key === "Escape" : !m.contains(e.target as Node))) m.open = false;
    };
    addEventListener("mousedown", close);
    addEventListener("keydown", close);
    return () => {
      removeEventListener("mousedown", close);
      removeEventListener("keydown", close);
    };
  }, []);

  const open = (kind: Exclude<OpKind, "reorder">) => {
    if (menu.current) menu.current.open = false;
    setDialog(kind);
  };

  const removeFolderTag = async (t: FolderDetail["tags"][number]) => {
    if (!detail) return;
    const ok = await askConfirm({
      title: `Retirer le tag « ${t.name} » ?`,
      text: `${t.count > 1 ? `${t.count} photos du dossier « ${detail.name || "Bibliothèque"} » le perdent` : `Une photo du dossier « ${detail.name || "Bibliothèque"} » le perd`}. Les fichiers seront modifiés.`,
      action: "Retirer le tag",
      danger: true,
    });
    if (ok) apply({ folder: detail.id }, [], [{ name: t.name, category: t.category }], `« ${t.name} » retiré`);
  };

  const range = detail ? dateRange(detail) : "";
  const title = detail ? detail.name || "Bibliothèque" : "";

  return (
    <div className="body">
      <SidePanel id="folders" title="Dossiers" label="Arborescence" hint="Masquer les dossiers" width={340}>
        {folders && root && <Tree folders={folders} root={root.id} current={current} />}
      </SidePanel>

      {/* Un clic dans le vide, autour des photos, vide la sélection. */}
      <main className="page fd-main" onClick={(e) => { if (e.target === e.currentTarget || (e.target as HTMLElement).matches(".sel-grid, .sentinel, .subfolders, .fd-head")) clear(); }}>
        {error && <p className="error">{error}</p>}
        {detail && (
          <>
            <nav className="breadcrumb" aria-label="Fil d'Ariane">
              {detail.breadcrumb.map((b) => (
                <span key={b.id}>
                  <a href={href({ name: "folder", id: b.id })}>{b.name || "Bibliothèque"}</a>
                  <span aria-hidden="true"> › </span>
                </span>
              ))}
              <span aria-current="page">{title}</span>
            </nav>

            <div className="fd-head">
              <div className="fd-title">
                <h1>
                  {title}
                  {canEdit && detail.rel_path !== "" && (
                    <button className="fd-rename" aria-label="Renommer le dossier" title="Renommer le dossier" onClick={() => open("rename_folder")}>
                      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <path d="M12 20h9" />
                        <path d="M16.5 3.5a2.1 2.1 0 013 3L7 19l-4 1 1-4z" />
                      </svg>
                    </button>
                  )}
                </h1>
                <div className="sub">
                  {[range, photos(detail.total), detail.children.length ? `${detail.children.length} sous-dossier${detail.children.length > 1 ? "s" : ""}` : ""]
                    .filter(Boolean)
                    .join(" · ")}
                </div>
                <div className="fd-tags" aria-label="Tags du dossier">
                  {detail.tags.map((t) => (
                    <span key={t.id} className="tag" title={`${CAT_LABEL[t.category]} · ${t.count} photo(s) du dossier`}>
                      <a href={href({ name: "tag", id: t.id })}>{t.name}</a>
                      <span className="n">{t.count}</span>
                      {canEdit && (
                        <button aria-label={`Retirer ${t.name} de tout le dossier`} onClick={() => removeFolderTag(t)} disabled={busy}>
                          ×
                        </button>
                      )}
                    </span>
                  ))}
                </div>
              </div>
              <div className="fd-tools">
                <label className="size">
                  Taille
                  <input
                    type="range"
                    min={0}
                    max={SIZES.length - 1}
                    value={size}
                    onChange={(e) => {
                      setSize(Number(e.target.value));
                      store.set("gal.size", e.target.value);
                    }}
                  />
                </label>
                <label className="sort">
                  <span className="sr-only">Tri</span>
                  <FolderSortSelect value={sort} onChange={setSort} />
                </label>
                {/* la racine n'a en général pas de photos à elle */}
                {canEdit && (detail.rel_path !== "" || detail.count > 0) && (
                  <button className="btn primary" onClick={() => setEditing(detail.id)} disabled={busy || detail.total === 0}>
                    Modifier le dossier
                  </button>
                )}
                {staff && detail.total > 0 && (
                  <button className="btn" onClick={() => void slideshow.start(detail.id, title)}>
                    Présentation
                  </button>
                )}
                {/* le serveur, visualiseur, n'a pas de menu du dossier : il n'y reste que le partage */}
                {!canEdit && canShare && detail.total > 0 && (
                  <a className="btn" href={href({ name: "share-form", folder: detail.id })}>
                    Partager ce dossier
                  </a>
                )}
                {canEdit && (
                  <details className="fd-menu" ref={menu}>
                    <summary className="btn burger" aria-label="Menu du dossier" title="Menu du dossier">
                      <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
                        <path d="M4 6h16M4 12h16M4 18h16" />
                      </svg>
                    </summary>
                    <div className="fd-menu-list" role="menu">
                      <button role="menuitem" disabled={detail.total === 0} onClick={() => identify({ folder: detail.id })}>
                        Identifier les personnes
                      </button>
                      {canShare && detail.total > 0 && (
                        <a role="menuitem" href={href({ name: "share-form", folder: detail.id })}>
                          Partager ce dossier…
                        </a>
                      )}
                      <button role="menuitem" onClick={() => open("create_folder")}>
                        Nouveau sous-dossier…
                      </button>
                      {detail.rel_path !== "" && (
                        <>
                          <button role="menuitem" onClick={() => open("move_folder")}>
                            Déplacer…
                          </button>
                          <button role="menuitem" onClick={() => open("merge_folders")}>
                            Fusionner dans un autre dossier…
                          </button>
                        </>
                      )}
                      <a role="menuitem" href={href({ name: "history", folder: detail.id })}>
                        Historique du dossier
                      </a>
                      {detail.rel_path !== "" && (
                        <>
                          <hr />
                          <button role="menuitem" className="danger" onClick={() => open("delete_folder")}>
                            Supprimer le dossier…
                          </button>
                        </>
                      )}
                    </div>
                  </details>
                )}
              </div>
            </div>

            {toast && (
              <div className="toast" role="status">
                {toast.text}
                {toast.undo !== undefined && (
                  <button className="undo" onClick={() => undoLast(toast.undo!)} disabled={busy}>
                    Annuler
                  </button>
                )}
                <button aria-label="Fermer" onClick={() => setToast(null)}>
                  ×
                </button>
              </div>
            )}

            <Subfolders folders={detail.children} />

            <SelectableGrid
              key={`${detail.id}-${sort}-${version}-${files}`}
              folder={detail.id}
              sort={sort}
              tile={SIZES[size] ?? SIZES[2]}
              selected={selected}
              onItems={setItems}
              onPick={pick}
            />
          </>
        )}
      </main>

      {editing !== null && <FolderEditor folder={editing} onSaved={saved} onClose={(named) => { setEditing(null); if (named) setRefresh((n) => n + 1); }} />}

      {dialog && detail && folders && (
        <OpDialog kind={dialog} folder={detail} folders={folders} uids={[...selected]} onDone={done} onClose={() => setDialog(null)} />
      )}

      {canEdit && selected.size > 0 && (
        <div className="selbar" role="toolbar" aria-label="Actions sur la sélection">
          <span className="count">
            {selected.size} sélectionnée{selected.size > 1 ? "s" : ""}
          </span>
          <button className="btn primary" onClick={() => setPicker(true)} disabled={busy}>
            Ajouter un tag
          </button>
          <button className="btn" onClick={() => identify({ uids: [...selected] })} disabled={busy}>
            Identifier les personnes
          </button>
          <button className="btn" onClick={() => setDialog("move_photos")} disabled={busy}>
            Déplacer vers…
          </button>
          <button className="btn danger" onClick={() => setDialog("delete_photos")} disabled={busy}>
            Supprimer…
          </button>
          <button className="btn" onClick={() => setSelected(new Set(items.map((i) => i.uid)))}>
            Tout sélectionner
          </button>
          <button className="icon-btn" aria-label="Désélectionner" onClick={clear}>
            ×
          </button>
        </div>
      )}

      {picker && detail && (
        <TagPicker
          busy={busy}
          target={`Pour ${photos(selected.size).toLowerCase()} sélectionnée(s)`}
          onClose={() => setPicker(false)}
          onSubmit={(add) => apply({ uids: [...selected] }, add, [], add.length === 1 ? `« ${add[0].name} » ajouté` : `${add.length} tags ajoutés`)}
        />
      )}
    </div>
  );
}

/** Photos du dossier (sous-dossiers compris), par pages. Un clic ouvre la photo ; avec le droit de modifier, il la choisit et
 * le double-clic (ou le bouton en haut à droite) l'ouvre. */
function SelectableGrid(p: {
  folder: number;
  sort: "date" | "name";
  tile: number;
  selected: Set<string>;
  onItems: (items: PhotoItem[]) => void;
  onPick: (uid: string, index: number, shift: boolean, add: boolean) => void;
}) {
  const sentinel = useRef<HTMLDivElement>(null);
  const viewer = useViewer();
  const { canEdit } = useAuth();
  const { items, next, loadMore, started } = usePager(
    (cursor) => library.photos({ folder: p.folder, sort: p.sort }, cursor, 200),
    `${p.folder}-${p.sort}`,
  );
  const onItems = p.onItems;
  useEffect(() => onItems(items), [items, onItems]);
  useInfinite(sentinel, !!next, loadMore);

  const selecting = p.selected.size > 0;
  if (!started && !items.length) return null;
  if (!items.length) return <div className="notice">Aucune photo dans ce dossier.</div>;
  return (
    <>
      <div className={`sel-grid ${selecting ? "selecting" : ""}`} style={{ gridTemplateColumns: `repeat(auto-fill, minmax(${p.tile}px, 1fr))`, gridAutoRows: p.tile }}>
        {items.map((it, i) => {
          const on = p.selected.has(it.uid);
          const name = `la photo ${i + 1} (${formatDate(it)})`;
          const open = () => viewer.open(it.uid, { items, more: loadMore });
          return (
            <div key={it.uid} className={`sel-cell ${on ? "on" : ""}`} style={it.width && it.height && it.width / it.height > 1.3 ? { gridColumn: "span 2" } : undefined}>
              <Tile uid={it.uid} video={it.video} label={`Ouvrir ${name}`} onOpen={canEdit ? undefined : open} />
              {canEdit && (
                <>
                  <button className="sel-hit" aria-pressed={on} aria-label={`Sélectionner ${name}`} onClick={(e) => p.onPick(it.uid, i, e.shiftKey, e.ctrlKey || e.metaKey)} onDoubleClick={open} />
                  <button className="sel-box" aria-pressed={on} aria-label={`Ajouter ${name} à la sélection`} title={on ? "Retirer de la sélection" : "Ajouter à la sélection"} onClick={(e) => p.onPick(it.uid, i, e.shiftKey, true)}>
                    {on && (
                      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                        <path d="M5 12.5l4.5 4.5L19 7.5" />
                      </svg>
                    )}
                  </button>
                  <button className="sel-zoom" aria-label={`Ouvrir ${name}`} title="Voir en grand" onClick={open}>
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7" />
                    </svg>
                  </button>
                </>
              )}
            </div>
          );
        })}
      </div>
      <div ref={sentinel} className="sentinel" />
    </>
  );
}
