import { useEffect, useRef, useState } from "react";
import { useAuth } from "../auth/AuthProvider";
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
import { BatchDialog } from "./BatchDialog";
import { batch, type BatchResult } from "./batch";
import { OpDialog } from "./OpDialog";
import { type OpInfo, type OpKind } from "./ops";
import "./ops.css";
import { useInfinite, usePager } from "./pager";
import { Reorder } from "./Reorder";
import { dateRange, FolderSortSelect, SIZES, store, Subfolders, Tree, useFolderSort } from "./folderParts";
import { TagPicker } from "./TagPicker";
import { people } from "../people/api";
import { Tile } from "./Tile";
import { useViewer } from "./viewer";
import { useSlideshow } from "./Slideshow";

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
  const [picker, setPicker] = useState<null | "selection" | "folder">(null);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState<{ text: string; undo?: number[] } | null>(null);
  const [batchOpen, setBatchOpen] = useState(false);
  const [dialog, setDialog] = useState<Exclude<OpKind, "reorder"> | null>(null);
  const [reordering, setReordering] = useState(false);
  const menu = useRef<HTMLDetailsElement>(null);
  const anchor = useRef<number | null>(null);
  const slideshow = useSlideshow();

  useEffect(() => {
    library.folders().then(setFolders).catch((e) => setError((e as Error).message));
  }, [version, refresh]);

  const root = folders?.find((f) => f.rel_path === "");
  const current = id ?? root?.id;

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

  const toggle = (uid: string, index: number, shift: boolean) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (shift && anchor.current !== null) {
        const [a, b] = [anchor.current, index].sort((x, y) => x - y);
        for (const it of items.slice(a, b + 1)) next.add(it.uid);
      } else if (next.has(uid)) next.delete(uid);
      else next.add(uid);
      return next;
    });
    anchor.current = index;
  };

  const report = (r: TagResult, what: string) => {
    const fail = r.failed.length ? ` ; ${r.failed.length} échec(s) : ${r.failed[0].error}` : "";
    setToast({ text: `${what} : ${photos(r.updated).toLowerCase()} mises à jour${fail}.` });
  };

  const apply = async (target: { uids: string[] } | { folder: number }, add: TagRef[], remove: TagRef[], what: string) => {
    setBusy(true);
    try {
      report(await library.applyTags(target, add, remove), what);
      setPicker(null);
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
    setReordering(false);
    setSelected(new Set());
    setToast({ text: `${op.summary} : fait.`, undo: op.undoable ? [op.id] : undefined });
    setRefresh((n) => n + 1);
    setFiles((n) => n + 1);
    if (op.kind === "delete_folder" && detail) location.hash = href({ name: "folder", id: detail.parent_id ?? root?.id ?? detail.id });
    else if (op.target_id && op.target_id !== current) location.hash = href({ name: "folder", id: op.target_id });
  };

  // Analyse en tâche de fond, suivie sur l'écran Personnes ; aucune photo n'est modifiée.
  const identify = async (target: { uids: string[] } | { folder: number }) => {
    if (menu.current) menu.current.open = false;
    try {
      await people.analyze(target);
      location.hash = href({ name: "people" });
    } catch (e) {
      setToast({ text: (e as Error).message });
    }
  };

  const batchDone = (r: BatchResult) => {
    setBatchOpen(false);
    const skip = r.skipped ? ` ${r.skipped} conservée(s).` : "";
    const bad = r.failed.length ? ` ${r.failed.length} en échec.` : "";
    setToast({ text: `${photos(r.updated)} modifiée(s).${skip}${bad}`, undo: r.op_ids.length ? r.op_ids : undefined });
    setRefresh((n) => n + 1);
    onChanged?.(); // compteur « À dater » de la barre latérale
  };

  const undoLast = async (ids: number[]) => {
    setBusy(true);
    try {
      await batch.undoAll(ids);
      setToast({ text: "Opération annulée." });
    } catch (e) {
      setToast({ text: (e as Error).message });
    } finally {
      // Relu même en cas d'échec : une partie des opérations a pu être annulée. Les identifiants suivent les noms.
      setReordering(false);
      setSelected(new Set());
      setRefresh((n) => n + 1);
      setFiles((n) => n + 1);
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

  const removeFolderTag = (t: FolderDetail["tags"][number]) => {
    if (!detail) return;
    const ok = confirm(`Retirer « ${t.name} » des ${t.count} photos du dossier « ${detail.name || "Archives"} » ? Les fichiers seront modifiés.`);
    if (ok) apply({ folder: detail.id }, [], [{ name: t.name, category: t.category }], `« ${t.name} » retiré`);
  };

  const range = detail ? dateRange(detail) : "";
  const title = detail ? detail.name || "Archives" : "";

  return (
    <div className="body">
      <aside className="side tree-side" aria-label="Arborescence">
        <h2>Archives</h2>
        {folders && root && <Tree folders={folders} root={root.id} current={current} />}
      </aside>

      <main className="page fd-main">
        {error && <p className="error">{error}</p>}
        {detail && (
          <>
            <nav className="breadcrumb" aria-label="Fil d'Ariane">
              {detail.breadcrumb.map((b) => (
                <span key={b.id}>
                  <a href={href({ name: "folder", id: b.id })}>{b.name || "Archives"}</a>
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
                {canEdit && (
                  <button className="btn primary" onClick={() => setPicker("folder")} disabled={busy || detail.total === 0}>
                    Taguer tout le dossier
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
                      <button
                        role="menuitem"
                        disabled={detail.total === 0}
                        onClick={() => {
                          if (menu.current) menu.current.open = false;
                          setBatchOpen(true);
                        }}
                      >
                        Dater et localiser…
                      </button>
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
                      {detail.rel_path !== "" && detail.count > 1 && (
                        <button
                          role="menuitem"
                          onClick={() => {
                            if (menu.current) menu.current.open = false;
                            setSort("name"); // l'ordre que l'on modifie est aussi celui de la grille, avant et après
                            setReordering(true);
                          }}
                        >
                          Changer l'ordre des photos…
                        </button>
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

            {reordering ? (
              <Reorder
                folder={detail.id}
                name={detail.name}
                tile={SIZES[size] ?? SIZES[2]}
                onDone={done}
                onCancel={() => setReordering(false)}
              />
            ) : (
            <>
            <Subfolders folders={detail.children} />

            <SelectableGrid
              key={`${detail.id}-${sort}-${version}-${files}`}
              folder={detail.id}
              sort={sort}
              tile={SIZES[size] ?? SIZES[2]}
              selected={selected}
              onItems={setItems}
              onToggle={toggle}
            />
            </>
            )}
          </>
        )}
      </main>

      {batchOpen && detail && (
        <BatchDialog
          title="Dater et localiser le dossier"
          scope={`Tout le dossier « ${title} », sous-dossiers compris`}
          count={detail.total}
          target={{ folder: detail.id }}
          onDone={batchDone}
          onClose={() => setBatchOpen(false)}
        />
      )}

      {dialog && detail && folders && (
        <OpDialog kind={dialog} folder={detail} folders={folders} uids={[...selected]} onDone={done} onClose={() => setDialog(null)} />
      )}

      {canEdit && selected.size > 0 && (
        <div className="selbar" role="toolbar" aria-label="Actions sur la sélection">
          <span className="count">
            {selected.size} sélectionnée{selected.size > 1 ? "s" : ""}
          </span>
          <button className="btn primary" onClick={() => setPicker("selection")} disabled={busy}>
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
          <button className="icon-btn" aria-label="Désélectionner" onClick={() => setSelected(new Set())}>
            ×
          </button>
        </div>
      )}

      {picker && detail && (
        <TagPicker
          busy={busy}
          target={picker === "selection" ? `Pour ${photos(selected.size).toLowerCase()} sélectionnée(s)` : `Pour tout le dossier « ${title} » (${photos(detail.total).toLowerCase()})`}
          onClose={() => setPicker(null)}
          onSubmit={(add) =>
            apply(
              picker === "selection" ? { uids: [...selected] } : { folder: detail.id },
              add,
              [],
              add.length === 1 ? `« ${add[0].name} » ajouté` : `${add.length} tags ajoutés`,
            )
          }
        />
      )}
    </div>
  );
}

/** Photos du dossier (sous-dossiers compris), par pages, avec cases de sélection. */
function SelectableGrid(p: {
  folder: number;
  sort: "date" | "name";
  tile: number;
  selected: Set<string>;
  onItems: (items: PhotoItem[]) => void;
  onToggle: (uid: string, index: number, shift: boolean) => void;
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
          const label = `${on ? "Désélectionner" : "Sélectionner"} la photo ${i + 1} (${formatDate(it)})`;
          return (
            <div key={it.uid} className={`sel-cell ${on ? "on" : ""}`} style={it.width && it.height && it.width / it.height > 1.3 ? { gridColumn: "span 2" } : undefined}>
              <Tile uid={it.uid} label={`Ouvrir la photo ${i + 1} (${formatDate(it)})`} onOpen={() => viewer.open(it.uid, { items, more: loadMore })} />
              {canEdit && (
                <button className="sel-box" aria-pressed={on} aria-label={label} onClick={(e) => p.onToggle(it.uid, i, e.shiftKey)}>
                  {on && (
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M5 12.5l4.5 4.5L19 7.5" />
                    </svg>
                  )}
                </button>
              )}
              {selecting && <button className="sel-hit" tabIndex={-1} aria-hidden="true" onClick={(e) => p.onToggle(it.uid, i, e.shiftKey)} />}
            </div>
          );
        })}
      </div>
      <div ref={sentinel} className="sentinel" />
    </>
  );
}
