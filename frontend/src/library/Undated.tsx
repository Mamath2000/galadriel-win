import { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "../auth/AuthProvider";
import { formatDate, library, photos, type PhotoItem } from "./api";
import { BatchDialog } from "./BatchDialog";
import { batch, type BatchResult, type UndatedGroup } from "./batch";
import "./ops.css";
import { useInfinite, usePager } from "./pager";
import { Tile } from "./Tile";
import { useViewer } from "./viewer";

/** File « À dater » (écran 7) : photos sans date, par dossier d'origine ; on date une sélection ou tout un groupe. */
export function Undated({ version, onChanged }: { version: number; onChanged: () => void }) {
  const { canEdit } = useAuth();
  const [data, setData] = useState<{ total: number; groups: UndatedGroup[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [current, setCurrent] = useState<number | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [dialog, setDialog] = useState<"selection" | "group" | null>(null);
  const [refresh, setRefresh] = useState(0);
  const [toast, setToast] = useState<{ text: string; undo?: number[] } | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let live = true;
    batch
      .undated()
      .then((d) => live && (setData(d), setError(null)))
      .catch((e) => live && setError((e as Error).message));
    return () => {
      live = false;
    };
  }, [version, refresh]);

  const group = data?.groups.find((g) => g.folder_id === current) ?? null;
  // Le groupe courant disparaît une fois tout daté : on revient à la liste.
  useEffect(() => {
    if (data && current !== null && !group) {
      setCurrent(null);
      setSelected(new Set());
    }
  }, [data, current, group]);

  const done = (r: BatchResult) => {
    setDialog(null);
    setSelected(new Set());
    const bad = r.failed.length ? ` ${r.failed.length} en échec.` : "";
    const skip = r.skipped ? ` ${r.skipped} conservée(s).` : "";
    setToast({ text: `${photos(r.updated)} modifiée(s).${skip}${bad}`, undo: r.op_ids.length ? r.op_ids : undefined });
    setRefresh((n) => n + 1);
    onChanged(); // compteurs de la barre latérale
  };

  const undo = async (ids: number[]) => {
    setBusy(true);
    try {
      await batch.undoAll(ids);
      setToast({ text: "Modification annulée." });
      setRefresh((n) => n + 1);
      onChanged();
    } catch (e) {
      setToast({ text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  };

  const hintOf = (g: UndatedGroup) =>
    g.hint
      ? {
          proposal: g.hint.proposal,
          text:
            g.hint.first === g.hint.last
              ? `${photos(g.hint.dated)} datée(s) dans ce dossier, le ${g.hint.first}.`
              : `${photos(g.hint.dated)} datée(s) dans ce dossier, du ${g.hint.first} au ${g.hint.last}.`,
        }
      : null;

  return (
    <main className="page undated">
      <div className="page-head">
        <div>
          <div className="crumb">Bibliothèque</div>
          <h1>À dater</h1>
          <div className="sub">
            {data ? (data.total ? `${photos(data.total)} sans date, ${data.groups.length} dossier${data.groups.length > 1 ? "s" : ""}.` : "Toutes les photos ont une date.") : ""}
          </div>
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      {toast && (
        <div className="toast" role="status">
          {toast.text}
          {toast.undo && (
            <button className="undo" onClick={() => undo(toast.undo!)} disabled={busy}>
              Annuler
            </button>
          )}
          <button aria-label="Fermer" onClick={() => setToast(null)}>
            ×
          </button>
        </div>
      )}

      {data && !group && (
        <ul className="ud-groups">
          {data.groups.map((g) => (
            <li key={g.folder_id}>
              <button className="ud-group" onClick={() => setCurrent(g.folder_id)}>
                <span className="ud-cover" aria-hidden="true">
                  {g.cover.map((u) => (
                    <img key={u} src={library.thumb(u)} alt="" loading="lazy" />
                  ))}
                </span>
                <span className="ud-info">
                  <span className="ud-name">{g.name || "Bibliothèque"}</span>
                  <span className="ud-path">{g.rel_path}</span>
                  <span>{photos(g.count)}</span>
                  {g.hint && <span className="ud-hint">Piste : {g.hint.proposal}</span>}
                </span>
              </button>
            </li>
          ))}
        </ul>
      )}

      {group && (
        <>
          <div className="ud-head">
            <button className="btn" onClick={() => (setCurrent(null), setSelected(new Set()))}>
              ← Tous les dossiers
            </button>
            <h2>{group.rel_path || "Bibliothèque"}</h2>
            <span className="muted">{photos(group.count)}</span>
            <span className="grow" />
            {canEdit && (
              <>
                {selected.size > 0 && (
                  <button className="btn primary" onClick={() => setDialog("selection")}>
                    Dater la sélection ({selected.size})
                  </button>
                )}
                <button className="btn" onClick={() => setDialog("group")}>
                  Dater tout le dossier…
                </button>
              </>
            )}
          </div>
          {group.hint && <p className="batch-hint">{hintOf(group)!.text}</p>}
          <GroupGrid folder={group.folder_id} version={`${version}-${refresh}`} selected={selected} onToggle={(u) => setSelected((s) => (s.delete(u) || s.add(u), new Set(s)))} />
        </>
      )}

      {dialog && group && (
        <BatchDialog
          title="Dater"
          scope={dialog === "selection" ? "La sélection" : `Tout le dossier « ${group.name || "Bibliothèque"} », photos sans date`}
          count={dialog === "selection" ? selected.size : group.count}
          target={dialog === "selection" ? { uids: [...selected] } : { folder: group.folder_id, direct: true }}
          hint={hintOf(group)}
          onDone={done}
          onClose={() => setDialog(null)}
        />
      )}
    </main>
  );
}

/** Photos sans date d'un dossier (ce dossier seulement), avec cases de sélection. */
function GroupGrid(p: { folder: number; version: string; selected: Set<string>; onToggle: (uid: string) => void }) {
  const { canEdit } = useAuth();
  const viewer = useViewer();
  const sentinel = useRef<HTMLDivElement>(null);
  const load = useCallback((cursor: string | null) => library.photos({ folder: p.folder, direct: true, undated: true, sort: "name" }, cursor, 200), [p.folder]);
  const { items, next, loadMore, started } = usePager(load, `${p.folder}-${p.version}`);
  useInfinite(sentinel, !!next, loadMore);
  if (!started && !items.length) return null;
  if (!items.length) return <div className="notice">Plus aucune photo sans date dans ce dossier.</div>;
  const selecting = p.selected.size > 0;
  return (
    <>
      <div className={`sel-grid ${selecting ? "selecting" : ""}`} style={{ gridTemplateColumns: "repeat(auto-fill, minmax(150px, 1fr))", gridAutoRows: 150 }}>
        {items.map((it: PhotoItem, i) => {
          const on = p.selected.has(it.uid);
          return (
            <div key={it.uid} className={`sel-cell ${on ? "on" : ""}`}>
              <Tile uid={it.uid} video={it.video} label={`Ouvrir la photo ${i + 1} (${formatDate(it)})`} onOpen={() => viewer.open(it.uid, { items, more: loadMore })} />
              {canEdit && (
                <button className="sel-box" aria-pressed={on} aria-label={`${on ? "Désélectionner" : "Sélectionner"} la photo ${i + 1}`} onClick={() => p.onToggle(it.uid)}>
                  {on && (
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="3.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                      <path d="M5 12.5l4.5 4.5L19 7.5" />
                    </svg>
                  )}
                </button>
              )}
              {selecting && <button className="sel-hit" tabIndex={-1} aria-hidden="true" onClick={() => p.onToggle(it.uid)} />}
            </div>
          );
        })}
      </div>
      <div ref={sentinel} className="sentinel" />
    </>
  );
}
